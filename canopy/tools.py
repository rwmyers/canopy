"""The five tools the chat's CLI gets, and the MCP server that offers them over stdio.

MCP over stdio is one JSON-RPC message per line, so it needs no library."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from . import __version__, schema
from .server import Problem, Target

KINDS = ["class", "function", "field", "method"]
PROTOCOL = "2025-06-18"
ABOUT = """Canopy scanned a codebase into a graph and is showing it to the user as a class or sequence diagram.
These tools read that graph and can change what the diagram shows. Nothing here can change code, saved views or the graph.
The scan reads syntax only. A link or call is certain, guessed or unknown (no target found), so say so when an answer rests on a guess. A guess has a reason: virtual (another method may run instead), several (more than one thing has that name), ending (only the end of the full name matched) or generic (any type that fits may be used).
When the user asks to see, show or hide something, look up the exact ids and call propose_filter. It applies at once and the user can undo it. Then say in a sentence or two what is now shown.
Answers appear in a narrow chat box as plain text. Keep them short, without Markdown tables."""

ID = {"type": "string", "description": "An id exactly as find_items returned it"}


def tool(name, description, properties, required=(), changes=False):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False},
            "annotations": {"readOnlyHint": not changes, "openWorldHint": False}}


def filter_properties() -> dict:
    """The filters of the saved view format, with a word on what each does."""
    said = {
        "folders": "Only items in these folders or files, as paths from the project's top",
        "namespaces": "Only items in these namespaces or modules",
        "languages": "Only these languages",
        "name": "Only items whose name has this text",
        "kinds": "Only these item types",
        "visibility": "Only items this visible",
        "hide_links": "Link types to leave out. 'calls' is usually left out, as it draws many arrows",
        "hide_certainty": "Links and calls to leave out by certainty. 'unknown' is usually left out",
        "near": "Only what is within this many steps of a class, following arrows both ways. 1 shows its direct neighbors. "
                "Calls only count as steps if hide_links leaves them in",
    }
    shape = json.loads(json.dumps(schema.load("view")["$defs"]))
    properties = shape["filters"]["properties"]
    properties["near"]["properties"]["item"] = ID
    for name, words in said.items():
        properties[name]["description"] = words
    return properties


TOOLS = [
    tool("find_items", "Search the graph for classes, functions, fields and methods by name. Exact names come first. "
         "Use this to get ids for the other tools.",
         {"query": {"type": "string", "description": "Part of a name, such as Heater or Heater::on"},
          "kinds": {"type": "array", "items": {"enum": KINDS}, "description": "Only these item types"},
          "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "20 if left out"}}, ["query"]),
    tool("get_item", "Show one item: where it is, its documentation comment, its type or parameters, its members, its links in both directions, and what calls it.",
         {"id": ID}, ["id"]),
    tool("get_calls", "Show the calls a method or function makes, in source order, with the branches and loops around them.",
         {"id": ID}, ["id"]),
    tool("read_source", "Read the source lines of one item.", {"id": ID}, ["id"]),
    tool("propose_filter", "Change what the user's diagram shows. By default the filters given replace all current ones. "
         "At least one of folders, namespaces, languages, name or near is needed to choose a part of the project.",
         {**filter_properties(), "keep_current": {"type": "boolean", "description": "Add these to the user's current filters instead of replacing them"}},
         changes=True),
]


class Tools:
    def __init__(self, target: Target, proposals: Path | None = None):
        self.target = target
        self.proposals = proposals

    def call(self, name: str, given: dict) -> str:
        found = next((t for t in TOOLS if t["name"] == name), None)
        if not found:
            raise Problem(404, f"There's no tool named {name}.")
        schema.check_against(found["inputSchema"], given)
        out = getattr(self, name)(**given)
        return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, separators=(",", ":"))

    def item(self, item_id: str) -> dict:
        self.target.load()
        if item_id not in self.target.items:
            raise Problem(404, f"There's no item {item_id}. Look it up with find_items.")
        return self.target.items[item_id]

    @staticmethod
    def short(item: dict) -> dict:
        place = item["at"][-1]
        return {"id": item["id"], "kind": item.get("form") or item["kind"], "at": f"{place['file']}:{place['line']}"}

    def find_items(self, query: str, kinds: list | None = None, limit: int = 20) -> dict:
        wanted = query.strip().lower()
        ranked = []
        for item in self.target.load()["items"]:
            if kinds and item["kind"] not in kinds:
                continue
            name = item["name"].lower()
            rank = (0 if name == wanted else 1 if name.startswith(wanted) else 2 if wanted in name
                    else 3 if wanted in item["id"].lower() else None)
            if rank is not None:
                ranked.append((rank, KINDS.index(item["kind"]), len(name), item["id"], item))
        ranked.sort(key=lambda x: x[:4])
        return {"found": len(ranked), "items": [self.short(x[4]) for x in ranked[:int(limit)]]}  # 2.0 is an integer in JSON

    def get_item(self, id: str) -> dict:
        item, graph = self.item(id), self.target.load()
        out = dict(item)
        members = [self.short(i) for i in graph["items"] if i.get("declared_in") == id]
        inside = {id, *(m["id"] for m in members)}
        keep = ("kind", "from", "to", "via", "text", "certainty", "why")
        links = [{k: x[k] for k in keep if k in x} for x in graph["links"] if id in (x["from"], x["to"], x.get("via"))]
        callers = []
        for caller, body in graph["bodies"].items():
            hits = {(to, s["certainty"]) for s in calls_in(body) for to in s["to"] if to in inside}
            if hits and caller not in inside:
                callers += [{"from": caller, "to": to, "certainty": sure} for to, sure in sorted(hits)]
        return {**out, **({"members": members} if members else {}), "links": links, "called_by": callers}

    def get_calls(self, id: str) -> str:
        item = self.item(id)
        if item["kind"] not in ("function", "method"):
            raise Problem(400, f"{id} is a {item['kind']}. Only functions and methods make calls.")
        body = self.target.load()["bodies"].get(id)
        return "\n".join(outline(body)) if body else "It makes no calls, or its body isn't in the project."

    def read_source(self, id: str) -> str:
        self.item(id)
        out = []
        for place in self.target.source(id):
            out.append(f"{place['file']}:{place['line']} ({place['role']})")
            if place.get("missing"):
                out.append("This file is no longer there.")
            if place.get("changed"):
                out.append("This file has changed since the scan, so the lines may be off.")
            out += [f"{place['line'] + i}  {row}" for i, row in enumerate(place["lines"])]
            if place.get("cut"):
                out.append(f"({place['cut']} more lines)")
        return "\n".join(out)

    def propose_filter(self, keep_current: bool = False, **filters) -> str:
        graph = self.target.load()
        near = filters.get("near")
        if near and self.item(near["item"])["kind"] not in ("class", "function"):
            raise Problem(400, "near needs a class or a function, not one of its members.")
        paths = [f["path"] for f in graph["files"]]
        for folder in filters.get("folders", []):
            if not any(p == folder or p.startswith(folder + "/") for p in paths):
                raise Problem(400, f"There's no folder or file {folder}. Give the path from the project's top, without a slash at the end.")
        spaces = {i.get("namespace", "") for i in graph["items"]}
        for space in filters.get("namespaces", []):
            if not any(s == space or s.startswith(space + "::") for s in spaces):
                raise Problem(400, f"There's no namespace {space}.")
        for language in filters.get("languages", []):
            if language not in {f["language"] for f in graph["files"]}:
                raise Problem(400, f"Nothing in the graph is in {language}.")
        name = filters.get("name")
        if name:
            try:
                test = re.compile(name["text"] if name.get("pattern") else re.escape(name["text"]), re.IGNORECASE)
            except re.error as error:
                raise Problem(400, f"That pattern doesn't work: {error}") from None
            if not any(test.search(i["name"]) or test.search(i["id"]) for i in graph["items"]):
                raise Problem(400, "No item has a name like that.")
        if not keep_current and not any(filters.get(k) for k in ("folders", "namespaces", "languages", "name", "near")):
            raise Problem(400, "Choose a part of the project with folders, namespaces, languages, name or near.")
        if not filters:
            raise Problem(400, "Give at least one filter.")
        if not self.proposals:
            raise Problem(400, "No diagram is open.")
        with self.proposals.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"filters": filters, "keep_current": keep_current}) + "\n")
        return "The diagram is changed when you finish your answer. The user can undo it."


def branches(step: dict) -> list[tuple[str, list]]:
    """The labeled bodies inside a step."""
    match step["step"]:
        case "if":
            return [("then", step["then"]), *([("else", step["else"])] if "else" in step else [])]
        case "loop" | "closure":
            return [("", step["body"])]
        case "switch":
            return [(f"case {c['label']}", c["body"]) for c in step["cases"]]
        case "try":
            return [("", step["body"]), *((f"catch {c['label']}", c["body"]) for c in step["handlers"])]
    return []


def calls_in(body: list):
    for step in body:
        if step["step"] == "call":
            yield step
        for _, inner in branches(step):
            yield from calls_in(inner)


def outline(body: list, depth=0):
    pad = "  " * depth
    for step in body:
        start = f"{pad}{step['line']}: "
        if step["step"] == "call":
            to = f" -> {' or '.join(step['to'])}" if step["to"] else ""
            why = f" ({step['why']})" if "why" in step else ""
            yield f"{start}call {step['text']}{to} [{step['certainty']}]{why}"
            continue
        words = next((step[k] for k in ("condition", "text", "on") if k in step), "")
        yield f"{start}{step['step']} {words}".rstrip()
        for label, inner in branches(step):
            if label:
                yield f"{pad}  {label}"
            yield from outline(inner, depth + (2 if label else 1))


def serve(target: Path, proposals: Path | None, source=sys.stdin, out=sys.stdout) -> None:
    tools = Tools(Target(target), proposals)

    def send(**message):
        out.write(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False) + "\n")
        out.flush()

    for line in source:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            method, key, given = request["method"], request.get("id"), request.get("params") or {}
        except (ValueError, KeyError, TypeError, AttributeError):
            send(id=None, error={"code": -32700, "message": "That isn't a JSON-RPC request."})
            continue
        if key is None:
            continue  # a notification
        match method:
            case "initialize":
                send(id=key, result={"protocolVersion": given.get("protocolVersion", PROTOCOL), "capabilities": {"tools": {}},
                                     "serverInfo": {"name": "canopy", "version": __version__}, "instructions": ABOUT})
            case "ping":
                send(id=key, result={})
            case "tools/list":
                send(id=key, result={"tools": TOOLS})
            case "tools/call":
                try:
                    text, failed = tools.call(given.get("name", ""), given.get("arguments") or {}), False
                except (Problem, ValueError) as error:
                    text, failed = str(error), True
                send(id=key, result={"content": [{"type": "text", "text": text}], "isError": failed})
            case _:
                send(id=key, error={"code": -32601, "message": f"canopy doesn't know {method}."})
