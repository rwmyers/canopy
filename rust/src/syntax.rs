//! Small helpers for walking tree-sitter trees, shared by the language files.

use tree_sitter::{Language, Parser, Tree};

const LONGEST: usize = 160;

/// A node with the source it comes from.
#[derive(Clone, Copy)]
pub struct Node<'t> {
    pub at: tree_sitter::Node<'t>,
    pub source: &'t [u8],
}

impl PartialEq for Node<'_> {
    fn eq(&self, other: &Self) -> bool {
        self.at == other.at
    }
}

impl<'t> Node<'t> {
    fn with(self, at: tree_sitter::Node<'t>) -> Self {
        Node { at, source: self.source }
    }

    pub fn kind(self) -> &'t str {
        self.at.kind()
    }

    pub fn is(self, kinds: &[&str]) -> bool {
        kinds.contains(&self.kind())
    }

    pub fn bytes(self) -> &'t [u8] {
        &self.source[self.at.byte_range()]
    }

    pub fn text(self) -> String {
        String::from_utf8_lossy(self.bytes()).into_owned()
    }

    /// Its text on one line.
    pub fn shown(self) -> String {
        squeeze(&self.text())
    }

    pub fn get(self, field: &str) -> Option<Self> {
        self.at.child_by_field_name(field).map(|at| self.with(at))
    }

    pub fn all(self, field: &str) -> Vec<Self> {
        self.at.children_by_field_name(field, &mut self.at.walk()).map(|at| self.with(at)).collect()
    }

    pub fn children(self) -> Vec<Self> {
        self.at.children(&mut self.at.walk()).map(|at| self.with(at)).collect()
    }

    /// The children that aren't punctuation or comments.
    pub fn named(self) -> Vec<Self> {
        self.children().into_iter().filter(|c| c.at.is_named() && !c.at.is_extra()).collect()
    }

    pub fn first(self) -> Option<Self> {
        self.children().into_iter().find(|c| c.at.is_named() && !c.at.is_extra())
    }

    pub fn last(self) -> Option<Self> {
        self.named().pop()
    }

    /// The first child of one of these kinds.
    pub fn child(self, kinds: &[&str]) -> Option<Self> {
        self.children().into_iter().find(|c| c.is(kinds))
    }

    pub fn parent(self) -> Option<Self> {
        self.at.parent().map(|at| self.with(at))
    }

    /// The field that one of its children is in.
    pub fn field_of(self, child: Self) -> Option<&'t str> {
        let position = self.children().iter().position(|c| *c == child)?;
        self.at.field_name_for_child(position as u32)
    }

    /// Every node of these kinds in it, in order, without what's inside them.
    pub fn find(self, kinds: &[&str]) -> Vec<Self> {
        let (mut found, mut cursor) = (vec![], self.at.walk());
        loop {
            let here = self.with(cursor.node());
            let is_found = here.is(kinds);
            if is_found {
                found.push(here);
            }
            if !is_found && cursor.goto_first_child() {
                continue;
            }
            while !cursor.goto_next_sibling() {
                if !cursor.goto_parent() {
                    return found;
                }
            }
        }
    }

    pub fn line(self) -> u64 {
        self.at.start_position().row as u64 + 1
    }

    pub fn last_line(self) -> u64 {
        // A node that ends in a line break stops at the start of the next line
        let end = self.at.end_position();
        end.row as u64 + u64::from(end.column > 0)
    }
}

pub fn parse(language: &Language, source: &[u8]) -> Tree {
    let mut parser = Parser::new();
    parser.set_language(language).expect("the grammar fits this tree-sitter");
    parser.parse(source, None).expect("nothing stops the parser early")
}

pub fn is_space(c: char) -> bool {
    // Python's rule, which also has these four separators
    c.is_whitespace() || ('\x1c'..='\x1f').contains(&c)
}

