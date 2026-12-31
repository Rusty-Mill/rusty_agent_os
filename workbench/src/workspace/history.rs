//! Append-only owner checkpoints. The receipt and all entries share one inode.
use super::revision::State;
use super::{LIMIT, corrupt, fresh_id, valid_id};
use crate::{config::validate_root, import};
use std::collections::BTreeMap;
use std::ffi::OsStr;
use std::fs::{self, File, Metadata, Permissions};
use std::io::{self, BufRead, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::Path;
use std::time::SystemTime;

pub(super) mod diff;

const STAGE: &str = ".save";
// Reserve the largest basename and entry header for every object, plus
// a bounded receipt line and an eight-byte LE total image length.
const MAX_IMAGE: u64 = (import::MAX_BYTES + import::MAX_ENTRIES * (255 + 8) + 160 + 8) as u64;
const PATH_BUDGET: usize = 1 << 20;

// Preorder: tag, permission bits (u16 LE), basename length (u8), raw basename.
// F adds a u32 LE length and the bytes. E alone closes a directory.
struct Encoder<W> {
    out: W,
    lengths: Vec<usize>,
    remaining: usize,
}

impl<W: Write> Encoder<W> {
    fn entry(&mut self, tag: u8, name: &OsStr, meta: &Metadata) -> io::Result<()> {
        let name = name.as_bytes();
        let len = u8::try_from(name.len()).map_err(|_| corrupt())?;
        let path_len = self.lengths.last().copied().unwrap_or(0) + name.len() + 1;
        self.remaining = self.remaining.checked_sub(path_len).ok_or_else(corrupt)?;
        if tag == b'D' {
            self.lengths.push(path_len);
        }
        self.out.write_all(&[tag])?;
        self.out
            .write_all(&((meta.mode() & 0o777) as u16).to_le_bytes())?;
        self.out.write_all(&[len])?;
        self.out.write_all(name)
    }
}

impl<W: Write> import::Sink for Encoder<W> {
    fn enter(&mut self, name: &OsStr, meta: &Metadata) -> io::Result<()> {
        self.entry(b'D', name, meta)
    }

    fn leave(&mut self) -> io::Result<()> {
        self.lengths.pop();
        self.out.write_all(b"E")
    }

    fn file(&mut self, name: &OsStr, meta: &Metadata, input: &mut dyn Read) -> io::Result<()> {
        self.entry(b'F', name, meta)?;
        self.out.write_all(&(meta.len() as u32).to_le_bytes())?;
        if io::copy(input, &mut self.out)? != meta.len() {
            return Err(corrupt());
        }
        Ok(())
    }
}

pub(super) fn matches<'a>(
    source: &'a import::Source,
    image: impl Read,
) -> io::Result<Option<import::Pending<'a>>> {
    let mut encoder = Encoder {
        out: Vec::new(),
        lengths: Vec::new(),
        remaining: PATH_BUDGET,
    };
    let pending = source.walk(&mut encoder)?;
    Ok(diff::equal(image, encoder.out.as_slice())?.then_some(pending))
}

