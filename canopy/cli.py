"""The canopy command."""

import argparse
import sys
from collections import Counter
from pathlib import Path

from .scan import ScanError, scan
from .server import LOCAL, Server, Target

PORT = 8421


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="canopy", description=__import__("canopy").__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("scan", help="read code and write its graph to a target directory")
    one.add_argument("folder", type=Path, nargs="?", help="the code to scan. Leave out to scan the same folder again")
    one.add_argument("--out", type=Path, required=True, metavar="TARGET", help="where to write. Never inside the code")
    one.add_argument("--ignore", action="append", metavar="PATTERN",
                     help="also skip this folder or file. Remembered in project.json")
    two = commands.add_parser("open", help="serve the web UI for a target directory")
    two.add_argument("target", type=Path)
    two.add_argument("--host", default="127.0.0.1", help="address to listen on. Only this machine by default")
    two.add_argument("--port", type=int, help=f"{PORT} by default, or any free one if that's taken")
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            graph = scan(args.folder, args.out, args.ignore)
            count = Counter(i["kind"] for i in graph["items"])
            print(f"{graph['project']}: {len(graph['files'])} files, {count['class']} classes, "
                  f"{count['field']} fields, {count['method']} methods, {count['function']} functions")
            bad = [x for x in graph["files"] if x["parse_errors"]]
            if bad:
                print(f"{len(bad)} files have syntax canopy couldn't read, so parts of them may be missing:")
                for x in sorted(bad, key=lambda x: -x["parse_errors"])[:5]:
                    print(f"  {x['path']}: {x['parse_errors']}")
        else:
            serve(args)
    except ScanError as error:
        print(f"canopy: {error}", file=sys.stderr)
        return 1
    return 0


def serve(args) -> None:
    target = Target(args.target)
    try:
        server = Server(target, args.host, PORT if args.port is None else args.port)
    except OSError as error:
        if args.port is not None:
            raise ScanError(f"can't listen on {args.host}:{args.port}: {error.strerror}") from None
        server = Server(target, args.host)
    if args.host not in LOCAL:
        print("canopy has no sign-in. Anyone who can reach this address can read the scanned code.", file=sys.stderr)
    print(f"canopy is at {server.address} (Ctrl+C stops it)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
