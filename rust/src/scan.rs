//! Reads a folder, or one as it was in a commit: which files count, and what each language finds in them.

use crate::languages;
use crate::repo::{git, Commit};
use std::ffi::OsStr;
use std::os::unix::ffi::OsStrExt;
use std::path::{Path, PathBuf};
use venation::facts::Facts;

/// Bundled libraries and build output, as folder names anywhere in the project
pub const IGNORE: &[&str] = &[
    "build", "target", "out", "dist", "node_modules", "third_party", "third-party", "vendor", "extern", "external",
    ".venv", "venv", "__pycache__", "cmake-build-*",
];
/// Code can be nested deeply, and the scanners follow it with recursion
const STACK: usize = 1 << 30;

/// Where code is read from.
pub enum Code<'c> {
    /// A folder as it is now. `new_files` are those that Git doesn't track yet, and isn't told to ignore either
    Folder { root: &'c Path, new_files: bool },
    Commit(&'c Commit),
}

impl Code<'_> {
    fn files(&self) -> Vec<PathBuf> {
        match self {
            Code::Folder { root, new_files } => list_files(root, *new_files),
            Code::Commit(commit) => commit.paths(),
        }
    }

    fn read(&self, path: &Path) -> Result<Vec<u8>, String> {
        match self {
            Code::Folder { root, .. } => std::fs::read(root.join(path)).map_err(|error| error.to_string()),
            Code::Commit(commit) => commit.read(path).ok_or_else(|| "Git doesn't have it here".to_string()),
        }
    }

    /// The commit it's from, and if there's more in it than in that commit.
    fn commit(&self, found: &Facts) -> Option<String> {
        match self {
            Code::Folder { root, new_files } => {
                let new = if *new_files { untracked(root) } else { vec![] };
                commit(root, found.files.iter().any(|file| new.contains(&PathBuf::from(&file.path))))
            }
            Code::Commit(commit) => Some(commit.short()),
        }
    }
}

/// The files of a project that aren't ignored.
pub struct ProjectFiles<'p> {
    pub name: &'p str,
    code: &'p Code<'p>,
    /// How it's shown, and where it is below the folder. Sorted.
    files: Vec<(String, PathBuf)>,
}

impl ProjectFiles<'_> {
    pub fn paths(&self) -> impl Iterator<Item = &str> {
        self.files.iter().map(|(shown, _)| shown.as_str())
    }

    pub fn read(&self, path: &str) -> Option<Vec<u8>> {
        let at = self.files.binary_search_by(|(shown, _)| shown.as_str().cmp(path)).ok()?;
        self.code.read(&self.files[at].1).ok()
    }
}

/// Every file below a folder, except Git's own.
fn walk(folder: &Path, below: &Path, out: &mut Vec<PathBuf>) {
    for entry in std::fs::read_dir(folder.join(below)).into_iter().flatten().flatten() {
        let path = below.join(entry.file_name());
        match entry.file_type() {
            Ok(kind) if kind.is_dir() => {
                if entry.file_name() != ".git" {
                    walk(folder, &path, out);
                }
            }
            _ => out.push(path),
        }
    }
}

/// The names in a list from Git.
fn names(list: Option<Vec<u8>>) -> Vec<PathBuf> {
    let list = list.unwrap_or_default();
    let names = list.split(|byte| *byte == 0).filter(|name| !name.is_empty());
    names.map(|name| PathBuf::from(OsStr::from_bytes(name))).collect()
}

fn untracked(folder: &Path) -> Vec<PathBuf> {
    names(git(folder, &["ls-files", "-z", "--others", "--exclude-standard"]))
}

/// What Git tracks, or every file if there's no Git.
fn list_files(folder: &Path, new_files: bool) -> Vec<PathBuf> {
    let mut found = names(git(folder, &["ls-files", "-z"]));
    if new_files {
        found.extend(untracked(folder));
    }
    if found.is_empty() {
        walk(folder, Path::new(""), &mut found);
    }
    let Ok(root) = folder.canonicalize() else { return vec![] };
    found.retain(|path| folder.join(path).canonicalize().is_ok_and(|real| real.is_file() && real.starts_with(&root)));
    found
}

enum Piece {
    Any,
    One,
    Char(char),
    Set { except: bool, ranges: Vec<(char, char)> },
}

/// Reads a shell pattern with `*`, `?` and `[...]`, as Python's fnmatch does.
fn pieces(pattern: &str) -> Vec<Piece> {
    let chars: Vec<char> = pattern.chars().collect();
    let (mut out, mut at) = (vec![], 0);
    while at < chars.len() {
        let char = chars[at];
        at += 1;
        out.push(match char {
            '*' => Piece::Any,
            '?' => Piece::One,
            '[' => {
                let except = chars.get(at) == Some(&'!');
                let start = at + usize::from(except);
                // A ] right at the start is one of the characters
                let Some(length) = chars.iter().skip(start + 1).position(|c| *c == ']') else {
                    out.push(Piece::Char('['));
                    continue;
                };
                let (end, mut next, mut ranges) = (start + 1 + length, start, vec![]);
                while next < end {
                    let is_range = next + 2 < end && chars[next + 1] == '-';
                    let last = if is_range { next + 2 } else { next };
                    ranges.push((chars[next], chars[last]));
                    next = last + 1;
                }
                at = end + 1;
                Piece::Set { except, ranges }
            }
            char => Piece::Char(char),
        });
    }
    out
}

