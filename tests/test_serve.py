"""`canopy serve`, which only the Rust version has. What the page does is tested in web/test."""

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

pytestmark = pytest.mark.skipif("CANOPY_RUST" not in os.environ, reason="Python has no canopy serve")

RUN, RELAY = "cpp:app::ControlTask::run()", "cpp:app::RelayHeater"


def program():
    return Path(os.environ["CANOPY_RUST"]).resolve()


def git(folder, *args):
    who = ["-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", *who, "-C", folder, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


@contextmanager
def serve(repo, *args, **env):
    """Asks its server. A call gives the status and the answer."""
    server = subprocess.Popen([program(), "serve", repo, "--port", "0", *args], text=True,
                              stdout=subprocess.PIPE, env={**os.environ, **env})
    url = next(found[0] for line in server.stdout if (found := re.search(r"http\S+/", line)))

    def ask(path, body=None, method=None, **headers):
        data = None if body is None else json.dumps(body).encode()
        headers = {"Origin": url.rstrip("/"), **headers}
        request = urllib.request.Request(url + path, data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=20) as answer:
                return answer.status, json.loads(answer.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    try:
        yield ask
    finally:
        server.kill()
        server.wait()
        server.stdout.close()


def compare(ask, old, new, renames=(), scan=True):
    status, answer = ask("api/compare", {"old": old, "new": new, "renames": list(renames), "scan": scan})
    assert status == 200, answer
    changes = {item["id"]: item["change"] for item in answer["graph"]["items"] if "change" in item}
    return answer["compare"], changes


def lines(ask, item, side, version):
    status, answer = ask(f"api/source?id={quote(item)}&side={side}&version={version or ''}")
    assert status == 200, answer
    return "\n".join(line for place in answer["places"] for line in place["lines"])


def every_file(folder):
    """Each file with its content and when it was written, Git's own included."""
    return {path: (path.lstat().st_mtime_ns, path.read_bytes()) for path in folder.rglob("*") if path.is_file()}


def scanned(code, out):
    subprocess.run([program(), "scan", code, "--out", out], check=True, capture_output=True)
    return (out / "graph.json").read_bytes()


@pytest.fixture
def repo(checkout, tmp_path):
    """The firmware on main at v1, and a branch at v2 that's checked out."""
    code = tmp_path / "code" / "firmware"
    shutil.copytree(checkout("canopy-sample-firmware", "v3"), code)
    git(code, "checkout", "-q", "-B", "main", "v1")
    git(code, "checkout", "-q", "-b", "work", "v2")
    return code


def test_a_commit_gives_the_same_graph_as_its_checkout(repo, tmp_path):
    before = every_file(repo)
    with serve(repo, "--out", tmp_path / "out") as ask:
        sides, _ = compare(ask, "refs/tags/v1", "refs/tags/v3")
        ids = {tag: git(repo, "rev-parse", tag) for tag in ("v1", "v3")}
        assert [sides[side]["id"] for side in ("old", "new")] == [ids["v1"], ids["v3"]]
        assert [sides[side]["name"] for side in ("old", "new")] == ["v1", "v3"]
        kept = next((tmp_path / "out/commits").iterdir())
        for tag, commit in ids.items():
            clone = tmp_path / tag / "firmware"
            subprocess.run(["git", "clone", "-q", "--branch", tag, repo, clone], check=True, capture_output=True)
            assert (kept / f"{commit}.json").read_bytes() == scanned(clone, tmp_path / f"{tag}-scan")
    assert every_file(repo) == before


def test_starts_with_edits_and_new_files(repo, tmp_path):
    (repo / ".gitignore").write_text("secret.cpp\n")
    (repo / "src/New.cpp").write_text("int brand_new() { return 1; }\n")
    (repo / "secret.cpp").write_text("int secret() { return 1; }\n")
    main = repo / "src/main.cpp"
    main.write_text(main.read_text() + "\nint edited() { return 2; }\n")
    before = every_file(repo)
    with serve(repo, "--out", tmp_path / "out") as ask:
        status, answer = ask("api/graph")
        assert status == 200 and answer["repo"] is True
        found = {item["id"] for item in answer["graph"]["items"]}
        assert {"cpp:brand_new()", "cpp:edited()"} <= found and "cpp:secret()" not in found
        assert answer["graph"]["commit"].endswith("-dirty")
        sides, changes = compare(ask, "HEAD", None)
        assert changes == {"cpp:brand_new()": "added", "cpp:edited()": "added"}
        assert "return 2" in lines(ask, "cpp:edited()", "new", sides["new"]["id"])
    assert every_file(repo) == before


def test_only_a_new_file(repo, tmp_path):
    """It isn't in the commit, so the graph can't claim to be of that commit."""
    (repo / "notes.txt").write_text("nothing to scan")
    with serve(repo, "--out", tmp_path / "out") as ask:
        assert ask("api/graph")[1]["graph"]["commit"] == git(repo, "rev-parse", "--short=7", "HEAD")
        (repo / "New.cpp").write_text("int brand_new() { return 1; }\n")
        assert ask("api/scan", {}) == (200, {})
        assert ask("api/graph")[1]["graph"]["commit"].endswith("-dirty")


def test_scans_again(repo, tmp_path):
    with serve(repo, "--out", tmp_path / "out") as ask:
        def ids():
            return {item["id"] for item in ask("api/graph")[1]["graph"]["items"]}
        assert "cpp:later()" not in ids()
        (repo / "src/Later.cpp").write_text("int later() { return 1; }\n")
        assert "cpp:later()" not in ids()
        assert ask("api/scan", {}) == (200, {})
        assert "cpp:later()" in ids()
        (repo / "src/Later.cpp").write_text("int even_later() { return 1; }\n")
        # A new comparison reads the code again too, but one for a rename doesn't
        assert compare(ask, "HEAD", None, scan=False)[1] == {"cpp:later()": "added"}
        assert compare(ask, "HEAD", None)[1] == {"cpp:even_later()": "added"}


def test_source_of_each_side(repo, tmp_path):
    with serve(repo, "--out", tmp_path / "out") as ask:
        sides, changes = compare(ask, "refs/heads/main", None)
        assert changes[RELAY] == "removed"
        old, new = sides["old"]["id"], sides["new"]["id"]
        assert new is None
        assert "Logger::line" in lines(ask, RUN, "old", old) and "display.show" in lines(ask, RUN, "new", new)
        assert "class RelayHeater" in lines(ask, RELAY, "old", old)
        solid = "cpp:app::SolidStateHeater"
        _, changes = compare(ask, old, new, [(RELAY, solid)], scan=False)
        assert RELAY not in changes and changes[solid] == "changed"
        # The other way around
        assert compare(ask, None, "refs/heads/main")[1][RELAY] == "added"


def test_what_it_suggests(repo, tmp_path):
    with serve(repo, "--out", tmp_path / "out") as ask:
        found = ask("api/versions")[1]
        assert found["branch"] == "work" and found["start"] == "refs/heads/main"
        names = [(one["kind"], one["name"]) for one in found["versions"]]
        assert ("branch", "work") in names and ("tag", "v3") in names
        assert names.count(("commit", git(repo, "rev-parse", "--short=7", "v1"))) == 1
        # Main went on, and that's not something this branch did
        split = git(repo, "rev-parse", "main")
        git(repo, "checkout", "-q", "main")
        (repo / "Main.cpp").write_text("int only_on_main() { return 1; }\n")
        git(repo, "add", "."), git(repo, "commit", "-qm", "go on")
        git(repo, "checkout", "-q", "work")
        found = ask("api/versions")[1]
        assert found["start"] == split
        assert found["versions"][0]["name"] == "main, where this branch left it"
        # On main itself: the commit before, or the last one if there are edits
        git(repo, "checkout", "-q", "main")
        ask("api/scan", {})
        assert ask("api/versions")[1]["start"] == split
        (repo / "Main.cpp").write_text("int edited() { return 1; }\n")
        ask("api/scan", {})
        assert ask("api/versions")[1]["start"] == git(repo, "rev-parse", "HEAD")
        # No branch at all
        git(repo, "checkout", "-q", "--detach", "-f", "v2")
        found = ask("api/versions")[1]
        assert found["branch"] is None and found["start"] == split


def test_a_branch_that_moves_on(repo, tmp_path):
    """What's drawn is of the commit that the branch was at, and the source has to be too."""
    with serve(repo, "--out", tmp_path / "out") as ask:
        old = compare(ask, "refs/heads/main", None)[0]["old"]["id"]
        git(repo, "branch", "-f", "main", "v2")
        assert "class RelayHeater" in lines(ask, RELAY, "old", old)
        assert compare(ask, "refs/heads/main", None)[1] == {}


def test_keeps_scanned_commits(repo, tmp_path):
    out = tmp_path / "out"
    with serve(repo, "--out", out) as ask:
        compare(ask, "v1", "v2")
    kept = {path: path.stat().st_mtime_ns for path in out.glob("commits/*/*.json")}
    assert len(kept) == 2
    old = out / "commits/0123456789abcdef"
    old.mkdir()
    (out / "commits/mine").mkdir()
    with serve(repo, "--out", out) as ask:
        compare(ask, "v1", "v2")
        assert not old.exists() and (out / "commits/mine").exists()
    assert kept == {path: path.stat().st_mtime_ns for path in out.glob("commits/*/*.json")}
    # Something else is left out now, so they no longer fit
    with serve(repo, "--out", out, "--ignore", "RelayHeater.h") as ask:
        assert RELAY not in compare(ask, "v1", "v2")[1]
    assert not any(path.exists() for path in kept)


def test_links_and_folders_inside_a_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "part/deep").mkdir(parents=True)
    (repo / "part/real.cpp").write_text("int real() { return 1; }\n")
    # The same name as one inside the part
    (repo / "real.cpp").write_text("int outside() { return 1; }\n")
    (repo / "part/ünï côde.cpp").write_text("int other() { return 1; }\n")
    (repo / "part/deep/back.cpp").symlink_to("../real.cpp")
    (repo / "part/twice.cpp").symlink_to("way/back.cpp")
    (repo / "part/way").symlink_to("deep")
    (repo / "part/out.cpp").symlink_to("../real.cpp")
    (repo / "part/loop.cpp").symlink_to("loop.cpp")
    (repo / "part/nowhere.cpp").symlink_to("nothing.cpp")
    git(tmp_path, "init", "-q", "-b", "main", repo)
    git(repo, "add", "."), git(repo, "commit", "-qm", "one")
    for folder, out in ((repo, "all"), (repo / "part", "part")):
        with serve(folder, "--out", tmp_path / out) as ask:
            compare(ask, "main", None)
            graph = json.loads((tmp_path / out / "graph.json").read_text())
            paths = [file["path"].removeprefix("part/") for file in graph["files"]]
            assert {"deep/back.cpp", "twice.cpp", "real.cpp", "ünï côde.cpp"} <= set(paths)
            assert ("out.cpp" in paths) == (folder == repo) and not {"loop.cpp", "nowhere.cpp"} & set(paths)
            [kept] = (tmp_path / out).glob("commits/*/*.json")
            assert kept.read_bytes() == (tmp_path / out / "graph.json").read_bytes()


def test_refuses_what_makes_no_sense(repo, tmp_path):
    out = tmp_path / "out"
    with serve(repo, "--out", out) as ask:
        def asks(old, new, **more):
            return ask("api/compare", {"old": old, "new": new, "renames": [], **more})
        assert asks(None, None)[0] == 400
        for bad in ("nothing", "", "--all", "--output=x", "v1..v2", "v1\nv2", "v1:src/main.cpp", "x\0y"):
            status, answer = asks(bad, None)
            assert status == 400 and "Git knows no commit" in answer["error"], bad
        assert asks(3, None)[0] == 400
        assert asks("v1", None, renames=[["a", "b"]])[0] == 400
        # Other pages can't make it scan, and reading never does
        evil = {"Origin": "http://evil.example"}
        assert ask("api/scan", {}, **evil)[0] == 403
        assert ask("api/compare", {"old": "v1", "new": None, "renames": []}, **evil)[0] == 403
        assert ask("api/scan", method="GET")[0] == 404
        v3 = git(repo, "rev-parse", "v3")
        for version in (v3, "v3", "../../project", "../../graph"):
            assert ask(f"api/source?id={quote(RUN)}&side=old&version={quote(version)}")[0] == 404
        assert not list(out.glob(f"commits/*/{v3}.json"))


def test_views_stay_when_it_starts_again(repo, tmp_path):
    view = {"format": "canopy-view", "version": 1, "name": "Mine", "diagram": "class", "filters": {},
            "known": [], "hidden": [], "layout": {}}
    for _ in range(2):
        with serve(repo, "--out", tmp_path / "out") as ask:
            if not ask("api/views")[1]["views"]:
                assert ask("api/views", view, "PUT")[0] == 200
    with serve(repo, "--out", tmp_path / "out") as ask:
        assert [one["view"]["name"] for one in ask("api/views")[1]["views"]] == ["Mine"]


def test_where_it_writes(repo, tmp_path):
    data = tmp_path / "data"
    with serve(repo, XDG_DATA_HOME=str(data)):
        assert (data / "canopy/firmware/graph.json").exists()
    # Another repo with the same name gets its own, and the first one keeps its place
    other = tmp_path / "other/firmware"
    shutil.copytree(repo, other)
    with serve(other, XDG_DATA_HOME=str(data)), serve(repo, XDG_DATA_HOME=str(data)):
        assert sorted(path.name for path in (data / "canopy").iterdir()) == ["firmware", "firmware-2"]

    def fails(*args):
        done = subprocess.run([program(), "serve", *args], capture_output=True, text=True, timeout=20)
        assert done.returncode == 1
        return done.stderr
    assert "inside the repo" in fails(repo / "src", "--out", repo / "graphs")
    assert not (repo / "graphs").exists()
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "isn't in a Git repo" in fails(plain, "--out", tmp_path / "x")
    assert "isn't a folder" in fails(tmp_path / "nothing", "--out", tmp_path / "x")


def test_a_repo_without_commits(tmp_path):
    repo = tmp_path / "fresh"
    git(tmp_path, "init", "-q", repo)
    (repo / "a.cpp").write_text("int a() { return 1; }\n")
    with serve(repo, "--out", tmp_path / "out") as ask:
        assert [item["id"] for item in ask("api/graph")[1]["graph"]["items"]] == ["cpp:a()"]
        found = ask("api/versions")[1]
        assert found["versions"] == [] and found["start"] is None
        assert ask("api/compare", {"old": "HEAD", "new": None, "renames": []})[0] == 400