/// Each run of white space as one space, and none at the ends.
pub fn squeeze(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for word in value.split(is_space).filter(|word| !word.is_empty()) {
        if !out.is_empty() {
            out.push(' ');
        }
        out.push_str(word);
    }
    out
}

/// Cuts text that's too long to show.
pub fn cut(value: String) -> String {
    if value.chars().count() <= LONGEST {
        return value;
    }
    value.chars().take(LONGEST - 1).chain(['…']).collect()
}

/// What's before the last `::`, and what's after it.
pub fn split_last(name: &str) -> (&str, &str) {
    name.rsplit_once("::").unwrap_or(("", name))
}

/// What's before the first `::`, and what's after it.
pub fn split_first(name: &str) -> (&str, &str) {
    name.split_once("::").unwrap_or((name, ""))
}

/// Text without its first and last character.
pub fn inside(value: &str) -> &str {
    let mut chars = value.chars();
    chars.next();
    chars.next_back();
    chars.as_str()
}

/// A node and everything in it, in the order of the source, without what's in the nodes that `enter` refuses.
pub fn every<'t>(node: Node<'t>, enter: impl Fn(Node<'t>) -> bool) -> Vec<Node<'t>> {
    let (mut found, mut stack) = (vec![], vec![node]);
    while let Some(node) = stack.pop() {
        found.push(node);
        if enter(node) {
            stack.extend(node.children().into_iter().rev());
        }
    }
    found
}

pub fn count_errors(root: Node) -> u64 {
    if !root.at.has_error() {
        return 0;
    }
    let (mut count, mut stack) = (0, vec![root]);
    while let Some(node) = stack.pop() {
        count += u64::from(node.kind() == "ERROR" || node.at.is_missing());
        stack.extend(node.children());
    }
    count
}

/// The source of an expression on one line, with the bodies of closures left out.
pub fn short(node: Node, closures: &[&str], blocks: &[&str]) -> String {
    let (mut cuts, mut stack) = (vec![], if closures.is_empty() { vec![] } else { vec![node] });
    while let Some(here) = stack.pop() {
        if here.is(closures) && here != node {
            if let Some(body) = here.get("body").filter(|body| body.is(blocks)) {
                cuts.push(body.at.byte_range());
                continue;
            }
        }
        stack.extend(here.children());
    }
    cuts.sort_by_key(|cut| (cut.start, cut.end));
    let (mut out, mut at) = (vec![], node.at.start_byte());
    for body in cuts {
        out.extend_from_slice(&node.source[at..body.start]);
        out.extend_from_slice("{…}".as_bytes());
        at = body.end;
    }
    out.extend_from_slice(&node.source[at..node.at.end_byte()]);
    cut(squeeze(&String::from_utf8_lossy(&out)))
}

/// The source from the start of a node to the start of another one inside it.
pub fn until(node: Node, stop: Option<Node>) -> String {
    let end = stop.map_or(node.at.end_byte(), |stop| stop.at.start_byte());
    cut(squeeze(&String::from_utf8_lossy(&node.source[node.at.start_byte()..end])))
}

/// Like a Python dictionary: a name keeps its first position and gets its last value.
pub struct Table<T> {
    entries: Vec<(String, T)>,
    position: std::collections::HashMap<String, usize>,
}

impl<T> Default for Table<T> {
    fn default() -> Self {
        Table { entries: vec![], position: Default::default() }
    }
}

impl<T> Table<T> {
    pub fn set(&mut self, name: String, value: T) {
        match self.position.get(&name) {
            Some(at) => self.entries[*at].1 = value,
            None => {
                self.position.insert(name.clone(), self.entries.len());
                self.entries.push((name, value));
            }
        }
    }

    /// Keeps the value it already has.
    pub fn set_first(&mut self, name: String, value: T) {
        if !self.position.contains_key(&name) {
            self.set(name, value);
        }
    }

    pub fn into_entries(self) -> Vec<(String, T)> {
        self.entries
    }
}
