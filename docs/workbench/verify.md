# Verify the fixed Workbench usage edit (#2054)

Run the **trusted checkout's** verifier, never a script in the candidate. This is
an external comparison and test report, not a grant, signature, review, or
promotion. It has no service connection, owner key, or deployment step.

Use Linux as a non-root user with Python 3.10+, a trusted installed Rust
toolchain (Cargo and rustc together on an absolute PATH, default toolchain
installed if using rustup), and a system linker. Use a short, trusted, executable
scratch parent outside both inputs with no ambient Cargo config or enclosing
Cargo workspace. Keep the resolved TMPDIR short (e.g. under 40 bytes): one
Rust test binds a Unix socket under it. Supply trusted PATH, HOME, RUSTUP_HOME
and TMPDIR, not settings from the candidate.

From the trusted repository root, select the independently approved revision
and a **quiescent** candidate export. Both arguments are directories containing
Cargo.toml and src/, not repository roots. The verifier does not authenticate
the first argument; supplying untrusted source there would execute it.

```sh
export TMPDIR=/absolute/short/private/scratch
base=$(mktemp -d)
git archive 541159117bcd59f2b62de2c3ebe779255c16a8c1:workbench | tar -x -C "$base"
python3 -IB workbench/verify_candidate.py "$base" "$candidate"
```

Require the same relative names, directories (even empty ones), regular files
and bytes. Reject symlinks, multiply linked files and special entries. Ownership,
permissions and timestamps are not identity: service imports normalize metadata.
The sole change is to prefix the unique `usage: raosd serve|status|stop|list PRIVATE_DIR`
in `src/main.rs` with `Rusty Agent OS Workbench\n` (backslash and `n` in source).
Use stable local trees without submounts and trusted parent paths. This is not
an atomic filesystem snapshot or protection against concurrent writers.

Only after equality, materialize the pristine source and its independently
computed postimage in fresh private scratch, with separate homes, Cargo caches
and targets. No candidate bytes, settings or paths are supplied to Cargo.
Build both with `cargo build --locked --offline`, run each binary without
arguments (exit 1, empty stdout, usage on stderr), and require exactly the new
title and a real newline after `raosd: ` with the remaining output unchanged.
Run `cargo test --locked --offline` on the reconstruction. Tests use their own
temporary fixtures, including a private daemon; no installed daemon is touched.
Child processes get an allowlisted environment and closed stdin. Offline mode
is not a sandbox: trusted Rust code and tests execute with the caller's rights.

Exit 0 and `verified: true` indicate success. Otherwise reject. The single
bounded JSON line gives completed command exit statuses and usage matches,
not logs, paths or environment. An empty `checks` means no command completed.
After equality, `baseline_sha256` and `candidate_sha256` identify the compared
content, not a live workspace head. Sort relative paths by raw bytes, excluding
the root. Hash the concatenated records: ASCII `D` or `F`, path bytes, NUL,
and for files an unsigned 8-byte big-endian length followed by the data.

Repeat acceptance from a trusted checkout with `python3 -IB workbench/test_verify_candidate.py -v`.
It uses `HEAD:workbench` for a normalized positive copy and checks refusals
including a changed lockfile, extra Cargo config, links and a FIFO.
