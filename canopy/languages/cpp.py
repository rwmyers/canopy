"""C++, and C read as if it were C++."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from tree_sitter_language_pack import get_parser

from .. import facts as f
from ..syntax import LONGEST, child, count_errors, last_line, line, named, short, squeeze, text, until

ANONYMOUS = "(anonymous)"
CLASSES = {"class_specifier": "class", "struct_specifier": "struct", "union_specifier": "union",
           "enum_specifier": "enum"}
TYPE_NAMES = ("type_identifier", "qualified_identifier", "template_type")
POINTERS = ("pointer_declarator", "reference_declarator", "abstract_pointer_declarator",
            "abstract_reference_declarator")
ARRAYS = ("array_declarator", "abstract_array_declarator")
FUNCTIONS = ("function_declarator", "abstract_function_declarator")
SMART = {"unique_ptr", "shared_ptr", "weak_ptr", "reference_wrapper"}
SMART_METHODS = frozenset({"get", "reset", "release", "swap", "lock", "use_count", "expired"})
# Library types that hold values of their last type argument, or of the first one
HOLDS_LAST = {"map", "unordered_map", "multimap", "unordered_multimap"}
HOLDS_FIRST = {"vector", "array", "list", "deque", "set", "unordered_set", "queue", "stack",
               "priority_queue", "optional", "span", "forward_list", "initializer_list", "atomic"}
CASTS = {"static_cast", "dynamic_cast", "reinterpret_cast", "const_cast"}
CLOSURES, BLOCKS = ("lambda_expression",), ("compound_statement",)
# Seen where a type name belongs when the code hides something behind a macro
NOT_VALUES = {"sizeof_expression", "decltype", "alignof_expression", "string_literal", "number_literal"}


@dataclass(frozen=True)
class Scope:
    names: tuple[str, ...] = ()                    # namespaces and classes, outermost first
    namespace: str = ""
    owner: f.TypeDecl | None = None
    generics: frozenset[str] = frozenset()
    using: tuple[str, ...] = ()                    # namespaces opened with `using namespace`
    aliases: tuple[tuple[str, str], ...] = ()      # names brought in with `using a::b`

    def inside(self, name: str, **changes) -> Scope:
        return replace(self, names=(*self.names, *name.split("::")), **changes)

    def candidates(self, name: str) -> tuple[str, ...]:
        if name.startswith("::"):
            return (name[2:],)
        first, _, rest = name.partition("::")
        for short_name, full in self.aliases:
            if short_name == first:
                name = f"{full}::{rest}" if rest else full
                break
        found = []
        for depth in range(len(self.names), -1, -1):
            start = "".join(n + "::" for n in self.names[:depth])
            found.append(start + name)
            if not start.endswith(ANONYMOUS + "::"):
                found.append(f"{start}{ANONYMOUS}::{name}")
            found += [f"{start}{space}::{name}" for space in self.using]
        return tuple(dict.fromkeys(found))

    def ref(self, name: str) -> f.Ref:
        return f.Ref(name.removeprefix("::"), self.candidates(name), loose=True)


def plain(node) -> str:
    """A name without its template arguments."""
    if node.type in ("template_type", "template_function", "template_method"):
        return plain(node.child_by_field_name("name"))
    if node.type == "qualified_identifier":
        scope, name = node.child_by_field_name("scope"), node.child_by_field_name("name")
        return (plain(scope) if scope else "") + "::" + plain(name)
    if node.type == "dependent_name":
        return plain(named(node)[-1])
    return squeeze(text(node))


def last(node):
    while node.type == "qualified_identifier":
        node = node.child_by_field_name("name")
    return node


@dataclass
class Declared:
    """What a declarator says: the name, and what wraps the type."""
    name: object = None                      # the node that holds the name
    marks: str = ""                          # such as "*" or "&", in source order
    function: object = None                  # the function_declarator, if it declares a function
    pointers: int = 0
    arrays: int = 0
    callback: str = ""                       # the type of a function pointer, after its result


def unwrap(node) -> Declared:
    out = Declared()
    while node is not None:
        kind = node.type
        inner = node.child_by_field_name("declarator")
        if kind in POINTERS:
            sign = child(node, "*", "&", "&&")
            quals = "".join(" " + text(c) for c in node.children if c.type == "type_qualifier")
            out.marks += text(sign) + quals if sign else quals
            out.pointers += 1
            inner = inner or next((c for c in reversed(named(node)) if c.type != "type_qualifier"
                                   and c.type != "ms_call_modifier"), None)
        elif kind in ARRAYS:
            size = node.child_by_field_name("size")
            out.arrays += 1
            out.marks += f"[{squeeze(text(size)) if size else ''}]"
        elif kind in FUNCTIONS:
            hidden = inner if inner is not None and inner.type in (
                "parenthesized_declarator", "abstract_parenthesized_declarator") else None
            inside = unwrap(named(hidden)[-1]) if hidden and named(hidden) else None
            if inside and inside.pointers:
                out.callback = f"({inside.marks}){squeeze(text(node.child_by_field_name('parameters')))}"
                out.name = inside.name
                return out
            out.function = node
            if inside:
                out.name = inside.name
                return out
        elif kind == "init_declarator":
            pass
        elif kind in ("parenthesized_declarator", "attributed_declarator", "variadic_declarator"):
            inner = inner or next(iter(named(node)), None)
        elif kind == "abstract_parenthesized_declarator":
            inner = next(iter(named(node)), None)
        else:
            out.name = node
            return out
        node = inner
    return out


class Reader:
    """Reads one file."""

    def __init__(self):
        self.out = f.FileFacts()

    # ---- types

    def base_type(self, node, scope: Scope) -> f.Type:
        """The type named by a specifier, without pointers or qualifiers."""
        shown = squeeze(text(node))
        if node.type == "type_descriptor":
            return self.described(node, scope)
        if node.type in CLASSES:
            name = node.child_by_field_name("name")
            return self.base_type(name, scope) if name else f.Type(shown)
        if node.type in ("dependent_type", "elaborated_type_specifier") and named(node):
            return replace(self.base_type(named(node)[-1], scope), text=shown)
        if node.type not in TYPE_NAMES:
            return f.Type(shown)
        name = plain(node)
        if name in scope.generics:
            return f.Type(shown, bounds=())
        args = ()
        tail = last(node)
        if tail.type == "template_type":
            args = tuple(self.described(c, scope) for c in named(tail.child_by_field_name("arguments"))
                         if c.type == "type_descriptor")
        bare = name.rpartition("::")[2]
        if name.startswith("std::") or "::" not in name:
            if args and bare in SMART:
                return f.Type(shown, parts=args, through=args[0], hides=SMART_METHODS)
            if args and bare in HOLDS_LAST | HOLDS_FIRST:
                holds = args[-1] if bare in HOLDS_LAST else args[0]
                return f.Type(shown, parts=args, element=holds,
                              ref=None if name.startswith("std::") else scope.ref(name))
        if name.startswith("std::"):
            return f.Type(shown, parts=args)
        return f.Type(shown, ref=scope.ref(name), parts=args)

    def described(self, node, scope: Scope) -> f.Type:
        """The type in a type_descriptor, such as a template argument or a cast."""
        kind = node.child_by_field_name("type")
        if kind is None:
            return f.Type(squeeze(text(node)))
        return self.full_type(node, kind, unwrap(node.child_by_field_name("declarator")), scope)

    def full_type(self, node, kind, declared: Declared, scope: Scope) -> f.Type:
        """A type with its qualifiers and pointers. `node` holds the qualifiers."""
        base = self.base_type(kind, scope)
        before = " ".join(text(c) for c in node.children
                          if c.type == "type_qualifier" and c.start_byte < kind.start_byte
                          and text(c) in ("const", "volatile"))
        after = "".join(" " + text(c) for c in node.children
                        if c.type == "type_qualifier" and c.start_byte > kind.start_byte
                        and text(c) in ("const", "volatile"))
        shown = (before + " " if before else "") + base.text + after
        if declared.callback:
            return f.Type(f"{shown}{declared.marks} {declared.callback}")
        shown += declared.marks
        if declared.function is not None and declared.name is None:
            return f.Type(shown + squeeze(text(declared.function.child_by_field_name("parameters"))))
        if declared.arrays:
            return f.Type(shown, parts=(base,), element=base)
        if declared.pointers:
            # Indexing or looping over a pointer gives what it points to
            return f.Type(shown, parts=(base,), through=base)
        return replace(base, text=shown)

    @staticmethod
    def is_auto(kind) -> bool:
        return kind.type in ("placeholder_type_specifier", "auto", "decltype")

    # ---- declarations

    def declarations(self, node, scope: Scope, visibility: str | None = None):
        """Read everything declared directly inside a node."""
        for item in named(node):
            if item.type == "access_specifier":
                visibility = text(item).split()[0].rstrip(":")
                continue
            scope = self.declaration(item, scope, visibility) or scope
        return scope

    def declaration(self, node, scope: Scope, visibility: str | None) -> Scope | None:
        kind = node.type
        if kind == "namespace_definition":
            name = node.child_by_field_name("name")
            inner = scope.inside(plain(name) if name else ANONYMOUS)
            inner = replace(inner, namespace="::".join(inner.names))
            self.declarations(node.child_by_field_name("body"), inner)
        elif kind == "using_declaration":
            return self.using(node, scope)
        elif kind in ("alias_declaration", "type_definition"):
            self.alias(node, scope, visibility)
        elif kind == "template_declaration":
            names = set()
            for item in named(node.child_by_field_name("parameters")):
                names |= {text(c) for c in named(item) if c.type == "type_identifier"
                          and "type_parameter" in item.type}
                if item.type == "template_template_parameter_declaration":
                    names |= {text(c) for c in named(item)[-1:]}
            inner = replace(scope, generics=scope.generics | names)
            for item in named(node):
                if item.type != "template_parameter_list":
                    self.declaration(item, inner, visibility)
        elif kind in CLASSES:
            self.class_(node, scope, visibility)
        elif kind == "function_definition":
            self.function(node, scope, visibility)
        elif kind in ("declaration", "field_declaration"):
            self.members(node, scope, visibility)
        elif kind in ("friend_declaration", "template_instantiation", "preproc_def",
                      "preproc_function_def", "preproc_include", "static_assert_declaration"):
            pass
        elif kind.startswith("preproc_") or kind in ("linkage_specification", "declaration_list", "ERROR"):
            # Both sides of an #if are read
            inside = node.child_by_field_name("body") if kind == "linkage_specification" else node
            if inside.type in ("declaration", "function_definition"):
                self.declaration(inside, scope, visibility)
            else:
                return self.declarations(inside, scope, visibility)
        return None

    def using(self, node, scope: Scope) -> Scope:
        target = named(node)[-1]
        if child(node, "namespace"):
            return replace(scope, using=(*scope.using, plain(target).removeprefix("::")))
        full = plain(target)
        return replace(scope, aliases=(*scope.aliases, (full.rpartition("::")[2], full)))

    def alias(self, node, scope: Scope, visibility: str | None):
        kind = node.child_by_field_name("type")
        if node.type == "alias_declaration":
            name = text(node.child_by_field_name("name"))
            self.out.type_aliases["::".join([*scope.names, name])] = self.described(kind, scope)
            return
        nameless = kind.type in CLASSES and not kind.child_by_field_name("name")
        declarators = node.children_by_field_name("declarator")
        if kind.type in CLASSES:
            # typedef struct { ... } Name;
            name = plain(unwrap(declarators[0]).name) if nameless and declarators else None
            self.class_(kind, scope, visibility, name)
            if nameless:
                return
        for item in declarators:
            declared = unwrap(item)
            if declared.name is not None and text(declared.name) != plain(kind):
                full = "::".join([*scope.names, text(declared.name)])
                self.out.type_aliases[full] = self.full_type(node, kind, declared, scope)

    def class_(self, node, scope: Scope, visibility: str | None, name: str | None = None) -> f.TypeDecl | None:
        body = node.child_by_field_name("body")
        if body is None:
            return None  # a forward declaration
        named_by = node.child_by_field_name("name")
        if named_by:
            name = squeeze(text(named_by))
        form = CLASSES[node.type]
        inner = scope
        if name is None:
            if form == "enum" or scope.owner is None:
                name = f"(anonymous {form})"
            else:
                # The members of a nameless struct or union belong to the class around it
                self.declarations(body, scope, visibility)
                return None
        full = "::".join([*scope.names, name])
        if "::" in name:  # class Outer::Inner { ... }
            name = name.rpartition("::")[2]
        decl = f.TypeDecl(full, name, form, line(named_by or node), scope.namespace, scope.owner,
                          visibility if scope.owner else None, last_line(node))
        self.out.types.append(decl)
        inner = replace(scope.inside(full.removeprefix("::".join(scope.names)).removeprefix("::")), owner=decl)
        bases = child(node, "base_class_clause")
        if bases and form != "enum":
            for item in named(bases):
                if item.type in TYPE_NAMES:
                    self.out.heritage.append(f.Heritage(decl, self.base_type(item, scope), "inherits"))
        if form == "enum":
            for item in named(body):
                if item.type == "enumerator":
                    self.out.fields.append(f.FieldDecl(
                        decl, text(item.child_by_field_name("name")), line(item), end=last_line(item)))
        else:
            self.declarations(body, inner, "private" if form == "class" else "public")
        return decl

    def members(self, node, scope: Scope, visibility: str | None):
        """Fields, method declarations and variables. One statement can hold several."""
        kind = node.child_by_field_name("type")
        words = {text(c) for c in node.children if c.type in ("storage_class_specifier", "virtual", "type_qualifier")}
        declarators = node.children_by_field_name("declarator")
        if kind is not None and kind.type in CLASSES and kind.child_by_field_name("body"):
            name = None
            if not kind.child_by_field_name("name") and declarators:
                name = f"(type of {plain(unwrap(declarators[0]).name)})"
            made = self.class_(kind, scope, visibility, name)
            if name and made:
                for item in declarators:
                    declared = unwrap(item)
                    shown = f.Type(f"{made.form} {{…}}{declared.marks}", ref=f.Ref(name, (made.full,)))
                    self.variable(declared, shown, scope, visibility, item)
                return
        for item in declarators:
            declared = unwrap(item)
            if declared.name is None:
                continue
            if declared.function is not None or declared.name.type == "operator_cast":
                self.function(node, scope, visibility, item)
            elif kind is not None and "extern" not in words:
                self.variable(declared, self.full_type(node, kind, declared, scope), scope, visibility, item)

    def variable(self, declared: Declared, kind: f.Type, scope: Scope, visibility, node):
        name = declared.name
        if scope.owner is not None:
            if name.type in ("field_identifier", "identifier"):
                self.out.fields.append(f.FieldDecl(
                    scope.owner, text(name), line(name), visibility or "public", kind,
                    last_line(node)))
        elif name.type == "identifier":
            self.out.variables["::".join([*scope.names, text(name)])] = kind

    def function(self, node, scope: Scope, visibility: str | None, declarator=None):
        declarator = declarator or node.child_by_field_name("declarator")
        declared = unwrap(declarator)
        head = declared.function
        name = declared.name
        if name is None:
            return
        if name.type == "qualified_identifier" and last(name).type == "operator_cast":
            head = None
        if head is None:
            cast = last(name)
            if cast.type != "operator_cast":
                return
            inside = cast.child_by_field_name("declarator")
            head = unwrap(inside).function
            result = cast.child_by_field_name("type")
            shown = "operator " + squeeze(text(result))
        else:
            result = node.child_by_field_name("type")
            shown = plain(last(name))
        if head is None:
            return
        owner, qualifier = scope.owner, ""
        if name.type == "qualified_identifier":
            qualifier = plain(name).removesuffix("::" + plain(last(name)))
            owner = f.Type(qualifier, ref=scope.ref(qualifier))
        inner = scope
        if qualifier:
            # Inside A::B::f, names are looked up in A::B and A first
            inner = scope.inside(qualifier.removeprefix("::"), owner=None)
        body = node.child_by_field_name("body")
        words = {text(c) for c in node.children if c.type in ("storage_class_specifier", "virtual")}
        endings = {text(c) for c in head.children if c.type == "virtual_specifier"}
        ends = squeeze(text(node))
        pure = body is None and re.search(r"=\s*0\s*;?$", ends) is not None and "virtual" in words
        default = child(node, "default_method_clause") is not None or re.search(r"=\s*default\s*;?$", ends)
        returns = None
        trailing = child(head, "trailing_return_type")
        if trailing:
            returns = self.described(named(trailing)[0], inner)
        elif result is not None:
            returns = self.full_type(node, result, replace(declared, name=name, function=None), inner)
        params = self.params(head, inner)
        const = any(c.type == "type_qualifier" and text(c) == "const" for c in head.children)
        self.out.functions.append(f.FuncDecl(
            name=shown, line=line(name),
            role="definition" if body or default else "declaration",
            params=params, owner=owner, namespace=scope.namespace, suffix=" const" if const else "",
            returns=returns, visibility=visibility if scope.owner else None,
            virtual="virtual" in words or bool(endings), abstract=pure,
            static="static" in words and scope.owner is not None,
            signature=tuple(self.signature(p.type) for p in params),
            body=self.body(node, body, inner) if body else None, end=last_line(node)))

    def params(self, head, scope: Scope) -> list[f.Param]:
        out = []
        for item in head.child_by_field_name("parameters").children:
            if item.type == "...":
                out.append(f.Param(None, f.Type("...")))
            elif item.type in ("parameter_declaration", "optional_parameter_declaration",
                               "variadic_parameter_declaration"):
                kind = item.child_by_field_name("type")
                if kind is None:
                    continue
                declared = unwrap(item.child_by_field_name("declarator"))
                shown = self.full_type(item, kind, declared, scope)
                if item.type.startswith("variadic"):
                    shown = replace(shown, text=shown.text + "...")
                out.append(f.Param(text(declared.name) if declared.name else None, shown))
        if len(out) == 1 and out[0].name is None and out[0].type.text == "void":
            return []
        return out

    @staticmethod
    def signature(kind: f.Type) -> str:
        """A parameter type without what may differ between a declaration and its definition."""
        value = re.sub(r"\b\w+::", "", kind.text)
        if not re.search(r"[*&\[(]", value):
            value = re.sub(r"\b(const|volatile)\b ?", "", value)
        return re.sub(r"\[\w*\]", "*", value).replace(" ", "")

    # ---- bodies

    def body(self, function, node, scope: Scope) -> list:
        out = []
        for item in named(function):
            if item.type == "field_initializer_list":
                for entry in named(item):
                    for value in named(entry)[1:]:
                        self.parts(value, scope, out)
        self.statement(node, scope, out)
        return out

    def block(self, node, scope: Scope) -> list:
        out = []
        if node is not None:
            self.statement(node, scope, out)
        return out

    def statement(self, node, scope: Scope, out: list):
        kind = node.type
        get = node.child_by_field_name
        if kind == "compound_statement":
            inside = []
            for item in named(node):
                if item.type == "using_declaration":
                    scope = self.using(item, scope)
                elif item.type in ("alias_declaration", "type_definition"):
                    self.alias(item, scope, None)
                else:
                    self.statement(item, scope, inside)
            out.append(f.Block(inside))
        elif kind == "declaration":
            self.local(node, scope, out)
        elif kind in CLASSES:
            self.class_(node, replace(scope, owner=None), None)
        elif kind == "if_statement":
            before = []
            shown = self.condition(get("condition"), scope, before)
            other = get("alternative")
            otherwise = None
            if other is not None:
                otherwise = self.block(named(other)[-1] if other.type == "else_clause" and named(other) else other, scope)
            before.append(f.If(line(node), shown, self.block(get("consequence"), scope), otherwise))
            out.append(f.Block(before))
        elif kind == "for_statement":
            before, inside = [], []
            if get("initializer"):
                self.statement(get("initializer"), scope, before)
            if get("condition"):
                self.expression(get("condition"), scope, inside)
            inside += self.block(get("body"), scope)
            if get("update"):
                self.expression(get("update"), scope, inside)
            before.append(f.Loop(line(node), until(node, get("body")), inside))
            out.append(f.Block(before))
        elif kind == "for_range_loop":
            before = []
            if get("initializer"):
                self.statement(get("initializer"), scope, before)
            over = self.expression(get("right"), scope, before)
            declared = unwrap(get("declarator"))
            inside = []
            if declared.name is not None:
                if self.is_auto(get("type")):
                    inside.append(f.Bind(text(declared.name), value=f.Element(over)))
                else:
                    inside.append(f.Bind(text(declared.name), self.full_type(node, get("type"), declared, scope)))
            inside += self.block(get("body"), scope)
            before.append(f.Loop(line(node), until(node, get("body")), inside))
            out.append(f.Block(before))
        elif kind == "while_statement":
            inside = []
            self.condition(get("condition"), scope, inside)
            inside += self.block(get("body"), scope)
            out.append(f.Loop(line(node), until(node, get("body")), inside))
        elif kind == "do_statement":
            inside = self.block(get("body"), scope)
            shown = self.condition(get("condition"), scope, inside)
            out.append(f.Loop(line(node), f"do while ({shown})", inside))
        elif kind == "switch_statement":
            before = []
            shown = self.condition(get("condition"), scope, before)
            before.append(f.Switch(line(node), shown, self.cases(get("body"), scope)))
            out.append(f.Block(before))
        elif kind == "try_statement":
            handlers = []
            for item in node.children:
                if item.type == "catch_clause":
                    label = squeeze(text(item.child_by_field_name("parameters")))[1:-1].strip()
                    inside = []
                    for entry in named(item.child_by_field_name("parameters")):
                        if entry.child_by_field_name("type"):
                            declared = unwrap(entry.child_by_field_name("declarator"))
                            if declared.name is not None:
                                inside.append(f.Bind(text(declared.name), self.full_type(
                                    entry, entry.child_by_field_name("type"), declared, scope)))
                    inside += self.block(item.child_by_field_name("body"), scope)
                    handlers.append((label or "...", inside))
            out.append(f.Try(line(node), self.block(get("body"), scope), handlers))
        elif kind == "return_statement":
            value = next(iter(named(node)), None)
            if value is not None:
                self.expression(value, scope, out)
            out.append(f.Return(line(node), self.shown(value) if value is not None else None))
        elif kind.endswith("_statement") or kind.startswith("preproc_") or kind in (
                "init_statement", "else_clause", "ERROR", "attributed_statement"):
            for item in named(node):
                if item.type in ("statement_identifier", "preproc_arg", "attribute_declaration") \
                        or node.field_name_for_child(node.children.index(item)) in ("name", "path") \
                        and kind.startswith("preproc_"):
                    continue
                self.statement(item, scope, out)
        else:
            self.expression(node, scope, out)

    def cases(self, body, scope: Scope) -> list[tuple[str, list]]:
        cases, waiting = [], []
        items = [c for c in named(body)] if body is not None else []
        while items:
            item = items.pop(0)
            if item.type.startswith("preproc_"):
                items = [c for c in named(item) if c.type == "case_statement"] + items
                continue
            if item.type != "case_statement":
                continue
            value = item.child_by_field_name("value")
            waiting.append(squeeze(text(value)) if value else "default")
            rest = [c for c in named(item) if value is None or c.id != value.id]
            if not rest:
                continue  # falls through to the next label
            inside = []
            for entry in rest:
                self.statement(entry, scope, inside)
            cases.append((", ".join(waiting), inside))
            waiting = []
        if waiting:
            cases.append((", ".join(waiting), []))
        return cases

    def condition(self, node, scope: Scope, out: list) -> str:
        """Adds the calls in a condition, and returns its text without the parentheses."""
        if node is None:
            return "?"
        self.statement_or_parts(node, scope, out)
        shown = squeeze(text(node))
        return shown[1:-1].strip() if shown.startswith("(") and shown.endswith(")") else shown

    def statement_or_parts(self, node, scope, out):
        for item in named(node):
            if item.type in ("init_statement", "declaration"):
                self.statement(item, scope, out)
            else:
                self.expression(item, scope, out)

    def local(self, node, scope: Scope, out: list):
        kind = node.child_by_field_name("type")
        if kind is not None and kind.type in CLASSES and kind.child_by_field_name("body"):
            self.class_(kind, replace(scope, owner=None), None)
        # The value in `if (Foo* x = get())` sits next to its declarator
        beside = node.child_by_field_name("value")
        for item in node.children_by_field_name("declarator"):
            declared = unwrap(item)
            value = item.child_by_field_name("value") if item.type == "init_declarator" else beside
            made = self.expression(value, scope, out) if value is not None else None
            if declared.function is not None and declared.name is not None:
                # `Task task(queue);` reads the same as a function declaration.
                # Inside a body it's nearly always a variable.
                declared = replace(declared, function=None)
            if declared.name is None or kind is None:
                continue
            if declared.name.type == "structured_binding_declarator":
                for entry in named(declared.name):
                    out.append(f.Bind(text(entry)))
            elif self.is_auto(kind):
                out.append(f.Bind(text(declared.name), value=made))
            else:
                out.append(f.Bind(text(declared.name), self.full_type(node, kind, declared, scope)))
                if self.constructs(node, item):
                    self.construct(line(item), squeeze(f"{text(kind)} {text(item)}"), kind, scope, out)

    @staticmethod
    def constructs(node, item) -> bool:
        """Whether a declaration makes an object by itself: `Foo a;`, `Foo a(b);`, `Foo a{b};` or `Foo a = {b};`"""
        if any(text(c) == "extern" for c in node.children if c.type == "storage_class_specifier"):
            return False
        inner = item.child_by_field_name("declarator") if item.type in ("init_declarator", *FUNCTIONS) else item
        if inner is None or inner.type != "identifier":
            return False                                 # a pointer, reference or array
        if item.type in FUNCTIONS:
            # `Foo a(b);` could declare a function. It does if it's empty or names its parameters.
            params = named(item.child_by_field_name("parameters"))
            return bool(params) and all(p.type == "parameter_declaration" and p.child_by_field_name("declarator") is None
                                        for p in params)
        value = item.child_by_field_name("value") if item.type == "init_declarator" else None
        # After `=`, anything but a list is a call of its own or a copy
        return value is None or value.type in ("argument_list", "initializer_list")

    def construct(self, at: int, shown: str, kind, scope: Scope, out: list):
        """A call to the constructor, if the class has one."""
        shown = shown if len(shown) <= LONGEST else shown[:LONGEST - 1] + "…"
        out.append(f.CallStep(at, shown, f.New(self.base_type(kind, scope)), if_found=True))

    def shown(self, node) -> str:
        return short(node, CLOSURES, BLOCKS)

    def parts(self, node, scope: Scope, out: list):
        for item in named(node):
            self.expression(item, scope, out)

    def expression(self, node, scope: Scope, out: list) -> f.Expr:
        """Adds the calls inside an expression, and says what the expression is."""
        kind = node.type
        get = node.child_by_field_name
        if kind == "identifier":
            return f.Name(text(node), scope.ref(text(node)), implicit=True)
        if kind == "this":
            return f.This()
        if kind == "qualified_identifier":
            return self.scoped(node, scope)
        if kind in ("parenthesized_expression", "pointer_expression"):
            found = [self.expression(c, scope, out) for c in named(node)]
            return found[-1] if found else f.Unknown()
        if kind == "field_expression":
            of = self.expression(get("argument"), scope, out)
            name = get("field")
            if name.type == "qualified_identifier" or name.type == "dependent_name":
                name = last(named(name)[-1] if name.type == "dependent_name" else name)
            return f.Member(of, plain(name))
        if kind == "subscript_expression":
            of = self.expression(get("argument"), scope, out)
            for item in named(node)[1:]:
                self.parts(item, scope, out)
            return f.Element(of)
        if kind == "call_expression":
            return self.call(node, scope, out)
        if kind == "new_expression":
            if get("arguments"):
                self.parts(get("arguments"), scope, out)
            made = f.New(self.base_type(get("type"), scope))
            out.append(f.CallStep(line(node), self.shown(node), made))
            return f.Typed(made.type)
        if kind == "cast_expression":
            self.expression(get("value"), scope, out)
            return f.Typed(self.described(get("type"), scope))
        if kind == "compound_literal_expression":
            self.parts(get("value"), scope, out)
            self.construct(line(node), self.shown(node), get("type"), scope, out)
            return f.Typed(self.base_type(get("type"), scope))
        if kind == "lambda_expression":
            declarator = get("declarator")
            inside = []
            if declarator and declarator.child_by_field_name("parameters"):
                inside = [f.Bind(p.name, p.type) for p in self.params(declarator, scope) if p.name]
            inside += self.block(get("body"), scope)
            out.append(f.Closure(line(node), until(node, get("body")), inside))
            return f.Unknown()
        if kind == "conditional_expression":
            self.expression(get("condition"), scope, out)
            then, other = [], []
            for name, side in (("consequence", then), ("alternative", other)):
                if get(name):
                    result = self.expression(get(name), scope, side)
            out.append(f.If(line(node), squeeze(text(get("condition"))), then, other))
            return result
        if kind == "assignment_expression":
            found = self.expression(get("left"), scope, out)
            self.expression(get("right"), scope, out)
            return found
        if kind in NOT_VALUES:
            return f.Unknown()
        if kind == "declaration":
            self.local(node, scope, out)
            return f.Unknown()
        if kind in TYPE_NAMES or kind == "type_descriptor":
            return f.Unknown()
        self.parts(node, scope, out)
        return f.Unknown()

    def scoped(self, node, scope: Scope) -> f.Expr:
        full = plain(node)
        qualifier, _, name = full.rpartition("::")
        if not qualifier:  # ::name
            return f.Name(name, f.Ref(name, (name,)))
        kind = f.Type(qualifier, bounds=()) if qualifier in scope.generics \
            else f.Type(qualifier, ref=scope.ref(qualifier))
        return f.Scoped(kind, name, scope.ref(full), exact=True)

    def call(self, node, scope: Scope, out: list) -> f.Expr:
        func, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        if func.type == "template_function" and plain(func) in CASTS:
            self.parts(args, scope, out)
            kinds = named(func.child_by_field_name("arguments"))
            return f.Typed(self.described(kinds[0], scope)) if kinds else f.Unknown()
        if func.type == "primitive_type":
            self.parts(args, scope, out)
            return f.Unknown()
        if func.type == "template_function":
            target = f.Name(plain(func), scope.ref(plain(func)), implicit=True)
        else:
            target = self.expression(func, scope, out)
        self.parts(args, scope, out)
        made = f.Call(target)
        pointer = self.made_pointer(func, scope)
        # make_unique<Foo>(...) runs Foo's constructor
        out.append(f.CallStep(line(node), self.shown(node), f.New(pointer.type.through) if pointer else made))
        return pointer or made

    def made_pointer(self, func, scope: Scope) -> f.Expr | None:
        """std::make_unique<Foo>(...) gives a pointer to Foo."""
        tail = last(func)
        if tail.type == "template_function" and plain(tail) in ("make_unique", "make_shared"):
            kinds = [c for c in named(tail.child_by_field_name("arguments")) if c.type == "type_descriptor"]
            if kinds:
                inside = self.described(kinds[0], scope)
                return f.Typed(f.Type(f"pointer to {inside.text}", parts=(inside,), through=inside,
                                      hides=SMART_METHODS))
        return None


class Cpp(f.Language):
    name = "cpp"
    extensions = (".cpp", ".cc", ".cxx", ".c++", ".c", ".h", ".hpp", ".hh", ".hxx", ".ipp", ".inl", ".ino")
    override_is_virtual = True
    library = {"get": "same", "lock": "same", "front": "element", "back": "element", "top": "element",
               "at": "element", "value": "element", "data": "same", "load": "element"}

    def __init__(self):
        self.parser = get_parser("cpp")

    def read(self, path: str, source: bytes) -> f.FileFacts:
        root = self.parser.parse(source).root_node
        reader = Reader()
        reader.out.parse_errors = count_errors(root)
        reader.declarations(root, Scope())
        return reader.out

    def constructor(self, type_name: str) -> str:
        return re.sub(r"<.*", "", type_name)


LANGUAGE = Cpp
