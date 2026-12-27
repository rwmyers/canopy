"""Python habits that the sample doesn't cover, most of them found by comparing
scans of pytest and pip with the calls they really made."""

import pytest

from canopy.scan import make_graph


@pytest.fixture
def calls(tmp_path):
    """Scan some files and return line text -> (certainty, targets) for the calls in main.py."""
    def found(steps):
        for step in steps:
            if step["step"] == "call":
                yield step["text"], (step["certainty"], [t.removeprefix("python:") for t in step["to"]])
            parts = [step.get(k, []) for k in ("then", "else", "body")]
            for part in parts + [c["body"] for k in ("cases", "handlers") for c in step.get(k, [])]:
                yield from found(part)

    def get(files):
        for name, code in files.items():
            path = tmp_path / "code" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(code)
        graph = make_graph(tmp_path / "code", "code", [])
        return {k: v for name, body in graph["bodies"].items() if name.startswith("python:main.py")
                for k, v in found(body)}
    return get


BASE = "class A:\n    def go(self): ...\nclass B:\n    def go(self): ...\n"


def test_a_name_with_two_values_has_no_known_type(calls):
    got = calls({"main.py": BASE + "def f(x):\n    a = A()\n    b = A()\n    if x: b = B()\n    a.go()\n    b.go()\n    x.go()\n"})
    assert got["a.go()"] == ("certain", ["main.py::A::go()"])
    assert got["b.go()"] == got["x.go()"] == ("unknown", [])


def test_a_field_set_to_two_types_has_no_known_type(calls):
    got = calls({"main.py": BASE + "class C:\n    def __init__(self):\n        self.a = None\n        self.b = A()\n"
                            "    def set(self):\n        self.a = A()\n        self.b = B()\n"
                            "    def run(self):\n        self.a.go()\n        self.b.go()\n"})
    assert got["self.a.go()"] == ("certain", ["main.py::A::go()"])
    assert got["self.b.go()"] == ("unknown", [])


def test_a_mixin_can_replace_a_method(calls):
    code = BASE.replace("B:", "Mixin:") + "class C(Mixin, A): ...\ndef f(a: A, m: Mixin):\n    a.go()\n    m.go()\n"
    got = calls({"main.py": code})
    assert got["a.go()"][0] == "guessed"
    assert got["m.go()"] == ("certain", ["main.py::Mixin::go()"])


def test_any_class_can_stand_in_for_a_protocol(calls):
    got = calls({"main.py": "from typing import Protocol\nclass P(Protocol):\n    def go(self): ...\ndef f(p: P):\n    p.go()\n"})
    assert got["p.go()"] == ("guessed", ["main.py::P::go()"])


def test_imports(calls):
    got = calls({"pkg/__init__.py": "from .inner import *\nfrom . import inner as other\n",
                 "pkg/inner.py": "class A:\n    def go(self): ...\ndef free(): ...\n",
                 "main.py": "import pkg.inner, pkg.inner as i\nfrom pkg import A, other\n"
                     "def f(a: A):\n    a.go()\n    pkg.inner.free()\n    i.free()\n    other.free()\n    pkg.free()\n"
                     "def g():\n    from pkg.inner import free\n    free()\n"})
    assert got["a.go()"] == ("certain", ["pkg/inner.py::A::go()"])
    for call in ("pkg.inner.free()", "i.free()", "other.free()", "pkg.free()", "free()"):
        assert got[call] == ("certain", ["pkg/inner.py::free()"]), call


def test_a_package_scanned_on_its_own_can_import_itself(calls):
    got = calls({"__init__.py": "", "inner.py": "def free(): ...\n",
                 "main.py": "from code.inner import free\ndef f():\n    free()\n"})
    assert got["free()"] == ("certain", ["inner.py::free()"])


def test_dicts_and_loops(calls):
    got = calls({"main.py": BASE + "def f(d: dict[A, B], many: list[A]):\n    for k in d: k.go()\n"
                            "    for v in d.values(): v.go()\n    [m.go() for m in many]\n    many[0].go()\n"})
    assert got["k.go()"] == ("unknown", [])
    assert got["v.go()"] == ("certain", ["main.py::B::go()"])
    assert got["m.go()"] == got["many[0].go()"] == ("certain", ["main.py::A::go()"])


def test_a_type_can_name_itself(calls):
    got = calls({"main.py": BASE + "type T = A | T\ntype U = B | V\ntype V = A | U\n"
                            "def f(t: T, v: V):\n    t.go()\n    v.go()\n"})
    assert got["t.go()"] == ("certain", ["main.py::A::go()"])
    assert got["v.go()"] == ("guessed", ["main.py::A::go()", "main.py::B::go()"])
