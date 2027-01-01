# Workbench 0.8 · offline qualification (#2053, #2054)

**Decision:** a clean run qualifies one local coding preview, not a release.
Keep the build, owner tools, pins and evidence private. There is no production
install, provider account, signing step, tag or deployment in this procedure.

## Reference environment

Use a dedicated unprivileged x86-64 Linux account with trusted checkout,
ancestors, environment and PATH. Use an idle machine with at least 6 GiB
available before boot **in addition to** scratch use, a short executable
private scratch parent outside Git (allow 2 GiB), and no competing builds.
Check `df -h`, `free -h` and any container limits first. The minimum space
checks do not reserve resources. Use Bash, GNU coreutils/tar/cpio, gzip,
Git, Python 3.13+ with the MCP SDK, Node with the TAP test reporter, the
system linker and offline Rust 1.101.0. No network fetch is needed.

Provision the [package inputs](package.md), [BuildVM](buildvm.md) assets
and an older trusted **coding** package compatible with this selector. Set
these exported variables before running (paths are absolute):

| Variables | Required input |
|---|---|
| `RAOS_MILL_ARCHIVE`, `RAOS_MUX_ARCHIVE` | Pinned Mill and Mux source tar files |
| `ATTEST_CLI`, `ATTEST_PIN` | Trusted Attest executable and independent SHA-256 |
| `ASSETS`, `SANDBOX_PIN` | Private kernel, base.cpio, sandbox and sidecar directory; expected sandbox binary SHA-256 |
| `OLD_TAR`, `OLD_SHA`, `OLD_PIN` | Prior preview tar, trusted archive SHA-256 and independent manifest SHA-256, using the same sandbox pin |
| `RUSTUP_HOME`, `QEMU_ROOT` | Stable GNU toolchain and private Debian QEMU prefix containing `usr/bin/qemu-system-x86_64`, `usr/lib/x86_64-linux-gnu`, `usr/share/{qemu,seabios}` |

The reference PATH selects that QEMU wrapper and Rust installation. The
outer initramfs uses the BuildVM base, `/usr/lib64` runtime layout, util-linux
`/usr/bin/setpriv`, BusyBox, Python and SeaBIOS. Never substitute a downloaded
image or learn a pin from the installation under test. The harness assumes
trusted build inputs, not arbitrary archives. It does not authenticate who
built them. Keep the trusted checkout, `installation.py` and expected digests
separate from the app.

From the clean checkout use a **nonexistent**, canonical output path:

```bash
bash tests/qualification/run.sh "$PRIVATE_PARENT/q08"
```

`--host-only` as a second argument explicitly omits VM qualification. Each
run clones locally without hardlinks (the verifier fixtures need HEAD and the
index), builds twice serially at the same absolute directory, and records
source, digests and suite logs. Changing the build path can change Cargo
artifacts. Compare the two archives and manifests **within** one run, not
against another directory. The trusted historical fixture tests use fixed
repository edits. All recording-provider proposals run only in nested QEMU.

## Release readiness checklist

- [ ] Match `source.log` to the reviewed revision/tree. Require clean host
  suites, including installed launch, MCP, Mux, console, service, package,
  selector interruption, storage failure, recovery and Node tests. Record
  the two excluded pilots: historical 9607b89 BuildVM and separate FUSE VM.
  Review unexpected skips or missing tests; do not sum repeated test runs.
- [ ] Require identical pairs in `digests.log`, independent 63-entry inventory,
  external installation verification, damaged stylesheet refusal and recheck.
- [ ] `upgrade.log`: failed switch leaves the original selection; real verified
  daemon starts on both slots; rollback retains the **new** snapshot and bytes.
  This tests stopped copies, not live migration or physical power loss.
- [ ] `guest.log`: fresh UID 1000 with no effective capabilities, only loopback,
  no shared directory or disk, new revision after restore, clean service restart,
  retained workspace and stale-key denial. No reboot persistence claim.
- [ ] Decline BUILD in a separate recording session. Require clean exit,
  an unprepared proposal, empty scratch and the same workspace revision.
  Three distinct recording routes then require exact preview before SEND,
  separate BUILD, a pending diff each and bounded intentional shutdown.
  Accept Claude's passing edit then restore;
  refuse acceptance of Codex's failing test despite successful transport;
  reject Hermes's passing edit. Verify original bytes, scratch cleanup,
  offline history, tamper refusal and unchanged installed package. Review
  uses the real loopback HTTP API, not browser automation or a live model.
- [ ] Require `python3 -ISB tests/qualification/check_log.py "$PRIVATE_PARENT/q08/guest.log"`
  to accept the complete fresh control log. This validates ordered checkpoints,
  guest exit and outer transport, **not** independent guest attestation. A
  timeout or missing evidence is unresolved. Preserve failed logs, never
  append or replay an uncertain operation, and start a new disposable run
  after diagnosis. Do not publish raw terminal output, images or owner state.
- [ ] Independent review, required checks, merge and tree verification. If
  inputs changed, qualify the new candidate before making release claims.
  Distribution still requires owner approval and authenticated provenance.

**Next Workbench gate:** #2054, a managed copy of Workbench itself rather
than this small Rust fixture. Reuse Patchlab, Rusty Sandbox, Attest and the
existing owner review path (D25); exercise browser decisions and restoration
in the same guest. A real external-agent run needs separate provider consent
and spending authorization. Do not infer #2054 or its dependent #2055 from
an offline fixture pass.
