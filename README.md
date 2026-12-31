# rusty_agent_os

A portable, headless Rust operating system for resident and external agents.
The kernel protects resources. Userspace understands agents.

**Workbench bootstrap.** The Linux service has an owner-only management CLI.
Agent workloads, managed workspaces, MCP and the browser console are not enabled.
The native kernel is a parallel track, not a prerequisite for Workbench.

## Workbench · local service (#2041)

Use an unprivileged account reserved for the trusted service and its owner on
Linux (prefer a dedicated VM). **Never run agents as this user** or give them
its files, descriptors, processes or owner key. A private directory and a bearer
key are not isolation from arbitrary code running under the same UID. This is
management only, not the workspace admission protocol or a qualified job host.

Tested on x86-64 Linux with rustc and Cargo 1.101.0, a system C linker, Bash
and Python 3.14 (stdlib; use 3.11+). No external crates. From the repository
root, use a short, executable temporary path on a trusted local filesystem.
The following Bash example installs into a fresh user prefix, starts the
foreground daemon, waits for readiness, queries it and stops it:

```bash
(
  set -eu
  set +ax
  umask 077
  prefix=$(mktemp -d)
  run=$(mktemp -d)
  export CARGO_TARGET_DIR="$prefix/target"
  cargo build --offline --locked --release --manifest-path workbench/Cargo.toml
  cargo install --offline --locked --path workbench --root "$prefix"
  daemon="$prefix/bin/raosd"
  printf 'request_timeout_ms=1000\n' > "$run/workbench.conf"
  unset owner_key
  owner_key=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
  manage() { printf '%s\n' "$owner_key" | "$daemon" "$1" "$run"; }
  coproc SERVICE { manage serve; }
  pid=$SERVICE_PID
  read -r ready <&"${SERVICE[0]}"
  test "$ready" = ready
  manage status  # running
  manage stop    # stopping
  wait "$pid"    # verify exit, not just acknowledgment
  printf 'Installation: %s · configuration: %s\n' "$prefix" "$run"
)
```

`raosd serve|status|stop PRIVATE_DIR` reads exactly 64 hex digits, LF and
EOF from stdin. Generate a fresh random key on each launch and use it only
for that instance. Supply it by private pipe, never in arguments, files, logs
or exported variables. Keep tracing off. For a longer run, retain the key in
the trusted controller until stop. No service manager or global install is required.

- Use an absolute, owner-owned 0700 directory without symlinks or `..`.
  Ancestors must belong to root or this account and not be writable by others
  unless sticky. Keep the path stable, with `control.sock` under 108 bytes total.
- `serve` requires a private 0600 regular `workbench.conf` with just
  `request_timeout_ms=1000` (100–5000 ms, optional final LF). Invalid settings
  fail before listening. A duplicate bind fails without removing anything.
  After an abnormal exit verify the old daemon is gone and use a fresh directory.
- The only listener is `control.sock` (Unix stream, 0600). One request per
  connection: key line, exact `status` or `stop` bytes, then write half-close.
  Replies are LF-terminated `running`, `stopping`, `unauthenticated` or
  `invalid_request`. Frames of 128 bytes or more and timed-out reads are dropped.
  The daemon handles one connection at a time; this is not flood protection.

Run unit checks and the installed-binary acceptance suite (including unauthorized
status/stop, bad configuration, disconnects, restart and socket cleanup):

```sh
cargo test --offline --locked --manifest-path workbench/Cargo.toml
python3 -B workbench/test_service.py -v
```

## Foundation checks

From the repository root on Linux with Python 3.11+:

```sh
python3 -B -m unittest discover -s fixtures/workbench -v
python3 -B -m unittest discover -s tests -v
```

See the [Workbench admission contract](docs/workbench/contracts.md) and
[K0 boot contract and harness instructions](docs/k0.md). Fixture results do not
prove live Linux enforcement or a guest boot.

For a real [freestanding serial boot](docs/k0.md#boot-the-freestanding-kernel-2046),
use disposable x86-64 Linux with Rust (`x86_64-unknown-none`), GNU binutils,
xorriso, QEMU and SeaBIOS. From the repository root:

```sh
out=$(mktemp -d)
python3 -B tests/worker.py "$out/worker"  # build, gate and check ring-3 serial IPC
python3 -B tests/boot.py "$out/boots"     # pre-userspace and panic regressions
```

The default ISO runs one Rust supervisor. Two offline boots must report
`Worker executions=0`; an invalid profile must report only recovery after
an error. The two pre-userspace fixtures must still fail the Worker gate.

| Start here | Question |
| --- | --- |
| [Vision and principles](docs/vision.md) | What should an owner be able to do? |
| [System architecture](docs/architecture.md) | Where does a request run, and who can stop it? |
| [Decision register](docs/decisions/README.md) | What did we agree on, and why? |
| [Ecosystem and reuse](docs/ecosystem.md) | What can we adapt instead of rebuilding? |
| [Engineering roadmap](docs/roadmap.md) | What ships in each release, and how do we test it? |