"""Compares two files of facts, such as Python's and Rust's.

    python3 tools/compare-facts.py PYTHON.json RUST.json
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
        found = {k: tidy(v, k) for k, v in value.items() if k != "doc"}  # only Rust reads comments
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


def main(python, rust):
    one, other = (json.load(open(path)) for path in (python, rust))
    files = {file["path"]: tidy(file) for file in one["files"]}
    found = {file["path"]: tidy(file) for file in other["files"]}
    wrong = [f"{path}: only in one of them" for path in sorted(files.keys() ^ found.keys())]
    wrong += [f"{path}{difference(files[path], found[path])}" for path in files.keys() & found.keys()
              if files[path] != found[path]]
    if [file["path"] for file in other["files"]] != list(files):
        wrong.append("the files are in another order")
    for key in ("languages", "project", "commit"):
        if tidy(one.get(key)) != tidy(other.get(key)):
            wrong.append(f"{key}{difference(tidy(one.get(key)), tidy(other.get(key)))}")
    print("\n".join(wrong[:20]) or f"{len(files)} files have the same facts")
    return len(wrong)


if __name__ == "__main__":
    sys.exit(bool(main(*sys.argv[1:])))
