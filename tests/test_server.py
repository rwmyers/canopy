"""The local server: what it serves, and what it refuses."""

import http.client
import json
import socket
import threading

import pytest

from canopy import cli
from canopy.scan import ScanError, scan
from canopy.server import Server, Target

VIEW = {"format": "canopy-view", "version": 1, "name": "Heating overview", "diagram": "class",
        "filters": {}, "known": [], "hidden": [], "layout": {}}


@pytest.fixture
def server(checkout, tmp_path):
    scan(checkout("canopy-sample-firmware", "v1"), tmp_path / "out")
    made = Server(Target(tmp_path / "out"))
    threading.Thread(target=made.serve_forever, args=(0.02,), daemon=True).start()
    yield made
    made.shutdown()
    made.server_close()


def ask(server, method, path, body=None, **headers):
    port = server.server_address[1]
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    if method not in ("GET", "HEAD"):
        headers.setdefault("Origin", f"http://127.0.0.1:{port}")
    link.request(method, path, json.dumps(body) if body is not None else None, headers)
    answer = link.getresponse()
    data = answer.read()
    return answer.status, json.loads(data) if "json" in answer.headers["Content-Type"] else data, answer.headers


def test_serves_the_page_and_the_graph(server):
    status, page, headers = ask(server, "GET", "/")
    assert status == 200 and b"<div id=\"root\">" in page
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    status, answer, _ = ask(server, "GET", "/api/graph")
    assert status == 200 and answer["graph"]["project"] == "canopy-sample-firmware"


def test_listens_on_this_machine_only(server):
    assert server.server_address[0] == "127.0.0.1"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))  # sends nothing, only finds this machine's own address
        outside = probe.getsockname()[0]
    if not outside.startswith("127."):
        with pytest.raises(OSError):
            socket.create_connection((outside, server.server_address[1]), timeout=2)


def test_refuses_other_pages(server):
    assert ask(server, "GET", "/api/graph", Host="evil.example")[0] == 403
    assert ask(server, "GET", "/api/graph", Host="localhost:9000")[0] == 200  # an SSH tunnel
    assert ask(server, "PUT", "/api/views", VIEW, Origin="http://evil.example")[0] == 403
    assert ask(server, "GET", "/api/views")[1] == {"views": []}


def test_source_comes_from_the_scanned_folder_only(server, tmp_path):
    status, answer, _ = ask(server, "GET", "/api/source?id=cpp%3Aapp%3A%3AHeater%3A%3Aoff()")
    assert status == 200
    assert [p["lines"] for p in answer["places"]] == [["  void off();"], ["void Heater::off() {", "  active = false;", "}"]]
    assert ask(server, "GET", "/api/source?id=nothing")[0] == 404
    secret = tmp_path / "secret.txt"
    secret.write_text("secret")
    server.target.items["cpp:trap"] = {"at": [{"file": f"../../../../..{secret}", "line": 1}]}
    assert ask(server, "GET", "/api/source?id=cpp%3Atrap")[1]["places"][0]["missing"] is True


def test_source_lines_are_the_ones_the_scan_counted(tmp_path):
    (tmp_path / "code").mkdir()
    (tmp_path / "code/a.cpp").write_bytes("// \f \x85 \u2028 \r x\r\nstruct A {\r\n  int b;\r\n};".encode())
    scan(tmp_path / "code", tmp_path / "out")
    made = Server(Target(tmp_path / "out"))
    threading.Thread(target=made.serve_forever, args=(0.02,), daemon=True).start()
    try:
        assert ask(made, "GET", "/api/source?id=cpp:A")[1]["places"][0]["lines"] == ["struct A {", "  int b;", "};"]
    finally:
        made.shutdown()
        made.server_close()


@pytest.mark.parametrize("path", ["/../server.py", "/..%2fserver.py", "/%2e%2e/scan.py", "//etc/passwd", "/api/nothing"])
def test_nothing_else_is_served(server, path):
    assert ask(server, "GET", path)[0] == 404


def test_views_are_saved_replaced_and_deleted(server):
    views = server.target.folder / "views"
    assert ask(server, "PUT", "/api/views", VIEW)[0] == 200
    assert json.loads((views / "heating-overview.json").read_text()) == VIEW
    ask(server, "PUT", "/api/views", {**VIEW, "hidden": ["cpp:a"]})
    ask(server, "PUT", "/api/views", {**VIEW, "name": "heating, overview"})
    ask(server, "PUT", "/api/views", {**VIEW, "name": "../../escape"})
    assert sorted(p.name for p in views.iterdir()) == ["escape.json", "heating-overview-2.json", "heating-overview.json"]
    assert ask(server, "PUT", "/api/views", {**VIEW, "version": 9})[0] == 400
    assert ask(server, "DELETE", "/api/views?name=../../escape")[0] == 200
    assert ask(server, "DELETE", "/api/views?name=nothing")[0] == 404
    (views / "broken.json").write_text("{")
    found = {v["file"]: "error" in v for v in ask(server, "GET", "/api/views")[1]["views"]}
    assert found == {"broken.json": True, "heating-overview-2.json": False, "heating-overview.json": False}


def test_needs_a_scan_first(tmp_path):
    with pytest.raises(ScanError, match="holds no scan yet"):
        Target(tmp_path)


def test_says_so_when_the_port_is_taken(server, capsys):
    port = str(server.server_address[1])
    assert cli.main(["open", str(server.target.folder), "--port", port]) == 1
    assert f"can't listen on 127.0.0.1:{port}: Address already in use" in capsys.readouterr().err


def test_an_older_graph_asks_for_a_new_scan_and_keeps_its_views(checkout, tmp_path):
    out = tmp_path / "out"
    scan(checkout("canopy-sample-firmware", "v1"), out)
    newest = (out / "graph.json").read_bytes()
    view = out / "views" / "heating-overview.json"
    view.write_text(json.dumps(VIEW))
    (out / "graph.json").write_text(newest.decode().replace('"format": "venation"', '"format": "canopy-graph"'))
    with pytest.raises(ScanError, match="older canopy. Scan the code again"):
        Target(out)
    scan(None, out)
    assert (out / "graph.json").read_bytes() == newest and view.read_text() == json.dumps(VIEW)
    Target(out)
