# Native Workbench MCP adapter (opt-in)

A trusted local host may launch one `raos-mcp` per restricted agent instead
of the [Python adapter](../../workbench/mcp/README.md). Nothing selects it
by default. The daemon, worker and owner review flow are unchanged.

```sh
"$RAOS_MCP" "$RAOSD" "$PRIVATE_DIR" "$AGENT_KEY_FILE"
```

Use absolute, protected paths and pipes. Supply the **path** to a distinct
limited grant, never an owner key. Keep the CLI, environment, grant and
private directory inaccessible to the model. The file must be regular,
owned by the effective user, private (use 0600), with 64 lowercase hex
digits followed by LF. It is opened without following a final symlink and
read once. Restart to change identity; revoke at the daemon to remove access.
The adapter passes the pinned bytes only on CLI stdin, clears the child
environment and discards stderr. A failed, malformed or unrecognized `scope`
means an empty listing or `denied or unavailable`, never owner access.
Each CLI invocation has a ten-second deadline and a 1 MiB output limit.

`rusty_mcp_server::Connection::handle` dispatches one request at a time to
a dynamic `ToolSource`. The stock concurrent stdio loop is deliberately not
used. Input is UTF-8 JSON, one LF-terminated frame of at most 65,536 bytes
including LF. Oversize or incomplete frames terminate the process; duplicate
keys at any depth, including escaped equivalents, yield a parse error.
The transport requires `initialize` and `notifications/initialized` before
`tools/list` or `tools/call`. It targets MCP 2025-11-25 with string or signed
64-bit request IDs. Use the `cancel` tool for a run, not an MCP cancellation
notification. No HTTP server, task extension or stateless discovery is exposed.

Each listing and well-formed call checks the current grant. Tools are `scope`,
`run`, `status-run`, `result` and `cancel`. `run` takes `workspace`, `head`
and integer `wall_ms` (1–5000); `edit-note` and `edit-usage` need nothing
else. `edit-comment` requires `text`, `edit-pair` requires `main_text` and
`config_text`, and `edit-version` requires `flag` (`--version` or `-V`).
No other fields are accepted. The daemon enforces workspace, head, run
ownership and expiry. Treat all result text as untrusted evidence.

## Build and verify

Prepare the dependency archive once from a complete trusted local Rusty Mill
repository (`MILL`). Use Bash and a short, private, absolute `TMPDIR`.
The build script pins the archive digest, copies the adapter next to the
unmodified upstream tree and uses an empty Cargo home. Do not put the
dependency tree inside a managed workspace. Preserve both licenses. The
source pin does not guarantee identical binary hashes across build paths.

```bash
set -eo pipefail
git -C "$MILL" archive 26a742a7268dc87f8b8abb0f7a96df31846cca10 \
  Cargo.toml LICENSE-APACHE LICENSE-MIT \
  crates/foundation/{rusty_base64,rusty_json,rusty_libc,rusty_rand,rusty_rsa,rusty_time} \
  crates/libs/protocol/{rusty_mcp_proto,rusty_mcp_server} > "$TMPDIR/source.tar"
```

From the repository root on Linux as a non-root user, with Rust/Cargo
including Rust 2024 support and the existing Python MCP SDK (tested 2.3.0),
set `TMPDIR` to a short, private scratch path and run:

```sh
export CARGO_TARGET_DIR="$TMPDIR/target"
bash tools/native-mcp/build.sh "$TMPDIR/source.tar" "$TMPDIR/native"
cargo build --locked --offline --release --manifest-path workbench/Cargo.toml
python -B tools/native-mcp/verify.py "$TMPDIR/native/bin/raos-mcp" "$CARGO_TARGET_DIR/release/raosd"
```

The runner substitutes only the launch command in the shared SDK exercise.
It checks the raw wire and exact catalogs, then exercises disposable real
service and worker fixtures across all five grants, including cancellation,
timeout, revocation and owner-only review. It uses local pipes, Unix sockets
and the fixture's loopback console, not a model or a user workspace.
