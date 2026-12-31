//! Only the main loop can move a candidate into the store. The supervisor
//! sees committed input bytes and a stop interlock, never a workspace handle.
use super::{Authorized, Controller, Store, corrupt, fresh_id};
use crate::execution::{self, Outcome, Phase, Stop};
use crate::workspace::{
    events::{
        Journal,
        jobs::{JobEvent, Start, StopCause},
    },
    history,
    revision::State,
};
use std::io;
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant, SystemTime};

pub(super) struct Plan {
    pub edit: execution::Edit,
    pub id: String,
    pub wid: String,
    pub head: String,
    pub checkpoint: String,
    grant: String,
    subject: String,
    cancel: String,
    expires: Instant,
    until: SystemTime,
    deadline: Instant,
    stop: Mutex<Option<Stop>>,
}

// One dedicated host, one reserved execution slot, no queue. Leave room
// for the bounded image decoder, controller and worker beyond that slot.
fn capacity() -> bool {
    std::fs::read_to_string("/proc/meminfo").is_ok_and(|s| {
        s.lines()
            .find_map(|line| {
                line.strip_prefix("MemAvailable:")?
                    .split_whitespace()
                    .next()?
                    .parse::<u64>()
                    .ok()
            })
            .is_some_and(|kb| kb >= 512 * 1024)
    })
}
impl Plan {
    pub fn cause(&self) -> Option<Stop> {
        let Ok(stop) = self.stop.lock() else {
            return Some(Stop::ControlLost);
        };
        if stop.is_some() {
            return *stop;
        }
        if Instant::now() >= self.expires || SystemTime::now() >= self.until {
            return Some(Stop::Expired);
        }
        if Instant::now() >= self.deadline {
            return Some(Stop::TimedOut);
        }
        None
    }
    fn supervise(&self, events: &Journal, input: &[Vec<u8>], wall: Duration) -> Outcome {
        execution::execute(self.edit, input, wall, |phase| {
            if events.ready().is_err() || !capacity() {
                return Some(Stop::ControlLost);
            }
            if let Some(cause) = self.cause() {
                return Some(cause);
            }
            if phase == Phase::Ready && events.record(&self.id, JobEvent::Running).is_err() {
                return Some(Stop::ControlLost);
            }
            self.cause()
        })
    }
    fn finish(&self, store: &Store, outcome: Outcome) -> io::Result<()> {
        let record = |event| store.events.record(&self.id, event);
        if outcome == Outcome::Unknown {
            return Err(corrupt());
        }
        let cause = self.cause().or(match outcome {
            Outcome::Stopped(s) => Some(s),
            _ => None,
        });
        if let Some(cause) = cause {
            if cause == Stop::Cancelled {
                return record(JobEvent::Stopped);
            }
            record(JobEvent::Stopping(match cause {
                Stop::Expired => StopCause::Expired,
                Stop::TimedOut => StopCause::Timeout,
                Stop::Revoked => StopCause::Revoked,
                _ => StopCause::ControlLost,
            }))?;
            return record(JobEvent::Stopped);
        }
        let Outcome::Edited(bytes) = outcome else {
            return record(JobEvent::Failed);
        };
        record(JobEvent::Exit(0))?;
        match self.publish(store, &bytes) {
            Ok(Some(output)) => record(JobEvent::Completed { revision: &output }),
            Ok(None) => Err(corrupt()),
            Err(_) => record(JobEvent::Failed),
        }
    }
}

