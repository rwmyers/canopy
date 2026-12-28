//! Documentation comments: finding the one that belongs to an item, and taking the comment marks off.

use crate::syntax::Node;

/// The comments and attributes of a file, in order. They're found by what's between them and an item,
/// because where the grammars put them in the tree differs a lot.
#[derive(Default)]
pub struct Docs<'t> {
    source: &'t [u8],
    marks: Vec<Node<'t>>,
    is_cpp: bool,
}

enum Piece {
    /// `/// text`
    Line(String),
    /// `/** text */`, or the text of an attribute
    Block(String),
    /// C++ `///< text`, about what comes before it
    After(String),
    Other,
}

/// Doxygen comments that start with one of these are about a file or a group, not about what follows.
const ELSEWHERE: &[&str] = &["file", "defgroup", "addtogroup", "name", "mainpage", "page", "{", "}"];

impl<'t> Docs<'t> {
    pub fn cpp(root: Node<'t>) -> Self {
        Docs { source: root.source, marks: root.find(&["comment"]), is_cpp: true }
    }

    pub fn rust(root: Node<'t>) -> Self {
        let marks = root.find(&["line_comment", "block_comment", "attribute_item"]);
        Docs { source: root.source, marks, is_cpp: false }
    }

    /// Whether only white space, or one of `more`, is between two places.
    fn is_gap(&self, start: usize, end: usize, more: &[u8]) -> bool {
        self.source[start..end].iter().all(|b| b.is_ascii_whitespace() || more.contains(b))
    }

    fn piece(&self, mark: Node) -> Piece {
        let text = mark.text();
        if mark.kind() == "attribute_item" {
            return attribute(mark).map_or(Piece::Other, |text| Piece::Block(dedented(&text)));
        }
        let starts: &[&str] = if self.is_cpp { &["///", "//!"] } else { &["///"] };
        if let Some(line) = starts.iter().find_map(|start| text.strip_prefix(start)).filter(|line| !line.starts_with('/')) {
            return match line.strip_prefix('<').filter(|_| self.is_cpp) {
                Some(line) => Piece::After(line.to_string()),
                None => Piece::Line(line.to_string()),
            };
        }
        let starts: &[&str] = if self.is_cpp { &["/**", "/*!"] } else { &["/**"] };
        let block = starts.iter().find_map(|start| text.strip_prefix(start)).and_then(|block| block.strip_suffix("*/"));
        match block.filter(|block| !block.starts_with('*')) {
            Some(block) => match block.strip_prefix('<').filter(|_| self.is_cpp) {
                Some(block) => Piece::After(unstarred(block)),
                None => Piece::Block(unstarred(block)),
            },
            None => Piece::Other,
        }
    }

    /// The comment right before an item that starts at `start`. Ordinary comments in between don't matter.
    pub fn before(&self, start: usize) -> Option<String> {
        let (mut at, mut blocks, mut lines) = (start, vec![], vec![]);
        for mark in self.marks[..self.marks.partition_point(|mark| mark.at.end_byte() <= start)].iter().rev() {
            let (from, to) = (mark.at.start_byte(), mark.at.end_byte());
            if !self.is_gap(to, at, b"") {
                break;
            }
            let breaks = self.source[to..at].iter().filter(|b| **b == b'\n').count();
            match self.piece(*mark) {
                // In C++, a comment ends at an empty line, and /** */ is always a whole one
                Piece::Line(line) if !self.is_cpp || lines.is_empty() || breaks <= 1 => lines.push(line.trim_end_matches(['\r', '\n']).to_string()),
                Piece::Block(block) if !self.is_cpp => {
                    blocks.push(joined(&mut lines));
                    blocks.push(block);
                }
                Piece::Block(block) if lines.is_empty() => {
                    blocks.push(block);
                    break;
                }
                Piece::Other if !self.is_cpp || lines.is_empty() => {}
                _ => break,
            }
            at = from;
        }
        blocks.push(joined(&mut lines));
        blocks.retain(|block| !block.is_empty());
        blocks.reverse();
        let is_elsewhere = |text: &str| text.strip_prefix(['@', '\\']).is_some_and(|text| {
            ELSEWHERE.contains(&text.split(char::is_whitespace).next().unwrap_or_default())
        });
        filled(blocks.join("\n")).filter(|text| !self.is_cpp || !is_elsewhere(text))
    }

