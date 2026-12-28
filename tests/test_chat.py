"""The chat box, its CLI setting and the five tools, with a stand-in CLI that gives fixed answers."""

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from canopy import chat, cli
from canopy.scan import scan
from canopy.server import Server, Target
from canopy.tools import TOOLS, Tools
from rust_version import COMMAND
from test_server import ask

STAND_IN = f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).with_name('stand_in_cli.py')))} --mcp-config {{mcp_config}}"


@pytest.fixture(autouse=True)
def own_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


@pytest.fixture
def target(checkout, tmp_path):
    scan(checkout("canopy-sample-firmware", "v1"), tmp_path / "out")
    return Target(tmp_path / "out")


@pytest.fixture
def server(target):
    cli.main(["cli", "--set", STAND_IN, "--resume", "--resume {session}"])
    made = Server(target)
    threading.Thread(target=made.serve_forever, args=(0.02,), daemon=True).start()
    yield made
    made.shutdown()
    made.server_close()


def say(server, message, talk=None):
    status, answer, _ = ask(server, "POST", "/api/chat", {"message": message, "talk": talk})
    return status, answer


def test_a_message_and_a_filter(server):
    before = {p: p.read_bytes() for p in server.target.folder.rglob("*") if p.is_file()}
    status, answer = say(server, "show only what touches the heater")
    assert status == 200 and answer["answer"] == "Showing cpp:app::Heater and its direct neighbors."
    assert answer["proposals"] == [{"keep_current": False, "filters": {
        "near": {"item": "cpp:app::Heater", "steps": 1}, "hide_links": ["calls"], "hide_certainty": ["unknown"]}}]
    assert say(server, "hello", answer["talk"]) == (200, {"answer": "You said: hello", "proposals": [], "talk": answer["talk"]})
    assert {p: p.read_bytes() for p in server.target.folder.rglob("*") if p.is_file()} == before


def test_runs_in_an_empty_folder_with_only_the_five_tools(server):
    first = say(server, "report")[1]
    said = json.loads(first["answer"])
    assert said == {"folder": [], "resume": None,
                    "tools": ["find_items", "get_item", "get_calls", "read_source", "propose_filter"]}
    # The next message carries on, and a new talk doesn't
    assert json.loads(say(server, "report", first["talk"])[1]["answer"])["resume"] == "stand-in-1"
    assert json.loads(say(server, "report", "made-up")[1]["answer"])["resume"] is None


def test_odd_messages_arrive_unchanged(server):
    for message in ["--help", "$(touch /tmp/x) `id` \"quoted\"", "två\nrader {session}"]:
        assert say(server, message)[1]["answer"] == f"You said: {message}"


def test_a_cli_without_json_that_takes_the_message_as_an_argument(server):
    cli.main(["cli", "--set", f"{shlex.quote(sys.executable)} -c 'import sys; print(sys.argv[1:])' {{message}}"])
    assert say(server, "a b; c")[1]["answer"] == "['a b; c']"


def test_failures_say_why(server):
    assert say(server, "fail") == (409, {"error": f"{Path(sys.executable).name} failed: no credit left"})
    assert say(server, " ")[0] == 400
    cli.main(["cli", "--set", "no-such-program"])
    assert "couldn't run no-such-program" in say(server, "hello")[1]["error"]
    assert ask(server, "GET", "/api/chat")[1]["found"] is False
    assert ask(server, "POST", "/api/chat", {"message": "hello"}, Origin="http://evil.example")[0] == 403


def test_one_message_at_a_time_and_stop(server):
    answers = []
    waiting = threading.Thread(target=lambda: answers.append(say(server, "wait")))
    waiting.start()
    while not server.chat.running:
        time.sleep(0.01)
    assert "still answering" in say(server, "hello")[1]["error"]
    process = server.chat.running
    assert ask(server, "DELETE", "/api/chat")[0] == 200
    waiting.join(5)
    assert answers == [(409, {"error": "Stopped."})] and process.poll() is not None
    assert say(server, "hello")[0] == 200


def test_the_setting(server, capsys):
    cli.main(["cli", "--off"])
    assert ask(server, "GET", "/api/chat")[1]["on"] is False
    assert say(server, "hello") == (409, {"error": "Chat is off. `canopy cli --on` turns it on."})
    assert STAND_IN.split()[1] in capsys.readouterr().out
    cli.main(["cli", "--default"])
    assert chat.settings() == {"on": True, "command": chat.COMMAND, "resume": chat.RESUME}
    chat.settings_file().write_text('{"chat": {"command": "rm"}}')
    assert "can't read the chat settings" in say(server, "hello")[1]["error"]
    # A page can't choose which program runs
    for method in ("PUT", "POST"):
        assert ask(server, method, "/api/settings", {"command": ["id"]})[0] == 404


# ---- the tools

