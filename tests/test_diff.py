"""`canopy diff`, which only the Rust version has. What it draws is tested in web/test."""

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import pytest

pytestmark = pytest.mark.skipif("CANOPY_RUST" not in os.environ, reason="Python has no canopy diff")

RELAY, SOLID = "cpp:app::RelayHeater", "cpp:app::SolidStateHeater"


def canopy(*args):
    return subprocess.run([Path(os.environ["CANOPY_RUST"]).resolve(), *args], capture_output=True, text=True)


def scan(code, target):
    done = canopy("scan", code, "--out", target)
    assert done.returncode == 0, done.stderr
    return target


@contextmanager
def compare(old, new):
    """Asks its server. A call gives the status and the answer."""
    program = Path(os.environ["CANOPY_RUST"]).resolve()
    server = subprocess.Popen([program, "diff", old, new, "--port", "0"], stdout=subprocess.PIPE, text=True)
    url = next(found[0] for line in server.stdout if (found := re.search(r"http\S+/", line)))

    def ask(path, body=None, method=None, **headers):
        data = None if body is None else json.dumps(body).encode()
        headers = {"Origin": url.rstrip("/"), **headers}
        request = urllib.request.Request(url + path, data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.status, json.loads(answer.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    try:
        yield ask
    finally:
        server.kill()
        server.wait()
        server.stdout.close()


def source(ask, item, side):
    status, answer = ask(f"api/source?id={quote(item)}&side={side}")
    assert status == 200, answer
    return answer["places"]


@pytest.fixture(scope="module")
def versions(checkout, tmp_path_factory):
    out = tmp_path_factory.mktemp("versions")
    return [scan(checkout("canopy-sample-firmware", tag), out / tag) for tag in ("v1", "v2")]


def test_says_how_much_changed(versions):
    done = canopy("diff", *versions, "--summary")
    # The renamed class counts as removed and as added until someone says it's the same
    assert done.stdout == "canopy-sample-firmware: 8 added, 6 removed, 4 changed, 1 with calls that go elsewhere\n"
    assert canopy("diff", versions[0], versions[0], "--summary").stdout == "canopy-sample-firmware: nothing changed\n"


def test_compares_again_with_a_rename(versions):
    with compare(*versions) as ask:
        status, answer = ask("api/graph")
        assert status == 200 and answer["compare"]["old"]["target"] == str(versions[0])
        assert [(one["from"], one["to"]) for one in answer["graph"]["suggestions"]] == [(RELAY, SOLID)]
        changes = {item["id"]: item.get("change") for item in answer["graph"]["items"]}
        assert (changes[RELAY], changes[SOLID]) == ("removed", "added")
        status, answer = ask("api/compare", {"renames": [[RELAY, SOLID]]})
        changes = {item["id"]: item.get("change") for item in answer["graph"]["items"]}
        assert status == 200 and RELAY not in changes and changes[SOLID] == "changed"
        # Nothing was kept
        assert ask("api/graph")[1]["graph"]["renames"] == []


def test_refuses_what_makes_no_sense(versions):
    with compare(*versions) as ask:
        assert ask("api/compare", {"renames": [["a", "b"]]})[0] == 400
        assert ask("api/compare", {"renames": "all"})[0] == 400
        assert ask("api/compare", {"renames": []}, Origin="http://evil.example")[0] == 403
        assert ask(f"api/source?id={quote(RELAY)}")[0] == 400
        assert ask(f"api/source?id={quote(RELAY)}&side=new")[0] == 404
        assert ask("api/views")[0] == 404 and ask("api/chat")[0] == 404
        assert ask("api/graph", method="GET", Host="evil.example")[0] == 403


def test_one_folder_scanned_twice(checkout, tmp_path):
    """The older code is no longer in the folder, so it comes from Git."""
    code = tmp_path / "firmware"
    shutil.copytree(checkout("canopy-sample-firmware", "v1"), code)
    old = scan(code, tmp_path / "old")
    subprocess.run(["git", "-C", code, "checkout", "-q", "v2"], check=True)
    new = scan(code, tmp_path / "new")
    with compare(old, new) as ask:
        [gone] = source(ask, RELAY, "old")
        assert gone["file"] == "src/RelayHeater.h" and "class RelayHeater" in gone["lines"][0]
        assert not gone.get("missing") and not gone["changed"]
        run = source(ask, "cpp:app::ControlTask::run()", "old")[1]["lines"]
        assert any("Logger::line" in line for line in run)
        run = source(ask, "cpp:app::ControlTask::run()", "new")[1]["lines"]
        assert any("display.show" in line for line in run) and not any("Logger" in line for line in run)


def test_code_that_was_never_committed(checkout, tmp_path):
    """Git doesn't have what was scanned, so the page has to say that the lines may be off."""
    code = tmp_path / "firmware"
    shutil.copytree(checkout("canopy-sample-firmware", "v1"), code)
    pin, relay = code / "src/Pin.h", code / "src/RelayHeater.h"
    pin.write_text("// not committed\n" + pin.read_text())
    old = scan(code, tmp_path / "old")
    assert json.loads((old / "graph.json").read_text())["commit"].endswith("-dirty")
    os.utime(pin, (os.path.getmtime(old / "graph.json") + 5,) * 2)
    relay.unlink()
    with compare(old, versions_of(checkout, tmp_path)) as ask:
        assert source(ask, "cpp:drivers::Pin", "old")[0]["changed"] is True
        assert source(ask, RELAY, "old")[0]["missing"] is True


def versions_of(checkout, tmp_path):
    return scan(checkout("canopy-sample-firmware", "v2"), tmp_path / "v2")


def test_a_graph_file_that_stands_alone(versions, tmp_path):
    alone = tmp_path / "old.json"
    shutil.copy(versions[0] / "graph.json", alone)
    with compare(alone, versions[1] / "graph.json") as ask:
        assert ask("api/graph")[1]["compare"]["old"]["code"] is None
        status, answer = ask(f"api/source?id={quote(RELAY)}&side=old")
        assert status == 404 and "stands alone" in answer["error"]
        assert source(ask, SOLID, "new")[0]["lines"]


def test_what_it_cant_open(versions, tmp_path):
    for bad in (tmp_path / "nothing", tmp_path):
        done = canopy("diff", bad, versions[1], "--summary")
        assert done.returncode == 1 and "holds no scan yet" in done.stderr
    broken = tmp_path / "broken.json"
    graph = json.loads((versions[0] / "graph.json").read_text())
    graph["links"][0]["to"] = "cpp:nothing"
    broken.write_text(json.dumps(graph))
    done = canopy("diff", broken, versions[1], "--summary")
    assert done.returncode == 1 and "the old graph is wrong" in done.stderr
