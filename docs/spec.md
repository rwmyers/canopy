# Canopy spec

Dec 27, 2026 · @Russell Myers

Canopy scans a codebase into one graph file, then draws class and sequence diagrams from it in a web UI. You can filter, rearrange and save each view. The scanner, web UI and saved views all run on nexus, and only the chat box may send code to a hosted model.

## What’s settled

These come from your answers. Everything else in this spec is my proposal, including the name canopy.

- **Purpose:** see the architecture of a system, in any language, with embedded C++ as one of them.
- **Order:** class diagrams first, then sequence diagrams.
- **Accuracy:** syntax only for now.
- **In the diagram:** classes, functions and fields.
- **Agent:** a chat box in the web UI that talks to a CLI you point it at. That chat may use a hosted model.
- **Saved views:** kept when the code changes, with new and gone items flagged.
- **Languages:** C++ and Rust first. No TypeScript.
- **Output:** goes to a target directory you choose, not into the scanned code.
- **Test code:** sample projects next to canopy. Your own codebase stays separate.

## How the parts fit

*Diagram: Only the chat reaches outside nexus (how the parts fit · blue is built for canopy)*

nexus\
your code · any scanned folder\
canopy scan · reads syntax only\
graph.json · items, links, call order\
web UI · diagrams and chat box\
saved views · filters and layout\
your CLI · Claude Code by default\
hosted model

The chat reads the graph through canopy, so it sees only what canopy hands it.

## Scanner

`canopy scan <folder> --out <target>` reads the code and writes everything to the target directory. It never writes inside the scanned folder.

```text
<target>/
  project.json     where the code is, and what to skip
  graph.json       rebuilt by every scan
  views/           one file per saved view
```

To scan again, `canopy scan --out <target>` is enough, because `project.json` remembers the folder. If the target already holds a different project, canopy stops and says so instead of overwriting it.

- **Which files:** what Git tracks, or every file if there’s no Git. An ignore list skips bundled libraries and build output.
- **Two passes:** first collect classes, fields and methods from all files, then work out which class each call goes to from the declared types.
- **Joins:** a C++ method’s header and .cpp entries become one item, and forward declarations don’t create items. A Rust type collects the methods from all its impl blocks, whichever file they’re in.
- **Per-language file:** each language has one file that says how its syntax maps to classes, fields, methods, calls and branches. The rest of canopy never looks at the language.
- **Errors:** a file that parses badly is still scanned, and its error count goes in the graph file so the web UI can warn you.
- **Same input, same output:** two scans of the same code give identical files.

C++ and Rust come first. They differ enough to keep the format from growing around one language:

| In canopy | C++ | Rust |
| --- | --- | --- |
| Class box | class, struct, union, enum | struct, enum, trait |
| Fields | member variables | struct fields, and the variants of an enum |
| Methods | members, in the header or .cpp | functions in every `impl` block |
| Arrows between types | `inherits` from a base class | `implements` a trait |
| Full name | namespace and class | crate, module and type |
| Guessed calls | virtual methods | `dyn` and generic types |

Python comes last, as the test that a new language needs only its own file.

