# Workbench 0.9: offline self-hosting rehearsal

This tests a managed copy of the **actual Rust daemon crate**, not deployment.
The source is `HEAD:workbench` restricted to `Cargo.toml`, `Cargo.lock` and
`src/`. No proposed source is compiled or executed on the host. The browser
and owner controller run on the Linux test machine, and each proposed edit
runs in its own networkless BuildVM. Use a disposable Linux account or VM.

## Inputs and invocation

Use a clean trusted checkout, non-root, `umask 077`, private external storage
and the offline tools and capacity checks from [qualification](qualification.md).
Set `APP` to a separate verified coding installation, `MANIFEST` to its
external manifest, `PIN` to the independently trusted manifest SHA-256 and
`ASSETS` to the corresponding sandbox. Keep the offline QEMU wrapper on
`PATH` and export `RUSTUP_HOME`. Use a trusted Python venv with Playwright
(tested 1.66.1), `CHROME` pointing at an absolute sandbox-capable Chromium
binary (tested 158.0.8127.88), and, only if necessary, trusted `CHROME_LIB`
and `BROWSER_FONTS` paths for browser libraries and fontconfig. Do not turn
off the browser sandbox. No provider credentials are needed or wanted.

```sh
set -eu
umask 077
python3 -B -m unittest discover -s tests/self_host -v
"$VENV/bin/python" -IBu tests/self_host/gate.py "$PRIVATE_PARENT/new-run"
```

Use a **new** directory under a private parent outside the repository,
installation and assets. Preserve failed runs; do not retry a decision.
Require exit zero and the final restart check before reading `result.json`.
Keep the entire directory private: it contains prompts, review images,
workspace revisions, the ledger and local evidence. It is not a release.

## What to inspect

* The harness reuses the installed daemon, Patchlab, Rusty Sandbox, Attest,
  history and promotion recovery readers. It compares the Git blobs with the
  working files at entry and exit. No new provider or promotion authority.
* Each attempt uses a separate managed workspace and a fixed local Hermes
  recording. Inspect `accept/prompt` and `reject/prompt` and each attempt's
  `session/review/review.json` for the task, run ID, candidate, diff and VM
  output. Both variants must pass all 23 tests. Revisit this explicit count
  when the crate suite changes. Guest output is observed, not attestation.
* `pending.png` and `decided.png` show the installed UI. The driver dismisses
  the first confirmation and then confirms the same bound action once.
  Acceptance must promote exactly the reviewed tree. Check recovery before
  and after restoring the checkpoint. Rejection must preserve revision and
  bytes before a deliberate disposable edit and independent restore.
* Both attempts require exact restored files at fresh heads, the same
  verified history after a fresh-key restart and an unchanged installation.

## Private Git handoff

Run only one rehearsal per scratch filesystem at a time. Git must be on the
system path. After both history checks and restores, the harness writes a
single local `review/<accepted-run>` branch in a fresh bare `review.git`.
Its parent is the starting checkout commit. Only the reviewed CLI source
blob changes. `handoff.json` identifies that branch, commit, parent and
candidate digest. No rejected ref, checkout, configured remote or push.
The helper consumes in-memory verified evidence, not imported JSON. Do not
run the branch on the host. Inspect bytes without checking out code:

```sh
git -C "$PRIVATE_PARENT/new-run/review.git" for-each-ref refs/heads/review/
```

This does **not** close MillBoard #2054. A dedicated outer guest and a real
external agent with separate owner consent and spending authorization remain
separate gates. No automatic installation, publication or #2055 claim.
## Dedicated offline Linux guest

Use the same trusted private owner inputs as the 0.8 qualification guide.
Keep the verified qualification directory with `machine.gz` (from
`tests/qualification/pack.py`), built with the matching launcher and trusted
pins. Set `IMAGES` to its absolute path. As for the base image, trust and
protect the whole build environment: use a dedicated Playwright venv matching
the base Python ABI, an isolated `FONT_DIR` containing the selected fonts,
`CHROME` in its complete distribution and `CHROME_LIB` for its dependencies.
Only package trusted, redistributable-for-local-use tools. `ldd` is not safe
for untrusted executables. No browser profile, login or live model is needed.

```sh
set -eu
umask 077
root=$(git rev-parse --show-toplevel)
(cd "$IMAGES" && "$VENV/bin/python" -IB "$root/tests/self_host/outer.py" tools)
bash tests/self_host/outer.sh "$PRIVATE_PARENT/guest09" "$IMAGES"
```

Generate the browser image once in a fresh image directory; reuse only
unchanged private inputs. Start with at least 7 GiB available RAM and 5 GiB
free disk; serialize with other VM work. The outer guest uses 5632 MiB,
software emulation by default and no NIC. For a Linux machine already
authorized for hardware virtualization, append `--kvm` to the `outer.sh`
command. Only the outer test machine uses KVM. There is no automatic
fallback. The nested BuildVM stays on TCG with the original sandbox and
limits. Double software emulation can exhaust the compiler's 240 CPU seconds
before any tests run (signal 24 on x86-64 Linux). Do not raise that limit
or run the candidate on the host. Check the serial log and command status, not
QEMU shutdown alone. The guest reconstructs a private baseline from the exact
Git tree, **not** the original commit history. Its browser, Git handoff and
both nested builds run inside the guest. The private review ref and images
disappear at shutdown. Keep `guest.log` and `source.tree` for the control
record; neither is remote attestation. A live agent remains out of scope.