// Missing on pre-history imports. Never treat a dangling link as empty history.
fn present(history: &Path) -> io::Result<bool> {
    match history.symlink_metadata() {
        Ok(_) => {
            validate_root(history)?;
            Ok(true)
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(e),
    }
}

// Called with the exclusive service lock, before binding the socket. Never
// promote an abandoned file, even if interrupted just before rename.
pub(super) fn recover(dir: &Path) -> io::Result<()> {
    validate_root(dir)?;
    let history = dir.join("history");
    if present(&history)? {
        match fs::remove_file(history.join(STAGE)) {
            Ok(()) => File::open(history)?.sync_all()?,
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

// Reserve only small, eligible images for automated edits. Retain the
// original pins until the checkpoint rename so the budget cannot drift.
pub(super) fn preflight(
    source: &import::Source,
    edit: crate::execution::Edit,
) -> io::Result<import::Pending<'_>> {
    let mut encoder = Encoder {
        out: Vec::new(),
        lengths: Vec::new(),
        remaining: PATH_BUDGET,
    };
    let pending = source.walk(&mut encoder)?;
    if encoder.out.len() > 1 << 20 {
        return Err(corrupt());
    }
    let inputs = diff::inputs(encoder.out.as_slice(), edit)?;
    for (change, input) in edit.changes().iter().zip(inputs) {
        change.span(&input).ok_or_else(corrupt)?;
    }
    pending.check()?;
    Ok(pending)
}

pub(super) fn save(
    state: &State,
    seq: usize,
    events: &super::events::Journal,
    job: Option<&str>,
    check: impl FnOnce() -> io::Result<()>,
) -> io::Result<String> {
    let dir = &state.dir;
    let source = state.source()?;
    let history = dir.join("history");
    if !present(&history)? {
        import::private_dir(&history)?;
        validate_root(&history)?;
    }
    File::open(dir)?.sync_all()?;
    let parent = File::open(&history)?;
    let rev = fresh_id()?;
    let Some((row, _)) = events.publication(
        "snapshot",
        &state.id,
        &rev,
        &format!(
            " input={}{}",
            state.head,
            job.map_or(String::new(), |id| format!(" job_id={id}"))
        ),
        &parent,
        || capture_checked(&source, state, &history, &rev, seq, check),
    )?
    else {
        return Ok("commit_unknown\n".into());
    };
    Ok(format!("{row}ok\n"))
}

pub(super) fn capture<'a>(
    source: &'a import::Source,
    state: &State,
    history: &Path,
    rev: &str,
    seq: usize,
) -> io::Result<(String, import::Pending<'a>)> {
    capture_checked(source, state, history, rev, seq, || Ok(()))
}

fn capture_checked<'a>(
    source: &'a import::Source,
    state: &State,
    history: &Path,
    rev: &str,
    seq: usize,
    check: impl FnOnce() -> io::Result<()>,
) -> io::Result<(String, import::Pending<'a>)> {
    let id = &state.id;
    let head = &state.head;
    let target = history.join(rev);
    if state.known_head(rev) || target.try_exists()? || seq > LIMIT {
        return Err(corrupt());
    }
    let time = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_err(io::Error::other)?
        .as_millis();
    let row = format!("snapshot {id} {rev} {head} {seq} {time}\n");
    let stage = history.join(STAGE);
    let file = import::private_file(&stage)?;
    let publish = || {
        let mut encoder = Encoder {
            out: BufWriter::new(file),
            lengths: Vec::new(),
            remaining: PATH_BUDGET,
        };
        encoder.out.write_all(row.as_bytes())?;
        encoder.out.write_all(&0u64.to_le_bytes())?;
        let pending = source.walk(&mut encoder)?;
        let size = encoder.out.stream_position()?;
        encoder.out.seek(SeekFrom::Start(row.len() as u64))?;
        encoder.out.write_all(&size.to_le_bytes())?;
        encoder.out.flush()?;
        let file = encoder.out.get_ref();
        file.set_permissions(Permissions::from_mode(0o400))?;
        file.sync_all()?;
        pending.check()?;
        check()?;
        fs::rename(&stage, target)?;
        Ok((row, pending))
    };
    match publish() {
        Ok(pair) => Ok(pair),
        Err(err) => {
            fs::remove_file(stage)?;
            Err(err)
        }
    }
}

pub(super) fn catalog(state: &State) -> io::Result<BTreeMap<usize, String>> {
    let dir = &state.dir;
    let id = &state.id;
    let mut rows = BTreeMap::new();
    let history = dir.join("history");
    if !present(&history)? {
        if !state.changes.is_empty() {
            return Err(corrupt());
        }
        return Ok(rows);
    }
    let uid = history.metadata()?.uid();
    for item in fs::read_dir(history)? {
        let item = item?;
        let rev = item.file_name().into_string().map_err(|_| corrupt())?;
        let meta = item.metadata()?;
        if !valid_id(&rev)
            || !meta.is_file()
            || meta.uid() != uid
            || meta.nlink() != 1
            || meta.mode() & 0o777 != 0o400
            || meta.len() > MAX_IMAGE
        {
            return Err(corrupt());
        }
        let mut file = BufReader::new(File::open(item.path())?);
        let mut row = String::new();
        file.by_ref().take(160).read_line(&mut row)?;
        let mut size = [0; 8];
        file.read_exact(&mut size)?;
        if u64::from_le_bytes(size) != meta.len() {
            return Err(corrupt());
        }
        let prefix = format!("snapshot {id} {rev} ");
        let (head, rest) = row
            .strip_prefix(&prefix)
            .and_then(|s| s.split_once(' '))
            .ok_or_else(corrupt)?;
        if !state.known_head(head) {
            return Err(corrupt());
        }
        let (seq, time) = rest
            .strip_suffix('\n')
            .and_then(|s| s.split_once(' '))
            .ok_or_else(corrupt)?;
        let seq = seq.parse::<usize>().map_err(|_| corrupt())?;
        time.parse::<u64>().map_err(|_| corrupt())?;
        if !(1..=LIMIT).contains(&seq) || rows.insert(seq, row).is_some() {
            return Err(corrupt());
        }
    }
    if rows.keys().copied().ne(1..=rows.len()) {
        return Err(corrupt());
    }
    // Backups terminate each head's contiguous run of snapshots.
    let mut changes = state.changes.iter().peekable();
    for row in rows.values() {
        let mut fields = row.split(' ').skip(2);
        let rev = fields.next().ok_or_else(corrupt)?;
        let expected = changes.peek().map_or(&state.head, |(old, _)| old);
        if fields.next() != Some(expected) {
            return Err(corrupt());
        }
        if changes.peek().is_some_and(|(_, saved)| saved == rev) {
            changes.next();
        }
    }
    if changes.next().is_some() {
        return Err(corrupt());
    }
    Ok(rows)
}

pub(super) fn body(dir: &Path, rev: &str, row: &str) -> io::Result<BufReader<File>> {
    let mut file = File::open(dir.join("history").join(rev))?;
    file.seek(SeekFrom::Start(row.len() as u64 + 8))?;
    Ok(BufReader::new(file))
}

pub(super) fn image(state: &State, rev: &str) -> io::Result<Option<(BufReader<File>, String)>> {
    for row in catalog(state)?.values() {
        let mut fields = row.split(' ').skip(2);
        if fields.next() == Some(rev) {
            return Ok(Some((
                body(&state.dir, rev, row)?,
                fields.next().ok_or_else(corrupt)?.into(),
            )));
        }
    }
    Ok(None)
}

pub(super) fn materialize(input: impl Read, dest: &Path) -> io::Result<()> {
    diff::materialize(input, dest)
}

pub(super) fn request(
    state: &State,
    op: &str,
    args: &str,
    events: &super::events::Journal,
) -> io::Result<String> {
    let rows = catalog(state)?;
    let dir = &state.dir;
    match op {
        "history" => Ok(rows.into_values().collect::<String>() + "ok\n"),
        "snapshot" if args == state.head => save(state, rows.len() + 1, events, None, || Ok(())),
        "snapshot" if state.known_head(args) => Ok("stale_revision\n".into()),
        "diff" => {
            let (from, to) = args.split_once(' ').ok_or_else(corrupt)?;
            let receipt = |rev: &str| rows.values().find(|row| row.split(' ').nth(2) == Some(rev));
            let (Some(a), Some(b)) = (receipt(from), receipt(to)) else {
                return Ok("forbidden\n".into());
            };
            diff::compare(body(dir, from, a)?, body(dir, to, b)?)
        }
        _ => Ok("forbidden\n".into()),
    }
}
