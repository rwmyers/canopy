//! C++, and C read as if it were C++.

use super::{library, Scanner};
use crate::docs::Docs;
use crate::syntax::{count_errors, cut, inside, parse, short, split_first, split_last, squeeze, until, Node, Table};
use regex::Regex;
use venation::facts::{Expr, FieldDecl, File, FuncDecl, Heritage, Language, Owner, Param, Ref, Step, Type, TypeDecl};

const ANONYMOUS: &str = "(anonymous)";
const TYPE_NAMES: &[&str] = &["type_identifier", "qualified_identifier", "template_type"];
const POINTERS: &[&str] = &[
    "pointer_declarator", "reference_declarator", "abstract_pointer_declarator", "abstract_reference_declarator",
];
const ARRAYS: &[&str] = &["array_declarator", "abstract_array_declarator"];
const FUNCTIONS: &[&str] = &["function_declarator", "abstract_function_declarator"];
const SMART: &[&str] = &["unique_ptr", "shared_ptr", "weak_ptr", "reference_wrapper"];
/// In order, because that's how they're compared with Python's.
const SMART_METHODS: &[&str] = &["expired", "get", "lock", "release", "reset", "swap", "use_count"];
/// Library types that hold values of their last type argument, or of the first one
const HOLDS_LAST: &[&str] = &["map", "unordered_map", "multimap", "unordered_multimap"];
const HOLDS_FIRST: &[&str] = &[
    "vector", "array", "list", "deque", "set", "unordered_set", "queue", "stack", "priority_queue", "optional",
    "span", "forward_list", "initializer_list", "atomic",
];
const CASTS: &[&str] = &["static_cast", "dynamic_cast", "reinterpret_cast", "const_cast"];
const CLOSURES: &[&str] = &["lambda_expression"];
const BLOCKS: &[&str] = &["compound_statement"];
/// Seen where a type name belongs when the code hides something behind a macro
const NOT_VALUES: &[&str] = &["sizeof_expression", "decltype", "alignof_expression", "string_literal", "number_literal"];

/// The form of a class, if that's what this kind of node is.
fn form_of(kind: &str) -> Option<&'static str> {
    Some(match kind {
        "class_specifier" => "class",
        "struct_specifier" => "struct",
        "union_specifier" => "union",
        "enum_specifier" => "enum",
        _ => return None,
    })
}

#[derive(Clone, Default)]
struct Scope {
    /// Namespaces and classes, outermost first
    names: Vec<String>,
    namespace: String,
    /// The class around, as its position in the file's types
    owner: Option<usize>,
    generics: Vec<String>,
    /// Namespaces opened with `using namespace`
    using: Vec<String>,
    /// Names brought in with `using a::b`
    aliases: Vec<(String, String)>,
}

impl Scope {
    fn inside(&self, name: &str) -> Scope {
        let mut inner = self.clone();
        inner.names.extend(name.split("::").map(String::from));
        inner
    }

    fn outside_classes(&self) -> Scope {
        Scope { owner: None, ..self.clone() }
    }

    fn full(&self, name: &str) -> String {
        let mut parts: Vec<&str> = self.names.iter().map(String::as_str).collect();
        parts.push(name);
        parts.join("::")
    }

    fn candidates(&self, name: &str) -> Vec<String> {
        if let Some(name) = name.strip_prefix("::") {
            return vec![name.to_string()];
        }
        let (first, rest) = split_first(name);
        let name = match self.aliases.iter().find(|(short, _)| short == first) {
            Some((_, full)) if rest.is_empty() => full.clone(),
            Some((_, full)) => format!("{full}::{rest}"),
            None => name.to_string(),
        };
        let mut found: Vec<String> = vec![];
        let mut add = |name: String| {
            if !found.contains(&name) {
                found.push(name);
            }
        };
        for depth in (0..=self.names.len()).rev() {
            let start: String = self.names[..depth].iter().flat_map(|name| [name.as_str(), "::"]).collect();
            add(format!("{start}{name}"));
            if self.names[..depth].last().is_none_or(|name| !name.ends_with(ANONYMOUS)) {
                add(format!("{start}{ANONYMOUS}::{name}"));
            }
            for space in &self.using {
                add(format!("{start}{space}::{name}"));
            }
        }
        found
    }

    fn name(&self, name: &str) -> Ref {
        let text = name.strip_prefix("::").unwrap_or(name).to_string();
        Ref { text, candidates: self.candidates(name), loose: true }
    }
}

/// A name without its template arguments.
fn plain(node: Node) -> String {
    match node.kind() {
        "template_type" | "template_function" | "template_method" => node.get("name").map_or_else(String::new, plain),
        "qualified_identifier" => {
            let part = |field| node.get(field).map_or_else(String::new, plain);
            format!("{}::{}", part("scope"), part("name"))
        }
        "dependent_name" => node.last().map_or_else(String::new, plain),
        _ => node.shown(),
    }
}

/// The last part of a qualified name.
fn tail(mut node: Node) -> Node {
    while node.kind() == "qualified_identifier" {
        match node.get("name") {
            Some(name) => node = name,
            None => break,
        }
    }
    node
}

/// What a declarator says: the name, and what wraps the type.
#[derive(Clone, Default)]
struct Declared<'t> {
    /// The node that holds the name
    name: Option<Node<'t>>,
    /// Such as "*" or "&", in source order
    marks: String,
    /// The function_declarator, if it declares a function
    function: Option<Node<'t>>,
    pointers: usize,
    arrays: usize,
    /// The type of a function pointer, after its result
    callback: String,
}

