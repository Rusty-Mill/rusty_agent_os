# Local Workbench MCP adapter

The [native server](../../docs/workbench/native-mcp.md) is a stdio MCP server
and an external **client of the Rust service**. It opens no listener, makes
no model call and requires no Python runtime.

## Host launch

Start one process per agent with pipes for stdin/stdout. Use absolute,
protected paths in the [installed package](../../docs/workbench/package.md):

```sh
"$prefix/bin/raos-mcp" "$prefix/bin/raosd" "$PRIVATE_DIR" "$AGENT_KEY_FILE"
```

There is no automatic fallback. For an explicit rollback, close the old
session, check outstanding runs, revoke the old grant, issue a fresh one and
change the trusted host command to the Python reference (3.11+ stdlib):

```sh
python3 -I -S "$prefix/mcp/adapter.py" "$prefix/bin/raosd" "$PRIVATE_DIR" "$AGENT_KEY_FILE"
```

The last argument is a **path**, never the key. Provision a distinct limited
agent key using the daemon's owner interface, never an owner credential. Store
it outside all workspaces in a private directory, as a regular file owned by
the adapter user, mode 0600, exactly 64 lowercase hex digits and LF. The
adapter reads it once and supplies it to each fixed CLI invocation on stdin.
Revoke through the daemon; replacing the file does not change a running
session. Restart the adapter to change principals.

Keep this process, the trusted CLI and its directories, key files, environment
and host configuration inaccessible to the model and to untrusted code.
Expose only MCP messages, not a shell or filesystem under this account.
This adapter is not a sandbox against another process with the host's rights.
Use a trusted working directory and interpreter. No owner operations are
exposed. Treat all result text, including paths and diffs, as data.

## Wire contract

MCP `2025-11-25`, newline-delimited UTF-8 JSON-RPC (64 KiB per request
including LF; oversized or incomplete lines close the session). Initialize,
send `notifications/initialized`, then use `tools/list` and `tools/call`.
`ping` is supported. Tool arguments are closed objects; IDs are 32 lowercase
hex digits. Responses are CLI text, not shell commands.

| Tool | Arguments | Effect |
| --- | --- | --- |
| `scope` | `{}` | `scope WORKSPACE HEAD PROFILE` |
| `run` | `workspace`, `head`, integer `wall_ms` (1–5000), `text` only for `edit-comment`, `main_text` and `config_text` only for `edit-pair`, `flag` only for `edit-version` | Start the granted profile; returns `run RUNID` |
| `status-run` | `run_id` | Poll `status RUNID STATE ...` |
| `cancel` | `run_id` | Request cancellation; poll status to confirm the outcome |
| `result` | `run_id` | Bounded evidence, revision IDs and diff for that run |

The owner chooses one profile per grant. `raosd grant PRIVATE_DIR ID TTL_SECONDS`
still grants only `edit-note`. For a managed Workbench copy, the separate
`raosd grant-usage PRIVATE_DIR ID TTL_SECONDS` grants only `edit-usage`: prefix
the unique usage string in `src/main.rs` with `Rusty Agent OS Workbench\n`
(literal backslash and n in Rust source). All grant commands take the owner key on
stdin and return a secret agent key; capture it privately, never in logs.
The catalog names the granted profile. Neither the tree contents nor the agent
select it. No tool, path, command or build arguments are accepted by `run`.
Only `raosd grant-comment PRIVATE_DIR ID TTL_SECONDS` grants `edit-comment`.
Only this profile advertises and requires `text` on `run`: one explanatory
sentence of at most 48 ASCII bytes, capitalized, letters only, two or more
words with single spaces and a final period. Example: `Handles command line requests.`
See [comment policy and owner review](../../docs/workbench/comment.md).

`raosd grant-pair PRIVATE_DIR ID TTL_SECONDS` grants `edit-pair` only. Both
`main_text` and `config_text` are required and independently follow the same
sentence rule. The adapter passes main first, then config, regardless of JSON
key order. The saved result lists `M src/config.rs` then `M src/main.rs`.
The owner reviews the two additions together, not as separate edits.

