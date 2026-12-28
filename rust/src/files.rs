//! The files in a target directory: project.json, graph.json and the saved views.

use crate::repo::{git, Commit};
use crate::scan::{self, Code, IGNORE};
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use serde_json::Value;
use std::collections::HashMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::SystemTime;

/// The graph format that this canopy writes and reads.
pub const VERSION: u64 = 1;
const MOST_LINES: u64 = 400;

pub static VIEW: LazyLock<Value> = LazyLock::new(|| schema(include_str!("../../canopy/schemas/view.schema.json")));
static PROJECT: LazyLock<Value> = LazyLock::new(|| schema(include_str!("../../canopy/schemas/project.schema.json")));

fn schema(text: &str) -> Value {
    serde_json::from_str(text).expect("the schemas are JSON")
}

/// What's wrong with a value, and where in it.
pub fn problem(schema: &Value, value: &Value) -> Option<(String, String)> {
    let validator = jsonschema::draft202012::new(schema).expect("the schemas are right");
    let error = validator.iter_errors(value).next()?;
    let place = error.instance_path().to_string();
    Some((place.trim_start_matches('/').to_string(), error.to_string().chars().take(300).collect()))
}

fn check(name: &str, schema: &Value, value: &Value) -> Result<(), String> {
    match problem(schema, value) {
        None => Ok(()),
        Some((place, why)) => {
            let place = if place.is_empty() { "top level" } else { &place };
            Err(format!("not a valid {name} file, at {place}: {why}"))
        }
    }
}

/// Replaces a file in one step, so a reader never sees half of it.
pub fn write(path: &Path, content: &str) -> Result<(), String> {
    let put = || {
        let folder = path.parent().unwrap_or(Path::new("."));
        let mut builder = tempfile::Builder::new();
        builder.permissions(std::os::unix::fs::PermissionsExt::from_mode(0o644));
        let mut file = builder.prefix(".canopy-").tempfile_in(folder)?;
        file.write_all(content.as_bytes())?;
        file.persist(path).map_err(|error| error.error)
    };
    put().map(drop).map_err(|error| format!("{} can't be written: {error}", path.display()))
}

/// JSON the way a person reads it, with a line break at the end.
pub fn pretty(value: &impl Serialize) -> String {
    serde_json::to_string_pretty(value).expect("it has only text keys") + "\n"
}

#[derive(Serialize, Deserialize, Clone)]
pub struct Project {
    format: String,
    version: u64,
    pub name: String,
    pub folder: PathBuf,
    pub ignore: Vec<String>,
}

pub(crate) fn load_project(target: &Path) -> Result<Option<Project>, String> {
    let path = target.join("project.json");
    if !path.exists() {
        return Ok(None);
    }
    let read = || {
        let text = std::fs::read(&path).map_err(|error| error.to_string())?;
        let value: Value = serde_json::from_slice(&text).map_err(|error| error.to_string())?;
        check("project", &PROJECT, &value)?;
        serde_json::from_value(value).map_err(|error| error.to_string())
    };
    read().map(Some).map_err(|error: String| format!("{} can't be read: {error}", path.display()))
}

/// The real path, as far as it exists.
pub(crate) fn resolve(path: &Path) -> PathBuf {
    let path = std::path::absolute(path).unwrap_or_else(|_| path.to_path_buf());
    let mut found = PathBuf::new();
    for part in path.components() {
        if part.as_os_str() == ".." {
            found.pop();
            continue;
        }
        found.push(part);
        if let Ok(real) = found.canonicalize() {
            found = real;
        }
    }
    found
}

/// Scans code, and checks what comes out.
pub(crate) fn make(code: &Code, project: &Project) -> Result<String, String> {
    let graph = scan::deep(|| scan::graph(code, &project.name, &project.ignore))?;
    // The proven check, so a mistake in linking can't reach the diagrams unseen
    if let Some(broken) = venation::check::check(graph.as_bytes())?.broken {
        let why = venation::check::meaning(&broken.problem.rule);
        return Err(format!("canopy made a graph that's wrong, at {}: {why}. Nothing was written.", broken.place));
    }
    Ok(graph)
}

/// Scans a folder and writes the target directory. Without a folder, it's the one that was scanned before.
/// `ignore` adds to the list of what to skip. It gives the graph's text.
pub fn scan(folder: Option<&Path>, target: &Path, ignore: &[String]) -> Result<String, String> {
    scan_all(folder, target, ignore, false)
}

