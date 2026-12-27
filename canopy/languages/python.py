"""Python.

The full name of an item starts with its file, as in `notes/store.py::Store::load`.
Python code often leaves types out. Where nothing in the syntax says what a value
is, this file says so too, and calls on it stay unknown.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from tree_sitter_language_pack import get_parser

from .. import facts as f
from ..resolve import Resolver
from ..syntax import child, count_errors, last_line, line, named, short, squeeze, text, until, walk

THROUGH = {"Optional", "Annotated", "Final", "ClassVar", "Required", "NotRequired", "ReadOnly"}
HOLDS = {"list", "set", "frozenset", "deque", "List", "Set", "FrozenSet", "Deque", "Iterable", "Iterator",
         "Sequence", "MutableSequence", "Collection", "Generator", "AsyncIterable", "AsyncIterator",
         "AsyncGenerator", "AbstractSet", "MutableSet", "KeysView", "ValuesView"}
MAPS = {"dict", "Dict", "Mapping", "MutableMapping", "defaultdict", "DefaultDict", "OrderedDict"}
COMPREHENSIONS = {"list_comprehension", "set_comprehension", "dictionary_comprehension", "generator_expression"}
INNER = {"function_definition", "class_definition", "lambda"}
ON_CLASS = {"__new__", "__init_subclass__", "__class_getitem__"}   # get the class without a decorator
NESTED = {"if_statement", "elif_clause", "else_clause", "try_statement", "except_clause", "finally_clause",
          "with_statement", "block"}                               # may hold declarations


def dotted(node) -> str | None:
    """a.b.c as "a::b::c", or None if it's anything but names and dots."""
    if node.type == "identifier":
        return text(node)
    if node.type == "dotted_name":
        return "::".join(text(c) for c in named(node))
    if node.type == "attribute":
        start = dotted(node.child_by_field_name("object"))
        return start and f"{start}::{text(node.child_by_field_name('attribute'))}"
    return None


def visibility(name: str) -> str:
    return "private" if name.startswith("_") and not name.endswith("__") else "public"


def header(node) -> str:
    """The first line of a statement that holds a block, without its colon."""
    return until(node, next(c for c in node.children if c.type == ":"))


def takes_object(params: list[f.Param], scope: Scope, marks: set[str]) -> bool:
    """Whether the first parameter is the object or class the method is called on."""
    return bool(scope.owner and params and "staticmethod" not in marks and not params[0].name.startswith("*"))


def on_super(func) -> str | None:
    """The name of the method in super().name(...)"""
    if func.type == "attribute":
        of = func.child_by_field_name("object")
        if of.type == "call" and text(of.child_by_field_name("function")) == "super":
            return text(func.child_by_field_name("attribute"))
    return None


def targets(node):
    """The parts of what's left of a `=`, taken out of tuples and lists."""
    if node.type in ("pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern", "as_pattern_target",
                     "tuple", "list", "expression_list", "parenthesized_expression"):
        for item in named(node):
            yield from targets(item)
    else:
        yield node


def captured(node):
    """The names a `case` pattern gives to what it matches."""
    for item in walk(node):
        parent = item.parent
        if item.type == "identifier" and (
                parent.type in ("splat_pattern", "as_pattern")
                or parent.type == "dotted_name" and len(named(parent)) == 1 and parent.parent.type != "class_pattern"):
            yield text(item)


def own(node):
    """The nodes that belong to a function or class itself, without functions and classes inside it."""
    stack = list(reversed(node.children))
    while stack:
        item = stack.pop()
        yield item
        if item.type not in INNER:
            stack.extend(reversed(item.children))


def assigned(body) -> tuple[Counter, dict]:
    """How often a function gives each local name a value, and the annotations of those names."""
    counts, annotations, elsewhere = Counter(), {}, set()

    def add(node):
        counts.update(text(t) for t in targets(node) if t.type == "identifier")

    for node in own(body):
        get = node.child_by_field_name
        match node.type:
            case "assignment":
                add(get("left"))
                if get("type") and get("left").type == "identifier":
                    annotations[text(get("left"))] = get("type")
            case "augmented_assignment" | "for_statement":
                add(get("left"))
            case "named_expression" | "function_definition":
                counts[text(get("name"))] += 1
            case "as_pattern_target":
                add(node)
            case "case_pattern" if node.parent.type == "case_clause":
                counts.update({name: 2 for name in captured(node)})
            case "global_statement" | "nonlocal_statement":
                elsewhere |= {text(c) for c in named(node)}
        if node.type == "function_definition":
            # `nonlocal` lets an inner function change a name of this one
            for item in own(get("body")):
                if item.type == "nonlocal_statement":
                    counts.update({text(c): 2 for c in named(item)})
    for name in elsewhere:
        counts.pop(name, None)
    return counts, annotations


