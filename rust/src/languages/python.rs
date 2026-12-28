//! Python.
//!
//! The full name of an item starts with its file, as in `notes/store.py::Store::load`.
//! Python code often leaves types out. Where nothing in the syntax says what a value is, this
//! file says so too, and calls on it stay unknown.

use super::Scanner;
use crate::docs::{after_first, filled, unescaped};
use crate::scan::ProjectFiles;
use crate::syntax::{count_errors, every, parse, short, split_first, split_last, squeeze, until, Node, Table};
use std::collections::{BTreeSet, HashMap, HashSet};
use venation::facts::{
    Expr, FieldDecl, File, FuncDecl, Heritage, Language, Owner, Param, Ref, Relation, Step, Type, TypeDecl,
};
use venation::lookup::{Memo, Names};

const THROUGH: &[&str] = &["Optional", "Annotated", "Final", "ClassVar", "Required", "NotRequired", "ReadOnly"];
const HOLDS: &[&str] = &[
    "list", "set", "frozenset", "deque", "List", "Set", "FrozenSet", "Deque", "Iterable", "Iterator", "Sequence",
    "MutableSequence", "Collection", "Generator", "AsyncIterable", "AsyncIterator", "AsyncGenerator", "AbstractSet",
    "MutableSet", "KeysView", "ValuesView",
];
const MAPS: &[&str] = &["dict", "Dict", "Mapping", "MutableMapping", "defaultdict", "DefaultDict", "OrderedDict"];
const INNER: &[&str] = &["function_definition", "class_definition", "lambda"];
/// These get the class without a decorator
const ON_CLASS: &[&str] = &["__new__", "__init_subclass__", "__class_getitem__"];
/// These may hold declarations
const NESTED: &[&str] = &[
    "if_statement", "elif_clause", "else_clause", "try_statement", "except_clause", "finally_clause",
    "with_statement", "block",
];

/// a.b.c as "a::b::c", or None if it's anything but names and dots.
fn dotted(node: Node) -> Option<String> {
    match node.kind() {
        "identifier" => Some(node.text()),
        "dotted_name" => Some(node.named().into_iter().map(Node::text).collect::<Vec<_>>().join("::")),
        "attribute" => {
            let start = dotted(node.get("object")?)?;
            Some(if start.is_empty() { start } else { format!("{start}::{}", text_of(node.get("attribute"))) })
        }
        _ => None,
    }
}

fn text_of(node: Option<Node>) -> String {
    node.map_or_else(String::new, Node::text)
}

fn named_in(node: Option<Node>) -> Vec<Node> {
    node.map_or_else(Vec::new, Node::named)
}

fn is_name(node: &Node) -> bool {
    node.kind() == "identifier"
}

/// The part after the last dot.
fn last_part(text: &str) -> &str {
    text.rsplit('.').next().unwrap_or(text)
}

fn visibility(name: &str) -> String {
    if name.starts_with('_') && !name.ends_with("__") { "private" } else { "public" }.to_string()
}

/// The first line of a statement that holds a block, without its colon.
fn header(node: Node) -> String {
    until(node, node.child(&[":"]))
}

/// What a header says after its first word.
fn header_after(node: Node, word: &str) -> String {
    let shown = header(node);
    shown.strip_prefix(word).unwrap_or(&shown).trim().to_string()
}

fn shown(node: Option<Node>) -> String {
    node.map_or_else(String::new, |node| short(node, &[], &[]))
}

fn untyped(text: String) -> Type {
    Type { text, ..Type::default() }
}

/// Whether the first parameter is the object or class the method is called on.
fn takes_object(params: &[Param], scope: &Scope, marks: &HashSet<String>) -> bool {
    let first = params.first().and_then(|param| param.name.as_ref());
    scope.owner.is_some() && !marks.contains("staticmethod") && first.is_some_and(|name| !name.starts_with('*'))
}

/// The name of the method in super().name(...)
fn on_super(func: Node) -> Option<String> {
    let of = func.get("object").filter(|of| func.kind() == "attribute" && of.kind() == "call")?;
    (text_of(of.get("function")) == "super").then(|| text_of(func.get("attribute")))
}

/// The parts of what's left of a `=`, taken out of tuples and lists.
fn targets(node: Node) -> Vec<Node> {
    if node.is(&[
        "pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern", "as_pattern_target", "tuple", "list",
        "expression_list", "parenthesized_expression",
    ]) {
        node.named().into_iter().flat_map(targets).collect()
    } else {
        vec![node]
    }
}

/// The names a `case` pattern gives to what it matches.
fn captured(node: Node) -> Vec<String> {
    let gets_value = |item: &Node| {
        let Some(parent) = item.parent().filter(|_| is_name(item)) else { return false };
        let is_alone = || parent.kind() == "dotted_name" && parent.named().len() == 1;
        parent.is(&["splat_pattern", "as_pattern"])
            || is_alone() && parent.parent().is_none_or(|around| around.kind() != "class_pattern")
    };
    every(node, |_| true).into_iter().filter(gets_value).map(Node::text).collect()
}

/// The nodes that belong to a function or class itself, without functions and classes inside it.
fn own(node: Node) -> Vec<Node> {
    every(node, |inner| inner == node || !inner.is(INNER)).split_off(1)
}

/// How often a function gives each local name a value.
type Counts = HashMap<String, usize>;

fn count(counts: &mut Counts, names: impl IntoIterator<Item = String>, times: usize) {
    for name in names {
        *counts.entry(name).or_default() += times;
    }
}

fn names_in(node: Option<Node>) -> Vec<String> {
    node.map_or_else(Vec::new, targets).into_iter().filter(is_name).map(Node::text).collect()
}

