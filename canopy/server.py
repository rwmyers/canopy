"""canopy open: serves the web UI and a target directory on this machine."""

from __future__ import annotations

import json
import mimetypes
import re
import socketserver
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import schema
from .chat import Chat, ChatError
from .scan import VERSION, ScanError, load_project, write

UI = Path(__file__).parent / "ui"
LOCAL = {"localhost", "127.0.0.1", "::1"}
BIGGEST_REQUEST = 20_000_000
MOST_LINES = 400


class Problem(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status


class Target:
    """The files in a target directory."""

    def __init__(self, folder: Path):
        self.folder = folder.resolve()
        self.project = load_project(self.folder)
        if not self.project or not (self.folder / "graph.json").exists():
            raise ScanError(f"{folder} holds no scan yet. Run: canopy scan <folder> --out {folder}")
        self.stamp = None
        self.graph = {}
        self.items = {}
        self.load()

    def load(self) -> dict:
        """The graph, read again if a scan has replaced it."""
        path = self.folder / "graph.json"
        stamp = path.stat().st_mtime_ns
        if stamp != self.stamp:
            graph = json.loads(path.read_text(encoding="utf-8"))
            if graph.get("format") == "canopy-graph":
                raise ScanError(f"{path} can't be read: it's from an older canopy. Scan the code again to open it")
            if graph.get("format") != "venation":
                raise ScanError(f"{path} isn't a canopy graph.")
            # A newer version still goes to the web UI, which says to update
            if graph.get("version") == VERSION:
                self.items = {i["id"]: i for i in graph["items"]}
            self.graph, self.stamp = graph, stamp
        return self.graph

    def source(self, item_id: str) -> list[dict]:
        """The lines of one item, from the scanned folder only."""
        self.load()
        if item_id not in self.items:
            raise Problem(HTTPStatus.NOT_FOUND, f"There's no item {item_id} in the graph.")
        root = Path(self.project["folder"]).resolve()
        out = []
        for place in self.items[item_id]["at"]:
            path = (root / place["file"]).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                out.append({**place, "missing": True, "lines": []})
                continue
            end = place.get("end", place["line"])
            last = min(end, place["line"] + MOST_LINES - 1)
            # Split only where tree-sitter counts a new line. splitlines() also does at a form feed, for one
            rows = path.read_bytes().decode("utf-8", "replace").removesuffix("\n").split("\n")[place["line"] - 1:last]
            out.append({**place, "lines": [row.removesuffix("\r") for row in rows], "cut": end - last,
                        "changed": path.stat().st_mtime_ns > self.stamp})
        return out

    # ---- saved views

    def view_files(self) -> dict[str, Path]:
        """View name -> file. Files that can't be read are left out here and reported by views()."""
        found = {}
        for path in sorted((self.folder / "views").glob("*.json")):
            try:
                found.setdefault(json.loads(path.read_text(encoding="utf-8"))["name"], path)
            except (ValueError, KeyError, TypeError):
                pass
        return found

    def views(self) -> list[dict]:
        out = []
        for path in sorted((self.folder / "views").glob("*.json")):
            try:
                view = json.loads(path.read_text(encoding="utf-8"))
                schema.check("view", view)
                out.append({"file": path.name, "view": view})
            except ValueError as error:
                out.append({"file": path.name, "error": str(error)})
        return out

    def save_view(self, view: dict) -> None:
        try:
            schema.check("view", view)
        except schema.SchemaError as error:
            raise Problem(HTTPStatus.BAD_REQUEST, str(error)) from None
        folder = self.folder / "views"
        folder.mkdir(exist_ok=True)
        path = self.view_files().get(view["name"])
        if not path:
            slug = re.sub(r"[^a-z0-9]+", "-", view["name"].lower()).strip("-")[:60] or "view"
            path, count = folder / f"{slug}.json", 1
            while path.exists():
                count += 1
                path = folder / f"{slug}-{count}.json"
        write(path, json.dumps(view, indent=2, ensure_ascii=False) + "\n")

    def delete_view(self, name: str) -> None:
        path = self.view_files().get(name)
        if not path:
            raise Problem(HTTPStatus.NOT_FOUND, f"There's no view named {name}.")
        path.unlink()


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def send(self, status, kind: str, body: bytes):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        # The page can load from and talk to this server, and nothing else. It may run WebAssembly,
        # which is how it gets venation's rules, but no JavaScript made from text
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         "worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, value, status=HTTPStatus.OK):
        self.send(status, "application/json; charset=utf-8", json.dumps(value, ensure_ascii=False).encode())

    def handle_request(self):
        try:
            self.guard()
            url = urlsplit(self.path)
            self.route(self.command, unquote(url.path), parse_qs(url.query))
        except Problem as error:
            self.close_connection = True  # the request body may be unread
            self.send_json({"error": str(error)}, error.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:  # noqa: BLE001 - one bad request mustn't stop the server
            print(f"canopy: {self.command} {self.path}: {error!r}", file=sys.stderr)
            self.close_connection = True
            self.send_json({"error": f"canopy failed: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    do_GET = do_HEAD = do_PUT = do_POST = do_DELETE = handle_request

    def guard(self):
        """Other web pages open in the browser mustn't reach this server."""
        host = self.headers.get("Host", "")
        name = (urlsplit(f"//{host}").hostname or "").lower()
        if name not in LOCAL | {self.server.host}:
            raise Problem(HTTPStatus.FORBIDDEN, f"canopy doesn't answer for the address {host}.")
        origin = self.headers.get("Origin")
        if self.command not in ("GET", "HEAD") and (not origin or urlsplit(origin).netloc != host):
            raise Problem(HTTPStatus.FORBIDDEN, "Only canopy's own page can change things.")

    def body(self) -> dict:
        size = int(self.headers.get("Content-Length") or 0)
        if size > BIGGEST_REQUEST:
            raise Problem(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "That's too large.")
        try:
            value = json.loads(self.rfile.read(size))
        except ValueError:
            raise Problem(HTTPStatus.BAD_REQUEST, "That isn't JSON.") from None
        if not isinstance(value, dict):
            raise Problem(HTTPStatus.BAD_REQUEST, "Expected a JSON object.")
        return value

    def route(self, method: str, path: str, query: dict):
        target = self.server.target
        match method, path:
            case ("GET", "/api/graph"):
                self.send_json({"reads": VERSION, "folder": target.project["folder"], "graph": target.load()})
            case ("GET", "/api/source"):
                self.send_json({"places": target.source(query.get("id", [""])[0])})
            case ("GET", "/api/views"):
                self.send_json({"views": target.views()})
            case ("PUT", "/api/views"):
                target.save_view(self.body())
                self.send_json({"views": target.views()})
            case ("DELETE", "/api/views"):
                target.delete_view(query.get("name", [""])[0])
                self.send_json({"views": target.views()})
            case ("GET", "/api/chat"):
                self.send_json(self.server.chat_state())
            case ("POST", "/api/chat"):
                asked = self.body()
                message = asked.get("message")
                if not isinstance(message, str) or not message.strip():
                    raise Problem(HTTPStatus.BAD_REQUEST, "There's no message.")
                state = self.server.chat_state()
                if not state["on"]:
                    raise Problem(HTTPStatus.CONFLICT, state.get("problem") or "Chat is off. `canopy cli --on` turns it on.")
                try:
                    self.send_json(self.server.chat.ask(message, asked.get("talk")))
                except ChatError as error:
                    raise Problem(HTTPStatus.CONFLICT, str(error)) from None
            case ("DELETE", "/api/chat"):
                self.server.chat.stop()
                self.send_json({})
            case ("GET" | "HEAD", _) if not path.startswith("/api/"):
                self.page(path)
            case _:
                raise Problem(HTTPStatus.NOT_FOUND, "There's nothing here.")

    def page(self, path: str):
        file = (UI / (path.lstrip("/") or "index.html")).resolve()
        if not file.is_relative_to(UI.resolve()) or not file.is_file():
            raise Problem(HTTPStatus.NOT_FOUND, "There's nothing here.")
        kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        self.send(HTTPStatus.OK, kind + ("; charset=utf-8" if kind.startswith("text/") else ""), file.read_bytes())


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, target: Target, host: str = "127.0.0.1", port: int = 0):
        self.target = target
        self.host = host.lower()
        if ":" in host:
            import socket
            self.address_family = socket.AF_INET6
        self.chat = Chat(target.folder)  # first, because a port that's taken closes the server again
        super().__init__((host, port), Handler)

    def server_bind(self):
        # HTTPServer would look up this machine's name here, which can ask a DNS server
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), ConnectionError):  # a browser that hung up is no problem
            super().handle_error(request, client_address)

    def chat_state(self) -> dict:
        if self.host not in LOCAL:
            return {"on": False, "problem": "Chat only works while canopy listens on this machine alone."}
        return self.chat.state()

    def server_close(self):
        super().server_close()
        self.chat.close()

    @property
    def address(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.server_address[1]}/"
