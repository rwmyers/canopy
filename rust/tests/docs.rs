//! Which documentation comment each item gets, and as what text. The answers are written by hand.

use canopy::scan::read_folder;
use serde_json::Value;

/// Checks the comments of every item in one file: the end of its id, then the text. Items without one are left out.
fn check(name: &str, code: &str, expected: &[(&str, &str)]) {
    check_all(&[(name, code)], expected);
}

fn check_all(files: &[(&str, &str)], expected: &[(&str, &str)]) {
    let folder = tempfile::tempdir().unwrap();
    for (name, code) in files {
        std::fs::write(folder.path().join(name), code).unwrap();
    }
    let text = venation::link::link(&read_folder::<&str>(folder.path(), "app", &[]).unwrap()).unwrap().text();
    assert!(venation::check::check(text.as_bytes()).unwrap().broken.is_none());
    let graph: Value = serde_json::from_str(&text).unwrap();
    let start = |id: &str| id.split_once(':').unwrap().1.trim_start_matches("app::a::").trim_start_matches("a.py::").to_string();
    let mut found: Vec<(String, String)> = vec![];
    for item in graph["items"].as_array().unwrap() {
        if let Some(doc) = item.get("doc") {
            found.push((start(item["id"].as_str().unwrap()), doc.as_str().unwrap().to_string()));
        }
    }
    let mut expected: Vec<_> = expected.iter().map(|(id, doc)| (id.to_string(), doc.to_string())).collect();
    found.sort();
    expected.sort();
    assert_eq!(found, expected, "in {}", files[0].1);
}

#[test]
fn cpp_comments_before_an_item() {
    let code = r#"
/** @file a.h */
#pragma once
/// One line
class A {
public:
    /**
     * Turns it on.
     *
     *   - indented
     * @param n how often
     */
    virtual void on(int n);
    //! Qt style
    int size;
    /*! Another
        way */
    A();
    // ordinary
    int plain;
    //////////////// banner
    int banner;
    /*** Section ***/
    int stars;
    /**/ int empty;
};

/// About nothing

/// First
/// second
// NOLINT
template <class T>
struct Box {};
/// Not this one
void between(); // ordinary, after it
int unrelated();
/** Typed */
typedef struct { int x; } Point;
/// @{
void grouped();
/** \file
 * Not about the function */
void first();
/// Exported
extern "C" void out();
/** Outside */
namespace n { void inner(); }
"#;
    check("a.h", code, &[
        ("A", "One line"),
        ("A::on(int)", "Turns it on.\n\n  - indented\n@param n how often"),
        ("A::size", "Qt style"),
        ("A::A()", "Another\nway"),
        ("Box", "First\nsecond"),
        ("between()", "Not this one"),
        ("Point", "Typed"),
        ("out()", "Exported"),
    ]);
}

#[test]
fn cpp_comments_after_an_item() {
    let code = r#"
struct A {
    int one; ///< First
    int two; /**< Second */
    int wide = 3, ///< Wide
                  ///< and more
        high;     //!< High
    /// Both
    int left, right;
    /// Its own
    int own;
    void run(); ///< Runs
    int bare;
};
enum Color {
    RED, ///< Like blood
    GREEN = 2, ///< Like grass
    BLUE ///< Like the sky
};
"#;
    check("a.h", code, &[
        ("A::one", "First"),
        ("A::two", "Second"),
        ("A::wide", "Wide\nand more"),
        ("A::high", "High"),
        ("A::left", "Both"),
        ("A::right", "Both"),
        ("A::own", "Its own"),
        ("A::run()", "Runs"),
        ("Color::RED", "Like blood"),
        ("Color::GREEN", "Like grass"),
        ("Color::BLUE", "Like the sky"),
    ]);
}

#[test]
fn a_header_counts_before_its_cpp() {
    let header = "struct A {\n/// From the header\nvoid f();\nvoid g();\n};\n";
    let code = "#include \"a.h\"\n/// From the code\nvoid A::f() {}\n/// Only here\nvoid A::g() {}\n";
    check_all(&[("a.h", header), ("a.cpp", code)], &[("A::f()", "From the header"), ("A::g()", "Only here")]);
}

#[test]
fn rust_comments() {
    let code = r##"//! About the module

/// A pump.
///
///     code
// ordinary
#[derive(Clone)]

/// Still the pump
pub struct Pump {
    /** Litres */
    pub size: u8, /// About the next one
    next: u8,
    #[doc = " From an \"attribute\""]
    #[doc(hidden)]
    other: u8,
    plain: u8,
}
//// ordinary
struct Pair(
    /// Left
    pub u8,
    u8,
);
/// Kinds
enum Kind {
    /// Small
    Small,
    Large,
}
/**
 * Runs
 *   it
 */
trait Run {
    /// Goes
    fn go(&self);
}
impl Run for Pump {
    /// Pumps
    fn go(&self) {
        /// Inner
        fn inner() {}
    }
}
#[doc = r#"Raw \n"#]
fn raw() {}
"##;
    check("a.rs", code, &[
        ("Pump", "A pump.\n\n    code\nStill the pump"),
        ("Pump::size", "Litres"),
        ("Pump::next", "About the next one"),
        ("Pump::other", "From an \"attribute\""),
        ("Pair::0", "Left"),
        ("Kind", "Kinds"),
        ("Kind::Small", "Small"),
        ("Run", "Runs\n  it"),
        ("Run::go()", "Goes"),
        ("Pump::Run::go()", "Pumps"),
        ("go::inner()", "Inner"),
        ("raw()", "Raw \\n"),
    ]);
}

#[test]
fn python_docstrings() {
    let code = r#""""About the module"""
class Pet:
    """A pet.

        Indented
    Not
    """
    name: str
    """About the name"""

    def feed(self):
        # ordinary
        r'Eats \n'
        return "no"

    @property
    def age(self):
        """\
        In "years"\t\\
        """

    def none(self):
        x = "no"

    def empty(self):
        """   """

def joined():
    "One" " two"

def formatted(x):
    f"No {x}"

def data():
    b"No"

def escaped():
    "One\n  two"
"#;
    check("a.py", code, &[
        ("Pet", "A pet.\n\n    Indented\nNot"),
        ("Pet::feed()", "Eats \\n"),
        ("Pet::age()", "In \"years\"\t\\"),
        ("joined()", "One two"),
        ("escaped()", "One\ntwo"),
    ]);
}

#[test]
fn windows_line_ends_and_other_letters() {
    check("a.h", "/// Größe\r\n/// é\r\nstruct A {};\r\n/**\r\n * b\r\n * c\r\n */\r\nstruct B {};\r\n", &[("A", "Größe\né"), ("B", "b\nc")]);
    check("a.py", "def f():\r\n    \"\"\"a\r\n    b\r\n    \"\"\"\r\n", &[("f()", "a\nb")]);
    check("a.rs", "/// a\r\n/// b\r\nstruct A;\r\n", &[("A", "a\nb")]);
}
