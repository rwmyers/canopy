//! Serves the web UI on this machine, for a target directory, two of them or a repo.

use crate::chat::{reason, Chat};
use crate::compare::Comparison;
use crate::files::{Problem, Target, VERSION};
use crate::versions::{Repository, Trouble};
use include_dir::{include_dir, Dir};
use serde_json::{json, Value};
use std::io::Read;
use std::net::TcpListener;
use std::path::Path;
use std::sync::Arc;
use tiny_http::{Header, Method, Request, Response};

static UI: Dir = include_dir!("$CARGO_MANIFEST_DIR/../canopy/ui");
const LOCAL: &[&str] = &["localhost", "127.0.0.1", "::1"];
const BIGGEST_REQUEST: usize = 20_000_000;
/// The page can load from and talk to this server, and nothing else. It may run WebAssembly, which
/// is how it gets venation's rules, but no JavaScript made from text.
const POLICY: &str = "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; \
                      img-src 'self' data:; worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; \
                      form-action 'none'";

pub fn is_local(host: &str) -> bool {
    LOCAL.contains(&host.to_lowercase().as_str())
}

/// An answer: its status, type and content.
type Answer = (u16, String, Vec<u8>);

fn give(value: impl ToString) -> Result<Answer, (u16, String)> {
    Ok((200, "application/json; charset=utf-8".to_string(), value.to_string().into_bytes()))
}

fn refuse<T>(status: u16, why: impl Into<String>) -> Result<T, (u16, String)> {
    Err((status, why.into()))
}

impl From<Problem> for (u16, String) {
    fn from(problem: Problem) -> Self {
        let status = match problem {
            Problem::NotFound(_) => 404,
            Problem::Bad(_) => 400,
            Problem::Broken(_) => 500,
        };
        (status, problem.text())
    }
}

