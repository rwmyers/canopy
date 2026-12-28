"""Joins the facts from all files into one graph. Knows nothing about any language."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from . import facts as f

# Why something is a guess. The web UI puts these into words
VIRTUAL = "virtual"    # another method may run instead
SEVERAL = "several"
BY_NAME = "ending"     # only the end of the full name matched
GENERIC = "generic"    # any type that fits may be used


@dataclass(eq=False)
class Class:
    decl: f.TypeDecl
    file: str
    id: str = ""
    fields: list[Field] = field(default_factory=list)
    methods: list[Function] = field(default_factory=list)
    bases: list[Class] = field(default_factory=list)
    children: list[Class] = field(default_factory=list)
    owner: Class | None = None


@dataclass(eq=False)
class Field:
    decl: f.FieldDecl
    file: str
    owner: Class
    order: int
    id: str = ""


@dataclass(eq=False)
class Function:
    places: list[tuple[str, f.FuncDecl]]
    owner: Class | None
    full: str
    order: tuple
    virtual: bool = False
    id: str = ""

    @property
    def main(self) -> f.FuncDecl:
        return self.places[0][1]


@dataclass(frozen=True)
class Value:
    """What is known about an expression: its type, and what "self" means in that type.
    `known` is set instead when the class itself is known."""
    type: f.Type | None = None
    me: Class | None = None
    known: tuple[Class, ...] = ()


@dataclass
class Reach:
    classes: list[Class]
    loose: bool = False
    generic: bool = False
    hides: frozenset[str] = frozenset()


NOTHING = Value()


def unique(items):
    return list(dict.fromkeys(items))


def add_file(entries, path_of):
    """Give entries that share an id different ones, by adding the file path."""
    groups = defaultdict(list)
    for entry in entries:
        groups[entry.id].append(entry)
    for group in groups.values():
        if len(group) < 2:
            continue
        seen = defaultdict(int)
        for entry in group:
            path = path_of(entry)
            seen[path] += 1
            again = f"#{seen[path]}" if seen[path] > 1 else ""
            entry.id += f" [{path}{again}]"


class Resolver:
    """All files of one language. Ids never cross languages."""

    def __init__(self, language: f.Language, files: dict[str, f.FileFacts]):
        self.language = language
        self.files = files
        self.classes: list[Class] = []
        self.functions: list[Function] = []           # with and without a class
        self.types: dict[str, list[Class]] = defaultdict(list)
        self.by_last_name: dict[str, list[str]] = defaultdict(list)
        self.free: dict[str, list[Function]] = defaultdict(list)
        self.type_aliases: dict[str, f.Type] = {}
        self.name_aliases: dict[str, f.Ref] = {}
        self.globs: dict[str, list[f.Ref]] = defaultdict(list)
        self.variables: dict[str, f.Type] = {}
        self.class_of: dict[f.TypeDecl, Class] = {}
        self.found: dict[tuple, object] = {}          # what find() has already looked up
        self.links: list[dict] = []
        self.bodies: dict[str, list] = {}
        self.collect()
        self.join_functions()
        self.link_types()
        self.link_fields()
        self.read_bodies()

    # ---- first pass: what exists

    def collect(self):
        for path, file in self.files.items():
            for decl in file.types:
                entry = Class(decl, path, f"{self.language.name}:{decl.full}")
                self.classes.append(entry)
                self.class_of[decl] = entry
                self.types[decl.full].append(entry)
            self.type_aliases |= {k: v for k, v in file.type_aliases.items() if k not in self.type_aliases}
            self.name_aliases |= {k: v for k, v in file.name_aliases.items() if k not in self.name_aliases}
            self.variables |= {k: v for k, v in file.variables.items() if k not in self.variables}
            for scope, target in file.globs:
                self.globs[scope].append(target)
        for full in [*self.types, *self.type_aliases]:
            self.by_last_name[full.rpartition("::")[2]].append(full)
        add_file(self.classes, lambda c: c.file)
        for path, file in self.files.items():
            for decl in file.types:
                if decl.owner:
                    self.class_of[decl].owner = self.class_of[decl.owner]
            for order, decl in enumerate(file.fields):
                owner = self.class_of[decl.owner]
                owner.fields.append(Field(decl, path, owner, order, f"{owner.id}::{decl.name}"))
        for entry in self.classes:
            add_file(entry.fields, lambda x: x.file)

    def join_functions(self):
        """A declaration and its definition become one function."""
        self.declared = {(x.namespace, x.name) for file in self.files.values()
                         for x in file.functions if x.owner is None}
        groups: dict[tuple, list] = defaultdict(list)
        for path, file in self.files.items():
            for order, decl in enumerate(file.functions):
                owner, full = self.owner_of(decl, path)
                signature = decl.signature
                if signature is None:
                    signature = tuple(p.type.text if p.type else "" for p in decl.params)
                groups[owner, full, decl.trait, decl.suffix].append((path, order, decl, signature))
        for (owner, full, _, _), entries in groups.items():
            joined = self.join(entries)
            for places in joined:
                places.sort(key=lambda p: (p[2].role != "declaration", p[0], p[1]))
                first = places[0]
                self.functions.append(Function(
                    [(path, decl) for path, _, decl, _ in places], owner, full, first[:2],
                    virtual=any(p[2].virtual for p in places)))
        self.functions.sort(key=lambda x: x.order)
        for entry in self.functions:
            decl = entry.main
            types = ", ".join(p.type.text if p.type else "?" for p in decl.params)
            start = entry.owner.id if entry.owner else self.language.name + ":"
            start += "::" if entry.owner else ""
            middle = f"{decl.trait}::" if decl.trait and entry.owner else ""
            name = decl.name if entry.owner else entry.full
            entry.id = f"{start}{middle}{name}({types}){decl.suffix}"
            if entry.owner:
                entry.owner.methods.append(entry)
            else:
                self.free[entry.full].append(entry)
        add_file(self.functions, lambda x: x.places[-1][0])
        self.found.clear()  # self.free has changed

    def join(self, entries):
        by_signature = defaultdict(list)
        for entry in entries:
            by_signature[entry[3]].append(entry)
        joined, lone_declared, lone_defined = [], [], []
        for group in by_signature.values():
            declared = [e for e in group if e[2].role == "declaration"]
            defined = [e for e in group if e[2].role == "definition"]
            if not defined:
                lone_declared.append(declared)
            elif not declared:
                lone_defined += [[e] for e in defined]
            else:
                joined += [declared + defined[:1], *([e] for e in defined[1:])]
        # The same parameter types can be spelled differently in two files. Join
        # those too if there's only one way to pair them up.
        for defined in lone_defined:
            count = len(defined[0][3])
            fits = [d for d in lone_declared if len(d[0][3]) == count]
            rivals = [d for d in lone_defined if len(d[0][3]) == count]
            if len(fits) == 1 and len(rivals) == 1:
                lone_declared.remove(fits[0])
                joined.append(fits[0] + defined)
            else:
                joined.append(defined)
        return joined + lone_declared

    def owner_of(self, decl: f.FuncDecl, path: str) -> tuple[Class | None, str]:
        if isinstance(decl.owner, f.TypeDecl):
            owner = self.class_of[decl.owner]
            return owner, f"{decl.owner.full}::{decl.name}"
        start = f"{decl.namespace}::" if decl.namespace else ""
        if decl.owner is None:
            return None, start + decl.name
        found = self.reach(Value(decl.owner), path)
        if found.classes and not found.generic:
            owner = self.nearest(found.classes, path)
            return owner, f"{owner.decl.full}::{decl.name}"
        # Not a class in this project, so it's a namespace, or a type from a library
        trait = f"{decl.trait}::" if decl.trait else ""
        if not trait and decl.owner.ref:
            for candidate in decl.owner.ref.candidates:
                if (candidate, decl.name) in self.declared:
                    return None, f"{candidate}::{decl.name}"
        return None, f"{start}{decl.owner.text}::{trait}{decl.name}"

    @staticmethod
    def nearest(classes: list[Class], path: str) -> Class:
        """Of several classes with the same name, the one a file most likely means."""
        here = PurePosixPath(path)
        return min(classes, key=lambda c: (
            c.file != path,
            PurePosixPath(c.file).with_suffix("") != here.with_suffix(""),
            PurePosixPath(c.file).parent != here.parent,
        ))

    # ---- looking up names

    def follow(self, full: str, tables, seen=None):
        """Find a full name in any of the tables, going through aliases."""
        seen = seen if seen is not None else set()
        if full in seen or len(seen) > 60:
            return None
        seen.add(full)
        for table in tables:
            if full in table and table[full]:
                return table[full]
        end = len(full)
        while end != -1:
            start, rest = full[:end], full[end:]  # rest is empty or starts with "::"
            if start in self.name_aliases:
                for candidate in self.name_aliases[start].candidates:
                    found = self.follow(candidate + rest, tables, seen)
                    if found:
                        return found
                return None
            if rest and start in self.globs:
                for target in self.globs[start]:
                    for candidate in target.candidates:
                        found = self.follow(candidate + rest, tables, seen)
                        if found:
                            return found
            end = full.rfind("::", 0, end)
        return None

    def find(self, ref: f.Ref, tables):
        key = ref.candidates, tuple(map(id, tables))
        if key not in self.found:
            self.found[key] = next(filter(None, (self.follow(c, tables) for c in ref.candidates)), None)
        return self.found[key]

    def reach(self, value: Value, path: str, followed: set[int] | None = None) -> Reach:
        """The classes an expression leads to, through pointers, references and aliases."""
        # An alias can lead back to itself. Following it once finds all there is to find.
        followed = set() if followed is None else followed
        hides = frozenset()
        while True:
            if value.known:
                return Reach(list(value.known), hides=hides)
            kind = value.type
            if kind is None:
                break
            hides |= kind.hides
            if kind.is_self:
                return Reach([value.me] if value.me else [], hides=hides)
            if kind.bounds is not None:
                bounds = [self.reach(Value(b, value.me), path, followed) for b in kind.bounds]
                return Reach(unique(c for b in bounds for c in b.classes),
                             any(b.loose for b in bounds), True, hides)
            if kind.through:
                value = Value(kind.through, value.me)
                continue
            if kind.ref is None:
                break
            found = self.find(kind.ref, (self.types, self.type_aliases))
            loose = False
            if not found and kind.ref.loose:
                found, loose = self.find_loosely(kind.ref.text), True
            if isinstance(found, f.Type):
                if id(found) in followed:
                    break
                followed.add(id(found))
                value = Value(found, value.me)
                continue
            if found:
                same_file = [c for c in found if c.file == path]
                return Reach(same_file or list(found), loose, hides=hides)
            break
        return Reach([], hides=hides)

    def find_loosely(self, text: str):
        text = text.removeprefix("::")
        found = [full for full in self.by_last_name.get(text.rpartition("::")[2], ())
                 if full.endswith("::" + text)]
        if len(found) == 1 and found[0] in self.type_aliases:
            return self.type_aliases[found[0]]
        return unique(c for full in found for c in self.types.get(full, ()))

    def element(self, value: Value) -> Value:
        for _ in range(12):
            kind = value.type
            if kind is None:
                break
            if kind.element:
                return Value(kind.element, value.me)
            if kind.through:
                value = Value(kind.through, value.me)
                continue
            alias = kind.ref and self.find(kind.ref, (self.types, self.type_aliases))
            if not isinstance(alias, f.Type):
                break
            value = Value(alias, value.me)
        return NOTHING

    # ---- links

    def link_types(self):
        links = []
        for path, file in self.files.items():
            for heritage in file.heritage:
                if isinstance(heritage.owner, f.TypeDecl):
                    owners = [self.class_of[heritage.owner]]
                else:
                    found = self.reach(Value(heritage.owner), path)
                    owners = [] if found.generic else found.classes
                    owners = [self.nearest(owners, path)] if owners else []
                for owner in owners:
                    to = self.reach(Value(heritage.type, owner), path)
                    for target in to.classes:
                        if target not in owner.bases and target is not owner:
                            owner.bases.append(target)
                            target.children.append(owner)
                        links.append({"kind": heritage.kind, "from": owner.id, "to": target.id,
                                      **self.judge(to)})
                    if not to.classes:
                        links.append({"kind": heritage.kind, "from": owner.id, "to": None,
                                      "text": heritage.type.text, "certainty": "unknown"})
        self.links += links
        if self.language.override_is_virtual:
            for entry in self.functions:
                if entry.owner and not entry.virtual and not entry.main.static:
                    entry.virtual = any(
                        m.virtual and self.overrides(entry, m)
                        for base in self.ancestors(entry.owner) for m in base.methods)

    @staticmethod
    def judge(reach: Reach) -> dict:
        if reach.generic:
            return {"certainty": "guessed", "why": GENERIC}
        if len(reach.classes) > 1:
            return {"certainty": "guessed", "why": SEVERAL}
        if reach.loose:
            return {"certainty": "guessed", "why": BY_NAME}
        return {"certainty": "certain"}

    @staticmethod
    def overrides(method: Function, base: Function) -> bool:
        return (method.main.name == base.main.name
                and len(method.main.params) == len(base.main.params)
                and method.main.suffix == base.main.suffix)

    @staticmethod
    def ancestors(entry: Class) -> list[Class]:
        found, queue = [], list(entry.bases)
        while queue:
            base = queue.pop(0)
            if base not in found and base is not entry:
                found.append(base)
                queue += base.bases
        return found

    @staticmethod
    def descendants(entry: Class) -> list[Class]:
        found, queue = [], list(entry.children)
        while queue:
            child = queue.pop(0)
            if child not in found and child is not entry:
                found.append(child)
                queue += child.children
        return found

    def mentions(self, kind: f.Type, me: Class, path: str, depth=0):
        """Every project class a type names, wherever it's nested, with how sure it is."""
        if depth > 8:
            return
        if kind.is_self:
            yield me, {"certainty": "certain"}
        elif kind.bounds is not None:
            for bound in kind.bounds:
                for target, _ in self.mentions(bound, me, path, depth + 1):
                    yield target, {"certainty": "guessed", "why": GENERIC}
        elif kind.ref:
            alias = self.find(kind.ref, (self.types, self.type_aliases))
            if isinstance(alias, f.Type):
                yield from self.mentions(alias, me, path, depth + 1)
            else:
                found = self.reach(Value(f.Type(kind.text, ref=kind.ref), me), path)
                for target in found.classes:
                    yield target, self.judge(found)
        for part in kind.parts:
            yield from self.mentions(part, me, path, depth + 1)

    def link_fields(self):
        for owner in self.classes:
            for entry in owner.fields:
                if not entry.decl.type:
                    continue
                seen = set()
                for target, sure in self.mentions(entry.decl.type, owner, entry.file):
                    if target not in seen:
                        seen.add(target)
                        self.links.append({"kind": "uses", "from": owner.id, "to": target.id,
                                           "via": entry.id, **sure})

    # ---- second pass: which method each call goes to

    def read_bodies(self):
        for entry in self.functions:
            for path, decl in entry.places:
                if decl.body is None:
                    continue
                body = Body(self, entry.owner, path, decl)
                steps = body.steps(decl.body)
                if steps:
                    self.bodies[entry.id] = steps
                if not entry.owner:
                    self.link_function(entry, path, decl, body.locals)
                break
            else:
                if not entry.owner:
                    self.link_function(entry, *entry.places[0], [])

    def link_function(self, entry: Function, path: str, decl: f.FuncDecl, variables: list[Value]):
        """A function has no fields. What it uses is in its parameters and local variables."""
        found = {}
        for value in [*(Value(p.type) for p in decl.params if p.type), *variables]:
            if value.type:
                targets = self.mentions(value.type, value.me, path)
            else:
                targets = [(c, self.judge(Reach(list(value.known)))) for c in value.known]
            for target, sure in targets:
                if target and (target not in found or sure["certainty"] == "certain"):
                    found[target] = sure
        self.links += [{"kind": "uses", "from": entry.id, "to": target.id, **sure} for target, sure in found.items()]

    def methods_named(self, start: Class, name: str) -> list[Function]:
        """Methods with that name on the class, or else on the nearest base that has one."""
        level, seen = [start], {start}
        while level:
            found = [m for c in level for m in c.methods if m.main.name == name]
            if found:
                return [m for m in found if not m.main.trait] or found
            level = [b for c in level for b in c.bases if b not in seen and not seen.add(b)]
        return []

    def field_named(self, start: Class, name: str) -> tuple[Field, Class] | None:
        for entry in [start, *self.ancestors(start)]:
            for item in entry.fields:
                if item.decl.name == name:
                    return item, entry
        return None

    # ---- output

    def type_json(self, kind: f.Type, me: Class | None, path: str) -> dict:
        found = self.reach(Value(kind, me), path)
        item = found.classes[0].id if len(found.classes) == 1 and not found.generic else None
        return {"text": kind.text, **({"item": item} if item else {})}

    def items(self):
        for entry in sorted(self.classes, key=lambda c: c.id):
            decl = entry.decl
            yield {
                "id": entry.id, "kind": "class", "name": decl.name, "form": decl.form,
                **({"declared_in": entry.owner.id} if entry.owner else {}),
                **({"namespace": decl.namespace} if decl.namespace else {}),
                **({"visibility": decl.visibility} if decl.visibility else {}),
                "at": [{"file": entry.file, "line": decl.line, "end": max(decl.line, decl.end), "role": "definition"}]}
            for item in entry.fields:
                yield {
                    "id": item.id, "kind": "field", "name": item.decl.name, "declared_in": entry.id,
                    "visibility": item.decl.visibility,
                    **({"type": self.type_json(item.decl.type, entry, item.file)} if item.decl.type else {}),
                    "at": [{"file": item.file, "line": item.decl.line,
                            "end": max(item.decl.line, item.decl.end), "role": "definition"}]}
            for method in entry.methods:
                yield self.function_json(method)
        for function in sorted((x for x in self.functions if not x.owner), key=lambda x: x.id):
            yield self.function_json(function)

    def function_json(self, entry: Function) -> dict:
        path, decl = entry.places[0]
        every = [d for _, d in entry.places]
        method = entry.owner is not None
        namespace = "" if method else entry.full.rpartition("::")[0]
        returns = next((d.returns for d in every if d.returns), None)
        visibility = next((d.visibility for d in every if d.visibility), None)
        return {
            "id": entry.id, "kind": "method" if method else "function", "name": decl.name,
            **({"declared_in": entry.owner.id} if method else {}),
            **({"namespace": namespace} if namespace else {}),
            **({"visibility": visibility or "public"} if method or visibility else {}),
            **({"virtual": entry.virtual} if method else {}),
            **({"abstract": True} if any(d.abstract for d in every) else {}),
            **({"static": True} if method and any(d.static for d in every) else {}),
            "params": [{**({"name": p.name} if p.name else {}),
                        "type": self.type_json(p.type, entry.owner, path) if p.type else {"text": "?"}}
                       for p in decl.params],
            **({"returns": self.type_json(returns, entry.owner, path)} if returns else {}),
            "at": [{"file": file, "line": d.line, "end": max(d.line, d.end), "role": d.role} for file, d in entry.places]}


