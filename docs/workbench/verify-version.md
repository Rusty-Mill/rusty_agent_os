# Independently verify a Workbench version proposal

Use the **trusted checkout**, never a verifier, toolchain or setting from the
candidate. This local check neither contacts the service nor approves,
promotes, installs or signs anything. Optional `--review` saves evidence
for the owner console. The [usage verifier](verify.md) is separate.

Run as a non-root Linux user with Python 3.11+, a trusted installed Rust
toolchain (Cargo and rustc together on an absolute PATH), and a system linker.
Use trusted HOME and RUSTUP_HOME, and an executable private scratch parent
outside both trees, without Cargo config or Cargo.toml in its ancestry.

From a clean trusted checkout of the revision used for the import, set
`candidate` to the quiescent child **tree** directory containing Cargo.toml
and `src/`, and `flag` to exactly `--version` or `-V` from the proposal.
Supply the independently trusted package export first, not a managed workspace.

```bash
export TMPDIR=/absolute/path/to/private/scratch
base=$(mktemp -d) || exit 1
set -o pipefail
git archive HEAD:workbench | tar -x -C "$base" || exit 1
python3 -IB workbench/verify_version.py "$base" "$candidate" "$flag" || exit 1
```

The export's Cargo.toml, Cargo.lock and complete `src/` must match the trusted
verifier checkout. The candidate must match the full export, including empty
directories and non-build files, except for this insertion immediately after
the unique `    let op = args.next().ok_or_else(usage)?;` line in `src/main.rs`
(example for `-V`, LF after each line):

```rust
    if op == "-V" && args.len() == 0 {
        println!("raosd {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
```

Links, special files, missing entries and unexpected edits fail. Metadata such
as normalized permissions and timestamps is not compared. Use stable local
trees with trusted ancestors and no submounts or concurrent writers; this is
not an atomic snapshot.

Only after equality, reconstruct the package twice from **checkout bytes** and
the fixed insertion. Neither argument supplies build inputs. Each build uses
`cargo build --locked --offline`, a fresh private home, cache and target,
closed stdin and an allowlisted environment. Offline mode is not a sandbox.
Before the change, both flags must produce the no-argument usage error (exit 1,
empty stdout). Afterwards only the selected flag alone must exit 0 with exactly
`raosd `, the manifest version and LF on stdout and empty stderr. Usage, the
other flag and the selected flag with an extra directory argument must still
produce the original error byte for byte.

Require exit 0 and `verified: true`. The single bounded JSON line reports
completed exit codes and output matches. After equality it also identifies the
flag and the two full trees by `baseline_sha256` and `candidate_sha256` using
[the usage verifier’s digest format](verify.md). These are content identifiers,
not a run binding or proof about a later head. No logs or paths are included.

## Owner preview

Use the same trusted release for the verifier and console. Follow the
[owner receipt precautions](verify.md#owner-preview): canonical absolute paths,
private 0700 receipt directory outside the service root and inputs, no other
writers or untrusted same-UID processes. With `$base` and `$flag` as above,
`$run` the service directory, `$daemon` the trusted absolute path to the running
`raosd` executable and `$id` the completed run ID, in trusted Bash:

```bash
set +ax
receipts=$(mktemp -d) || exit 1
preview=$(printf '%s\n' "$owner_key" | "$daemon" preview "$run" "$id") || exit 1
header=${preview%%$'\n'*}
[[ ${preview#*$'\n'} == $'M src/main.rs\nversion '"$flag" ]] || exit 1
read -r tag rid parent checkpoint child rest <<<"$header"
[[ $tag == preview && $rid == "$id" && $child =~ ^[a-f0-9]{32}$ ]] || exit 1
python3 -IB workbench/verify_version.py "$base" "$run/workspaces/$child/tree" "$flag" \
  --review "$receipts" "$header" || exit 1
printf '%s\n' "$owner_key" | python3 -ISB workbench/console/serve.py "$run" \
  --daemon "$daemon" --receipts "$receipts"
```

Only success publishes `<run-id>.json` (0600, no replacement). Reopen **Preview
saved result**. The console independently compares the complete preview header,
including checkpoint, output, target and heads, and reconstructs the exact edit
and both full tree digests from the saved images. Wrong flags, usage receipts,
stale heads, rejected runs and missing or invalid evidence cannot produce a pass.
The panel shows before/after exits and the candidate digest, not `cargo test`,
a daemon attestation or a guarantee about unsaved edits. No browser action
starts a build or changes decision policy.

Repeat the positive and refusal checks from the trusted repository root:

```bash
python3 -IB workbench/test_verify_version.py -v
python3 -IB workbench/test_review.py -v
```
