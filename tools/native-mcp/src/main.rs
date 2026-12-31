//! Single-principal, synchronous stdio transport. The daemon owns authorization.
mod cli;
mod tools;
use cli::Agent;
use rusty_json::Value;
use rusty_mcp_proto::{
    CallToolParams, CallToolResult, ContentBlock, ErrorCode, ErrorData, Message, ProtocolVersion,
    Tool, Wire,
};
use rusty_mcp_server::{CallContext, Connection, Notifier, Server, ToolSource};
use std::{
    io::{self, BufRead, Read, Write},
    process::ExitCode,
    sync::Arc,
};

fn result(text: Option<String>) -> CallToolResult {
    CallToolResult {
        is_error: Some(text.is_none()),
        content: vec![ContentBlock::text(
            text.unwrap_or_else(|| "denied or unavailable".into()),
        )],
        ..Default::default()
    }
}

impl ToolSource for Agent {
    fn tools(&self) -> Vec<Tool> {
        self.scope()
            .map_or_else(Vec::new, |(profile, _)| tools::catalog(&profile))
    }

    fn call(
        &self,
        _: &CallContext,
        call: &CallToolParams,
    ) -> Option<Result<CallToolResult, ErrorData>> {
        Some(Ok(result(self.execute(call))))
    }
}

// rusty_json keeps the last value. For valid JSON every colon outside a
// string contributes exactly one map entry unless a decoded key collided.
fn entries(value: &Value) -> usize {
    match value {
        Value::Object(m) => m.len() + m.values().map(entries).sum::<usize>(),
        Value::Array(a) => a.iter().map(entries).sum(),
        _ => 0,
    }
}

fn unique(line: &str) -> Option<Value> {
    let value = Value::parse(line).ok()?;
    let mut bytes = line.bytes();
    let mut quoted = false;
    let mut count = 0;
    while let Some(byte) = bytes.next() {
        match byte {
            b'\\' if quoted => {
                bytes.next();
            }
            b'"' => quoted = !quoted,
            b':' if !quoted => count += 1,
            _ => (),
        }
    }
    (count == entries(&value)).then_some(value)
}

struct Silent;
impl Notifier for Silent {
    fn notify(&self, _: Message) {}
}

#[derive(PartialEq)]
enum Phase {
    New,
    Starting,
    Ready,
}

struct Session {
    connection: Arc<Connection>,
    phase: Phase,
}

impl Session {
    fn dispatch(&mut self, line: &[u8]) -> Option<Message> {
        let failure = |id, code| Some(Message::error(id, ErrorData::new(code, "Invalid request")));
        let Some(raw) = std::str::from_utf8(line).ok().and_then(unique) else {
            return failure(None, ErrorCode::PARSE_ERROR);
        };
        let Ok(msg) = Message::from_value(&raw) else {
            return failure(None, ErrorCode::INVALID_REQUEST);
        };
        let closed = only(&raw, &["jsonrpc", "method", "params", "id"])
            && raw
                .get("params")
                .is_none_or(|p| p.is_object() && p.get("_meta").is_none_or(Value::is_object));
        if let Message::Notification { method, .. } = &msg {
            if closed && method == "notifications/initialized" && self.phase == Phase::Starting {
                self.phase = Phase::Ready;
            }
            return None;
        }
        let Message::Request { id, method, .. } = &msg else {
            return failure(None, ErrorCode::INVALID_REQUEST);
        };
        if !closed {
            return failure(Some(id.clone()), ErrorCode::INVALID_PARAMS);
        }
        match method.as_str() {
            "initialize" if self.phase == Phase::New => {
                let reply = self.connection.handle(msg);
                if matches!(reply, Some(Message::Response { .. })) {
                    self.phase = Phase::Starting;
                }
                reply
            }
            "ping" => self.connection.handle(msg),
            "tools/list" | "tools/call" if self.phase == Phase::Ready => {
                if method == "tools/call"
                    && !raw.get("params").is_some_and(|p| {
                        only(p, &["name", "arguments", "_meta"])
                            && p.get("name").is_some_and(Value::is_string)
                            && p.get("arguments").is_none_or(Value::is_object)
                    })
                {
                    return Some(Message::Response {
                        id: id.clone(),
                        result: result(None).to_value(),
                    });
                }
                self.connection.handle(msg)
            }
            _ => failure(Some(id.clone()), ErrorCode::METHOD_NOT_FOUND),
        }
    }
}

fn only(value: &Value, keys: &[&str]) -> bool {
    value
        .as_object()
        .is_some_and(|m| m.keys().all(|k| keys.contains(&k.as_str())))
}

fn serve() -> Option<()> {
    let server = Server::builder("raos-workbench", "0.1.0")
        .versions(vec![ProtocolVersion::new(ProtocolVersion::V_2025_11_25)])
        .tool_source(Agent::load()?)
        .build()
        .ok()?;
    let mut session = Session {
        connection: Arc::new(Connection::new(Arc::new(server), Arc::new(Silent))),
        phase: Phase::New,
    };
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    let mut line = Vec::new();
    loop {
        line.clear();
        let n = input
            .by_ref()
            .take(65537)
            .read_until(b'\n', &mut line)
            .ok()?;
        if n == 0 {
            return Some(());
        }
        if n > 65536 || !line.ends_with(b"\n") {
            return None;
        }
        if let Some(reply) = session.dispatch(&line) {
            writeln!(output, "{}", reply.to_json()).ok()?;
            output.flush().ok()?;
        }
    }
}

fn main() -> ExitCode {
    if serve().is_some() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
