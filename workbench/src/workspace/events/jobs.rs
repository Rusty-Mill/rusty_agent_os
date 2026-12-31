//! Trusted job adapter only. Do not deserialize these types from requests.
use super::{Journal, Log, corrupt, field, fresh_id, now, valid_id};
use crate::workspace::valid_source;
use std::collections::HashMap;
use std::io;
mod views;
pub(crate) use views::Published;

pub(crate) struct Start<'a> {
    pub cancel: &'a str,
    pub until_ms: u128,
    pub workspace: &'a str,
    pub run: &'a str,
    pub subject: &'a str,
    pub grant: &'a str,
    pub version: Option<crate::execution::Version>,
    pub comments: Vec<crate::execution::Comment>,
    pub tool: &'a str,
    pub revision: &'a str,
    pub wall_ms: u64,
}

#[derive(Clone, Copy)]
pub(crate) enum Stream {
    Stdout,
    Stderr,
}
pub(crate) enum JobOp {
    Start,
    Cancel,
}
pub(crate) enum Denial {
    Forbidden,
    StaleRevision,
    Busy,
    EnforcementUnavailable,
}

pub(crate) enum StopCause {
    Timeout,
    Revoked,
    Expired,
    ControlLost,
}

pub(crate) enum JobEvent<'a> {
    CancelRequested { subject: &'a str, grant: &'a str },
    Stopping(StopCause),
    Stopped,
    Exit(i32),
    Failed,
    Completed { revision: &'a str },
    Verification { verifier: &'a str, passed: bool },
    Running,
    Output { stream: Stream, bytes_seen: u64 },
}

pub(super) struct Run {
    workspace: String,
    binding: String,
    state: State,
    captured: [bool; 2],
    published: Option<Published>,
}

enum State {
    Accepted,
    Running,
    Exited(i32),
    Failed(String),
    Completed(String),
    Stopping(String),
}

pub(super) fn index(runs: &mut HashMap<String, Run>, wid: &str, row: &str) -> io::Result<()> {
    let id = field(row, "run=")?;
    let result = field(row, "result=")?;
    if result == "accepted" {
        if runs.contains_key(id) {
            return Err(corrupt());
        }
        let binding = row
            .split_once(" request_id=")
            .and_then(|(_, s)| s.split_once(" kind="))
            .ok_or_else(corrupt)?
            .0;
        runs.insert(
            id.to_owned(),
            Run {
                workspace: wid.into(),
                binding: format!("request_id={binding}"),
                state: State::Accepted,
                captured: [false; 2],
                published: None,
            },
        );
    } else {
        let run = runs.get_mut(id).ok_or_else(corrupt)?;
        if run.workspace != wid {
            return Err(corrupt());
        }
        match result {
            "running" => run.state = State::Running,
            "exited" => {
                run.state = State::Exited(field(row, "status=")?.parse().map_err(|_| corrupt())?)
            }
            "stopping" => run.state = State::Stopping(field(row, "cause=")?.into()),
            "failed" | "cancelled" | "revoked" | "expired" | "timed_out" => {
                run.state = State::Failed(result.into())
            }
            "succeeded" => run.state = State::Completed(field(row, "output_revision=")?.into()),
            "captured" => {
                let stream = match field(row, "stream=")? {
                    "stdout" => Stream::Stdout,
                    "stderr" => Stream::Stderr,
                    _ => return Err(corrupt()),
                };
                run.captured[stream as usize] = true;
            }
            "verified" | "not_verified" => (),
            _ => return Err(corrupt()),
        }
    }
    Ok(())
}

impl Log {
    fn job_row(&self, wid: &str, binding: &str, fact: &str) -> io::Result<String> {
        let seq = self.rows.get(wid).map_or(0, Vec::len) + 1;
        Ok(format!(
            "workspace={wid} seq={seq} time_ms={} {binding} kind={fact}\n",
            now()?
        ))
    }
}

impl Journal {
    /// Supply only references resolved by policy, never denied client input.
    pub(crate) fn reject(
        &self,
        subject: &str,
        op: JobOp,
        target: Option<&str>,
        grant: Option<&str>,
        reason: Denial,
    ) -> io::Result<()> {
        if !valid_source(subject)
            || target.is_some_and(|id| !valid_id(id))
            || grant.is_some_and(|id| !valid_source(id))
        {
            return Err(corrupt());
        }
        let op = match op {
            JobOp::Start => "start",
            JobOp::Cancel => "cancel",
        };
        let result = match reason {
            Denial::Forbidden => "forbidden",
            Denial::StaleRevision => "stale_revision",
            Denial::Busy => "busy",
            Denial::EnforcementUnavailable => "enforcement_unavailable",
        };
        self.audit_denial(Some(subject), op, target, grant, None, result)
    }

    pub(crate) fn accept(&self, start: Start<'_>) -> io::Result<String> {
        let Start {
            cancel,
            until_ms,
            workspace,
            run,
            subject,
            grant,
            tool,
            comments,
            version,
            revision,
            wall_ms,
        } = start;
        let mut log = self.0.lock().map_err(|_| corrupt())?;
        if ![workspace, run, revision].into_iter().all(valid_id)
            || ![subject, grant, tool].into_iter().all(valid_source)
            || wall_ms == 0
            || !valid_source(cancel)
            || cancel == grant
            || log.runs.contains_key(run)
        {
            return Err(corrupt());
        }
        let request = fresh_id()?;
        let mut binding = format!(
            "request_id={request} subject={subject} grant={grant} op=start target={workspace} run={run} tool={tool} revision={revision} wall_ms={wall_ms} issuer=service cancel_grant={cancel} until_ms={until_ms}"
        );
        if let Some(version) = version {
            binding.push_str(" flag=");
            binding.push_str(version.flag());
        }
        if !comments.is_empty() {
            // Preserve request order and the existing single-sentence encoding.
            binding.push_str(" comment=");
            binding.push_str(
                &comments
                    .iter()
                    .map(|c| c.text().replace(' ', "_"))
                    .collect::<Vec<_>>()
                    .join("_"),
            );
        }
        let row = log.job_row(workspace, &binding, "decision result=accepted")?;
        log.append(&row)?;
        #[cfg(test)]
        if super::tests::LOSE_ANCHOR_AFTER_ACCEPT.replace(false) {
            std::fs::rename(log.root.join(super::HEAD), log.root.join("held.head")).unwrap();
        }
        Ok(request)
    }

    pub(crate) fn record(&self, id: &str, event: JobEvent<'_>) -> io::Result<()> {
        let mut log = self.0.lock().map_err(|_| corrupt())?;
        let run = log.runs.get(id).ok_or_else(corrupt)?;
        use State::*;
        let cancel_binding;
        let mut binding = run.binding.as_str();
        let fact = match (&run.state, event) {
            (Accepted | Running, JobEvent::CancelRequested { subject, grant })
                if valid_source(grant)
                    && ((subject == "owner" && grant == "owner")
                        || (field(binding, "subject=")? == subject
                            && field(binding, "cancel_grant=")? == grant)) =>
            {
                cancel_binding = format!(
                    "request_id={} subject={subject} grant={grant} op=cancel target={id} run={id} start_request_id={}",
                    fresh_id()?,
                    field(binding, "request_id=")?
                );
                binding = &cancel_binding;
                "lifecycle result=stopping cause=cancelled".into()
            }
            (Accepted | Running, JobEvent::Stopping(cause)) => {
                let cause = match cause {
                    StopCause::Timeout => "timed_out",
                    StopCause::Revoked => "revoked",
                    StopCause::Expired => "expired",
                    StopCause::ControlLost => "failed",
                };
                format!("lifecycle result=stopping cause={cause}")
            }
            (Stopping(cause), JobEvent::Stopped) => format!("lifecycle result={cause}"),
            (Accepted, JobEvent::Running) => "lifecycle result=running".into(),
            (Running, JobEvent::Exit(status)) => format!("exit result=exited status={status}"),
            (Accepted | Running | Exited(_), JobEvent::Failed) => "lifecycle result=failed".into(),
            (Exited(0), JobEvent::Completed { revision }) if valid_id(revision) => {
                let mut fact = format!("lifecycle result=succeeded output_revision={revision}");
                if let Some(p) = &run.published {
                    fact.push_str(&format!(" child={} checkpoint={}", p.child, p.checkpoint));
                }
                fact
            }
            (Completed(revision), JobEvent::Verification { verifier, passed })
                if valid_source(verifier) && field(&run.binding, "subject=")? != verifier =>
            {
                let result = if passed { "verified" } else { "not_verified" };
                format!(
                    "verification result={result} verifier={verifier} output_revision={revision}"
                )
            }
            (Running | Exited(_) | Stopping(_), JobEvent::Output { stream, bytes_seen })
                if !run.captured[stream as usize] =>
            {
                let stream = match stream {
                    Stream::Stdout => "stdout",
                    Stream::Stderr => "stderr",
                };
                const CAP: u64 = 4096;
                format!(
                    "output result=captured stream={stream} bytes={} truncated={} redacted=true",
                    bytes_seen.min(CAP),
                    bytes_seen > CAP
                )
            }
            _ => return Err(corrupt()),
        };
        let row = log.job_row(&run.workspace, binding, &fact)?;
        log.append(&row)
    }
}
