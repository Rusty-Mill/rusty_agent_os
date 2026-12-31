# Propose a CLI version switch

An owner can authorize one choice of spelling per run on a managed Workbench copy. The proposed child prints `raosd ` and the Cargo package version only for the chosen switch with no further arguments. The installed CLI gains neither switch.

1. With the owner credential on stdin, use `raosd grant-version PRIVATE_DIR ID TTL_SECONDS`. Deliver the returned credential privately to the agent. As with other grants, it is scoped to one workspace and expires on restart.
2. With that credential on stdin, `raosd scope PRIVATE_DIR` reports the workspace, head and `edit-version`. Use `raosd run PRIVATE_DIR ID HEAD WALL_MS FLAG` with exactly `--version` or `-V`. No text, path, patch or extra argument is accepted. Other grants cannot request this edit.
3. Check `status-run` or request `cancel` with the run ID. A completed `result` lists `M src/main.rs` after its header. Owner `preview` also shows `version FLAG` and, if applicable, `review rejected`.
4. Review the exact run, original target head and output revision before using `raosd accept PRIVATE_DIR RUNID TARGET_REV OUTPUT_REV` or `reject` with the same arguments. Direct promotion of this child is blocked. Stale decisions fail. Acceptance changes only the managed workspace, not the import source or running service.

The supervisor requires `src/main.rs` to match the source compiled into the daemon byte for byte. Immediately after the unique `    let op = args.next().ok_or_else(usage)?;` line, the bounded worker supplies this fixed insertion (shown for `--version`; the other choice changes only the quoted flag):

```rust
    if op == "--version" && args.len() == 0 {
        println!("raosd {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
```

The journal binds the selected flag to the run. Result, preview and acceptance compare the saved output against the exact expected edit. Completion is not evidence that the proposal compiled or passed tests. The daemon does not build, execute, install or release the proposed program.

Run the service checks as a non-root user from `workbench/`:

```sh
python3 -m unittest test_service.Service.test_version_review test_service.Service.test_version_scope_and_cancel
```