/// How often a function gives each local name a value, and the annotations of those names.
fn assigned(body: Node) -> (Counts, Vec<(String, Node)>) {
    let (mut counts, mut annotations, mut elsewhere) = (Counts::new(), Table::default(), vec![]);
    for node in own(body) {
        let get = |field| node.get(field);
        match node.kind() {
            "assignment" => {
                count(&mut counts, names_in(get("left")), 1);
                if let (Some(left), Some(kind)) = (get("left").filter(is_name), get("type")) {
                    annotations.set(left.text(), kind);
                }
            }
            "augmented_assignment" | "for_statement" => count(&mut counts, names_in(get("left")), 1),
            "named_expression" | "function_definition" => count(&mut counts, [text_of(get("name"))], 1),
            "as_pattern_target" => count(&mut counts, names_in(Some(node)), 1),
            "case_pattern" if node.parent().is_some_and(|parent| parent.kind() == "case_clause") => {
                count(&mut counts, captured(node), 2);
            }
            "global_statement" | "nonlocal_statement" => elsewhere.extend(node.named().into_iter().map(Node::text)),
            _ => {}
        }
        if let Some(body) = get("body").filter(|_| node.kind() == "function_definition") {
            // `nonlocal` lets an inner function change a name of this one
            for item in own(body).into_iter().filter(|item| item.kind() == "nonlocal_statement") {
                count(&mut counts, item.named().into_iter().map(Node::text), 2);
            }
        }
    }
    for name in elsewhere {
        counts.remove(&name);
    }
    (counts, annotations.into_entries())
}

#[derive(Clone, Default)]
struct Scope {
    /// Where a name is looked up, innermost first
    places: Vec<String>,
    /// The full name everything declared here starts with
    names: String,
    /// Set only right inside a class. Classes are positions in the file's types.
    owner: Option<usize>,
    /// The class a method's body is in
    around: Option<usize>,
    /// Of that class, for super()
    bases: Vec<Type>,
    /// What this method calls its object, usually self
    me: String,
    /// `me` is the class itself, as in a classmethod
    on_class: bool,
    locals: HashSet<String>,
    /// Locals that get more than one value
    several: HashSet<String>,
    /// Locals with an annotation
    typed: HashMap<String, Type>,
}

impl Scope {
    fn name(&self, name: &str) -> Ref {
        let candidates = self.places.iter().map(|place| format!("{place}::{name}")).collect();
        Ref { text: name.replace("::", "."), candidates, loose: false }
    }

    /// With more local names, which hide what these names were outside.
    fn local(&self, names: impl IntoIterator<Item = String>) -> Scope {
        let mut inner = self.clone();
        for name in names {
            inner.several.remove(&name);
            inner.typed.remove(&name);
            if inner.me == name {
                inner.me.clear();
            }
            inner.locals.insert(name);
        }
        inner
    }

    /// The scope of something declared in this one. A class's names aren't seen from inside its methods.
    fn within(&self, full: &str) -> Scope {
        let outer = &self.places[usize::from(self.owner.is_some())..];
        let places = std::iter::once(full.to_string()).chain(outer.iter().cloned()).collect();
        Scope { places, names: full.to_string(), ..self.clone() }
    }
}

/// A field, as its class or methods first give it a value.
struct Found<'t> {
    name: String,
    target: Node<'t>,
    kind: Option<Type>,
    /// Each value, and which of the scopes it's in
    values: Vec<(Option<Node<'t>>, usize)>,
}

/// The string that a class or function starts with, if it does.
fn docstring(node: Node) -> Option<String> {
    let mut first = node.get("body")?.first()?;
    while first.kind() == "expression_statement" {
        first = first.first()?;
    }
    let parts = if first.kind() == "concatenated_string" { first.named() } else { vec![first] };
    let mut text = String::new();
    for part in parts {
        let (start, end) = (part.child(&["string_start"])?, part.child(&["string_end"])?);
        let mark = start.text().to_lowercase();
        if part.kind() != "string" || mark.contains(['b', 'f', 't']) {
            return None;
        }
        let inside = String::from_utf8_lossy(&part.source[start.at.end_byte()..end.at.start_byte()]).replace("\r\n", "\n");
        text += &if mark.contains('r') { inside } else { unescaped(&inside) };
    }
    let (first, rest) = text.split_once('\n').unwrap_or((&text, ""));
    filled(after_first(first, rest))
}

/// Reads one file.
struct Reader<'l> {
    language: &'l mut Python,
    path: &'l str,
    out: File,
    type_aliases: Table<Type>,
    name_aliases: Table<Ref>,
    module_variables: Table<Type>,
    /// Names the module itself gives a value
    variables: HashSet<String>,
}