fn matches(pattern: &[Piece], text: &str) -> bool {
    let text: Vec<char> = text.chars().collect();
    let (mut at, mut next) = (0, 0);
    // Where the last * was, and how far it reaches
    let mut star: Option<(usize, usize)> = None;
    while at < text.len() {
        let char = text[at];
        let fits = match pattern.get(next) {
            Some(Piece::Any) => {
                star = Some((next, at));
                next += 1;
                continue;
            }
            Some(Piece::One) => true,
            Some(Piece::Char(wanted)) => *wanted == char,
            Some(Piece::Set { except, ranges }) => {
                ranges.iter().any(|(first, last)| (*first..=*last).contains(&char)) != *except
            }
            None => false,
        };
        if fits {
            (at, next) = (at + 1, next + 1);
        } else if let Some((place, reach)) = star {
            star = Some((place, reach + 1));
            (at, next) = (reach + 1, place + 1);
        } else {
            return false;
        }
    }
    pattern[next..].iter().all(|piece| matches!(piece, Piece::Any))
}

/// Patterns for files and folders to leave out.
struct Ignore(Vec<(bool, Vec<Piece>)>);

impl Ignore {
    fn new<S: AsRef<str>>(patterns: &[S]) -> Self {
        let read = |pattern: &S| {
            let pattern = pattern.as_ref().trim_end_matches('/');
            (pattern.contains('/'), pieces(pattern.trim_start_matches('/')))
        };
        Ignore(patterns.iter().map(read).collect())
    }

    /// A pattern with a slash is a path from the top. One without matches any folder or file name.
    fn has(&self, path: &str) -> bool {
        self.0.iter().any(|(from_top, pattern)| {
            if *from_top {
                let ends = path.match_indices('/').map(|(at, _)| at).chain([path.len()]);
                ends.into_iter().any(|end| matches(pattern, &path[..end]))
            } else {
                path.split('/').any(|part| matches(pattern, part))
            }
        })
    }
}

fn commit(folder: &Path, more: bool) -> Option<String> {
    let head = git(folder, &["rev-parse", "--short=7", "HEAD"]).filter(|head| !head.is_empty())?;
    let changed = git(folder, &["status", "--porcelain", "--untracked-files=no", "--", "."]);
    let dirty = if more || changed.is_some_and(|changed| !changed.is_empty()) { "-dirty" } else { "" };
    Some(String::from_utf8_lossy(&head).trim().to_string() + dirty)
}

fn read_all(code: &Code, name: &str, ignore: &Ignore) -> Result<Facts, String> {
    let listed = code.files().into_iter().map(|path| (path.to_string_lossy().into_owned(), path));
    let mut files: Vec<_> = listed.filter(|(shown, _)| !ignore.has(shown)).collect();
    files.sort();
    files.dedup();
    let project = ProjectFiles { name, code, files };
    let mut known = languages::load(&project);
    let mut facts = Facts { project: name.to_string(), commit: None, languages: vec![], files: vec![] };
    let mut used = vec![false; known.len()];
    for (shown, path) in &project.files {
        let Some(extension) = path.extension().map(|extension| extension.to_string_lossy().to_lowercase()) else {
            continue;
        };
        let Some(at) = known.iter().position(|l| l.extensions().contains(&extension.as_str())) else { continue };
        if path.to_str().is_none() {
            return Err(format!("{shown} has a name that isn't UTF-8. Rename it, or ignore it."));
        }
        let source = code.read(path).map_err(|error| format!("{shown} can't be read: {error}"))?;
        let mut found = known[at].read(shown, &source);
        found.path = shown.clone();
        found.language = known[at].language().name;
        facts.files.push(found);
        used[at] = true;
    }
    for language in &mut known {
        let name = language.language().name;
        let mut files: Vec<_> = facts.files.iter_mut().filter(|file| file.language == name).collect();
        language.finish(&mut files);
    }
    facts.languages = known.iter().zip(used).filter(|(_, used)| *used).map(|(l, _)| l.language()).collect();
    facts.commit = code.commit(&facts);
    Ok(facts)
}

/// Everything the scanners find in a folder. Call it from `deep`, and drop what it returns there.
pub fn read_folder<S: AsRef<str>>(folder: &Path, name: &str, ignore: &[S]) -> Result<Facts, String> {
    read_all(&Code::Folder { root: folder, new_files: false }, name, &Ignore::new(ignore))
}

/// The graph file's text. Call it from `deep`.
pub fn graph<S: AsRef<str>>(code: &Code, name: &str, ignore: &[S]) -> Result<String, String> {
    Ok(venation::link::link(&read_all(code, name, &Ignore::new(ignore))?)?.text())
}

/// Runs something with room for deeply nested code, such as a long `else if` or sum.
pub fn deep<T: Send>(run: impl FnOnce() -> Result<T, String> + Send) -> Result<T, String> {
    std::thread::scope(|scope| {
        let running = std::thread::Builder::new().stack_size(STACK).spawn_scoped(scope, run);
        running.map_err(|error| error.to_string())?.join().unwrap_or_else(|_| Err("the scan stopped early".to_string()))
    })
}