/// The same, with a choice about files that Git doesn't track yet.
pub fn scan_all(folder: Option<&Path>, target: &Path, ignore: &[String], new_files: bool) -> Result<String, String> {
    let target = resolve(target);
    let before = load_project(&target)?;
    let folder = match (folder, &before) {
        (Some(folder), _) => resolve(folder),
        (None, Some(project)) => resolve(&project.folder),
        (None, None) => {
            return Err(format!("{} holds no canopy project yet. Name the folder to scan.", target.display()));
        }
    };
    let (code, place) = (folder.display(), target.display());
    if !folder.is_dir() {
        return Err(format!("{code} isn't a folder. If the code has moved, name its new folder."));
    }
    if target.starts_with(&folder) {
        return Err(format!("{place} is inside the scanned folder. Choose a target outside {code}."));
    }
    let name = folder.file_name().map_or("project".into(), |name| name.to_string_lossy().into_owned());
    let mut project = match before {
        Some(mut project) => {
            if project.folder != folder {
                // The same project may have moved. It can't be in both places.
                if project.folder.exists() || project.name != name {
                    let other = project.folder.display();
                    return Err(format!(
                        "{place} already holds a different project, {other}. Nothing was written. Choose another target."
                    ));
                }
                project.folder = folder.clone();
            }
            project
        }
        None => {
            if target.exists() && std::fs::read_dir(&target).map_or(true, |mut files| files.next().is_some()) {
                return Err(format!(
                    "{place} has other files in it and isn't a canopy target. Nothing was written. \
                     Choose an empty or new folder."
                ));
            }
            let ignore = IGNORE.iter().map(|pattern| pattern.to_string()).collect();
            Project { format: "canopy-project".to_string(), version: 1, name, folder: folder.clone(), ignore }
        }
    };
    for pattern in ignore {
        if !project.ignore.contains(pattern) {
            project.ignore.push(pattern.clone());
        }
    }
    let graph = make(&Code::Folder { root: &folder, new_files }, &project)?;
    std::fs::create_dir_all(target.join("views")).map_err(|error| format!("{place} can't be made: {error}"))?;
    write(&target.join("project.json"), &pretty(&project))?;
    write(&target.join("graph.json"), &graph)?;
    Ok(graph)
}

// ---- The graph ----

/// A place in the code.
#[derive(Deserialize, Serialize, Clone)]
pub struct Place {
    pub file: String,
    pub line: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub end: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub role: Option<String>,
}

/// What canopy itself needs to know about an item. The rest stays as it is in `all`.
#[derive(Deserialize)]
pub struct Item {
    pub id: String,
    pub kind: String,
    pub name: String,
    pub form: Option<String>,
    pub declared_in: Option<String>,
    #[serde(default)]
    pub namespace: String,
    pub at: Vec<Place>,
}

#[derive(Deserialize)]
pub struct File {
    pub path: String,
    pub language: String,
    pub parse_errors: u64,
}

#[derive(Deserialize)]
struct Head {
    #[serde(default)]
    format: Value,
    #[serde(default)]
    version: Value,
}

#[derive(Deserialize)]
struct Content {
    project: String,
    commit: Option<String>,
    files: Vec<File>,
    items: Vec<Box<RawValue>>,
    links: Vec<Value>,
    /// Calls can be nested deeply, so they're only read when they're needed
    bodies: IndexMap<String, Box<RawValue>>,
}

#[derive(Default)]
pub struct Graph {
    /// The file's text.
    pub text: String,
    pub project: String,
    pub commit: Option<String>,
    pub files: Vec<File>,
    pub items: Vec<Item>,
    /// Each item as the file has it, in the same order.
    pub all: Vec<Box<RawValue>>,
    pub links: Vec<Value>,
    pub bodies: IndexMap<String, Box<RawValue>>,
    by_id: HashMap<String, usize>,
}

impl Graph {
    pub fn read(text: String) -> Result<Graph, String> {
        let head: Head = serde_json::from_str(&text).map_err(|error| error.to_string())?;
        if head.format == "canopy-graph" {
            return Err("it's from an older canopy. Scan the code again to open it".to_string());
        }
        if head.format != "venation" {
            return Err("it isn't a canopy graph".to_string());
        }
        // A newer version still goes to the web UI, which says to update
        if head.version != VERSION {
            return Ok(Graph { text, ..Graph::default() });
        }
        let found: Content = serde_json::from_str(&text).map_err(|error| error.to_string())?;
        let items = found.items.iter().map(|item| serde_json::from_str(item.get())).collect::<Result<Vec<Item>, _>>();
        let items = items.map_err(|error| error.to_string())?;
        let by_id = items.iter().enumerate().map(|(at, item)| (item.id.clone(), at)).collect();
        let Content { project, commit, files, items: all, links, bodies } = found;
        Ok(Graph { text, project, commit, files, items, all, links, bodies, by_id })
    }

