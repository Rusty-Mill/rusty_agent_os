"""Bind trusted local provider CLIs to the same one-use Workbench bridge."""
import json
import os
import subprocess


def adapter(provider, decide):
    if provider not in ('codex', 'hermes'):
        raise ValueError('unsupported provider')

    def invoke(binary, mcp, bridge, session, name, wid, head, task, stop):
        # No grant, workspace, local paths or user-controlled tool arguments are
        # passed to the decision model. A positive decision isn't authorization.
        if stop.is_set() or decide(provider, binary, task, stop) is not True or stop.is_set():
            return False
        frames = [
            dict(id=0, method='initialize', params=dict(protocolVersion='2025-11-25',
                 capabilities={}, clientInfo=dict(name='workbench', version='1'))),
            dict(method='notifications/initialized'),
            dict(id=1, method='tools/call', params=dict(name='run', arguments=dict(
                 workspace=wid, head=head, wall_ms=5000))),
        ]
        data = ''.join(json.dumps(dict(jsonrpc='2.0', **f)) + '\n' for f in frames)
        # raos-mcp checks scope on run; the bridge checks again before claiming.
        # Never replay. Only the controller checks the receipt and daemon result.
        result = subprocess.run([mcp, bridge, session, session / 'key'], env={}, cwd=session,
                                input=data.encode(), stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=12, start_new_session=True)
        return result.returncode == 0
    return invoke


def configured(paths):
    from claude_dispatch import invoke as claude
    from decision import decide
    result = {}
    for provider, path in paths.items():
        if path is None:
            continue
        binary = path.resolve(strict=True)
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError('provider CLI unavailable')
        result[provider] = (binary, claude if provider == 'claude' else adapter(provider, decide))
    return result
