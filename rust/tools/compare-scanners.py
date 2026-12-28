"""Runs the Python and the Rust scanners on altered code and made-up folders, and compares them.

    .venv/bin/python rust/tools/compare-scanners.py files|folders SEED COUNT CODE...

`files` alters source files found in the CODE folders. `folders` makes COUNT small projects with
random names, Cargo.toml files and patterns to ignore. Needs venation next to canopy, for its
tools/save-facts.py, and the Rust build in rust/target/release.
"""

import importlib.util
import json
import os
import random
import subprocess
import sys
import tempfile
import traceback
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
BINARY = os.environ.get("CANOPY_RUST", HERE.parent / "target/release/canopy")


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


save = load(HERE.parents[2] / "venation/tools/save-facts.py")
compare = load(HERE / "compare-facts.py")
from canopy import languages  # noqa: E402
from canopy.languages import cpp, rust as rust_code  # noqa: E402
from canopy.scan import deep  # noqa: E402

SUFFIXES = {".cpp": "cpp", ".cc": "cpp", ".c": "cpp", ".h": "cpp", ".hpp": "cpp", ".rs": "rust"}
JUNK = [b"{", b"}", b"(", b")", b"<", b">", b"[", b"]", b";", b",", b"::", b"=", b"&", b"*", b"~", b"\"", b"'", b"#",
        b"\x1c", b"\x85", "\u2028".encode(), "\u00a0".encode(), "é".encode(), "名".encode(), b"\xff", b"\r\n", b"\0",
        b"//", b"/*", b"*/", b"!", b"?", b"|", b"_", b"..", b"->", b"=>", b"\\\n", b"\x0b", b"\xe2\x80"]
WORDS = {
    "cpp": b"""class struct union enum template<typename T> template<template<class>class T> namespace using typedef
        auto const static extern virtual override = default ; = 0; friend operator operator bool() ::a::b this-> new
        std::make_unique<Foo>(1) std::vector<int> std::map<int,Foo> a::B<C>::d if else for while do switch case
        default: try catch(...) return co_return [&](int x){ [=]{return 1;} #if #endif #define decltype(x) (*f)(int)
        int** Foo&& ... inline A::~A() Foo{1} throw typename T::x static_cast<Foo*>(x) sizeof(x) goto noexcept
        requires concept asm __attribute__((x)) alignas(8) private: public: protected: case""".split(),
    "rust": b"""struct enum trait impl fn new mod use pub pub(crate) crate:: self:: super:: Self:: Self self &mut dyn impl
        where T: 'a 'static let let_else if let Some(x) = else { match => while loop for in return unsafe async move
        || |x| |(a,b)| Box::new( <T as A>::b <T>::b Vec<u8> HashMap<A,B> Rc<A> ? .await ..= .. #[a] #![a] macro_rules!
        println!(""); as extern "C" const static type union ref box yield break 'a: loop r#fn r#"x"# *const *; fn(A)->B
        Some(Foo{}) Ok(1) A::B(2) A(3) dyn A+B [A;3] (A,) impl !A for try const{} _ self::a::{self,b as _,c::*}""".split(),
}
# Always compared too, because altered code rarely has them: text around the longest that's shown,
# in letters of more than one byte, and separators that only Python counts as white space
CORNERS = [(suffix, (start + "é" * length + "\x1c \x1f\x85\u2003x" + end).encode())
           for suffix, start, end in ((".cpp", 'void f() { g("', '"); }'), (".rs", 'fn f() { g("', '"); }'))
           for length in (0, 100, *range(145, 165))]
# Every library type that a scanner treats in its own way
CORNERS += [(".cpp", "".join(f"struct S{at} {{ {start}{name}<A, B> x; {start}{name}<C> y; }};\n" for start in ("", "std::")
                             for at, name in enumerate(sorted(cpp.SMART | cpp.HOLDS_LAST | cpp.HOLDS_FIRST))).encode()),
            (".rs", "".join(f"struct S{at} {{ x: {name}<A, B>, y: a::{name}<C> }}\n" for at, name in
                            enumerate(sorted(rust_code.SMART | rust_code.HOLDS | rust_code.HOLDS_LAST))).encode())]
