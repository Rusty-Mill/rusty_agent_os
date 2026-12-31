//! Service-private store. Limited agent requests go through runs::Controller.
use crate::{config::validate_root, import};
use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

pub(crate) mod events;
mod history;
mod revision;
pub(crate) mod runs;

const LIMIT: usize = 512;
const STAGE: &str = ".import";
pub const RESPONSE_LIMIT: usize = 224 * (LIMIT + 1) + 16;
// Two 1 MiB path budgets, triple expansion for %HH, plus record delimiters.
pub const DIFF_LIMIT: usize = 7 << 20;

fn valid_source(name: &str) -> bool {
    (1..=32).contains(&name.len())
        && name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
}

fn valid_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

fn fresh_id() -> io::Result<String> {
    let mut bytes = [0; 16];
    File::open("/dev/urandom")?.read_exact(&mut bytes)?;
    Ok(format!("{:032x}", u128::from_le_bytes(bytes)))
}

pub fn valid_command(command: &str) -> bool {
    if runs::valid(command) {
        return true;
    }
    match command.split_once(' ') {
        Some(("create", name)) => valid_source(name),
        Some(("events", args)) => args.split_once(' ').is_some_and(|(id, after)| {
            valid_id(id)
                && after.len() <= 20
                && after.bytes().all(|b| b.is_ascii_digit())
                && after.parse::<u64>().is_ok()
        }),
        Some(("inspect" | "history" | "evidence", id)) => valid_id(id),
        Some(("diff" | "restore" | "promote", args)) => {
            let mut ids = args.split(' ');
            (0..3).all(|_| ids.next().is_some_and(valid_id)) && ids.next().is_none()
        }
        Some(("snapshot" | "branch", args)) => args
            .split_once(' ')
            .is_some_and(|(id, head)| valid_id(id) && valid_id(head)),
        None => command == "list",
        _ => false,
    }
}

pub struct Store {
    approved: HashMap<String, import::Source>,
    workspaces: PathBuf,
    pub(crate) events: std::sync::Arc<events::Journal>,
}

fn corrupt() -> io::Error {
    io::Error::other("invalid workspace store")
}

impl Store {
    pub fn open(root: &Path) -> io::Result<Self> {
        let workspaces = root.join("workspaces");
        if !workspaces.try_exists()? {
            import::private_dir(&workspaces)?;
            File::open(root)?.sync_all()?;
        }
        validate_root(&workspaces)?;
        // Only this service writes the private store. A crash before rename
        // can leave the reserved staging directory, never a published ID.
        let abandoned = workspaces.join(STAGE);
        match abandoned.symlink_metadata() {
            Ok(_) => {
                validate_root(&abandoned)?;
                revision::discard(&abandoned)?;
                File::open(&workspaces)?.sync_all()?;
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e),
        }
        let mut approved = HashMap::new();
        let registry = root.join("approved");
        if validate_root(&registry).is_ok() {
            for item in fs::read_dir(registry)? {
                let item = item?;
                if let Ok(name) = item.file_name().into_string()
                    && valid_source(&name)
                    && let Ok(source) = import::Source::register(root, item.path())
                {
                    approved.insert(name, source);
                }
            }
        }
        let store = Self {
            approved,
            workspaces,
            events: std::sync::Arc::new(events::Journal::open(root)?),
        };
        for id in store.ids()? {
            history::recover(&store.workspaces.join(id))?;
        }
        store.events.reconcile(&store)?;
        Ok(store)
    }

    fn inspect(&self, id: &str) -> io::Result<String> {
        let state = self.state(id)?;
        validate_root(&self.workspaces.join(id).join("tree"))?;
        Ok(state.row())
    }

    fn state(&self, id: &str) -> io::Result<revision::State> {
        let dir = self.workspaces.join(id);
        validate_root(&dir)?;
        let record = dir.join("receipt");
        let meta = record.symlink_metadata()?;
        if !meta.is_file()
            || meta.nlink() != 1
            || meta.uid() != dir.metadata()?.uid()
            || meta.len() > 160
            || meta.mode() & 0o777 != 0o600
        {
            return Err(corrupt());
        }
        let row = fs::read_to_string(record)?;
        let fields: Vec<_> = row
            .strip_suffix('\n')
            .ok_or_else(corrupt)?
            .split(' ')
            .collect();
        match fields.as_slice() {
            ["workspace", wid, head, name, binding @ ..]
                if *wid == id && valid_id(head) && valid_source(name) =>
            {
                revision::State::read(dir, id, head, name, binding)
            }
            _ => Err(corrupt()),
        }
    }

    fn ids(&self) -> io::Result<Vec<String>> {
        let mut ids = Vec::new();
        for entry in fs::read_dir(&self.workspaces)? {
            let id = entry?.file_name().into_string().map_err(|_| corrupt())?;
            if !valid_id(&id) || ids.len() == LIMIT {
                return Err(corrupt());
            }
            ids.push(id);
        }
        ids.sort_unstable();
        Ok(ids)
    }

