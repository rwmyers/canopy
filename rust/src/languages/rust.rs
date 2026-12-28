//! Rust.

use super::{library, Scanner};
use crate::docs::Docs;
use crate::scan::ProjectFiles;
use crate::syntax::{count_errors, parse, short, split_first, split_last, squeeze, until, Node, Table};
use regex::Regex;
use std::collections::{HashMap, HashSet};
use venation::facts::{Expr, FieldDecl, File, FuncDecl, Heritage, Language, Owner, Param, Ref, Step, Type, TypeDecl};

/// Smart pointers, which pass method calls on to what they hold
const SMART: &[&str] =
    &["Box", "Rc", "Arc", "Ref", "RefMut", "MutexGuard", "RwLockReadGuard", "RwLockWriteGuard", "Pin"];
/// In order, because that's how they're compared with Python's.
const SHARED_METHODS: &[&str] = &["clone", "downgrade", "upgrade"];
/// Library types that hold values of their first type argument, or of the last one
const HOLDS_FIRST: &[&str] = &[
    "Vec", "VecDeque", "Option", "Result", "Mutex", "RwLock", "RefCell", "Cell", "OnceCell", "OnceLock", "HashSet",
    "BTreeSet", "BinaryHeap", "LinkedList", "Weak", "LazyLock", "LazyCell",
];
const HOLDS_LAST: &[&str] = &["HashMap", "BTreeMap", "Cow"];
const CLOSURES: &[&str] = &["closure_expression"];
const BLOCKS: &[&str] = &["block"];
const SAME: &[&str] = &[
    "iter", "iter_mut", "into_iter", "as_ref", "as_mut", "as_deref", "as_deref_mut", "get", "get_mut", "first",
    "last", "first_mut", "last_mut", "next", "pop", "pop_front", "pop_back", "lock", "read", "write", "clone",
    "cloned", "copied", "by_ref", "rev", "skip", "take", "peekable", "peek", "ok", "map_err", "front", "back",
    "to_vec", "values", "values_mut", "as_slice", "as_mut_slice", "drain", "with_context", "context", "to_owned",
    "chain", "filter", "step_by", "or_else",
];
const ELEMENT: &[&str] = &[
    "unwrap", "expect", "unwrap_or", "unwrap_or_else", "unwrap_or_default", "borrow", "borrow_mut",
    "get_or_insert_with",
];

/// The form of a type, if that's what this kind of node declares.
fn form_of(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "struct_item" => "struct",
        "enum_item" => "enum",
        "trait_item" => "trait",
        "union_item" => "union",
        _ => return None,
    })
}

/// `start::path`, or the one that isn't empty.
fn join(start: &str, path: &str) -> String {
    match (start, path) {
        ("", path) => path.to_string(),
        (start, "") => start.to_string(),
        _ => format!("{start}::{path}"),
    }
}

#[derive(Clone, Default)]
struct Scope {
    /// The crate and module path
    module: String,
    /// The module, plus any function around
    around: String,
    owner: Option<Owner>,
    /// Type parameters with what they have to fit
    generics: Vec<(String, Vec<Type>)>,
}

impl Scope {
    fn module(module: String) -> Scope {
        Scope { around: module.clone(), module, ..Scope::default() }
    }

    fn generic(&self, name: &str) -> Option<&Vec<Type>> {
        self.generics.iter().rev().find(|(known, _)| known == name).map(|(_, bounds)| bounds)
    }

    fn name(&self, name: &str) -> Ref {
        let name = name.strip_prefix("::").unwrap_or(name);
        let only = |full| Ref { text: name.to_string(), candidates: vec![full], loose: false };
        let (mut first, mut rest) = split_first(name);
        if first == "crate" {
            return only(join(split_first(&self.module).0, rest));
        }
        if first == "self" || first == "super" {
            let mut module = self.module.as_str();
            while first == "self" || first == "super" {
                if first == "super" {
                    module = split_last(module).0;
                }
                (first, rest) = split_first(rest);
            }
            let full = format!("{module}::{first}");
            return only(if rest.is_empty() { full } else { format!("{full}::{rest}") });
        }
        let (mut candidates, mut around) = (vec![], self.around.as_str());
        while around.len() > self.module.len() {
            candidates.push(format!("{around}::{name}"));
            around = split_last(around).0;
        }
        candidates.push(format!("{}::{name}", self.module));
        candidates.push(name.to_string());
        Ref { text: name.to_string(), candidates, loose: false }
    }
}

/// A path without its type arguments.
fn plain(node: Node) -> String {
    match node.kind() {
        "generic_type" | "generic_type_with_turbofish" => node.get("type").map_or_else(String::new, plain),
        "scoped_type_identifier" | "scoped_identifier" => {
            let name = node.get("name").map_or_else(String::new, Node::text);
            format!("{}::{name}", node.get("path").map_or_else(String::new, plain))
        }
        _ => node.shown(),
    }
}