pub(super) struct Active {
    plan: Arc<Plan>,
    thread: JoinHandle<Outcome>,
}
impl Active {
    pub fn control_lost(&self) {
        if let Ok(mut cause) = self.plan.stop.lock() {
            cause.get_or_insert(Stop::ControlLost);
        }
    }
    pub fn revoke(&self, grant: &str) {
        if self.plan.grant == grant
            && let Ok(mut cause) = self.plan.stop.lock()
        {
            cause.get_or_insert(Stop::Revoked);
        }
    }
    pub fn cancel(&self, store: &Store, id: &str, owner: bool) -> io::Result<()> {
        let plan = &self.plan;
        if id != plan.id || plan.cause().is_some() {
            return Err(corrupt());
        }
        let mut cause = plan.stop.lock().map_err(|_| corrupt())?;
        let (subject, grant) = if owner {
            ("owner", "owner")
        } else {
            (plan.subject.as_str(), plan.cancel.as_str())
        };
        *cause = Some(Stop::ControlLost);
        store
            .events
            .record(id, JobEvent::CancelRequested { subject, grant })?;
        *cause = Some(Stop::Cancelled);
        Ok(())
    }
    fn launch(
        store: &Store,
        state: &State,
        Authorized { grant: g, edit }: Authorized<'_>,
        id: &str,
        cancel: String,
        wall: Duration,
        pins: crate::import::Pending<'_>,
    ) -> io::Result<Self> {
        let seq = history::catalog(state)?.len() + 1;
        let receipt = history::save(state, seq, &store.events, Some(id), || {
            pins.check()?;
            if !g.live() {
                return Err(corrupt());
            }
            Ok(())
        })?;
        drop(pins);
        let checkpoint = receipt.split_whitespace().nth(2).ok_or_else(corrupt)?;
        let (body, base) = history::image(state, checkpoint)?.ok_or_else(corrupt)?;
        if base != state.head {
            return Err(corrupt());
        }
        let input = history::diff::inputs(body, edit)?;
        let plan = Arc::new(Plan {
            edit,
            id: id.into(),
            wid: state.id.clone(),
            head: base,
            checkpoint: checkpoint.into(),
            grant: g.id.clone(),
            subject: g.subject.clone(),
            cancel,
            expires: g.expires,
            until: g.until,
            deadline: Instant::now() + wall,
            stop: Mutex::new(None),
        });
        let worker = plan.clone();
        let events = store.events.clone();
        let thread =
            thread::Builder::new().spawn(move || worker.supervise(&events, &input, wall))?;
        Ok(Self { plan, thread })
    }
}
impl Controller {
    // Latch even transient audit loss observed between the worker's last
    // check and the main loop joining it. A later repair cannot revive it.
    pub fn ready(&self, store: &Store) -> io::Result<()> {
        let result = store.events.ready();
        if result.is_err()
            && let Some(a) = &self.active
        {
            a.control_lost();
        }
        result
    }
    pub fn open(store: &Store) -> io::Result<Self> {
        Ok(Self {
            quarantine: store.events.recover_runs()?,
            ..Self::default()
        })
    }
    pub fn active(&self) -> bool {
        self.active.is_some()
    }
    pub fn poll(&mut self, store: &Store) {
        if self.active.as_ref().is_some_and(|a| a.thread.is_finished()) {
            self.join(store);
        }
    }
    pub fn shutdown(&mut self, store: &Store) {
        if let Some(a) = &self.active {
            a.revoke(&a.plan.grant);
            self.join(store);
        }
    }
    fn join(&mut self, store: &Store) {
        let Some(a) = self.active.take() else {
            return;
        };
        let outcome = a.thread.join().unwrap_or(Outcome::Unknown);
        if a.plan.finish(store, outcome).is_err() {
            self.quarantine = true;
        }
    }
}
pub(super) fn start(
    slot: &mut Option<Active>,
    quarantine: &mut bool,
    store: &Store,
    state: &State,
    authorized: Authorized<'_>,
    ms: u64,
) -> io::Result<String> {
    let Authorized { grant: g, edit } = authorized;
    if !capacity()
        || history::catalog(state)?.len() >= crate::workspace::LIMIT - 1
        || store.ids()?.len() >= crate::workspace::LIMIT
    {
        return Err(corrupt());
    }
    let source = state.source()?;
    let pins = history::preflight(&source, edit)?;
    if !g.live() {
        return Err(corrupt());
    }
    let id = fresh_id()?;
    let cancel = fresh_id()?;
    store.events.accept(Start {
        workspace: &state.id,
        run: &id,
        subject: &g.subject,
        grant: &g.id,
        tool: edit.tool(),
        comments: edit.comments(),
        version: edit.version(),
        revision: &state.head,
        wall_ms: ms,
        cancel: &cancel,
        until_ms: g
            .until
            .duration_since(SystemTime::UNIX_EPOCH)
            .map_err(io::Error::other)?
            .as_millis(),
    })?;
    g.remaining.set(g.remaining.get() - 1);
    match Active::launch(
        store,
        state,
        authorized,
        &id,
        cancel,
        Duration::from_millis(ms),
        pins,
    ) {
        Ok(active) => *slot = Some(active),
        // Acceptance is durable but no supervisor owns this run. Release
        // the writer only if we can durably settle it, as in join().
        Err(_) => store
            .events
            .record(&id, JobEvent::Failed)
            .inspect_err(|_| {
                *quarantine = true;
            })?,
    }
    Ok(format!("run {id}\nok\n"))
}