fn unwrap(node: Option<Node>) -> Declared {
    let (mut out, mut next) = (Declared::default(), node);
    while let Some(node) = next {
        let kind = node.kind();
        let mut inner = node.get("declarator");
        if node.is(POINTERS) {
            out.marks += &node.child(&["*", "&", "&&"]).map_or_else(String::new, Node::text);
            for part in node.children().into_iter().filter(|c| c.kind() == "type_qualifier") {
                out.marks += " ";
                out.marks += &part.text();
            }
            out.pointers += 1;
            inner = inner.or_else(|| {
                node.named().into_iter().rev().find(|c| !c.is(&["type_qualifier", "ms_call_modifier"]))
            });
        } else if node.is(ARRAYS) {
            out.arrays += 1;
            out.marks += &format!("[{}]", node.get("size").map_or_else(String::new, Node::shown));
        } else if node.is(FUNCTIONS) {
            let hidden = inner.filter(|c| c.is(&["parenthesized_declarator", "abstract_parenthesized_declarator"]));
            let within = hidden.and_then(Node::last).map(|last| unwrap(Some(last)));
            if let Some(within) = &within {
                if within.pointers > 0 {
                    let params = node.get("parameters").map_or_else(String::new, Node::shown);
                    out.callback = format!("({}){params}", within.marks);
                    out.name = within.name;
                    return out;
                }
            }
            out.function = Some(node);
            if let Some(within) = within {
                out.name = within.name;
                return out;
            }
        } else if ["parenthesized_declarator", "attributed_declarator", "variadic_declarator"].contains(&kind) {
            inner = inner.or_else(|| node.first());
        } else if kind == "abstract_parenthesized_declarator" {
            inner = node.first();
        } else if kind != "init_declarator" {
            out.name = Some(node);
            return out;
        }
        next = inner;
    }
    out
}

fn is_auto(kind: Node) -> bool {
    kind.is(&["placeholder_type_specifier", "auto", "decltype"])
}

/// The words of these kinds right inside a node.
fn words(node: Node, kinds: &[&str]) -> Vec<String> {
    node.children().into_iter().filter(|c| c.is(kinds)).map(Node::text).collect()
}

fn has(words: &[String], word: &str) -> bool {
    words.iter().any(|w| w == word)
}

/// Whether it ends in `= value`, with or without a semicolon.
fn ends_with_value(text: &str, value: &str) -> bool {
    let text = text.strip_suffix(';').unwrap_or(text).trim_end();
    text.strip_suffix(value).is_some_and(|start| start.trim_end().ends_with('='))
}

fn untyped(text: String) -> Type {
    Type { text, ..Type::default() }
}

fn bind(name: String, r#type: Option<Type>, value: Option<Expr>) -> Step {
    Step::Bind { name, r#type, value }
}

/// Reads one file.
struct Reader<'l> {
    docs: Docs<'l>,
    language: &'l Cpp,
    out: File,
    type_aliases: Table<Type>,
    variables: Table<Type>,
}