**Stack:** Python for the scanner and local server, because the grammar pack I tested runs there. The web UI itself is written in TypeScript and React, with [React Flow](https://reactflow.dev/examples/nodes/node-resizer) because it already handles dragging and resizing boxes. [ELK](https://github.com/kieler/elkjs) does the first automatic layout.

Pin `tree-sitter-language-pack` to 0.13.0. That version ran with the network off. The newest one, 2.3.0, has a different interface and code for downloading grammars, so it would need its own check.

## Graph file

One JSON file holds the whole graph, and it’s the only thing the web UI and chat box read. The example is one small class that switches a heater on and off. I compiled the C++ behind it and checked every line number and name against it.

```json
{
  "format": "venation",
  "version": 1,
  "project": "canopy-sample-firmware",
  "commit": "a1b2c3d",
  "files": [
    { "path": "src/Heater.h", "language": "cpp", "parse_errors": 0 },
    { "path": "src/Thermostat.h", "language": "cpp", "parse_errors": 0 },
    { "path": "src/Thermostat.cpp", "language": "cpp", "parse_errors": 0 }
  ],
  "items": [
    { "id": "cpp:app::Heater", "kind": "class", "name": "Heater",
      "at": [{ "file": "src/Heater.h", "line": 3, "role": "definition" }] },
    { "id": "cpp:app::Heater::on()", "kind": "method", "name": "on",
      "declared_in": "cpp:app::Heater", "visibility": "public", "virtual": true,
      "params": [], "returns": { "text": "void" },
      "at": [{ "file": "src/Heater.h", "line": 6, "role": "declaration" }] },
    { "id": "cpp:app::Heater::off()", "kind": "method", "name": "off",
      "declared_in": "cpp:app::Heater", "visibility": "public", "virtual": false,
      "params": [], "returns": { "text": "void" },
      "at": [{ "file": "src/Heater.h", "line": 7, "role": "declaration" }] },
    { "id": "cpp:app::Thermostat", "kind": "class", "name": "Thermostat",
      "at": [{ "file": "src/Thermostat.h", "line": 4, "role": "definition" }] },
    { "id": "cpp:app::Thermostat::heater", "kind": "field", "name": "heater",
      "declared_in": "cpp:app::Thermostat", "visibility": "private",
      "type": { "text": "Heater&", "item": "cpp:app::Heater" },
      "at": [{ "file": "src/Thermostat.h", "line": 9, "role": "definition" }] },
    { "id": "cpp:app::Thermostat::tick(int)", "kind": "method", "name": "tick",
      "declared_in": "cpp:app::Thermostat", "visibility": "public", "virtual": false,
      "params": [{ "name": "celsius", "type": { "text": "int" } }],
      "returns": { "text": "void" },
      "at": [
        { "file": "src/Thermostat.h", "line": 7, "role": "declaration" },
        { "file": "src/Thermostat.cpp", "line": 5, "role": "definition" }
      ] }
  ],
  "links": [
    { "kind": "uses", "from": "cpp:app::Thermostat", "to": "cpp:app::Heater",
      "via": "cpp:app::Thermostat::heater", "certainty": "certain" }
  ],
  "bodies": {
    "cpp:app::Thermostat::tick(int)": [
      { "step": "if", "line": 6, "condition": "celsius < target",
        "then": [
          { "step": "call", "line": 7, "text": "heater.on()",
            "to": ["cpp:app::Heater::on()"], "certainty": "guessed",
            "why": "virtual" }
        ],
        "else": [
          { "step": "call", "line": 9, "text": "heater.off()",
            "to": ["cpp:app::Heater::off()"], "certainty": "certain" }
        ] }
    ]
  }
}
```

The example leaves out the constructors and two plain fields to stay short.

- **Paths** are relative to the scanned folder, so moving the folder changes nothing.
- **Ids** are built from the language, the full name and the parameter types, never from line numbers. A Rust id uses the crate and module path, plus the trait name for a method that comes from a trait. Module paths follow the files, so moving a Rust file counts as a rename. Python ids include the file. If two items still share an id, the file path is added to both.
- **Links** are `inherits`, `implements`, `uses` and `calls`. A class uses the types of its fields. A function outside any class uses the types of its parameters and local variables, and has no `via`. `calls` is worked out from the bodies, so it isn’t stored twice.
- **Bodies** list steps in source order: `call`, `if`, `loop`, `switch`, `try`, `closure` and `return`. A Rust `match` is a `switch`. In C++, creating an object is a `call` to its constructor, if the class declares one. The sequence diagram draws these.
- **Certainty** is `certain` (one matching target in the project), `guessed` (a virtual or trait call, or several matches, all listed in `to`) or `unknown` (no target found, such as a library call). A guess has a reason in `why`: `virtual`, `several`, `ending` or `generic`. The web UI puts it into words.
- **Documentation comments** are in `doc`, as plain text. Ordinary comments are left out. Only the Rust version reads them.
- **Format:** it's called `venation`, and [venation's FORMAT.md](../../venation/FORMAT.md) describes it in full.
- **Version** goes up when an old reader would misread the file. The web UI refuses a newer version and says to update.

