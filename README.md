# canopy

Scans a codebase with tree-sitter into one graph file, then draws class and sequence diagrams from it in a web UI. The full spec is in [docs/spec.md](docs/spec.md).

It's a prototype. It reads syntax only: no macros, no overload resolution, no type inference beyond what the code states.

It reads C++, Rust and Python. In Python, a call on something whose type the code doesn't say is shown as unknown, so annotated code gives better diagrams.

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

Then look at it:

```bash
.venv/bin/canopy open ~/graphs/code
```

That prints an address for your browser. It only answers on this machine. From another one, use an SSH tunnel: `ssh -L 8421:localhost:8421 nexus`. The page loads nothing from the internet.

A scan from before the format was called `venation` has to be made again, with `canopy scan --out` and its folder. Saved views stay as they are.

### A Git repo

`canopy serve` scans a repo as it is now and opens it, in one step. Only the Rust version has it.

```bash
rust/target/release/canopy serve ~/some/repo
```

- It includes edits and new files that aren't committed, but not what `.gitignore` leaves out. “Rescan” reads the code again and keeps the diagram as you left it.
- “Compare” shows what changed between any two versions: a branch, a tag, a commit or the code as it is now. It suggests what your branch changed since it left `main` (or `master`), or on that branch itself, your last changes. The address in the browser names both versions, so you can bookmark it.
- Older versions come straight from Git's objects. Nothing is checked out, and nothing in the repo is written.
- The graphs and saved views go to `~/.local/share/canopy/<name>`, or to `--out TARGET`. That's a normal target, so `canopy open` works on it too. Scanned commits are kept in its `commits` folder, which you can delete at any time.
- `--ignore src/libs` leaves something out of every version.

### What changed

`canopy diff` shows what changed between two scans, in the same diagrams. Only the Rust version has it. Keep the older scan by giving the newer one another target:

```bash
canopy=rust/target/release/canopy
$canopy scan ~/some/code --out ~/graphs/before
# ... the code changes ...
$canopy scan ~/some/code --out ~/graphs/after
$canopy diff ~/graphs/before ~/graphs/after            # prints an address, like open
$canopy diff ~/graphs/before ~/graphs/after --summary  # only prints how much changed
```

A `graph.json` works in place of a target, but without source code.

- Both diagrams have everything from both scans, with a sign, a word and a color for what was added, removed or changed. They start with the changes and what's directly linked to them. “Everything” shows the rest.
- A sequence diagram has the old and the new flow of one method in one drawing. A call that goes to another method now is drawn to both. Purple is a step that moved.
- “Calls elsewhere” means that the code reads the same, but a call in it can reach something else, such as a new subclass.
- Lines that only shift aren't a change. A change to a documentation comment alone has its own mark, and can be left out.
- A renamed class or method counts as removed and added, until you say it's the same one. Likely ones are listed. Nothing remembers that after you close it.
- The details show both sources as one. If the code has changed since the older scan, canopy reads it from Git. If it wasn't committed, the page says that the lines may be off.

There are no saved views and no chat in a comparison. Venation finds the differences, and its `DIFF.md` says exactly what counts.

### Chat

The chat box runs a CLI on this machine, once per message. By default that's Claude Code, and it has to be installed and signed in. It runs in an empty folder and gets only canopy's five tools: `find_items`, `get_item`, `get_calls`, `read_source` and `propose_filter`. Your messages, and the items and source lines the CLI asks for, may go to a hosted model. Everything else stays here.

```bash
canopy cli               # show what it runs
canopy cli --off         # run no CLI at all. --on turns it back on
canopy cli --set "mycli --tools {mcp_config}" --resume "--session {session}"
canopy cli --default     # back to Claude Code
```

The setting is in `~/.config/canopy/settings.json`, not in the target directory or the web UI, because it decides which program runs.

## Layout

- `canopy/languages/` has one file per language. Nothing else in canopy looks at the language.
- `canopy/facts.py` is what a language file reports, and `canopy/resolve.py` joins those facts into the graph.
- `canopy/server.py` serves the web UI. Its source is in `web/`, and the built copy in `canopy/ui/` is committed, so running canopy doesn't need Node.
- `web/src/venation.wasm` has the rules for saved views. It's built from the [venation](../venation) project next to this one, with `tools/build-wasm.sh`, and is committed too.
- `web/src/graph.ts` has the graph's types, made from venation's schema. `cd web && npm run types` makes it again.
- `rust/` is the Rust version, which will replace the Python code. It does everything that the Python code does, with the same commands. It links and checks graphs with venation, pins the same grammars that Python uses, and has the web UI and the schemas inside the program.
- `canopy/chat.py` runs the CLI, and `canopy/tools.py` is the MCP server with the five tools.
- `canopy/schemas/` describes the JSON files. The graph file's format is venation's, and `graph.schema.json` is a stricter version of its schema.

## Tests

The tests need `canopy-sample-firmware`, `canopy-sample-sensor` and `canopy-sample-notes` next to this folder, plus g++, make and cargo to build them.

`tests/test_public.py` checks two public projects as well, if you say where they are:

```bash
git clone https://github.com/InfiniTimeOrg/InfiniTime && git -C InfiniTime checkout 840348c
git clone https://github.com/BurntSushi/ripgrep && git -C ripgrep checkout 496a9db
CANOPY_PUBLIC=$PWD .venv/bin/pytest tests/test_public.py
```

The web UI has its own tests, which drive Google Chrome. They need Node:

```bash
cd web
npm ci
npm run build     # after changing anything in web/src
npm test          # CANOPY_PUBLIC works here too
```

### The Rust version

It needs Rust, and venation in `~/src/venation`. `rust/Cargo.toml` names a tag of that repo and its full path, so change the path there if you move it. To use a newer venation, name its tag there, then run `npm run types` in `web/`. The program is `rust/target/release/canopy`, and takes the same commands as `.venv/bin/canopy`.

```bash
cd rust
cargo test --release
cargo build --release
(cd .. && CANOPY_RUST=rust/target/release/canopy .venv/bin/pytest)        # canopy's own tests, on the Rust program
(cd ../web && CANOPY_RUST=../rust/target/release/canopy npm test)   # `canopy diff` is only tested here
../../venation/tools/check-projects.sh   # fetches the pinned projects and scans them with Python
tools/compare-projects.sh                # their graphs have to be the same from Rust, byte for byte
code=../../venation/.tools/projects/code
../.venv/bin/python tools/compare-scanners.py files 1 1000 $code/InfiniTime $code/ripgrep   # altered code
../.venv/bin/python tools/compare-scanners.py python 1 1000 $code/pip   # altered Python code
../.venv/bin/python tools/compare-scanners.py folders 1 1000   # made-up crates, folders and patterns
../.venv/bin/python tools/compare-answers.py 1 1000 ../../venation/.tools/projects/graphs/*   # the chat tools and the web server
tools/test-compare.sh                    # plants mistakes in Rust, which the comparisons have to notice
```

The Rust version also reads documentation comments, such as `///`, `/** */` and Python docstrings, and the details panel shows them. The Python version doesn't, so the comparisons leave them out. `rust/tests/docs.rs` has examples of what counts.

The two differ in a few more places, on purpose. Python has no `canopy diff`. Rust words a wrong pattern's error in its own way, refuses `a@localhost` as an address, answers unknown HTTP methods with 404 instead of 501, and stops with a message at a source file whose name isn't UTF-8.
