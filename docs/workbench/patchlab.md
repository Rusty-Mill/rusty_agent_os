# Patchlab: offline owner review

The owner selects a trusted, clean Workbench package directory and the exact
files open to change. Only the patch **bytes** come from the proposer. A
successful run creates `OUTPUT/candidate/` and `OUTPUT/review.diff` together.
A stale byte anywhere in a targeted file rejects the whole proposal. No source
file is edited. This standalone Unix tool has no daemon, grant, build, test,
acceptance or deployment authority. Treat even a successful candidate as
untrusted code. Do not compile or execute it on the host.

## Try it

From the repository root, with a trusted Rust toolchain (tested with rustc
1.101, std only) and `TMPDIR` set to an absolute private scratch directory:

```sh
set -eu
umask 077
lab=$(mktemp -d "${TMPDIR:?}/review.XXXXXXXX")
rustc --edition=2021 -D warnings tools/patchlab/main.rs -o "$lab/patchlab"
rustc --edition=2021 -D warnings --test tools/patchlab/tests.rs -o "$lab/tests"
TMPDIR="$lab" "$lab/tests"
rustc --edition=2021 -D warnings tools/patchlab/example.rs -o "$lab/example"
"$lab/example" > "$lab/proposal"
"$lab/patchlab" workbench "$lab/proposal" "$lab/output" src/main.rs src/config.rs
cat "$lab/output/review.diff"
```

The example proposes a local `--version` branch and a helper returning the
package version. Expect only `src/config.rs` and `src/main.rs` in the review.
Repeat with a fresh output name and only `src/main.rs` allowed: expect a
nonzero exit and no new output. Tests compare file bytes, not runtime behavior.

## Wire format v1

`patchlab BASE PATCH OUTPUT ALLOW [ALLOW ...]` takes literal arguments, no
patterns. The patch starts with ASCII `patchlab 1` and LF, then 1–32 records:

```text
replace PATH OLD_BYTES NEW_BYTES<LF><old bytes><new bytes>
```

Use single ASCII spaces and unsigned decimal byte counts without padding.
Angle brackets denote exact data, not delimiters. Each header is at most 128
bytes before LF. Each payload is complete UTF-8 text without NUL; either can
be empty. There is no normalization, separator, quoting, terminator or trailing
padding. The next header starts immediately after the new bytes. EOF must fall
on a record boundary. Repeated paths, no-ops and unknown versions fail.
The entire patch is at most 1 MiB. The old bytes must match the **entire**
existing file, including line endings. There is no fuzzy matching. This binds
changed files only; the owner supplies and authenticates the rest of the tree.

The owner supplies 1–32 distinct existing `src/NAME.rs` paths, direct children
only. `build.rs` and `tests.rs` are reserved case-insensitively. Never list
other protected modules. No manifests, nested paths, creates, deletes or mode
changes can be requested. Baseline components are 1–80 ASCII letters, digits,
`_`, `-` or `.`, without leading/trailing dots, DOS device stems or
case-colliding siblings. Relative paths are at most 256 bytes. Supply a clean
package with no empty directories and at most 256 regular, singly linked UTF-8
files without NUL (1 MiB each, 8 MiB total). The whole package is copied, so
exclude secrets, build products and unrelated files.

## Filesystem and review boundaries

Use stable owner-controlled paths on a local, case-sensitive filesystem. Place
the regular patch file and fresh output outside the baseline. The output parent
must exist with no group/other permissions. No symlinks, `..`, special files,
mount aliases or concurrent writers: metadata checks are not a sandbox against
racing filesystem changes. Patchlab creates `.patchlab-pending` in that parent
with private directories and files (0700/0600 before umask), then renames it
once. Existing destinations are refused. A crash or cleanup error may leave
private staging data; inspect it before removal. Publication is not a durability
guarantee.

The ASCII diff sorts paths and shows one changed span per file after stripping
common prefix and suffix lines. `@@ after N lines @@` counts unchanged leading
lines. `-` and `+` mark removed and added lines; backslashes, controls other
than LF and non-ASCII characters use Rust `escape_default` escapes. This is a
display format, not input to a patch command. Review the candidate as data;
no syntax or semantic safety is implied.
