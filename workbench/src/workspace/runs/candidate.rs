use super::active::Plan;
use crate::import;
use crate::workspace::{Store, corrupt, fresh_id, history, revision::State};
use std::fs::{File, OpenOptions};
use std::io::{self, Write};
use std::path::Path;

pub(in crate::workspace) struct Candidate<'a> {
    parent: &'a State,
    plan: &'a Plan,
    pending: import::Pending<'a>,
    output: String,
    bytes: &'a [Vec<u8>],
}
impl Plan {
    pub(super) fn publish(&self, store: &Store, bytes: &[Vec<u8>]) -> io::Result<Option<String>> {
        let parent = store.state(&self.wid)?;
        if parent.head != self.head || self.cause().is_some() {
            return Err(corrupt());
        }
        let source = parent.source()?;
        let (image, head) = history::image(&parent, &self.checkpoint)?.ok_or_else(corrupt)?;
        if head != self.head {
            return Err(corrupt());
        }
        let pending = history::matches(&source, image)?.ok_or_else(corrupt)?;
        let candidate = Candidate {
            parent: &parent,
            plan: self,
            pending,
            output: fresh_id()?,
            bytes,
        };
        match store
            .branch_with(&parent, &self.checkpoint, Some(&candidate))?
            .as_str()
        {
            "commit_unknown\n" => Ok(None),
            s if s.starts_with("workspace ") => Ok(Some(candidate.output)),
            _ => Err(corrupt()),
        }
    }
}
impl Candidate<'_> {
    pub(in crate::workspace) fn details(&self) -> String {
        format!(" job_id={} output_revision={}", self.plan.id, self.output)
    }
    pub(in crate::workspace) fn check(&self) -> io::Result<()> {
        self.pending.check()?;
        if self.plan.cause().is_some() {
            return Err(corrupt());
        }
        Ok(())
    }
    pub(in crate::workspace) fn capture(
        &self,
        stage: &Path,
        id: &str,
        head: &str,
        name: &str,
    ) -> io::Result<()> {
        // Fresh inodes materialized by the bounded checkpoint decoder only.
        let state = State::read(stage.into(), id, head, name, &["branch", head])?;
        let changes = self.plan.edit.changes();
        if self.bytes.len() != changes.len() {
            return Err(corrupt());
        }
        for (change, bytes) in changes.iter().zip(self.bytes) {
            let mut target = OpenOptions::new()
                .write(true)
                .truncate(true)
                .open(stage.join("tree").join(change.target()))?;
            target.write_all(bytes)?;
            target.sync_all()?;
        }
        let history = stage.join("history");
        import::private_dir(&history)?;
        let source = state.source()?;
        let (row, pins) = history::capture(&source, &state, &history, &self.output, 1)?;
        let (before, _) =
            history::image(self.parent, &self.plan.checkpoint)?.ok_or_else(corrupt)?;
        let after = history::body(stage, &self.output, &row)?;
        history::diff::checked_edit(before, after, self.plan.edit)?;
        pins.check()?;
        File::open(history)?.sync_all()
    }
}
