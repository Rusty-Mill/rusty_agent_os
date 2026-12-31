//! One authenticated command at a time. Grants disappear on restart.
use super::{Store, corrupt, fresh_id, valid_id};
use super::{history, valid_command};
use crate::OwnerKey;
use crate::execution::Edit;
use std::collections::HashMap;
use std::io;
use std::time::{Duration, Instant, SystemTime};
mod active;
mod candidate;
pub(super) use candidate::Candidate;

const UNAVAILABLE: &str = "enforcement_unavailable\n";
fn bounded(text: &str, max: u64) -> bool {
    text.len() <= 4
        && text.bytes().all(|b| b.is_ascii_digit())
        && text.parse::<u64>().is_ok_and(|v| (1..=max).contains(&v))
}
pub(super) fn valid(command: &str) -> bool {
    match command.splitn(5, ' ').collect::<Vec<_>>().as_slice() {
        [
            "grant" | "grant-usage" | "grant-comment" | "grant-pair" | "grant-version",
            id,
            ttl,
        ] => valid_id(id) && bounded(ttl, 3600),
        [
            "revoke" | "status-run" | "result" | "preview" | "cancel",
            id,
        ] => valid_id(id),
        ["run", wid, head, wall, rest @ ..] => {
            valid_id(wid)
                && valid_id(head)
                && bounded(wall, 5000)
                && rest.first().is_none_or(|text| {
                    Edit::Comment(None).bind(Some(text)).is_some()
                        || Edit::Pair(None).bind(Some(text)).is_some()
                        || Edit::Version(None).bind(Some(text)).is_some()
                })
        }
        ["accept" | "reject", run, target, output] => {
            [run, target, output].into_iter().all(|id| valid_id(id))
        }
        ["scope"] => true,
        _ => false,
    }
}

#[derive(Clone, Copy)]
struct Authorized<'a> {
    grant: &'a Grant,
    edit: Edit,
}

struct Grant {
    edit: Edit,
    remaining: std::cell::Cell<u8>,
    subject: String,
    id: String,
    key: OwnerKey,
    expires: Instant,
    until: SystemTime,
}
impl Grant {
    fn live(&self) -> bool {
        Instant::now() < self.expires && SystemTime::now() < self.until
    }
    fn audit(&self, store: &Store, op: &str, wid: &str) -> io::Result<()> {
        let until = self
            .until
            .duration_since(SystemTime::UNIX_EPOCH)
            .map_err(io::Error::other)?
            .as_millis();
        store
            .events
            .policy(op, wid, &self.subject, &self.id, until, self.edit.tool())
    }
}

