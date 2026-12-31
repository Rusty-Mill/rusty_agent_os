"""MCP stdio front end; no daemon, model, or execution interface."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from proposal import FRAME, MIB, READ, SPAN, require, tool


def schema(properties, *required):
    return dict(type='object', properties=properties, required=list(required), additionalProperties=False)


PATH = dict(type='string', description='Exact path returned by scope')
TEXT = dict(type='string', minLength=1, maxLength=SPAN)
EDIT = schema(dict(path=PATH, old=TEXT, new=TEXT), 'path', 'old', 'new')
TOOLS = [
    dict(name='scope', description='Get target, allowed paths and limits as JSON.',
         inputSchema=schema({})),
    dict(name='read', description='Read exact allowed text. Offset and length count Unicode characters.',
         inputSchema=schema(dict(path=PATH, offset=dict(type='integer', minimum=0, maximum=MIB),
                                 length=dict(type='integer', minimum=1, maximum=READ)), 'path')),
    dict(name='propose', description='Queue once for owner review. One literal replacement per path. '
         'Include enough context for old and new to be unique before and after. No build or approval.',
         inputSchema=schema(dict(target=dict(type='string', pattern='^[a-f0-9]{32}$'),
                                 edits=dict(type='array', items=EDIT, minItems=1, maxItems=32)),
                            'target', 'edits')),
]


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def invalid(_):
    raise ValueError


class Server:
    def __init__(self, grant):
        self.grant = grant
        self.phase = 'new'

    def dispatch(self, msg):
        require(type(msg) is dict and msg.get('jsonrpc') == '2.0')
        require(msg.keys() <= {'jsonrpc', 'id', 'method', 'params'})
        method, params = msg.get('method'), msg.get('params', {})
        require(type(method) is str and type(params) is dict and type(params.get('_meta', {})) is dict)
        if 'id' not in msg:
            if method == 'notifications/initialized' and self.phase == 'starting':
                require(params.keys() <= {'_meta'})
                self.phase = 'ready'
            return None
        ident = msg['id']
        require(type(ident) in (str, int))
        reply = dict(jsonrpc='2.0', id=ident)
        if method == 'initialize' and self.phase == 'new':
            require(params.keys() <= {'protocolVersion', 'capabilities', 'clientInfo', '_meta'})
            require(type(params.get('protocolVersion')) is str and type(params.get('capabilities')) is dict
                    and type(params.get('clientInfo')) is dict)
            self.phase = 'starting'
            result = dict(protocolVersion='2025-11-25', capabilities={'tools': {}},
                          serverInfo=dict(name='patch-inbox', version='1'))
        elif method == 'ping':
            result = {}
        elif self.phase == 'ready' and method == 'tools/list':
            require(params.keys() <= {'_meta'})
            result = dict(tools=TOOLS)
        elif self.phase == 'ready' and method == 'tools/call':
            try:
                require(params.keys() <= {'name', 'arguments', '_meta'})
                text = tool(self.grant, params.get('name'), params.get('arguments', {}))
                error = False
            except (ValueError, OSError):
                text, error = 'denied or unavailable', True
            result = dict(content=[dict(type='text', text=text)], isError=error)
        else:
            return dict(reply, error=dict(code=-32601, message='Unknown method'))
        return dict(reply, result=result)


def main(grant):
    server = Server(grant)
    while line := sys.stdin.buffer.readline(FRAME + 1):
        if len(line) > FRAME or not line.endswith(b'\n'):
            return 1
        try:
            msg = json.loads(line.decode(), object_pairs_hook=unique, parse_constant=invalid)
            response = server.dispatch(msg)
        except (ValueError, RecursionError):
            response = dict(jsonrpc='2.0', id=None, error=dict(code=-32600, message='Invalid request'))
        if response is not None:
            print(json.dumps(response), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(Path(sys.argv[1])))