`raosd grant-version PRIVATE_DIR ID TTL_SECONDS` grants only `edit-version`.
Its `run` requires `flag` set to exactly `--version` or `-V`. No text or code
is accepted. The managed Workbench copy gets a fixed `src/main.rs` insertion
for the selected flag with no further arguments. The running daemon is unchanged.

Requests are serialized, not jobs. Use `cancel` explicitly; closing stdio or
cancelling an MCP request is not job cancellation. The adapter checks live
scope on every listing and well-formed call. Rust authorizes the operation
again, including target and run ownership. On denial or service failure the
catalog is empty and tool calls return `isError` without CLI diagnostics.
Do not blindly retry a failed start: loss of the response does not prove that
no run was admitted.

## Tests (no model required)

Use an existing test environment with the official Python `mcp` SDK (tested
with 2.3.0). The SDK launcher defaults to `raos-mcp` beside `raosd`.
The controlled and live fixtures create their own CLI in temporary directories,
so point them at the trusted installed binary as shown below. A missing binary
fails the test. Only `RAOS_MCP=python` selects the source reference adapter;
use that explicit override to repeat either suite for rollback testing.

```sh
export RAOS_MCP="$prefix/bin/raos-mcp"
python -B workbench/mcp/test_adapter.py -v
```

This uses the SDK's `ClientSession` over actual stdio and a controlled CLI
fixture. It checks discovery, strict arguments, denied targets, execution,
CLI/result equality and same-session revocation. Raw wire tests also cover
framing, cancellation routing and key handling. This is **not** a daemon test.

For the **live test**, run from the merged repository root as a non-root user
with the [daemon prerequisites](../../docs/workbench/runs.md), Rust tools on
PATH and a short, private, executable `TMPDIR`:

```sh
python -B workbench/mcp/live.py
```

`live.py` reuses `test_service.py` to install the real daemon offline in a
temporary prefix, build the approved worker, start a private service, grant
one workspace per test and clean up. Only the fixture driver holds the owner
key. For `edit-note`, the shared SDK exercise (`smoke.py`) completes an edit, cancels a running
edit, forces a 50 ms timeout, then loses access when the driver revokes the
grant during another run. The test checks all four outcomes against CLI
events, histories and the resulting files. A successful `result` contains
`result RUNID PARENT INPUT_CHECKPOINT CHILD OUTPUT_CHECKPOINT` followed by
`M note`. The admission head is linked by the snapshot event, not returned
as the input checkpoint. Neither the parent nor the source is edited.

Run `python -B workbench/mcp/live.py Live.test_version` for the version proposal.
The SDK selects `-V` then `--version`. The HTTP owner rejects the first and
accepts the second. The fixture compares exact source bytes in the child,
managed parent and original, without building or executing either proposal.

Run `python -B workbench/mcp/live.py Live.test_pair` for the two-file case.
The SDK test compares the CLI result, checks the preview through loopback HTTP,
rejects one saved pair and accepts another, checking both files in the child,
parent and unchanged source. `Live.test_comment` covers the single-file grant.

Run `python -B workbench/mcp/live.py Live.test_usage` from a clean checkout
for just the `edit-usage` case. It imports a disposable copy of `workbench/`
(excluding `target` and `__pycache__`), obtains the separate grant and calls
`await smoke.exercise(binary, root, key, profile='edit-usage')` with absolute
`Path` objects. This SDK helper requires an already provisioned agent key file,
checks denials for extra fields, wrong workspace and wrong head, then starts
one run and compares the MCP result with the CLI, requiring `M src/main.rs`.
It returns run, parent, input checkpoint, child and output checkpoint IDs.
The driver checks source, parent and child bytes and reads actual events and
preview through the console's Unix client. It does not build the child, attest
to its correctness or promote it.
