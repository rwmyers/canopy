"""Lets the tests run against the Rust version: CANOPY_RUST=rust/target/release/canopy pytest

It puts functions in place of canopy's own, which run that program and give the same kind of answers."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from canopy import cli, scan, server, tools

PROGRAM = os.environ.get("CANOPY_RUST")
COMMAND = [str(Path(PROGRAM).resolve())] if PROGRAM else [sys.executable, "-m", "canopy"]


def run(*args, **more):
    return subprocess.run([*COMMAND, *map(str, args)], capture_output=True, text=True, **more)


def checked(done):
    if done.returncode:
        raise scan.ScanError(done.stderr)
    return done


def scan_folder(folder, target, ignore=None):
    options = [word for pattern in ignore or () for word in ("--ignore", pattern)]
    checked(run("scan", *([folder] if folder else []), "--out", target, *options))
    return json.loads((Path(target) / "graph.json").read_text(encoding="utf-8"))


def make_graph(folder, name, ignore):
    with tempfile.TemporaryDirectory() as target:
        project = {"format": "canopy-project", "version": 1, "name": name, "folder": str(folder.resolve()), "ignore": ignore}
        (Path(target) / "project.json").write_text(json.dumps(project))
        return scan_folder(None, target)


class Items:
    """Puts an item into the graph file."""

    def __init__(self, folder):
        self.path = folder / "graph.json"

    def __setitem__(self, item_id, item):
        graph = json.loads(self.path.read_text(encoding="utf-8"))
        graph["items"].append({"id": item_id, "kind": "class", "name": item_id, **item})
        self.path.write_text(json.dumps(graph))


class Target:
    def __init__(self, folder):
        self.folder = Path(folder).resolve()
        self.items = Items(self.folder)
        checked(run("mcp", folder, input=""))


class Tools:
    def __init__(self, target, proposals=None):
        self.start = ["mcp", target.folder, *(["--proposals", proposals] if proposals else [])]

    def ask(self, method, **params):
        request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        return json.loads(checked(run(*self.start, input=json.dumps(request) + "\n")).stdout)["result"]

    def call(self, name, given):
        result = self.ask("tools/call", name=name, arguments=given)
        text = result["content"][0]["text"]
        if result["isError"]:
            raise server.Problem(400, text)
        return text


class Running:
    """The chat's CLI, as a process of the server."""

    def __init__(self, pid):
        self.pid = pid

    def poll(self):
        return None if Path(f"/proc/{self.pid}").exists() else 0


class Chat:
    def __init__(self, process):
        self.process = process

    @property
    def running(self):
        found = subprocess.run(["pgrep", "-P", str(self.process.pid)], capture_output=True, text=True).stdout.split()
        return Running(int(found[0])) if found else None


class Server:
    def __init__(self, target, host="127.0.0.1", port=0):
        self.target = target
        self.process = subprocess.Popen([*COMMAND, "open", str(target.folder), "--host", host, "--port", str(port)],
                                        stdout=subprocess.PIPE, text=True)
        self.server_address = (host, int(self.process.stdout.readline().split("://")[1].split("/")[0].rpartition(":")[2]))
        self.chat = Chat(self.process)

    def serve_forever(self, *_):
        self.process.wait()

    def shutdown(self):
        self.process.terminate()
        assert self.process.wait(10) == 0

    def server_close(self):
        self.process.stdout.close()


def main(argv):
    done = run(*argv)
    print(done.stdout, end="")
    print(done.stderr, end="", file=sys.stderr)
    return done.returncode


def every_tool():
    with tempfile.TemporaryDirectory() as folder:
        code, target = Path(folder) / "code", Path(folder) / "out"
        code.mkdir()
        scan_folder(code, target)
        return Tools(Target(target)).ask("tools/list")["tools"]


if PROGRAM:
    scan.scan, scan.make_graph, cli.main = scan_folder, make_graph, main
    server.Target, server.Server, tools.Tools, tools.TOOLS = Target, Server, Tools, every_tool()
