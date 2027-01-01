# Workbench 0.6 · local owner dashboard

Use a dedicated x86-64 GNU/Linux environment, Python 3.11+ and a private, unrecorded terminal under a non-root account. Only the trusted owner and Workbench may use this account. Never install over a running version. From the folder containing the trusted full archive, run:

```bash
umask 077 && mkdir -m 700 "$HOME/workbench-06" && tar -xzf workbench-0.6-linux-x86_64.tar.gz -C "$HOME/workbench-06" && "$HOME/workbench-06/bin/workbench"
```

For subsequent starts run `~/workbench-06/bin/workbench`. Open the loopback URL on the same Linux desktop and enter the browser code from the terminal. Keep it private. No remote binding or system service is needed. The default state directory is `~/.local/state/raos`; `--state /absolute/private/path` selects a separate session. Use Ctrl+C to stop cleanly. Lock clears the browser display but does not revoke grants or stop jobs. A forced launcher kill can leave the daemon running; an administrator must check the process before restarting. Do not delete active state.

## First run

1. Select `starter` and register a profile such as `Scout`. This names the built-in edit-note worker, not an external model or a shell.
2. Grant five minutes of access. Confirm **Run edit-note** against the current managed revision. Each run has a five-second limit.
3. Open the run, inspect its events and preview the saved result. Reject it or accept into the managed workspace. The approved source remains untouched. No automatic deployment.
4. Revoke access. Use **Export & verify** on the selected workspace to update the Rusty Attest ledger. Verification covers recorded events, not unsynced activity or proof that a workload told the truth.
5. Restart for a new browser code. Profiles, the last 20 run references, workspace history and ledger persist. Access must be granted again. Reopen a run to attach the read-only monitor; this does not resume a process.

After an ambiguous operation, check the timeline before acting. The dashboard may discard a local capability while the corresponding daemon grant lives until expiry (up to five minutes). A confirmed busy refusal preserves the grant for explicit revocation. Do not automatically repeat a change.

## 0.7 preview · Claude dispatch

The external profile registry stores local labels, not provider accounts. Preparing a brief does not contact anyone. Codex, Hermes and generic MCP recipients are manual handoffs. Only Claude dispatch is supported in this preview, and it is disabled by default.

On a dedicated trusted Linux account, use the full package, a trusted installed Claude CLI already signed in, and a private terminal. Start `bin/workbench --claude /absolute/path/to/claude`. The CLI runs as the owner; it must be trusted like the launcher and its local configuration. Never supply a model-generated executable or run untrusted local code on this account. Do not share the browser code.

1. Select the starter workspace. Revoke any existing local grant for it.
2. Register a Claude profile, select it and prepare a task such as “Run the scoped edit-note once and report the run ID.” This is a fixed edit, not open-ended code generation.
3. Review the task, recipient, workspace and revision. Confirm only if willing to send the task and metadata to the signed-in Claude account and incur possible usage charges. Never enter confidential text. One dispatch can be active at a time. All Claude labels use that same account.
4. Inspect the daemon-backed result. Only the owner may accept or reject it. Export evidence separately. Forgetting a label does not revoke provider credentials.

The model can request scope, one edit-note start at the approved revision (5 seconds), and its status through Rusty MCP. The trusted local bridge consumes the start opportunity before calling the daemon. The temporary grant lasts at most 120 seconds; the controller attempts earlier revocation. This is not a sandbox for third-party local binaries. Workspace file contents and credentials are not part of the task brief. The dashboard does not persist task text; provider-side retention is separate.

After the bridge receives a run ID and the daemon confirms it under the live grant, **Monitor Claude run** opens that run even if Claude has not exited. Use **Attach read-only** for redacted events. A short edit may finish before the first poll. Worker completion does not imply that review or promotion has occurred.

**Claude run history** retains the last 20 observed references in the private dashboard directory. Each reference stores only the profile name at dispatch, workspace ID and run ID. Removing a profile does not erase history. Restart without `--claude` to inspect a saved run without enabling dispatch. Opening a reference loads daemon events; it does not restore a grant, resume Claude or repeat a task.

Locking the display is not cancellation. After lost responses, interrupted shutdown, or an unknown outcome, check the workspace timeline before doing anything else. A crash before the reference is saved can leave a run visible only there. No automatic replay. Restart clears active dispatch status and grants.

## Private offline build

Use the [package prerequisites](package.md), the [Mux input archive](mux.md) and your trusted absolute [Attest CLI](attest.md). Build in a private directory. This bundles the supplied executable; review its provenance and distribution rights. The smaller CLI package remains available when both optional flags are omitted.

```bash
python3 -IB workbench/package.py "$private/desktop.tar" --mill-archive "$RAOS_MILL_ARCHIVE" --mux-archive "$MUX_ARCHIVE" --attest-cli "$ATTEST_CLI"
gzip -n -c "$private/desktop.tar" > "$private/workbench-0.6-linux-x86_64.tar.gz"
```

Rusty MCP is included for separate agent workflows. The disposable BuildVM sandbox and FUSE checkpoint-view pilots are separate tools, not launched by the dashboard.
