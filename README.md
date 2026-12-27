# canopy

Scans a codebase with tree-sitter into one graph file, then draws class and sequence diagrams from it in a web UI. The full spec is in [docs/spec.md](docs/spec.md).

It's a prototype. It reads syntax only: no macros, no overload resolution, no type inference beyond what the code states.

## Set up

Needs Python 3.11 or newer.

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

Then scan some code. Everything goes to the target directory, never into the scanned folder:

```bash
.venv/bin/canopy scan ~/some/code --out ~/graphs/code     # first time
.venv/bin/canopy scan --out ~/graphs/code                 # again, after the code changes
```

It reads the files Git tracks, or all of them if there's no Git. `project.json` in the target holds the list of what to skip. Add to it with `--ignore src/libs`, or edit the file.

## Layout

- `canopy/languages/` has one file per language. Nothing else in canopy looks at the language.
- `canopy/facts.py` is what a language file reports, and `canopy/resolve.py` joins those facts into the graph.
- `canopy/schemas/` describes the JSON files.

## Tests

The tests need `canopy-sample-firmware` and `canopy-sample-sensor` next to this folder, plus g++, make and cargo to build them.

`tests/test_public.py` checks two public projects as well, if you say where they are:

```bash
git clone https://github.com/InfiniTimeOrg/InfiniTime && git -C InfiniTime checkout 840348c
git clone https://github.com/BurntSushi/ripgrep && git -C ripgrep checkout 496a9db
CANOPY_PUBLIC=$PWD .venv/bin/pytest tests/test_public.py
```
