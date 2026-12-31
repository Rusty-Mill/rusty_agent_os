# Disposable Workbench build experiment

From the **trusted checkout**, as a non-root owner, supply a clean, stationary Workbench package (the directory containing `Cargo.toml`, not the repository). Keep the runner, inputs and private scratch separate. Do not run a copy of these tools supplied by a candidate.

```sh
# Set PATH to the trusted private QEMU wrapper and RUSTUP_HOME to private rustup.
# BUILDVM_ASSETS contains the verified kernel and base.cpio; BUILDVM_SCRATCH is mode 0700.
set -eo pipefail
export BUILDVM_ASSETS BUILDVM_SCRATCH
BUILDVM_FIXTURE=$(mktemp -d "${BUILDVM_SCRATCH:?}/fixture.XXXXXXXX")
export BUILDVM_FIXTURE
git archive 9607b898a793e503fb88a6959e8e362cf8aace77:workbench | tar xf - -C "$BUILDVM_FIXTURE"
python3 -I tools/buildvm/test_buildvm.py  # opt-in trusted pilot; skips without assets
python3 -I tools/buildvm/run.py "$BUILDVM_ASSETS" "$BUILDVM_SCRATCH" "$candidate"
```

The second command copies files, not host build results. In a fresh VM it runs `cargo build --locked --offline` then `cargo test --locked --offline -- --test-threads=1`. No registry cache or incremental builds. Tests run serially, including Workbench worker tests that call rustc directly. The host never invokes Cargo, rustc, package scripts or a guest binary.

For the repeatable demonstration use `"$BUILDVM_FIXTURE" --pilot` instead of `"$candidate"`. The test uses the same exported fixture, not the evolving checkout. This requires the exact 9607b89 package file digest. The guest builds the unchanged CLI, checks that `--version` fails with usage, inserts the fixed [version proposal](version.md) into its working copy, rebuilds and checks exact stdout `raosd 0.1.0-dev` plus newline. `-V` and an extra argument must still fail. A deliberate `compile_error!` must produce the expected rustc failure. The Rust test suite then runs on the proposal. No grant, daemon, acceptance or deployment is involved.

**Diagnostic output only.** QEMU exit zero only means the emulator exited normally, even if compilation failed or the kernel panicked. Inspect the untrusted serial transcript for failures. The opt-in regression test checks observations only for the pinned trusted fixture; never use guest output, including apparent process status, as certification, approval or permission to install. Candidate code could print any of it. No binary is returned.

## Requirements and limits

- Tested with a local x86-64 Linux host, Python, GNU cpio, private QEMU with seccomp and firmware, the pinned Debian kernel and BusyBox/Python base archive. SHA-256 pins check previously verified assets; no download or fresh signature validation. Requires the compatible host `/usr/lib64` glibc startup objects/runtime and cap-ng, `/usr/bin/setpriv` and a trusted stable GNU Linux rustup tree (Rust 1.101.0). The guest `cc` adapter translates that rustc's link arguments to bundled rust-lld; it is not a general C toolchain.
- Provide only a reviewed, secret-free export. No hidden paths, links, devices, caches or target directory. Limited to 512 entries, 4 MiB of file data, simple ASCII names and 12 directory levels. Digest covers sorted relative path components (path bytes, NUL, raw SHA-256 of contents per file), not modes or empty directories. The parent must freeze the export and trust its ancestors; this is not an atomic snapshot of a live directory.
- One boot at a time. TCG, two vCPUs, 3072 MiB RAM, 768 MiB guest tmpfs, no disk, host mounts, monitor, NIC or listener. Only loopback exists and is not brought up. Init drops to UID/GID 1000 without supplementary groups, with no-new-privileges and all capability sets empty before accessing package contents. Overlay and initramfs use about 1.2 GiB of private host scratch; normal exit removes both. Clean up abandoned private scratch after forced termination.
- Host kills the VM at 900 seconds or above 256 KiB of serial data. Controls are sanitized for display. Neither the limits nor an isolated emulator are a security proof. This pilot is for trusted fixtures, not a hostile-code service.