#[derive(Default)]
pub(crate) struct Controller {
    grants: HashMap<String, Grant>,
    active: Option<active::Active>,
    pub(crate) quarantine: bool,
}
impl Controller {
    pub fn owner(&mut self, store: &Store, data: &[u8], owner: &OwnerKey) -> String {
        self.manage(store, data, owner)
            .unwrap_or_else(|_| UNAVAILABLE.into())
    }
    fn manage(&mut self, store: &Store, data: &[u8], owner: &OwnerKey) -> io::Result<String> {
        self.ready(store)?;
        let command = std::str::from_utf8(data).unwrap_or_default();
        if !valid(command) {
            let op = command.split(' ').next().unwrap_or_default();
            if valid_command(command)
                && matches!(op, "create" | "snapshot" | "branch" | "restore" | "promote")
                && (self.active() || self.quarantine)
            {
                return Ok(store.denied(
                    op,
                    None,
                    if self.quarantine {
                        "enforcement_unavailable"
                    } else {
                        "busy"
                    },
                ));
            }
            return Ok(store.request(data));
        }
        match command.splitn(5, ' ').collect::<Vec<_>>().as_slice() {
            ["accept", run, target, output] => self.accept(store, run, target, output),
            ["reject", run, target, output] => self.reject(store, run, target, output),
            [op @ ("status-run" | "result" | "preview" | "cancel"), id] => Ok(self
                .view(store, None, op, id)?
                .unwrap_or_else(|| store.denied(op, None, "forbidden"))),
            [
                op @ ("grant" | "grant-usage" | "grant-comment" | "grant-pair" | "grant-version"),
                wid,
                ttl,
            ] => {
                if store.state(wid).is_err() {
                    return Ok(store.denied(op, None, "forbidden"));
                }
                if self.grants.get(*wid).is_some_and(Grant::live) {
                    return Ok(store.denied(op, Some(wid), "busy"));
                }
                let key = format!("{}{}\n", fresh_id()?, fresh_id()?);
                if owner.authenticate(key.as_bytes()).is_some()
                    || self
                        .grants
                        .values()
                        .any(|g| g.key.authenticate(key.as_bytes()).is_some())
                {
                    return Err(corrupt());
                }
                let ttl = Duration::from_secs(ttl.parse().map_err(|_| corrupt())?);
                let grant = Grant {
                    edit: match *op {
                        "grant-comment" => Edit::Comment(None),
                        "grant-pair" => Edit::Pair(None),
                        "grant-usage" => Edit::Usage,
                        "grant-version" => Edit::Version(None),
                        _ => Edit::Note,
                    },
                    remaining: std::cell::Cell::new(8),
                    subject: fresh_id()?,
                    id: fresh_id()?,
                    key: OwnerKey(key.as_bytes().try_into().unwrap()),
                    expires: Instant::now() + ttl,
                    until: SystemTime::now() + ttl,
                };
                grant.audit(store, op, wid)?;
                self.grants.insert((*wid).into(), grant);
                Ok(key + "ok\n")
            }
            ["revoke", wid] => {
                let Some(grant) = self.grants.remove(*wid) else {
                    return Ok(store.denied("revoke", None, "forbidden"));
                };
                if let Some(a) = &self.active {
                    a.revoke(&grant.id);
                }
                grant.audit(store, "revoke", wid)?;
                Ok("ok\n".into())
            }
            _ => Ok(store.denied("unknown", None, "forbidden")),
        }
    }
    pub fn agent(&mut self, store: &Store, frame: &[u8]) -> String {
        self.authorized(store, frame)
            .unwrap_or_else(|_| UNAVAILABLE.into())
    }
    fn authorized(&mut self, store: &Store, frame: &[u8]) -> io::Result<String> {
        self.ready(store)?;
        let Some((wid, g, data)) = self
            .grants
            .iter()
            .find_map(|(wid, g)| g.key.authenticate(frame).map(|data| (wid, g, data)))
        else {
            return Ok(String::from_utf8_lossy(store.unauthenticated()).into_owned());
        };
        let cmd = std::str::from_utf8(data).unwrap_or_default();
        let deny = |op: &str, reason: &str| -> io::Result<String> {
            store.events.audit_denial(
                Some(&g.subject),
                op,
                Some(wid),
                Some(&g.id),
                Some(g.edit),
                reason,
            )?;
            Ok(format!("{reason}\n"))
        };
        if g.live() && valid(cmd) {
            match cmd.splitn(5, ' ').collect::<Vec<_>>().as_slice() {
                ["scope"] => {
                    let state = store.state(wid)?;
                    if g.live() {
                        return Ok(format!(
                            "scope {wid} {} {}\nok\n",
                            state.head,
                            g.edit.tool()
                        ));
                    }
                }
                [op @ ("status-run" | "result" | "cancel"), id] => {
                    if let Some(reply) = self.view(store, Some(&g.id), op, id)?
                        && g.live()
                    {
                        return Ok(reply);
                    }
                    return deny(op, "forbidden");
                }
                ["preview", _] => return deny("preview", "forbidden"),
                [op @ ("accept" | "reject"), ..] => return deny(op, "forbidden"),
                ["run", target, head, ms, rest @ ..] if *target == wid => {
                    let Some(edit) = g.edit.bind(rest.first().copied()) else {
                        return deny("start", "forbidden");
                    };
                    let state = store.state(wid)?;
                    if !state.known_head(head) {
                        return deny("start", "forbidden");
                    }
                    if state.head != *head {
                        return deny("start", "stale_revision");
                    }
                    if self.quarantine {
                        return deny("start", "enforcement_unavailable");
                    }
                    if self.active() {
                        return deny("start", "busy");
                    }
                    if g.remaining.get() == 0 {
                        return deny("start", "forbidden");
                    }
                    return active::start(
                        &mut self.active,
                        &mut self.quarantine,
                        store,
                        &state,
                        Authorized { grant: g, edit },
                        ms.parse().map_err(|_| corrupt())?,
                    )
                    .or_else(|error| {
                        if self.quarantine {
                            // Already accepted: not a new admission denial.
                            Err(error)
                        } else {
                            deny("start", "enforcement_unavailable")
                        }
                    });
                }
                _ => (),
            }
        }
        deny("unknown", "forbidden")
    }

