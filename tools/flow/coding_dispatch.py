"""Owner-only dispatch. Routes are trusted, bounded text transports, not model tools."""
import json
import time

from proposal import encode, locked, require, snapshot
from coding_task import CodingTask
from review import Review
from start import review_patch


def dispatch(tty, flow, inbox, session, routes, provider, instruction, path, old, *, preflight=None):
    # Reserve before consent. A competing caller must not close the winner's grant.
    with locked(inbox.session):
        marker = inbox.session / 'coding-started'
        # open can fail before checking existence (e.g. EMFILE). Only a
        # confirmed absence lets us revoke on failure to create the marker.
        try:
            marker.lstat()
        except FileNotFoundError:
            pass
        else:
            raise ValueError('denied')
        try:
            marker.touch(exist_ok=False)
        except FileExistsError:
            raise ValueError('denied') from None  # Another reservation owns the grant.
        except OSError:
            # Revoke before releasing the lock; close() would lock recursively.
            inbox.grant.unlink(missing_ok=True)
            raise
    try:
        require(flow.target == inbox.target)
        task = CodingTask(inbox, provider, instruction, path, old)
        # Prevent CLI file-mention expansion. Display exactly the escaped wire text.
        prompt = task.prompt.replace('@', r'\u0040')
        exchange = routes[provider]
        print(f'Exact text for {provider} (may incur charges; check for secrets):',
              prompt, f'Type SEND {provider} to share this text:', sep='\n',
              file=tty, flush=True)
        if tty.readline(32) != f'SEND {provider}\n':
            return
        if preflight is not None:
            preflight()
        flow.check_selection(inbox.base, path)
        with locked(inbox.session):
            require(snapshot(inbox.base) == inbox.original)
            require(not (inbox.session / 'queued').exists())
            require(inbox.grant.exists() and time.monotonic() < inbox.expires)
        reply = exchange(prompt)
        flow.check_selection(inbox.base, path)
        task.submit(provider, reply)
        patch = inbox.receive(timeout=0)
    finally:
        inbox.close()
    # Bind the displayed edit to the bytes consumed from the single-use queue.
    new = json.loads(reply.decode('utf-8'))['replacement']
    edit = dict(path=path, old=old, new=new)
    require(patch == encode(dict(target=inbox.target, edits=[edit]), inbox.target, inbox.files))
    print('Untrusted proposal for', json.dumps(path), file=tty)
    print('Replace:', json.dumps(old), file=tty)
    print('With:', json.dumps(new), file=tty)
    review_patch(session, tty, flow, Review, patch, provider=provider, preflight=preflight)