impl Reader<'_> {
    // ---- Types ----

    /// The type an annotation stands for.
    fn read_type(&self, node: Node, scope: &Scope) -> Type {
        if let Some(inside) = node.first().filter(|_| node.kind() == "type") {
            return self.read_type(inside, scope);
        }
        let all = |nodes: Vec<Node>| nodes.into_iter().map(|c| self.read_type(c, scope)).collect::<Vec<_>>();
        let shown = node.shown();
        match node.kind() {
            "string" => {
                let parts = node.children().into_iter().filter(|c| c.kind() == "string_content");
                let inside: String = parts.map(Node::text).collect();
                let tree = parse(&self.language.grammar, inside.as_bytes());
                let mut root = Node { at: tree.root_node(), source: inside.as_bytes() };
                while root.is(&["module", "expression_statement"]) {
                    let [only] = root.named()[..] else { break };
                    root = only;
                }
                if root.kind() == "module" {
                    return untyped(shown);
                }
                return Type { text: squeeze(&inside), ..self.read_type(root, scope) };
            }
            "union_type" => return union(shown, all(node.named())),
            "binary_operator" if node.child(&["|"]).is_some() => return union(shown, all(node.named())),
            "subscript" | "generic_type" => {
                let mut rest = node.named();
                if rest.is_empty() {
                    return untyped(shown);
                }
                let base = rest.remove(0);
                if node.kind() == "generic_type" {
                    rest = named_in(rest.first().copied());
                }
                return generic(shown, base, all(rest), scope);
            }
            "list" => return Type { text: shown, parts: all(node.named()), ..Type::default() },
            _ => {}
        }
        match dotted(node) {
            None => untyped(shown),
            Some(name) if split_last(&name).1 == "Self" => Type { is_self: true, ..untyped(shown) },
            Some(name) => Type { name: Some(scope.name(&name)), ..untyped(shown) },
        }
    }

    fn type_at(&self, node: Option<Node>, scope: &Scope) -> Option<Type> {
        node.map(|node| self.read_type(node, scope))
    }

    // ---- Declarations ----

    fn module(&mut self, root: Node) {
        let (mut counts, _) = assigned(root);
        for node in every(root, |_| true) {
            if node.kind() == "global_statement" {
                // A function changes it too
                count(&mut counts, node.named().into_iter().map(Node::text), 2);
            }
        }
        self.variables = counts.keys().cloned().collect();
        let path = self.path.to_string();
        let scope = Scope { places: vec![path.clone()], names: path, ..Scope::default() };
        for node in own(root) {
            if let Some(left) = node.get("left").filter(|left| node.kind() == "assignment" && is_name(left)) {
                self.variable(node, left.text(), &scope, &counts);
            }
        }
        self.declarations(root, &scope);
        // Last, because a package's own names come before the files in it
        for (name, target) in self.language.above(self.path) {
            let target = Ref { text: name.clone(), candidates: vec![target], loose: false };
            self.name_aliases.set_first(name, target);
        }
    }

    fn variable(&mut self, node: Node, name: String, scope: &Scope, counts: &Counts) {
        let full = format!("{}::{name}", scope.names);
        if let Some(kind) = node.get("type").filter(|kind| last_part(&kind.text()) != "TypeAlias") {
            let found = self.read_type(kind, scope);
            return self.module_variables.set(full, found);
        }
        let Some(value) = node.get("right").filter(|_| counts.get(&name) == Some(&1)) else { return };
        if let Some(made) = made(Some(value), scope) {
            self.module_variables.set(full, made);
        } else if let Some(other) = dotted(value).filter(|other| !other.is_empty()) {
            // Alias = SomeClass
            self.variables.remove(&name);
            self.name_aliases.set_first(full, scope.name(&other));
        } else if value.kind() == "subscript" || value.child(&["|"]).is_some() {
            // Alias = A | B
            let found = self.read_type(value, scope);
            self.type_aliases.set(full, found);
        }
    }

    /// Everything declared in a module or class, also behind an `if` or `try`.
    fn declarations(&mut self, node: Node, scope: &Scope) {
        for mut item in node.named() {
            let mut marks = HashSet::new();
            if item.kind() == "decorated_definition" {
                for mark in item.named().into_iter().filter(|c| c.kind() == "decorator").filter_map(Node::first) {
                    let mark = if mark.kind() == "call" { mark.get("function") } else { Some(mark) };
                    let name = mark.and_then(dotted).unwrap_or_default();
                    marks.insert(split_last(&name).1.to_string());
                }
                match item.get("definition") {
                    Some(definition) => item = definition,
                    None => continue,
                }
            }
            match item.kind() {
                "class_definition" => self.class(item, scope),
                "function_definition" => self.function(item, scope, &marks),
                "import_statement" | "import_from_statement" => self.import(item, scope),
                "type_alias_statement" => self.type_alias(item, scope),
                kind if NESTED.contains(&kind) => self.declarations(item, scope),
                _ => {}
            }
        }
    }

    fn type_alias(&mut self, node: Node, scope: &Scope) {
        let left = text_of(node.get("left"));
        let name = left.split('[').next().unwrap_or_default();
        if let Some(found) = self.type_at(node.get("right"), scope) {
            self.type_aliases.set(format!("{}::{name}", scope.names), found);
        }
    }

    /// Makes a name stand for the first of these that exists.
    fn alias(&mut self, scope: &Scope, name: String, candidates: [Option<String>; 2]) {
        let candidates: Vec<String> = candidates.into_iter().flatten().filter(|name| !name.is_empty()).collect();
        if !candidates.is_empty() {
            self.name_aliases.set_first(format!("{}::{name}", scope.names), Ref { text: name, candidates, loose: false });
        }
    }

    fn import(&mut self, node: Node, scope: &Scope) {
        if node.kind() == "import_statement" {
            for item in node.all("name") {
                let (name, module) = if item.kind() == "aliased_import" {
                    (text_of(item.get("alias")), text_of(item.get("name")))
                } else {
                    // `import a.b` gives the name a
                    let first = item.text().split('.').next().unwrap_or_default().to_string();
                    (first.clone(), first)
                };
                let found = self.language.module(self.path, &module);
                self.alias(scope, name, [found, None]);
            }
            return;
        }
        let source = text_of(node.get("module_name")).replace(' ', "");
        let start = self.language.module(self.path, &source).filter(|start| !start.is_empty());
        if node.child(&["wildcard_import"]).is_some() {
            if let Some(start) = start {
                self.out.globs.push((scope.names.clone(), Ref { text: source, candidates: vec![start], loose: false }));
            }
            return;
        }
        for item in node.all("name") {
            let is_aliased = item.kind() == "aliased_import";
            let name = if is_aliased { text_of(item.get("name")) } else { item.text() };
            let shown = if is_aliased { text_of(item.get("alias")) } else { name.clone() };
            let dot = if source.ends_with('.') { "" } else { "." };
            let file = self.language.module(self.path, &format!("{source}{dot}{name}"));
            self.alias(scope, shown, [start.as_ref().map(|start| format!("{start}::{name}")), file]);
        }
    }

    fn class(&mut self, node: Node, scope: &Scope) {
        let name = text_of(node.get("name"));
        let full = format!("{}::{name}", scope.names);
        let decl = self.out.types.len();
        self.out.types.push(TypeDecl {
            full: full.clone(),
            name: name.clone(),
            form: "class".to_string(),
            line: node.line(),
            end: node.last_line(),
            namespace: if scope.owner.is_some() { String::new() } else { scope.names.clone() },
            owner: scope.owner,
            visibility: Some(visibility(&name)),
            constructor: Some("__init__".to_string()),
            doc: docstring(node),
        });
        let mut bases = vec![];
        for item in named_in(node.get("superclasses")) {
            if !item.is(&["keyword_argument", "list_splat", "dictionary_splat"]) && item.bytes() != b"object" {
                let base = self.read_type(item, scope);
                bases.push(base.clone());
                let kind = "inherits".to_string();
                self.out.heritage.push(Heritage { owner: Owner::Class(decl), r#type: base, kind });
            }
        }
        // Methods don't see names of their class, but annotations and values right inside it do
        let mut inside =
            Scope { owner: Some(decl), around: Some(decl), bases, me: String::new(), ..scope.within(&full) };
        inside.locals.remove(&name);
        if let Some(body) = node.get("body") {
            self.fields(decl, body, &inside);
            self.declarations(body, &inside);
        }
    }

    /// Names given a value in the class itself, then those its methods first set on self.
    fn fields(&mut self, decl: usize, body: Node, scope: &Scope) {
        let mut found = vec![];
        self.assignments(body, 0, scope, &mut found, &|target| is_name(&target).then(|| target.text()));
        let mut methods = vec![];
        for node in own(body).into_iter().filter(|node| node.kind() == "function_definition") {
            let beside = node.parent().map_or_else(Vec::new, Node::children);
            let marks = beside.into_iter().filter(|c| c.kind() == "decorator");
            let marks = marks.map(|c| c.text().trim_start_matches('@').to_string()).collect();
            let inner = self.inside(node, scope, &marks);
            if !inner.me.is_empty() && !inner.on_class {
                methods.push((text_of(node.get("name")) != "__init__", node, inner));
            }
        }
        methods.sort_by_key(|(is_other, _, _)| *is_other);
        let mut scopes = vec![scope.clone()];
        for (_, node, inner) in methods {
            let on_self = |target: Node| {
                let is_own = target.kind() == "attribute" && text_of(target.get("object")) == inner.me;
                is_own.then(|| text_of(target.get("attribute")))
            };
            if let Some(body) = node.get("body") {
                self.assignments(body, scopes.len(), &inner, &mut found, &on_self);
            }
            scopes.push(inner);
        }
        found.sort_by_key(|entry| entry.target.at.start_byte());
        for Found { name, target, kind, values } in found {
            let kind = kind.or_else(|| {
                let values = values.iter().filter(|(value, _)| value.is_none_or(|value| value.kind() != "none"));
                let mut kinds = values.map(|(value, place)| known(*value, &scopes[*place]));
                let first = kinds.next()??;
                kinds.all(|kind| kind.is_some_and(|kind| kind.text == first.text)).then_some(first)
            });
            let mut statement = target;
            while let Some(parent) = statement.parent() {
                if !parent.is(&["assignment", "pattern_list", "tuple_pattern", "list_pattern"]) {
                    break;
                }
                statement = parent;
            }
            self.out.fields.push(FieldDecl {
                owner: decl,
                line: target.line(),
                end: statement.last_line(),
                visibility: visibility(&name),
                name,
                r#type: kind,
                doc: None,
            });
        }
    }

    /// Adds what's given a value in `top`, if `wanted` has a name for it. `place` is which scope this is.
    fn assignments<'t>(
        &self,
        top: Node<'t>,
        place: usize,
        scope: &Scope,
        found: &mut Vec<Found<'t>>,
        wanted: &dyn Fn(Node<'t>) -> Option<String>,
    ) {
        for node in own(top) {
            let (left, mut value) = match node.kind() {
                "assignment" => (node.get("left"), node.get("right")),
                "for_statement" => (node.get("left"), Some(node)),
                "as_pattern_target" => (Some(node), Some(node)),
                _ => continue,
            };
            while let Some(inner) = value.filter(|value| node.kind() == "assignment" && value.kind() == "assignment") {
                value = inner.get("right"); // a = b = value
            }
            let kind = node.get("type").filter(|_| node.kind() == "assignment");
            for target in left.map_or_else(Vec::new, targets) {
                let Some(name) = wanted(target).filter(|name| !name.is_empty()) else { continue };
                if name.starts_with("__") && name.ends_with("__") {
                    continue;
                }
                let at = found.iter().position(|entry| entry.name == name).unwrap_or(found.len());
                if at == found.len() {
                    found.push(Found { name, target, kind: None, values: vec![] });
                }
                match kind {
                    Some(kind) if found[at].kind.is_none() => found[at].kind = Some(self.read_type(kind, scope)),
                    Some(_) => {}
                    None => found[at].values.push((if Some(target) == left { value } else { Some(node) }, place)),
                }
            }
        }
    }

    fn params(&self, node: Option<Node>, scope: &Scope) -> Vec<Param> {
        let items = named_in(node).into_iter().filter(|c| !c.is(&["keyword_separator", "positional_separator"]));
        let read = |item: Node| {
            let is_typed = item.kind() == "typed_parameter";
            let name = if is_typed { item.first() } else { item.get("name") }.unwrap_or(item);
            Param { name: Some(name.shown()), r#type: self.type_at(item.get("type"), scope) }
        };
        items.map(read).collect()
    }

    /// The scope of a function's body.
    fn inside(&self, node: Node, scope: &Scope, marks: &HashSet<String>) -> Scope {
        let name = text_of(node.get("name"));
        let mut params = self.params(node.get("parameters"), scope);
        let (mut me, mut on_class) = (String::new(), false);
        if takes_object(&params, scope, marks) {
            me = params.remove(0).name.unwrap_or_default();
            on_class = marks.contains("classmethod") || ON_CLASS.contains(&name.as_str());
        }
        let within = scope.within(&format!("{}::{name}", scope.names));
        self.with_locals(node.get("body"), &params, Scope { owner: None, me, on_class, ..within })
    }

    fn with_locals(&self, body: Option<Node>, params: &[Param], scope: Scope) -> Scope {
        let (mut counts, annotations) = body.map_or_else(Default::default, assigned);
        count(&mut counts, params.iter().map(bare_name), 1);
        let mut inner = scope.local(counts.keys().cloned());
        let annotations: Vec<_> =
            annotations.into_iter().map(|(name, kind)| (name, self.read_type(kind, &inner))).collect();
        for param in params {
            if let (Some(name), Some(kind)) = (&param.name, &param.r#type) {
                if !name.starts_with('*') {
                    inner.typed.insert(name.clone(), kind.clone());
                }
            }
        }
        inner.typed.extend(annotations);
        inner.several.extend(counts.into_iter().filter(|(_, count)| *count > 1).map(|(name, _)| name));
        inner
    }

    fn function(&mut self, node: Node, scope: &Scope, marks: &HashSet<String>) {
        let name = text_of(node.get("name"));
        let inner = self.inside(node, scope, marks);
        let mut params = self.params(node.get("parameters"), scope);
        if takes_object(&params, scope, marks) {
            params.remove(0);
        }
        let has = |names: &[&str]| names.iter().any(|name| marks.contains(*name));
        let is_method = scope.owner.is_some();
        let is_abstract = has(&["abstractmethod", "abstractproperty"]);
        // Any class with the same methods fits a Protocol
        let is_protocol = |base: &Type| last_part(base.text.split('[').next().unwrap_or_default()) == "Protocol";
        let decl = FuncDecl {
            line: node.line(),
            end: node.last_line(),
            role: if has(&["overload"]) { "declaration" } else { "definition" }.to_string(),
            params,
            owner: scope.owner.map(Owner::Class),
            namespace: if is_method { String::new() } else { scope.names.clone() },
            returns: self.type_at(node.get("return_type"), scope),
            visibility: Some(visibility(&name)),
            // `finish` adds the methods that a subclass overrides
            r#virtual: is_abstract || is_method && scope.bases.iter().any(is_protocol),
            r#abstract: is_abstract,
            r#static: is_method && has(&["staticmethod", "classmethod"]),
            body: Some(self.block(node.get("body"), &inner)),
            doc: docstring(node),
            name,
            ..FuncDecl::default()
        };
        self.out.functions.push(decl);
    }

    // ---- Bodies ----

    fn block(&mut self, node: Option<Node>, scope: &Scope) -> Vec<Step> {
        let mut out = vec![];
        for item in named_in(node) {
            self.statement(item, scope, &mut out);
        }
        out
    }

    /// Give the names in `node` a value. Only a name with one value keeps its type.
    fn bind(&mut self, node: Option<Node>, value: Option<Expr>, scope: &Scope, out: &mut Vec<Step>) {
        let Some(node) = node else { return };
        for target in targets(node) {
            if !is_name(&target) {
                self.expression(target, scope, out);
                continue;
            }
            let name = target.text();
            if scope.locals.contains(&name) {
                let is_plain = target == node || node.kind() == "as_pattern_target" && node.named().len() == 1;
                let value = value.clone().filter(|_| is_plain && !scope.several.contains(&name));
                out.push(Step::Bind { r#type: scope.typed.get(&name).cloned(), name, value });
            }
        }
    }

    fn statement(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) {
        let line = node.line();
        let get = |field| node.get(field);
        match node.kind() {
            "expression_statement" | "block" => {
                for item in node.named() {
                    self.statement(item, scope, out);
                }
            }
            "assignment" => {
                self.assign(node, scope, out);
            }
            "augmented_assignment" => {
                self.at(get("right"), scope, out);
                self.bind(get("left"), None, scope, out);
            }
            "if_statement" => self.choice(node, &node.all("alternative"), scope, out),
            "for_statement" => {
                let over = self.at(get("right"), scope, out);
                let mut body = vec![];
                self.bind(get("left"), Some(Expr::Element { of: Box::new(over) }), scope, &mut body);
                body.extend(self.block(get("body"), scope));
                out.push(Step::Loop { line, text: header(node), body });
                self.otherwise(node, scope, out);
            }
            "while_statement" => {
                let mut body = vec![];
                self.at(get("condition"), scope, &mut body);
                body.extend(self.block(get("body"), scope));
                out.push(Step::Loop { line, text: header(node), body });
                self.otherwise(node, scope, out);
            }
            "match_statement" => self.choices(node, scope, out),
            "try_statement" => self.attempt(node, scope, out),
            "with_statement" => {
                for item in named_in(node.child(&["with_clause"])) {
                    self.at(item.get("value"), scope, out);
                }
                out.extend(self.block(get("body"), scope));
            }
            "return_statement" => {
                let value = node.first();
                self.at(value, scope, out);
                out.push(Step::Return { line, text: value.map(|value| shown(Some(value))) });
            }
            "import_statement" | "import_from_statement" => self.import(node, scope),
            "type_alias_statement" => self.type_alias(node, scope),
            "decorated_definition" => {
                if let Some(definition) = get("definition") {
                    self.statement(definition, scope, out);
                }
            }
            "class_definition" => self.class(node, &Scope { owner: None, ..scope.clone() }),
            "function_definition" => {
                let name = text_of(get("name"));
                let full = format!("{}::{name}", scope.names);
                out.push(Step::Bind { name, r#type: None, value: None });
                let params = self.params(get("parameters"), scope);
                let inner = self.with_locals(get("body"), &params, scope.within(&full));
                let body = self.block(get("body"), &inner);
                closure(node, params, body, out);
            }
            "global_statement" | "nonlocal_statement" | "future_import_statement" => {}
            _ => {
                self.expression(node, scope, out);
            }
        }
    }

    fn assign(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) -> Option<Expr> {
        let value = match node.get("right") {
            Some(right) if right.kind() == "assignment" => self.assign(right, scope, out),
            Some(right) => Some(self.expression(right, scope, out)),
            None => None,
        };
        self.bind(node.get("left"), value.clone(), scope, out);
        value
    }

    /// The `else` of a loop, which runs after it.
    fn otherwise(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) {
        for item in node.all("alternative") {
            out.extend(self.block(item.get("body"), scope));
        }
    }

    /// An `if` or `elif`, with the parts that come after it.
    fn choice(&mut self, node: Node, rest: &[Node], scope: &Scope, out: &mut Vec<Step>) {
        let condition = node.get("condition");
        self.at(condition, scope, out);
        let mut otherwise = vec![];
        match rest {
            [next, rest @ ..] if next.kind() == "elif_clause" => self.choice(*next, rest, scope, &mut otherwise),
            [next, ..] => otherwise = self.block(next.get("body"), scope),
            [] => {}
        }
        let then = self.block(node.get("consequence"), scope);
        out.push(Step::If { line: node.line(), condition: shown(condition), then, otherwise });
    }

    /// A `match`.
    fn choices(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) {
        let subjects = node.all("subject");
        for item in &subjects {
            self.expression(*item, scope, out);
        }
        let mut cases = vec![];
        for item in named_in(node.get("body")).into_iter().filter(|c| c.kind() == "case_clause") {
            let patterns = item.named().into_iter().filter(|c| c.kind() == "case_pattern");
            let mut inside: Vec<Step> =
                patterns.flat_map(captured).map(|name| Step::Bind { name, r#type: None, value: None }).collect();
            self.at(item.get("guard").and_then(Node::first), scope, &mut inside);
            inside.extend(self.block(item.get("consequence"), scope));
            cases.push((header_after(item, "case"), inside));
        }
        let on = subjects.into_iter().map(|subject| shown(Some(subject))).collect::<Vec<_>>().join(", ");
        out.push(Step::Switch { line: node.line(), on, cases });
    }

    /// A `try`.
    fn attempt(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) {
        let (mut body, mut handlers, mut after) = (self.block(node.get("body"), scope), vec![], vec![]);
        for item in node.named() {
            let block = item.child(&["block"]);
            match item.kind() {
                "except_clause" | "except_group_clause" => {
                    let mut inside = vec![];
                    for value in item.all("value").into_iter().filter(|value| value.kind() == "as_pattern") {
                        let kind = value.first().filter(|kind| dotted(*kind).is_some_and(|name| !name.is_empty()));
                        let r#type = self.type_at(kind, scope);
                        inside.push(Step::Bind { name: text_of(value.get("alias")), r#type, value: None });
                    }
                    inside.extend(self.block(block, scope));
                    let label = header_after(item, "except");
                    handlers.push((if label.is_empty() { "...".to_string() } else { label }, inside));
                }
                "else_clause" => body.extend(self.block(item.get("body"), scope)),
                "finally_clause" => after = self.block(block, scope),
                _ => {}
            }
        }
        out.push(if handlers.is_empty() { Step::Block { body } } else { Step::Try { line: node.line(), body, handlers } });
        out.extend(after);
    }

    // ---- Expressions ----

    fn at(&mut self, node: Option<Node>, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        node.map_or(Expr::Unknown, |node| self.expression(node, scope, out))
    }

    fn parts(&mut self, nodes: Vec<Node>, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        nodes.into_iter().fold(Expr::Unknown, |_, node| self.expression(node, scope, out))
    }

    /// Adds the calls inside an expression, and says what the expression is.
    fn expression(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        let line = node.line();
        let get = |field| node.get(field);
        match node.kind() {
            "identifier" => {
                let name = node.text();
                if name == scope.me {
                    return Expr::This;
                }
                let full = (!scope.locals.contains(&name)).then(|| scope.name(&name));
                Expr::Name { name, full, implicit: false }
            }
            "attribute" => {
                if let Some(name) = dotted(node).filter(|name| !name.is_empty()) {
                    let first = split_first(&name).0;
                    if !scope.locals.contains(first) && first != scope.me && !self.variables.contains(first) {
                        let (start, last) = split_last(&name);
                        let r#type = Type { name: Some(scope.name(start)), ..untyped(start.replace("::", ".")) };
                        return Expr::Scoped { r#type, name: last.to_string(), full: scope.name(&name), exact: true };
                    }
                }
                let of = Box::new(self.at(get("object"), scope, out));
                Expr::Member { of, name: text_of(get("attribute")) }
            }
            "parenthesized_expression" | "await" => self.parts(node.named(), scope, out),
            "call" => self.call(node, scope, out),
            "subscript" => {
                let of = self.at(get("value"), scope, out);
                let inside = node.all("subscript");
                let is_slice = inside.first().is_some_and(|first| first.kind() == "slice");
                self.parts(inside, scope, out);
                if is_slice { of } else { Expr::Element { of: Box::new(of) } }
            }
            "named_expression" => {
                let value = self.at(get("value"), scope, out);
                self.bind(get("name"), Some(value.clone()), scope, out);
                value
            }
            "as_pattern" => {
                let value = self.at(node.first(), scope, out);
                // `with a as b` gives what a's __enter__ returns, which may not be a
                let enter = Expr::Member { of: Box::new(value), name: "__enter__".to_string() };
                self.bind(get("alias"), Some(Expr::Call { func: Box::new(enter) }), scope, out);
                Expr::Unknown
            }
            "conditional_expression" => {
                if let [yes, condition, no] = node.named()[..] {
                    let (mut then, mut otherwise) = (vec![], vec![]);
                    self.expression(condition, scope, out);
                    self.expression(yes, scope, &mut then);
                    self.expression(no, scope, &mut otherwise);
                    out.push(Step::If { line, condition: shown(Some(condition)), then, otherwise });
                }
                Expr::Unknown
            }
            "lambda" => {
                let params = self.params(get("parameters"), scope);
                let mut inside = vec![];
                self.at(get("body"), &scope.local(params.iter().map(bare_name)), &mut inside);
                closure(node, params, inside, out);
                Expr::Unknown
            }
            "list_comprehension" | "set_comprehension" | "dictionary_comprehension" | "generator_expression" => {
                self.comprehension(node, node.named().get(1..).unwrap_or_default(), scope, out);
                Expr::Unknown
            }
            "keyword_argument" => self.at(get("value"), scope, out),
            "assignment" | "type" => Expr::Unknown,
            _ => {
                self.parts(node.named(), scope, out);
                Expr::Unknown
            }
        }
    }

    fn comprehension(&mut self, node: Node, clauses: &[Node], scope: &Scope, out: &mut Vec<Step>) {
        let [clause, rest @ ..] = clauses else {
            self.at(node.get("body"), scope, out);
            return;
        };
        let (line, mut inside) = (clause.line(), vec![]);
        if clause.kind() == "if_clause" {
            let condition = clause.first();
            self.at(condition, scope, out);
            self.comprehension(node, rest, scope, &mut inside);
            out.push(Step::If { line, condition: shown(condition), then: inside, otherwise: vec![] });
            return;
        }
        let over = self.at(clause.get("right"), scope, out);
        let left = clause.get("left");
        let scope = scope.local(names_in(left));
        self.bind(left, Some(Expr::Element { of: Box::new(over) }), &scope, &mut inside);
        self.comprehension(node, rest, &scope, &mut inside);
        out.push(Step::Loop { line, text: shown(Some(*clause)), body: inside });
    }

    fn call(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        let Some(func) = node.get("function") else { return Expr::Unknown };
        if is_name(&func) && func.bytes() == b"super" {
            return Expr::Unknown; // only what's called on it is a step
        }
        let mut result = None;
        let target = if let Some(name) = on_super(func).filter(|name| !name.is_empty()) {
            let r#type = match &scope.bases[..] {
                [base] => base.clone(),
                bases => Type { bounds: Some(bases.to_vec()), ..untyped("super()".to_string()) },
            };
            Expr::Scoped { r#type, full: Ref { text: name.clone(), ..Ref::default() }, name, exact: true }
        } else {
            match self.expression(func, scope, out) {
                Expr::This if scope.on_class => {
                    // cls(...) makes an object of the class it's called on, which may be a subclass
                    self.language.remade.extend(scope.around.map(|class| (self.language.files_read, class)));
                    result = Some(Expr::Typed { r#type: Type { is_self: true, ..untyped(func.text()) } });
                    Expr::Member { of: Box::new(Expr::This), name: "__init__".to_string() }
                }
                Expr::This => Expr::Member { of: Box::new(Expr::This), name: "__call__".to_string() },
                target => target,
            }
        };
        match node.get("arguments") {
            // any(x for x in y)
            Some(args) if args.kind() == "generator_expression" => self.expression(args, scope, out),
            args => self.parts(named_in(args), scope, out),
        };
        let made = Expr::Call { func: Box::new(target) };
        out.push(Step::Call { line: node.line(), text: shown(Some(node)), call: made.clone(), if_found: false });
        result.unwrap_or(made)
    }
}

/// A parameter's name without the stars.
fn bare_name(param: &Param) -> String {
    param.name.as_deref().unwrap_or_default().trim_start_matches('*').to_string()
}

fn closure(node: Node, params: Vec<Param>, inside: Vec<Step>, out: &mut Vec<Step>) {
    let bind = |param: Param| {
        let name = bare_name(&param);
        let is_starred = param.name.is_some_and(|name| name.starts_with('*'));
        Step::Bind { name, r#type: param.r#type.filter(|_| !is_starred), value: None }
    };
    let body = params.into_iter().map(bind).chain(inside).collect();
    out.push(Step::Closure { line: node.line(), text: header(node), body });
}

fn generic(shown: String, base: Node, parts: Vec<Type>, scope: &Scope) -> Type {
    let name = dotted(base).unwrap_or_default();
    let last = split_last(&name).1;
    let (Some(first), false) = (parts.first().cloned(), last == "Literal") else { return untyped(shown) };
    if last == "Union" {
        return union(shown, parts);
    }
    if THROUGH.contains(&last) {
        return Type { parts: vec![first.clone()], through: Some(Box::new(first)), ..untyped(shown) };
    }
    let is_long_tuple = ["tuple", "Tuple"].contains(&last) && parts.len() == 2 && parts[1].text == "...";
    if HOLDS.contains(&last) || is_long_tuple {
        return Type { parts, element: Some(Box::new(first)), ..untyped(shown) };
    }
    if let ([_, value], true) = (&parts[..], MAPS.contains(&last)) {
        // Looping over a dict gives its keys. Its values are one step further, behind .values()
        let values = Type { element: Some(Box::new(value.clone())), ..Type::default() };
        return Type { element: Some(Box::new(values)), parts, ..untyped(shown) };
    }
    Type { name: (!name.is_empty()).then(|| scope.name(&name)), parts, ..untyped(shown) }
}

fn union(shown: String, mut parts: Vec<Type>) -> Type {
    parts.retain(|part| part.text != "None");
    let through = match &parts[..] {
        [only] => only.clone(),
        all => Type { bounds: Some(all.to_vec()), ..untyped(shown.clone()) },
    };
    Type { parts, through: Some(Box::new(through)), ..untyped(shown) }
}

/// The type of `Name(...)`, where only the capital letter says that it's a class.
fn made(value: Option<Node>, scope: &Scope) -> Option<Type> {
    let name = dotted(value.filter(|value| value.kind() == "call")?.get("function")?)?;
    let is_class = split_last(&name).1.trim_start_matches('_').chars().next().is_some_and(char::is_uppercase);
    let first = split_first(&name).0;
    if !is_class || first == scope.me || scope.locals.contains(first) {
        return None;
    }
    Some(Type { name: Some(scope.name(&name)), ..untyped(name.replace("::", ".")) })
}

/// The type of a value, if it's an annotated name or creates an object.
fn known(value: Option<Node>, scope: &Scope) -> Option<Type> {
    match value.filter(is_name) {
        Some(name) => scope.typed.get(&name.text()).cloned(),
        None => made(value, scope),
    }
}

/// The folder a path is in, or "" at the top.
fn folder_of(path: &str) -> &str {
    path.rsplit_once('/').map_or("", |(folder, _)| folder)
}

pub struct Python {
    grammar: tree_sitter::Language,
    project: String,
    paths: HashSet<String>,
    folders: HashSet<String>,
    /// Every folder that some file's imports start from
    roots: BTreeSet<String>,
    /// What `module` has already looked up: a folder and a name
    modules: HashMap<(String, String), Option<String>>,
    files_read: usize,
    /// Classes that call cls(...): the file's position, and the class's in it
    remade: HashSet<(usize, usize)>,
}

impl Python {
    pub fn new(files: &ProjectFiles) -> Self {
        let paths: HashSet<String> = files.paths().filter(|path| path.ends_with(".py")).map(String::from).collect();
        let above = |path: &String| {
            let folders = std::iter::successors(Some(folder_of(path)), |folder| Some(folder_of(folder)));
            folders.take_while(|folder| !folder.is_empty()).map(String::from).collect::<Vec<_>>()
        };
        let mut found = Python {
            grammar: tree_sitter_python::LANGUAGE.into(),
            project: files.name.to_string(),
            folders: paths.iter().flat_map(above).collect(),
            paths,
            roots: BTreeSet::from([String::new()]),
            modules: HashMap::new(),
            files_read: 0,
            remade: HashSet::new(),
        };
        let roots: Vec<String> = found.paths.iter().map(|path| found.root(path).to_string()).collect();
        found.roots.extend(roots);
        found
    }

    // ---- Modules ----

    /// The folder that imports start from: the first one above the file that isn't a package.
    fn root<'p>(&self, path: &'p str) -> &'p str {
        let mut folder = folder_of(path);
        while !folder.is_empty() && self.paths.contains(&format!("{folder}/__init__.py")) {
            folder = folder_of(folder);
        }
        folder
    }

    /// What a folder's names start with: its __init__.py, or the folder itself.
    fn package(&self, folder: &str) -> String {
        let start = format!("{folder}/__init__.py");
        if self.paths.contains(&start) { start } else { folder.to_string() }
    }

    /// Every folder and file on the way to `path`, as a name in the folder that holds it.
    fn above(&self, path: &str) -> Vec<(String, String)> {
        let mut target = path.strip_suffix(".py").unwrap_or(path);
        if target.rsplit('/').next() == Some("__init__") {
            target = folder_of(target);
        }
        let (mut full, mut found) = (path.to_string(), vec![]);
        while let Some((around, name)) = target.rsplit_once('/').filter(|(around, _)| !around.is_empty()) {
            let package = self.package(around);
            found.push((format!("{package}::{name}"), full));
            (target, full) = (around, package);
        }
        found
    }

    /// The file or folder that a module name leads to when it's imported in `path`.
    fn module(&mut self, path: &str, name: &str) -> Option<String> {
        let key = (folder_of(path).to_string(), name.to_string());
        if let Some(known) = self.modules.get(&key) {
            return known.clone();
        }
        let found = self.look_for(path, name);
        self.modules.insert(key, found.clone());
        found
    }

    fn look_for(&self, path: &str, name: &str) -> Option<String> {
        let rest = name.trim_start_matches('.');
        let inside = rest.replace('.', "/");
        let mut starts = vec![];
        if name.starts_with('.') {
            let up = name.len() - rest.len() - 1;
            starts.push((0..up).fold(folder_of(path), |folder, _| folder_of(folder)));
        } else {
            // Its own root first, then the project folder, then others in a fixed order
            starts.extend([self.root(path), ""]);
            starts.extend(self.roots.iter().map(String::as_str));
        }
        let mut wanted: Vec<String> =
            starts.iter().map(|start| format!("{start}/{inside}").trim_matches('/').to_string()).collect();
        if self.paths.contains("__init__.py") && format!("{rest}.").starts_with(&format!("{}.", self.project)) {
            // The project folder is itself a package, which its files import by name
            wanted.push(inside.get(self.project.len() + 1..).unwrap_or_default().to_string());
        }
        let files = wanted.iter().flat_map(|folder| {
            let start = format!("{folder}/__init__.py");
            [start.strip_prefix('/').unwrap_or(&start).to_string(), format!("{folder}.py")]
        });
        let found = files.into_iter().find(|file| self.paths.contains(file));
        found.or_else(|| wanted.iter().find(|folder| self.folders.contains(*folder)).cloned())
    }
}

impl Scanner for Python {
    fn extensions(&self) -> &'static [&'static str] {
        &["py"]
    }

    fn language(&self) -> Language {
        let library = [
            ("copy", Relation::Same),
            ("values", Relation::Element),
            ("pop", Relation::Element),
            ("popleft", Relation::Element),
        ];
        Language {
            name: "python".to_string(),
            override_is_virtual: false,
            library: library.map(|(name, relation)| (name.to_string(), relation)).into(),
        }
    }

    fn read(&mut self, path: &str, source: &[u8]) -> File {
        let tree = parse(&self.grammar, source);
        let root = Node { at: tree.root_node(), source };
        let mut reader = Reader {
            language: self,
            path,
            out: File { parse_errors: count_errors(root), ..File::default() },
            type_aliases: Table::default(),
            name_aliases: Table::default(),
            module_variables: Table::default(),
            variables: HashSet::new(),
        };
        reader.module(root);
        let found = File {
            type_aliases: reader.type_aliases.into_entries(),
            name_aliases: reader.name_aliases.into_entries(),
            variables: reader.module_variables.into_entries(),
            ..reader.out
        };
        self.files_read += 1;
        found
    }

    /// Only now it's known which methods a subclass overrides.
    fn finish(&mut self, files: &mut [&mut File]) {
        for (file, function) in overridden(files, &self.remade) {
            files[file].functions[function].r#virtual = true;
        }
    }
}

/// The class and its bases, in the order Python looks for a method in them.
fn search_order(class: usize, bases: &[Vec<usize>]) -> Vec<usize> {
    let (mut found, mut stack) = (vec![], vec![(class, vec![])]);
    while let Some((entry, path)) = stack.pop() {
        if path.contains(&entry) {
            continue;
        }
        // Shared by two bases, it comes after both
        found.retain(|known| *known != entry);
        found.push(entry);
        let path = [path, vec![entry]].concat();
        stack.extend(bases[entry].iter().rev().map(|base| (*base, path.clone())));
    }
    found
}

/// The methods that a subclass overrides: the file's position, and the function's in it.
fn overridden(files: &[&mut File], remade: &HashSet<(usize, usize)>) -> HashSet<(usize, usize)> {
    let mut names = Names::default();
    let (mut starts, mut count) = (vec![], 0);
    for file in files {
        starts.push(count);
        for decl in &file.types {
            names.classes.or_add(&decl.full, Vec::new).push(count);
            count += 1;
        }
        for (name, target) in &file.name_aliases {
            names.name_aliases.entry(name).or_insert(target);
        }
        for (scope, target) in &file.globs {
            names.globs.entry(scope).or_default().push(target);
        }
    }
    let mut methods: Vec<HashMap<&str, Vec<(usize, usize)>>> = vec![HashMap::new(); count];
    let (mut bases, memo) = (vec![vec![]; count], Memo::default());
    for (at, file) in files.iter().enumerate() {
        for (position, method) in file.functions.iter().enumerate() {
            if let Some(Owner::Class(owner)) = method.owner {
                methods[starts[at] + owner].entry(&method.name).or_default().push((at, position));
            }
        }
        for heritage in &file.heritage {
            if let (Owner::Class(owner), Some(name)) = (&heritage.owner, &heritage.r#type.name) {
                let found = names.find(&name.candidates, &memo, &|full| names.classes.get(full).cloned());
                bases[starts[at] + owner].extend(found.unwrap_or_default());
            }
        }
    }
    let remade: HashSet<usize> = remade.iter().map(|(file, class)| starts[*file] + class).collect();
    let mut found = HashSet::new();
    for class in 0..count {
        let order = search_order(class, &bases);
        let is_remade = order[1..].iter().any(|base| remade.contains(base));
        let mut seen: HashSet<&str> = HashSet::new();
        for entry in order {
            for (name, all) in &methods[entry] {
                // Python keeps private names apart per class, and Foo(...) always runs Foo's own __init__
                let is_private = name.starts_with("__") && !name.ends_with("__");
                if !is_private && (*name != "__init__" || is_remade) && seen.contains(name) {
                    found.extend(all); // an earlier class has it, so that one runs
                }
            }
            seen.extend(methods[entry].keys());
        }
    }
    found
}