class Body:
    """Turns the steps of one function into graph steps."""

    def __init__(self, resolver: Resolver, me: Class | None, path: str, decl: f.FuncDecl):
        self.resolver = resolver
        self.me = me
        self.path = path
        self.scopes: list[dict[str, Value]] = [
            {p.name: Value(p.type, me) for p in decl.params if p.name}]
        self.locals: list[Value] = []        # what's known about every local variable

    def steps(self, raw: list) -> list[dict]:
        self.scopes.append({})
        out = []
        for step in raw:
            out += self.step(step)
        self.scopes.pop()
        return out

    def step(self, step) -> list[dict]:
        match step:
            case f.Bind():
                value = Value(step.type, self.me) if step.type else NOTHING
                if not step.type and step.value:
                    value = self.value(step.value)
                self.scopes[-1][step.name] = value
                self.locals.append(value)
                return []
            case f.Block():
                return self.steps(step.body)
            case f.CallStep():
                targets, sure, _ = self.call(step.call)
                if step.if_found and not targets:
                    return []
                return [{"step": "call", "line": step.line, "text": step.text,
                         "to": [t.id for t in targets], **sure}]
            case f.If():
                # The condition can bind names for the first branch only
                then = self.steps(step.then)
                otherwise = self.steps(step.otherwise or [])
                return [{"step": "if", "line": step.line, "condition": step.condition, "then": then,
                         **({"else": otherwise} if otherwise else {})}] if then or otherwise else []
            case f.Loop():
                body = self.steps(step.body)
                return [{"step": "loop", "line": step.line, "text": step.text, "body": body}] if body else []
            case f.Switch():
                cases = [{"label": label, "body": self.steps(body)} for label, body in step.cases]
                return [{"step": "switch", "line": step.line, "on": step.on, "cases": cases}] \
                    if any(c["body"] for c in cases) else []
            case f.Try():
                body = self.steps(step.body)
                handlers = [{"label": label, "body": self.steps(inner)} for label, inner in step.handlers]
                return [{"step": "try", "line": step.line, "body": body, "handlers": handlers}] \
                    if body or any(h["body"] for h in handlers) else []
            case f.Closure():
                body = self.steps(step.body)
                return [{"step": "closure", "line": step.line, "text": step.text, "body": body}] if body else []
            case f.Return():
                return [{"step": "return", "line": step.line, **({"text": step.text} if step.text else {})}]
        raise TypeError(step)

    # ---- what an expression is

    def local(self, name: str) -> Value | None:
        for scope in reversed(self.scopes):
            if name in scope:
                return scope[name]
        return None

    def around(self) -> list[Class]:
        """The class the code is in, and the classes around that one."""
        found, entry = [], self.me
        while entry:
            found.append(entry)
            entry = entry.owner
        return found

    def value(self, expr: f.Expr) -> Value:
        resolver = self.resolver
        match expr:
            case f.This():
                return Value(known=(self.me,)) if self.me else NOTHING
            case f.Typed() | f.New():
                return Value(expr.type, self.me)
            case f.Element():
                return resolver.element(self.value(expr.of))
            case f.Name():
                local = self.local(expr.name)
                if local is not None:
                    return local
                if expr.implicit:
                    for entry in self.around():
                        found = resolver.field_named(entry, expr.name)
                        if found:
                            return Value(found[0].decl.type, found[1])
                variable = expr.ref and resolver.find(expr.ref, (resolver.variables,))
                return Value(variable) if variable else NOTHING
            case f.Member():
                for entry in resolver.reach(self.value(expr.of), self.path).classes:
                    found = resolver.field_named(entry, expr.name)
                    if found:
                        return Value(found[0].decl.type, found[1])
                return NOTHING
            case f.Scoped():
                variable = resolver.find(expr.ref, (resolver.variables,))
                return Value(variable) if variable else NOTHING
            case f.Call():
                return self.call(expr)[2]
        return NOTHING

    # ---- what a call reaches

    def call(self, expr: f.Expr) -> tuple[list[Function], dict, Value]:
        resolver = self.resolver
        unknown = {"certainty": "unknown"}
        if isinstance(expr, f.New):
            reach = resolver.reach(Value(expr.type, self.me), self.path)
            targets, sure = self.construct(reach)
            return targets, sure, Value(expr.type, self.me)
        func = expr.func
        match func:
            case f.Member():
                of = self.value(func.of)
                reach = resolver.reach(of, self.path)
                if func.name not in reach.hides:
                    found = unique(m for c in reach.classes for m in resolver.methods_named(c, func.name))
                    if found:
                        return self.judge(found, reach.classes, reach.loose)
                relation = resolver.language.library.get(func.name)
                if relation and (not reach.classes or func.name in reach.hides):
                    return [], unknown, of if relation == "same" else resolver.element(of)
            case f.Name():
                if self.local(func.name) is not None:
                    return [], unknown, NOTHING
                if func.implicit:
                    for entry in self.around():
                        found = resolver.methods_named(entry, func.name)
                        if found:
                            return self.judge(found, [entry], False)
                if func.ref:
                    return self.free_or_new(func.ref)
            case f.Scoped():
                reach = resolver.reach(Value(func.type, self.me), self.path)
                found = unique(m for c in reach.classes for m in resolver.methods_named(c, func.name))
                if found:
                    return self.judge(found, reach.classes, reach.loose, func.exact)
                return self.free_or_new(func.ref)
        return [], unknown, NOTHING

    def free_or_new(self, ref: f.Ref):
        resolver = self.resolver
        found = resolver.find(ref, (resolver.free, resolver.types))
        if not found:
            return [], {"certainty": "unknown"}, NOTHING
        if isinstance(found[0], Class):
            reach = Reach([c for c in found if c.file == self.path] or found)
            targets, sure = self.construct(reach)
            return targets, sure, Value(known=tuple(reach.classes))
        here = [x for x in found if any(path == self.path for path, _ in x.places)]
        return self.judge(here if len(here) == 1 else found, [], False)

    def construct(self, reach: Reach):
        targets = []
        if not reach.generic:
            for entry in reach.classes:
                name = self.resolver.language.constructor(entry.decl.name)
                targets += self.resolver.methods_named(entry, name) if name else []
        if not targets:
            return [], {"certainty": "unknown"}
        return self.judge(unique(targets), reach.classes, reach.loose, True)[:2]

    def judge(self, found: list[Function], receivers: list[Class], loose: bool, exact=False):
        resolver = self.resolver
        targets = sorted(found, key=lambda x: x.id)
        kinds = {t.main.returns.text if t.main.returns else None for t in targets}
        result = NOTHING
        if len(kinds) == 1 and targets[0].main.returns:
            me = receivers[0] if len(receivers) == 1 else targets[0].owner
            result = Value(targets[0].main.returns, me)
        if not exact and any(t.virtual for t in targets):
            below = unique(c for r in receivers for c in resolver.descendants(r))
            others = [m for c in below for m in c.methods
                      if m not in targets and any(resolver.overrides(m, t) for t in targets)]
            targets += sorted(others, key=lambda x: x.id)
            sure = {"certainty": "guessed", "why": VIRTUAL}
        elif len(targets) > 1:
            sure = {"certainty": "guessed", "why": SEVERAL}
        elif loose:
            sure = {"certainty": "guessed", "why": BY_NAME}
        else:
            sure = {"certainty": "certain"}
        return targets, sure, result


def build(languages: dict[str, f.Language], files: dict[str, dict[str, f.FileFacts]]) -> dict:
    """files: language name -> path -> facts. Returns the items, links and bodies."""
    items, links, bodies = [], [], {}
    for name in sorted(files):
        resolver = Resolver(languages[name], files[name])
        items += resolver.items()
        links += resolver.links
        bodies |= resolver.bodies
    seen, kept = set(), []
    for link in sorted(links, key=lambda x: (x["from"], x["kind"], x["to"] or "", x.get("via", ""), x.get("text", ""))):
        key = tuple(sorted(link.items(), key=lambda x: x[0]))
        if key not in seen:
            seen.add(key)
            kept.append(link)
    return {"items": items, "links": kept, "bodies": dict(sorted(bodies.items()))}
