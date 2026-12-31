//! Private gateway companion. Each run has a logical block, never a PTY.
use rusty_mux_core::{BlockId, ClientId, Mux, Principal, Size, Transport};
use std::collections::HashMap;
use std::io::{self, BufRead, Read, Write};
use std::time::Instant;

const MAX_CLIENTS: usize = 64;
const IDLE_SECONDS: u64 = 45;
const LEASE_SECONDS: u64 = 30;

#[derive(Default)]
struct Monitor {
    runs: HashMap<(String, String), Run>,
}

struct Tab {
    id: ClientId,
    seen: Instant,
    granted: Option<Instant>,
}

// Drop the entire session, including its window and block, with the last tab.
struct Run {
    mux: Mux,
    block: BlockId,
    clients: HashMap<String, Tab>,
}

impl Run {
    fn new() -> Self {
        let mut mux = Mux::new();
        let session = mux.create_session("monitor").unwrap();
        let window = mux.create_window(session, "run").unwrap();
        let block = mux
            .create_block(window, Size::new(80, 24).unwrap())
            .unwrap();
        Self {
            mux,
            block,
            clients: HashMap::new(),
        }
    }

    fn attach(&mut self, now: Instant) -> String {
        // The gateway authenticates one owner; all tabs are local clients.
        let id = self
            .mux
            .connect(Principal::new("owner", "").unwrap(), Transport::Socket);
        self.mux.attach(id, self.block).unwrap();
        let handle = id.uuid().simple();
        self.clients.insert(
            handle.clone(),
            Tab {
                id,
                seen: now,
                granted: None,
            },
        );
        handle
    }

    fn expire(&mut self, now: Instant) {
        self.clients.retain(|_, tab| {
            if now.duration_since(tab.seen).as_secs() >= IDLE_SECONDS {
                self.mux.disconnect(tab.id).expect("tracked client");
                return false;
            }
            if tab
                .granted
                .is_some_and(|start| now.duration_since(start).as_secs() >= LEASE_SECONDS)
            {
                self.mux
                    .release_lease(tab.id, self.block)
                    .expect("tracked lease");
                tab.granted = None;
            }
            true
        });
        self.mux.take_events();
    }

    fn action(&mut self, op: &str, handle: &str, now: Instant) -> Option<String> {
        let tab = self.clients.get_mut(handle)?;
        match op {
            "poll" => {}
            "grant" => {
                self.mux.acquire_lease(tab.id, self.block).ok()?;
                // Idempotent for the holder; a duplicate cannot extend the deadline.
                tab.granted.get_or_insert(now);
            }
            "revoke" => {
                self.mux.release_lease(tab.id, self.block).ok()?;
                tab.granted = None;
            }
            "status" | "history" => self.mux.authorize_input(tab.id, self.block).ok()?,
            "detach" => {
                self.mux.disconnect(tab.id).ok()?;
                self.clients.remove(handle);
                return Some("detached".into());
            }
            _ => return None,
        }
        tab.seen = now;
        let seconds = tab.granted.map_or(0, |start| {
            LEASE_SECONDS - now.duration_since(start).as_secs()
        });
        Some(self.reply(handle, seconds))
    }

    fn reply(&self, handle: &str, seconds: u64) -> String {
        format!("ok {handle} {} {seconds}", self.block.uuid().simple())
    }
}

fn valid_id(id: &str) -> bool {
    id.len() == 32 && id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

impl Monitor {
    fn request(&mut self, line: &str, now: Instant) -> String {
        // No authority is exercised between requests. Sweep before every lookup,
        // including when the only traffic is from another workspace.
        self.runs.retain(|_, run| {
            run.expire(now);
            !run.clients.is_empty()
        });
        self.dispatch(line, now).unwrap_or_else(|| "denied".into())
    }

    fn dispatch(&mut self, line: &str, now: Instant) -> Option<String> {
        let mut fields = line.split(' ');
        let op = fields.next()?;
        let workspace = fields.next().filter(|id| valid_id(id))?;
        let run_id = fields.next().filter(|id| valid_id(id))?;
        let key = (workspace.to_owned(), run_id.to_owned());
        if op == "attach" {
            if fields.next().is_some()
                || self
                    .runs
                    .values()
                    .map(|run| run.clients.len())
                    .sum::<usize>()
                    >= MAX_CLIENTS
            {
                return None;
            }
            let run = self.runs.entry(key).or_insert_with(Run::new);
            let handle = run.attach(now);
            run.mux.take_events();
            return Some(run.reply(&handle, 0));
        }
        let handle = fields.next().filter(|id| valid_id(id))?;
        if fields.next().is_some() {
            return None;
        }
        let run = self.runs.get_mut(&key)?;
        let reply = run.action(op, handle, now);
        run.mux.take_events();
        if run.clients.is_empty() {
            self.runs.remove(&key);
        }
        reply
    }
}

// Process one complete request at a time: competing grants are serialized.
fn serve(mut input: impl BufRead, mut output: impl Write) -> io::Result<()> {
    let mut monitor = Monitor::default();
    let mut line = Vec::new();
    loop {
        line.clear();
        if input.by_ref().take(128).read_until(b'\n', &mut line)? == 0 {
            return Ok(());
        }
        let reply = if let Some(bytes) = line.strip_suffix(b"\n") {
            monitor.request(
                std::str::from_utf8(bytes).unwrap_or_default(),
                Instant::now(),
            )
        } else {
            input.skip_until(b'\n')?;
            "denied".into()
        };
        writeln!(output, "{reply}")?;
        output.flush()?;
    }
}

fn main() -> io::Result<()> {
    serve(io::stdin().lock(), io::stdout().lock())
}

#[cfg(test)]
mod tests;
