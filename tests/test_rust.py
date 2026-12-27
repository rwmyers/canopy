"""Rust habits that the sample doesn't cover."""

from canopy.scan import make_graph


def test_a_function_called_new(tmp_path):
    """`new` is only special after a type's name. This used to stop the whole scan."""
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "app"\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lib.rs").write_text(
        "struct Pump;\nimpl Pump { fn on(&self) {} }\nfn new() -> Pump { Pump }\nfn go() { new().on(); Box::new(new()).on(); }\n")
    calls = [step for step in make_graph(tmp_path, "app", [])["bodies"]["rust:app::go()"] if step["step"] == "call"]
    assert [(c["text"], c["to"], c["certainty"]) for c in calls] == [
        ("new()", ["rust:app::new()"], "certain"),
        ("new().on()", ["rust:app::Pump::on()"], "certain"),
        ("new()", ["rust:app::new()"], "certain"),
        ("Box::new(new())", [], "unknown"),
        ("Box::new(new()).on()", ["rust:app::Pump::on()"], "certain")]
