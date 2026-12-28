//! A Git repo's versions, read straight from Git's objects. Nothing is checked out, and nothing in the repo is
//! written.

use serde_json::{json, Value};
use std::collections::HashMap;
use std::ffi::OsStr;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::path::{Component, Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::Mutex;

/// How many commits the page can choose from without typing one.
const MOST_COMMITS: &str = "1000";
const MOST_LINKS: usize = 40;

fn command(folder: &Path) -> Command {
    let mut command = Command::new("git");
    command.args(["-c", "core.fsmonitor=false", "-C"]).arg(folder);
    // It takes no locks, and fetches nothing that a partial clone left out
    command.env("GIT_OPTIONAL_LOCKS", "0").env("GIT_NO_LAZY_FETCH", "1");
    command
}

/// Runs Git without letting it write to the scanned repo or run that repo's hooks.
pub(crate) fn git(folder: &Path, args: &[&str]) -> Option<Vec<u8>> {
    let done = command(folder).args(args).stdin(Stdio::null()).output().ok()?;
    done.status.success().then_some(done.stdout)
}

/// What Git says in one line. None if it's empty.
fn line(folder: &Path, args: &[&str]) -> Option<String> {
    let said = String::from_utf8_lossy(&git(folder, args)?).trim().to_string();
    (!said.is_empty()).then_some(said)
}

pub(crate) fn is_commit_id(text: &str) -> bool {
    matches!(text.len(), 40 | 64) && text.bytes().all(|byte| byte.is_ascii_hexdigit())
}

/// The top folder of the repo that a folder is in.
pub fn top(folder: &Path) -> Option<PathBuf> {
    let said = git(folder, &["rev-parse", "--show-toplevel"])?;
    let said = said.strip_suffix(b"\n").unwrap_or(&said);
    (!said.is_empty()).then(|| PathBuf::from(OsStr::from_bytes(said)))
}

/// The commit that a branch, a tag or anything else Git understands stands for.
pub fn find(folder: &Path, version: &str) -> Result<String, String> {
    let found = (!version.starts_with('-')).then(|| line(folder, &["rev-parse", "-q", "--verify", &format!("{version}^{{commit}}")]));
    found.flatten().filter(|id| is_commit_id(id)).ok_or_else(|| format!("Git knows no commit called {version}."))
}

pub fn short(folder: &Path, id: &str) -> String {
    line(folder, &["rev-parse", "--short=7", id]).unwrap_or_else(|| id.chars().take(7).collect())
}

/// Everything there is to choose from, newest first, and what to compare the code with to begin with.
/// `edited` says if the code as it is now has more than its last commit.
pub fn versions(folder: &Path, edited: bool) -> Value {
    let format = "--format=%(refname)%00%(creatordate:short)%00%(contents:subject)";
    let refs = git(folder, &["for-each-ref", "--sort=-creatordate", format, "refs/heads", "refs/tags", "refs/remotes"]);
    let log = ["log", "--no-show-signature", "-n", MOST_COMMITS, "--format=%H%x00%h%x00%cs%x00%s", "HEAD", "--"];
    let (refs, log) = (refs.unwrap_or_default(), git(folder, &log).unwrap_or_default());
    let (refs, log) = (String::from_utf8_lossy(&refs), String::from_utf8_lossy(&log));
    let mut all = vec![];
    for one in refs.lines() {
        let [id, date, note] = one.splitn(3, '\0').collect::<Vec<_>>()[..] else { continue };
        let kinds = [("refs/heads/", "branch"), ("refs/tags/", "tag"), ("refs/remotes/", "remote branch")];
        let Some((name, kind)) = kinds.iter().find_map(|(start, kind)| Some((id.strip_prefix(start)?, kind))) else { continue };
        if !(*kind == "remote branch" && name.ends_with("/HEAD")) {
            all.push(json!({"id": id, "name": name, "kind": kind, "date": date, "note": note}));
        }
    }
    for one in log.lines() {
        let [id, name, date, note] = one.splitn(4, '\0').collect::<Vec<_>>()[..] else { continue };
        all.push(json!({"id": id, "name": name, "kind": "commit", "date": date, "note": note}));
    }

    let head = line(folder, &["symbolic-ref", "-q", "HEAD"]);
    let remote = line(folder, &["symbolic-ref", "-q", "refs/remotes/origin/HEAD"]);
    let usual = ["refs/heads/main", "refs/heads/master"].map(String::from).into_iter().chain(remote);
    let usual = usual.chain(["refs/remotes/origin/main", "refs/remotes/origin/master"].map(String::from));
    let main = usual.into_iter().find(|name| find(folder, name).is_ok());
    let start = match main {
        // Not what main got since then, which would look like something this branch removed
        Some(main) if head.as_ref() != Some(&main) => match line(folder, &["merge-base", &main, "HEAD"]) {
            Some(split) if find(folder, &main).as_ref() != Ok(&split) => {
                let name = format!("{}, where this branch left it", called(folder, &main));
                all.insert(0, json!({"id": split, "name": name, "kind": "commit", "date": "", "note": short(folder, &split)}));
                Some(split)
            }
            _ => Some(main),
        },
        // On the main branch itself: the last commit, or the one before if nothing changed since
        _ => find(folder, if edited { "HEAD" } else { "HEAD~1" }).or_else(|_| find(folder, "HEAD")).ok(),
    };
    json!({"branch": head.map(|head| called(folder, &head)), "start": start, "versions": all})
}

/// A version's name, for people.
pub fn called(folder: &Path, version: &str) -> String {
    let starts = ["refs/heads/", "refs/tags/", "refs/remotes/"];
    match starts.iter().find_map(|start| version.strip_prefix(start)) {
        Some(name) => name.to_string(),
        None if is_commit_id(version) => short(folder, version),
        None => version.to_string(),
    }
}

/// A running `git cat-file`, which gives one file after another.
struct Reader {
    running: Child,
    ask: ChildStdin,
    answers: BufReader<ChildStdout>,
}

impl Reader {
    fn start(folder: &Path) -> Option<Reader> {
        let mut git = command(folder);
        git.args(["cat-file", "--batch"]).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null());
        let mut running = git.spawn().ok()?;
        let (ask, answers) = (running.stdin.take()?, BufReader::new(running.stdout.take()?));
        Some(Reader { running, ask, answers })
    }

    fn read(&mut self, object: &str) -> Option<Vec<u8>> {
        writeln!(self.ask, "{object}").ok()?;
        let mut about = String::new();
        self.answers.read_line(&mut about).ok()?;
        // "<object> blob <size>", or "<object> missing"
        let size: usize = about.trim_end().split(' ').nth(2)?.parse().ok()?;
        let mut content = vec![0; size + 1];
        self.answers.read_exact(&mut content).ok()?;
        content.pop(); // a line break after each one
        Some(content)
    }
}

