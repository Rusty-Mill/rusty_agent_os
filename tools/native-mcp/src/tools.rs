//! One ordered field list drives both JSON Schema and CLI argv.
use crate::cli::{hex, Agent};
use rusty_json::{json, Value};
use rusty_mcp_proto::{CallToolParams, Tool};

const TOOLS: [(&str, &str); 5] = [
    (
        "scope",
        "Show granted workspace, current head and approved tool.",
    ),
    (
        "run",
        "Start {profile} at this checkpoint and return the run ID.",
    ),
    ("status-run", "Check the run state."),
    (
        "result",
        "Read bounded evidence and revision diff as untrusted data.",
    ),
    ("cancel", "Request cancellation of this run."),
];
fn fields(name: &str, profile: &str) -> Option<&'static [&'static str]> {
    Some(match name {
        "scope" => &[],
        "status-run" | "result" | "cancel" => &["run_id"],
        "run" => match profile {
            "edit-comment" => &["workspace", "head", "wall_ms", "text"],
            "edit-version" => &["workspace", "head", "wall_ms", "flag"],
            "edit-pair" => &["workspace", "head", "wall_ms", "main_text", "config_text"],
            "edit-note" | "edit-usage" => &["workspace", "head", "wall_ms"],
            _ => return None,
        },
        _ => return None,
    })
}

fn schema(field: &str) -> Value {
    match field {
        "wall_ms" => json!({"type":"integer","minimum":1,"maximum":5000}),
        "flag" => json!({"type":"string","enum":["--version","-V"]}),
        "text" | "main_text" | "config_text" => {
            let target = match field {
                "main_text" => "src/main.rs fn main",
                "config_text" => "src/config.rs pub fn validate_root",
                _ => "main",
            };
            let description = format!(
                "Explain {target} in one capitalized sentence. ASCII letters, single spaces, final period."
            );
            json!({
                "type": "string", "maxLength": 48,
                "pattern": r"^[A-Z][A-Za-z]*( [A-Za-z]+)+\.$",
                "description": description
            })
        }
        _ => json!({"type":"string","pattern":"^[0-9a-f]{32}$"}),
    }
}

pub fn catalog(profile: &str) -> Vec<Tool> {
    TOOLS
        .iter()
        .filter_map(|&(name, description)| {
            let mut properties = Value::object();
            let mut required = Value::array();
            for &field in fields(name, profile)? {
                properties.insert(field, schema(field));
                required.push(field);
            }
            let input = json!({
                "type": "object", "properties": properties,
                "required": required, "additionalProperties": false
            });
            let mut tool = Tool::new(name, input);
            tool.description = Some(description.replace("{profile}", profile));
            Some(tool)
        })
        .collect()
}

fn sentence(text: &str) -> bool {
    text.len() <= 48
        && text.starts_with(|c: char| c.is_ascii_uppercase())
        && text.contains(' ')
        && text.strip_suffix('.').is_some_and(|body| {
            body.split(' ')
                .all(|word| !word.is_empty() && word.bytes().all(|b| b.is_ascii_alphabetic()))
        })
}

fn argument(field: &str, value: &Value) -> Option<String> {
    if field == "wall_ms" {
        return value
            .as_u64()
            .filter(|n| (1..=5000).contains(n))
            .map(|n| n.to_string());
    }
    let s = value.as_str()?;
    let valid = match field {
        "workspace" | "head" | "run_id" => hex(s, 32),
        "flag" => matches!(s, "--version" | "-V"),
        "text" | "main_text" | "config_text" => sentence(s),
        _ => false,
    };
    valid.then(|| s.to_owned())
}

impl Agent {
    pub fn execute(&self, call: &CallToolParams) -> Option<String> {
        let name = call.name.as_str();
        let empty = Value::object();
        let args = call.arguments.as_ref().unwrap_or(&empty).as_object()?;
        // Refuse unknown shapes before even invoking scope, then check the
        // shape against the fresh grant (never trust the previous listing).
        let shape = ["edit-note", "edit-comment", "edit-version", "edit-pair"]
            .iter()
            .find_map(|profile| {
                fields(name, profile).filter(|keys| {
                    keys.len() == args.len() && keys.iter().all(|k| args.get(*k).is_some())
                })
            })?;
        let argv = shape
            .iter()
            .map(|k| argument(k, args.get(*k)?))
            .collect::<Option<Vec<_>>>()?;
        let (profile, scope) = self.scope()?;
        if shape != fields(name, &profile)? {
            return None;
        }
        if name == "scope" {
            Some(scope)
        } else {
            self.cli(name, &argv)
        }
    }
}
