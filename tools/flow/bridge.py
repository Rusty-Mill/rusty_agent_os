"""One local Inbox operation on private pipes, never MCP or owner credentials."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from proposal import FRAME, require, tool


def main(grant, name):
    data = sys.stdin.buffer.read(FRAME + 1)
    require(len(data) <= FRAME and name in ('scope', 'read', 'propose'))
    text = tool(Path(grant), name, json.loads(data.decode()))
    sys.stdout.buffer.write(text.encode())


if __name__ == '__main__':
    try:
        main(*sys.argv[1:])
    except (ValueError, OSError, RecursionError):
        sys.exit(1)
