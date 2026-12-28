"""Asks the Python and the Rust version the same questions about a scan, and compares the answers.

    .venv/bin/python rust/tools/compare-answers.py SEED COUNT GRAPHS...

GRAPHS are target directories. It asks each one's chat tools and web server COUNT random questions, some of
them wrong, and has both save and delete views in copies of the target. Left out on purpose: Rust refuses the
address a@localhost, which Python takes for localhost, and answers unknown methods such as PATCH with a 404.
"""

import atexit
import http.client
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

RUST = os.environ.get("CANOPY_RUST", Path(__file__).resolve().parent.parent / "target/release/canopy")
VERSIONS = [[sys.executable, "-m", "canopy"], [str(RUST)]]
WORDS = ["", " ", "e", "get", "Heater", "::", "(", "[a-", "a|b", "^S", "\\bfoo", "(?=s)", "(.)\\1", "É", "x" * 200, "src", "../x", "cpp", "rust"]


class Version:
    def __init__(self, command, target, place):
        self.target, self.proposals = target, place / "proposals"
        self.tools = subprocess.Popen([*command, "mcp", target, "--proposals", self.proposals], text=True,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.server = subprocess.Popen([*command, "open", target, "--port", "0"], text=True, stdout=subprocess.PIPE)
        for process in (self.tools, self.server):
            atexit.register(process.kill)
        self.port = int(self.server.stdout.readline().split("127.0.0.1:")[1].split("/")[0])

    def ask(self, request):
        self.tools.stdin.write(request + "\n")
        self.tools.stdin.flush()
        answer = json.loads(self.tools.stdout.readline())
        try:
            # What a tool says is mostly JSON itself, where the order of keys doesn't matter
            answer["result"]["content"][0]["text"] = json.loads(answer["result"]["content"][0]["text"])
        except (KeyError, ValueError):
            pass
        said = answer.get("result", {}).get("content", [{}])[0]
        if str(said.get("text")).startswith("That pattern doesn't work"):
            said["text"] = "That pattern doesn't work"  # each says why in its own words
        return answer, self.proposals.read_text() and [json.loads(row) for row in self.proposals.open()]

    def fetch(self, method, path, body, headers):
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        link.request(method, path, body, {"Origin": f"http://127.0.0.1:{self.port}", **headers})
        answer = link.getresponse()
        data = answer.read()
        kept = {key: answer.headers[key] for key in ("Content-Type", "Content-Security-Policy", "Cache-Control",
                                                     "X-Content-Type-Options", "Referrer-Policy")}
        if "json" in kept["Content-Type"] and data:
            data = tidy(json.loads(data))
        views = {path.name: path.read_text() for path in sorted((self.target / "views").glob("*"))}
        return answer.status, kept, data, views

    def close(self):
        self.tools.stdin.close()
        self.server.terminate()
        return self.tools.wait(10), self.server.wait(10)


def tidy(value):
    """Rust always says how much of a place is cut and whether it changed. Python leaves it out if the file is missing."""
    if isinstance(value, dict):
        for place in value.get("places", ()):
            if place.get("missing"):
                place.setdefault("cut", 0), place.setdefault("changed", False)
    return value


def tool_question(rng, graph):
    ids = [rng.choice(graph["items"])["id"] if rng.random() < .95 else rng.choice(WORDS) for _ in range(2)]
    word = rng.choice([*WORDS, rng.choice(graph["items"])["name"], rng.choice(graph["items"])["name"][:3].upper()])
    folder = rng.choice(graph["files"])["path"]
    filters = {
        "folders": [rng.choice([folder, folder.rpartition("/")[0], "src", "nope", folder + "/"])],
        "namespaces": [rng.choice([rng.choice(graph["items"]).get("namespace", "x"), "app", "a", ""])],
        "languages": [rng.choice(["cpp", "rust", "python", "go"])], "name": {"text": word, "pattern": rng.random() < .5},
        "kinds": rng.choice([["class"], [], ["struct"], ["class", "class"]]), "hide_links": ["calls"], "depth": 1,
        "near": {"item": ids[0], "steps": rng.choice([0, 1, 2, -1, "1"])}, "keep_current": rng.choice([True, False, 1])}
    given = rng.choice([
        ("find_items", {"query": word}), ("find_items", {"query": word, "kinds": rng.choice([[], ["class"], ["method", "field"], ["x"]])}),
        ("find_items", {"query": word, "limit": rng.choice([1, 5, 100, 101, 0, "5", 2.0])}), ("find_items", {}),
        *[(name, {"id": ids[0]}) for name in ("get_item", "get_calls", "read_source") for _ in range(3)],
        ("get_item", {"id": 5}), ("get_item", {"id": ids[0], "x": ids[1]}), ("nope", {}),
        *[("propose_filter", {key: filters[key] for key in rng.sample(list(filters), rng.randrange(4))}) for _ in range(5)]])
    request = {"jsonrpc": "2.0", "id": rng.choice([1, "a", 2.5]), "method": "tools/call", "params": {"name": given[0], "arguments": given[1]}}
    return rng.choice([json.dumps(request)] * 40 + [
        "nope", "[]", "5", "{}", json.dumps({**request, "method": "nope"}), json.dumps({**request, "method": "tools/list"}),
        json.dumps({**request, "method": "initialize"}), json.dumps({**request, "method": "ping"}),
        json.dumps({**request, "method": "initialize", "params": {"protocolVersion": "x"}})])


def page_question(rng, graph):
    view = {"format": "canopy-view", "version": 1, "name": rng.choice(["A", "a", "A b!", "É", "../x", "b" * 90, "A-b"]), "diagram": "class",
            "filters": {}, "known": [], "hidden": [], "layout": {"a": {"x": 1.5, "y": -2}}}
    broken = {**view, **rng.choice([{"version": 2}, {"x": 1}, {"name": ""}, {"known": ["x"]}, {"diagram": "sequence"}, {"layout": {"a": {}}}])}
    item = quote(rng.choice(graph["items"])["id"])
    name = quote(view["name"])
    return rng.choice([
        *[("GET", f"/api/source?id={item}", None, {})] * 6, ("GET", "/api/source", None, {}), ("GET", "/api/source?id=%zz+a%C3", None, {}),
        ("GET", "/api/graph", None, {}), ("GET", "/api/views", None, {}), ("GET", "/api/graph?x=1#y", None, {}),
        *[("PUT", "/api/views", json.dumps(view), {})] * 3, ("PUT", "/api/views", json.dumps(broken), {}),
        ("PUT", "/api/views", rng.choice(["{", "[]", "", "5"]), {}), ("PUT", "/api/views", "{}", {"Origin": "http://evil.example"}),
        *[("DELETE", f"/api/views?name={name}", None, {})] * 2, ("POST", "/api/views", "{}", {}),
        ("GET", rng.choice(["/", "/index.html", "/nope", "/../server.py", "/%2e%2e/x", "//etc/passwd", "/assets", "/api", "/api/"]), None, {}),
        ("HEAD", rng.choice(["/", "/nope", "/api/graph"]), None, {}), ("GET", "/api/settings", None, {}),
        ("GET", "/", None, {"Host": rng.choice(["evil.example", "localhost", "LOCALHOST:1", "[::1]:5", "127.0.0.1.evil.example", "", "::1"])}),
        ("POST", "/api/chat", rng.choice(["{}", '{"message": " "}', '{"message": 5}', '{"message": "hello"}']), {}), ("GET", "/api/chat", None, {})])


def main(seed, count, targets):
    rng, wrong, asked = random.Random(seed), 0, 0
    with tempfile.TemporaryDirectory() as place:
        os.environ["XDG_CONFIG_HOME"] = place
        subprocess.run([*VERSIONS[0], "cli", "--off"], check=True, capture_output=True)
        for target in map(Path, targets):
            graph, versions = json.loads((target / "graph.json").read_text()), []
            for at, command in enumerate(VERSIONS):
                copy = Path(place) / f"{at}-{target.name}"
                shutil.copytree(target, copy / "out")
                (copy / "proposals").write_text("")
                versions.append(Version(command, copy / "out", copy))
            for _ in range(count):
                question = tool_question(rng, graph) if rng.random() < .6 else page_question(rng, graph)
                one, other = (v.ask(question) if isinstance(question, str) else v.fetch(*question) for v in versions)
                asked += 1
                if one != other:
                    wrong += 1
                    if wrong <= 12:
                        print(f"{str(question)[:300]}\n  Python: {str(one)[:500]}\n  Rust:   {str(other)[:500]}")
            ends = [version.close() for version in versions]
            if ends[0] != ends[1]:
                print(f"they end differently: {ends}")
                wrong += 1
    print(f"{asked} questions, {wrong} answers different")
    return wrong


if __name__ == "__main__":
    sys.exit(bool(main(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3:])))