@dataclass(frozen=True)
class Scope:
    places: tuple[str, ...]                   # where a name is looked up, innermost first
    names: str                                # the full name everything declared here starts with
    owner: f.TypeDecl | None = None           # set only right inside a class
    around: f.TypeDecl | None = None          # the class a method's body is in
    bases: tuple[f.Type, ...] = ()            # of that class, for super()
    me: str = ""                              # what this method calls its object, usually self
    on_class: bool = False                    # `me` is the class itself, as in a classmethod
    locals: frozenset[str] = frozenset()
    several: frozenset[str] = frozenset()     # locals that get more than one value
    typed: tuple[tuple[str, f.Type], ...] = ()  # locals with an annotation

    def ref(self, name: str) -> f.Ref:
        return f.Ref(name.replace("::", "."), tuple(f"{p}::{name}" for p in self.places))

    def local(self, names) -> Scope:
        names = frozenset(names)
        return replace(self, locals=self.locals | names, several=self.several - names,
                       typed=tuple(t for t in self.typed if t[0] not in names),
                       me="" if self.me in names else self.me)


class Function(f.FuncDecl):
    """A method that knows it's overridden only after every file has been read."""
    language: Python | None = None
    protocol = False                          # any class with the same methods fits a Protocol

    @property
    def virtual(self) -> bool:
        return self.language is not None and (
            self.abstract or self.protocol or self in self.language.overridden())

    @virtual.setter
    def virtual(self, value):
        pass


class Names:
    """What the project declares, looked up the way the resolver does it."""
    follow = Resolver.follow

    def __init__(self):
        self.types: dict[str, list[f.TypeDecl]] = defaultdict(list)
        self.name_aliases: dict[str, f.Ref] = {}
        self.globs: dict[str, list[f.Ref]] = defaultdict(list)

    def classes(self, kind: f.Type) -> list[f.TypeDecl]:
        for candidate in kind.ref.candidates if kind.ref else ():
            found = self.follow(candidate, (self.types,))
            if found:
                return found
        return []


