"""Compares two files of facts, such as Python's and Rust's.

    python3 tools/compare-facts.py PYTHON.json RUST.json [MERGED.json]

Rust doesn't read Python files yet. With MERGED.json, it writes Rust's facts with those files
added from Python's, for `venation link`.
"""

import json
import sys

sys.setrecursionlimit(100_000)
EMPTY = (None, False, [], "", {})
# Where an empty list means something else than none
KEPT = ("bounds", "body", "signature")


def tidy(value, key=""):
    """Without what's left out in one of the files because it's the default."""
    if isinstance(value, dict):
        found = {k: tidy(v, k) for k, v in value.items()}
        return {k: v for k, v in found.items() if v not in EMPTY or v == [] and k in KEPT or v == 0 and v is not False}
    return [tidy(v) for v in value] if isinstance(value, list) else value


def difference(one, other, path=""):
    if type(one) is type(other) is dict:
        for key in sorted({*one, *other}):
            if one.get(key) != other.get(key):
                return difference(one.get(key), other.get(key), f"{path}.{key}")
    if type(one) is type(other) is list:
        for at, pair in enumerate(zip(one, other)):
            if pair[0] != pair[1]:
                return difference(*pair, f"{path}[{at}]")
        return f"{path}: {len(one)} and {len(other)} entries"
    return f"{path}: {str(one)[:300]!r} and {str(other)[:300]!r}"


def main(python, rust, merged=None):
    one, other = (json.load(open(path)) for path in (python, rust))
    later = [file for file in one["files"] if file["language"] == "python"]
    files = {file["path"]: tidy(file) for file in one["files"] if file["language"] != "python"}
    found = {file["path"]: tidy(file) for file in other["files"]}
    wrong = [f"{path}: only in one of them" for path in sorted(files.keys() ^ found.keys())]
    wrong += [f"{path}{difference(files[path], found[path])}" for path in files.keys() & found.keys()
              if files[path] != found[path]]
    if [file["path"] for file in other["files"]] != list(files):
        wrong.append("the files are in another order")
    languages = [language for language in one["languages"] if language["name"] != "python"]
    for key, value in {"languages": languages, "project": one["project"], "commit": one.get("commit")}.items():
        if tidy(value) != tidy(other.get(key)):
            wrong.append(f"{key}{difference(tidy(value), tidy(other.get(key)))}")
    print("\n".join(wrong[:20]) or f"{len(files)} files have the same facts", f"({len(later)} more are Python's)")
    if merged:
        other["files"] = sorted(other["files"] + later, key=lambda file: file["path"])
        other["languages"] = sorted(other["languages"] + [language for language in one["languages"]
                                                          if language["name"] == "python"], key=lambda l: l["name"])
        with open(merged, "w") as out:
            json.dump(other, out, ensure_ascii=False)
    return len(wrong)


if __name__ == "__main__":
    sys.exit(bool(main(*sys.argv[1:])))