# What makes an object and gives a pointer to it
CORNERS += [(".cpp", b"void f() { auto a = std::make_shared<A>(b()); a->c(); auto d = make_unique<x::D>(); d->e(); }"),
            (".rs", b"fn f() { let a = Box::new(A { b: c() }); a.d(); let e = Box::new(E::new()); e.g();"
                    b" let h = Box::new(i); let j = std::boxed::Box::new(J(1)); let k = Rc::new(K {}); Box::new(1, L {}); }")]


def alter(source, other, words, rng):
    for _ in range(rng.choice((1, 1, 2, 3, 6))):
        at = rng.randrange(len(source) + 1)
        end = min(len(source), at + rng.choice((1, 2, 5, 20, 100)))
        lines = source.split(b"\n")
        match rng.randrange(8):
            case 0:
                source = source[:at] + source[end:]
            case 1:
                source = source[:at] + rng.choice(JUNK) + source[at:]
            case 2:
                source = source[:at] + b" " + rng.choice(words) + b" " + source[at:]
            case 3:
                line = rng.randrange(len(lines))
                del lines[line:line + rng.choice((1, 1, 3))]
                source = b"\n".join(lines)
            case 4:
                start = rng.randrange(len(other) + 1)
                source = source[:at] + other[start:start + rng.choice((10, 60, 400))] + source[at:]
            case 5:
                source = source[:at] + source[at:end] * 2 + source[end:]
            case 6:
                one, two = rng.randrange(len(lines)), rng.randrange(len(lines))
                lines[one], lines[two] = lines[two], lines[one]
                source = b"\n".join(lines)
            case 7:
                source = source.replace(rng.choice(source.split() or [b"x"]), rng.choice(words), rng.choice((1, 3)))
    return source


def rust(folder, ignore=()):
    done = subprocess.run([BINARY, "facts", folder, *ignore], capture_output=True)
    if done.returncode:
        raise SystemExit(f"{folder}: {done.stderr.decode()[-2000:]}")
    return json.loads(done.stdout)


@deep
def files(rng, count, folders):
    found = {"cpp": [], "rust": []}
    for folder in folders:
        for path in sorted(Path(folder).rglob("*")):
            if path.suffix in SUFFIXES and path.is_file():
                found[SUFFIXES[path.suffix]].append((path.suffix, path.read_bytes()))
    known, crashes, wrong = languages.load(), Counter(), 0
    known["rust"].prepare("altered", {}, [])
    with tempfile.TemporaryDirectory() as place:
        place, one = Path(place) / "altered", {}
        place.mkdir()
        for number in range(count):
            if number < len(CORNERS):
                suffix, source = CORNERS[number]
                name = SUFFIXES[suffix]
            else:
                name = rng.choice(("cpp", "rust"))
                suffix, source = rng.choice(found[name])
                source = alter(source, rng.choice(found[name])[1], WORDS[name], rng)
            path = f"f{number}{suffix}"
            try:
                facts = known[name].read(path, source)
            except Exception as error:
                last = traceback.extract_tb(error.__traceback__)[-1]
                crashes[f"{type(error).__name__} at {Path(last.filename).name}:{last.lineno}"] += 1
                Path(tempfile.gettempdir(), "crash-" + path).write_bytes(source)
                continue
            (place / path).write_bytes(source)
            one[path] = json.loads(json.dumps(save.one_file(path, known[name], facts)))
        other = {file["path"]: file for file in rust(place)["files"]}
        for path in sorted(one.keys() | other.keys()):
            mine, its = compare.tidy(one.get(path)), compare.tidy(other.get(path))
            if mine != its:
                wrong += 1
                if wrong <= 5:
                    print(f"{path}{compare.difference(mine, its)}")
                    Path(tempfile.gettempdir(), "differs-" + path).write_bytes((place / path).read_bytes())
    broken = sum(1 for file in one.values() if file["parse_errors"])
    print(f"{len(one)} files, {broken} with parse errors, {wrong} different. Python crashed on:", dict(crashes))
    return wrong or crashes


