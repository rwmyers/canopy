"""canopy scan: reads a folder and writes project.json and graph.json to the target."""

from __future__ import annotations

import fnmatch
import functools
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from . import languages, resolve, schema

VERSION = 1
# Bundled libraries and build output, as folder names anywhere in the project
IGNORE = ["build", "target", "out", "dist", "node_modules", "third_party", "third-party", "vendor", "extern",
          "external", ".venv", "venv", "__pycache__", "cmake-build-*"]
DEEPEST = 100_000  # how many calls inside each other a scan may need


class ScanError(Exception):
    pass


def deep(run):
    """Code can be nested deeply, such as a long `else if` or sum, and canopy follows it with recursion."""
    @functools.wraps(run)
    def with_room(*args, **more):
        out = {}

        def work():
            try:
                out["result"] = run(*args, **more)
            except BaseException as error:
                out["error"] = error

        limit, size = sys.getrecursionlimit(), threading.stack_size(1 << 30)
        try:
            sys.setrecursionlimit(max(limit, DEEPEST))
            worker = threading.Thread(target=work)
            worker.start()
            worker.join()
        finally:
            threading.stack_size(size)
            sys.setrecursionlimit(limit)
        if "error" in out:
            raise out["error"]
        return out["result"]
    return with_room


def git(folder: Path, *args: str) -> bytes | None:
    """Run Git without letting it write to the scanned repo or run that repo's hooks."""
    done = subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-C", str(folder), *args], capture_output=True,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    return done.stdout if done.returncode == 0 else None


def list_files(folder: Path) -> list[str]:
    """What Git tracks, or every file if there's no Git."""
    try:
        tracked = git(folder, "ls-files", "-z")
    except FileNotFoundError:
        tracked = None
    if tracked:
        names = [os.fsdecode(n) for n in tracked.split(b"\0") if n]
    else:
        names = [str((Path(base) / name).relative_to(folder)) for base, folders, files in os.walk(folder)
                 for name in files if ".git" not in Path(base).relative_to(folder).parts]
    root = folder.resolve()
    return sorted({n for n in names if (folder / n).is_file() and (folder / n).resolve().is_relative_to(root)})


def ignored(path: str, patterns: list[str]) -> bool:
    """A pattern with a slash is a path from the top. One without matches any folder or file name."""
    parts = path.split("/")
    for pattern in patterns:
        pattern = pattern.strip("/") if pattern.strip("/").count("/") else pattern.rstrip("/")
        if "/" in pattern:
            pattern = pattern.lstrip("/")
            if any(fnmatch.fnmatchcase("/".join(parts[:n]), pattern) for n in range(1, len(parts) + 1)):
                return True
        elif any(fnmatch.fnmatchcase(part, pattern) for part in parts):
            return True
    return False


def commit(folder: Path) -> str | None:
    try:
        head = git(folder, "rev-parse", "--short=7", "HEAD")
        if not head:
            return None
        changed = git(folder, "status", "--porcelain", "--untracked-files=no", "--", ".")
    except FileNotFoundError:
        return None
    return head.decode().strip() + ("-dirty" if changed else "")


@deep
def make_graph(folder: Path, name: str, ignore: list[str]) -> dict:
    paths = [p for p in list_files(folder) if not ignored(p, ignore)]
    known = languages.load()
    by_extension = {e: language for language in known.values() for e in language.extensions}
    for language in known.values():
        wanted = {p: (folder / p).read_bytes() for p in paths if Path(p).name in language.project_files}
        language.prepare(name, wanted, paths)
    read, listed = {}, []
    for path in paths:
        language = by_extension.get(Path(path).suffix.lower())
        if not language:
            continue
        found = language.read(path, (folder / path).read_bytes())
        read.setdefault(language.name, {})[path] = found
        listed.append({"path": path, "language": language.name, "parse_errors": found.parse_errors})
    at = commit(folder)
    return {"format": "canopy-graph", "version": VERSION, "project": name,
            **({"commit": at} if at else {}), "files": listed, **resolve.build(known, read)}


def write(path: Path, content: str) -> None:
    """Replace a file in one step, so a reader never sees half of it."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(content)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise


def graph_text(graph: dict) -> str:
    """One entry per line, so the file can be read and compared."""
    def dump(value):
        return json.dumps(value, ensure_ascii=False)
    lines = [f"  {dump(k)}: {dump(v)}" for k, v in graph.items() if k not in ("files", "items", "links", "bodies")]
    for key in ("files", "items", "links"):
        lines.append(f"  {dump(key)}: [" + ",".join("\n    " + dump(v) for v in graph[key]) + "\n  ]")
    lines.append('  "bodies": {' + ",".join(f"\n    {dump(k)}: {dump(v)}" for k, v in graph["bodies"].items()) + "\n  }")
    return "{\n" + ",\n".join(lines) + "\n}\n"


def load_project(target: Path) -> dict | None:
    path = target / "project.json"
    if not path.exists():
        return None
    try:
        project = json.loads(path.read_text())
        schema.check("project", project)
    except ValueError as error:
        raise ScanError(f"{path} can't be read: {error}") from None
    return project


@deep
def scan(folder: Path | None, target: Path, ignore: list[str] | None = None) -> dict:
    """Scan, write the target directory and return the graph. `ignore` adds to the ignore list."""
    target = target.resolve()
    project = load_project(target)
    if folder is None:
        if not project:
            raise ScanError(f"{target} holds no canopy project yet. Name the folder to scan.")
        folder = Path(project["folder"])
    folder = folder.resolve()
    if not folder.is_dir():
        raise ScanError(f"{folder} isn't a folder. If the code has moved, name its new folder.")
    if target.is_relative_to(folder):
        raise ScanError(f"{target} is inside the scanned folder. Choose a target outside {folder}.")
    if project and Path(project["folder"]) != folder:
        # The same project may have moved. It can't be in both places.
        if Path(project["folder"]).exists() or project["name"] != folder.name:
            raise ScanError(f"{target} already holds a different project, {project['folder']}. "
                            "Nothing was written. Choose another target.")
        project["folder"] = str(folder)
    if not project:
        if target.exists() and any(target.iterdir()):
            raise ScanError(f"{target} has other files in it and isn't a canopy target. Nothing was written. "
                            "Choose an empty or new folder.")
        project = {"format": "canopy-project", "version": 1, "name": folder.name or "project",
                   "folder": str(folder), "ignore": list(IGNORE)}
    project["ignore"] += [i for i in ignore or () if i not in project["ignore"]]
    graph = make_graph(folder, project["name"], project["ignore"])
    schema.check("graph", graph)
    (target / "views").mkdir(parents=True, exist_ok=True)
    write(target / "project.json", json.dumps(project, indent=2, ensure_ascii=False) + "\n")
    write(target / "graph.json", graph_text(graph))
    return graph
