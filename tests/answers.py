"""Writes a graph in the text form of the hand-written answer files.

It covers everything in the graph except the commit and the `end` lines, which
test_scan.py checks on their own. So equal text means an equal graph.
The order of classes, functions, links and bodies doesn't matter. Everything inside them does.
"""


def places(item):
    return " @ " + ", ".join(f"{p['file']}:{p['line']} {p['role']}" for p in item["at"])


def kind(value):
    return value["text"] + (f" -> {value['item']}" if "item" in value else "")


def flags(item, *names):
    return "".join(f" {n}" for n in names if item.get(n))


def member(item):
    start = item["owner"]
    return item["id"].removeprefix(start) if item["id"].startswith(start) else item["id"]


def signature(item):
    params = ", ".join((f"{p['name']}: " if "name" in p else "") + kind(p["type"]) for p in item["params"])
    return f"({params})" + (f" returns {kind(item['returns'])}" if "returns" in item else "")


def item_line(item):
    match item["kind"]:
        case "class":
            return (f"class {item['id']} form={item['form']}" + (f" {item['visibility']}" if "visibility" in item else "")
                    + (f" in {item['owner']}" if "owner" in item else "")
                    + (f" ns={item['namespace']}" if "namespace" in item else "") + places(item))
        case "field":
            return (f"  field {member(item)} {item['visibility']}"
                    + (f" : {kind(item['type'])}" if "type" in item else "") + places(item))
        case "method":
            return (f"  method {member(item)} {item['visibility']}{flags(item, 'virtual', 'abstract', 'static')} "
                    + signature(item) + places(item))
        case "function":
            return (f"function {item['id']}" + (f" {item['visibility']}" if "visibility" in item else "")
                    + (f" ns={item['namespace']}" if "namespace" in item else "") + f" {signature(item)}" + places(item))


def link_line(link):
    to = link["to"] or f'? "{link["text"]}"'
    via = f" via {link['via'].removeprefix(link['from'])}" if "via" in link else ""
    return f"link {link['kind']} {link['from']} -> {to}{via} {link['certainty']}" + why(link)


def why(entry):
    return f" ({entry['why']})" if "why" in entry else ""


def steps(body, depth):
    pad = "  " * depth
    for s in body:
        start = f"{pad}{s['line']} "
        match s["step"]:
            case "call":
                yield start + f"call {s['text']} => {s['certainty']}" + (" " + " | ".join(s["to"]) if s["to"] else "") + why(s)
            case "if":
                yield start + f"if {s['condition']}"
                yield f"{pad}  then"
                yield from steps(s["then"], depth + 2)
                if "else" in s:
                    yield f"{pad}  else"
                    yield from steps(s["else"], depth + 2)
            case "loop" | "closure":
                yield start + f"{s['step']} {s['text']}"
                yield from steps(s["body"], depth + 1)
            case "switch":
                yield start + f"switch {s['on']}"
                for case in s["cases"]:
                    yield f"{pad}  case {case['label']}"
                    yield from steps(case["body"], depth + 2)
            case "try":
                yield start + "try"
                yield from steps(s["body"], depth + 1)
                for case in s["handlers"]:
                    yield f"{pad}  handler {case['label']}"
                    yield from steps(case["body"], depth + 2)
            case "return":
                yield start + "return" + (f" {s['text']}" if "text" in s else "")


def blocks(graph) -> list[str]:
    out = [f"project {graph['project']}"]
    out += [f"file {x['path']} {x['language']} errors={x['parse_errors']}" for x in graph["files"]]
    for item in graph["items"]:
        if item["kind"] in ("class", "function"):
            out.append(item_line(item))
        else:
            assert out[-1].startswith(f"class {item['owner']} "), "a member has to follow its class"
            out[-1] += "\n" + item_line(item)
    out += [link_line(x) for x in graph["links"]]
    out += ["\n".join([f"body {name}", *steps(body, 1)]) for name, body in graph["bodies"].items()]
    return sorted(out)


def answer_blocks(text: str) -> list[str]:
    """The same blocks, read from an answer file."""
    out = []
    for row in text.splitlines():
        if row.startswith(" "):
            out[-1] += "\n" + row
        elif row:
            out.append(row)
    return sorted(out)