    fn create<'a>(
        &self,
        name: &str,
        origin: Option<(&str, &str)>,
        edit: Option<&runs::Candidate<'_>>,
        prepare: impl FnOnce(&Path, &str, &str) -> io::Result<Option<import::Pending<'a>>>,
    ) -> io::Result<String> {
        let ids = self.ids()?;
        let id = fresh_id()?;
        if ids.len() == LIMIT || ids.contains(&id) {
            return Err(corrupt());
        }
        let head = fresh_id()?;
        let row = format!("workspace {id} {head} {name}\n");
        let parent = File::open(&self.workspaces)?;
        let stage = self.workspaces.join(STAGE);
        import::private_dir(&stage)?;
        let publish = || {
            let pending = prepare(&stage, &id, &head)?;
            let mut file = import::private_file(&stage.join("receipt"))?;
            if stage.join("branch").try_exists()? {
                writeln!(file, "workspace {id} {head} {name} branch {head}")?;
            } else {
                file.write_all(row.as_bytes())?;
            }
            file.sync_all()?;
            if let Some(edit) = edit {
                edit.capture(&stage, &id, &head, name)?;
            }
            File::open(&stage)?.sync_all()?;
            let (op, mut details) = match origin {
                Some((parent, rev)) => ("branch", format!(" parent={parent} checkpoint={rev}")),
                None => ("create", format!(" source={name}")),
            };
            if let Some(edit) = edit {
                details.push_str(&edit.details());
            }
            self.events
                .publication(op, &id, &head, &details, &parent, || {
                    if let Some(pending) = pending {
                        pending.check()?;
                    }
                    if let Some(edit) = edit {
                        edit.check()?;
                    }
                    fs::rename(&stage, self.workspaces.join(&id))
                })
        };
        match publish() {
            Ok(Some(())) => (),
            Ok(None) => return Ok("commit_unknown\n".into()),
            Err(error) => {
                revision::discard(&stage)?;
                return Err(error);
            }
        }
        Ok(format!("{row}ok\n"))
    }

    fn perform(&self, command: &str) -> io::Result<String> {
        validate_root(&self.workspaces)?;
        match command.split_once(' ') {
            Some(("create", name)) => {
                let Some(source) = self.approved.get(name).filter(|s| s.check().is_ok()) else {
                    return Ok("forbidden\n".into());
                };
                self.create(name, None, None, |stage, _, _| {
                    source.copy(&stage.join("tree")).map(Some)
                })
            }
            Some(("inspect", id)) => {
                if self.workspaces.join(id).symlink_metadata().is_err() {
                    return Ok("forbidden\n".into());
                }
                Ok(format!("{}ok\n", self.inspect(id)?))
            }
            Some((
                op @ ("history" | "snapshot" | "diff" | "branch" | "evidence" | "restore"
                | "promote" | "events"),
                args,
            )) => {
                let (id, rest) = args.split_once(' ').unwrap_or((args, ""));
                let dir = self.workspaces.join(id);
                if dir.symlink_metadata().is_err() {
                    return Ok("forbidden\n".into());
                }
                let state = self.state(id)?;
                match op {
                    "events" => self.events.page(id, rest.parse().map_err(|_| corrupt())?),
                    "branch" => self.branch(&state, rest),
                    "evidence" => Ok(state.evidence + "ok\n"),
                    "restore" => self.restore(&state, rest),
                    "promote" => {
                        let (child, rev) = rest.split_once(' ').ok_or_else(corrupt)?;
                        self.promote(&state, child, rev, None)
                    }
                    _ => history::request(&state, op, rest, &self.events),
                }
            }
            None if command == "list" => {
                let mut result = String::new();
                for id in self.ids()? {
                    result.push_str(&self.inspect(&id)?);
                }
                result.push_str("ok\n");
                Ok(result)
            }
            _ => Ok("invalid_request\n".into()),
        }
    }

    pub fn unauthenticated(&self) -> &'static [u8] {
        if self.events.deny("unknown", None, "unauthenticated").is_ok() {
            b"unauthenticated\n"
        } else {
            b"enforcement_unavailable\n"
        }
    }

    fn denied(&self, op: &str, target: Option<&str>, result: &str) -> String {
        if self.events.deny(op, target, result).is_ok() {
            format!("{result}\n")
        } else {
            "enforcement_unavailable\n".into()
        }
    }

    pub fn request(&self, data: &[u8]) -> String {
        if self.events.ready().is_err() {
            return "enforcement_unavailable\n".into();
        }
        match std::str::from_utf8(data) {
            Ok(command) if valid_command(command) => {
                let reply = self
                    .perform(command)
                    .unwrap_or_else(|_| "enforcement_unavailable\n".into());
                let op = command.split(' ').next().unwrap();
                match reply.as_str() {
                    "stale_revision\n" => {
                        self.denied(op, command.split(' ').nth(1), "stale_revision")
                    }
                    "forbidden\n" | "invalid_request\n" | "enforcement_unavailable\n" => {
                        self.denied(op, None, reply.trim_end())
                    }
                    _ => reply,
                }
            }
            _ => self.denied("unknown", None, "invalid_request"),
        }
    }
}
