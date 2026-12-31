# Workbench observation ledger

An owner process can record a small observation, then check the original
Rusty Attest receipt after restart. This is local evidence, **not authority**:
it does not approve, promote, launch or prove the truth of a claim. No agent
interface is provided. Do not give agents the executable or store. Callers must
allowlist non-secret metadata; never supply credentials, environment dumps,
private links, prompts or raw logs. Both keys and facts persist in plaintext.

## Offline build and acceptance check

Use Linux, Python 3.11+ and a trusted source export of `rusty_attest` at
`0add70f095df6c346c93c68ba88f2aff76e8650f` (contract `attest/1`). The upstream
toolchain file specifies Rust 1.98.1; the offline check also passed using
Rust/Cargo 1.101.0. Start with the compiler on PATH and `CARGO_HOME` pointing
at a writable, prepopulated cache including the locked Rusty Mill Git
checkout (`libs-2026.11.0`). No dependency fetch or installation is required.
From the Agent OS root, set `ATTEST_SRC` to the absolute source directory:

```sh
set -eu
umask 077
scratch=$(mktemp -d)
export TMPDIR="$scratch" CARGO_TARGET_DIR="$scratch/target"
cargo build --locked --offline --manifest-path "$ATTEST_SRC/Cargo.toml" -p attest-cli
export ATTEST_CLI="$CARGO_TARGET_DIR/debug/attest-cli"
python3 -B -m unittest discover -s tests -p test_ledger.py -v
```

Without `ATTEST_CLI` the integration tests skip. They exercise real writes,
concurrent callers, restart, conflict, bounds and damage. The cached dependency
may emit invalid package-name diagnostics for archived plugin templates;
check Cargo's exit status and the real integration tests.

## Owner use

Choose trusted, stable parent directories and a dedicated empty directory on
local storage. The executable must be an absolute, regular executable owned by
root or the caller and not writable by group or others. Do not use symlinks
for the executable or ledger directory. For a disposable example after the build:

```sh
export LEDGER_DIR="$scratch/observations"
mkdir -m 700 "$LEDGER_DIR"
python3 -B - <<'PY'
import os
from pathlib import Path
from tools.flow.ledger import Ledger

args = Path(os.environ['ATTEST_CLI']), Path(os.environ['LEDGER_DIR'])
facts = {'checks': {'passed': 3}, 'exit': 0}
receipt = Ledger(*args).record('run:17.check', facts)
assert Ledger(*args).record('run:17.check', facts) == receipt
print(receipt, Ledger(*args).verify())
PY
```

Keys match `[a-zA-Z0-9:._-]{1,256}`. Facts are a JSON object with string
keys, including nested JSON values and finite numbers. The limit is 65,536
bytes of compact, sorted-key UTF-8 JSON (Python `json.dumps`, `ensure_ascii=False`,
`allow_nan=False`, `separators=(',', ':')`). A different encoding after
canonicalization under the same key raises `ValueError`, never an update.

`record` serializes callers with a directory lock. It writes the key and facts
as evidence and asserts their envelope's SHA-256 digest in one Attest batch.
It reopens the store, runs upstream verification and reads the assertion with
its evidence before returning the write receipt. Replay checks the persisted
receipt and objects without writing again. `verify()` checks all receipts and
returns the upstream verification report; an empty ledger raises.

Keep `store/` and `receipts.json` together. The checksummed manifest covers
store files before the CLI can recover a damaged tail. An interrupted append
can leave unmatched files; stop on errors and inspect or restore the complete
ledger from a trusted backup, never silently retry in a new directory. The
checks cost a full store scan and target small local histories. They cannot
detect wholesale deletion, rollback or replacement by the owner. Only use
this adapter to write the dedicated store.
