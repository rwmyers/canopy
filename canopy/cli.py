"""The canopy command."""

import argparse
import shlex
import signal
import sys
from collections import Counter
from pathlib import Path

from .chat import COMMAND, RESUME, save_settings, settings, settings_file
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
    three = commands.add_parser("cli", help="show or change the CLI that the chat box runs", description=(
        "Show or change the CLI that the chat box runs, once per message. It needs to print an answer and to work with MCP. "
        "These words are filled in: {mcp_config} is a file that gives it canopy's tools, {message} is your message (without it, "
        "the message goes to standard input) and {session} is the session_id it printed last time."))
    three.add_argument("--on", action="store_true", help="turn the chat box on")
    three.add_argument("--off", action="store_true", help="turn it off. Canopy then runs no CLI at all")
    three.add_argument("--default", action="store_true", help="go back to Claude Code")
    three.add_argument("--set", metavar="COMMAND", help="the command, in quotes")
    three.add_argument("--resume", metavar="ARGUMENTS", help="what to add for follow-up messages, in quotes")
    four = commands.add_parser("mcp", help="canopy's tools for the chat's CLI, over MCP. The chat box starts this itself")
    four.add_argument("target", type=Path)
    four.add_argument("--proposals", type=Path, help="file that takes the filters the CLI proposes")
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
        elif args.command == "cli":
            configure(args)
        elif args.command == "mcp":
            from . import tools
            tools.serve(args.target, args.proposals)
        else:
            serve(args)
    except ScanError as error:
        print(f"canopy: {error}", file=sys.stderr)
        return 1
    return 0


def configure(args) -> None:
    if args.default:
        save_settings({"on": True, "command": COMMAND, "resume": RESUME})
    now = settings()
    # Another CLI doesn't know Claude Code's --resume
    change = {**({"command": shlex.split(args.set), "resume": []} if args.set else {}),
              **({"resume": shlex.split(args.resume)} if args.resume is not None else {}),
              **({"on": True} if args.on else {"on": False} if args.off else {})}
    if change:
        save_settings(now | change)
        now = settings()
    print(f"The chat box is {'on' if now['on'] else 'off'}. It runs:")
    print(f"  {shlex.join(now['command'])}")
    if now["resume"]:
        print(f"and for follow-up messages adds:\n  {shlex.join(now['resume'])}")
    print(f"Settings: {settings_file()}")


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
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # so both ways of stopping clean up
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
