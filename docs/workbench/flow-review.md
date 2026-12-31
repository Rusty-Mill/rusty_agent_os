# Local patch review

For one prepared, disposable Workbench review on a trusted account. Do not
forward the port, share the browser profile or use an untrusted shared UID.
The launcher supplies a fresh browser code, **not** the daemon owner key.
Do not put either in URLs, logs or agent instructions.

1. Open the exact `http://127.0.0.1:PORT/` from the launcher. Enter the
   browser code and choose **Unlock review**. No decision happens on unlock.
2. Check the workspace, target HEAD, run and entire candidate SHA-256.
   Read the changed paths and diff. Treat all proposed text and VM output
   as untrusted. Guest success indications are observations, not attestation.
   The display marks truncation after 65,536 diagnostic characters; the
   decision still binds the full controller preview. Reject if unsure.
3. **Accept & promote** asks the controller to promote the exact candidate
   to the managed workspace. It is disabled without observed success.
   **Reject** leaves the workspace unchanged. Neither action deploys or edits
   the checkout. Verify the four IDs in the native confirmation before OK.
   Cancel sends no decision. A stale or unknown review has no actions.
4. **Lock console** clears the display immediately and requests session
   revocation. It does not cancel a submitted decision or invalidate the
   launcher code. If disconnected, revocation may not reach the server.
   If a decision is uncertain, check owner records; never retry it. Stop
   the foreground launcher to end access.

## Embedding and checks

After `flow.prepare(...)` returns, with `tools/flow` on the import path:

```python
from review import Review

with Review(flow, code) as web:  # independent secrets.token_hex(32)
    # Present web.host and code privately to the owner.
    web.serve_forever()  # call web.shutdown() from another thread to stop
```

Only fixed UI assets are public. Exact-host, same-origin JSON POSTs exchange
`/unlock` for one in-memory session (another unlock replaces it). `/preview`
polls while pending and issues a session-scoped decision ticket. `/decide`
requires that ticket and all four IDs; the serialized handler consumes the
review before rechecking the full preview and calling `flow.decide`. `/lock`
revokes the current token. There are no cookies, uploads or persistence in
the browser. The controller is responsible for durable replay prevention.

Run from the repository root: `python3 -ISB tests/test_flow_review.py` (Python
3.11+, real ephemeral loopback HTTP, fake Flow only). For browser acceptance,
check that a wrong code reveals nothing, cancel leaves a pending review,
lock clears both text panes, failed tests allow rejection only, and a
confirmed decision leaves no active controls.
