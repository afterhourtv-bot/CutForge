"""Command-line entry point. The run subcommand always writes one JSON response."""
import argparse
import json
from pathlib import Path
import sys

from .commands import execute


def main(argv=None):
    parser = argparse.ArgumentParser(prog="cutforge", description="CutForge local film editor")
    modes = parser.add_subparsers(dest="mode", required=True)
    for name in ("run", "serve", "mcp"):
        p = modes.add_parser(name)
        p.add_argument("--root", type=Path, required=True, help="Local project directory")
        if name == "run":
            p.add_argument("request", nargs="?", help="JSON command, or omit to read stdin")
        if name == "serve":
            p.add_argument("--port", type=int, default=7189)
    args = parser.parse_args(argv)
    try:
        if args.mode == "serve":
            from .bridge import serve
            serve(args.root, args.port)
        elif args.mode == "mcp":
            from .mcp_server import build
            build(args.root).run(transport="stdio")
        else:
            data = json.loads(sys.stdin.read() if args.request in (None, "-") else args.request)
            result = execute(args.root, data)
            print(json.dumps({"ok": True, "result": result}, allow_nan=False))
    except Exception as exc:
        target = sys.stdout if args.mode == "run" else sys.stderr
        from .trust import fault
        print(json.dumps({"ok": False, "error": str(exc), "failure":fault(exc,args.mode).detail}),file=target)
        return 1
    return 0