class Reader:
    """Reads one file."""

    def __init__(self, language: Python, path: str):
        self.language = language
        self.path = path
        self.out = f.FileFacts()
        self.variables: set[str] = set()      # names the module itself gives a value

    # ---- types

    def type_(self, node, scope: Scope) -> f.Type:
        """The type an annotation stands for."""
        if node.type == "type" and named(node):
            return self.type_(named(node)[0], scope)
        shown = squeeze(text(node))
        if node.type == "string":
            inside = "".join(text(c) for c in node.children if c.type == "string_content")
            root = self.language.parser.parse(inside.encode()).root_node
            while root.type in ("module", "expression_statement") and len(named(root)) == 1:
                root = named(root)[0]
            return replace(self.type_(root, scope), text=squeeze(inside)) if root.type != "module" else f.Type(shown)
        if node.type == "union_type" or node.type == "binary_operator" and child(node, "|"):
            return self.union(shown, [self.type_(c, scope) for c in named(node)])
        if node.type in ("subscript", "generic_type"):
            base, *rest = named(node)
            if node.type == "generic_type":
                rest = named(rest[0]) if rest else []
            return self.generic(shown, base, [self.type_(c, scope) for c in rest], scope)
        name = dotted(node)
        if name is None:
            return f.Type(shown, parts=tuple(self.type_(c, scope) for c in named(node)) if node.type == "list" else ())
        if name.rpartition("::")[2] == "Self":
            return f.Type(shown, is_self=True)
        return f.Type(shown, ref=scope.ref(name))

    def generic(self, shown: str, base, inside: list[f.Type], scope: Scope) -> f.Type:
        name = dotted(base) or ""
        last, parts = name.rpartition("::")[2], tuple(inside)
        if last == "Literal" or not inside:
            return f.Type(shown)
        if last == "Union":
            return self.union(shown, inside)
        if last in THROUGH:
            return f.Type(shown, parts=parts[:1], through=inside[0])
        if last in HOLDS or last in ("tuple", "Tuple") and len(inside) == 2 and inside[1].text == "...":
            return f.Type(shown, parts=parts, element=inside[0])
        if last in MAPS and len(inside) == 2:
            # Looping over a dict gives its keys. Its values are one step further, behind .values()
            return f.Type(shown, parts=parts, element=f.Type("", element=inside[1]))
        return f.Type(shown, ref=scope.ref(name) if name else None, parts=parts)

    @staticmethod
    def union(shown: str, inside: list[f.Type]) -> f.Type:
        inside = [t for t in inside if t.text != "None"]
        if len(inside) == 1:
            return f.Type(shown, parts=(inside[0],), through=inside[0])
        return f.Type(shown, parts=tuple(inside), through=f.Type(shown, bounds=tuple(inside)))

    def made(self, value, scope: Scope) -> f.Type | None:
        """The type of `Name(...)`, where only the capital letter says that it's a class."""
        if value is None or value.type != "call":
            return None
        name = dotted(value.child_by_field_name("function"))
        if not name or not name.rpartition("::")[2].lstrip("_")[:1].isupper() \
                or name.partition("::")[0] in scope.locals | {scope.me}:
            return None
        return f.Type(name.replace("::", "."), ref=scope.ref(name))

    # ---- declarations

    def module(self, root):
        counts, _ = assigned(root)
        for node in walk(root):
            if node.type == "global_statement":          # a function changes it too
                counts.update({text(c): 2 for c in named(node)})
        self.variables = set(counts)
        scope = Scope((self.path,), self.path)
        for node in own(root):
            if node.type == "assignment" and node.child_by_field_name("left").type == "identifier":
                self.variable(node, scope, counts)
        self.declarations(root, scope)
        # Last, because a package's own names come before the files in it
        for name, target in self.language.above(self.path):
            self.out.name_aliases.setdefault(name, f.Ref(name, (target,)))

    def variable(self, node, scope: Scope, counts: Counter):
        name, value = text(node.child_by_field_name("left")), node.child_by_field_name("right")
        kind = node.child_by_field_name("type")
        full = f"{scope.names}::{name}"
        if kind is not None and text(kind).rpartition(".")[2] != "TypeAlias":
            self.out.variables[full] = self.type_(kind, scope)
        elif counts[name] == 1 and value is not None:
            made = self.made(value, scope)
            if made:
                self.out.variables[full] = made
            elif dotted(value):                          # Alias = SomeClass
                self.variables.discard(name)
                self.out.name_aliases.setdefault(full, scope.ref(dotted(value)))
            elif value.type == "subscript" or child(value, "|"):   # Alias = A | B
                self.out.type_aliases[full] = self.type_(value, scope)

    def declarations(self, node, scope: Scope):
        """Everything declared in a module or class, also behind an `if` or `try`."""
        for item in named(node):
            if item.type == "decorated_definition":
                marks = {(dotted(named(d)[0].child_by_field_name("function") if named(d)[0].type == "call"
                                 else named(d)[0]) or "").rpartition("::")[2]
                         for d in named(item) if d.type == "decorator"}
                item = item.child_by_field_name("definition")
            else:
                marks = set()
            if item.type == "class_definition":
                self.class_(item, scope)
            elif item.type == "function_definition":
                self.function(item, scope, marks)
            elif item.type in ("import_statement", "import_from_statement"):
                self.import_(item, scope)
            elif item.type == "type_alias_statement":
                self.type_alias(item, scope)
            elif item.type in NESTED:
                self.declarations(item, scope)

    def type_alias(self, node, scope: Scope):
        name = text(node.child_by_field_name("left")).partition("[")[0]
        self.out.type_aliases[f"{scope.names}::{name}"] = self.type_(node.child_by_field_name("right"), scope)

    def import_(self, node, scope: Scope):
        def alias(name, *candidates):
            found = tuple(c for c in candidates if c)
            if found:
                self.out.name_aliases.setdefault(f"{scope.names}::{name}", f.Ref(name, found))

        find = self.language.module
        if node.type == "import_statement":
            for item in node.children_by_field_name("name"):
                if item.type == "aliased_import":
                    alias(text(item.child_by_field_name("alias")),
                          find(self.path, text(item.child_by_field_name("name"))))
                else:                                    # `import a.b` gives the name a
                    first = text(item).partition(".")[0]
                    alias(first, find(self.path, first))
            return
        source = text(node.child_by_field_name("module_name")).replace(" ", "")
        start = find(self.path, source)
        if child(node, "wildcard_import"):
            if start:
                self.out.globs.append((scope.names, f.Ref(source, (start,))))
            return
        for item in node.children_by_field_name("name"):
            name = item.child_by_field_name("name") if item.type == "aliased_import" else item
            shown = item.child_by_field_name("alias") if item.type == "aliased_import" else item
            inside = source + ("" if source.endswith(".") else ".") + text(name)
            alias(text(shown), start and f"{start}::{text(name)}", find(self.path, inside))

    def class_(self, node, scope: Scope):
        name, body = text(node.child_by_field_name("name")), node.child_by_field_name("body")
        full = f"{scope.names}::{name}"
        decl = f.TypeDecl(full, name, "class", line(node), namespace="" if scope.owner else scope.names,
                          owner=scope.owner, visibility=visibility(name), end=last_line(node))
        self.out.types.append(decl)
        bases = []
        for item in named(node.child_by_field_name("superclasses")) if node.child_by_field_name("superclasses") else ():
            if item.type not in ("keyword_argument", "list_splat", "dictionary_splat") and text(item) != "object":
                bases.append(self.type_(item, scope))
                self.out.heritage.append(f.Heritage(decl, bases[-1], "inherits"))
        # Methods don't see names of their class, but annotations and values right inside it do
        outer = scope.places[1:] if scope.owner else scope.places
        inside = replace(scope, places=(full, *outer), names=full, owner=decl, around=decl, bases=tuple(bases), me="",
                         locals=scope.locals - {name})
        self.fields(decl, body, inside)
        self.declarations(body, inside)

    def fields(self, decl: f.TypeDecl, body, scope: Scope):
        """Names given a value in the class itself, then those its methods first set on self."""
        found: dict[str, list] = {}                      # name -> [node, annotation, [(value, scope)]]

        def add(target, name, kind, value, where):
            if name.startswith("__") and name.endswith("__"):
                return
            entry = found.setdefault(name, [target, None, []])
            if kind is not None and entry[1] is None:
                entry[1] = self.type_(kind, where)
            if kind is None:
                entry[2].append((value, where))

        def assignments(top, where, wanted):
            for node in own(top):
                get = node.child_by_field_name
                if node.type == "assignment":
                    value = get("right")
                    while value is not None and value.type == "assignment":   # a = b = value
                        value = value.child_by_field_name("right")
                    several = targets(get("left"))
                    for target in several:
                        name = wanted(target)
                        if name:
                            add(target, name, get("type"), value if target == get("left") else node, where)
                elif node.type in ("for_statement", "as_pattern_target"):
                    for target in targets(get("left") if node.type == "for_statement" else node):
                        name = wanted(target)
                        if name:
                            add(target, name, None, node, where)

        assignments(body, scope, lambda t: text(t) if t.type == "identifier" else None)
        methods = []
        for node in own(body):
            if node.type == "function_definition":
                marks = {text(c).lstrip("@") for c in node.parent.children if c.type == "decorator"}
                inner = self.inside(node, scope, marks)
                if inner.me and not inner.on_class:
                    methods.append((text(node.child_by_field_name("name")) != "__init__", len(methods), node, inner))
        for _, _, node, inner in sorted(methods, key=lambda m: m[:2]):
            def on_self(target, me=inner.me):
                if target.type == "attribute" and text(target.child_by_field_name("object")) == me:
                    return text(target.child_by_field_name("attribute"))
                return None

            assignments(node.child_by_field_name("body"), inner, on_self)
        for name, (target, kind, values) in sorted(found.items(), key=lambda x: x[1][0].start_byte):
            if kind is None:
                kinds = [self.known(v, w) for v, w in values if v is None or v.type != "none"]
                kind = kinds[0] if kinds and all(k and k.text == kinds[0].text for k in kinds) else None
            statement = target
            while statement.parent.type in ("assignment", "pattern_list", "tuple_pattern", "list_pattern"):
                statement = statement.parent
            self.out.fields.append(f.FieldDecl(decl, name, line(target), visibility(name), kind, last_line(statement)))

    def known(self, value, scope: Scope) -> f.Type | None:
        """The type of a value, if it's an annotated name or creates an object."""
        if value is not None and value.type == "identifier":
            return dict(scope.typed).get(text(value))
        return self.made(value, scope)

    def params(self, node, scope: Scope) -> list[f.Param]:
        out = []
        for item in named(node) if node is not None else ():
            if item.type in ("keyword_separator", "positional_separator"):
                continue
            name = item.child_by_field_name("name") or item
            if item.type == "typed_parameter":
                name = named(item)[0]
            kind = item.child_by_field_name("type")
            out.append(f.Param(squeeze(text(name)), self.type_(kind, scope) if kind else None))
        return out

    def inside(self, node, scope: Scope, marks: set[str]) -> Scope:
        """The scope of a function's body."""
        name = text(node.child_by_field_name("name"))
        full = f"{scope.names}::{name}"
        params = self.params(node.child_by_field_name("parameters"), scope)
        me, on_class = "", False
        if takes_object(params, scope, marks):
            me, on_class = params.pop(0).name, "classmethod" in marks or name in ON_CLASS
        outer = scope.places[1:] if scope.owner else scope.places
        return self.with_locals(node.child_by_field_name("body"), params, replace(
            scope, places=(full, *outer), names=full, owner=None, me=me, on_class=on_class))

    def with_locals(self, body, params: list[f.Param], scope: Scope) -> Scope:
        counts, annotations = assigned(body)
        counts.update(p.name.lstrip("*") for p in params)
        scope = scope.local(counts)
        typed = {p.name: p.type for p in params if p.type and not p.name.startswith("*")}
        typed |= {name: self.type_(kind, scope) for name, kind in annotations.items()}
        return replace(scope, several=scope.several | {n for n, count in counts.items() if count > 1},
                       typed=scope.typed + tuple(typed.items()))

    def function(self, node, scope: Scope, marks: set[str]):
        name, body = text(node.child_by_field_name("name")), node.child_by_field_name("body")
        inner = self.inside(node, scope, marks)
        params = self.params(node.child_by_field_name("parameters"), scope)
        if takes_object(params, scope, marks):
            params = params[1:]
        returns = node.child_by_field_name("return_type")
        decl = Function(
            name=name, line=line(node), role="declaration" if "overload" in marks else "definition", params=params,
            owner=scope.owner, namespace="" if scope.owner else scope.names,
            returns=self.type_(returns, scope) if returns else None, visibility=visibility(name),
            abstract=bool(marks & {"abstractmethod", "abstractproperty"}),
            static=scope.owner is not None and bool(marks & {"staticmethod", "classmethod"}),
            body=self.block(body, inner), end=last_line(node))
        decl.language = self.language
        if scope.owner:
            decl.protocol = any(b.text.partition("[")[0].rpartition(".")[2] == "Protocol" for b in scope.bases)
        self.out.functions.append(decl)

    # ---- bodies

    def block(self, node, scope: Scope) -> list:
        out = []
        for item in named(node) if node is not None else ():
            self.statement(item, scope, out)
        return out

    def bind(self, node, value: f.Expr | None, scope: Scope, out: list):
        """Give the names in `node` a value. Only a name with one value keeps its type."""
        for target in targets(node):
            if target.type != "identifier":
                self.expression(target, scope, out)
            elif text(target) in scope.locals:
                name = text(target)
                kind = dict(scope.typed).get(name)
                plain = target == node or node.type == "as_pattern_target" and len(named(node)) == 1
                out.append(f.Bind(name, kind, value if plain and name not in scope.several else None))

    def statement(self, node, scope: Scope, out: list):
        get = node.child_by_field_name
        match node.type:
            case "expression_statement" | "block":
                for item in named(node):
                    self.statement(item, scope, out)
            case "assignment":
                self.assign(node, scope, out)
            case "augmented_assignment":
                self.expression(get("right"), scope, out)
                self.bind(get("left"), None, scope, out)
            case "if_statement":
                self.if_(node, node.children_by_field_name("alternative"), scope, out)
            case "for_statement":
                over = self.expression(get("right"), scope, out)
                inside = []
                self.bind(get("left"), f.Element(over), scope, inside)
                out.append(f.Loop(line(node), header(node), inside + self.block(get("body"), scope)))
                self.otherwise(node, scope, out)
            case "while_statement":
                inside = []
                self.expression(get("condition"), scope, inside)
                out.append(f.Loop(line(node), header(node), inside + self.block(get("body"), scope)))
                self.otherwise(node, scope, out)
            case "match_statement":
                self.match(node, scope, out)
            case "try_statement":
                self.try_(node, scope, out)
            case "with_statement":
                for item in named(child(node, "with_clause")):
                    self.expression(item.child_by_field_name("value"), scope, out)
                out += self.block(get("body"), scope)
            case "return_statement":
                value = next(iter(named(node)), None)
                if value is not None:
                    self.expression(value, scope, out)
                out.append(f.Return(line(node), short(value) if value is not None else None))
            case "import_statement" | "import_from_statement":
                self.import_(node, scope)
            case "type_alias_statement":
                self.type_alias(node, scope)
            case "decorated_definition":
                self.statement(get("definition"), scope, out)
            case "class_definition":
                self.class_(node, replace(scope, owner=None))
            case "function_definition":
                name = text(get("name"))
                out.append(f.Bind(name))
                params = self.params(get("parameters"), scope)
                inner = self.with_locals(get("body"), params, replace(
                    scope, places=(f"{scope.names}::{name}", *scope.places), names=f"{scope.names}::{name}"))
                self.closure(node, params, self.block(get("body"), inner), out)
            case "global_statement" | "nonlocal_statement" | "future_import_statement":
                pass
            case _:
                self.expression(node, scope, out)

    def closure(self, node, params: list[f.Param], body: list, out: list):
        start = [f.Bind(p.name.lstrip("*"), None if p.name.startswith("*") else p.type) for p in params]
        out.append(f.Closure(line(node), header(node), start + body))

    def assign(self, node, scope: Scope, out: list) -> f.Expr | None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        value = None
        if right is not None:
            value = self.assign(right, scope, out) if right.type == "assignment" else self.expression(right, scope, out)
        self.bind(left, value, scope, out)
        return value

    def otherwise(self, node, scope: Scope, out: list):
        """The `else` of a loop, which runs after it."""
        for item in node.children_by_field_name("alternative"):
            out += self.block(item.child_by_field_name("body"), scope)

    def if_(self, node, rest: list, scope: Scope, out: list):
        condition = node.child_by_field_name("condition")
        self.expression(condition, scope, out)
        other = None
        if rest and rest[0].type == "elif_clause":
            other = []
            self.if_(rest[0], rest[1:], scope, other)
        elif rest:
            other = self.block(rest[0].child_by_field_name("body"), scope)
        out.append(f.If(line(node), short(condition),
                        self.block(node.child_by_field_name("consequence"), scope), other))

    def match(self, node, scope: Scope, out: list):
        subjects = node.children_by_field_name("subject")
        for item in subjects:
            self.expression(item, scope, out)
        cases = []
        for item in named(node.child_by_field_name("body")):
            if item.type != "case_clause":
                continue
            inside = [f.Bind(name) for c in named(item) if c.type == "case_pattern" for name in captured(c)]
            guard, body = item.child_by_field_name("guard"), item.child_by_field_name("consequence")
            if guard is not None:
                self.expression(named(guard)[0], scope, inside)
            cases.append((header(item).removeprefix("case").strip(), inside + self.block(body, scope)))
        out.append(f.Switch(line(node), ", ".join(short(s) for s in subjects), cases))

    def try_(self, node, scope: Scope, out: list):
        body, handlers, after = self.block(node.child_by_field_name("body"), scope), [], []
        for item in named(node):
            block = child(item, "block")
            if item.type in ("except_clause", "except_group_clause"):
                inside = []
                for value in item.children_by_field_name("value"):
                    if value.type == "as_pattern":
                        kind = named(value)[0]
                        inside.append(f.Bind(text(value.child_by_field_name("alias")),
                                             self.type_(kind, scope) if dotted(kind) else None))
                label = header(item).removeprefix("except").strip()
                handlers.append((label or "...", inside + self.block(block, scope)))
            elif item.type == "else_clause":
                body += self.block(item.child_by_field_name("body"), scope)
            elif item.type == "finally_clause":
                after = self.block(block, scope)
        out.append(f.Try(line(node), body, handlers) if handlers else f.Block(body))
        out += after

    # ---- expressions

    def expression(self, node, scope: Scope, out: list) -> f.Expr:
        """Adds the calls inside an expression, and says what the expression is."""
        kind, get = node.type, node.child_by_field_name
        if kind == "identifier":
            name = text(node)
            if name == scope.me:
                return f.This()
            return f.Name(name, None if name in scope.locals else scope.ref(name))
        if kind == "attribute":
            name = dotted(node)
            first = name and name.partition("::")[0]
            if name and first not in scope.locals and first != scope.me and first not in self.variables:
                start, _, last = name.rpartition("::")
                return f.Scoped(f.Type(start.replace("::", "."), ref=scope.ref(start)), last, scope.ref(name), exact=True)
            return f.Member(self.expression(get("object"), scope, out), text(get("attribute")))
        if kind in ("parenthesized_expression", "await"):
            found = [self.expression(c, scope, out) for c in named(node)]
            return found[-1] if found else f.Unknown()
        if kind == "call":
            return self.call(node, scope, out)
        if kind == "subscript":
            of = self.expression(get("value"), scope, out)
            inside = node.children_by_field_name("subscript")
            for item in inside:
                self.expression(item, scope, out)
            return of if inside and inside[0].type == "slice" else f.Element(of)
        if kind == "named_expression":
            value = self.expression(get("value"), scope, out)
            self.bind(get("name"), value, scope, out)
            return value
        if kind == "as_pattern":
            value = self.expression(named(node)[0], scope, out)
            # `with a as b` gives what a's __enter__ returns, which may not be a
            self.bind(get("alias"), f.Call(f.Member(value, "__enter__")), scope, out)
            return f.Unknown()
        if kind == "conditional_expression":
            then, condition, other = named(node)
            self.expression(condition, scope, out)
            sides = [], []
            self.expression(then, scope, sides[0])
            self.expression(other, scope, sides[1])
            out.append(f.If(line(node), short(condition), *sides))
            return f.Unknown()
        if kind == "lambda":
            params = self.params(get("parameters"), scope)
            inside = []
            self.expression(get("body"), scope.local(p.name.lstrip("*") for p in params), inside)
            self.closure(node, params, inside, out)
            return f.Unknown()
        if kind in COMPREHENSIONS:
            self.comprehension(node, named(node)[1:], scope, out)
            return f.Unknown()
        if kind == "keyword_argument":
            return self.expression(get("value"), scope, out)
        if kind in ("assignment", "type"):
            return f.Unknown()
        for item in named(node):
            self.expression(item, scope, out)
        return f.Unknown()

    def comprehension(self, node, clauses: list, scope: Scope, out: list):
        if not clauses:
            self.expression(node.child_by_field_name("body"), scope, out)
            return
        clause, inside = clauses[0], []
        if clause.type == "if_clause":
            self.expression(named(clause)[0], scope, out)
            self.comprehension(node, clauses[1:], scope, inside)
            out.append(f.If(line(clause), short(named(clause)[0]), inside))
            return
        over = self.expression(clause.child_by_field_name("right"), scope, out)
        left = clause.child_by_field_name("left")
        scope = scope.local(text(t) for t in targets(left) if t.type == "identifier")
        self.bind(left, f.Element(over), scope, inside)
        self.comprehension(node, clauses[1:], scope, inside)
        out.append(f.Loop(line(clause), short(clause), inside))

    def call(self, node, scope: Scope, out: list) -> f.Expr:
        func, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        if func.type == "identifier" and text(func) == "super":
            return f.Unknown()                           # only what's called on it is a step
        result, method = None, on_super(func)
        if method:
            base = scope.bases[0] if len(scope.bases) == 1 else f.Type("super()", bounds=scope.bases)
            target = f.Scoped(base, method, f.Ref(method, ()), exact=True)
        else:
            target = self.expression(func, scope, out)
            if isinstance(target, f.This) and scope.on_class:
                # cls(...) makes an object of the class it's called on, which may be a subclass
                self.language.remade.add(scope.around)
                target, result = f.Member(target, "__init__"), f.Typed(f.Type(text(func), is_self=True))
            elif isinstance(target, f.This):
                target = f.Member(target, "__call__")
        if args.type == "generator_expression":          # any(x for x in y)
            self.expression(args, scope, out)
        else:
            for item in named(args):
                self.expression(item, scope, out)
        made = f.Call(target)
        out.append(f.CallStep(line(node), short(node), made))
        return result or made



