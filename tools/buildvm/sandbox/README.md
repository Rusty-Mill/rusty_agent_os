# Offline guest sandbox tool

Use a trusted Linux x86-64 GNU build host with Bash, GNU tar and coreutils,
a native linker and installed Rust (tested with rustc and Cargo 1.101.0).
Run from the repository root. Use a private absolute `TMPDIR` outside any
Cargo workspace. The archive and output directory must be new.

```sh
s=tools/buildvm/sandbox
# Preparation only: local Git objects and a writable copy of a Cargo cache
# containing the crates.io index entries and .crate files in Cargo.lock.
CARGO_HOME="$CACHE" bash "$s/pack.sh" "$MILL_REPO" "$TMPDIR/sandbox-sources.tar"
# Build needs neither the repository of Mill nor the cache.
bash "$s/build.sh" "$TMPDIR/sandbox-sources.tar" "$TMPDIR/guest-tools"
# Integration check (Python 3): repeat pack, inspect licenses, reject an
# altered tar, then compile with an empty cache and verify the single ELF.
CARGO_HOME="$CACHE" python3 "$s/test_pack.py" "$MILL_REPO"
```

`pack.sh` extracts unmodified paths at Mill commit
`a7b63faa71126abc0e65f7fdc4551993a956f522`, including Mill and rustils
licenses. It vendors locked registry sources with their licenses and
normalizes tar order, modes, owners and timestamps. Keep this private source
archive outside the repo and guest. Missing objects or cached crates are
errors; Git transport is disabled and both Cargo commands use `--frozen`.

`build.sh` checks the private copy against its SHA-256 pin before extraction.
Only update the pin after reviewing a dependency or packaging change.
The separate `sandbox-check` package uses this directory's `src/main.rs`
and a sibling `mill/` in temporary storage. The only installed file is
`guest-tools/bin/raos-sandbox`; guest assembly supplies the helper copy.
The checks do not execute the guest tool or boot a VM.
