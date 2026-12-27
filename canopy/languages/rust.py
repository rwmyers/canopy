"""Rust."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from tree_sitter_language_pack import get_parser

from .. import facts as f
from ..syntax import child, count_errors, last_line, line, named, short, squeeze, text, until

TYPES = {"struct_item": "struct", "enum_item": "enum", "trait_item": "trait", "union_item": "union"}
# Smart pointers, which pass method calls on to what they hold
SMART = {"Box", "Rc", "Arc", "Ref", "RefMut", "MutexGuard", "RwLockReadGuard", "RwLockWriteGuard", "Pin"}
SHARED_METHODS = frozenset({"clone", "downgrade", "upgrade"})
HOLDS = {"Vec", "VecDeque", "Option", "Result", "Mutex", "RwLock", "RefCell", "Cell", "OnceCell", "OnceLock",
         "HashSet", "BTreeSet", "BinaryHeap", "LinkedList", "Weak", "Cow", "LazyLock", "LazyCell"}
HOLDS_LAST = {"HashMap", "BTreeMap", "Cow"}
CLOSURES, BLOCKS = ("closure_expression",), ("block",)


@dataclass(frozen=True)
class Scope:
    module: str                                   # the crate and module path
    names: str = ""                               # the module, plus any function around
    owner: f.TypeDecl | f.Type | None = None
    generics: tuple[tuple[str, tuple[f.Type, ...]], ...] = ()

    def generic(self, name: str):
        return next((bounds for known, bounds in reversed(self.generics) if known == name), None)

    def ref(self, name: str) -> f.Ref:
        name = name.removeprefix("::")
        first, _, rest = name.partition("::")
        tail = f"::{rest}" if rest else ""
        if first == "crate":
            return f.Ref(name, (self.module.partition("::")[0] + tail,))
        if first in ("self", "super"):
            module = self.module
            while first in ("self", "super"):
                if first == "super":
                    module = module.rpartition("::")[0]
                first, _, rest = rest.partition("::")
            return f.Ref(name, (f"{module}::{first}" + (f"::{rest}" if rest else ""),))
        found, around = [], self.names or self.module
        while len(around) > len(self.module):
            found.append(f"{around}::{name}")
            around = around.rpartition("::")[0]
        return f.Ref(name, (*found, f"{self.module}::{name}", name))


def plain(node) -> str:
    """A path without its type arguments."""
    if node.type in ("generic_type", "generic_type_with_turbofish"):
        return plain(node.child_by_field_name("type"))
    if node.type in ("scoped_type_identifier", "scoped_identifier"):
        path, name = node.child_by_field_name("path"), node.child_by_field_name("name")
        return (plain(path) if path else "") + "::" + text(name)
    return squeeze(text(node))


class Reader:
    def __init__(self):
        self.out = f.FileFacts()

    # ---- types

    def type(self, node, scope: Scope) -> f.Type:
        kind, shown = node.type, squeeze(text(node))
        get = node.child_by_field_name
        if kind in ("reference_type", "pointer_type"):
            inside = self.type(get("type"), scope)
            return f.Type(shown, parts=(inside,), through=inside)
        if kind in ("dynamic_type", "abstract_type"):
            inside = self.type(get("trait"), scope)
            return replace(inside, text=shown)
        if kind == "bounded_type":
            inside = [self.type(c, scope) for c in named(node) if c.type != "lifetime"]
            return replace(inside[0], text=shown) if len(inside) == 1 else \
                f.Type(shown, parts=tuple(inside), bounds=None)
        if kind == "array_type":
            inside = self.type(get("element"), scope)
            return f.Type(shown, parts=(inside,), element=inside)
        if kind in ("tuple_type", "function_type"):
            return f.Type(shown, parts=tuple(self.type(c, scope) for c in named(node)
                                             if c.type.endswith("type") or c.type == "type_identifier"))
        if kind in ("type_identifier", "identifier", "self"):
            if shown == "Self":
                return f.Type(shown, is_self=True)
            bounds = scope.generic(shown)
            return f.Type(shown, bounds=bounds) if bounds is not None else f.Type(shown, ref=scope.ref(shown))
        if kind == "scoped_type_identifier":
            name = plain(node)
            first = name.partition("::")[0]
            if first == "Self" or name.startswith("::") or "<" in name or scope.generic(first) is not None:
                return f.Type(shown)  # an associated type, which syntax alone can't follow
            return f.Type(shown, ref=scope.ref(name))
        if kind == "generic_type":
            args = tuple(self.type(c, scope) for c in named(get("type_arguments"))
                         if c.type not in ("lifetime", "type_binding", "block") and "literal" not in c.type)
            name = plain(get("type"))
            bare = name.rpartition("::")[2]
            if args and bare in SMART:
                return f.Type(shown, parts=args, through=args[0],
                              hides=SHARED_METHODS if bare in ("Rc", "Arc") else frozenset())
            if bare in HOLDS_LAST | HOLDS and args:
                own = self.type(get("type"), scope)
                return f.Type(shown, ref=own.ref, parts=args, element=args[-1 if bare in HOLDS_LAST else 0])
            return replace(self.type(get("type"), scope), text=shown, parts=args)
        return f.Type(shown)

    def with_generics(self, node, scope: Scope) -> Scope:
        """Adds the type parameters declared by an item, with their trait bounds."""
        found: dict[str, list] = {}
        parameters = node.child_by_field_name("type_parameters")
        entries = [c for c in named(parameters) if c.type in (
            "type_parameter", "constrained_type_parameter", "optional_type_parameter")] if parameters else []
        for item in entries:
            name = item.child_by_field_name("name") or item.child_by_field_name("left")
            found[text(name)] = []
        # Bounds can name other parameters, so all of them have to be known first
        known = replace(scope, generics=(*scope.generics, *((n, ()) for n in found)))
        for item in entries:
            name = item.child_by_field_name("name") or item.child_by_field_name("left")
            found[text(name)] += self.bounds(item.child_by_field_name("bounds"), known)
        where = child(node, "where_clause")
        for item in named(where) if where else ():
            left = item.child_by_field_name("left")
            if left is not None and text(left) in found:
                found[text(left)] += self.bounds(item.child_by_field_name("bounds"), known)
        return replace(scope, generics=(*scope.generics, *((n, tuple(b)) for n, b in found.items())))

    def bounds(self, node, scope: Scope) -> list[f.Type]:
        return [self.type(c, scope) for c in named(node)
                if c.type in ("type_identifier", "scoped_type_identifier", "generic_type")] if node else []

    # ---- declarations

    def items(self, node, scope: Scope):
        for item in named(node):
            self.item(item, scope)

    def item(self, node, scope: Scope) -> bool:
        """Reads one declaration. False if the node isn't one."""
        kind = node.type
        get = node.child_by_field_name
        around = scope.names or scope.module
        if kind in TYPES:
            self.type_item(node, scope)
        elif kind == "impl_item":
            self.impl(node, scope)
        elif kind in ("function_item", "function_signature_item"):
            self.function(node, scope)
        elif kind == "mod_item":
            if get("body"):
                self.items(get("body"), Scope(f"{scope.module}::{text(get('name'))}"))
        elif kind == "use_declaration":
            self.use(get("argument"), "", scope)
        elif kind == "extern_crate_declaration":
            name = text(get("alias") or get("name"))
            self.out.name_aliases[f"{scope.module}::{name}"] = f.Ref(name, (text(get("name")),))
        elif kind == "type_item":
            inner = self.with_generics(node, scope)
            self.out.type_aliases[f"{around}::{text(get('name'))}"] = self.type(get("type"), inner)
        elif kind in ("const_item", "static_item"):
            self.out.variables[f"{around}::{text(get('name'))}"] = self.type(get("type"), scope)
        elif kind == "foreign_mod_item":
            if get("body"):
                self.items(get("body"), scope)
        elif kind not in ("macro_definition", "attribute_item", "inner_attribute_item", "empty_statement"):
            return False
        return True

    def use(self, node, start: str, scope: Scope):
        """Each `use` makes a name in this module stand for a full path."""
        kind = node.type
        get = node.child_by_field_name

        def add(path: str, name: str):
            path = f"{start}::{path}" if start and path else start or path
            path = path.removesuffix("::self")
            target = scope.ref(path)
            if path.partition("::")[0] not in ("crate", "self", "super"):
                # Another crate, or a module next to this one. Not the name itself.
                target = f.Ref(path, tuple(c for c in target.candidates if c != f"{scope.module}::{name}"))
            self.out.name_aliases[f"{scope.module}::{name}"] = target

        if kind in ("identifier", "crate", "self", "super", "scoped_identifier"):
            path = plain(node)
            name = path.rpartition("::")[2]
            add(path, start.rpartition("::")[2] if name == "self" else name)
        elif kind == "use_as_clause":
            if text(get("alias")) != "_":
                add(plain(get("path")), text(get("alias")))
        elif kind == "scoped_use_list":
            path = plain(get("path")) if get("path") else ""
            self.use(get("list"), f"{start}::{path}" if start and path else start or path, scope)
        elif kind == "use_list":
            for item in named(node):
                self.use(item, start, scope)
        elif kind == "use_wildcard":
            inside = next(iter(named(node)), None)
            path = plain(inside) if inside else ""
            path = f"{start}::{path}" if start and path else start or path
            if path:
                self.out.globs.append((scope.module, scope.ref(path)))

    @staticmethod
    def visibility(node) -> str:
        # pub(crate) and pub(super) count as public: other modules can use them
        return "public" if child(node, "visibility_modifier") else "private"

    def type_item(self, node, scope: Scope):
        form = TYPES[node.type]
        name = text(node.child_by_field_name("name"))
        decl = f.TypeDecl(f"{scope.names or scope.module}::{name}", name, form,
                          line(node.child_by_field_name("name")), scope.module, None, self.visibility(node),
                          last_line(node))
        self.out.types.append(decl)
        inner = replace(self.with_generics(node, scope), owner=decl)
        body = node.child_by_field_name("body")
        if form == "trait":
            for bound in self.bounds(node.child_by_field_name("bounds"), inner):
                self.out.heritage.append(f.Heritage(decl, bound, "inherits"))
            for item in named(body):
                if item.type in ("function_item", "function_signature_item"):
                    self.function(item, inner, in_trait=True)
        elif form == "enum":
            for item in named(body):
                if item.type != "enum_variant":
                    continue
                inside, kind = item.child_by_field_name("body"), None
                if inside:
                    nodes = [c.child_by_field_name("type") if c.type == "field_declaration" else c
                             for c in named(inside) if c.type not in ("visibility_modifier", "attribute_item")]
                    kind = f.Type(re.sub(r",? ?([)}])$", lambda m: " }" if m[1] == "}" else ")",
                                         squeeze(text(inside))),
                                  parts=tuple(self.type(c, inner) for c in nodes))
                name_node = item.child_by_field_name("name")
                self.out.fields.append(f.FieldDecl(decl, text(name_node), line(name_node), "public", kind, last_line(item)))
        elif body is not None and body.type == "field_declaration_list":
            for item in named(body):
                if item.type == "field_declaration":
                    name_node = item.child_by_field_name("name")
                    self.out.fields.append(f.FieldDecl(
                        decl, text(name_node), line(name_node), self.visibility(item),
                        self.type(item.child_by_field_name("type"), inner), last_line(item)))
        elif body is not None:  # struct Name(A, pub B);
            public, count = "private", 0
            for item in named(body):
                if item.type == "visibility_modifier":
                    public = "public"
                elif item.type != "attribute_item":
                    self.out.fields.append(f.FieldDecl(decl, str(count), line(item), public, self.type(item, inner),
                                                       last_line(item)))
                    public, count = "private", count + 1

    def impl(self, node, scope: Scope):
        inner = self.with_generics(node, scope)
        owner = self.type(node.child_by_field_name("type"), inner)
        inner = replace(inner, owner=owner)
        trait, marker = node.child_by_field_name("trait"), ""
        if trait is not None:
            if not child(node, "!"):
                self.out.heritage.append(f.Heritage(owner, self.type(trait, inner), "implements"))
            shown = squeeze(text(trait))
            head = re.match(r"[^<]*", shown)[0]
            marker = head.rpartition("::")[2] + shown[len(head):]
        for item in named(node.child_by_field_name("body")) if node.child_by_field_name("body") else ():
            if item.type == "function_item":
                self.function(item, inner, trait=marker)

    def function(self, node, scope: Scope, trait: str = "", in_trait: bool = False):
        name = node.child_by_field_name("name")
        inner = self.with_generics(node, scope)
        params, has_self = [], False
        for item in named(node.child_by_field_name("parameters")):
            if item.type == "self_parameter":
                has_self = True
            elif item.type == "parameter":
                pattern = item.child_by_field_name("pattern")
                kind = self.type(item.child_by_field_name("type"), inner)
                has_self = has_self or text(pattern) == "self"
                if text(pattern) != "self":
                    params.append(f.Param(squeeze(text(pattern)), kind))
            elif item.type == "variadic_parameter":
                params.append(f.Param(None, f.Type("...")))
        body = node.child_by_field_name("body")
        returns = node.child_by_field_name("return_type")
        method = scope.owner is not None
        around = scope.names or scope.module
        decl = f.FuncDecl(
            name=text(name), line=line(name), role="definition" if body else "declaration",
            params=params, owner=scope.owner, namespace=around, trait=trait,
            returns=self.type(returns, inner) if returns else None,
            visibility="public" if in_trait or trait else self.visibility(node),
            virtual=in_trait and has_self, abstract=in_trait and body is None,
            static=method and not has_self, end=last_line(node))
        if body:
            # What's declared inside the function belongs to it, not to the type around it
            inside = replace(inner, names=f"{around}::{text(name)}")
            out = []
            for param in node.child_by_field_name("parameters").named_children:
                pattern = param.child_by_field_name("pattern")
                if pattern is not None and pattern.type != "identifier":
                    self.bind(pattern, None, None, inside, out)
            self.block(body, inside, out)
            decl.body = out
        self.out.functions.append(decl)

    # ---- bodies

    def block(self, node, scope: Scope, out: list) -> f.Expr:
        inside, result = [], f.Unknown()
        bare = replace(scope, owner=None)
        for item in named(node):
            if item.type in ("label", "attribute_item"):
                continue
            if self.item(item, bare):
                continue
            result = self.expression(item, scope, inside)
        # What a block gives can depend on its own variables, so only simple results are kept
        out.append(f.Block(inside))
        return result if isinstance(result, (f.Typed, f.This)) else f.Unknown()

    def branch(self, node, scope: Scope) -> list:
        out = []
        if node is not None:
            self.expression(node, scope, out)
        return out

    def bind(self, pattern, kind: f.Type | None, value: f.Expr | None, scope: Scope, out: list):
        """The variables a pattern creates."""
        while pattern.type in ("mut_pattern", "ref_pattern", "reference_pattern", "match_pattern") and named(pattern):
            inside = [c for c in named(pattern) if c.type != "mutable_specifier"]
            pattern = inside[0] if pattern.type == "match_pattern" else inside[-1]
        if pattern.type == "identifier":
            out.append(f.Bind(text(pattern), kind, value))
        elif pattern.type == "tuple_struct_pattern" and value is not None \
                and text(pattern.child_by_field_name("type")) in ("Some", "Ok") and len(named(pattern)) == 2:
            self.bind(named(pattern)[1], None, f.Element(value), scope, out)
        else:
            stack = [pattern]
            while stack:
                node = stack.pop()
                if node.type in ("identifier", "shorthand_field_identifier"):
                    out.append(f.Bind(text(node)))
                skip = node.child_by_field_name("type") if "pattern" in node.type else None
                condition = node.child_by_field_name("condition") if node.type == "match_pattern" else None
                stack += [c for c in named(node) if c not in (skip, condition)]

    def shown(self, node) -> str:
        return short(node, CLOSURES, BLOCKS)

    def parts(self, node, scope: Scope, out: list):
        for item in named(node):
            self.expression(item, scope, out)

    def expression(self, node, scope: Scope, out: list) -> f.Expr:
        kind = node.type
        get = node.child_by_field_name
        if kind in ("identifier", "self"):
            name = text(node)
            return f.This() if name == "self" else f.Name(name, scope.ref(name))
        if kind == "scoped_identifier":
            return self.scoped(node, scope)
        if kind == "block":
            return self.block(node, scope, out)
        if kind in ("unsafe_block", "async_block", "const_block", "try_block"):
            return self.block(named(node)[-1], scope, out)
        if kind == "expression_statement":
            return self.expression(named(node)[0], scope, out) if named(node) else f.Unknown()
        if kind == "let_declaration":
            self.let(node, scope, out)
            return f.Unknown()
        if kind in ("parenthesized_expression", "reference_expression", "unary_expression"):
            found = f.Unknown()
            for item in named(node):
                if item.type != "mutable_specifier":
                    found = self.expression(item, scope, out)
            return found
        if kind == "try_expression":
            return f.Element(self.expression(named(node)[0], scope, out))
        if kind == "field_expression":
            of = self.expression(get("value"), scope, out)
            return f.Member(of, text(get("field")))
        if kind == "index_expression":
            of, *rest = named(node)
            found = self.expression(of, scope, out)
            for item in rest:
                self.expression(item, scope, out)
            # A range gives a slice of the same type, anything else gives one element
            return found if rest and rest[0].type == "range_expression" else f.Element(found)
        if kind == "call_expression":
            return self.call(node, scope, out)
        if kind == "struct_expression":
            if get("body"):
                self.parts(get("body"), scope, out)
            return f.Typed(self.type(get("name"), scope))
        if kind == "field_initializer":
            self.expression(get("value"), scope, out)
            return f.Unknown()
        if kind == "type_cast_expression":
            self.expression(get("value"), scope, out)
            return f.Typed(self.type(get("type"), scope))
        if kind == "if_expression":
            before = []
            self.expression(get("condition"), scope, before)
            other = get("alternative")
            before.append(f.If(line(node), squeeze(text(get("condition"))),
                               self.branch(get("consequence"), scope),
                               self.branch(named(other)[0], scope) if other else None))
            out.append(f.Block(before))
            return f.Unknown()
        if kind == "let_condition":
            value = self.expression(get("value"), scope, out)
            self.bind(get("pattern"), None, value, scope, out)
            return f.Unknown()
        if kind == "match_expression":
            value = self.expression(get("value"), scope, out)
            cases = []
            for arm in named(get("body")):
                if arm.type != "match_arm":
                    continue
                inside, pattern = [], arm.child_by_field_name("pattern")
                self.bind(pattern, None, value, scope, inside)
                if pattern.child_by_field_name("condition"):
                    self.expression(pattern.child_by_field_name("condition"), scope, inside)
                self.expression(arm.child_by_field_name("value"), scope, inside)
                cases.append((squeeze(text(pattern)), inside))
            out.append(f.Switch(line(node), self.shown(get("value")), cases))
            return f.Unknown()
        if kind == "for_expression":
            over = self.expression(get("value"), scope, out)
            inside = []
            self.bind(get("pattern"), None, f.Element(over), scope, inside)
            inside += self.branch(get("body"), scope)
            out.append(f.Loop(line(node), until(node, get("body")), inside))
            return f.Unknown()
        if kind in ("while_expression", "loop_expression"):
            inside = []
            if get("condition"):
                self.expression(get("condition"), scope, inside)
            inside += self.branch(get("body"), scope)
            out.append(f.Loop(line(node), until(node, get("body")), inside))
            return f.Unknown()
        if kind == "closure_expression":
            inside = []
            for item in named(get("parameters")):
                pattern = item.child_by_field_name("pattern") if item.type == "parameter" else item
                stated = item.child_by_field_name("type") if item.type == "parameter" else None
                self.bind(pattern, self.type(stated, scope) if stated else None, None, scope, inside)
            inside += self.branch(get("body"), scope)
            out.append(f.Closure(line(node), until(node, get("body")), inside))
            return f.Unknown()
        if kind == "return_expression":
            value = next(iter(named(node)), None)
            if value is not None:
                self.expression(value, scope, out)
            out.append(f.Return(line(node), self.shown(value) if value is not None else None))
            return f.Unknown()
        if kind in ("macro_invocation", "attribute_item", "label", "lifetime") or kind.endswith("_literal"):
            return f.Unknown()  # macros are read as plain text
        self.parts(node, scope, out)
        return f.Unknown()

    def let(self, node, scope: Scope, out: list):
        get = node.child_by_field_name
        value = self.expression(get("value"), scope, out) if get("value") else None
        if get("alternative"):
            shown = until(node, get("alternative")).removesuffix("else").strip()
            out.append(f.If(line(node), shown, [], self.branch(get("alternative"), scope)))
        kind = self.type(get("type"), scope) if get("type") and "_" not in text(get("type")) else None
        self.bind(get("pattern"), kind, value, scope, out)

    def scoped(self, node, scope: Scope) -> f.Expr:
        name, path = text(node.child_by_field_name("name")), node.child_by_field_name("path")
        if path is None:
            return f.Name(name, f.Ref(name, (name,)))
        if path.type == "bracketed_type":
            inside = named(path)[0]
            if inside.type == "qualified_type":  # <T as Trait>::name
                kind = self.type(inside.child_by_field_name("type"), scope)
                if kind.bounds is not None:
                    kind = self.type(inside.child_by_field_name("alias"), scope)
            else:
                kind = self.type(inside, scope)
            return f.Scoped(kind, name, f.Ref(name, ()))
        shown = plain(path)
        full = f"{shown}::{name}"
        if shown == "Self":
            return f.Scoped(f.Type("Self", is_self=True), name, f.Ref(full, ()))
        if path.type == "generic_type":
            return f.Scoped(self.type(path, scope), name, scope.ref(full))
        bounds = scope.generic(shown)
        kind = f.Type(shown, bounds=bounds) if bounds is not None else f.Type(shown, ref=scope.ref(shown))
        if shown.startswith("Self::"):
            kind = f.Type(shown)
        return f.Scoped(kind, name, scope.ref(full))

    def call(self, node, scope: Scope, out: list) -> f.Expr:
        func, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        inner = func.child_by_field_name("function") if func.type == "generic_function" else func
        name = plain(inner).rpartition("::")[2] if inner.type in ("identifier", "scoped_identifier") else ""
        if name[:1].isupper():
            # Some(x), Reading::Celsius(x) and StationId(x) make a value. They don't call anything.
            made = [self.expression(item, scope, out) for item in named(args)]
            if name in ("Some", "Ok") and made and isinstance(made[0], f.Typed):
                held = made[0].type
                return f.Typed(f.Type(f"{name}({held.text})", parts=(held,), element=held))
            path = inner.child_by_field_name("path") if inner.type == "scoped_identifier" else None
            owner = plain(path) if path else ""
            if owner.rpartition("::")[2][:1].isupper():  # a variant, so its type is the enum
                return f.Typed(self.type(path, scope) if owner != "Self" else f.Type("Self", is_self=True))
            if name == "Self":
                return f.Typed(f.Type("Self", is_self=True))
            return f.Typed(f.Type(plain(inner), ref=scope.ref(plain(inner))))
        target = self.expression(inner, scope, out)
        made = [self.expression(item, scope, out) for item in named(args)]
        call = f.Call(target)
        out.append(f.CallStep(line(node), self.shown(node), call))
        if name == "new" and plain(inner).split("::")[-2:-1][0] in ("Box", "Rc", "Arc", "Mutex", "RefCell", "RwLock") \
                and len(made) == 1:
            return made[0] if isinstance(made[0], (f.Typed, f.Call)) and \
                plain(inner).split("::")[-2] == "Box" else call
        return call


