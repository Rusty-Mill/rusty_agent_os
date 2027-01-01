"""Owner-side 0.8 prototype: one selected Rust span to one Inbox proposal.

Only prompt is provider-visible. The trusted caller supplies the actual route;
never take that value from a model. No transport, build or promotion here.
"""
import json
import secrets
import time

from proposal import FRAME, SPAN, require, snapshot, tool


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


class CodingTask:
    def __init__(self, inbox, provider, instruction, path, old):
        require(provider in ('claude', 'codex', 'hermes'))
        require(type(instruction) is str and 0 < len(instruction.strip()) and len(instruction) <= 800)
        require(type(old) is str and 0 < len(old) <= SPAN and path in inbox.files)
        source = inbox.files[path]
        require(0 <= source.find(old) == source.rfind(old))
        require(inbox.grant.exists() and time.monotonic() < inbox.expires)
        require(snapshot(inbox.base) == inbox.original)
        self._box, self._provider, self._path, self._old = inbox, provider, path, old
        self._id = secrets.token_hex(16)
        self.prompt = json.dumps(dict(id=self._id, instruction=instruction, source=old,
            response='Return only JSON with the same id and a replacement string for the selected Rust source.'))
        require(len(self.prompt.encode()) <= FRAME)

    def submit(self, provider, raw):
        require(provider == self._provider and type(raw) is bytes and len(raw) <= FRAME)
        try:
            reply = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
        except (ValueError, RecursionError):
            raise ValueError('invalid proposal') from None
        require(type(reply) is dict and reply.keys() == {'id', 'replacement'})
        require(reply['id'] == self._id and type(reply['replacement']) is str)
        box = self._box
        require(box.grant.exists() and snapshot(box.base) == box.original)
        edit = dict(path=self._path, old=self._old, new=reply['replacement'])
        return tool(box.grant, 'propose', dict(target=box.target, edits=[edit]))
