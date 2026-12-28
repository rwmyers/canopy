"""The spec's checks against two public projects, on their C++ and Rust code. Skipped unless CANOPY_PUBLIC names
a folder that holds clones of them. The README says how to get them."""

import json
import os
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from canopy import facts, resolve
from canopy.scan import scan
from rust_version import PROGRAM

PUBLIC = Path(os.environ.get("CANOPY_PUBLIC", "/nonexistent"))
COMMITS = {"InfiniTime": "840348c", "ripgrep": "496a9db"}
IGNORE = {"InfiniTime": ["src/libs", "src/FreeRTOS"], "ripgrep": ["tests", "benches"]}

pytestmark = pytest.mark.skipif(not PUBLIC.is_dir(), reason="CANOPY_PUBLIC isn't set")


@pytest.fixture(scope="module")
def graph_of(tmp_path_factory):
    made = {}

    def get(name):
        if name not in made:
            head = subprocess.check_output(["git", "-C", PUBLIC / name, "rev-parse", "HEAD"], text=True)
            assert head.startswith(COMMITS[name]), f"{name} is at the wrong commit"
            made[name] = scan(PUBLIC / name, tmp_path_factory.mktemp(name) / "out", IGNORE[name])
        return made[name]

    return get


def test_infinitime_classes(graph_of):
    graph = graph_of("InfiniTime")
    assert sum(1 for x in graph["links"] if x["kind"] == "inherits" and x["from"].startswith("cpp:")) == 58
    fields = [i for i in graph["items"] if i["kind"] == "field"
              and i["declared_in"] == "cpp:Pinetime::System::SystemTask"]
    assert len(fields) == 32


def test_ripgrep_classes(graph_of):
    graph = graph_of("ripgrep")
    form = {i["id"]: i["form"] for i in graph["items"] if i["kind"] == "class"}
    assert Counter(form.values()) == {"struct": 291, "enum": 72, "trait": 7}
    assert sum(1 for i in graph["items"] if i["kind"] == "field" and form[i["declared_in"]] == "struct"
               and not i["name"].isdigit()) == 712


@pytest.mark.parametrize("name", COMMITS)
def test_moved_and_rescanned(graph_of, tmp_path, name):
    """The same graph from a copy in another folder, and nothing changed in that folder."""
    moved = tmp_path / name
    subprocess.run(["cp", "-r", PUBLIC / name, moved], check=True)
    before = {p: p.lstat().st_mtime_ns for p in moved.rglob("*")}
    scan(moved, tmp_path / "out", IGNORE[name])
    assert {p: p.lstat().st_mtime_ns for p in moved.rglob("*")} == before
    assert json.loads((tmp_path / "out/graph.json").read_text()) == graph_of(name)


@pytest.mark.skipif(bool(PROGRAM), reason="It counts inside the Python version. The Rust one makes the same graph")
@pytest.mark.parametrize("name, least", [("InfiniTime", 1378), ("ripgrep", 3099)])
def test_calls_through_an_object(monkeypatch, tmp_path, name, least):
    """Counts `object.method()` calls whose method name exists in the project. The spec's own
    count was 1,451 and 5,760, so close totals mean this counts the same thing."""
    calls = Counter()
    step = resolve.Body.step

    def counting(body, raw):
        out = step(body, raw)
        if body.resolver.language.name in ("cpp", "rust") and isinstance(raw, facts.CallStep) and isinstance(raw.call, facts.Call) and isinstance(raw.call.func, facts.Member):
            names = vars(body.resolver).setdefault("names", {m.main.name for m in body.resolver.functions if m.owner})
            if raw.call.func.name in names:
                calls[out[0]["certainty"]] += 1
        return out

    monkeypatch.setattr(resolve.Body, "step", counting)
    scan(PUBLIC / name, tmp_path / "out", IGNORE[name])
    total = {"InfiniTime": 1451, "ripgrep": 5760}[name]
    assert abs(calls.total() - total) < 0.01 * total
    assert calls["certain"] + calls["guessed"] >= least
