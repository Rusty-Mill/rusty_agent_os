# One proposal over MCP stdio

Use only for a disposable session on a trusted Linux account. The model must
have **only** these tools: no shell, filesystem, other MCP servers or access
to the host client. A process sharing this UID is not isolated. Use a clean,
secret-free, owner-reviewed [Patchlab baseline](patchlab.md) on stable local
storage with no concurrent writers. Never select protected modules.

## Trusted client

Import `Inbox` from `proposal` with the trusted `tools/flow` directory on the
import path. The caller creates a fresh empty 0700 session directory outside
the baseline, separate from the controller. Example inside an async client:

```python
from mcp import ClientSession, StdioServerParameters, stdio_client
from proposal import Inbox

box = Inbox(baseline=baseline, allow=["src/main.rs"], target=flow.target,
            session=session, ttl=300)
try:
    exe, *args = box.command
    server = StdioServerParameters(command=exe, args=args)
    async with stdio_client(server) as streams, ClientSession(*streams) as sdk:
        await sdk.initialize()
        # Trusted host mediates only sdk.list_tools() and sdk.call_tool().
        await interact(sdk)
    patch = box.receive(timeout=1)
finally:
    box.close()
```

`interact` stands for the host's bounded model interaction. Pass no service
credentials to the subprocess. The command uses isolated Python `-ISB` and
a private grant file path, not an inline key. The file contains only the
allowed source text, target and monotonic deadline. Do not log session data.
The adapter has no daemon client, build, decision or deployment operation.

`receive` blocks; use a worker thread if serving requests concurrently.
A wait timeout raises `TimeoutError` without revoking. `close()` revokes even
an uncollected submission. Expired, spent, revoked and changed-baseline
receives fail closed. TTL is 1–86400 seconds, including collection time.
One boot only; never resume a crashed run. Stop clients and remove private
session data after use. The directory lock serializes calls, collection and
revocation. A hard link publishes complete edits without replacement. This
is not crash durability. The receiver consumes the grant before comparing
all baseline bytes and independently encoding the edits as Patchlab v1.
Treat the returned bytes as untrusted. Never run proposed source on the host;
only the owner can separately enable the isolated VM workflow.

## Tool contract

Use `tools/list` for schemas. No extra argument or edit fields. Success is
one text block. A denied tool call returns `isError: true` and `denied or
unavailable`. The transport accepts one UTF-8 JSON object per LF-terminated
line (262144 bytes including LF; oversize closes the connection).

- `scope {}` → JSON text with `target` (32 lowercase hex), `allow` (1–32
  exact paths), `read_chars`, `span_chars`, `patch_bytes`, `request_bytes`.
- `read {"path":"src/main.rs","offset":0,"length":128}` → literal text,
  no newline conversion. Zero-based Unicode character offset (default 0,
  through EOF); length 1–16384 (default 16384), clipped to EOF.
- `propose` → `queued for review`. Copy the exact target from `scope`.
  Submit 1–32 edits together, at most one per allowed file. Each literal
  string is 1–32768 Unicode characters without NUL. Include context so `old`
  occurs exactly once before and `new` exactly once after replacement, even
  counting overlaps. No no-ops. Full pre/postimages including framing must
  fit 1048576 bytes. A successful submission disables all three calls.

Example arguments for a fixture containing a unique `// before` comment:

```json
{"target":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","edits":[{"path":"src/main.rs","old":"// before","new":"// after"}]}
```

## Verify

Runtime is Python stdlib only. Tests use the real Python MCP client (tested
with `mcp` 2.3.0). From the trusted checkout, set `TMPDIR` to a private
absolute scratch directory, then:

```sh
umask 077
lab=$(mktemp -d "${TMPDIR:?}/adapter.XXXXXXXX")
rustc --edition=2021 -D warnings tools/patchlab/main.rs -o "$lab/patchlab"
FLOW_TEST_PATCHLAB="$lab/patchlab" python -B tests/test_flow_mcp.py -v
```

Omitting `FLOW_TEST_PATCHLAB` skips only the Rust parser check. Tests use
private data fixtures, including two competing stdio processes; no model,
daemon or execution of proposed code is involved.
