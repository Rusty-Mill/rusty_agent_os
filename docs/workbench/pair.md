# Review two Workbench comments together

Use an approved disposable copy of the Workbench package and the matching
[daemon and worker](execution.md). Both `src/main.rs` and `src/config.rs`
must be regular 0600 files identical to the sources embedded in the daemon.
Even an unrelated difference in either file prevents admission. The existing
1 MiB encoded input limit applies. Finish review before changing daemon builds.

Use the [run protocol](runs.md), supplying keys on stdin. Keep the returned
grant in a private pipe or file outside the workspaces. Never log a key.

1. Owner: `raosd grant-pair PRIVATE_DIR ID TTL_SECONDS` (1–3600 seconds).
   The agent's `raosd scope PRIVATE_DIR` must report `scope ID HEAD edit-pair`.
   Other grants cannot submit a pair. Only one live grant per workspace is allowed.
2. Agent: `raosd run PRIVATE_DIR ID HEAD 5000 'Handles requests.' 'Checks root permissions.'`
   Pass two separate arguments, **main first, config second**. Each follows the
   [comment grammar](comment.md): at most 48 bytes, uppercase initial, at least
   two ASCII letters-only words separated by single spaces, one final period.
   The socket joins them with one space after the first period. Use public prose
   only: both appear in process arguments, accepted journal records (`comment=`
   in request order with spaces encoded as underscores), and the proposed source.
3. Poll `status-run` and inspect `result`. One start consumes one grant use and
   creates at most one child. A completed result has the usual header followed by
   the two `M` lines below, in path order. Only the owner can request `preview`.
   Its usual header is followed by:

   ```text
   M src/config.rs
   M src/main.rs
   +// Workbench: Checks root permissions.
   +// Workbench: Handles requests.
   ```

   A rejected preview adds `review rejected` after both comments. The socket
   terminates successful replies with `ok` on its own line; the CLI removes it.
4. Owner: check both sentences for accuracy. They appear immediately above
   `pub fn validate_root` and `fn main`, respectively. Use `raosd accept PRIVATE_DIR RUNID TARGET_REV OUTPUT_REV`
   or `raosd reject PRIVATE_DIR RUNID TARGET_REV OUTPUT_REV` for the whole pair.
   Generic `promote` cannot bypass review of this child. Acceptance replaces
   the managed parent tree atomically; rejection leaves it unchanged. Neither
   writes back to the approved source.

One supervised worker receives only `C` and both formatted lines in a bounded
pipe write. The daemon compares the entire sealed projection before splitting
it at known offsets. It stages both files together, checks the complete diff
and both exact postimages before publication, and repeats those checks for
result, preview and acceptance using the journaled sentences even after restart.
No workspace source or supplied edit is compiled or executed. Run
`python3 -B workbench/test_service.py -k pair` as a non-root user with a private
executable `TMPDIR` to exercise admission, cancellation, restart and review.
