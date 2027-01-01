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

## Owner preview

For `edit-usage` only, use the trusted verifier **and its sibling console
module** from the same release as the console. Keep `$base` an independently
approved export matching the import, never a managed tree. Create a fresh
owner-only directory outside the service root, all workspaces and both inputs.
Use canonical absolute paths, trusted ancestors and no submounts. Only the
trusted verifier should write there. File permissions cannot protect against
same-UID code; never share this account or directory with workloads or copy
in agent reports. This is local evidence, not a signature or daemon attestation.

From the trusted Bash controller, with tracing and auto-export off, `$run` the
service directory, `$daemon` the trusted absolute path to the running `raosd`
executable and `$id` the completed run ID, obtain the first line directly
from the owner CLI. Check the second line and refuse extra lines:

```bash
set +ax
receipts=$(mktemp -d) || exit 1
preview=$(printf '%s\n' "$owner_key" | "$daemon" preview "$run" "$id") || exit 1
header=${preview%%$'\n'*}
[[ ${preview#*$'\n'} == 'M src/main.rs' ]] || exit 1
read -r tag rid parent checkpoint child rest <<<"$header"
[[ $tag == preview && $rid == "$id" && $child =~ ^[a-f0-9]{32}$ ]] || exit 1
python3 -IB workbench/verify_candidate.py "$base" "$run/workspaces/$child/tree" \
  --review "$receipts" "$header" || exit 1
printf '%s\n' "$owner_key" | python3 -ISB workbench/console/serve.py "$run" \
  --daemon "$daemon" --receipts "$receipts"
```

Only a successful check creates `<run-id>.json` (0600, no replacement) in
the 0700 directory. The console may start first: reopen **Preview saved result**
after verification. The authenticated preview compares the complete header
(including run, parent, checkpoint, child, output and heads), both saved image
content hashes, the exact source edit and all successful checks. It displays
only the fixed diff and result data, never receipt text or logs. Missing,
malformed, mismatched, rejected or stale evidence leaves the ordinary preview.
Changing selection, locking or observing a stale head clears the evidence.
A completed decision retains the historical preview, not a live-tree guarantee.
No browser request starts a build or changes decision policy.

Exercise the real service, worker, offline checks and authenticated preview with
`python3 -IB workbench/test_review.py` using the same toolchain and scratch.