class Rust(f.Language):
    name = "rust"
    extensions = (".rs",)
    project_files = ("Cargo.toml",)
    virtual_why = "trait method, any type with this trait may run"
    library = {
        **dict.fromkeys(("iter", "iter_mut", "into_iter", "as_ref", "as_mut", "as_deref", "as_deref_mut", "get",
                         "get_mut", "first", "last", "first_mut", "last_mut", "next", "pop", "pop_front", "pop_back",
                         "lock", "read", "write", "clone", "cloned", "copied", "by_ref", "rev", "skip", "take",
                         "peekable", "peek", "ok", "map_err", "front", "back", "to_vec", "values", "values_mut",
                         "as_slice", "as_mut_slice", "drain", "with_context", "context", "to_owned", "chain",
                         "filter", "step_by", "or_else"), "same"),
        **dict.fromkeys(("unwrap", "expect", "unwrap_or", "unwrap_or_else", "unwrap_or_default", "borrow",
                         "borrow_mut", "get_or_insert_with"), "element"),
    }

    def __init__(self):
        self.parser = get_parser("rust")

    def prepare(self, project: str, project_files: dict[str, bytes], paths: list[str]) -> None:
        """Work out which folder each crate's modules start in."""
        self.roots: dict[str, tuple[str, str]] = {}  # folder -> (crate name, file its modules start from)
        self.packages: dict[str, str] = {}
        known = set(paths)
        for path in sorted(project_files):
            try:
                data = tomllib.loads(project_files[path].decode())
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                continue
            package = data.get("package", {}).get("name")
            if not package:
                continue
            folder = PurePosixPath(path).parent
            crate = package.replace("-", "_")
            self.packages[str(folder)] = crate
            library = data.get("lib", {})
            starts = [(library.get("path", "src/lib.rs"), library.get("name", crate)), ("src/main.rs", crate)]
            starts += [(b["path"], b.get("name", crate)) for b in data.get("bin", []) if "path" in b]
            for start, name in starts:
                start = str(folder / start)
                if start in known:
                    self.roots.setdefault(str(PurePosixPath(start).parent), (name.replace("-", "_"), start))
        self.starts = {start for _, start in self.roots.values()}
        self.project = re.sub(r"\W", "_", project)

    def module(self, path: str) -> str:
        """The crate and module path of a file. It follows the folders."""
        here = PurePosixPath(path)
        folder = here.parent
        while True:
            root = self.roots.get(str(folder))
            # src/bin/tool.rs is a crate of its own
            if root and here.relative_to(folder).parts[0] != "bin":
                crate, start = root[0], folder
                break
            if str(folder) in self.packages:
                crate, start = self.packages[str(folder)], folder
                break
            if folder == folder.parent:
                crate, start = self.project, folder
                break
            folder = folder.parent
        parts = list(here.relative_to(start).with_suffix("").parts)
        if parts[-1] == "mod" or (len(parts) == 1 and parts[0] in ("lib", "main")) or path in self.starts:
            parts.pop()
        return "::".join([crate, *(p.replace("-", "_") for p in parts)])

    def read(self, path: str, source: bytes) -> f.FileFacts:
        root = self.parser.parse(source).root_node
        reader = Reader()
        reader.out.parse_errors = count_errors(root)
        reader.items(root, Scope(self.module(path)))
        return reader.out


LANGUAGE = Rust
