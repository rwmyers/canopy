"""Small helpers for walking tree-sitter trees, shared by the language files."""

import re

LONGEST = 160


def text(node) -> str:
    return node.text.decode("utf-8", "replace")


def squeeze(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def line(node) -> int:
    return node.start_point[0] + 1


def last_line(node) -> int:
    # A node that ends in a line break stops at the start of the next line
    row, column = node.end_point
    return row + (1 if column else 0)


def named(node) -> list:
    return [c for c in node.named_children if not c.is_extra]


def child(node, *kinds):
    return next((c for c in node.children if c.type in kinds), None)


def walk(node):
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def count_errors(root) -> int:
    if not root.has_error:
        return 0
    return sum(1 for n in walk(root) if n.type == "ERROR" or n.is_missing)


def short(node, closures: tuple[str, ...] = (), blocks: tuple[str, ...] = ()) -> str:
    """The source of an expression on one line, with the bodies of closures left out."""
    start, source = node.start_byte, node.text
    out, at = b"", 0
    if closures:
        stack = [node]
        cuts = []
        while stack:
            here = stack.pop()
            if here.type in closures and here is not node:
                body = here.child_by_field_name("body")
                if body and body.type in blocks:
                    cuts.append((body.start_byte - start, body.end_byte - start))
                    continue
            stack.extend(here.children)
        for a, b in sorted(cuts):
            out += source[at:a] + "{…}".encode()
            at = b
    value = squeeze((out + source[at:]).decode("utf-8", "replace"))
    return value if len(value) <= LONGEST else value[:LONGEST - 1] + "…"


def until(node, stop) -> str:
    """The source from the start of a node to the start of another one inside it."""
    value = squeeze(node.text[:stop.start_byte - node.start_byte].decode("utf-8", "replace"))
    return value if len(value) <= LONGEST else value[:LONGEST - 1] + "…"
