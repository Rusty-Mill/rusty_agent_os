# Rusty Mux run monitor

The local owner console can follow a run in several tabs. Select its workspace, select the run and click **Attach read-only**. The panel shows the daemon's current status and the most recent 12 matching redacted events. Grant this tab exclusive use of **Status** and **History** (last 40 matching events) for 30 seconds. Revoke releases it early. Other tabs can still watch. This is a coordination feature for one trusted owner, not an authorization boundary between owners.

The [Workbench package](package.md) includes browser assets but does not start or bundle the optional companion. From this checkout, with a local Rusty Mill repository containing `a7b63faa71126abc0e65f7fdc4551993a956f522`, use trusted tools as a non-root owner. Set `private` to an absolute private build directory and `mill` to the upstream checkout. Use fresh paths. The archive is distinct from the MCP one.

```bash
umask 077
export MUX_ARCHIVE="$private/mux.tar"
bash tools/mux/pack.sh "$mill" "$MUX_ARCHIVE"
bash tools/mux/build.sh "$MUX_ARCHIVE" "$private/mux"
python3 -IB tools/mux/test_build.py
node --test workbench/console/*.test.mjs
RAOSD="$prefix/bin/raosd" python3 -B -m unittest discover -s workbench/console -p 'test_*.py'
```

Build uses the original upstream manifests, an empty Cargo home and `--frozen`. Keep the companion and accompanying licenses in a trusted owner-only location. Follow the [console instructions](../../workbench/console/README.md), adding `--mux "$private/mux/bin/raos-mux"` to the `serve.py` invocation. Omit that option to disable it. Never use a binary from a managed workspace. The companion runs as the owner.

## Scope and recovery

The console supervises a private stdio child using `rusty_mux_core` sessions, blocks, clients and input leases, not the general terminal server. No PTY, raw stdout/stderr, shell commands, agent keystrokes, or control socket. The child receives opaque identifiers and fixed operations, not daemon credentials. Review, cancellation and execution authority remain separate. A lease does not permit changing a job.

Polling does not extend a lease. Idle attachments expire after 45 seconds; background tabs may have to reconnect. The limit is 64 attachments. Locking or switching clears the display and attempts detach. A lost reply or companion restart requires an explicit read-only reattach, not a repeated command. The monitor checks the workspace start event and queries `status-run` again; it cannot resume a stopped process or infer success from a prior screen. Unknown state remains unknown. The pilot deliberately scans from the beginning on each refresh, with a three-second scan budget and a maximum of 64 pages. Incomplete timelines (including 4096 or more workspace events) fail closed. Large scans may delay other console calls. Use the daemon CLI independently when needed.
