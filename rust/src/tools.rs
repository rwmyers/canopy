//! The five tools the chat's CLI gets, and the MCP server that offers them over stdio.
//!
//! MCP over stdio is one JSON-RPC message per line, so it needs no library.

use crate::files::{self, Graph, Item, Problem, Target, VIEW};
use crate::scan::deep;
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::collections::{BTreeSet, HashSet};
use std::io::{BufRead, Write};
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

const KINDS: &[&str] = &["class", "function", "field", "method"];
const PROTOCOL: &str = "2025-06-18";
const ABOUT: &str = "\
Canopy scanned a codebase into a graph and is showing it to the user as a class or sequence diagram.
These tools read that graph and can change what the diagram shows. Nothing here can change code, saved views or the graph.
The scan reads syntax only. A link or call is certain, guessed or unknown (no target found), so say so when an answer rests on a guess. A guess has a reason: virtual (another method may run instead), several (more than one thing has that name), ending (only the end of the full name matched) or generic (any type that fits may be used).
When the user asks to see, show or hide something, look up the exact ids and call propose_filter. It applies at once and the user can undo it. Then say in a sentence or two what is now shown.
Answers appear in a narrow chat box as plain text. Keep them short, without Markdown tables.";

fn tool(name: &str, description: &str, properties: Value, required: &[&str], changes: bool) -> Value {
    json!({
        "name": name, "description": description,
        "inputSchema": {"type": "object", "properties": properties, "required": required, "additionalProperties": false},
        "annotations": {"readOnlyHint": !changes, "openWorldHint": false},
    })
}

fn id() -> Value {
    json!({"type": "string", "description": "An id exactly as find_items returned it"})
}

/// The filters of the saved view format, with a word on what each does.
fn filter_properties() -> Value {
    let said = [
        ("folders", "Only items in these folders or files, as paths from the project's top"),
        ("namespaces", "Only items in these namespaces or modules"),
        ("languages", "Only these languages"),
        ("name", "Only items whose name has this text"),
        ("kinds", "Only these item types"),
        ("visibility", "Only items this visible"),
        ("hide_links", "Link types to leave out. 'calls' is usually left out, as it draws many arrows"),
        ("hide_certainty", "Links and calls to leave out by certainty. 'unknown' is usually left out"),
        ("near", "Only what is within this many steps of a class, following arrows both ways. 1 shows its direct \
                  neighbors. Calls only count as steps if hide_links leaves them in"),
    ];
    let mut properties = VIEW["$defs"]["filters"]["properties"].clone();
    properties["near"]["properties"]["item"] = id();
    for (name, words) in said {
        properties[name]["description"] = words.into();
    }
    properties["keep_current"] =
        json!({"type": "boolean", "description": "Add these to the user's current filters instead of replacing them"});
    properties
}

pub static TOOLS: LazyLock<Vec<Value>> = LazyLock::new(|| {
    vec![
        tool(
            "find_items",
            "Search the graph for classes, functions, fields and methods by name. Exact names come first. \
             Use this to get ids for the other tools.",
            json!({
                "query": {"type": "string", "description": "Part of a name, such as Heater or Heater::on"},
                "kinds": {"type": "array", "items": {"enum": KINDS}, "description": "Only these item types"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "20 if left out"},
            }),
            &["query"],
            false,
        ),
        tool(
            "get_item",
            "Show one item: where it is, its documentation comment, its type or parameters, its members, its links in both directions, \
             and what calls it.",
            json!({"id": id()}),
            &["id"],
            false,
        ),
        tool(
            "get_calls",
            "Show the calls a method or function makes, in source order, with the branches and loops around them.",
            json!({"id": id()}),
            &["id"],
            false,
        ),
        tool("read_source", "Read the source lines of one item.", json!({"id": id()}), &["id"], false),
        tool(
            "propose_filter",
            "Change what the user's diagram shows. By default the filters given replace all current ones. \
             At least one of folders, namespaces, languages, name or near is needed to choose a part of the project.",
            filter_properties(),
            &[],
            true,
        ),
    ]
});

/// A step in a body, as the graph file has it.
#[derive(Deserialize)]
struct Step {
    step: String,
    line: u64,
    text: Option<String>,
    condition: Option<String>,
    on: Option<String>,
    #[serde(default)]
    to: Vec<String>,
    #[serde(default)]
    certainty: String,
    why: Option<String>,
    #[serde(default)]
    then: Vec<Step>,
    r#else: Option<Vec<Step>>,
    #[serde(default)]
    body: Vec<Step>,
    #[serde(default)]
    cases: Vec<Case>,
    #[serde(default)]
    handlers: Vec<Case>,
}

