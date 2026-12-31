# Offline build of raos-view

From the repository root on Linux, use Bash, GNU tar/coreutils, Git, Python 3,
a native linker and an installed Rust toolchain (tested with Rust/Cargo 1.101.0).
Use a trusted checkout containing `tools/views/src/main.rs` and its modules.

```sh
# Packaging and integration test need a local Rusty Mill Git repository.
python3 tools/views/test_pack.py "$MILL_REPO"
bash tools/views/pack.sh "$MILL_REPO" views.tar

# Only the archive, this source tree and build tools are needed from here.
bash tools/views/build.sh views.tar view-out
```

Both output paths must be new. Packaging reads commit
`a7b63faa71126abc0e65f7fdc4551993a956f522`, not the working tree. The
normalized tar contains the upstream workspace manifest, MIT and Apache
licenses, `rusty_fuse`, `rusty_fuse_linux`, `rusty_fuse_passthrough` and
`rusty_libc`. Keep the archive and its license notices with distributions.

`build.sh` checks the archive SHA-256 before extraction and builds the local
consumer with `cargo build --frozen` and an empty Cargo home. All dependencies
are paths; no registry cache is needed. The only installed file is
`view-out/bin/raos-view`. The test compares two archives, checks licenses,
rejects modified input and reused outputs, and inspects the release ELF
without executing it or mounting anything.