    pub fn position(&self, id: &str) -> Option<usize> {
        self.by_id.get(id).copied()
    }
}

/// The lines of one place.
#[derive(Serialize)]
pub struct Source {
    #[serde(flatten)]
    pub place: Place,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub missing: bool,
    pub lines: Vec<String>,
    /// How many more lines there are.
    pub cut: u64,
    /// Since the scan.
    pub changed: bool,
}

/// A saved view, or why it can't be read.
#[derive(Serialize)]
#[serde(untagged)]
pub enum View {
    Good { file: String, view: Value },
    Bad { file: String, error: String },
}

pub enum Problem {
    NotFound(String),
    Bad(String),
    Broken(String),
}

impl Problem {
    pub fn text(self) -> String {
        match self {
            Problem::NotFound(why) | Problem::Bad(why) | Problem::Broken(why) => why,
        }
    }
}

/// A target directory with a scan in it.
pub struct Target {
    pub folder: PathBuf,
    graph_file: PathBuf,
    /// The folder that was scanned. None for a graph file that stands alone
    pub code: Option<PathBuf>,
    /// The commit that was scanned, if it wasn't the folder as it was then
    commit: Option<Commit>,
    /// The graph, and when its file was written.
    read: Mutex<(Option<SystemTime>, Arc<Graph>)>,
}

impl Target {
    pub fn open(folder: &Path) -> Result<Target, String> {
        let real = resolve(folder);
        let project = load_project(&real)?.filter(|_| real.join("graph.json").exists());
        let Some(project) = project else {
            let folder = folder.display();
            return Err(format!("{folder} holds no scan yet. Run: canopy scan <folder> --out {folder}"));
        };
        let target = Target { graph_file: real.join("graph.json"), folder: real, code: Some(project.folder), commit: None, read: Mutex::default() };
        target.graph()?;
        Ok(target)
    }

    /// A target directory, or the path of a graph file. One that isn't in a target directory has no source.
    pub fn open_either(path: &Path) -> Result<Target, String> {
        if path.is_dir() || !path.exists() {
            return Target::open(path);
        }
        let file = resolve(path);
        let folder = file.parent().unwrap_or(Path::new("/")).to_path_buf();
        if file.file_name().is_some_and(|name| name == "graph.json") && folder.join("project.json").exists() {
            return Target::open(&folder);
        }
        let target = Target { graph_file: file, folder, code: None, commit: None, read: Mutex::default() };
        target.graph()?;
        Ok(target)
    }

    /// The graph file of a commit. Its source comes from Git.
    pub(crate) fn of_commit(graph_file: PathBuf, code: &Path, commit: Commit) -> Result<Target, String> {
        let folder = graph_file.parent().unwrap_or(Path::new("/")).to_path_buf();
        let target = Target { graph_file, folder, code: Some(code.to_path_buf()), commit: Some(commit), read: Mutex::default() };
        target.graph()?;
        Ok(target)
    }

    fn now(&self) -> Result<(SystemTime, Arc<Graph>), String> {
        let path = &self.graph_file;
        let fail = |why: String| format!("{} can't be read: {why}", path.display());
        let written = std::fs::metadata(path).and_then(|about| about.modified()).map_err(|error| fail(error.to_string()))?;
        let mut read = self.read.lock().unwrap_or_else(|broken| broken.into_inner());
        if read.0 != Some(written) {
            let text = std::fs::read_to_string(path).map_err(|error| fail(error.to_string()))?;
            *read = (Some(written), Arc::new(Graph::read(text).map_err(fail)?));
        }
        Ok((written, read.1.clone()))
    }

    /// The graph, read again if a scan has replaced it.
    pub fn graph(&self) -> Result<Arc<Graph>, String> {
        Ok(self.now()?.1)
    }

    /// The lines of one item, from the scanned folder only.
    pub fn source(&self, id: &str) -> Result<Vec<Source>, Problem> {
        self.read_source(id, |_| None)
    }

    /// The same, but if a file isn't as it was scanned, it's read from the commit that was.
    pub fn source_as_scanned(&self, id: &str) -> Result<Vec<Source>, Problem> {
        let commit = self.graph().map_err(Problem::Broken)?.commit.clone();
        // One that ends in -dirty isn't what was scanned
        let commit = commit.filter(|commit| !commit.is_empty() && commit.bytes().all(|byte| byte.is_ascii_hexdigit()));
        self.read_source(id, |file| git(self.code.as_ref()?, &["cat-file", "blob", &format!("{}:./{file}", commit.as_ref()?)]))
    }

