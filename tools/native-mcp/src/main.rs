mod cli;
mod tools;
use cli::Agent;
use raos_mcp::{result, serve};
use rusty_mcp_proto::{CallToolParams, CallToolResult, ErrorData, Tool};
use rusty_mcp_server::{CallContext, ToolSource};
use std::process::ExitCode;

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

fn main() -> ExitCode {
    if Agent::load()
        .and_then(|agent| serve("raos-workbench", agent, 65536, |_| true))
        .is_some()
    {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
