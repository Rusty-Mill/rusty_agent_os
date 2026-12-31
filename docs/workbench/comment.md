# Owner-authorized Workbench comment

Use a disposable approved copy of the Workbench package with the same `src/main.rs`
as the trusted daemon build. Install the matching [daemon and worker](execution.md).
Use the [run protocol](runs.md): supply the appropriate key on stdin, never in
arguments or logs. Keep the returned grant in a protected pipe or private file
outside all workspaces.

1. Owner: `raosd grant-comment PRIVATE_DIR ID TTL_SECONDS` (1–3600 seconds).
   This grants only `edit-comment`. Only one grant can be live per workspace;
   revoke before changing profiles. Neither `grant` nor `grant-usage` accepts text.
2. Agent: `raosd scope PRIVATE_DIR` returns `scope ID HEAD edit-comment`.
   Example: `raosd run PRIVATE_DIR ID HEAD 5000 'Handles command line requests.'`.
   Pass the sentence as **one** argument, or as the [MCP](../../workbench/mcp/README.md)
   `run` field `text`. It must be 48 bytes or fewer, start with an uppercase
   letter, contain at least two ASCII letters-only words separated by single
   spaces and end with one period. No other punctuation, controls, line breaks,
   directives, comment delimiters or path syntax. Use only public prose: the
   text appears in CLI arguments, the saved source and the accepted run binding
   (`comment=` with spaces encoded as underscores). Denials do not log the text.
3. Poll `status-run` and inspect `result`. Expect only `M src/main.rs` in a
   separate child. The original approved source and managed parent are untouched.
   The usual eight-start, wall time, cancellation, expiry and revocation rules apply.
4. Owner: `raosd preview PRIVATE_DIR RUNID` also shows the exact added line,
   here `+// Workbench: Handles command line requests.` immediately above
   `fn main()`. The console renders it as untrusted text. Check the explanation
   yourself: grammar does not establish accuracy or intent. Use `accept` or
   `reject` with the exact run, target head and output checkpoint. Only acceptance
   promotes to the managed parent. No build, test, execution of workspace code,
   deployment or usage-verifier receipt is part of this operation.

The existing 1 MiB encoded input limit and regular 0600 target checks apply.
The daemon compares the complete file with its embedded trusted source and
requires a unique main signature and no prior marker. Even unrelated differences
fail before admission; a literal line inside a string or block comment is not
a safe target. This does not authenticate other files or repository provenance.
After readiness the supervised helper receives `C` and the bounded formatted
line in one pipe write, never the source. It writes to a sealed projection.
The daemon checks exact worker output and splices it into the saved input.
Publication, result, preview and acceptance require the entire checkpoint diff
and exact postimage to match the journaled proposal, including after restart.
Finish reviewing pending comments before upgrading the daemon. If its embedded
`src/main.rs` changes, the new binary refuses review of older comment proposals.

As a non-root user with a private executable `TMPDIR`, run
`python3 -B workbench/test_service.py -k comment` and, with the MCP SDK,
`python3 -B workbench/mcp/live.py Live.test_comment` for CLI, raw socket,
stdio SDK and loopback console HTTP review checks.