    fn read_source(&self, id: &str, committed: impl Fn(&str) -> Option<Vec<u8>>) -> Result<Vec<Source>, Problem> {
        let (scanned, graph) = self.now().map_err(Problem::Broken)?;
        let at = graph.position(id).ok_or_else(|| Problem::NotFound(format!("There's no item {id} in the graph.")))?;
        let Some(code) = &self.code else {
            return Err(Problem::NotFound("This graph stands alone, so canopy doesn't know where its code is.".to_string()));
        };
        let root = resolve(code);
        let read = |place: &Place| {
            let path = root.join(&place.file).canonicalize().ok().filter(|path| path.starts_with(&root) && path.is_file());
            let there = path.filter(|_| self.commit.is_none()).and_then(|path| {
                let changed = path.metadata().and_then(|about| about.modified()).is_ok_and(|written| written > scanned);
                Some((std::fs::read(path).ok()?, changed))
            });
            let there = match there {
                Some((content, false)) => Some((content, false)),
                other => self.committed(&place.file).or_else(|| committed(&place.file)).map(|content| (content, false)).or(other),
            };
            let Some((content, changed)) = there else {
                return Source { place: place.clone(), missing: true, lines: vec![], cut: 0, changed: false };
            };
            let end = place.end.unwrap_or(place.line);
            let last = end.min(place.line + MOST_LINES - 1);
            let text = String::from_utf8_lossy(&content);
            let count = (last + 1).saturating_sub(place.line) as usize;
            let lines = lines(&text).skip(place.line as usize - 1).take(count).map(String::from).collect();
            Source { place: place.clone(), missing: false, lines, cut: end - last, changed }
        };
        let found = graph.items[at].at.iter().map(read).collect();
        if let Some(commit) = &self.commit {
            commit.rest();
        }
        Ok(found)
    }

    fn committed(&self, file: &str) -> Option<Vec<u8>> {
        self.commit.as_ref()?.read(Path::new(file))
    }

    // ---- Saved views ----

    fn view_paths(&self) -> Vec<PathBuf> {
        let files = std::fs::read_dir(self.folder.join("views")).into_iter().flatten().flatten();
        let mut paths: Vec<_> = files.map(|file| file.path()).filter(|path| path.to_string_lossy().ends_with(".json")).collect();
        paths.sort();
        paths
    }

    /// The file of the view with this name.
    fn view_file(&self, name: &str) -> Option<PathBuf> {
        self.view_paths().into_iter().find(|path| {
            let view = std::fs::read(path).ok().and_then(|text| serde_json::from_slice::<Value>(&text).ok());
            view.is_some_and(|view| view["name"] == name)
        })
    }

    pub fn views(&self) -> Vec<View> {
        let read = |path: PathBuf| {
            let file = path.file_name().unwrap_or_default().to_string_lossy().into_owned();
            let text = std::fs::read(&path).map_err(|error| error.to_string());
            let view = text.and_then(|text| serde_json::from_slice(&text).map_err(|error| error.to_string()));
            match view.and_then(|view: Value| check("view", &VIEW, &view).map(|()| view)) {
                Ok(view) => View::Good { file, view },
                Err(error) => View::Bad { file, error },
            }
        };
        self.view_paths().into_iter().map(read).collect()
    }

    pub fn save_view(&self, view: &Value) -> Result<(), Problem> {
        check("view", &VIEW, view).map_err(Problem::Bad)?;
        let folder = self.folder.join("views");
        std::fs::create_dir_all(&folder).map_err(|error| Problem::Broken(error.to_string()))?;
        let name = view["name"].as_str().unwrap_or_default();
        let path = self.view_file(name).unwrap_or_else(|| {
            let words = name.to_lowercase();
            let words = words.split(|c: char| !c.is_ascii_lowercase() && !c.is_ascii_digit()).filter(|word| !word.is_empty());
            let mut slug = words.collect::<Vec<_>>().join("-");
            slug.truncate(60);
            let slug = if slug.is_empty() { "view" } else { &slug };
            let names = std::iter::once(format!("{slug}.json")).chain((2..).map(|count| format!("{slug}-{count}.json")));
            names.map(|name| folder.join(name)).find(|path| !path.exists()).expect("there's always another number")
        });
        write(&path, &pretty(view)).map_err(Problem::Broken)
    }

    pub fn delete_view(&self, name: &str) -> Result<(), Problem> {
        let path = self.view_file(name).ok_or_else(|| Problem::NotFound(format!("There's no view named {name}.")))?;
        std::fs::remove_file(path).map_err(|error| Problem::Broken(error.to_string()))
    }
}

/// Lines as tree-sitter counts them, so that they fit the graph's line numbers.
fn lines(text: &str) -> impl Iterator<Item = &str> {
    text.strip_suffix('\n').unwrap_or(text).split('\n').map(|line| line.strip_suffix('\r').unwrap_or(line))
}