#[derive(Deserialize)]
struct Case {
    label: String,
    #[serde(default)]
    body: Vec<Step>,
}

impl Step {
    /// The labeled bodies inside it.
    fn branches(&self) -> Vec<(String, &[Step])> {
        let labeled = |word: &str, cases: &'_ [Case]| {
            cases.iter().map(|case| format!("{word} {}", case.label)).collect::<Vec<_>>()
        };
        let mut found: Vec<(String, &[Step])> = vec![];
        match self.step.as_str() {
            "if" => {
                found.push(("then".to_string(), &self.then));
                found.extend(self.r#else.as_deref().map(|other| ("else".to_string(), other)));
            }
            "loop" | "closure" => found.push((String::new(), &self.body)),
            "switch" => {
                found.extend(labeled("case", &self.cases).into_iter().zip(self.cases.iter().map(|case| &case.body[..])));
            }
            "try" => {
                found.push((String::new(), &self.body));
                let bodies = self.handlers.iter().map(|case| &case.body[..]);
                found.extend(labeled("catch", &self.handlers).into_iter().zip(bodies));
            }
            _ => {}
        }
        found
    }
}

/// Every call in a body: its targets with how sure each is.
fn calls_in<'s>(body: &'s [Step], found: &mut Vec<(&'s str, &'s str)>) {
    for step in body {
        if step.step == "call" {
            found.extend(step.to.iter().map(|to| (to.as_str(), step.certainty.as_str())));
        }
        for (_, inner) in step.branches() {
            calls_in(inner, found);
        }
    }
}

fn outline(body: &[Step], depth: usize, out: &mut Vec<String>) {
    let pad = "  ".repeat(depth);
    for step in body {
        let (kind, line) = (&step.step, step.line);
        let words = step.condition.as_ref().or(step.text.as_ref()).or(step.on.as_ref()).map_or("", String::as_str);
        if kind == "call" {
            let to = if step.to.is_empty() { String::new() } else { format!(" -> {}", step.to.join(" or ")) };
            let why = step.why.as_ref().map_or_else(String::new, |why| format!(" ({why})"));
            out.push(format!("{pad}{line}: call {words}{to} [{}]{why}", step.certainty));
            continue;
        }
        out.push(format!("{pad}{line}: {kind} {words}").trim_end().to_string());
        for (label, inner) in step.branches() {
            if !label.is_empty() {
                out.push(format!("{pad}  {label}"));
            }
            outline(inner, depth + if label.is_empty() { 1 } else { 2 }, out);
        }
    }
}

fn steps(body: &str) -> Result<Vec<Step>, String> {
    let mut json = serde_json::Deserializer::from_str(body);
    json.disable_recursion_limit();
    Deserialize::deserialize(&mut json).map_err(|error: serde_json::Error| error.to_string())
}

fn short(item: &Item) -> Value {
    let place = item.at.last().map_or_else(String::new, |place| format!("{}:{}", place.file, place.line));
    json!({"id": item.id, "kind": item.form.as_ref().unwrap_or(&item.kind), "at": place})
}

fn texts<'v>(given: &'v Value, key: &str) -> Vec<&'v str> {
    given[key].as_array().into_iter().flatten().filter_map(Value::as_str).collect()
}

/// Whether `inner` is `outer` or in it.
fn is_in(inner: &str, outer: &str, separator: &str) -> bool {
    inner.strip_prefix(outer).is_some_and(|rest| rest.is_empty() || rest.starts_with(separator))
}

struct Tools {
    target: Target,
    proposals: Option<PathBuf>,
}

impl Tools {
    fn call(&self, name: &str, given: &Value) -> Result<String, String> {
        let found = TOOLS.iter().find(|tool| tool["name"] == name).ok_or_else(|| format!("There's no tool named {name}."))?;
        if let Some((place, why)) = files::problem(&found["inputSchema"], given) {
            return Err(if place.is_empty() { why } else { format!("{place}: {why}") });
        }
        let graph = self.target.graph()?;
        let id = given["id"].as_str().unwrap_or_default();
        match name {
            "find_items" => Ok(find_items(&graph, given).to_string()),
            "get_item" => get_item(&graph, position(&graph, id)?),
            "get_calls" => get_calls(&graph, position(&graph, id)?),
            "read_source" => position(&graph, id).and_then(|_| self.read_source(id)),
            _ => self.propose_filter(&graph, given),
        }
    }