fn text_of(node: Option<Node>) -> String {
    node.map_or_else(String::new, Node::text)
}

fn named_in(node: Option<Node>) -> Vec<Node> {
    node.map_or_else(Vec::new, Node::named)
}

fn untyped(text: String) -> Type {
    Type { text, ..Type::default() }
}

fn self_type() -> Type {
    Type { text: "Self".to_string(), is_self: true, ..Type::default() }
}

fn visibility(node: Node) -> String {
    // pub(crate) and pub(super) count as public: other modules can use them
    if node.child(&["visibility_modifier"]).is_some() { "public" } else { "private" }.to_string()
}

fn shown(node: Node) -> String {
    short(node, CLOSURES, BLOCKS)
}

fn starts_upper(name: &str) -> bool {
    name.chars().next().is_some_and(char::is_uppercase)
}

/// Reads one file.
#[derive(Default)]
struct Reader<'t> {
    docs: Docs<'t>,
    out: File,
    type_aliases: Table<Type>,
    name_aliases: Table<Ref>,
    variables: Table<Type>,
}

impl Reader<'_> {
    // ---- Types ----

    fn type_at(&self, node: Option<Node>, scope: &Scope) -> Type {
        node.map_or_else(Type::default, |node| self.read_type(node, scope))
    }

    fn read_type(&self, node: Node, scope: &Scope) -> Type {
        let shown = node.shown();
        match node.kind() {
            "reference_type" | "pointer_type" => {
                let inside = self.type_at(node.get("type"), scope);
                Type { text: shown, parts: vec![inside.clone()], through: Some(Box::new(inside)), ..Type::default() }
            }
            "dynamic_type" | "abstract_type" => Type { text: shown, ..self.type_at(node.get("trait"), scope) },
            "bounded_type" => {
                let bounds = node.named().into_iter().filter(|c| c.kind() != "lifetime");
                let mut parts: Vec<Type> = bounds.map(|c| self.read_type(c, scope)).collect();
                match parts.pop() {
                    Some(only) if parts.is_empty() => Type { text: shown, ..only },
                    last => Type { text: shown, parts: parts.into_iter().chain(last).collect(), ..Type::default() },
                }
            }
            "array_type" => {
                let inside = self.type_at(node.get("element"), scope);
                Type { text: shown, parts: vec![inside.clone()], element: Some(Box::new(inside)), ..Type::default() }
            }
            "tuple_type" | "function_type" => {
                let is_type = |c: &Node| c.kind().ends_with("type") || c.kind() == "type_identifier";
                let parts = node.named().into_iter().filter(is_type).map(|c| self.read_type(c, scope)).collect();
                Type { text: shown, parts, ..Type::default() }
            }
            "type_identifier" | "identifier" | "self" => {
                if shown == "Self" {
                    return self_type();
                }
                self.known(shown, scope)
            }
            "scoped_type_identifier" => {
                let name = plain(node);
                let first = split_first(&name).0;
                if first == "Self" || first.is_empty() || name.contains('<') || scope.generic(first).is_some() {
                    return untyped(shown); // an associated type, which syntax alone can't follow
                }
                Type { text: shown, name: Some(scope.name(&name)), ..Type::default() }
            }
            "generic_type" => {
                let is_type = |c: &Node| {
                    !c.is(&["lifetime", "type_binding", "block"]) && !c.kind().contains("literal")
                };
                let args = named_in(node.get("type_arguments")).into_iter().filter(is_type);
                let parts: Vec<Type> = args.map(|c| self.read_type(c, scope)).collect();
                let name = node.get("type").map_or_else(String::new, plain);
                let bare = split_last(&name).1;
                let own = self.type_at(node.get("type"), scope);
                if let (Some(first), Some(last)) = (parts.first(), parts.last()) {
                    if SMART.contains(&bare) {
                        let hides = if bare == "Rc" || bare == "Arc" { SHARED_METHODS } else { &[] };
                        return Type {
                            text: shown,
                            through: Some(Box::new(first.clone())),
                            hides: hides.iter().map(|name| name.to_string()).collect(),
                            parts,
                            ..Type::default()
                        };
                    }
                    if HOLDS_LAST.contains(&bare) || HOLDS_FIRST.contains(&bare) {
                        let holds = if HOLDS_LAST.contains(&bare) { last } else { first };
                        return Type {
                            text: shown,
                            name: own.name,
                            element: Some(Box::new(holds.clone())),
                            parts,
                            ..Type::default()
                        };
                    }
                }
                Type { text: shown, parts, ..own }
            }
            _ => untyped(shown),
        }
    }

    /// A type by its name, which can be a type parameter.
    fn known(&self, name: String, scope: &Scope) -> Type {
        match scope.generic(&name) {
            Some(bounds) => Type { bounds: Some(bounds.clone()), ..untyped(name) },
            None => Type { name: Some(scope.name(&name)), ..untyped(name) },
        }
    }

    /// Adds the type parameters declared by an item, with their trait bounds.
    fn with_generics(&self, node: Node, scope: &Scope) -> Scope {
        let is_type =
            |c: &Node| c.is(&["type_parameter", "constrained_type_parameter", "optional_type_parameter"]);
        let mut found: Vec<(String, Vec<Type>)> = vec![];
        let mut entries = vec![];
        for item in named_in(node.get("type_parameters")).into_iter().filter(is_type) {
            let name = text_of(item.get("name").or_else(|| item.get("left")));
            if !found.iter().any(|(known, _)| *known == name) {
                found.push((name.clone(), vec![]));
            }
            entries.push((name, item.get("bounds")));
        }
        for item in named_in(node.child(&["where_clause"])) {
            if let Some(left) = item.get("left") {
                entries.push((left.text(), item.get("bounds")));
            }
        }
        // Bounds can name other parameters, so all of them have to be known first
        let mut known = scope.clone();
        known.generics.extend(found.iter().cloned());
        for (name, bounds) in entries {
            if let Some((_, all)) = found.iter_mut().find(|(known, _)| *known == name) {
                all.extend(self.bounds(bounds, &known));
            }
        }
        let mut inner = scope.clone();
        inner.generics.extend(found);
        inner
    }

    fn bounds(&self, node: Option<Node>, scope: &Scope) -> Vec<Type> {
        let is_bound = |c: &Node| c.is(&["type_identifier", "scoped_type_identifier", "generic_type"]);
        named_in(node).into_iter().filter(is_bound).map(|c| self.read_type(c, scope)).collect()
    }

    // ---- Declarations ----

    fn items(&mut self, node: Option<Node>, scope: &Scope) {
        for item in named_in(node) {
            self.item(item, scope);
        }
    }

    /// Reads one declaration. False if the node isn't one.
    fn item(&mut self, node: Node, scope: &Scope) -> bool {
        let get = |field| node.get(field);
        let full = || format!("{}::{}", scope.around, text_of(get("name")));
        match node.kind() {
            kind if form_of(kind).is_some() => self.type_item(node, scope),
            "impl_item" => self.implementation(node, scope),
            "function_item" | "function_signature_item" => self.function(node, scope, "", false),
            "mod_item" => {
                let inner = Scope::module(format!("{}::{}", scope.module, text_of(get("name"))));
                self.items(get("body"), &inner);
            }
            "use_declaration" => {
                if let Some(argument) = get("argument") {
                    self.import(argument, "", scope);
                }
            }
            "extern_crate_declaration" => {
                let name = text_of(get("alias").or_else(|| get("name")));
                let target = Ref { text: name.clone(), candidates: vec![text_of(get("name"))], loose: false };
                self.name_aliases.set(format!("{}::{name}", scope.module), target);
            }
            "type_item" => {
                let found = self.type_at(get("type"), &self.with_generics(node, scope));
                self.type_aliases.set(full(), found);
            }
            "const_item" | "static_item" => {
                let found = self.type_at(get("type"), scope);
                self.variables.set(full(), found);
            }
            "foreign_mod_item" => self.items(get("body"), scope),
            "macro_definition" | "attribute_item" | "inner_attribute_item" | "empty_statement" => {}
            _ => return false,
        }
        true
    }

    /// Each `use` makes a name in this module stand for a full path.
    fn import(&mut self, node: Node, start: &str, scope: &Scope) {
        match node.kind() {
            "identifier" | "crate" | "self" | "super" | "scoped_identifier" => {
                let path = plain(node);
                let name = split_last(&path).1;
                let name = if name == "self" { split_last(start).1 } else { name };
                self.import_name(&join(start, &path), name, scope);
            }
            "use_as_clause" => {
                let alias = text_of(node.get("alias"));
                if alias != "_" {
                    let path = node.get("path").map_or_else(String::new, plain);
                    self.import_name(&join(start, &path), &alias, scope);
                }
            }
            "scoped_use_list" => {
                let path = node.get("path").map_or_else(String::new, plain);
                if let Some(list) = node.get("list") {
                    self.import(list, &join(start, &path), scope);
                }
            }
            "use_list" => {
                for item in node.named() {
                    self.import(item, start, scope);
                }
            }
            "use_wildcard" => {
                let path = join(start, &node.first().map_or_else(String::new, plain));
                if !path.is_empty() {
                    self.out.globs.push((scope.module.clone(), scope.name(&path)));
                }
            }
            _ => {}
        }
    }

    fn import_name(&mut self, path: &str, name: &str, scope: &Scope) {
        let path = path.strip_suffix("::self").unwrap_or(path);
        let full = format!("{}::{name}", scope.module);
        let mut target = scope.name(path);
        if !["crate", "self", "super"].contains(&split_first(path).0) {
            // Another crate, or a module next to this one. Not the name itself.
            target.text = path.to_string();
            target.candidates.retain(|candidate| *candidate != full);
        }
        self.name_aliases.set(full, target);
    }

    fn type_item(&mut self, node: Node, scope: &Scope) {
        let form = form_of(node.kind()).unwrap_or_default();
        let named_by = node.get("name");
        let name = text_of(named_by);
        let decl = self.out.types.len();
        self.out.types.push(TypeDecl {
            full: format!("{}::{name}", scope.around),
            name,
            form: form.to_string(),
            line: named_by.unwrap_or(node).line(),
            end: node.last_line(),
            namespace: scope.module.clone(),
            owner: None,
            visibility: Some(visibility(node)),
            constructor: None,
            doc: self.docs.before(node.at.start_byte()),
        });
        let inner = Scope { owner: Some(Owner::Class(decl)), ..self.with_generics(node, scope) };
        let Some(body) = node.get("body") else { return };
        match form {
            "trait" => {
                for r#type in self.bounds(node.get("bounds"), &inner) {
                    let kind = "inherits".to_string();
                    self.out.heritage.push(Heritage { owner: Owner::Class(decl), r#type, kind });
                }
                for item in body.named() {
                    if item.is(&["function_item", "function_signature_item"]) {
                        self.function(item, &inner, "", true);
                    }
                }
            }
            "enum" => {
                for item in body.named().into_iter().filter(|c| c.kind() == "enum_variant") {
                    let kind = item.get("body").map(|inside| self.variant(inside, &inner));
                    self.field(decl, item.get("name"), item, "public".to_string(), kind);
                }
            }
            _ if body.kind() == "field_declaration_list" => {
                for item in body.named().into_iter().filter(|c| c.kind() == "field_declaration") {
                    let kind = self.type_at(item.get("type"), &inner);
                    self.field(decl, item.get("name"), item, visibility(item), Some(kind));
                }
            }
            _ => {
                // struct Name(A, pub B);
                let (mut public, mut start, mut count) = ("private", None, 0);
                for item in body.named() {
                    if item.kind() == "visibility_modifier" {
                        (public, start) = ("public", Some(item));
                    } else if item.kind() != "attribute_item" {
                        self.out.fields.push(FieldDecl {
                            owner: decl,
                            name: count.to_string(),
                            line: item.line(),
                            end: item.last_line(),
                            visibility: public.to_string(),
                            r#type: Some(self.read_type(item, &inner)),
                            doc: self.docs.before(start.unwrap_or(item).at.start_byte()),
                        });
                        (public, start, count) = ("private", None, count + 1);
                    }
                }
            }
        }
    }

    fn field(&mut self, owner: usize, name: Option<Node>, node: Node, visibility: String, r#type: Option<Type>) {
        self.out.fields.push(FieldDecl {
            owner,
            name: text_of(name),
            line: name.unwrap_or(node).line(),
            end: node.last_line(),
            visibility,
            r#type,
            doc: self.docs.before(node.at.start_byte()),
        });
    }

    /// What an enum variant holds.
    fn variant(&self, node: Node, scope: &Scope) -> Type {
        let held = node.named().into_iter().filter(|c| !c.is(&["visibility_modifier", "attribute_item"]));
        let parts = held
            .map(|c| if c.kind() == "field_declaration" { self.type_at(c.get("type"), scope) } else { self.read_type(c, scope) })
            .collect();
        let mut text = node.shown();
        if let Some(end) = text.chars().last().filter(|end| *end == ')' || *end == '}') {
            text.pop();
            for last in [' ', ','] {
                if text.ends_with(last) {
                    text.pop();
                }
            }
            text += if end == '}' { " }" } else { ")" };
        }
        Type { text, parts, ..Type::default() }
    }

    fn implementation(&mut self, node: Node, scope: &Scope) {
        let mut inner = self.with_generics(node, scope);
        let owner = Owner::Type(self.type_at(node.get("type"), &inner));
        inner.owner = Some(owner.clone());
        let mut marker = String::new();
        if let Some(by) = node.get("trait") {
            if node.child(&["!"]).is_none() {
                let r#type = self.read_type(by, &inner);
                self.out.heritage.push(Heritage { owner, r#type, kind: "implements".to_string() });
            }
            let shown = by.shown();
            let (head, args) = shown.split_at(shown.find('<').unwrap_or(shown.len()));
            marker = format!("{}{args}", split_last(head).1);
        }
        for item in named_in(node.get("body")) {
            if item.kind() == "function_item" {
                self.function(item, &inner, &marker, false);
            }
        }
    }

    fn function(&mut self, node: Node, scope: &Scope, from: &str, in_trait: bool) {
        let named_by = node.get("name");
        let inner = self.with_generics(node, scope);
        let parameters = node.get("parameters");
        let (mut params, mut has_self) = (vec![], false);
        for item in named_in(parameters) {
            match item.kind() {
                "self_parameter" => has_self = true,
                "parameter" => {
                    let pattern = text_of(item.get("pattern"));
                    if pattern == "self" {
                        has_self = true;
                    } else {
                        let kind = self.type_at(item.get("type"), &inner);
                        params.push(Param { name: Some(squeeze(&pattern)), r#type: Some(kind) });
                    }
                }
                "variadic_parameter" => {
                    params.push(Param { name: None, r#type: Some(untyped("...".to_string())) });
                }
                _ => {}
            }
        }
        let name = text_of(named_by);
        let body = node.get("body");
        let steps = body.map(|body| {
            // What's declared inside the function belongs to it, not to the type around it
            let inside = Scope { around: format!("{}::{name}", scope.around), ..inner.clone() };
            let mut out = vec![];
            for param in parameters.map_or_else(Vec::new, Node::children) {
                if let Some(pattern) = param.get("pattern").filter(|pattern| pattern.kind() != "identifier") {
                    self.bind(pattern, None, None, &mut out);
                }
            }
            self.block(body, &inside, &mut out);
            out
        });
        let is_public = in_trait || !from.is_empty();
        self.out.functions.push(FuncDecl {
            name,
            line: named_by.unwrap_or(node).line(),
            end: node.last_line(),
            role: if body.is_some() { "definition" } else { "declaration" }.to_string(),
            params,
            owner: scope.owner.clone(),
            namespace: scope.around.clone(),
            r#trait: from.to_string(),
            suffix: String::new(),
            returns: node.get("return_type").map(|returns| self.read_type(returns, &inner)),
            visibility: Some(if is_public { "public".to_string() } else { visibility(node) }),
            r#virtual: in_trait && has_self,
            r#abstract: in_trait && body.is_none(),
            r#static: scope.owner.is_some() && !has_self,
            signature: None,
            body: steps,
            doc: self.docs.before(node.at.start_byte()),
        });
    }

    // ---- Bodies ----

    fn block(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        let (mut body, mut result) = (vec![], Expr::Unknown);
        let bare = Scope { owner: None, ..scope.clone() };
        for item in node.named() {
            if !item.is(&["label", "attribute_item"]) && !self.item(item, &bare) {
                result = self.expression(item, scope, &mut body);
            }
        }
        out.push(Step::Block { body });
        // What a block gives can depend on its own variables, so only simple results are kept
        if matches!(result, Expr::Typed { .. } | Expr::This) { result } else { Expr::Unknown }
    }

    fn branch(&mut self, node: Option<Node>, scope: &Scope) -> Vec<Step> {
        let mut out = vec![];
        self.at(node, scope, &mut out);
        out
    }

    /// The variables a pattern creates.
    fn bind(&self, mut pattern: Node, kind: Option<Type>, value: Option<Expr>, out: &mut Vec<Step>) {
        while pattern.is(&["mut_pattern", "ref_pattern", "reference_pattern", "match_pattern"]) {
            let mut inside = pattern.named().into_iter().filter(|c| c.kind() != "mutable_specifier");
            let next = if pattern.kind() == "match_pattern" { inside.next() } else { inside.last() };
            match next {
                Some(next) => pattern = next,
                None => break,
            }
        }
        if pattern.kind() == "identifier" {
            out.push(Step::Bind { name: pattern.text(), r#type: kind, value });
            return;
        }
        if let (Some(value), "tuple_struct_pattern") = (&value, pattern.kind()) {
            if let ("Some" | "Ok", [_, held]) = (text_of(pattern.get("type")).as_str(), &pattern.named()[..]) {
                self.bind(*held, None, Some(Expr::Element { of: Box::new(value.clone()) }), out);
                return;
            }
        }
        let mut stack = vec![pattern];
        while let Some(node) = stack.pop() {
            if node.is(&["identifier", "shorthand_field_identifier"]) {
                out.push(Step::Bind { name: node.text(), r#type: None, value: None });
            }
            let skip = node.get("type").filter(|_| node.kind().contains("pattern"));
            let condition = node.get("condition").filter(|_| node.kind() == "match_pattern");
            stack.extend(node.named().into_iter().filter(|c| Some(*c) != skip && Some(*c) != condition));
        }
    }

    fn parts(&mut self, node: Option<Node>, scope: &Scope, out: &mut Vec<Step>) -> Vec<Expr> {
        named_in(node).into_iter().map(|item| self.expression(item, scope, out)).collect()
    }

    fn at(&mut self, node: Option<Node>, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        node.map_or(Expr::Unknown, |node| self.expression(node, scope, out))
    }

    /// Adds the calls inside an expression, and says what the expression is.
    fn expression(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        let line = node.line();
        let get = |field| node.get(field);
        match node.kind() {
            "identifier" | "self" => {
                let name = node.text();
                if name == "self" {
                    return Expr::This;
                }
                return Expr::Name { full: Some(scope.name(&name)), name, implicit: false };
            }
            "scoped_identifier" => return self.scoped(node, scope),
            "block" => return self.block(node, scope, out),
            "unsafe_block" | "async_block" | "const_block" | "try_block" => {
                return node.last().map_or(Expr::Unknown, |body| self.block(body, scope, out));
            }
            "expression_statement" => return self.at(node.first(), scope, out),
            "let_declaration" => self.local(node, scope, out),
            "parenthesized_expression" | "reference_expression" | "unary_expression" => {
                let mut found = Expr::Unknown;
                for item in node.named().into_iter().filter(|c| c.kind() != "mutable_specifier") {
                    found = self.expression(item, scope, out);
                }
                return found;
            }
            "try_expression" => return Expr::Element { of: Box::new(self.at(node.first(), scope, out)) },
            "field_expression" => {
                let of = Box::new(self.at(get("value"), scope, out));
                return Expr::Member { of, name: text_of(get("field")) };
            }
            "index_expression" => {
                let is_range = node.named().get(1).is_some_and(|index| index.kind() == "range_expression");
                let mut found = self.parts(Some(node), scope, out).into_iter();
                let of = found.next().unwrap_or(Expr::Unknown);
                // A range gives a slice of the same type, anything else gives one element
                return if is_range { of } else { Expr::Element { of: Box::new(of) } };
            }
            "call_expression" => return self.call(node, scope, out),
            "struct_expression" => {
                self.parts(get("body"), scope, out);
                return Expr::Typed { r#type: self.type_at(get("name"), scope) };
            }
            "field_initializer" => {
                self.at(get("value"), scope, out);
            }
            "type_cast_expression" => {
                self.at(get("value"), scope, out);
                return Expr::Typed { r#type: self.type_at(get("type"), scope) };
            }
            "if_expression" => {
                let mut body = vec![];
                self.at(get("condition"), scope, &mut body);
                let then = self.branch(get("consequence"), scope);
                let otherwise = self.branch(get("alternative").and_then(Node::first), scope);
                let condition = get("condition").map_or_else(String::new, Node::shown);
                body.push(Step::If { line, condition, then, otherwise });
                out.push(Step::Block { body });
            }
            "let_condition" => {
                let value = self.at(get("value"), scope, out);
                if let Some(pattern) = get("pattern") {
                    self.bind(pattern, None, Some(value), out);
                }
            }
            "match_expression" => {
                let value = self.at(get("value"), scope, out);
                let mut cases = vec![];
                for arm in named_in(get("body")).into_iter().filter(|c| c.kind() == "match_arm") {
                    let (mut inside, mut label) = (vec![], String::new());
                    if let Some(pattern) = arm.get("pattern") {
                        self.bind(pattern, None, Some(value.clone()), &mut inside);
                        self.at(pattern.get("condition"), scope, &mut inside);
                        label = pattern.shown();
                    }
                    self.at(arm.get("value"), scope, &mut inside);
                    cases.push((label, inside));
                }
                out.push(Step::Switch { line, on: get("value").map_or_else(String::new, shown), cases });
            }
            "for_expression" => {
                let over = self.at(get("value"), scope, out);
                let mut body = vec![];
                if let Some(pattern) = get("pattern") {
                    self.bind(pattern, None, Some(Expr::Element { of: Box::new(over) }), &mut body);
                }
                self.at(get("body"), scope, &mut body);
                out.push(Step::Loop { line, text: until(node, get("body")), body });
            }
            "while_expression" | "loop_expression" => {
                let mut body = vec![];
                self.at(get("condition"), scope, &mut body);
                self.at(get("body"), scope, &mut body);
                out.push(Step::Loop { line, text: until(node, get("body")), body });
            }
            "closure_expression" => {
                let mut body = vec![];
                for item in named_in(get("parameters")) {
                    let is_parameter = item.kind() == "parameter";
                    let stated = item.get("type").filter(|_| is_parameter);
                    let pattern = if is_parameter { item.get("pattern") } else { Some(item) };
                    if let Some(pattern) = pattern {
                        self.bind(pattern, stated.map(|stated| self.read_type(stated, scope)), None, &mut body);
                    }
                }
                self.at(get("body"), scope, &mut body);
                out.push(Step::Closure { line, text: until(node, get("body")), body });
            }
            "return_expression" => {
                let value = node.first();
                self.at(value, scope, out);
                out.push(Step::Return { line, text: value.map(shown) });
            }
            // Macros are read as plain text
            "macro_invocation" | "attribute_item" | "label" | "lifetime" => {}
            kind if kind.ends_with("_literal") => {}
            _ => {
                self.parts(Some(node), scope, out);
            }
        }
        Expr::Unknown
    }

    fn local(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) {
        let value = node.get("value").map(|value| self.expression(value, scope, out));
        if let Some(other) = node.get("alternative") {
            let shown = until(node, Some(other));
            let condition = shown.strip_suffix("else").unwrap_or(&shown).trim().to_string();
            let otherwise = self.branch(Some(other), scope);
            out.push(Step::If { line: node.line(), condition, then: vec![], otherwise });
        }
        let stated = node.get("type").filter(|stated| !stated.bytes().contains(&b'_'));
        if let Some(pattern) = node.get("pattern") {
            self.bind(pattern, stated.map(|stated| self.read_type(stated, scope)), value, out);
        }
    }

    fn scoped(&self, node: Node, scope: &Scope) -> Expr {
        let name = text_of(node.get("name"));
        let nowhere = |text: &str| Ref { text: text.to_string(), ..Ref::default() };
        let Some(path) = node.get("path") else {
            let only = Ref { text: name.clone(), candidates: vec![name.clone()], loose: false };
            return Expr::Name { name, full: Some(only), implicit: false };
        };
        if path.kind() == "bracketed_type" {
            let inside = path.first();
            let r#type = match inside.filter(|inside| inside.kind() == "qualified_type") {
                Some(inside) => {
                    // <T as Trait>::name
                    let kind = self.type_at(inside.get("type"), scope);
                    if kind.bounds.is_some() { self.type_at(inside.get("alias"), scope) } else { kind }
                }
                None => self.type_at(inside, scope),
            };
            return Expr::Scoped { r#type, full: nowhere(&name), name, exact: false };
        }
        let shown = plain(path);
        let full = format!("{shown}::{name}");
        if shown == "Self" {
            return Expr::Scoped { r#type: self_type(), name, full: nowhere(&full), exact: false };
        }
        let r#type = if path.kind() == "generic_type" {
            self.read_type(path, scope)
        } else if shown.starts_with("Self::") {
            untyped(shown)
        } else {
            self.known(shown, scope)
        };
        Expr::Scoped { r#type, name, full: scope.name(&full), exact: false }
    }

    fn call(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        let (Some(func), args) = (node.get("function"), node.get("arguments")) else { return Expr::Unknown };
        let inner = Some(func).filter(|func| func.kind() == "generic_function").and_then(|func| func.get("function"));
        let inner = inner.unwrap_or(func);
        let full = plain(inner);
        let (qualifier, name) =
            if inner.is(&["identifier", "scoped_identifier"]) { split_last(&full) } else { ("", "") };
        if starts_upper(name) {
            // Some(x), Reading::Celsius(x) and StationId(x) make a value. They don't call anything.
            let made = self.parts(args, scope, out).into_iter().next();
            let r#type = match (name, made) {
                ("Some" | "Ok", Some(Expr::Typed { r#type: held })) => Type {
                    text: format!("{name}({})", held.text),
                    parts: vec![held.clone()],
                    element: Some(Box::new(held)),
                    ..Type::default()
                },
                // A variant, so its type is the enum
                _ if qualifier == "Self" || (name == "Self" && !starts_upper(split_last(qualifier).1)) => self_type(),
                _ if starts_upper(split_last(qualifier).1) => self.type_at(inner.get("path"), scope),
                _ => Type { name: Some(scope.name(&full)), ..untyped(full) },
            };
            return Expr::Typed { r#type };
        }
        let target = self.expression(inner, scope, out);
        let mut made = self.parts(args, scope, out);
        let call = Expr::Call { func: Box::new(target) };
        out.push(Step::Call { line: node.line(), text: shown(node), call: call.clone(), if_found: false });
        if name == "new" && split_last(qualifier).1 == "Box" && made.len() == 1 {
            if let Some(held @ (Expr::Typed { .. } | Expr::Call { .. })) = made.pop() {
                return held;
            }
        }
        call
    }
}

/// Which folder each crate's modules start in.
pub struct Rust {
    grammar: tree_sitter::Language,
    /// Folder, then the crate's name
    roots: HashMap<String, String>,
    packages: HashMap<String, String>,
    /// The files that modules start from
    starts: HashSet<String>,
    project: String,
}

/// The folder a path is in, or "" at the top.
fn folder_of(path: &str) -> &str {
    path.rsplit_once('/').map_or("", |(folder, _)| folder)
}

/// A path below a folder, without the `.` and empty parts that a Cargo.toml may write.
fn below(folder: &str, path: &str) -> String {
    let start = if path.starts_with('/') { "/" } else { "" };
    let folder = if start.is_empty() { folder } else { "" };
    let parts = folder.split('/').chain(path.split('/')).filter(|part| !part.is_empty() && *part != ".");
    start.to_string() + &parts.collect::<Vec<_>>().join("/")
}

impl Rust {
    pub fn new(files: &ProjectFiles) -> Self {
        let not_word = Regex::new(r"[^\p{L}\p{N}_]").expect("a fixed pattern");
        let mut found = Rust {
            grammar: tree_sitter_rust::LANGUAGE.into(),
            roots: HashMap::new(),
            packages: HashMap::new(),
            starts: HashSet::new(),
            project: not_word.replace_all(files.name, "_").into_owned(),
        };
        let known: HashSet<&str> = files.paths().collect();
        for path in files.paths().filter(|path| path.rsplit('/').next() == Some("Cargo.toml")) {
            if let Some(data) = files.read(path).and_then(|data| String::from_utf8(data).ok()?.parse().ok()) {
                found.package(folder_of(path), &data, &known);
            }
        }
        found
    }

    fn package(&mut self, folder: &str, data: &toml::Table, known: &HashSet<&str>) {
        let of = |table: Option<&toml::Value>, key: &str| Some(table?.get(key)?.as_str()?.to_string());
        let Some(package) = of(data.get("package"), "name").filter(|name| !name.is_empty()) else { return };
        let package = package.replace('-', "_");
        self.packages.insert(folder.to_string(), package.clone());
        let library = data.get("lib");
        let mut starts = vec![
            (of(library, "path").unwrap_or("src/lib.rs".to_string()), of(library, "name")),
            ("src/main.rs".to_string(), None),
        ];
        for tool in data.get("bin").and_then(toml::Value::as_array).into_iter().flatten() {
            starts.extend(of(Some(tool), "path").map(|path| (path, of(Some(tool), "name"))));
        }
        for (start, name) in starts {
            let start = below(folder, &start);
            let place = folder_of(&start).to_string();
            if known.contains(start.as_str()) && !self.roots.contains_key(&place) {
                self.roots.insert(place, name.unwrap_or_else(|| package.clone()).replace('-', "_"));
                self.starts.insert(start);
            }
        }
    }

    /// The crate and module path of a file. It follows the folders.
    fn module(&self, path: &str) -> String {
        let mut start = folder_of(path);
        let (name, rest) = loop {
            let rest = path[start.len()..].trim_start_matches('/');
            // src/bin/tool.rs is a crate of its own
            let root = self.roots.get(start).filter(|_| rest.split('/').next() != Some("bin"));
            if let Some(name) = root.or_else(|| self.packages.get(start)) {
                break (name, rest);
            }
            if start.is_empty() {
                break (&self.project, rest);
            }
            start = folder_of(start);
        };
        let rest = rest.rsplit_once('.').map_or(rest, |(stem, _)| stem);
        let mut parts: Vec<&str> = rest.split('/').collect();
        if parts.last() == Some(&"mod") || parts == ["lib"] || parts == ["main"] || self.starts.contains(path) {
            parts.pop();
        }
        let parts = parts.into_iter().map(|part| part.replace('-', "_"));
        std::iter::once(name.clone()).chain(parts).collect::<Vec<_>>().join("::")
    }
}

impl Scanner for Rust {
    fn extensions(&self) -> &'static [&'static str] {
        &["rs"]
    }

    fn language(&self) -> Language {
        Language {
            name: "rust".to_string(),
            override_is_virtual: false,
            library: library(SAME, ELEMENT),
        }
    }

    fn read(&mut self, path: &str, source: &[u8]) -> File {
        let tree = parse(&self.grammar, source);
        let root = Node { at: tree.root_node(), source };
        let mut reader = Reader { docs: Docs::rust(root), ..Reader::default() };
        reader.items(Some(root), &Scope::module(self.module(path)));
        File {
            parse_errors: count_errors(root),
            type_aliases: reader.type_aliases.into_entries(),
            name_aliases: reader.name_aliases.into_entries(),
            variables: reader.variables.into_entries(),
            ..reader.out
        }
    }
}
