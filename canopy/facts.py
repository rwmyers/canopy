"""What a language file reports about one source file.

These are plain facts, in terms every language can map to. A language file fills
them in from syntax alone, and resolve.py joins them across files into the graph.

Full names use "::" between their parts in every language.
"""

from __future__ import annotations

from dataclasses import dataclass, field


# ---- names and types

@dataclass(frozen=True)
class Ref:
    """A name as the code writes it, with the full names it could stand for."""
    text: str
    candidates: tuple[str, ...]  # tried in order, the first that exists wins
    loose: bool = False          # if none exists, accept any full name ending in `text`


@dataclass(frozen=True)
class Type:
    text: str
    ref: Ref | None = None
    parts: tuple[Type, ...] = ()              # every type written inside this one
    through: Type | None = None               # a pointer or reference leads here
    element: Type | None = None               # what looping, indexing or unwrapping gives
    bounds: tuple[Type, ...] | None = None    # a generic type, and what it has to fit
    is_self: bool = False
    hides: frozenset[str] = frozenset()       # methods the pointer itself answers


# ---- expressions, only as far as they help find out what a call reaches

class Expr:
    pass


@dataclass(frozen=True)
class Name(Expr):
    name: str
    ref: Ref | None = None
    implicit: bool = False       # may also be a member of the class the code is in


@dataclass(frozen=True)
class This(Expr):
    pass


@dataclass(frozen=True)
class Member(Expr):
    of: Expr
    name: str


@dataclass(frozen=True)
class Scoped(Expr):
    """`Type::name` or `module::name`."""
    type: Type
    name: str
    ref: Ref
    exact: bool = False          # names one method, so no subclass can run instead


@dataclass(frozen=True)
class Typed(Expr):
    """An expression whose type is written out, such as a cast."""
    type: Type


@dataclass(frozen=True)
class New(Expr):
    """Creating an object of a type that is written out."""
    type: Type


@dataclass(frozen=True)
class Element(Expr):
    of: Expr


@dataclass(frozen=True)
class Call(Expr):
    func: Expr


@dataclass(frozen=True)
class Unknown(Expr):
    pass


# ---- steps in a body

@dataclass
class CallStep:
    line: int
    text: str
    call: Expr                   # a Call or a New
    if_found: bool = False       # leave it out if no target is found


@dataclass
class If:
    line: int
    condition: str
    then: list
    otherwise: list | None = None


@dataclass
class Loop:
    line: int
    text: str
    body: list


@dataclass
class Switch:
    line: int
    on: str
    cases: list[tuple[str, list]]


@dataclass
class Try:
    line: int
    body: list
    handlers: list[tuple[str, list]]


@dataclass
class Closure:
    line: int
    text: str
    body: list


@dataclass
class Return:
    line: int
    text: str | None = None


@dataclass
class Bind:
    """Not shown in the graph: a local variable starts here."""
    name: str
    type: Type | None = None
    value: Expr | None = None


@dataclass
class Block:
    """Not shown in the graph: local variables inside end with it."""
    body: list


# ---- declarations

@dataclass(eq=False)
class TypeDecl:
    full: str
    name: str
    form: str
    line: int
    namespace: str = ""
    owner: TypeDecl | None = None
    visibility: str | None = None
    end: int = 0                           # last line


@dataclass(eq=False)
class FieldDecl:
    owner: TypeDecl
    name: str
    line: int
    visibility: str = "public"
    type: Type | None = None
    end: int = 0


@dataclass
class Param:
    name: str | None
    type: Type | None


@dataclass(eq=False)
class FuncDecl:
    name: str
    line: int
    role: str                              # declaration or definition
    params: list[Param]
    owner: TypeDecl | Type | None = None   # a Type if the owner is only named here
    namespace: str = ""                    # for functions outside a class
    trait: str = ""                        # set if the method comes from a trait
    suffix: str = ""                       # tells apart methods that differ in more than parameters
    returns: Type | None = None
    visibility: str | None = None
    virtual: bool = False
    abstract: bool = False
    static: bool = False
    signature: tuple[str, ...] | None = None  # to match a declaration with its definition
    body: list | None = None
    end: int = 0


@dataclass
class Heritage:
    """`owner` inherits from or implements `type`."""
    owner: TypeDecl | Type
    type: Type
    kind: str


@dataclass
class FileFacts:
    parse_errors: int = 0
    types: list[TypeDecl] = field(default_factory=list)
    fields: list[FieldDecl] = field(default_factory=list)
    functions: list[FuncDecl] = field(default_factory=list)
    heritage: list[Heritage] = field(default_factory=list)
    type_aliases: dict[str, Type] = field(default_factory=dict)   # full name -> type
    name_aliases: dict[str, Ref] = field(default_factory=dict)    # full name -> another name
    globs: list[tuple[str, Ref]] = field(default_factory=list)    # names in the second also exist in the first
    variables: dict[str, Type] = field(default_factory=dict)      # outside any class or function


class Language:
    """Base for the one class each language file defines, as LANGUAGE."""
    name: str
    extensions: tuple[str, ...]
    project_files: tuple[str, ...] = ()      # other files it wants to see, such as Cargo.toml
    virtual_why = "virtual method, a subclass may run instead"
    override_is_virtual = False              # overriding a virtual method makes it virtual too
    # Library methods whose result has a known relation to what they're called on:
    # "same" type, or its "element"
    library: dict[str, str] = {}

    def prepare(self, project: str, project_files: dict[str, bytes], paths: list[str]) -> None:
        """Called once per scan, before any read()."""

    def read(self, path: str, source: bytes) -> FileFacts:
        raise NotImplementedError

    def constructor(self, type_name: str) -> str | None:
        """The name of a type's constructor method, if the language has them."""
        return None