impl Drop for Reader {
    fn drop(&mut self) {
        self.running.kill().ok();
        self.running.wait().ok();
    }
}

/// The files of a folder as they were in one commit.
pub struct Commit {
    folder: PathBuf,
    pub id: String,
    /// Each file's object, and if it's a symbolic link
    files: HashMap<PathBuf, (String, bool)>,
    reader: Mutex<Option<Reader>>,
}

impl Commit {
    pub fn open(folder: &Path, id: &str) -> Result<Commit, String> {
        // From a folder inside the repo, Git lists only what's in it
        let listed = git(folder, &["ls-tree", "-r", "-z", id]).ok_or_else(|| format!("Git can't read the commit {id}."))?;
        let mut files = HashMap::new();
        for entry in listed.split(|byte| *byte == 0).filter(|entry| !entry.is_empty()) {
            // "<mode> <type> <object>\t<path>"
            let Some(tab) = entry.iter().position(|byte| *byte == b'\t') else { continue };
            let about = String::from_utf8_lossy(&entry[..tab]).into_owned();
            let [mode, "blob", object] = about.split(' ').collect::<Vec<_>>()[..] else { continue };
            files.insert(PathBuf::from(OsStr::from_bytes(&entry[tab + 1..])), (object.to_string(), mode == "120000"));
        }
        Ok(Commit { folder: folder.to_path_buf(), id: id.to_string(), files, reader: Mutex::default() })
    }

    pub fn short(&self) -> String {
        short(&self.folder, &self.id)
    }

    /// Every file, and every link that leads to one.
    pub fn paths(&self) -> Vec<PathBuf> {
        self.files.keys().filter(|path| self.follow(path).is_some()).cloned().collect()
    }

    fn object(&self, object: &str) -> Option<Vec<u8>> {
        let mut reader = self.reader.lock().unwrap_or_else(|broken| broken.into_inner());
        if reader.is_none() {
            *reader = Reader::start(&self.folder);
        }
        let found = reader.as_mut()?.read(object);
        if found.is_none() {
            *reader = None; // it may be in the middle of an answer
        }
        found
    }

    /// The object of a file, through any links. None if it leads out of the folder, as a link in a real one may.
    fn follow(&self, path: &Path) -> Option<&str> {
        let mut path = path.to_path_buf();
        'links: for _ in 0..MOST_LINKS {
            let mut found = PathBuf::new();
            let mut parts = path.components();
            while let Some(part) = parts.next() {
                match part {
                    Component::CurDir => {}
                    Component::ParentDir => {
                        if !found.pop() {
                            return None;
                        }
                    }
                    Component::Normal(name) => found.push(name),
                    Component::RootDir | Component::Prefix(_) => return None,
                }
                if let Some((object, true)) = self.files.get(&found) {
                    let to = self.object(object)?;
                    let rest = parts.as_path().to_path_buf();
                    found.pop();
                    path = found.join(OsStr::from_bytes(&to)).join(rest);
                    continue 'links;
                }
            }
            return self.files.get(&found).map(|(object, _)| object.as_str());
        }
        None
    }

    pub fn read(&self, path: &Path) -> Option<Vec<u8>> {
        self.object(self.follow(path)?)
    }

    /// Stops Git. Reading starts it again.
    pub fn rest(&self) {
        *self.reader.lock().unwrap_or_else(|broken| broken.into_inner()) = None;
    }
}