## Web UI

`canopy open <target>` starts a server on nexus and prints its address. It listens on nexus itself only, unless you set another address. The page loads nothing from the internet.

**Class diagram.** Each class is a box with its fields and methods. Arrows show inheritance and which class a field points to. It opens on one folder or one class you search for, not on the whole codebase, which would be unreadable.

**Sequence diagram.** Pick a starting method and how many calls deep to go. Columns are classes, and calls run downward in source order. Branches and loops are drawn as labeled frames, because source order isn’t run order. Clicking a guessed call lists its possible targets.

In both, guessed links are dashed, unknown ones are gray, and clicking any item shows its source lines.

**Filters**

- Folder, namespace and language
- Name, by plain text or pattern
- Item type: class, function, field, method
- Public, protected or private
- Link type and certainty
- Distance from a chosen class, in steps

Filters combine, and each one shows as a tag you can remove. **Undo** covers filters, moves, resizing and hiding.

## Saved views

Each view is a small file in `views/` in the target directory. If you keep that directory in Git, commit `project.json` and `views/`, and leave `graph.json` out, since a scan rebuilds it.

```json
{
  "format": "canopy-view",
  "version": 1,
  "name": "Heating overview",
  "diagram": "class",
  "commit": "a1b2c3d",
  "filters": { "folders": ["src"], "kinds": ["class"], "hide_certainty": ["unknown"] },
  "known": ["cpp:app::Heater", "cpp:app::Thermostat"],
  "hidden": [],
  "layout": {
    "cpp:app::Thermostat": { "x": 80, "y": 40, "width": 260, "height": 150 },
    "cpp:app::Heater": { "x": 440, "y": 40, "width": 220, "height": 120 }
  }
}
```

`known` lists every item that matched the filters when you saved. Opening the view after a new scan compares that list with the new graph:

- **Still there:** keeps its position and size.
- **New:** matches the filters but isn’t in `known`. It gets a “new” mark and a free spot, and nothing else moves.
- **Gone:** is in `known` but not in the graph. It stays as a faded box with a “gone” mark until you dismiss it.
- **Renamed:** shows as one gone and one new. If their members mostly match, canopy suggests they’re the same, and you confirm before the position carries over.

The marks clear when you save again.

## Chat box

The chat box runs the CLI you choose, once per message, and shows its answer. The CLI is a setting, with Claude Code as the default. Another CLI works if it takes a prompt, prints an answer and can use MCP, the common way to give agents tools.

**What the CLI can use.** Canopy gives it five tools and nothing else:

- `find_items` and `get_item` search the graph and show one item with its links.
- `get_calls` returns the call steps from a method.
- `read_source` returns the lines of one item, only from the scanned folder.
- `propose_filter` sends a filter to the web UI.

**How a filter gets applied.** You ask “show only what touches the heater”. The CLI looks it up and calls `propose_filter`. The diagram changes at once, the chat says what was applied, and **Undo** puts it back. With the default command below, the CLI can’t change your code, your saved views or the graph.

**Default command:**

```bash
claude -p "$MESSAGE" --output-format json \
  --tools "" --strict-mcp-config --mcp-config canopy-mcp.json \
  --allowedTools "mcp__canopy__*" --setting-sources user
```

