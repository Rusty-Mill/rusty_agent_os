# Workbench owner console (#2051)

Graph, inventory and timeline for one trusted local Workbench owner.
Use a modern browser on the **same trusted Linux host** as the daemon. Do not
forward the port, place it behind a proxy, use it in a shared browser profile,
or give workloads access to the service account or its browser session.

With the daemon running as described in the repository README, use the same
private stdin pipe as `raosd list` (example for the trusted Bash controller):

```bash
set +ax
printf '%s\n' "$owner_key" | python3 -B workbench/console/serve.py "$run"
```

Use Python 3.11+ from a checkout you trust. The console binds a fresh port on
IPv4 `127.0.0.1` only. Manually open the exact address printed on the controlling
terminal and type the **browser code** shown below it. This random code is
independent of the daemon key and works only for this console process. Do not
paste either into a URL, issue, log, or any other page. Do not use a terminal
with shared recording or a browser that saves the code. Locking or leaving
the page clears its in-memory code and displayed data; stop the console with
Ctrl-C to invalidate the code across all pages. If the daemon restarts with a
new owner key, stop and relaunch the console with that key.

- **Graph:** choose a workspace, then follow its run IDs. When the branch
  event names an authorized parent, follow the parent link to its workspace.
- **Inventory:** select the same workspaces or runs as rows. The selected run
  shows the recorded principal, grant label, tool and input/output revisions
  when present. This is not a live grant catalog or an admission decision.
- **Timeline:** see the selected workspace or the selected run's entries. No
  raw job output is served. Rows are ordered by workspace sequence, not clock.
  The page fetches up to 64 entries at a time and retains the latest 256 loaded
  entries for the selected workspace; switching workspace replays from zero.
  Use the CLI to read older evidence. Empty, denied and unavailable are distinct.
  A temporary failure hides the view. After reconnect with the same key and
  store, the page resumes at its last accepted cursor without re-running work.
- **Cancel (#2052):** select an accepted or running job and confirm its run ID.
  A stop acknowledgment is not a final result; follow the timeline or use
  `raosd status-run`. An already settled run is not undone. On a lost response,
  check the run before retrying. Locking the page cannot retract a sent request.
- **Preview (#2052):** select a successful run and choose **Preview saved
  result**. The owner-only `raosd preview PRIVATE_DIR RUNID` backs this view.
  It compares the run's immutable input and output checkpoints and shows the
  recorded target parent revision, saved child head and both heads at the time
  of the request. Differences flag a stale head; matching IDs do not rule out
  unsaved live changes. `M note` means the file changed; no content is served.
  Preview never publishes a change.

The browser is not given the daemon key, filesystem paths, a generic request
relay or private audit records. The only mutation is a same-origin, authenticated
POST to request cancellation through the daemon's existing owner API. Workspaces and events
come from the existing authenticated Unix interface. The HTTP page source has
no sample data; Node tests use explicitly synthetic event records. This is a
trusted local console, not a defense against same-UID code, a compromised
browser, or sustained local connection flooding.

```bash
cargo build --offline --locked --manifest-path workbench/Cargo.toml --target-dir workbench/target
RAOSD="$PWD/workbench/target/debug/raosd" python3 -B workbench/console/test_console.py
node --test workbench/console/model.test.mjs
python3 -B workbench/console/live.py
```

HTTP tests use the real daemon with disposable workspaces. The live test also
builds and runs the bounded edit worker; it matches run, checkpoint and child
publication IDs with the CLI, checks owner cancellation and its audited outcome,
and verifies that preview remains pinned across live changes and restart.
The original source is unchanged. Node tests cover display
projection (including synthetic verification) and the refresh deadline. These
tests do not drive a browser.