    fn accept(&self, store: &Store, run: &str, target: &str, output: &str) -> io::Result<String> {
        let deny = |reason| Ok(store.denied("accept", Some(run), reason));
        if self.quarantine {
            return deny("enforcement_unavailable");
        }
        if self.active() {
            return deny("busy");
        }
        let Some(("completed", Some(p))) = store.events.lookup(run, None)? else {
            return deny("forbidden");
        };
        if p.output != output {
            return deny("stale_revision");
        }
        let parent = store.state(&p.parent)?;
        let child = store.state(&p.child)?;
        let (before, _) = history::image(&parent, &p.checkpoint)?.ok_or_else(corrupt)?;
        let (after, _) = history::image(&child, &p.output)?.ok_or_else(corrupt)?;
        history::diff::checked_edit(before, after, p.edit)?;
        let response = store.promote(
            &parent,
            &p.child,
            output,
            Some(super::revision::Review {
                run,
                target,
                checkpoint: &p.checkpoint,
            }),
        );
        match response.as_deref() {
            Ok("stale_revision\n") => deny("stale_revision"),
            Ok("forbidden\n") => deny("forbidden"),
            Err(_) => deny("enforcement_unavailable"),
            Ok(_) => response,
        }
    }

    fn reject(&self, store: &Store, run: &str, target: &str, output: &str) -> io::Result<String> {
        let deny = |reason| Ok(store.denied("reject", Some(run), reason));
        if self.quarantine {
            return deny("enforcement_unavailable");
        }
        if self.active() {
            return deny("busy");
        }
        let Some(("completed", Some(p))) = store.events.lookup(run, None)? else {
            return deny("forbidden");
        };
        if p.output != output {
            return deny("stale_revision");
        }
        let parent = store.state(&p.parent)?;
        let (_, original_target) = history::image(&parent, &p.checkpoint)?.ok_or_else(corrupt)?;
        if original_target != target {
            return deny("stale_revision");
        }
        if !p.rejected {
            let child = store.state(&p.child)?;
            let (_, output_head) = history::image(&child, output)?.ok_or_else(corrupt)?;
            if parent.head != target || child.head != output_head {
                return deny("stale_revision");
            }
            if store.events.reject_result(run, target)?.is_none() {
                return Ok("commit_unknown\n".into());
            }
        }
        Ok(format!("review {run} rejected\nok\n"))
    }

    fn view(
        &self,
        store: &Store,
        grant: Option<&str>,
        op: &str,
        id: &str,
    ) -> io::Result<Option<String>> {
        let Some((mut state, published)) = store.events.lookup(id, grant)? else {
            return Ok(None);
        };
        if self.quarantine && matches!(state, "accepted" | "running" | "stopping") {
            state = "unknown";
        }
        if op == "cancel" {
            if state == "unknown" {
                return Err(corrupt());
            }
            if matches!(state, "accepted" | "running") {
                self.active
                    .as_ref()
                    .ok_or_else(corrupt)?
                    .cancel(store, id, grant.is_none())?;
                state = "stopping";
            }
        }
        if !matches!(op, "result" | "preview") {
            return Ok(Some(format!("status {id} {state}\nok\n")));
        }
        let Some(p) = published.filter(|_| state == "completed") else {
            return Ok(None);
        };
        let parent = store.state(&p.parent)?;
        let child = store.state(&p.child)?;
        let (before, target) = history::image(&parent, &p.checkpoint)?.ok_or_else(corrupt)?;
        let (after, output_head) = history::image(&child, &p.output)?.ok_or_else(corrupt)?;
        let diff = history::diff::checked_edit(before, after, p.edit)?;
        let binding = format!(
            "{id} {} {} {} {}",
            p.parent, p.checkpoint, p.child, p.output
        );
        Ok(Some(if op == "preview" {
            let paths = diff.strip_suffix("ok\n").ok_or_else(corrupt)?;
            let mut added = String::new();
            if let Some(version) = p.edit.version() {
                added = format!("version {}\n", version.flag());
            }
            for comment in p.edit.comments().iter().rev() {
                added.push('+');
                added.push_str(&comment.line());
            }
            let review = if p.rejected { "review rejected\n" } else { "" };
            format!(
                "preview {binding} {target} {output_head} {} {}\n{paths}{added}{review}ok\n",
                parent.head, child.head
            )
        } else {
            format!("result {binding}\n{diff}")
        }))
    }
}
