"""Objects that C++ creates without a call that looks like one."""

import pytest

from canopy.scan import make_graph

CLASSES = """
#include <memory>
namespace app {
struct Plain { int x; };
class Heater { public: Heater(); explicit Heater(int pin); };
class Pump { public: Pump(int a, int b); };
}
"""


@pytest.fixture
def scanned(tmp_path):
    def get(body, before=""):
        code = tmp_path / "code"
        code.mkdir()
        (code / "main.cpp").write_text(f"{CLASSES}{before}\nvoid run(app::Pump& given) {{ {body} }}\n")
        graph = make_graph(code, "code", [])
        run = "cpp:run(app::Pump&)"
        uses = {x["to"].rpartition("::")[2] for x in graph["links"] if x["kind"] == "uses" and x["from"] == run}
        return [(s["text"], s["certainty"], len(s["to"])) for s in graph["bodies"].get(run, [])], uses
    return get


@pytest.mark.parametrize("code, shown", [
    ("app::Pump p(1, 2);", "app::Pump p(1, 2)"),
    ("app::Pump p{1, 2};", "app::Pump p{1, 2}"),
    ("app::Pump p = {1, 2};", "app::Pump p = {1, 2}"),
    ("app::Pump p(a, b);", "app::Pump p(a, b)"),        # reads like a function declaration
    ("static const app::Pump p(1, 2);", "app::Pump p(1, 2)"),
    ("auto p = app::Pump{1, 2};", "app::Pump{1, 2}"),
    ("auto p = new app::Pump(1, 2);", "new app::Pump(1, 2)"),
    ("auto p = std::make_unique<app::Pump>(1, 2);", "std::make_unique<app::Pump>(1, 2)"),
])
def test_creating_an_object_calls_its_constructor(scanned, code, shown):
    assert scanned(code)[0] == [(shown, "certain", 1)]


def test_several_constructors_are_a_guess(scanned):
    assert scanned("app::Heater h;") == ([("app::Heater h", "guessed", 2)], {"Pump", "Heater"})


@pytest.mark.parametrize("code", [
    "app::Heater* p;", "app::Heater& r = other;", "extern app::Heater e;", "app::Heater f();", "app::Heater f(int pin);",
    "app::Plain p;", "app::Plain p{1};", "int n(3);", "std::string s(text);",
])
def test_these_run_no_constructor_of_the_project(scanned, code):
    assert scanned(code)[0] == []


def test_a_function_uses_its_parameters_and_variables(scanned):
    assert scanned("std::vector<app::Plain> many; for (app::Heater* h : all) {}")[1] == {"Pump", "Plain", "Heater"}


def test_a_method_only_uses_fields(tmp_path):
    (tmp_path / "a.cpp").write_text(CLASSES + "class Task { app::Plain field; void go(app::Pump& p) { app::Heater h; } };")
    links = make_graph(tmp_path, "a", [])["links"]
    assert [(x["from"], x["to"]) for x in links] == [("cpp:Task", "cpp:app::Plain")]