def test_find_and_get(target):
    tools = Tools(target)
    found = json.loads(tools.call("find_items", {"query": "heater", "kinds": ["class"]}))
    assert [i["id"] for i in found["items"]] == ["cpp:app::Heater", "cpp:app::RelayHeater"]
    assert len(json.loads(tools.call("find_items", {"query": "e", "limit": 2.0}))["items"]) == 2
    item = json.loads(tools.call("get_item", {"id": "cpp:app::Heater"}))
    assert {x["from"] for x in item["links"]} == {"cpp:app::RelayHeater", "cpp:app::Thermostat"}
    assert {"from": "cpp:app::Thermostat::tick(int)", "to": "cpp:app::Heater::on()", "certainty": "guessed"} in item["called_by"]


def test_calls_and_source(target):
    tools = Tools(target)
    tick = {"id": "cpp:app::Thermostat::tick(int)"}
    assert tools.call("get_calls", tick).splitlines() == [
        "6: if celsius < target", "  then",
        "    7: call heater.on() -> cpp:app::Heater::on() or cpp:app::RelayHeater::on() [guessed] (virtual method, a subclass may run instead)",
        "  else", "    9: call heater.off() -> cpp:app::Heater::off() [certain]"]
    source = tools.call("read_source", tick)
    assert "7      heater.on();" in source and "Thermostat.cpp:5 (definition)" in source


@pytest.mark.parametrize("name, given, why", [
    ("find_items", {}, "required"), ("find_items", {"query": "x", "path": "/etc"}, "path"),
    ("get_item", {"id": "cpp:Nope"}, "no item"), ("read_source", {"id": "../../etc/passwd"}, "no item"),
    ("get_calls", {"id": "cpp:app::Heater"}, "Only functions"), ("delete_view", {}, "no tool"),
    ("propose_filter", {"near": {"item": "cpp:Nope", "steps": 1}}, "no item"),
    ("propose_filter", {"folders": ["nope"]}, "no folder"), ("propose_filter", {"namespaces": ["ap"]}, "no namespace"),
    ("propose_filter", {"kinds": ["class"]}, "Choose a part"), ("propose_filter", {"kinds": ["struct"], "folders": ["src"]}, "struct"),
    ("propose_filter", {"name": {"text": "(", "pattern": True}}, "pattern"),
])
def test_tools_refuse(target, tmp_path, name, given, why):
    log = tmp_path / "proposals"
    with pytest.raises(Exception, match=why):
        Tools(target, log).call(name, given)
    assert not log.exists()


def test_every_tool_describes_itself():
    assert all(len(t["description"]) > 30 and "$ref" not in json.dumps(t) for t in TOOLS)


# ---- with the CLI off

def test_no_connections_with_the_cli_off(checkout, tmp_path):
    """Scan, serve and use everything while the system's own log of network calls runs."""
    log, env = tmp_path / "net.log", dict(os.environ)
    code, out = checkout("canopy-sample-firmware", "v1"), tmp_path / "out"
    trace = ["strace", "-f", "-qq", "-o", str(log), "-e", "trace=%network,execve"]
    canopy = COMMAND
    subprocess.run([*canopy, "cli", "--off"], check=True, env=env, capture_output=True)
    try:
        subprocess.run([*trace, *canopy, "scan", str(code), "--out", str(out)], check=True, env=env, capture_output=True)
    except FileNotFoundError:
        pytest.skip("strace isn't installed")
    scanning = log.read_text()
    assert "socket(AF_INET" not in scanning
    process = subprocess.Popen([*trace, *canopy, "open", str(out), "--port", "0"], env=env, stdout=subprocess.PIPE, text=True)
    try:
        port = int(process.stdout.readline().split("127.0.0.1:")[1].split("/")[0])
        fake = type("S", (), {"server_address": ("127.0.0.1", port)})()
        item = "cpp:app::Heater"
        assert ask(fake, "GET", "/")[0] == 200
        assert ask(fake, "GET", "/api/graph")[0] == 200
        assert ask(fake, "GET", f"/api/source?id={item}")[0] == 200
        assert ask(fake, "PUT", "/api/views", {"format": "canopy-view", "version": 1, "name": "x", "diagram": "class",
                                               "filters": {}, "known": [], "hidden": [], "layout": {}})[0] == 200
        assert say(fake, "hello")[0] == 409
        assert ask(fake, "DELETE", "/api/views?name=x")[0] == 200
    finally:
        subprocess.run(["pkill", "-TERM", "-P", str(process.pid)], check=False)
        process.wait(5)
    rows = log.read_text().splitlines()
    assert any("accept4(" in r for r in rows), "the log has to have caught the requests above"
    assert not [r for r in rows if "connect(" in r or "sendto(" in r and "AF_INET" in r]
    assert [r for r in rows if "bind(" in r and "AF_INET" in r and "127.0.0.1" not in r] == []
    assert len([r for r in rows if "execve(" in r and " = 0" in r]) == 1, "only canopy itself ran"
