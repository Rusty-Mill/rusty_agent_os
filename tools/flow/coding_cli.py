"""One trusted text-only provider subprocess. No MCP client, model tools or classifier."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading

from coding_dispatch import dispatch
from coding_task import _unique
from proposal import FRAME, require

# Reuse the trusted checkout's restricted text profile and bounded pipe pump.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'workbench/console'))
import decision
from claude_dispatch import _executable, _trusted_parents


# Unlike the 0.7 Claude bridge this mode exposes no MCP server or tool.
_CLAUDE = ('-p', '--safe-mode', '--tools', '', '--no-chrome', '--strict-mcp-config',
           '--permission-mode', 'dontAsk', '--disable-slash-commands',
           '--no-session-persistence', '--max-turns', '1', '--output-format', 'text')
_PROFILES = {'codex': decision._CODEX, 'hermes': decision._HERMES, 'claude': _CLAUDE}


def identity(binary):
    require(_executable(binary))
    info = binary.lstat()
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


def run_coding(args, tty, flow, inbox, *, preflight):
    try:
        provider, path = args.coding
        flags = _PROFILES[provider]
        require(_trusted_parents(path) and path.lstat().st_uid in (0, os.getuid()))
        binary = path.resolve(strict=True)
        pinned = identity(binary)
        require(len(args.allow) == 1)
        print(provider, 'CLI:', json.dumps(str(binary)), 'timeout:', decision.TIMEOUT,
              'seconds (not a spending cap). CLI may add its own context.',
              file=tty)
        if provider == 'hermes':
            print('Upstream:', flags[flags.index('--provider') + 1],
                  'model:', flags[flags.index('--model') + 1], file=tty)
        print('Local scope:', json.dumps(args.allow[0]), 'revision:', flow.target, file=tty)
        print('Enter one JSON line with instruction and source (selected Rust span):',
              file=tty, flush=True)
        line = tty.readline(FRAME + 1)
        require(len(line) <= FRAME and line.endswith('\n'))
        data = json.loads(line, object_pairs_hook=_unique)
        require(type(data) is dict and data.keys() == {'instruction', 'source'})
    except BaseException:
        inbox.close()
        raise

    def exchange(text):
        env = {'HOME': os.environ['HOME'], 'LANG': 'C.UTF-8', 'PATH': '/usr/bin:/bin'}
        if provider == 'claude':
            env.update(CLAUDE_CODE_DISABLE_AUTO_MEMORY='1', DISABLE_AUTOUPDATER='1',
                       CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
        with tempfile.TemporaryDirectory(dir=decision._TEMP_ROOT) as cwd:
            require(path.resolve(strict=True) == binary and identity(binary) == pinned)
            reply = decision._run([binary, *flags], cwd, env, text.encode(),
                                  threading.Event(), reply_limit=FRAME)
        if not reply:
            raise RuntimeError('no confirmed response; do not retry')
        return reply

    dispatch(tty, flow, inbox, args.session, {provider: exchange}, provider,
             data['instruction'], args.allow[0], data['source'], preflight=preflight)