NAMES = ["src", "lib", "bin", "a", "b-c", "tests", "mod", "main", "x.y", "é", "build", "cmake-build-1", "[z]", ".git", ".h"]
PATTERNS = ["*", "?", "s*", "[a-c]", "[!a]*", "[z]", "[[]z]", "src/", "/src", "a/b-c", "src/*.rs", "*.rs", "/", "", "*/a", "[a",
            "x.?", "a//", "//a/bin/", "[]a]", "[!]a]", "[c-a]", "[!c-a]", "[a-]", "b[-x]c", "**", "main.*", "[a-c-e]", "é"]
STARTS = ["src/lib.rs", "./src/a.rs", "lib.rs", "a//main.rs", "../lib.rs", "src/bin/a.rs", "src/b-c.rs", "/src/lib.rs", "main.rs"]


def manifest(rng):
    out = []
    if rng.random() < .85:
        out += ["[package]", rng.choice(['name = "one-two"', 'name = "é"', 'name = ""', 'version = "1"', 'name = "x"'])]
    if rng.random() < .4:
        out += ["[lib]"] + rng.sample([f'path = "{rng.choice(STARTS)}"', 'name = "the-lib"'], rng.randrange(3))
    for _ in range(rng.choice((0, 0, 1, 2))):
        out += ["[[bin]]"] + rng.sample([f'path = "{rng.choice(STARTS)}"', 'name = "a-tool"'], rng.randrange(3))
    if rng.random() < .05:
        out.append("not toml")
    return "\n".join(out) + "\n"


@deep
def folders(rng, count, _):
    wrong = 0
    for number in range(count):
        with tempfile.TemporaryDirectory() as place:
            folder = Path(place) / rng.choice(("plain", "a-b c", "é́x", "x.y"))
            folder.mkdir()
            for _ in range(rng.randrange(1, 14)):
                path = folder.joinpath(*(rng.choice(NAMES) for _ in range(rng.randrange(4))))
                name = rng.choice(("Cargo.toml", rng.choice(NAMES) + rng.choice((".rs", ".rs", ".RS", ".h", ".Cpp", ""))))
                try:
                    path.mkdir(parents=True, exist_ok=True)
                    (path / name).write_text(manifest(rng) if name == "Cargo.toml" else "struct A { b: C }\nmod d {}\n")
                except OSError:
                    continue  # a file has that name
            if rng.random() < .3:  # an ordinary crate
                for name in ("Cargo.toml", "src/lib.rs", "src/main.rs", "src/bin/tool.rs", "src/bin/a/main.rs", "src/b-c/mod.rs"):
                    try:
                        (folder / name).parent.mkdir(parents=True, exist_ok=True)
                        (folder / name).write_text(manifest(rng) if name == "Cargo.toml" else "struct A;\n")
                    except OSError:
                        continue
            if rng.random() < .3 and not (folder / ".git").exists():
                git = ["git", "-C", folder, "-c", "user.name=x", "-c", "user.email=x@example.com"]
                subprocess.run([*git, "init", "-q"], check=True)
                subprocess.run([*git, "add", "."], capture_output=True)
                subprocess.run([*git, "commit", "-qm", "x", "--allow-empty"], check=True)
                (folder / "later.rs").write_text("struct Later;")
                if rng.random() < .5:
                    subprocess.run([*git, "add", "later.rs"], check=True)
            ignore, taken = rng.sample(PATTERNS, rng.randrange(3)), Path(place) / "facts.json"
            save.main(folder, taken, None, *ignore)
            one, other = compare.tidy(json.loads(taken.read_text())), compare.tidy(rust(folder, ignore))
            if one != other:
                wrong += 1
                if wrong <= 5:
                    print(number, ignore, sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file()
                                                 and ".git/" not in str(p)), compare.difference(one, other))
    print(f"{count} folders, {wrong} different")
    return wrong


if __name__ == "__main__":
    kind, seed, count, *code = sys.argv[1:]
    sys.exit(bool({"files": files, "folders": folders}[kind](random.Random(int(seed)), int(count), code)))
