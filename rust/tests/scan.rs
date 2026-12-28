//! Scans small folders. How the scanners compare with Python's is in tools/.

use canopy::scan::{deep, read_folder};
use std::path::PathBuf;
use venation::facts::Facts;

/// A folder that's deleted at the end of the test.
struct Folder(PathBuf);

impl Folder {
    fn new(name: &str, files: &[(&str, &str)]) -> Self {
        let folder = std::env::temp_dir().join(format!("canopy-{}-{name}", std::process::id()));
        for (path, content) in files {
            let path = folder.join(path);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, content).unwrap();
        }
        Folder(folder)
    }

    fn read(&self, ignore: &[&str]) -> Facts {
        read_folder(&self.0, "app", ignore).unwrap()
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        std::fs::remove_dir_all(&self.0).ok();
    }
}

fn paths(facts: &Facts) -> Vec<&str> {
    facts.files.iter().map(|file| file.path.as_str()).collect()
}

#[test]
fn reads_only_code_that_is_not_ignored() {
    let files = ["a.rs", "b/a.rs", "b/c/x.cpp", "build-1/x.h", "notes.txt", "Z.H"].map(|path| (path, ""));
    let folder = Folder::new("ignore", &files);
    assert_eq!(paths(&folder.read(&[])), ["Z.H", "a.rs", "b/a.rs", "b/c/x.cpp", "build-1/x.h"]);
    assert_eq!(paths(&folder.read(&["build-*", "/a.rs"])), ["Z.H", "b/a.rs", "b/c/x.cpp"]);
    assert_eq!(paths(&folder.read(&["b/c", "[!a-z].?"])), ["a.rs", "b/a.rs", "build-1/x.h"]);
    let languages: Vec<_> = folder.read(&["*.rs"]).languages.into_iter().map(|language| language.name).collect();
    assert_eq!(languages, ["cpp"]);
}

#[test]
fn names_rust_modules_after_their_crate_and_folders() {
    let folder = Folder::new(
        "modules",
        &[
            ("one/Cargo.toml", "[package]\nname = \"the-one\"\n[lib]\npath = \"src/start.rs\"\n"),
            ("one/src/start.rs", "struct A;"),
            ("one/src/b-c/mod.rs", "struct B;"),
            ("one/src/bin/tool.rs", "struct C;"),
            ("one/tests/t.rs", "mod inner { struct D; }"),
            ("loose.rs", "struct E;"),
        ],
    );
    let facts = folder.read(&[]);
    let mut names: Vec<_> = facts.files.iter().flat_map(|file| &file.types).map(|decl| decl.full.as_str()).collect();
    names.sort();
    assert_eq!(names, ["app::loose::E", "the_one::A", "the_one::b_c::B", "the_one::src::bin::tool::C", "the_one::tests::t::inner::D"]);
}

#[test]
fn links_a_call_to_its_method() {
    let folder = Folder::new(
        "calls",
        &[
            ("a.h", "struct Motor { void stop(); };\nclass Car { Motor motor; void halt() { motor.stop(); } };"),
            ("b.rs", "struct Pump; impl Pump { fn run(&self) {} }\nfn go(pump: &Pump) { pump.run(); new(); }\nfn new() {}"),
        ],
    );
    let graph = venation::link::link(&folder.read(&[])).unwrap().text();
    for id in ["cpp:Car", "cpp:Motor", "rust:app::b::Pump"] {
        assert!(graph.contains(&format!("\"{id}\"")), "{id} isn't in {graph}");
    }
    assert_eq!(graph.matches("\"step\": \"call\"").count(), 3, "{graph}");
    assert!(!graph.contains("\"unknown\""), "{graph}");
}

#[test]
fn knows_which_python_methods_a_subclass_overrides() {
    let folder = Folder::new(
        "python",
        &[
            ("pets/__init__.py", "from .base import Pet\n"),
            ("pets/base.py", "class Pet:\n    def call(self): self.noise()\n    def noise(self): pass\n    def feed(self): pass\n"),
            ("cat.py", "from pets import Pet\nclass Cat(Pet):\n    def noise(self): pass\n"),
        ],
    );
    let facts = folder.read(&[]);
    let functions = facts.files.iter().flat_map(|file| &file.functions);
    let overridden: Vec<_> = functions.filter(|function| function.r#virtual).map(|function| (&*function.name, function.line)).collect();
    assert_eq!(overridden, [("noise", 3)]);
    let graph = venation::link::link(&facts).unwrap().text();
    assert!(graph.contains(r#""from": "python:cat.py::Cat", "to": "python:pets/base.py::Pet""#), "{graph}");
}

#[test]
fn survives_deep_nesting() {
    let sum = " + g()".repeat(20_000);
    let choices = "if (a) {} else ".repeat(20_000);
    let folder = Folder::new(
        "deep",
        &[("a.cpp", &format!("int f() {{ {choices}{{}} return 1{sum}; }}")), ("b.rs", &format!("fn f() {{ 1{sum}; }}"))],
    );
    let graph = deep(|| Ok(venation::link::link(&folder.read(&[]))?.text())).unwrap();
    assert_eq!(graph.matches("\"g()\"").count(), 40_000);
}
