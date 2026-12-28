//! `canopy serve`: one repo as it is now, and any two of its versions compared.

use crate::compare::Comparison;
use crate::files::{self, load_project, resolve, Project, Target};
use crate::repo::{self, Commit};
use crate::scan::Code;
use include_dir::{include_dir, Dir};
use serde_json::{json, Value};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, MutexGuard};

/// Another scanner can find something else in the same commit, so kept graphs are only good for this one.
static SCANNER: Dir = include_dir!("$CARGO_MANIFEST_DIR/src");
static LIBRARIES: &str = include_str!("../Cargo.lock");
/// How many commits stay in memory.
const MOST_OPEN: usize = 4;

/// A side of a comparison that can't be shown, or what went wrong on the way.
pub enum Trouble {
    Asked(String),
    Failed(String),
}

pub struct Repository {
    folder: PathBuf,
    pub now: Arc<Target>,
    open: Mutex<Vec<(PathBuf, Arc<Target>)>>,
    /// Held while scanning, so that two requests don't write the same thing
    scanning: Mutex<()>,
}

/// The versions of a comparison. None is the code as it is now.
pub type Two<'v> = [Option<&'v str>; 2];

fn hold<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(|broken| broken.into_inner())
}

/// Where a repo's graphs go if nobody says: a folder of its own below ~/.local/share/canopy.
fn usual_target(folder: &Path) -> Result<PathBuf, String> {
    let set = |name| std::env::var_os(name).map(PathBuf::from).filter(|path| path.is_absolute());
    let data = set("XDG_DATA_HOME").or_else(|| Some(set("HOME")?.join(".local/share")));
    let data = data.ok_or("canopy doesn't know your home folder. Say where to write, with --out.")?.join("canopy");
    let name = folder.file_name().map_or("project".into(), |name| name.to_string_lossy());
    // Another repo can have the same name
    let names = std::iter::once(name.to_string()).chain((2..).map(|count| format!("{name}-{count}")));
    let free = |path: &PathBuf| !path.exists() || load_project(path).ok().flatten().is_some_and(|project| project.folder == folder);
    Ok(names.map(|name| data.join(name)).find(free).expect("there's always another number"))
}

impl Repository {
    /// Scans the repo as it is now, with edits and new files that aren't committed yet.
    pub fn open(folder: &Path, out: Option<&Path>, ignore: &[String]) -> Result<Repository, String> {
        let shown = folder.display();
        let folder = resolve(folder);
        if !folder.is_dir() {
            return Err(format!("{shown} isn't a folder."));
        }
        let top = repo::top(&folder).ok_or_else(|| {
            format!("{shown} isn't in a Git repo that canopy can read. For other code, use canopy scan and canopy open.")
        })?;
        let target = out.map_or_else(|| usual_target(&folder), |out| Ok(resolve(out)))?;
        if target.starts_with(resolve(&top)) {
            return Err(format!("{} is inside the repo. Choose a target outside {}.", target.display(), top.display()));
        }
        files::scan_all(Some(&folder), &target, ignore, true)?;
        let found = Repository { folder, now: Arc::new(Target::open(&target)?), open: Mutex::default(), scanning: Mutex::default() };
        found.tidy()?;
        Ok(found)
    }

    fn project(&self) -> Result<Project, String> {
        load_project(&self.now.folder)?.ok_or_else(|| format!("{} is no longer a canopy target", self.now.folder.display()))
    }

    fn commits(&self) -> PathBuf {
        self.now.folder.join("commits")
    }

    /// The folder with the graphs that this scanner made, leaving out what the project leaves out now.
    fn kept(&self, project: &Project) -> PathBuf {
        let mut hash = DefaultHasher::new();
        (&project.name, &project.ignore, LIBRARIES).hash(&mut hash);
        let mut folders = vec![&SCANNER];
        while let Some(folder) = folders.pop() {
            folder.files().for_each(|file| (file.path(), file.contents()).hash(&mut hash));
            folders.extend(folder.dirs());
        }
        self.commits().join(format!("{:016x}", hash.finish()))
    }

    /// Removes the graphs of commits that another scanner made.
    fn tidy(&self) -> Result<(), String> {
        let kept = self.kept(&self.project()?);
        for folder in std::fs::read_dir(self.commits()).into_iter().flatten().flatten().map(|entry| entry.path()) {
            let name = folder.file_name().unwrap_or_default().to_string_lossy().into_owned();
            if folder != kept && name.len() == 16 && name.bytes().all(|byte| byte.is_ascii_hexdigit()) {
                std::fs::remove_dir_all(&folder).ok(); // it's only in the way
            }
        }
        Ok(())
    }

