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
