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

The tests need `canopy-sample-firmware` and `canopy-sample-sensor` next to this folder, plus g++, make and cargo to build them.