Follow-up messages add `--resume` with the session ID from the first answer. I took these flags from the [CLI reference](https://code.claude.com/docs/en/cli-reference) and haven’t run the command.

Run it from an empty folder, not the scanned one. The [Claude Code docs](https://code.claude.com/docs/en/headless.md) warn that `claude -p` can otherwise run hooks and connect servers that a project’s own settings define.

**What leaves nexus:** your message, plus the items and source lines the CLI asks for during that chat. Scanning, drawing and saving send nothing.

## Sample projects

Three small projects sit next to canopy in `src`, each its own Git repo that builds or runs. Each has a hand-written answer file with the classes, fields, links and call order canopy should find.

| Project | Language | What it tests |
| --- | --- | --- |
| `canopy-sample-firmware` | C++ | Header and .cpp pairs, forward declarations, virtual methods, fields held by reference, two classes with the same name in different namespaces, a message queue between tasks |
| `canopy-sample-sensor` | Rust | Structs, enums and traits, impl blocks in a different file from their type, dyn and generic calls, closures, loops and match, the same type name in two modules, a macro that creates a type |
| `canopy-sample-notes` | Python | Fields first set in the constructor, fields with no type, multiple inheritance |

Each has two tags. `v2` adds a class, removes one, renames one and moves a file, which tests the marks in saved views.

The message queue is there to check that canopy marks what it can’t follow. It isn’t expected to connect sender and receiver yet.

For real-world size, also scan two public projects:

- **C++:** [InfiniTime](https://github.com/InfiniTimeOrg/InfiniTime) at commit 840348c, the firmware I used in the [comparison](https://claude.ai/artifact/5Xo2xCVWrQP6M9ycNUF3jJ).
- **Rust:** [ripgrep](https://github.com/BurntSushi/ripgrep) at commit 496a9db, which I scanned with a throwaway script for this spec.

## Milestones

Each one ends in something you can run, and the next starts only when its check passes.

1. **Samples and format:** the C++ and Rust samples, their answer files, and a schema for the JSON files. **Check:** the samples build, and the example above passes the schema.
2. **Scanner for class diagrams:** types, fields, methods, inheritance and traits, written to the target directory. **Check:** the output equals the answer files, and nothing is written in the scanned folder. On InfiniTime’s own code it finds all 58 inheritance pairs and all 32 fields of `SystemTask`. On ripgrep, leaving out test folders, it finds 291 structs, 72 enums, 7 traits and 712 named fields. Two scans give the same graph, and so does a scan after moving the folder.
3. **Class diagram:** boxes, arrows, filters, moving and resizing. **Check:** you can get from InfiniTime’s full scan to `SystemTask` and its direct neighbors using filters alone.
4. **Saved views:** save, reopen, and flag changes. **Check:** a view saved on `v1` opens on `v2` with exactly the right items marked new and gone, and everything else where you left it.
5. **Sequence diagram:** call order, frames and certainty. **Check:** the samples match their answer files. On InfiniTime it links at least 1,378 of the 1,451 calls made through an object. On ripgrep it links at least 3,099 of 5,760. A hand check of 30 in each finds no wrong type marked certain.
6. **Chat box:** the tools, the CLI setting, and filters with undo. **Check:** first with a stand-in script that gives fixed answers, then with your CLI. With the CLI turned off, canopy makes no connections outside nexus.
7. **Python:** its language file and sample. **Check:** nothing outside the language file had to change.

**Expect thinner sequence diagrams for Rust.** Rust fields always state their type, so class diagrams should be as good as in C++. Local variables usually don’t, so syntax alone often can’t tell what a method is called on. My script linked 54% of such calls in ripgrep and 39% in Tock, an embedded operating system, against 95% in the C++ firmware. The Rust counts include calls on self, which are easy, so other calls do worse than that. Some of the rest are probably standard library calls that share a name with the project’s own methods. The language server rust-analyzer could fill it later, when you come back to accuracy.

## Left out for now

- **State diagrams.** The scanner doesn’t record state changes yet. They can come in a later version of the format.
- **Macros and overloads.** Macros are read as plain text, so types that a Rust macro creates don’t appear, and neither do calls written inside one. An overloaded C++ call lists every match as a guess.
- **Following messages between tasks, callbacks and function pointers.** These show as unknown.
- **Importing from code-review-graph.** Nothing here needs it.
- **Sharing, sign-in and more than one user.**

## To confirm before building

1. **Name:** is it canopy?
2. **CLI:** is Claude Code the one you’ll point it at? It only changes the default.
3. **Web UI address:** will you open it on nexus itself or from another machine? From another machine, I suggest an SSH tunnel, so canopy needs no sign-in of its own.
