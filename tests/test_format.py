"""Milestone 1: the samples build, and the spec's examples pass the schemas."""

import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from canopy import schema

SPEC = (Path(__file__).parents[1] / "docs/spec.md").read_text()
EXAMPLES = {e["format"]: e for e in map(json.loads, re.findall(r"```json\n(.*?)```", SPEC, re.S))}
GRAPH, VIEW = EXAMPLES["venation"], EXAMPLES["canopy-view"]
TICK = "cpp:app::Thermostat::tick(int)"


def test_spec_examples_pass():
    schema.check("graph", GRAPH)
    schema.check("view", VIEW)


def change_graph(edit):
    graph = copy.deepcopy(GRAPH)
    edit(graph)
    return graph


@pytest.mark.parametrize("edit", [
    lambda g: g.update(version=2),
    lambda g: g.update(extra=1),
    lambda g: g["files"][0].update(path="/home/me/Heater.h"),
    lambda g: g["files"][0].update(path="../Heater.h"),
    lambda g: g["items"][0].update(kind="struct"),
    lambda g: g["items"][1].pop("declared_in"),
    lambda g: g["items"][1].pop("virtual"),
    lambda g: g["items"][1]["at"][0].update(line=0),
    lambda g: g["links"][0].update(certainty="unknown"),
    lambda g: g["links"][0].update(certainty="guessed"),
    lambda g: g["bodies"][TICK][0]["then"][0].pop("why"),
    lambda g: g["bodies"][TICK][0]["then"][0].update(why="virtual method, a subclass may run instead"),
    lambda g: g["bodies"][TICK][0]["else"][0].update(to=[]),
    lambda g: g["bodies"][TICK][0]["else"][0].update(certainty="unknown"),
    lambda g: g["bodies"][TICK][0].update(step="unless"),
])
def test_broken_graphs_fail(edit):
    with pytest.raises(schema.SchemaError):
        schema.check("graph", change_graph(edit))


def test_view_and_project_rules():
    with pytest.raises(schema.SchemaError):
        schema.check("view", {**VIEW, "filters": {"colour": "red"}})
    with pytest.raises(schema.SchemaError):
        schema.check("view", {**VIEW, "diagram": "sequence"})
    schema.check("view", {**VIEW, "diagram": "sequence", "start": TICK, "depth": 2})
    project = {"format": "canopy-project", "version": 1, "name": "x", "folder": "/a", "ignore": []}
    schema.check("project", project)
    with pytest.raises(schema.SchemaError):
        schema.check("project", {**project, "folder": "a"})


@pytest.mark.parametrize("tag", ["v1", "v2"])
@pytest.mark.parametrize("name, command", [
    ("canopy-sample-firmware", ["make", "run"]),
    ("canopy-sample-sensor", ["cargo", "run", "--offline"]),
    ("canopy-sample-notes", [sys.executable, "-W", "error", "main.py"]),
])
def test_samples_build_and_run(checkout, tool_env, tmp_path, name, command, tag):
    folder = tmp_path / name
    subprocess.run(["cp", "-r", checkout(name, tag), folder], check=True)
    done = subprocess.run(command, cwd=folder, env={**tool_env, "RUSTFLAGS": "-D warnings"},
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("tag", ["v1", "v2"])
@pytest.mark.parametrize("name", ["canopy-sample-firmware", "canopy-sample-sensor", "canopy-sample-notes"])
def test_answer_lines_point_at_the_named_code(checkout, name, tag):
    """Guards the hand-written answers against typing slips: every `file:line` in
    them must hold the name it claims."""
    folder = checkout(name, tag)
    checked = 0
    for entry in (folder / "canopy-answer.txt").read_text().splitlines():
        head, _, places = entry.partition(" @ ")
        if not places:
            continue
        bare = re.sub(r"\(.*", "", re.sub(r"\(anonymous\)::", "", " ".join(head.split()[1:])))
        word = re.split(r"::|:", bare.split()[0])[-1]
        for place in places.split(", "):
            path, line = place.split()[0].rsplit(":", 1)
            text = (folder / path).read_text().splitlines()[int(line) - 1]
            assert re.search(rf"(?<!\w){re.escape(word)}\b", text), f"{entry}\n{text}"
            checked += 1
    assert checked > 30