    /// Scans the code again as it is now.
    pub fn scan(&self) -> Result<(), String> {
        let _alone = hold(&self.scanning);
        files::scan_all(Some(&self.folder), &self.now.folder, &[], true).map(drop)
    }

    pub fn versions(&self) -> Result<Value, String> {
        let commit = self.now.graph()?.commit.clone().unwrap_or_default();
        Ok(repo::versions(&self.folder, commit.ends_with("-dirty")))
    }

    /// The graph of a commit, if it was scanned before.
    fn opened(&self, id: &str, file: &Path) -> Result<Option<Arc<Target>>, String> {
        if let Some((_, target)) = hold(&self.open).iter().find(|(path, _)| path == file) {
            return Ok(Some(target.clone()));
        }
        if !file.exists() {
            return Ok(None);
        }
        let commit = Commit::open(&self.folder, id)?;
        let target = Arc::new(Target::of_commit(file.to_path_buf(), &self.folder, commit)?);
        let mut open = hold(&self.open);
        open.insert(0, (file.to_path_buf(), target.clone()));
        open.truncate(MOST_OPEN);
        Ok(Some(target))
    }

    fn at(&self, id: &str) -> Result<Arc<Target>, String> {
        let project = self.project()?;
        let folder = self.kept(&project);
        let file = folder.join(format!("{id}.json"));
        if let Ok(Some(found)) = self.opened(id, &file) {
            return Ok(found);
        }
        let commit = Commit::open(&self.folder, id)?;
        let graph = files::make(&Code::Commit(&commit), &project)?;
        std::fs::create_dir_all(&folder).map_err(|error| format!("{} can't be made: {error}", folder.display()))?;
        files::write(&file, &graph)?;
        self.opened(id, &file)?.ok_or_else(|| format!("{} is gone", file.display()))
    }

    /// Two versions compared, as JSON. `scan` first reads the code again, if it's one of them.
    pub fn compare(&self, versions: Two, renames: &[(String, String)], scan: bool) -> Result<String, Trouble> {
        if versions == [None, None] {
            return Err(Trouble::Asked("Choose a version to compare with.".to_string()));
        }
        let find = |version: Option<&str>| version.map(|version| repo::find(&self.folder, version)).transpose();
        let ids = [find(versions[0]).map_err(Trouble::Asked)?, find(versions[1]).map_err(Trouble::Asked)?];
        if scan && versions.contains(&None) {
            self.scan().map_err(Trouble::Failed)?;
        }
        let alone = hold(&self.scanning);
        let get = |id: &Option<String>| id.as_ref().map_or_else(|| Ok(self.now.clone()), |id| self.at(id));
        let (old, new) = if ids[0] == ids[1] {
            let one = get(&ids[0]);
            (one.clone(), one)
        } else {
            std::thread::scope(|scope| {
                let old = scope.spawn(|| get(&ids[0]));
                let new = get(&ids[1]);
                (old.join().unwrap_or_else(|_| Err("the scan stopped early".to_string())), new)
            })
        };
        drop(alone);
        let two = Comparison { old: old.map_err(Trouble::Failed)?, new: new.map_err(Trouble::Failed)? };
        let graph = two.graph(renames).map_err(if renames.is_empty() { Trouble::Failed } else { Trouble::Asked })?;
        let about = |target: &Target, version: Option<&str>, id: &Option<String>| {
            let mut place = target.place();
            place["version"] = json!(version);
            place["id"] = json!(id);
            place["name"] = version.map_or_else(|| json!("now"), |version| json!(repo::called(&self.folder, version)));
            place
        };
        let sides = json!({"old": about(&two.old, versions[0], &ids[0]), "new": about(&two.new, versions[1], &ids[1])});
        Ok(format!(r#"{{"compare": {sides}, "graph": {graph}}}"#))
    }

    /// One side of a comparison that was made before. It scans nothing.
    pub fn side(&self, id: &str) -> Result<Arc<Target>, String> {
        if id.is_empty() {
            return Ok(self.now.clone());
        }
        let file = self.kept(&self.project()?).join(format!("{id}.json"));
        let found = if repo::is_commit_id(id) { self.opened(id, &file)? } else { None };
        found.ok_or_else(|| format!("{id} isn't scanned."))
    }
}
