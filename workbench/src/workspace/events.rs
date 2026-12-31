//! Protected daemon journal. Only service-derived facts, never raw protocol bytes.
// Crate-only integration point for the separate job supervisor (#2048).
#[cfg_attr(not(test), allow(dead_code))]
pub(crate) mod jobs;
#[cfg(test)]
mod tests;
use super::{corrupt, fresh_id, valid_id};
use crate::{config::validate_root, import};
use std::collections::HashMap;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::SystemTime;

const MAX_LOG: u64 = 64 << 20;
const INITIAL_HASH: u64 = 14695981039346656037;
const MAX_ROW: usize = 1024;
const PAGE: usize = 64;
const LOG: &str = "events.log";
const HEAD: &str = "events.head";
const MARKER: &str = "events.v1";
const STAGE: &str = ".events.head";

// Detect accidental damage, not tampering by a trusted administrator.
fn checksum(initial: u64, bytes: &[u8]) -> u64 {
    bytes.iter().fold(initial, |h, b| {
        (h ^ u64::from(*b)).wrapping_mul(1099511628211)
    })
}

fn private(root: &Path, name: &str) -> io::Result<fs::Metadata> {
    let meta = root.join(name).symlink_metadata()?;
    if !meta.is_file()
        || meta.uid() != root.metadata()?.uid()
        || meta.nlink() != 1
        || meta.mode() & 0o7777 != 0o600
    {
        return Err(corrupt());
    }
    Ok(meta)
}

fn now() -> io::Result<u128> {
    Ok(SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_err(io::Error::other)?
        .as_millis())
}

pub(crate) struct Journal(Mutex<Log>);
struct Log {
    root: PathBuf,
    file: File,
    len: u64,
    hash: u64,
    rows: HashMap<String, Vec<String>>,
    runs: HashMap<String, jobs::Run>,
    failed: bool,
    pending: Option<String>,
}

fn field<'a>(row: &'a str, key: &str) -> io::Result<&'a str> {
    row.split_ascii_whitespace()
        .find_map(|s| s.strip_prefix(key))
        .ok_or_else(corrupt)
}

impl Log {
    fn complete(&mut self, committed: bool) -> io::Result<()> {
        let pending = self.pending.as_deref().ok_or_else(corrupt)?;
        let wid = field(pending, "target=")?;
        let prefix = if committed {
            let seq = self.rows.get(wid).map_or(0, Vec::len) + 1;
            format!("workspace={wid} seq={seq} result=committed")
        } else {
            "private result=aborted".to_owned()
        };
        let binding = pending.split_once(" subject=").ok_or_else(corrupt)?.1;
        let row = format!("{prefix} time_ms={} subject={binding}", now()?);
        self.append(&row)
    }

    fn anchor(&self) -> String {
        format!("v1 {} {}\n", self.len, self.hash)
    }

    fn publish(&self) -> io::Result<()> {
        let stage = self.root.join(STAGE);
        let mut file = import::private_file(&stage)?;
        file.write_all(self.anchor().as_bytes())?;
        file.sync_all()?;
        fs::rename(stage, self.root.join(HEAD))?;
        File::open(&self.root)?.sync_all()
    }

    fn check(&self) -> io::Result<()> {
        validate_root(&self.root)?;
        let meta = private(&self.root, LOG)?;
        let pinned = self.file.metadata()?;
        if self.failed
            || (meta.dev(), meta.ino()) != (pinned.dev(), pinned.ino())
            || meta.len() != self.len
            || private(&self.root, MARKER)?.len() != 0
            || private(&self.root, HEAD)?.len() > 64
            || fs::read_to_string(self.root.join(HEAD))? != self.anchor()
        {
            return Err(corrupt());
        }
        Ok(())
    }

    fn index(&mut self, row: &str) -> io::Result<()> {
        // Publication holds this lock across both records and the rename.
        // Only the final record can be an unresolved prepare on restart.
        self.pending = row
            .starts_with("private result=prepared ")
            .then(|| row.to_owned());
        if row.starts_with("private ") {
            return Ok(());
        }
        let mut fields = row.split(' ');
        let wid = fields
            .next()
            .and_then(|s| s.strip_prefix("workspace="))
            .filter(|id| valid_id(id))
            .ok_or_else(corrupt)?;
        self.index_publication(row)?;
        let rows = self.rows.entry(wid.into()).or_default();
        if fields.next() != Some(format!("seq={}", rows.len() + 1).as_str()) {
            return Err(corrupt());
        }
        if row.split_ascii_whitespace().any(|s| s.starts_with("run=")) {
            jobs::index(&mut self.runs, wid, row)?;
        }
        rows.push(row.into());
        Ok(())
    }

