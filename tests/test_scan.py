"""Milestones 2 and 7: scans of the samples equal their hand-written answer files."""

import ast
import json
import shutil
import subprocess

import pytest
import rust_version
from answers import answer_blocks, blocks
from test_format import GRAPH

from canopy import cli, schema
from canopy.scan import ScanError, scan

BRACES = ["canopy-sample-firmware", "canopy-sample-sensor"]
SAMPLES = [*BRACES, "canopy-sample-notes"]


def snapshot(folder):
    """Every file with its content and times, .git included."""
    return {str(p.relative_to(folder)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in sorted(folder.rglob("*"))} | {".": (folder.stat().st_mtime_ns, None)}


@pytest.mark.parametrize("tag", ["v1", "v2"])
@pytest.mark.parametrize("name", SAMPLES)
def test_scan_equals_the_answer_file(checkout, tmp_path, name, tag):
    folder = checkout(name, tag)
    before = snapshot(folder)
    scan(folder, tmp_path / "out")
    assert snapshot(folder) == before, "scanning changed the scanned folder"
    graph = json.loads((tmp_path / "out/graph.json").read_text())
    schema.check("graph", graph)
    found, wanted = blocks(graph), answer_blocks((folder / "canopy-answer.txt").read_text())
    assert "\n".join(found) == "\n".join(wanted)


def test_the_firmware_with_comments(checkout, tmp_path):
    folder = checkout("canopy-sample-firmware", "v3")
    graph = scan(folder, tmp_path / "out")
    assert blocks(graph) == answer_blocks((folder / "canopy-answer.txt").read_text())
    found = {i["id"]: i["doc"].replace("\n", "\\n") for i in graph["items"] if "doc" in i}
    wanted = dict(row.split(" | ", 1) for row in (folder / "canopy-comments.txt").read_text().splitlines())
    assert found == (wanted if rust_version.PROGRAM else {}), "only the Rust version reads comments"


@pytest.mark.parametrize("name", SAMPLES)
def test_every_id_in_the_graph_exists(checkout, tmp_path, name):
    graph = scan(checkout(name, "v1"), tmp_path / "out")
    ids = [i["id"] for i in graph["items"]]
    assert len(ids) == len(set(ids))
    known = set(ids)
    assert {x[k] for x in graph["links"] for k in ("from", "to", "via") if x.get(k)} <= known
    assert set(graph["bodies"]) <= known


@pytest.mark.parametrize("name", BRACES)
def test_end_lines_close_what_the_start_lines_open(checkout, tmp_path, name):
    folder = checkout(name, "v1")
    for item in scan(folder, tmp_path / "out")["items"]:
        for place in item["at"]:
            rows = (folder / place["file"]).read_text().splitlines()[place["line"] - 1:place["end"]]
            code = "\n".join(rows)
            if item["name"] not in ("Temperature", "Stop"):  # these share a line with their enum
                assert code.count("{") == code.count("}"), f"{item['id']}\n{code}"
            assert rows[-1].rstrip()[-1] in "};,", f"{item['id']}\n{code}"
            if item["kind"] == "class":
                assert len(rows) == 1 or rows[-1].strip() in ("}", "};"), f"{item['id']}\n{code}"


def test_python_end_lines(checkout, tmp_path):
    """Python's own parser agrees on where every class and function ends."""
    folder = checkout("canopy-sample-notes", "v1")
    wanted = {(str(p.relative_to(folder)), n.lineno, n.end_lineno) for p in folder.rglob("*.py")
              for n in ast.walk(ast.parse(p.read_text())) if isinstance(n, ast.ClassDef | ast.FunctionDef)}
    items = scan(folder, tmp_path / "out")["items"]
    assert {(p["file"], p["line"], p["end"]) for i in items if i["kind"] != "field" for p in i["at"]} == wanted


def test_the_spec_example_is_part_of_the_firmware_graph(checkout, tmp_path):
    """The spec's example is this sample with a few classes left out."""
    graph = scan(checkout("canopy-sample-firmware", "v1"), tmp_path / "out")
    items = {i["id"]: i for i in graph["items"]}
    for wanted in GRAPH["items"]:
        found = items[wanted["id"]]
        assert {k: found[k] for k in wanted if k != "at"} == {k: v for k, v in wanted.items() if k != "at"}
        places = [{k: v for k, v in p.items() if k != "end"} for p in found["at"]]
        assert all(place in places for place in wanted["at"])
    assert all(link in graph["links"] for link in GRAPH["links"])
    (wanted, ), (found, ) = GRAPH["bodies"].values(), [graph["bodies"][k] for k in GRAPH["bodies"]]
    found[0]["then"][0]["to"].remove("cpp:app::RelayHeater::on()")  # the subclass the example leaves out
    assert found == wanted


@pytest.mark.parametrize("name", SAMPLES)
def test_same_code_gives_the_same_file(checkout, tmp_path, name):
    folder = tmp_path / "a" / name
    shutil.copytree(checkout(name, "v1"), folder)
    first, second = tmp_path / "one", tmp_path / "two"
    scan(folder, first)
    scan(folder, second)
    wanted = (first / "graph.json").read_bytes()
    assert (second / "graph.json").read_bytes() == wanted
    moved = tmp_path / "b" / name
    moved.parent.mkdir()
    folder.rename(moved)
    scan(moved, first)
    assert (first / "graph.json").read_bytes() == wanted
    assert json.loads((first / "project.json").read_text())["folder"] == str(moved)


def test_target_rules(checkout, tmp_path, capsys):
    one, two = (checkout(n, "v1") for n in BRACES)
    target = tmp_path / "out"
    with pytest.raises(ScanError, match="holds no canopy project"):
        scan(None, target)
    with pytest.raises(ScanError, match="inside the scanned folder"):
        scan(one, one / "graph")
    assert not (one / "graph").exists()
    scan(one, target)
    (target / "views/mine.json").write_text("{}")
    before = snapshot(target)
    with pytest.raises(ScanError, match="different project"):
        scan(two, target)
    assert snapshot(target) == before
    assert cli.main(["scan", "--out", str(target)]) == 0
    assert "13 classes" in capsys.readouterr().out
    assert (target / "views/mine.json").read_text() == "{}"
    other = tmp_path / "documents"
    other.mkdir()
    (other / "letter.txt").write_text("hello")
    with pytest.raises(ScanError, match="other files"):
        scan(one, other)
    assert [p.name for p in other.iterdir()] == ["letter.txt"]


def test_which_files(tmp_path):
    code = tmp_path / "code"
    for path in ["a.cpp", "vendor/b.cpp", "src/gen/c.cpp", "src/d.cpp", "notes.txt"]:
        (code / path).parent.mkdir(parents=True, exist_ok=True)
        (code / path).write_text("struct S {};\n")
    (tmp_path / "outside.cpp").write_text("struct Outside {};")
    (code / "link.cpp").symlink_to(tmp_path / "outside.cpp")

    def paths(target, **more):
        return [x["path"] for x in scan(code, tmp_path / target, **more)["files"]]

    assert paths("one") == ["a.cpp", "src/d.cpp", "src/gen/c.cpp"]
    assert paths("two", ignore=["src/gen"]) == ["a.cpp", "src/d.cpp"]
    assert paths("two") == ["a.cpp", "src/d.cpp"], "the ignore list is remembered"
    subprocess.run(["git", "init", "-q", code], check=True)
    subprocess.run(["git", "-C", code, "add", "a.cpp"], check=True)
    assert paths("three") == ["a.cpp"], "only what Git tracks"


def test_scan_survives_deep_nesting(tmp_path):
    code = tmp_path / "code"
    code.mkdir()
    (code / "a.cpp").write_text("int f() { " + "if (a) {} else " * 1000 + "{} return 1" + " + g()" * 1000 + "; }")
    (code / "b.rs").write_text("fn f() { g()" + " + g()" * 1000 + "; }")
    (code / "c.py").write_text("def f():\n    return g()" + " + g()" * 1000 + "\n")
    assert len(scan(code, tmp_path / "out")["files"]) == 3