    fn read_source(&self, id: &str) -> Result<String, String> {
        let mut out = vec![];
        for source in self.target.source(id).map_err(Problem::text)? {
            let place = &source.place;
            out.push(format!("{}:{} ({})", place.file, place.line, place.role.as_deref().unwrap_or_default()));
            if source.missing {
                out.push("This file is no longer there.".to_string());
            }
            if source.changed {
                out.push("This file has changed since the scan, so the lines may be off.".to_string());
            }
            out.extend((place.line..).zip(&source.lines).map(|(line, row)| format!("{line}  {row}")));
            if source.cut > 0 {
                out.push(format!("({} more lines)", source.cut));
            }
        }
        Ok(out.join("\n"))
    }

    fn propose_filter(&self, graph: &Graph, given: &Value) -> Result<String, String> {
        if let Some(item) = given["near"]["item"].as_str() {
            if !["class", "function"].contains(&graph.items[position(graph, item)?].kind.as_str()) {
                return Err("near needs a class or a function, not one of its members.".to_string());
            }
        }
        for folder in texts(given, "folders") {
            if !graph.files.iter().any(|file| is_in(&file.path, folder, "/")) {
                return Err(format!(
                    "There's no folder or file {folder}. Give the path from the project's top, without a slash at the end."
                ));
            }
        }
        for space in texts(given, "namespaces") {
            if !graph.items.iter().any(|item| is_in(&item.namespace, space, "::")) {
                return Err(format!("There's no namespace {space}."));
            }
        }
        for language in texts(given, "languages") {
            if !graph.files.iter().any(|file| file.language == language) {
                return Err(format!("Nothing in the graph is in {language}."));
            }
        }
        if let Some(text) = given["name"]["text"].as_str() {
            let is_pattern = given["name"]["pattern"] == true;
            let pattern = if is_pattern { text.to_string() } else { regex::escape(text) };
            let test = fancy_regex::RegexBuilder::new(&pattern).case_insensitive(true).build();
            let test = test.map_err(|error| format!("That pattern doesn't work: {error}"))?;
            let fits = |text: &str| test.is_match(text).unwrap_or(false);
            if !graph.items.iter().any(|item| fits(&item.name) || fits(&item.id)) {
                return Err("No item has a name like that.".to_string());
            }
        }
        let mut filters = given.as_object().cloned().unwrap_or_default();
        let keep_current = filters.shift_remove("keep_current") == Some(Value::Bool(true));
        let is_given = |key: &&str| match filters.get(*key) {
            Some(Value::Array(entries)) => !entries.is_empty(),
            other => other.is_some(),
        };
        if !keep_current && !["folders", "namespaces", "languages", "name", "near"].iter().any(|key| is_given(key)) {
            return Err("Choose a part of the project with folders, namespaces, languages, name or near.".to_string());
        }
        if filters.is_empty() {
            return Err("Give at least one filter.".to_string());
        }
        let path = self.proposals.as_ref().ok_or("No diagram is open.")?;
        let mut file =
            std::fs::OpenOptions::new().append(true).create(true).open(path).map_err(|error| error.to_string())?;
        let row = json!({"filters": filters, "keep_current": keep_current}).to_string() + "\n";
        file.write_all(row.as_bytes()).map_err(|error| error.to_string())?;
        Ok("The diagram is changed when you finish your answer. The user can undo it.".to_string())
    }
}

fn position(graph: &Graph, id: &str) -> Result<usize, String> {
    graph.position(id).ok_or_else(|| format!("There's no item {id}. Look it up with find_items."))
}

fn find_items(graph: &Graph, given: &Value) -> Value {
    let wanted = given["query"].as_str().unwrap_or_default().trim().to_lowercase();
    let kinds = texts(given, "kinds");
    let rank = |item: &Item| {
        let name = item.name.to_lowercase();
        let rank = match () {
            () if name == wanted => 0,
            () if name.starts_with(&wanted) => 1,
            () if name.contains(&wanted) => 2,
            () if item.id.to_lowercase().contains(&wanted) => 3,
            () => return None,
        };
        Some((rank, KINDS.iter().position(|kind| *kind == item.kind), name.chars().count()))
    };
    let chosen = graph.items.iter().filter(|item| kinds.is_empty() || kinds.contains(&item.kind.as_str()));
    let mut ranked: Vec<_> = chosen.filter_map(|item| Some((rank(item)?, item))).collect();
    ranked.sort_by(|(one, a), (other, b)| one.cmp(other).then_with(|| a.id.cmp(&b.id)));
    let limit = given["limit"].as_f64().map_or(20, |limit| limit as usize);
    let items: Vec<Value> = ranked.iter().take(limit).map(|(_, item)| short(item)).collect();
    json!({"found": ranked.len(), "items": items})
}

