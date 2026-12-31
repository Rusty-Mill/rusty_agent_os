use super::{JobEvent, Journal, Log, State, corrupt, field};
use std::io;

#[derive(Clone)]
pub(crate) struct Published {
    pub parent: String,
    pub checkpoint: String,
    pub child: String,
    pub output: String,
}
impl Log {
    pub(in crate::workspace::events) fn publication_actor(
        &self,
        details: &str,
    ) -> io::Result<(&str, &str)> {
        let Ok(id) = field(details, "job_id=") else {
            return Ok(("owner", "owner"));
        };
        let run = self.runs.get(id).ok_or_else(corrupt)?;
        Ok((
            field(&run.binding, "subject=")?,
            field(&run.binding, "grant=")?,
        ))
    }
    pub(in crate::workspace::events) fn index_publication(&mut self, row: &str) -> io::Result<()> {
        if let Ok(id) = field(row, "job_id=")
            && field(row, "op=")? == "branch"
        {
            let run = self.runs.get_mut(id).ok_or_else(corrupt)?;
            if !matches!(run.state, State::Exited(0))
                || run.workspace != field(row, "parent=")?
                || run.published.is_some()
            {
                return Err(corrupt());
            }
            run.published = Some(Published {
                parent: run.workspace.clone(),
                checkpoint: field(row, "checkpoint=")?.into(),
                child: field(row, "workspace=")?.into(),
                output: field(row, "output_revision=")?.into(),
            });
        }
        Ok(())
    }
}
impl Journal {
    pub(crate) fn lookup(
        &self,
        id: &str,
        grant: Option<&str>,
    ) -> io::Result<Option<(&'static str, Option<Published>)>> {
        let log = self.0.lock().map_err(|_| corrupt())?;
        let Some(run) = log.runs.get(id) else {
            return Ok(None);
        };
        if let Some(grant) = grant
            && grant != field(&run.binding, "grant=")?
        {
            return Ok(None);
        }
        let state = match &run.state {
            State::Accepted => "accepted",
            State::Running => "running",
            State::Exited(_) => "unknown",
            State::Stopping(_) => "stopping",
            State::Failed(reason) => match reason.as_str() {
                "timed_out" => "timed_out",
                "cancelled" => "cancelled",
                "expired" | "revoked" => "denied",
                _ => "failed",
            },
            State::Completed(_) => "completed",
        };
        Ok(Some((state, run.published.clone())))
    }
    // A committed branch is durable proof. Never infer containment
    // from an interrupted job without a recorded exit.
    pub(crate) fn recover_runs(&self) -> io::Result<bool> {
        let mut quarantine = false;
        let mut exited = Vec::new();
        {
            let log = self.0.lock().map_err(|_| corrupt())?;
            for (id, run) in &log.runs {
                match run.state {
                    State::Completed(_) | State::Failed(_) => (),
                    State::Exited(_) => exited.push((id.clone(), run.published.clone())),
                    _ => quarantine = true,
                }
            }
        }
        for (id, published) in exited {
            self.record(
                &id,
                match &published {
                    Some(p) => JobEvent::Completed {
                        revision: &p.output,
                    },
                    None => JobEvent::Failed,
                },
            )?;
        }
        Ok(quarantine)
    }
}