    /// The `///<` comment right after what ends at `end`.
    pub fn after(&self, end: usize) -> Option<String> {
        let (mut at, mut lines) = (end, vec![]);
        for mark in &self.marks[self.marks.partition_point(|mark| mark.at.start_byte() < end)..] {
            let (from, to) = (mark.at.start_byte(), mark.at.end_byte());
            match self.piece(*mark) {
                Piece::After(line) if self.is_gap(at, from, if lines.is_empty() { b",;" } else { b"" }) => lines.push(line),
                _ => break,
            }
            at = to;
        }
        filled(dedented(&lines.join("\n")))
    }
}

/// The text of `#[doc = "..."]`.
fn attribute(node: Node) -> Option<String> {
    let inside = node.child(&["attribute"])?;
    let value = inside.get("value").filter(|_| inside.first().is_some_and(|name| name.bytes() == b"doc"))?;
    let text = value.text();
    match value.kind() {
        "string_literal" => Some(unescaped(text.strip_prefix('"')?.strip_suffix('"')?)),
        "raw_string_literal" => {
            let text = text.strip_prefix('r')?.trim_matches('#');
            Some(text.strip_prefix('"')?.strip_suffix('"')?.to_string())
        }
        _ => None,
    }
}

/// Text from a string in the code, with the usual escapes read. Others stay as they are.
pub fn unescaped(text: &str) -> String {
    let (mut out, mut chars) = (String::with_capacity(text.len()), text.chars());
    while let Some(c) = chars.next() {
        if c != '\\' {
            out.push(c);
            continue;
        }
        match chars.next() {
            Some('n') => out.push('\n'),
            Some('t') => out.push('\t'),
            Some(c @ ('\\' | '"' | '\'')) => out.push(c),
            Some('\n') => {} // the line goes on
            Some(c) => out.extend(['\\', c]),
            None => out.push('\\'),
        }
    }
    out
}

/// Lines that were collected from the last to the first, as one text. It empties the list.
fn joined(lines: &mut Vec<String>) -> String {
    let all: Vec<String> = std::mem::take(lines).into_iter().rev().collect();
    dedented(&all.join("\n"))
}

/// The inside of a block comment, without the row of stars at its left.
fn unstarred(block: &str) -> String {
    let block = block.trim_end_matches('*');
    let mut lines = block.lines();
    let first = lines.next().unwrap_or_default();
    let rest: Vec<&str> = lines.collect();
    let filled = || rest.iter().filter(|line| !line.trim().is_empty());
    let has_stars = filled().next().is_some() && filled().all(|line| line.trim_start().starts_with('*'));
    let rest = rest.iter().map(|line| if has_stars { line.trim_start().strip_prefix('*').unwrap_or_default() } else { line });
    after_first(first, &rest.collect::<Vec<_>>().join("\n"))
}

/// Text whose first line starts right after an opening mark, so its indentation says nothing.
pub fn after_first(first: &str, rest: &str) -> String {
    let rest = dedented_from(rest);
    format!("{}\n{rest}", first.trim()).trim_matches('\n').to_string()
}

/// Text without the white space that every line starts with, or empty lines around it.
fn dedented(text: &str) -> String {
    dedented_from(text).trim_matches('\n').to_string()
}

fn dedented_from(text: &str) -> String {
    let indent = |line: &str| line.chars().take_while(|c| c.is_whitespace()).count();
    let shared = text.lines().filter(|line| !line.trim().is_empty()).map(indent).min().unwrap_or(0);
    let cut = |line: &str| line.chars().skip(shared).collect::<String>().trim_end().to_string();
    text.lines().map(cut).collect::<Vec<_>>().join("\n")
}

pub fn filled(text: String) -> Option<String> {
    (!text.trim().is_empty()).then_some(text)
}