    fn append(&mut self, row: &str) -> io::Result<()> {
        self.check()?;
        if row.len() > MAX_ROW
            || self.len + row.len() as u64 > MAX_LOG
            || !row.ends_with('\n')
            || row[..row.len() - 1].contains('\n')
        {
            return Err(corrupt());
        }
        self.failed = true;
        self.file.write_all(row.as_bytes())?;
        self.file.sync_all()?;
        self.len += row.len() as u64;
        self.hash = checksum(self.hash, row.as_bytes());
        self.publish()?;
        self.index(row)?;
        self.failed = false;
        Ok(())
    }
}

impl Journal {
    pub(super) fn open(root: &Path) -> io::Result<Self> {
        validate_root(root)?;
        let path = root.join(LOG);
        let head = root.join(HEAD);
        // No automatic reset if the installed journal has gone missing.
        // Check directory entries themselves, including dangling symlinks.
        let absent = |name: &str| {
            root.join(name)
                .symlink_metadata()
                .is_err_and(|e| e.kind() == io::ErrorKind::NotFound)
        };
        let initializing = absent(MARKER);
        if initializing {
            // Validate every remnant before changing anything. Only the
            // unpublished stage can be a partial write of the empty anchor.
            let empty = format!("v1 0 {INITIAL_HASH}\n");
            if (!absent(LOG) && private(root, LOG)?.len() != 0)
                || (!absent(HEAD)
                    && (private(root, HEAD)?.len() != empty.len() as u64
                        || fs::read(&head)? != empty.as_bytes()))
                || (!absent(STAGE)
                    && (private(root, STAGE)?.len() > empty.len() as u64
                        || !empty.as_bytes().starts_with(&fs::read(root.join(STAGE))?)))
            {
                return Err(corrupt());
            }
            if !absent(STAGE) {
                fs::remove_file(root.join(STAGE))?;
            }
            if absent(LOG) {
                import::private_file(&path)?;
            }
        } else if private(root, MARKER)?.len() != 0 {
            return Err(corrupt());
        }
        private(root, LOG)?;
        let mut log = Log {
            root: root.to_owned(),
            file: OpenOptions::new().append(true).read(true).open(path)?,
            len: 0,
            hash: INITIAL_HASH,
            rows: HashMap::new(),
            runs: HashMap::new(),
            failed: false,
            pending: None,
        };
        if initializing {
            // The marker is the installation commit point. publish() syncs
            // the empty anchor and both directory entries before it exists.
            log.file.sync_all()?;
            log.publish()?;
            import::private_file(&root.join(MARKER))?.sync_all()?;
            File::open(root)?.sync_all()?;
        }
        if private(root, HEAD)?.len() > 64 {
            return Err(corrupt());
        }
        let anchor = fs::read_to_string(head)?;
        let len = anchor
            .split_whitespace()
            .nth(1)
            .and_then(|s| s.parse::<u64>().ok())
            .filter(|n| *n <= MAX_LOG)
            .ok_or_else(corrupt)?;
        let mut data = String::new();
        (&log.file).take(len).read_to_string(&mut data)?;
        log.len = data.len() as u64;
        log.hash = checksum(log.hash, data.as_bytes());
        if anchor != log.anchor() || (!data.is_empty() && !data.ends_with('\n')) {
            return Err(corrupt());
        }
        for row in data.split_inclusive('\n') {
            log.index(row)?;
        }
        // A crash before the anchor rename can leave only an uncommitted suffix.
        if log.file.metadata()?.len() != len {
            log.file.set_len(len)?;
            log.file.sync_all()?;
        }
        if !absent(STAGE) {
            private(root, STAGE)?;
            fs::remove_file(root.join(STAGE))?;
        }
        log.check()?;
        Ok(Self(Mutex::new(log)))
    }