/// Text from an address, where `%2F` stands for a slash.
fn decode(text: &str) -> String {
    let (mut out, mut rest) = (vec![], text.as_bytes());
    while let Some((first, after)) = rest.split_first() {
        let code = after.get(..2).and_then(|code| std::str::from_utf8(code).ok());
        let code = code.filter(|code| code.bytes().all(|byte| byte.is_ascii_hexdigit()));
        match code.and_then(|code| u8::from_str_radix(code, 16).ok()).filter(|_| *first == b'%') {
            Some(byte) => (out, rest) = ([out, vec![byte]].concat(), &after[2..]),
            None => {
                out.push(*first);
                rest = after;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// What an address asks for with `key=`.
fn asked(query: &str, key: &str) -> String {
    let mut pairs = query.split('&').filter_map(|pair| pair.split_once('='));
    pairs.find(|(name, _)| *name == key).map_or_else(String::new, |(_, value)| decode(&value.replace('+', " ")))
}

fn header(request: &Request, name: &'static str) -> Option<String> {
    let found = request.headers().iter().find(|header| header.field.equiv(name));
    found.map(|header| header.value.as_str().to_string())
}

/// An address without its port.
fn without_port(host: &str) -> &str {
    match host.strip_prefix('[') {
        Some(rest) => rest.split(']').next().unwrap_or_default(),
        None => host.split(':').next().unwrap_or_default(),
    }
}

fn body(request: &mut Request) -> Result<Value, (u16, String)> {
    let mut found = vec![];
    let read = request.as_reader().take(BIGGEST_REQUEST as u64 + 1).read_to_end(&mut found);
    if found.len() > BIGGEST_REQUEST {
        return refuse(413, "That's too large.");
    }
    match read.ok().and_then(|_| serde_json::from_slice(&found).ok()) {
        Some(value @ Value::Object(_)) => Ok(value),
        Some(_) => refuse(400, "Expected a JSON object."),
        None => refuse(400, "That isn't JSON."),
    }
}

fn page(path: &str) -> Result<Answer, (u16, String)> {
    let path = path.trim_start_matches('/');
    let Some(file) = UI.get_file(if path.is_empty() { "index.html" } else { path }) else {
        return refuse(404, "There's nothing here.");
    };
    let kind = match file.path().extension().and_then(|ending| ending.to_str()) {
        Some("html") => "text/html; charset=utf-8",
        Some("js") => "text/javascript; charset=utf-8",
        Some("css") => "text/css; charset=utf-8",
        Some("svg") => "image/svg+xml",
        Some("png") => "image/png",
        Some("wasm") => "application/wasm",
        _ => "application/octet-stream",
    };
    Ok((200, kind.to_string(), file.contents().to_vec()))
}

/// What the page is about.
enum Shown {
    /// A scan. With a repo, it can be made again, and versions can be compared
    One { target: Arc<Target>, chat: Box<Chat>, repo: Option<Repository> },
    Two(Comparison),
}

pub struct Server {
    http: tiny_http::Server,
    host: String,
    shown: Shown,
}

impl Server {
    /// Without a port, it's `usual` or else any free one.
    pub fn new(target: &Path, host: &str, port: Option<u16>, usual: u16) -> Result<Server, String> {
        Server::one(Arc::new(Target::open(target)?), None, host, port, usual)
    }

    /// The same for a repo.
    pub fn repository(repo: Repository, host: &str, port: Option<u16>, usual: u16) -> Result<Server, String> {
        Server::one(repo.now.clone(), Some(repo), host, port, usual)
    }

    fn one(target: Arc<Target>, repo: Option<Repository>, host: &str, port: Option<u16>, usual: u16) -> Result<Server, String> {
        let chat = Box::new(Chat::new(&target.folder)?);
        Server::listen(Shown::One { target, chat, repo }, host, port, usual)
    }

    /// The same for the differences between two scans.
    pub fn compare(two: Comparison, host: &str, port: Option<u16>, usual: u16) -> Result<Server, String> {
        Server::listen(Shown::Two(two), host, port, usual)
    }

    fn listen(shown: Shown, host: &str, port: Option<u16>, usual: u16) -> Result<Server, String> {
        let listener = match (TcpListener::bind((host, port.unwrap_or(usual))), port) {
            (Err(error), Some(port)) => return Err(format!("can't listen on {host}:{port}: {}", reason(&error))),
            (Err(_), None) => TcpListener::bind((host, 0)),
            (listening, _) => listening,
        };
        let listener = listener.map_err(|error| format!("can't listen on {host}: {}", reason(&error)))?;
        let http = tiny_http::Server::from_listener(listener, None).map_err(|error| error.to_string())?;
        Ok(Server { http, host: host.to_lowercase(), shown })
    }

    /// Stops what the chat started.
    pub fn close(&self) {
        if let Shown::One { chat, .. } = &self.shown {
            chat.close();
        }
    }

    pub fn address(&self) -> String {
        let port = self.http.server_addr().to_ip().map_or(0, |address| address.port());
        let host = if self.host.contains(':') { format!("[{}]", self.host) } else { self.host.clone() };
        format!("http://{host}:{port}/")
    }

    /// Answers until the program ends. Each request has its own thread, because the chat can take minutes.
    pub fn run(self: Arc<Self>) {
        loop {
            match self.http.recv() {
                Ok(request) => {
                    let server = self.clone();
                    std::thread::spawn(move || server.handle(request));
                }
                Err(error) => eprintln!("canopy: {error}"),
            }
        }
    }

    fn handle(&self, mut request: Request) {
        let answer = self.guard(&request).and_then(|()| self.route(&mut request));
        let (status, kind, content) = answer.unwrap_or_else(|(status, why)| {
            if status == 500 {
                eprintln!("canopy: {} {}: {why}", request.method(), request.url());
            }
            let why = if status == 500 { format!("canopy failed: {why}") } else { why };
            (status, "application/json; charset=utf-8".to_string(), json!({"error": why}).to_string().into_bytes())
        });
        let mut response = Response::from_data(content).with_status_code(status).with_chunked_threshold(usize::MAX);
        for (name, value) in [
            ("Content-Type", kind.as_str()),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", POLICY),
        ] {
            response.add_header(Header::from_bytes(name, value).expect("plain text"));
        }
        request.respond(response).ok(); // a browser that hung up is no problem
    }

    /// Other web pages open in the browser mustn't reach this server.
    fn guard(&self, request: &Request) -> Result<(), (u16, String)> {
        let host = header(request, "Host").unwrap_or_default();
        let name = without_port(&host).to_lowercase();
        if !is_local(&name) && name != self.host {
            return refuse(403, format!("canopy doesn't answer for the address {host}."));
        }
        let reads = matches!(request.method(), Method::Get | Method::Head);
        let origin = header(request, "Origin").unwrap_or_default();
        if !reads && origin.split_once("://").is_none_or(|(_, from)| from != host) {
            return refuse(403, "Only canopy's own page can change things.");
        }
        Ok(())
    }

    fn route(&self, request: &mut Request) -> Result<Answer, (u16, String)> {
        let url = request.url().split('#').next().unwrap_or_default().to_string();
        let (path, query) = url.split_once('?').unwrap_or((&url, ""));
        let path = decode(path);
        let (target, chat) = match &self.shown {
            Shown::One { target, chat, repo } => {
                if let Some(answer) = repo.as_ref().and_then(|repo| versions(repo, request, &path, query)) {
                    return answer;
                }
                (target, chat)
            }
            Shown::Two(two) => return compare(two, request, &path, query),
        };
        let repo = if matches!(&self.shown, Shown::One { repo: Some(_), .. }) { r#", "repo": true"# } else { "" };
        let views = || give(json!({"views": target.views()}));
        match (request.method().clone(), path.as_str()) {
            (Method::Get, "/api/graph") => {
                let graph = target.graph().map_err(Problem::Broken)?;
                let folder = json!(target.code);
                give(format!(r#"{{"reads": {VERSION}, "folder": {folder}{repo}, "graph": {}}}"#, graph.text))
            }
            (Method::Get, "/api/source") => give(json!({"places": target.source(&asked(query, "id"))?})),
            (Method::Get, "/api/views") => views(),
            (Method::Put, "/api/views") => {
                target.save_view(&body(request)?)?;
                views()
            }
            (Method::Delete, "/api/views") => {
                target.delete_view(&asked(query, "name"))?;
                views()
            }
            (Method::Get, "/api/chat") => give(self.chat_state(chat)),
            (Method::Post, "/api/chat") => {
                let asked = body(request)?;
                let Some(message) = asked["message"].as_str().filter(|message| !message.trim().is_empty()) else {
                    return refuse(400, "There's no message.");
                };
                let state = self.chat_state(chat);
                if state["on"] != true {
                    return refuse(409, state["problem"].as_str().unwrap_or("Chat is off. `canopy cli --on` turns it on."));
                }
                give(chat.ask(message, asked["talk"].as_str()).map_err(|why| (409, why))?)
            }
            (Method::Delete, "/api/chat") => {
                chat.stop();
                give("{}")
            }
            _ => rest(request, &path),
        }
    }

    fn chat_state(&self, chat: &Chat) -> Value {
        if is_local(&self.host) {
            return chat.state();
        }
        json!({"on": false, "problem": "Chat only works while canopy listens on this machine alone."})
    }
}

fn rest(request: &Request, path: &str) -> Result<Answer, (u16, String)> {
    let reads = matches!(request.method(), Method::Get | Method::Head);
    if reads && !path.starts_with("/api/") { page(path) } else { refuse(404, "There's nothing here.") }
}

fn renames(asked: &mut Value) -> Result<Vec<(String, String)>, (u16, String)> {
    let why = "Expected a list of renames, each with an old and a new id.";
    serde_json::from_value(asked["renames"].take()).or_else(|_| refuse(400, why))
}

/// Requests that only a repo answers. None if it's about something else.
fn versions(repo: &Repository, request: &mut Request, path: &str, query: &str) -> Option<Result<Answer, (u16, String)>> {
    let broken = |why| (500, why);
    let compared = |request: &mut Request| {
        let mut asked = body(request)?;
        let renames = renames(&mut asked)?;
        if ["old", "new"].iter().any(|side| !asked[side].is_string() && !asked[side].is_null()) {
            return refuse(400, "A version is a name, or null for the code as it is now.");
        }
        let two = [asked["old"].as_str(), asked["new"].as_str()];
        give(repo.compare(two, &renames, asked["scan"] == true).map_err(|trouble| match trouble {
            Trouble::Asked(why) => (400, why),
            Trouble::Failed(why) => (500, why),
        })?)
    };
    Some(match (request.method().clone(), path) {
        (Method::Get, "/api/versions") => repo.versions().map_err(broken).and_then(give),
        // Both of these can write to the target, so they're not for reading, which any page may ask for
        (Method::Post, "/api/scan") => repo.scan().map_err(broken).and_then(|()| give("{}")),
        (Method::Post, "/api/compare") => compared(request),
        (Method::Get, "/api/source") if !asked(query, "side").is_empty() => {
            let side = repo.side(&asked(query, "version")).map_err(|why| (404, why));
            side.and_then(|side| give(json!({"places": side.source_as_scanned(&asked(query, "id"))?})))
        }
        _ => return None,
    })
}

/// Requests about two scans. They have no saved views and no chat.
fn compare(two: &Comparison, request: &mut Request, path: &str, query: &str) -> Result<Answer, (u16, String)> {
    match (request.method().clone(), path) {
        (Method::Get, "/api/graph") => {
            let graph = two.graph(&[]).map_err(Problem::Broken)?;
            let sides = json!({"old": two.old.place(), "new": two.new.place()});
            give(format!(r#"{{"reads": {VERSION}, "compare": {sides}, "graph": {graph}}}"#))
        }
        // It changes nothing. The renames are in the body because there can be many
        (Method::Post, "/api/compare") => {
            let renames = renames(&mut body(request)?)?;
            give(format!(r#"{{"graph": {}}}"#, two.graph(&renames).map_err(Problem::Bad)?))
        }
        (Method::Get, "/api/source") => {
            let side = match asked(query, "side").as_str() {
                "old" => &two.old,
                "new" => &two.new,
                _ => return refuse(400, "The side is old or new."),
            };
            give(json!({"places": side.source_as_scanned(&asked(query, "id"))?}))
        }
        _ => rest(request, path),
    }
}
