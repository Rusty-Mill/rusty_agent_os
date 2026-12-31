//! Owner-only revision operations. Authority never comes from the tree.
use super::{LIMIT, STAGE, Store, corrupt, fresh_id, history, valid_id};
use crate::{config::validate_root, import};
use std::ffi::{CString, c_char};
use std::fs::{self, File, Permissions};
use std::io::{self, BufReader, Read, Seek, SeekFrom, Write};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};

// Saved directories can be read-only. Only relax modes inside the private
// abandoned stage, never through a link or on a shared file.
pub(super) fn discard(stage: &Path) -> io::Result<()> {
    fn writable(path: &Path) -> io::Result<()> {
        fs::set_permissions(path, Permissions::from_mode(0o700))?;
        let dir = File::open(path)?;
        for entry in fs::read_dir(import::handle(&dir))? {
            let entry = entry?;
            if entry.file_type()?.is_dir() {
                writable(&entry.path())?;
            }
        }
        Ok(())
    }
    writable(stage)?;
    fs::remove_dir_all(stage)
}

fn exchange(parent: &File, id: &str) -> io::Result<()> {
    unsafe extern "C" {
        fn renameat2(a: i32, old: *const c_char, b: i32, new: *const c_char, flags: u32) -> i32;
    }
    const RENAME_EXCHANGE: u32 = 2;
    let fd = parent.as_raw_fd();
    let old = CString::new(STAGE)?;
    let new = CString::new(id)?;
    // SAFETY: both strings and the pinned directory live through the syscall.
    if unsafe { renameat2(fd, old.as_ptr(), fd, new.as_ptr(), RENAME_EXCHANGE) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

fn record(path: &Path, row: &str) -> io::Result<()> {
    let mut file = import::private_file(path)?;
    file.write_all(row.as_bytes())?;
    file.set_permissions(Permissions::from_mode(0o400))?;
    file.sync_all()
}

fn read_record(path: &Path) -> io::Result<String> {
    let meta = path.symlink_metadata()?;
    if !meta.is_file()
        || meta.uid() != path.parent().ok_or_else(corrupt)?.metadata()?.uid()
        || meta.nlink() != 1
        || meta.mode() & 0o777 != 0o400
        || meta.len() > 224
    {
        return Err(corrupt());
    }
    fs::read_to_string(path)
}

fn fields(row: &str) -> io::Result<Vec<&str>> {
    let values = row
        .strip_suffix('\n')
        .ok_or_else(corrupt)?
        .split(' ')
        .collect::<Vec<_>>();
    if values.iter().skip(1).any(|s| !valid_id(s)) {
        return Err(corrupt());
    }
    Ok(values)
}

struct Origin {
    parent: String,
    head: String,
    checkpoint: String,
}

pub(super) struct State {
    pub dir: PathBuf,
    pub id: String,
    name: String,
    origin: Option<Origin>,
    pub head: String,
    pub evidence: String,
    // Previous heads and their final (automatic) snapshots in commit order.
    pub changes: Vec<(String, String)>,
}

impl State {
    pub fn read(
        dir: PathBuf,
        id: &str,
        initial: &str,
        name: &str,
        binding: &[&str],
    ) -> io::Result<Self> {
        let mut state = Self {
            dir,
            id: id.into(),
            name: name.into(),
            origin: None,
            head: initial.into(),
            evidence: String::new(),
            changes: Vec::new(),
        };
        let mut count = 0;
        for item in fs::read_dir(&state.dir)? {
            let item = item?;
            match item.file_name().to_str() {
                Some("tree" | "receipt" | "history") => (),
                Some("branch") => {
                    let row = read_record(&item.path())?;
                    match fields(&row)?.as_slice() {
                        ["branch", child, first, parent, head, checkpoint]
                            if *child == id && *first == initial && *parent != id =>
                        {
                            state.origin = Some(Origin {
                                parent: (*parent).into(),
                                head: (*head).into(),
                                checkpoint: (*checkpoint).into(),
                            });
                            state.evidence = row;
                        }
                        _ => return Err(corrupt()),
                    }
                }
                Some(s) if s.starts_with("change-") && count < LIMIT => count += 1,
                // Never silently discard an unknown private object on exchange.
                _ => return Err(corrupt()),
            }
        }
        for i in 1..=count {
            let row = read_record(&state.dir.join(format!("change-{i}")))?;
            match fields(&row)?.as_slice() {
                [
                    op @ ("restore" | "promote"),
                    target,
                    old,
                    new,
                    saved,
                    source,
                    _,
                ] if *target == id
                    && *old == state.head
                    && (*source == id) == (*op == "restore")
                    && !state.known_head(new) =>
                {
                    state.changes.push((state.head, (*saved).into()));
                    state.head = (*new).into();
                    state.evidence.push_str(&row);
                }
                _ => return Err(corrupt()),
            }
        }
        // Anchor both ends of the chain. Otherwise losing the last event
        // could make an old promotion appear current again.
        let branched = state.origin.is_some();
        match binding {
            [] if !branched && count == 0 => Ok(state), // original import format
            [kind @ ("branch" | "import"), current]
                if (*kind == "branch") == branched && *current == state.head =>
            {
                Ok(state)
            }
            _ => Err(corrupt()),
        }
    }

    pub fn known_head(&self, id: &str) -> bool {
        self.head == id || self.changes.iter().any(|(old, _)| old == id)
    }

    pub fn source(&self) -> io::Result<import::Source> {
        let tree = self.dir.join("tree");
        validate_root(&tree)?;
        import::Source::register(&self.dir, tree)
    }

    pub fn row(&self) -> String {
        format!("workspace {} {} {}\n", self.id, self.head, self.name)
    }

    // The daemon is the sole writer. Link only verified service records into
    // the replacement, never live files. Restart unlinks the other generation
    // before serving requests (including the single-link metadata checks).
    fn retain(&self, stage: &Path, new: &str) -> io::Result<usize> {
        let rows = history::catalog(self)?;
        if rows.len() == LIMIT {
            return Err(corrupt());
        }
        if self.origin.is_some() {
            fs::hard_link(self.dir.join("branch"), stage.join("branch"))?;
        }
        for i in 1..=self.changes.len() {
            let file = format!("change-{i}");
            fs::hard_link(self.dir.join(&file), stage.join(file))?;
        }
        let history = stage.join("history");
        import::private_dir(&history)?;
        for row in rows.values() {
            let rev = row.split(' ').nth(2).ok_or_else(corrupt)?;
            fs::hard_link(self.dir.join("history").join(rev), history.join(rev))?;
        }
        let initial = self.changes.first().map_or(&self.head, |(head, _)| head);
        let kind = if self.origin.is_some() {
            "branch"
        } else {
            "import"
        };
        let mut receipt = import::private_file(&stage.join("receipt"))?;
        writeln!(
            receipt,
            "workspace {} {initial} {} {kind} {new}",
            self.id, self.name
        )?;
        receipt.sync_all()?;
        Ok(rows.len() + 1)
    }
}

struct Promotion<'a> {
    child: &'a str,
    review_run: Option<&'a str>,
    pending: import::Pending<'a>,
    baseline: BufReader<File>,
}

pub(super) struct Review<'a> {
    pub run: &'a str,
    pub target: &'a str,
    pub checkpoint: &'a str,
}