fn get_item(graph: &Graph, at: usize) -> Result<String, String> {
    let id = &graph.items[at].id;
    let mut out: Map<String, Value> = serde_json::from_str(graph.all[at].get()).map_err(|error| error.to_string())?;
    let members: Vec<&Item> = graph.items.iter().filter(|item| item.declared_in.as_ref() == Some(id)).collect();
    if !members.is_empty() {
        out.insert("members".to_string(), members.iter().map(|item| short(item)).collect::<Vec<_>>().into());
    }
    let touches = |link: &&Value| ["from", "to", "via"].iter().any(|end| link[end] == id.as_str());
    let kept = |link: &Value| -> Value {
        let keys = ["kind", "from", "to", "via", "text", "certainty", "why"];
        keys.iter().filter_map(|key| Some((key.to_string(), link.get(key)?.clone()))).collect::<Map<_, _>>().into()
    };
    out.insert("links".to_string(), graph.links.iter().filter(touches).map(kept).collect::<Vec<_>>().into());
    let inside: HashSet<&str> = members.iter().map(|item| item.id.as_str()).chain([id.as_str()]).collect();
    let bodies = graph.bodies.iter().filter(|(from, _)| !inside.contains(from.as_str()));
    let bodies: Vec<_> = bodies.map(|(from, body)| (from, body.get())).collect();
    let called_by = deep(|| {
        let mut found: Vec<Value> = vec![];
        for (from, body) in bodies {
            let (body, mut calls) = (steps(body)?, vec![]);
            calls_in(&body, &mut calls);
            let hits: BTreeSet<_> = calls.into_iter().filter(|(to, _)| inside.contains(to)).collect();
            found.extend(hits.into_iter().map(|(to, sure)| json!({"from": from, "to": to, "certainty": sure})));
        }
        Ok(found)
    })?;
    out.insert("called_by".to_string(), called_by.into());
    Ok(Value::from(out).to_string())
}

fn get_calls(graph: &Graph, at: usize) -> Result<String, String> {
    let Item { id, kind, .. } = &graph.items[at];
    if kind != "function" && kind != "method" {
        return Err(format!("{id} is a {kind}. Only functions and methods make calls."));
    }
    let body = graph.bodies.get(id).map_or("[]", |body| body.get());
    let rows = deep(|| {
        let mut rows = vec![];
        outline(&steps(body)?, 0, &mut rows);
        Ok(rows)
    })?;
    if rows.is_empty() {
        return Ok("It makes no calls, or its body isn't in the project.".to_string());
    }
    Ok(rows.join("\n"))
}

/// Answers one request. None if it needs no answer.
fn answer(tools: &Tools, line: &str) -> Option<Value> {
    let reply = |key: Value, what: &str, value: Value| Some(json!({"jsonrpc": "2.0", "id": key, what: value}));
    let request: Value = serde_json::from_str(line).unwrap_or_default();
    let Some(method) = request["method"].as_str() else {
        let error = json!({"code": -32700, "message": "That isn't a JSON-RPC request."});
        return reply(Value::Null, "error", error);
    };
    let key = request.get("id").filter(|key| !key.is_null())?.clone(); // without one, it's a notification
    let given = &request["params"];
    match method {
        "initialize" => {
            let version = given["protocolVersion"].as_str().unwrap_or(PROTOCOL);
            let about = json!({
                "protocolVersion": version, "capabilities": {"tools": {}},
                "serverInfo": {"name": "canopy", "version": env!("CARGO_PKG_VERSION")}, "instructions": ABOUT,
            });
            reply(key, "result", about)
        }
        "ping" => reply(key, "result", json!({})),
        "tools/list" => reply(key, "result", json!({"tools": *TOOLS})),
        "tools/call" => {
            let arguments = Some(&given["arguments"]).filter(|given| !given.is_null()).cloned().unwrap_or(json!({}));
            let done = tools.call(given["name"].as_str().unwrap_or_default(), &arguments);
            let failed = done.is_err();
            let text = done.unwrap_or_else(|why| why);
            reply(key, "result", json!({"content": [{"type": "text", "text": text}], "isError": failed}))
        }
        _ => reply(key, "error", json!({"code": -32601, "message": format!("canopy doesn't know {method}.")})),
    }
}

/// Answers requests from standard input until it ends.
pub fn serve(target: &Path, proposals: Option<PathBuf>) -> Result<(), String> {
    let tools = Tools { target: Target::open(target)?, proposals };
    let mut out = std::io::stdout().lock();
    for line in std::io::stdin().lock().split(b'\n') {
        let line = line.map_err(|error| error.to_string())?;
        let line = String::from_utf8_lossy(&line);
        if line.trim().is_empty() {
            continue;
        }
        if let Some(answer) = answer(&tools, &line) {
            writeln!(out, "{answer}").and_then(|()| out.flush()).map_err(|error| error.to_string())?;
        }
    }
    Ok(())
}