    // Some(value): commit confirmed. None: publication crossed the rename
    // but a barrier failed; freeze the journal and reconcile on restart.
    pub(super) fn publication<T>(
        &self,
        op: &str,
        wid: &str,
        revision: &str,
        details: &str,
        parent: &File,
        publish: impl FnOnce() -> io::Result<T>,
    ) -> io::Result<Option<T>> {
        let mut log = self.0.lock().map_err(|_| corrupt())?;
        if log.len + (2 * MAX_ROW) as u64 > MAX_LOG {
            return Err(corrupt());
        }
        let (subject, grant) = log.publication_actor(details)?;
        let prepare = format!(
            "private result=prepared time_ms={} subject={subject} grant={grant} request_id={} op={op} target={wid} kind=publication revision={revision}{details}\n",
            now()?,
            fresh_id()?
        );
        log.append(&prepare)?;
        let outcome = publish();
        if outcome.is_ok() && parent.sync_all().is_err() || log.complete(outcome.is_ok()).is_err() {
            log.failed = true;
            return outcome.map(|_| None);
        }
        outcome.map(Some)
    }

    pub(super) fn reconcile(&self, store: &super::Store) -> io::Result<()> {
        let mut log = self.0.lock().map_err(|_| corrupt())?;
        let Some(row) = log.pending.as_deref() else {
            return Ok(());
        };
        let wid = field(row, "target=")?;
        let revision = field(row, "revision=")?;
        if !valid_id(wid) || !valid_id(revision) {
            return Err(corrupt());
        }
        let committed = match field(row, "op=")? {
            "snapshot" => {
                let state = store.state(wid)?;
                let found = super::history::image(&state, revision)?.is_some();
                File::open(state.dir.join("history"))?.sync_all()?;
                found
            }
            "create" | "branch" if !store.workspaces.join(wid).try_exists()? => false,
            "create" | "branch" | "restore" | "promote" => store.state(wid)?.head == revision,
            _ => return Err(corrupt()),
        };
        File::open(&store.workspaces)?.sync_all()?;
        log.complete(committed)
    }

    pub(super) fn deny(&self, op: &str, target: Option<&str>, result: &str) -> io::Result<()> {
        let owner = (result != "unauthenticated").then_some("owner");
        self.audit_denial(owner, op, target, owner, None, result)
    }

    pub(super) fn policy(
        &self,
        op: &str,
        wid: &str,
        subject: &str,
        grant: &str,
        until: u128,
        tool: &str,
    ) -> io::Result<()> {
        let row = format!(
            "private request_id={} time_ms={} subject=owner op={op} target={wid} recipient={subject} grant={grant} tool={tool} until_ms={until} kind=decision result=allowed\n",
            fresh_id()?,
            now()?
        );
        self.0.lock().map_err(|_| corrupt())?.append(&row)
    }

    pub(super) fn audit_denial(
        &self,
        subject: Option<&str>,
        op: &str,
        target: Option<&str>,
        grant: Option<&str>,
        edit: Option<crate::execution::Edit>,
        result: &str,
    ) -> io::Result<()> {
        let subject = subject.map_or(String::new(), |id| format!(" subject={id}"));
        let target = target.map_or(String::new(), |id| format!(" target={id}"));
        let grant = grant.map_or(String::new(), |id| format!(" grant={id}"));
        let tool = edit.map_or(String::new(), |edit| format!(" tool={}", edit.tool()));
        let row = format!(
            "private request_id={} time_ms={}{subject} op={op}{target}{grant}{tool} kind=decision result={result}\n",
            fresh_id()?,
            now()?
        );
        self.0.lock().map_err(|_| corrupt())?.append(&row)
    }

    pub(crate) fn ready(&self) -> io::Result<()> {
        let log = self.0.lock().map_err(|_| corrupt())?;
        log.check()?;
        // Leave room for acceptance, checkpoint, dispatch, exit, the
        // two branch records and terminal resolution before new requests.
        if log.len + (10 * MAX_ROW) as u64 > MAX_LOG {
            return Err(corrupt());
        }
        Ok(())
    }

    pub(super) fn page(&self, wid: &str, after: u64) -> io::Result<String> {
        let log = self.0.lock().map_err(|_| corrupt())?;
        log.check()?;
        let rows = log.rows.get(wid).map_or(&[][..], Vec::as_slice);
        if after > rows.len() as u64 {
            return Ok("invalid_request\n".into());
        }
        let start = after as usize;
        let end = (start + PAGE).min(rows.len());
        Ok(format!("{}next {end}\nok\n", rows[start..end].concat()))
    }
}