impl Store {
    pub(super) fn branch(&self, state: &State, rev: &str) -> io::Result<String> {
        self.branch_with(state, rev, None)
    }
    pub(super) fn branch_with(
        &self,
        state: &State,
        rev: &str,
        edit: Option<&super::runs::Candidate<'_>>,
    ) -> io::Result<String> {
        let Some((input, base)) = history::image(state, rev)? else {
            return Ok("forbidden\n".into());
        };
        self.create(
            &state.name,
            Some((&state.id, rev)),
            edit,
            |stage, child, first| {
                history::materialize(input, &stage.join("tree"))?;
                record(
                    &stage.join("branch"),
                    &format!("branch {child} {first} {} {base} {rev}\n", state.id),
                )?;
                Ok(None)
            },
        )
    }

    pub(super) fn restore(&self, state: &State, args: &str) -> io::Result<String> {
        let (head, rev) = args.split_once(' ').ok_or_else(corrupt)?;
        let Some((input, _)) = history::image(state, rev)? else {
            return Ok("forbidden\n".into());
        };
        if !state.known_head(head) {
            return Ok("forbidden\n".into());
        }
        if head != state.head {
            return Ok("stale_revision\n".into());
        }
        self.replace(state, input, rev, None)
    }

    pub(super) fn promote(
        &self,
        parent: &State,
        child: &str,
        rev: &str,
        review: Option<Review<'_>>,
    ) -> io::Result<String> {
        if child == parent.id
            || self.workspaces.join(child).symlink_metadata().is_err()
            || self
                .events
                .blocks_promotion(child, rev, review.as_ref().map(|r| r.run))?
        {
            return Ok("forbidden\n".into());
        }
        let branch = self.state(child)?;
        let Some(origin) = &branch.origin else {
            return Ok("forbidden\n".into());
        };
        if origin.parent != parent.id {
            return Ok("forbidden\n".into());
        }
        let Some((baseline, head)) = history::image(parent, &origin.checkpoint)? else {
            return Err(corrupt());
        };
        let Some((mut input, candidate)) = history::image(&branch, rev)? else {
            return Ok("forbidden\n".into());
        };
        if origin.head != head {
            return Err(corrupt());
        }
        if let Some(review) = &review {
            if origin.checkpoint != review.checkpoint {
                return Err(corrupt());
            }
            if head != review.target {
                return Ok("stale_revision\n".into());
            }
        }
        if head != parent.head || candidate != branch.head {
            return Ok("stale_revision\n".into());
        }
        let source = branch.source()?;
        let start = input.stream_position()?;
        let Some(pending) = history::matches(&source, &mut input)? else {
            return Ok("stale_revision\n".into());
        };
        input.seek(SeekFrom::Start(start))?;
        self.replace(
            parent,
            input,
            rev,
            Some(Promotion {
                child,
                review_run: review.map(|review| review.run),
                pending,
                baseline,
            }),
        )
    }

