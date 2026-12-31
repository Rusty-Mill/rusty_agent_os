# Checkpoint views: disposable Linux pilot

The owner selects two distinct checkpoints of one workspace. The [exporter](view-export.md) uses the daemon's authenticated branch operation. This leaves real branch records; it does not change the original head. Use only disposable fixtures. The experiment transfers selected file names and bytes, not daemon history, original file permissions, owner credentials or the ledger, into a networkless VM. Backing copies have no write bits and are private to the guest supervisor. Two read-only FUSE mounts assign slots `a` and `b` to separate Linux identities (1001 and 1002). These are fixed test identities, not portable agent grants.

The trusted readers check contents, sibling and backing access denial, and refused mutations. Both hold a file open. The owner driver kills and reaps A before sending `REVOKE`, confirms A is gone while B can still read, then reaps B and closes the second supervisor's control pipe. A missing marker, uncertain unmount or deadline means no success; destroy the entire VM rather than retrying an action. No host mount or shared disk is used. The test doesn't simulate malicious agents or arbitrary process trees. It does not promise erasure of copied bytes or revocation of descriptors passed to other processes.

## Repeat the gate

Use the [pinned offline build](../../tools/views/README.md), trusted [VM assets](buildvm.md), a matching `raosd` and the [Attest CLI](attest.md). Run as a non-root operator with the project Rust and QEMU tools on PATH. Use a short private scratch path for Unix sockets.

```sh
umask 077
export TMPDIR=/absolute/private/scratch
export VIEW_ASSETS=/absolute/guest-assets
export VIEW_BINARY=/absolute/build/bin/raos-view
export VIEW_DAEMON=/absolute/bin/raosd
export ATTEST_CLI=/absolute/bin/attest-cli
python3 -IB tests/test_views.py
```

The test uses a temporary daemon and ledger. To keep receipts, an owner harness can pass a separate persistent `Ledger` to `tools/views/pilot.py:run`. Use owner-controlled absolute paths outside managed trees, with private scratch and ledger directories. A request receipt precedes branch creation; four guest observation receipts follow only after a complete ordered transcript and matching content hashes. A failed launch can leave branches and an unconfirmed request. A ledger fault after shutdown may leave incomplete observations. Never replay provisioning to repair evidence. The transcript is diagnostic, not proof of a trustworthy guest or permission for further actions. This pilot neither changes the default Workbench installation nor mounts live workspaces.
