//! Patch-only stdio server. The local Inbox checks the live grant on every call.
use raos_mcp::{only, result, serve};
use rusty_json::{json, Value};
use rusty_mcp_proto::{CallToolParams, CallToolResult, ErrorData, Tool};
use rusty_mcp_server::{CallContext, ToolSource};
use std::{
    collections::HashSet,
    env,
    io::{Read, Write},
    path::PathBuf,
    process::{Command, ExitCode, Stdio},
    thread,
    time::{Duration, Instant},
};

const FRAME: usize = 262144;
const READ: u64 = 16384;
const SPAN: usize = 32768;
const MIB: u64 = 1048576;

fn tool(name: &str, description: &str, properties: Value, required: Value) -> Tool {
    let mut t = Tool::new(
        name,
        json!({"type":"object", "properties":properties,
        "required":required, "additionalProperties":false}),
    );
    t.description = Some(description.into());
    t
}

struct Inbox {
    python: PathBuf,
    bridge: PathBuf,
    grant: PathBuf,
}

fn path(args: &Value) -> Option<&str> {
    let path = args.get("path")?.as_str()?;
    let file = path.strip_prefix("src/")?;
    (file.ends_with(".rs")
        && file.len() <= 80
        && file.len() > 3
        && !file.starts_with('.')
        && file
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-".contains(&c))
        && !matches!(file.to_ascii_lowercase().as_str(), "tests.rs" | "build.rs"))
    .then_some(path)
}

fn span<'a>(edit: &'a Value, key: &str) -> Option<&'a str> {
    let text = edit.get(key)?.as_str()?;
    (!text.is_empty() && !text.contains('\0') && text.chars().count() <= SPAN).then_some(text)
}

fn valid(name: &str, args: &Value) -> Option<()> {
    match name {
        "scope" if only(args, &[]) => (),
        "read" if only(args, &["path", "offset", "length"]) => {
            path(args)?;
            for (key, range) in [("offset", 0..=MIB), ("length", 1..=READ)] {
                if let Some(n) = args.get(key) {
                    if !range.contains(&n.as_u64()?) {
                        return None;
                    }
                }
            }
        }
        "propose" if only(args, &["target", "edits"]) => {
            let target = args.get("target")?.as_str()?;
            let edits = args.get("edits")?.as_array()?;
            if target.len() != 32
                || !target.bytes().all(|c| b"0123456789abcdef".contains(&c))
                || !(1..=32).contains(&edits.len())
            {
                return None;
            }
            let mut seen = HashSet::new();
            for edit in edits {
                if !only(edit, &["path", "old", "new"])
                    || !seen.insert(path(edit)?)
                    || span(edit, "old")? == span(edit, "new")?
                {
                    return None;
                }
            }
        }
        _ => return None,
    }
    Some(())
}

impl Inbox {
    fn execute(&self, call: &CallToolParams) -> Option<String> {
        let empty = Value::object();
        let args = call.arguments.as_ref().unwrap_or(&empty);
        valid(&call.name, args)?;
        let mut child = Command::new(&self.python)
            .env_clear()
            .arg("-ISB")
            .arg(&self.bridge)
            .arg(&self.grant)
            .arg(&call.name)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .ok()?;
        // Include pipe writes in the deadline: a proposal may exceed pipe capacity.
        let reply = (|| {
            let start = Instant::now();
            let mut input = child.stdin.take()?;
            let output = child.stdout.take()?;
            let request = args.to_json_string();
            let io = thread::Builder::new()
                .spawn(move || {
                    input.write_all(request.as_bytes()).ok()?;
                    drop(input);
                    let mut text = String::new();
                    let size = output.take(4 * READ + 1).read_to_string(&mut text).ok()?;
                    (size <= 4 * READ as usize).then_some(text)
                })
                .ok()?;
            while start.elapsed() < Duration::from_secs(10) {
                if let Some(status) = child.try_wait().ok()? {
                    if !status.success() {
                        return None;
                    }
                    if io.is_finished() {
                        return io.join().ok()?;
                    }
                }
                thread::sleep(Duration::from_millis(2));
            }
            None
        })();
        if reply.is_none() {
            let _ = child.kill();
            let _ = child.wait();
        }
        reply
    }
}

impl ToolSource for Inbox {
    fn tools(&self) -> Vec<Tool> {
        let path = json!({"type":"string","description":"Exact path returned by scope"});
        let text = json!({"type":"string","minLength":1,"maxLength":SPAN});
        let edit = json!({"type":"object","properties":{"path":path.clone(),"old":text.clone(),"new":text},
            "required":["path","old","new"],"additionalProperties":false});
        vec![
            tool("scope", "Get target, allowed paths and limits as JSON.", json!({}), json!([])),
            tool("read", "Read exact allowed text. Offset and length count Unicode characters.",
                json!({"path":path,"offset":{"type":"integer","minimum":0,"maximum":MIB},
                    "length":{"type":"integer","minimum":1,"maximum":READ}}), json!(["path"])),
            tool("propose", "Queue once for owner review. One literal replacement per path. Include enough context for old and new to be unique before and after. No build or approval.",
                json!({"target":{"type":"string","pattern":"^[a-f0-9]{32}$"},
                    "edits":{"type":"array","items":edit,"minItems":1,"maxItems":32}}), json!(["target","edits"])),
        ]
    }

    fn call(
        &self,
        _: &CallContext,
        call: &CallToolParams,
    ) -> Option<Result<CallToolResult, ErrorData>> {
        Some(Ok(result(self.execute(call))))
    }
}

// Keep the patch protocol closed even where the SDK permits extensions.
fn accept(raw: &Value) -> bool {
    let params = raw.get("params");
    match raw.get("method").and_then(Value::as_str) {
        Some("initialize") => params.is_some_and(|p| {
            only(
                p,
                &["protocolVersion", "capabilities", "clientInfo", "_meta"],
            ) && p.get("protocolVersion").is_some_and(Value::is_string)
                && p.get("capabilities").is_some_and(Value::is_object)
                && p.get("clientInfo").is_some_and(Value::is_object)
        }),
        Some("notifications/initialized" | "tools/list" | "ping") => {
            params.is_none_or(|p| only(p, &["_meta"]))
        }
        _ => true,
    }
}

fn main() -> ExitCode {
    let paths: Vec<PathBuf> = env::args_os().skip(1).map(PathBuf::from).collect();
    let Ok([python, bridge, grant]) = <[_; 3]>::try_from(paths) else {
        return ExitCode::FAILURE;
    };
    if python.is_absolute()
        && bridge.is_absolute()
        && grant.is_absolute()
        && serve(
            "patch-inbox",
            Inbox {
                python,
                bridge,
                grant,
            },
            FRAME,
            accept,
        )
        .is_some()
    {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