    fn replace(
        &self,
        state: &State,
        input: impl Read,
        rev: &str,
        mut promotion: Option<Promotion<'_>>,
    ) -> io::Result<String> {
        let parent = File::open(&self.workspaces)?;
        let stage = self.workspaces.join(STAGE);
        let id = &state.id;
        let new = fresh_id()?;
        let saved = fresh_id()?;
        let source = state.source()?;
        import::private_dir(&stage)?;
        let publish = || {
            let seq = state.retain(&stage, &new)?;
            let history = stage.join("history");
            let (row, pending) = history::capture(&source, state, &history, &saved, seq)?;
            let (op, from) = if let Some(plan) = &mut promotion {
                let live = history::body(&stage, &saved, &row)?;
                if !history::diff::equal(live, &mut plan.baseline)? {
                    return Ok(Some(false));
                }
                ("promote", plan.child)
            } else {
                ("restore", id.as_str())
            };
            File::open(&history)?.sync_all()?;
            history::materialize(input, &stage.join("tree"))?;
            let event = format!("{op} {id} {} {new} {saved} {from} {rev}\n", state.head);
            record(
                &stage.join(format!("change-{}", state.changes.len() + 1)),
                &event,
            )?;
            File::open(&stage)?.sync_all()?;
            let mut details = format!(" input={} checkpoint={rev} backup={saved}", state.head);
            if op == "promote" {
                details.push_str(&format!(" child={from}"));
            }
            if let Some(run) = promotion.as_ref().and_then(|plan| plan.review_run) {
                details.push_str(&format!(" review_run={run}"));
            }
            self.events
                .publication(op, id, &new, &details, &parent, || {
                    if let Some(plan) = promotion {
                        plan.pending.check()?;
                    }
                    pending.check()?;
                    exchange(&parent, id)?;
                    Ok(true)
                })
        };
        match publish() {
            Ok(Some(true)) => (),
            Ok(None) => return Ok("commit_unknown\n".into()),
            Ok(Some(false)) => {
                discard(&stage)?;
                return Ok("stale_revision\n".into());
            }
            Err(e) => {
                discard(&stage)?;
                return Err(e);
            }
        }
        // Commit point passed. A failed sync or cleanup is not a rejection.
        if discard(&stage).and_then(|_| parent.sync_all()).is_err() {
            return Ok("commit_unknown\n".into());
        }
        Ok(format!("workspace {id} {new} {}\nok\n", state.name))
    }
}