class Python(f.Language):
    name = "python"
    extensions = (".py",)
    virtual_why = "another class may run instead"
    library = {"copy": "same", "values": "element", "pop": "element", "popleft": "element"}

    def __init__(self):
        self.parser = get_parser("python")
        self.prepare("", {}, [])

    def prepare(self, project: str, project_files: dict[str, bytes], paths: list[str]) -> None:
        self.project = project
        self.paths = {p for p in paths if p.endswith(".py")}
        self.folders = {str(folder) for p in self.paths for folder in PurePosixPath(p).parents} - {"."}
        self.roots = {self.root(p) for p in self.paths} | {""}
        self.modules: dict[tuple[str, str], str | None] = {}     # what module() has already looked up
        self.read_so_far: list[f.FileFacts] = []
        self.remade: set[f.TypeDecl] = set()                     # classes that call cls(...)
        self.found_overridden: set[Function] | None = None

    def read(self, path: str, source: bytes) -> f.FileFacts:
        root = self.parser.parse(source).root_node
        reader = Reader(self, path)
        reader.out.parse_errors = count_errors(root)
        reader.module(root)
        self.read_so_far.append(reader.out)
        return reader.out

    def constructor(self, type_name: str) -> str:
        return "__init__"

    # ---- modules

    @staticmethod
    def folder(path: str) -> str:
        return path.rpartition("/")[0]

    def root(self, path: str) -> str:
        """The folder that imports start from: the first one above the file that isn't a package."""
        folder = self.folder(path)
        while folder and f"{folder}/__init__.py" in self.paths:
            folder = self.folder(folder)
        return folder

    def package(self, folder: str) -> str | None:
        """What a folder's names start with: its __init__.py, or the folder itself."""
        start = f"{folder}/__init__.py".removeprefix("/")
        return start if start in self.paths else folder if folder in self.folders else None

    def above(self, path: str):
        """Every folder and file on the way to `path`, as a name in the folder that holds it."""
        target = path.removesuffix(".py")
        if target.rpartition("/")[2] == "__init__":
            target = self.folder(target)
        full = path
        while self.folder(target):
            around = self.folder(target)
            yield f"{self.package(around)}::{target.rpartition('/')[2]}", full
            target, full = around, self.package(around)

    def module(self, path: str, name: str) -> str | None:
        """The file or folder that a module name leads to when it's imported in `path`."""
        key = self.folder(path), name
        if key not in self.modules:
            self.modules[key] = self.look_for(path, name)
        return self.modules[key]

    def look_for(self, path: str, name: str) -> str | None:
        rest = name.lstrip(".")
        inside = rest.replace(".", "/")
        if name.startswith("."):
            folder = self.folder(path)
            for _ in range(len(name) - len(rest) - 1):
                folder = self.folder(folder)
            starts = [folder]
        else:
            # Its own root first, then the project folder, then others in a fixed order
            starts = list(dict.fromkeys([self.root(path), "", *sorted(self.roots)]))
        wanted = [f"{start}/{inside}".strip("/") for start in starts]
        if "__init__.py" in self.paths and f"{rest}.".startswith(f"{self.project}."):
            # The project folder is itself a package, which its files import by name
            wanted.append(inside[len(self.project) + 1:])
        for folder in wanted:
            for file in (f"{folder}/__init__.py".removeprefix("/"), f"{folder}.py"):
                if file in self.paths:
                    return file
        return next((folder for folder in wanted if folder in self.folders), None)

    # ---- which methods a subclass overrides

    @staticmethod
    def search_order(decl: f.TypeDecl, bases: dict) -> list[f.TypeDecl]:
        """The class and its bases, in the order Python looks for a method in them."""
        found, stack = [], [(decl, ())]
        while stack:
            entry, path = stack.pop()
            if entry in path:
                continue
            if entry in found:                           # shared by two bases, so it comes after both
                found.remove(entry)
            found.append(entry)
            stack += [(base, (*path, entry)) for base in reversed(bases.get(entry, ()))]
        return found

    def overridden(self) -> set[Function]:
        if self.found_overridden is None:
            names, methods = Names(), defaultdict(lambda: defaultdict(list))
            for file in self.read_so_far:
                for decl in file.types:
                    names.types[decl.full].append(decl)
                for name, ref in file.name_aliases.items():
                    names.name_aliases.setdefault(name, ref)
                for start, ref in file.globs:
                    names.globs[start].append(ref)
                for method in file.functions:
                    if method.owner:
                        methods[method.owner][method.name].append(method)
            bases = defaultdict(list)
            for file in self.read_so_far:
                for heritage in file.heritage:
                    bases[heritage.owner] += names.classes(heritage.type)
            self.found_overridden = set()
            for decl in (d for file in self.read_so_far for d in file.types):
                order = self.search_order(decl, bases)
                seen = set()
                for entry in order:
                    for name in methods.get(entry, ()):
                        if name.startswith("__") and not name.endswith("__"):
                            continue                     # Python keeps these apart per class
                        if name == "__init__" and self.remade.isdisjoint(order[1:]):
                            continue                     # Foo(...) always runs Foo's own
                        if name in seen:                 # an earlier class has it, so that one runs
                            self.found_overridden.update(methods[entry][name])
                    seen.update(methods.get(entry, ()))
        return self.found_overridden


LANGUAGE = Python
