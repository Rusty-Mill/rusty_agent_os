use super::{JobEvent, Journal, Log, State, corrupt, field, fresh_id, now};
use std::io;

#[derive(Clone)]
pub(crate) struct Published {
    pub edit: crate::execution::Edit,
    pub parent: String,
    pub checkpoint: String,
    pub child: String,
    pub output: String,
    pub rejected: bool,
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
            let comment = field(&run.binding, "comment=")
                .ok()
                .map(|s| s.replace('_', " "));
            let flag = field(&run.binding, "flag=").ok();
            let tool = field(&run.binding, "tool=")?;
            if (tool == "edit-version") != flag.is_some() || (flag.is_some() && comment.is_some()) {
                return Err(corrupt());
            }
            run.published = Some(Published {
                edit: crate::execution::Edit::parse(tool)
                    .and_then(|edit| edit.bind(flag.or(comment.as_deref())))
                    .ok_or_else(corrupt)?,
                parent: run.workspace.clone(),
                checkpoint: field(row, "checkpoint=")?.into(),
                child: field(row, "workspace=")?.into(),
                output: field(row, "output_revision=")?.into(),
                rejected: false,
            });
        }
        if field(row, "kind=").ok() == Some("review") {
            let run = self
                .runs
                .get_mut(field(row, "review_run=")?)
                .ok_or_else(corrupt)?;
            let p = run.published.as_mut().ok_or_else(corrupt)?;
            if p.rejected
                || !matches!(&run.state, State::Completed(output) if output == &p.output)
                || field(row, "workspace=")? != p.parent
                || field(row, "checkpoint=")? != p.output
                || field(row, "input=")? != field(&run.binding, "revision=")?
                || field(row, "subject=")? != "owner"
                || field(row, "grant=")? != "owner"
                || field(row, "op=")? != "reject"
                || field(row, "result=")? != "rejected"
            {
                return Err(corrupt());
            }
            p.rejected = true;
        }
        Ok(())
    }
}
impl Journal {
    pub(crate) fn blocks_promotion(
        &self,
        child: &str,
        revision: &str,
        review: Option<&str>,
    ) -> io::Result<bool> {
        let log = self.0.lock().map_err(|_| corrupt())?;
        Ok(log.runs.iter().any(|(id, run)| {
            let Some(p) = run.published.as_ref().filter(|p| p.child == child) else {
                return false;
            };
            // Require exact acceptance even for a new checkpoint of the child.
            if matches!(
                p.edit,
                crate::execution::Edit::Pair(_) | crate::execution::Edit::Version(_)
            ) {
                p.rejected || review != Some(id.as_str()) || p.output != revision
            } else {
                p.rejected && p.output == revision
            }
        }))
    }

    pub(crate) fn reject_result(&self, id: &str, target: &str) -> io::Result<Option<()>> {
        let mut log = self.0.lock().map_err(|_| corrupt())?;
        let run = log.runs.get(id).ok_or_else(corrupt)?;
        let p = run.published.as_ref().ok_or_else(corrupt)?;
        if field(&run.binding, "revision=")? != target
            || !matches!(&run.state, State::Completed(output) if output == &p.output)
        {
            return Err(corrupt());
        }
        if p.rejected {
            return Ok(Some(()));
        }
        let seq = log.rows.get(&p.parent).map_or(0, Vec::len) + 1;
        let row = format!(
            "workspace={} seq={seq} time_ms={} request_id={} subject=owner grant=owner target={} op=reject kind=review result=rejected review_run={id} input={target} checkpoint={}\n",
            p.parent,
            now()?,
            fresh_id()?,
            p.parent,
            p.output,
        );
        // An append failure can follow the durable anchor rename. Never report a refusal.
        Ok(log.append(&row).ok())
    }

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
