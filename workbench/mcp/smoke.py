"""Shared SDK exercise for live.py and the controlled CLI fixture."""

import asyncio
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from mcp import ClientSession, StdioServerParameters, stdio_client

ADAPTER = Path(__file__).with_name('adapter.py').resolve()
TOOLS = {'scope', 'run', 'status-run', 'result', 'cancel'}
ID = r'([a-f0-9]{32})'


def server_argv(binary, root, key):
    args = [str(binary), str(root), str(key)]
    selected = os.environ.get('RAOS_MCP', str(Path(binary).with_name('raos-mcp')))
    if selected == 'python':
        return [sys.executable, '-I', '-S', str(ADAPTER), *args]
    if not Path(selected).is_absolute():
        raise ValueError('RAOS_MCP must be an absolute raos-mcp path or python')
    return [str(Path(selected).resolve(strict=True)), *args]


def check(condition, message):
    if not condition:
        raise AssertionError(message)


async def call(client, name, args, denied=False):
    response = await client.call_tool(name, args)
    check(response.is_error == denied, f'{name}: expected isError={denied}')
    text, = response.content
    if denied:
        check(text.text == 'denied or unavailable', 'unexpected error detail')
    return text.text


async def start(client, launch):
    reply = await call(client, 'run', launch)
    match = re.fullmatch(f'run {ID}\n', reply)
    check(match, 'missing run ID')
    return match[1]


async def wait(client, rid, expected):
    deadline = time.monotonic() + 10
    while True:
        status = (await call(client, 'status-run', {'run_id': rid})).split()
        check(len(status) == 3 and status[:2] == ['status', rid], 'wrong status ID')
        if status[2] == expected:
            return
        check(status[2] in {'accepted', 'running', 'stopping'}, f'expected {expected}')
        check(time.monotonic() < deadline, 'run never reached expected state')
        await asyncio.sleep(.025)


async def exercise(binary, root, key, revoke=None, *, profile='edit-note', flag=None):
    change = {'edit-note': 'M note', 'edit-usage': 'M src/main.rs', 'edit-comment': 'M src/main.rs',
              'edit-version': 'M src/main.rs', 'edit-pair': 'M src/config.rs\nM src/main.rs'}[profile]
    command, *args = server_argv(binary, root, key)
    server = StdioServerParameters(command=command, args=args)
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        tools = (await client.list_tools()).tools
        check({t.name for t in tools} == TOOLS, 'unexpected tools')
        scope = await call(client, 'scope', {})
        match = re.fullmatch(f'scope {ID} {ID} {profile}\n', scope)
        check(match, 'unexpected grant')
        workspace, head = match.groups()
        launch = dict(workspace=workspace, head=head, wall_ms=5000)
        schema = next(t.input_schema for t in tools if t.name == 'run')
        pair = dict(config_text='Checks the workspace root.', main_text='Handles command line requests.')
        if profile != 'edit-pair':
            await call(client, 'run', dict(launch, **pair), denied=True)
        if profile != 'edit-comment':
            await call(client, 'run', dict(launch, text=pair['main_text']), denied=True)
        texts = {'edit-comment': {'text': pair['main_text']}, 'edit-pair': pair}.get(profile, {})
        if profile == 'edit-version':
            field = schema['properties'].get('flag', {})
            check(field.get('type') == 'string' and field.get('enum') == ['--version', '-V'],
                  'wrong version flag schema')
            await call(client, 'run', launch, denied=True)
            for bad in ['--version\n', ' -V', '-v', '--version --help', '', True, None, ['-V']]:
                await call(client, 'run', dict(launch, flag=bad), denied=True)
            launch['flag'] = flag
            await call(client, 'run', dict(launch, text=pair['main_text']), denied=True)
        else:
            await call(client, 'run', dict(launch, flag='-V'), denied=True)
        launch.update(texts)
        for field in texts:
            await call(client, 'run', {k: v for k, v in launch.items() if k != field}, denied=True)
            for bad in ['Bad\nline.', 'Bad é.', '/// Doc', 'A ' + 'a' * 46 + '.', 5,
                        'Trailing newline.\n', 'Extra  space.', 'Single.', 'no capital.', None]:
                await call(client, 'run', {**launch, field: bad}, denied=True)
        check(set(schema['properties']) == set(launch) == set(schema['required'])
              and schema['additionalProperties'] is False, 'wrong run fields')
        await call(client, 'run', {**launch, 'tool': 'other'}, denied=True)
        await call(client, 'run', {**launch, 'path': 'src/main.rs'}, denied=True)
        # A well-formed but ungranted target must be denied by the daemon itself.
        other = '0' * 32 if workspace != '0' * 32 else '1' * 32
        await call(client, 'run', {**launch, 'workspace': other}, denied=True)
        stale = '0' * 32 if head != '0' * 32 else '1' * 32
        await call(client, 'run', {**launch, 'head': stale}, denied=True)
        rid = await start(client, launch)
        await wait(client, rid, 'completed')
        args = {'run_id': rid}
        result = await call(client, 'result', args)
        direct = subprocess.run([binary, 'result', root, rid], input=key.read_bytes(),
                                capture_output=True, timeout=5)
        check(direct.returncode == 0 and direct.stdout == result.encode(), 'CLI result mismatch')
        # The input snapshot is a new checkpoint, not the head used for admission.
        match = re.fullmatch(f'result {rid} {workspace} {ID} {ID} {ID}\n{re.escape(change)}\n', result)
        check(match, 'missing checkpoint, child or diff')
        checkpoint, child, output = match.groups()
        check(child != workspace and checkpoint != output, 'not a separate candidate')
        print(f'completed {rid}; MCP result matches CLI', flush=True)
        if revoke is None:
            return rid, workspace, checkpoint, child, output

        cancelled = await start(client, launch)
        await wait(client, cancelled, 'running')
        reply = await call(client, 'cancel', {'run_id': cancelled})
        check(reply.split()[:2] == ['status', cancelled], 'wrong cancellation ID')
        await wait(client, cancelled, 'cancelled')
        expired = await start(client, {**launch, 'wall_ms': 50})
        await wait(client, expired, 'timed_out')
        for stopped in (cancelled, expired):
            await call(client, 'result', {'run_id': stopped}, denied=True)

        active = await start(client, launch)
        await wait(client, active, 'running')
        revoke()
        check(not (await client.list_tools()).tools, 'revoked tools still visible')
        for name, params in [('scope', {}), ('run', launch), ('status-run', args),
                             ('result', args), ('cancel', {'run_id': active})]:
            await call(client, name, params, denied=True)
        print('same-session revocation verified')
        return rid, workspace, checkpoint, child, output, cancelled, expired, active
