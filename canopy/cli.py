"""The canopy command."""

import argparse
import sys
from collections import Counter
from pathlib import Path

from .scan import ScanError, scan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="canopy", description=__import__("canopy").__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("scan", help="read code and write its graph to a target directory")
    one.add_argument("folder", type=Path, nargs="?", help="the code to scan. Leave out to scan the same folder again")
    one.add_argument("--out", type=Path, required=True, metavar="TARGET", help="where to write. Never inside the code")
    one.add_argument("--ignore", action="append", metavar="PATTERN",
                     help="also skip this folder or file. Remembered in project.json")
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
    except ScanError as error:
        print(f"canopy: {error}", file=sys.stderr)
        return 1
    return 0