impl Reader<'_> {
    // ---- Types ----

    /// The type named by a specifier, without pointers or qualifiers.
    fn base_type(&self, node: Node, scope: &Scope) -> Type {
        let shown = node.shown();
        if node.kind() == "type_descriptor" {
            return self.described(node, scope);
        }
        if form_of(node.kind()).is_some() {
            return node.get("name").map_or_else(|| untyped(shown), |name| self.base_type(name, scope));
        }
        if node.is(&["dependent_type", "elaborated_type_specifier"]) {
            if let Some(last) = node.last() {
                return Type { text: shown, ..self.base_type(last, scope) };
            }
        }
        if !node.is(TYPE_NAMES) {
            return untyped(shown);
        }
        let name = plain(node);
        if scope.generics.contains(&name) {
            return Type { text: shown, bounds: Some(vec![]), ..Type::default() };
        }
        let end = tail(node);
        let args: Vec<Type> = match end.get("arguments") {
            Some(list) if end.kind() == "template_type" => {
                let kinds = list.named().into_iter().filter(|c| c.kind() == "type_descriptor");
                kinds.map(|c| self.described(c, scope)).collect()
            }
            _ => vec![],
        };
        let (bare, library) = (split_last(&name).1, name.starts_with("std::"));
        if library || !name.contains("::") {
            if let (Some(first), Some(last)) = (args.first(), args.last()) {
                if SMART.contains(&bare) {
                    return Type {
                        text: shown,
                        through: Some(Box::new(first.clone())),
                        hides: SMART_METHODS.iter().map(|name| name.to_string()).collect(),
                        parts: args,
                        ..Type::default()
                    };
                }
                if HOLDS_LAST.contains(&bare) || HOLDS_FIRST.contains(&bare) {
                    let holds = if HOLDS_LAST.contains(&bare) { last } else { first };
                    return Type {
                        text: shown,
                        element: Some(Box::new(holds.clone())),
                        name: (!library).then(|| scope.name(&name)),
                        parts: args,
                        ..Type::default()
                    };
                }
            }
        }
        Type { text: shown, name: (!library).then(|| scope.name(&name)), parts: args, ..Type::default() }
    }

    /// The type in a type_descriptor, such as a template argument or a cast.
    fn described(&self, node: Node, scope: &Scope) -> Type {
        match node.get("type") {
            Some(kind) => self.full_type(node, kind, &unwrap(node.get("declarator")), scope),
            None => untyped(node.shown()),
        }
    }

    /// A type with its qualifiers and pointers. `node` holds the qualifiers.
    fn full_type(&self, node: Node, kind: Node, declared: &Declared, scope: &Scope) -> Type {
        let base = self.base_type(kind, scope);
        let (mut before, mut after) = (vec![], String::new());
        for part in node.children().into_iter().filter(|c| c.kind() == "type_qualifier") {
            let word = part.text();
            if word != "const" && word != "volatile" {
                continue;
            }
            if part.at.start_byte() < kind.at.start_byte() {
                before.push(word);
            } else if part.at.start_byte() > kind.at.start_byte() {
                after = after + " " + &word;
            }
        }
        let before = if before.is_empty() { String::new() } else { before.join(" ") + " " };
        let mut shown = format!("{before}{}{after}{}", base.text, declared.marks);
        if !declared.callback.is_empty() {
            return untyped(format!("{shown} {}", declared.callback));
        }
        if let (Some(function), None) = (declared.function, declared.name) {
            shown += &function.get("parameters").map_or_else(String::new, Node::shown);
            return untyped(shown);
        }
        if declared.arrays > 0 {
            return Type { text: shown, parts: vec![base.clone()], element: Some(Box::new(base)), ..Type::default() };
        }
        if declared.pointers > 0 {
            // Indexing or looping over a pointer gives what it points to
            return Type { text: shown, parts: vec![base.clone()], through: Some(Box::new(base)), ..Type::default() };
        }
        Type { text: shown, ..base }
    }

    // ---- Declarations ----

    /// Reads everything declared directly inside a node.
    fn declarations(&mut self, node: Node, scope: &Scope, visibility: Option<&str>) -> Scope {
        let (mut scope, mut visibility) = (scope.clone(), visibility.map(String::from));
        for item in node.named() {
            if item.kind() == "access_specifier" {
                let shown = item.shown();
                visibility = Some(shown.split(' ').next().unwrap_or("").trim_end_matches(':').to_string());
                continue;
            }
            if let Some(after) = self.declaration(item, &scope, visibility.as_deref()) {
                scope = after;
            }
        }
        scope
    }

    /// Reads one. It answers with a scope if that changes for what comes next.
    fn declaration(&mut self, node: Node, scope: &Scope, visibility: Option<&str>) -> Option<Scope> {
        match node.kind() {
            "namespace_definition" => {
                let mut inner = scope.inside(&node.get("name").map_or_else(|| ANONYMOUS.to_string(), plain));
                inner.namespace = inner.names.join("::");
                if let Some(body) = node.get("body") {
                    self.declarations(body, &inner, None);
                }
            }
            "using_declaration" => return Some(using(node, scope)),
            "alias_declaration" | "type_definition" => self.alias(node, scope, visibility),
            "template_declaration" => {
                let mut inner = scope.clone();
                for item in node.get("parameters").map_or_else(Vec::new, Node::named) {
                    if item.kind().contains("type_parameter") {
                        let names = item.named().into_iter().filter(|c| c.kind() == "type_identifier");
                        inner.generics.extend(names.map(Node::text));
                    }
                    if item.kind() == "template_template_parameter_declaration" {
                        inner.generics.extend(item.last().map(Node::text));
                    }
                }
                for item in node.named() {
                    if item.kind() != "template_parameter_list" {
                        self.declaration(item, &inner, visibility);
                    }
                }
            }
            kind if form_of(kind).is_some() => {
                self.class(node, scope, visibility, None);
            }
            "function_definition" => self.function(node, scope, visibility, node.get("declarator")),
            "declaration" | "field_declaration" => self.members(node, scope, visibility),
            "friend_declaration" | "template_instantiation" | "preproc_def" | "preproc_function_def"
            | "preproc_include" | "static_assert_declaration" => {}
            kind if kind.starts_with("preproc_")
                || ["linkage_specification", "declaration_list", "ERROR"].contains(&kind) =>
            {
                // Both sides of an #if are read
                let within = if kind == "linkage_specification" { node.get("body")? } else { node };
                if within.is(&["declaration", "function_definition"]) {
                    self.declaration(within, scope, visibility);
                } else {
                    return Some(self.declarations(within, scope, visibility));
                }
            }
            _ => {}
        }
        None
    }

    fn alias(&mut self, node: Node, scope: &Scope, visibility: Option<&str>) {
        let Some(kind) = node.get("type") else { return };
        if node.kind() == "alias_declaration" {
            if let Some(name) = node.get("name") {
                let found = self.described(kind, scope);
                self.type_aliases.set(scope.full(&name.text()), found);
            }
            return;
        }
        let declarators = node.all("declarator");
        if form_of(kind.kind()).is_some() {
            // typedef struct { ... } Name;
            let nameless = kind.get("name").is_none();
            let name = declarators.first().filter(|_| nameless).and_then(|first| unwrap(Some(*first)).name);
            self.class(kind, scope, visibility, name.map(plain));
            if nameless {
                return;
            }
        }
        for item in declarators {
            let declared = unwrap(Some(item));
            if let Some(name) = declared.name.map(Node::text).filter(|name| *name != plain(kind)) {
                let found = self.full_type(node, kind, &declared, scope);
                self.type_aliases.set(scope.full(&name), found);
            }
        }
    }

    /// Reads a class with its members, and answers with its position. `name` is for a nameless one.
    fn class(&mut self, node: Node, scope: &Scope, visibility: Option<&str>, name: Option<String>) -> Option<usize> {
        let body = node.get("body")?; // without one, it's a forward declaration
        let form = form_of(node.kind())?;
        let named_by = node.get("name");
        let mut name = match named_by.map(Node::shown).or(name) {
            Some(name) => name,
            None if form == "enum" || scope.owner.is_none() => format!("(anonymous {form})"),
            None => {
                // The members of a nameless struct or union belong to the class around it
                self.declarations(body, scope, visibility);
                return None;
            }
        };
        let full = scope.full(&name);
        if name.contains("::") {
            name = split_last(&name).1.to_string(); // class Outer::Inner { ... }
        }
        let decl = self.out.types.len();
        self.out.types.push(TypeDecl {
            constructor: Some(name.split('<').next().unwrap_or("").to_string()),
            name,
            form: form.to_string(),
            line: named_by.unwrap_or(node).line(),
            end: node.last_line(),
            namespace: scope.namespace.clone(),
            owner: scope.owner,
            visibility: scope.owner.and(visibility).map(String::from),
            full: full.clone(),
            doc: self.doc(node),
        });
        let around = scope.names.join("::");
        let within = full.strip_prefix(&around).unwrap_or(&full);
        let mut inner = scope.inside(within.strip_prefix("::").unwrap_or(within));
        inner.owner = Some(decl);
        if form == "enum" {
            for item in body.named().into_iter().filter(|c| c.kind() == "enumerator") {
                self.out.fields.push(FieldDecl {
                    owner: decl,
                    name: item.get("name").map_or_else(String::new, Node::text),
                    line: item.line(),
                    end: item.last_line(),
                    visibility: "public".to_string(),
                    r#type: None,
                    doc: self.doc(item),
                });
            }
            return Some(decl);
        }
        for item in node.child(&["base_class_clause"]).map_or_else(Vec::new, Node::named) {
            if item.is(TYPE_NAMES) {
                let r#type = self.base_type(item, scope);
                self.out.heritage.push(Heritage { owner: Owner::Class(decl), r#type, kind: "inherits".to_string() });
            }
        }
        self.declarations(body, &inner, Some(if form == "class" { "private" } else { "public" }));
        Some(decl)
    }

    /// Fields, method declarations and variables. One statement can hold several.
    fn members(&mut self, node: Node, scope: &Scope, visibility: Option<&str>) {
        let kind = node.get("type");
        let is_extern = has(&words(node, &["storage_class_specifier", "virtual", "type_qualifier"]), "extern");
        let declarators = node.all("declarator");
        if let Some(kind) = kind.filter(|kind| form_of(kind.kind()).is_some() && kind.get("body").is_some()) {
            let nameless = declarators.first().filter(|_| kind.get("name").is_none());
            let name = nameless.map(|first| {
                format!("(type of {})", unwrap(Some(*first)).name.map_or_else(String::new, plain))
            });
            let made = self.class(kind, scope, visibility, name.clone());
            if let (Some(name), Some(made)) = (name, made) {
                let (form, full) = (self.out.types[made].form.clone(), self.out.types[made].full.clone());
                for item in declarators {
                    let declared = unwrap(Some(item));
                    let shown = Type {
                        text: format!("{form} {{…}}{}", declared.marks),
                        name: Some(Ref { text: name.clone(), candidates: vec![full.clone()], loose: false }),
                        ..Type::default()
                    };
                    self.variable(&declared, shown, scope, visibility, item);
                }
                return;
            }
        }
        for item in declarators {
            let declared = unwrap(Some(item));
            let Some(name) = declared.name else { continue };
            if declared.function.is_some() || name.kind() == "operator_cast" {
                self.function(node, scope, visibility, Some(item));
            } else if let Some(kind) = kind.filter(|_| !is_extern) {
                let shown = self.full_type(node, kind, &declared, scope);
                self.variable(&declared, shown, scope, visibility, item);
            }
        }
    }

    fn variable(&mut self, declared: &Declared, kind: Type, scope: &Scope, visibility: Option<&str>, node: Node) {
        let Some(name) = declared.name else { return };
        if let Some(owner) = scope.owner {
            if name.is(&["field_identifier", "identifier"]) {
                self.out.fields.push(FieldDecl {
                    owner,
                    name: name.text(),
                    line: name.line(),
                    end: node.last_line(),
                    visibility: visibility.filter(|v| !v.is_empty()).unwrap_or("public").to_string(),
                    r#type: Some(kind),
                    doc: self.doc_of_field(node),
                });
            }
        } else if name.kind() == "identifier" {
            self.variables.set(scope.full(&name.text()), kind);
        }
    }

    /// The comment before or after a declaration, which can be inside a `template` or `typedef`.
    fn doc(&self, node: Node) -> Option<String> {
        const AROUND: &[&str] =
            &["template_declaration", "type_definition", "declaration", "field_declaration", "linkage_specification"];
        let mut whole = node;
        while let Some(around) = whole.parent().filter(|around| around.is(AROUND)) {
            whole = around;
        }
        self.docs.before(whole.at.start_byte()).or_else(|| self.docs.after(whole.at.end_byte()))
    }

    /// One statement can declare several fields. What's before it is about all of them.
    fn doc_of_field(&self, declarator: Node) -> Option<String> {
        let whole = declarator.parent()?;
        let end = declarator.at.end_byte();
        // Its default value isn't part of the declarator
        let comma = whole.children().into_iter().find(|c| c.kind() == "," && c.at.start_byte() >= end);
        let own = self.docs.after(comma.unwrap_or(whole).at.end_byte());
        own.or_else(|| self.docs.before(whole.at.start_byte()))
    }

    fn function(&mut self, node: Node, scope: &Scope, visibility: Option<&str>, declarator: Option<Node>) {
        let declared = unwrap(declarator);
        let Some(name) = declared.name else { return };
        let end = tail(name);
        let is_cast = end.kind() == "operator_cast";
        let plain_head = declared.function.filter(|_| !(name.kind() == "qualified_identifier" && is_cast));
        let (head, result, shown) = match plain_head {
            Some(head) => (head, node.get("type"), plain(end)),
            None if is_cast => {
                let Some(head) = unwrap(end.get("declarator")).function else { return };
                let result = end.get("type");
                (head, result, format!("operator {}", result.map_or_else(String::new, Node::shown)))
            }
            None => return,
        };
        let mut owner = scope.owner.map(Owner::Class);
        // Inside A::B::f, names are looked up in A::B and A first
        let mut inner = scope.clone();
        if name.kind() == "qualified_identifier" {
            let full = plain(name);
            let qualifier = full.strip_suffix(&format!("::{}", plain(end))).unwrap_or(&full);
            owner = Some(Owner::Type(Type {
                text: qualifier.to_string(),
                name: Some(scope.name(qualifier)),
                ..Type::default()
            }));
            if !qualifier.is_empty() {
                inner = scope.inside(qualifier.strip_prefix("::").unwrap_or(qualifier));
                inner.owner = None;
            }
        }
        let body = node.get("body");
        let words = words(node, &["storage_class_specifier", "virtual"]);
        let is_virtual = has(&words, "virtual");
        let ends = node.shown();
        let default = node.child(&["default_method_clause"]).is_some() || ends_with_value(&ends, "default");
        let returns = match head.child(&["trailing_return_type"]) {
            Some(trailing) => trailing.first().map(|kind| self.described(kind, &inner)),
            None => result.map(|result| {
                let declared = Declared { name: Some(name), function: None, ..declared.clone() };
                self.full_type(node, result, &declared, &inner)
            }),
        };
        let params = self.params(head, &inner);
        let is_const = head.children().into_iter().any(|c| c.kind() == "type_qualifier" && c.bytes() == b"const");
        let decl = FuncDecl {
            name: shown,
            line: name.line(),
            end: node.last_line(),
            role: if body.is_some() || default { "definition" } else { "declaration" }.to_string(),
            owner,
            namespace: scope.namespace.clone(),
            r#trait: String::new(),
            suffix: if is_const { " const" } else { "" }.to_string(),
            returns,
            visibility: scope.owner.and(visibility).map(String::from),
            r#virtual: is_virtual || head.child(&["virtual_specifier"]).is_some(),
            r#abstract: body.is_none() && is_virtual && ends_with_value(&ends, "0"),
            r#static: has(&words, "static") && scope.owner.is_some(),
            signature: Some(params.iter().map(|param| self.signature(param)).collect()),
            params,
            body: body.map(|body| self.body(node, body, &inner)),
            doc: self.doc(node),
        };
        self.out.functions.push(decl);
    }

    fn params(&self, head: Node, scope: &Scope) -> Vec<Param> {
        let mut out: Vec<Param> = vec![];
        for item in head.get("parameters").map_or_else(Vec::new, Node::children) {
            if item.kind() == "..." {
                out.push(Param { name: None, r#type: Some(untyped("...".to_string())) });
            } else if item.is(&[
                "parameter_declaration", "optional_parameter_declaration", "variadic_parameter_declaration",
            ]) {
                let Some(kind) = item.get("type") else { continue };
                let declared = unwrap(item.get("declarator"));
                let mut shown = self.full_type(item, kind, &declared, scope);
                if item.kind().starts_with("variadic") {
                    shown.text += "...";
                }
                out.push(Param { name: declared.name.map(Node::text), r#type: Some(shown) });
            }
        }
        if let [Param { name: None, r#type: Some(only) }] = &out[..] {
            if only.text == "void" {
                return vec![];
            }
        }
        out
    }

    /// A parameter type without what may differ between a declaration and its definition.
    fn signature(&self, param: &Param) -> String {
        let text = param.r#type.as_ref().map_or("", |kind| &kind.text);
        let mut value = self.language.qualifier.replace_all(text, "").into_owned();
        if !value.contains(['*', '&', '[', '(']) {
            value = self.language.constness.replace_all(&value, "").into_owned();
        }
        self.language.size.replace_all(&value, "*").replace(' ', "")
    }

    // ---- Bodies ----

    fn body(&mut self, function: Node, node: Node, scope: &Scope) -> Vec<Step> {
        let mut out = vec![];
        for item in function.named().into_iter().filter(|c| c.kind() == "field_initializer_list") {
            for entry in item.named() {
                for value in entry.named().into_iter().skip(1) {
                    self.parts(value, scope, &mut out);
                }
            }
        }
        self.statement(node, scope, &mut out);
        out
    }

    fn block(&mut self, node: Option<Node>, scope: &Scope) -> Vec<Step> {
        let mut out = vec![];
        if let Some(node) = node {
            self.statement(node, scope, &mut out);
        }
        out
    }

    fn statement(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) {
        let line = node.line();
        let get = |field| node.get(field);
        match node.kind() {
            "compound_statement" => {
                let (mut scope, mut body) = (scope.clone(), vec![]);
                for item in node.named() {
                    match item.kind() {
                        "using_declaration" => scope = using(item, &scope),
                        "alias_declaration" | "type_definition" => self.alias(item, &scope, None),
                        _ => self.statement(item, &scope, &mut body),
                    }
                }
                out.push(Step::Block { body });
            }
            "declaration" => self.local(node, scope, out),
            kind if form_of(kind).is_some() => {
                self.class(node, &scope.outside_classes(), None, None);
            }
            "if_statement" => {
                let mut before = vec![];
                let condition = self.condition(get("condition"), scope, &mut before);
                let other = get("alternative").map(|other| {
                    Some(other).filter(|other| other.kind() == "else_clause").and_then(Node::last).unwrap_or(other)
                });
                let otherwise = self.block(other, scope);
                let then = self.block(get("consequence"), scope);
                before.push(Step::If { line, condition, then, otherwise });
                out.push(Step::Block { body: before });
            }
            "for_statement" => {
                let (mut before, mut body) = (vec![], vec![]);
                if let Some(first) = get("initializer") {
                    self.statement(first, scope, &mut before);
                }
                if let Some(condition) = get("condition") {
                    self.expression(condition, scope, &mut body);
                }
                body.extend(self.block(get("body"), scope));
                if let Some(update) = get("update") {
                    self.expression(update, scope, &mut body);
                }
                before.push(Step::Loop { line, text: until(node, get("body")), body });
                out.push(Step::Block { body: before });
            }
            "for_range_loop" => {
                let (mut before, mut body) = (vec![], vec![]);
                if let Some(first) = get("initializer") {
                    self.statement(first, scope, &mut before);
                }
                let over = get("right").map_or(Expr::Unknown, |over| self.expression(over, scope, &mut before));
                let declared = unwrap(get("declarator"));
                if let (Some(name), Some(kind)) = (declared.name, get("type")) {
                    body.push(if is_auto(kind) {
                        bind(name.text(), None, Some(Expr::Element { of: Box::new(over) }))
                    } else {
                        bind(name.text(), Some(self.full_type(node, kind, &declared, scope)), None)
                    });
                }
                body.extend(self.block(get("body"), scope));
                before.push(Step::Loop { line, text: until(node, get("body")), body });
                out.push(Step::Block { body: before });
            }
            "while_statement" => {
                let mut body = vec![];
                self.condition(get("condition"), scope, &mut body);
                body.extend(self.block(get("body"), scope));
                out.push(Step::Loop { line, text: until(node, get("body")), body });
            }
            "do_statement" => {
                let mut body = self.block(get("body"), scope);
                let shown = self.condition(get("condition"), scope, &mut body);
                out.push(Step::Loop { line, text: format!("do while ({shown})"), body });
            }
            "switch_statement" => {
                let mut before = vec![];
                let on = self.condition(get("condition"), scope, &mut before);
                let cases = self.cases(get("body"), scope);
                before.push(Step::Switch { line, on, cases });
                out.push(Step::Block { body: before });
            }
            "try_statement" => {
                let clauses: Vec<Node> = node.children().into_iter().filter(|c| c.kind() == "catch_clause").collect();
                let handlers = clauses.into_iter().map(|clause| self.handler(clause, scope)).collect();
                let body = self.block(get("body"), scope);
                out.push(Step::Try { line, body, handlers });
            }
            "return_statement" => {
                let value = node.first();
                if let Some(value) = value {
                    self.expression(value, scope, out);
                }
                out.push(Step::Return { line, text: value.map(shown) });
            }
            kind if kind.ends_with("_statement")
                || kind.starts_with("preproc_")
                || ["init_statement", "else_clause", "ERROR"].contains(&kind) =>
            {
                for item in node.named() {
                    let is_name = kind.starts_with("preproc_")
                        && node.field_of(item).is_some_and(|field| field == "name" || field == "path");
                    if !is_name && !item.is(&["statement_identifier", "preproc_arg", "attribute_declaration"]) {
                        self.statement(item, scope, out);
                    }
                }
            }
            _ => {
                self.expression(node, scope, out);
            }
        }
    }

    fn handler(&mut self, clause: Node, scope: &Scope) -> (String, Vec<Step>) {
        let (mut label, mut body) = (String::new(), vec![]);
        if let Some(params) = clause.get("parameters") {
            label = inside(&params.shown()).trim().to_string();
            for entry in params.named() {
                let declared = unwrap(entry.get("declarator"));
                if let (Some(kind), Some(name)) = (entry.get("type"), declared.name) {
                    body.push(bind(name.text(), Some(self.full_type(entry, kind, &declared, scope)), None));
                }
            }
        }
        body.extend(self.block(clause.get("body"), scope));
        (if label.is_empty() { "...".to_string() } else { label }, body)
    }

    fn cases(&mut self, body: Option<Node>, scope: &Scope) -> Vec<(String, Vec<Step>)> {
        let (mut cases, mut waiting) = (vec![], vec![]);
        let mut items: Vec<Node> = body.map_or_else(Vec::new, Node::named);
        items.reverse();
        while let Some(item) = items.pop() {
            if item.kind().starts_with("preproc_") {
                items.extend(item.named().into_iter().filter(|c| c.kind() == "case_statement").rev());
                continue;
            }
            if item.kind() != "case_statement" {
                continue;
            }
            let value = item.get("value");
            waiting.push(value.map_or_else(|| "default".to_string(), Node::shown));
            let rest: Vec<Node> = item.named().into_iter().filter(|c| Some(*c) != value).collect();
            if rest.is_empty() {
                continue; // falls through to the next label
            }
            let mut inside = vec![];
            for entry in rest {
                self.statement(entry, scope, &mut inside);
            }
            cases.push((waiting.join(", "), inside));
            waiting.clear();
        }
        if !waiting.is_empty() {
            cases.push((waiting.join(", "), vec![]));
        }
        cases
    }

    /// Adds the calls in a condition, and returns its text without the parentheses.
    fn condition(&mut self, node: Option<Node>, scope: &Scope, out: &mut Vec<Step>) -> String {
        let Some(node) = node else { return "?".to_string() };
        for item in node.named() {
            if item.is(&["init_statement", "declaration"]) {
                self.statement(item, scope, out);
            } else {
                self.expression(item, scope, out);
            }
        }
        let shown = node.shown();
        if shown.starts_with('(') && shown.ends_with(')') {
            inside(&shown).trim().to_string()
        } else {
            shown
        }
    }

    fn local(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) {
        let kind = node.get("type");
        if let Some(kind) = kind.filter(|kind| form_of(kind.kind()).is_some() && kind.get("body").is_some()) {
            self.class(kind, &scope.outside_classes(), None, None);
        }
        // The value in `if (Foo* x = get())` sits next to its declarator
        let beside = node.get("value");
        for item in node.all("declarator") {
            // `Task task(queue);` reads the same as a function declaration. Inside a body it's
            // nearly always a variable.
            let mut declared = unwrap(Some(item));
            if declared.name.is_some() {
                declared.function = None;
            }
            let value = if item.kind() == "init_declarator" { item.get("value") } else { beside };
            let made = value.map(|value| self.expression(value, scope, out));
            let (Some(name), Some(kind)) = (declared.name, kind) else { continue };
            if name.kind() == "structured_binding_declarator" {
                out.extend(name.named().into_iter().map(|entry| bind(entry.text(), None, None)));
            } else if is_auto(kind) {
                out.push(bind(name.text(), None, made));
            } else {
                out.push(bind(name.text(), Some(self.full_type(node, kind, &declared, scope)), None));
                if constructs(node, item) {
                    let shown = squeeze(&format!("{} {}", kind.text(), item.text()));
                    out.push(self.construct(item.line(), shown, kind, scope));
                }
            }
        }
    }

    /// A call to the constructor, if the class has one.
    fn construct(&self, line: u64, shown: String, kind: Node, scope: &Scope) -> Step {
        Step::Call { line, text: cut(shown), call: Expr::New { r#type: self.base_type(kind, scope) }, if_found: true }
    }

    fn parts(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) {
        for item in node.named() {
            self.expression(item, scope, out);
        }
    }

    /// Adds the calls inside an expression, and says what the expression is.
    fn expression(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        let line = node.line();
        let get = |field| node.get(field);
        match node.kind() {
            "identifier" => {
                let name = node.text();
                Expr::Name { full: Some(scope.name(&name)), name, implicit: true }
            }
            "this" => Expr::This,
            "qualified_identifier" => scoped(node, scope),
            "parenthesized_expression" | "pointer_expression" => {
                let mut found = Expr::Unknown;
                for item in node.named() {
                    found = self.expression(item, scope, out);
                }
                found
            }
            "field_expression" => {
                let of = get("argument").map_or(Expr::Unknown, |of| self.expression(of, scope, out));
                let mut name = get("field");
                if let Some(dependent) = name.filter(|name| name.kind() == "dependent_name") {
                    name = dependent.last();
                }
                Expr::Member { of: Box::new(of), name: name.map_or_else(String::new, |name| plain(tail(name))) }
            }
            "subscript_expression" => {
                let of = get("argument").map_or(Expr::Unknown, |of| self.expression(of, scope, out));
                for item in node.named().into_iter().skip(1) {
                    self.parts(item, scope, out);
                }
                Expr::Element { of: Box::new(of) }
            }
            "call_expression" => self.call(node, scope, out),
            "new_expression" => {
                if let Some(args) = get("arguments") {
                    self.parts(args, scope, out);
                }
                let made = get("type").map_or_else(Type::default, |kind| self.base_type(kind, scope));
                let call = Expr::New { r#type: made.clone() };
                out.push(Step::Call { line, text: shown(node), call, if_found: false });
                Expr::Typed { r#type: made }
            }
            "cast_expression" => {
                if let Some(value) = get("value") {
                    self.expression(value, scope, out);
                }
                get("type").map_or(Expr::Unknown, |kind| Expr::Typed { r#type: self.described(kind, scope) })
            }
            "compound_literal_expression" => {
                if let Some(value) = get("value") {
                    self.parts(value, scope, out);
                }
                let Some(kind) = get("type") else { return Expr::Unknown };
                out.push(self.construct(line, shown(node), kind, scope));
                Expr::Typed { r#type: self.base_type(kind, scope) }
            }
            "lambda_expression" => {
                let mut body = vec![];
                if let Some(declarator) = get("declarator") {
                    for param in self.params(declarator, scope) {
                        body.extend(param.name.map(|name| bind(name, param.r#type, None)));
                    }
                }
                body.extend(self.block(get("body"), scope));
                out.push(Step::Closure { line, text: until(node, get("body")), body });
                Expr::Unknown
            }
            "conditional_expression" => {
                let mut condition = String::new();
                if let Some(asked) = get("condition") {
                    self.expression(asked, scope, out);
                    condition = asked.shown();
                }
                let (mut then, mut otherwise, mut result) = (vec![], vec![], Expr::Unknown);
                if let Some(side) = get("consequence") {
                    result = self.expression(side, scope, &mut then);
                }
                if let Some(side) = get("alternative") {
                    result = self.expression(side, scope, &mut otherwise);
                }
                out.push(Step::If { line, condition, then, otherwise });
                result
            }
            "assignment_expression" => {
                let found = get("left").map_or(Expr::Unknown, |left| self.expression(left, scope, out));
                if let Some(right) = get("right") {
                    self.expression(right, scope, out);
                }
                found
            }
            "declaration" => {
                self.local(node, scope, out);
                Expr::Unknown
            }
            "type_descriptor" => Expr::Unknown,
            _ if node.is(NOT_VALUES) || node.is(TYPE_NAMES) => Expr::Unknown,
            _ => {
                self.parts(node, scope, out);
                Expr::Unknown
            }
        }
    }

    fn call(&mut self, node: Node, scope: &Scope, out: &mut Vec<Step>) -> Expr {
        let (Some(func), args) = (node.get("function"), node.get("arguments")) else { return Expr::Unknown };
        let is_template = func.kind() == "template_function";
        let is_cast = is_template && CASTS.contains(&plain(func).as_str());
        let target = if is_cast || func.kind() == "primitive_type" {
            None
        } else if is_template {
            let name = plain(func);
            Some(Expr::Name { full: Some(scope.name(&name)), name, implicit: true })
        } else {
            Some(self.expression(func, scope, out))
        };
        if let Some(args) = args {
            self.parts(args, scope, out);
        }
        let Some(target) = target else {
            let kind = func.get("arguments").filter(|_| is_cast).and_then(Node::first);
            return kind.map_or(Expr::Unknown, |kind| Expr::Typed { r#type: self.described(kind, scope) });
        };
        let made = Expr::Call { func: Box::new(target) };
        // make_unique<Foo>(...) runs Foo's constructor
        let held = self.held_by_pointer(func, scope);
        let call = held.clone().map_or_else(|| made.clone(), |held| Expr::New { r#type: held });
        out.push(Step::Call { line: node.line(), text: shown(node), call, if_found: false });
        held.map_or(made, |held| Expr::Typed {
            r#type: Type {
                text: format!("pointer to {}", held.text),
                parts: vec![held.clone()],
                through: Some(Box::new(held)),
                hides: SMART_METHODS.iter().map(|name| name.to_string()).collect(),
                ..Type::default()
            },
        })
    }

    /// `std::make_unique<Foo>(...)` gives a pointer to `Foo`.
    fn held_by_pointer(&self, func: Node, scope: &Scope) -> Option<Type> {
        let end = tail(func);
        if end.kind() != "template_function" || !["make_unique", "make_shared"].contains(&plain(end).as_str()) {
            return None;
        }
        let kind = end.get("arguments")?.named().into_iter().find(|c| c.kind() == "type_descriptor")?;
        Some(self.described(kind, scope))
    }
}

fn using(node: Node, scope: &Scope) -> Scope {
    let (mut scope, Some(target)) = (scope.clone(), node.last()) else { return scope.clone() };
    let full = plain(target);
    if node.child(&["namespace"]).is_some() {
        scope.using.push(full.strip_prefix("::").unwrap_or(&full).to_string());
    } else {
        scope.aliases.push((split_last(&full).1.to_string(), full));
    }
    scope
}

/// Whether a declaration makes an object by itself: `Foo a;`, `Foo a(b);`, `Foo a{b};` or `Foo a = {b};`
fn constructs(node: Node, item: Node) -> bool {
    if has(&words(node, &["storage_class_specifier"]), "extern") {
        return false;
    }
    let is_function = item.is(FUNCTIONS);
    let is_init = item.kind() == "init_declarator";
    let inner = if is_init || is_function { item.get("declarator") } else { Some(item) };
    if inner.is_none_or(|inner| inner.kind() != "identifier") {
        return false; // a pointer, reference or array
    }
    if is_function {
        // `Foo a(b);` could declare a function. It does if it's empty or names its parameters.
        let params = item.get("parameters").map_or_else(Vec::new, Node::named);
        let is_value = |param: &Node| param.kind() == "parameter_declaration" && param.get("declarator").is_none();
        return !params.is_empty() && params.iter().all(is_value);
    }
    // After `=`, anything but a list is a call of its own or a copy
    let value = item.get("value").filter(|_| is_init);
    value.is_none_or(|value| value.is(&["argument_list", "initializer_list"]))
}

fn shown(node: Node) -> String {
    short(node, CLOSURES, BLOCKS)
}

fn scoped(node: Node, scope: &Scope) -> Expr {
    let full = plain(node);
    let (qualifier, name) = split_last(&full);
    let name = name.to_string();
    if qualifier.is_empty() {
        // ::name
        let only = Ref { text: name.clone(), candidates: vec![name.clone()], loose: false };
        return Expr::Name { name, full: Some(only), implicit: false };
    }
    let mut kind = untyped(qualifier.to_string());
    if scope.generics.iter().any(|generic| generic == qualifier) {
        kind.bounds = Some(vec![]);
    } else {
        kind.name = Some(scope.name(qualifier));
    }
    Expr::Scoped { r#type: kind, name, full: scope.name(&full), exact: true }
}

pub struct Cpp {
    grammar: tree_sitter::Language,
    /// These three are for signatures.
    qualifier: Regex,
    constness: Regex,
    size: Regex,
}

impl Cpp {
    pub fn new() -> Self {
        let regex = |pattern| Regex::new(pattern).expect("a fixed pattern");
        Cpp {
            grammar: tree_sitter_cpp::LANGUAGE.into(),
            qualifier: regex(r"\b\w+::"),
            constness: regex(r"\b(const|volatile)\b ?"),
            size: regex(r"\[\w*\]"),
        }
    }
}

impl Scanner for Cpp {
    fn extensions(&self) -> &'static [&'static str] {
        &["cpp", "cc", "cxx", "c++", "c", "h", "hpp", "hh", "hxx", "ipp", "inl", "ino"]
    }

    fn language(&self) -> Language {
        Language {
            name: "cpp".to_string(),
            override_is_virtual: true,
            library: library(&["get", "lock", "data"], &["front", "back", "top", "at", "value", "load"]),
        }
    }

    fn read(&mut self, _: &str, source: &[u8]) -> File {
        let tree = parse(&self.grammar, source);
        let root = Node { at: tree.root_node(), source };
        let mut reader = Reader {
            docs: Docs::cpp(root),
            language: self,
            out: File { parse_errors: count_errors(root), ..File::default() },
            type_aliases: Table::default(),
            variables: Table::default(),
        };
        reader.declarations(root, &Scope::default(), None);
        File {
            type_aliases: reader.type_aliases.into_entries(),
            variables: reader.variables.into_entries(),
            ..reader.out
        }
    }
}
