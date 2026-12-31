# Export a checkpoint for a private view

On the owner host, call `tools.views.checkpoint.export(raosd, root, owner,
workspace, revision)` with trusted paths to the daemon binary and its private
runtime, the owner key as bytes (optional final LF), and the workspace and
snapshot IDs. Use a disposable, trusted fixture with no concurrent writers.
The key goes to the CLI on stdin. Only the returned relative paths and file
bytes belong in the private guest transfer, never the key or runtime paths.

The helper looks up the exact snapshot in `raosd history`, invokes the existing
`raosd branch`, then checks the child receipt and branch origin against the
response, parent, snapshot base head and revision. It reads the new child,
not the live parent or the newest snapshot. A wrong key, agent grant, foreign
revision or inconsistent receipt fails the export. There is no fallback.

**Branching creates a persistent workspace and event.** Even if extraction
fails, the branch may already exist. There is no automatic deletion or retry.
Inspect the workspace list and events before retrying; repeated exports consume
storage and workspace slots. The limits below apply after materialization.

The result is a flat `dict[str, bytes]` of contents only, not modes, timestamps
or a restorable archive. Paths use `/` between nonempty ASCII components
matching `[A-Za-z0-9_.-]+`, excluding `.` and `..`. The whole export fails for
empty directories, links (including multiply linked files), special files,
unsupported names, more than 128 files or more than 1 MiB in total. Empty
files are supported. The helper neither runs the contents nor mounts anything.

From the repository root with the offline Rust toolchain, run as a non-root
user with `TMPDIR` and `CARGO_TARGET_DIR` pointing to private scratch space:

```sh
python3 -B -m unittest discover -s tests -p test_view_checkpoint.py -v
```
