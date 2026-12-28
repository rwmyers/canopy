//! The chat box: runs the user's own CLI once per message, and hands it canopy's tools.

use crate::files::{pretty, write};
use rustix::process::{kill_process_group, Pid, Signal};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::hash::{BuildHasher, RandomState};
use std::io::{Read, Write};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

const LONGEST: Duration = Duration::from_secs(600);
/// How long a stopped CLI gets to clean up.
const TO_STOP: Duration = Duration::from_secs(3);
const SHORT: Duration = Duration::from_millis(10);

/// The user's settings. They're kept apart from any target, because a target may come from
/// somewhere else, and this says which program to run.
#[derive(Serialize, Deserialize, Clone)]
#[serde(default)]
pub struct Settings {
    pub on: bool,
    /// `{mcp_config}` and `{session}` are filled in. So is `{message}`. Without it, the message goes to
    /// the CLI's standard input, which also works for messages that start with a dash.
    pub command: Vec<String>,
    /// What to add for follow-up messages.
    pub resume: Vec<String>,
}

impl Default for Settings {
    fn default() -> Self {
        let words = |words: &[&str]| words.iter().map(|word| word.to_string()).collect();
        Settings {
            on: true,
            command: words(&[
                "claude", "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config", "--mcp-config",
                "{mcp_config}", "--allowedTools", "mcp__canopy__*", "--setting-sources", "user",
            ]),
            resume: words(&["--resume", "{session}"]),
        }
    }
}

#[derive(Serialize, Deserialize)]
struct SettingsFile {
    chat: Settings,
}

pub fn settings_file() -> PathBuf {
    let set = std::env::var_os("XDG_CONFIG_HOME").filter(|folder| !folder.is_empty()).map(PathBuf::from);
    let folder = set.unwrap_or_else(|| std::env::home_dir().unwrap_or_default().join(".config"));
    folder.join("canopy/settings.json")
}

impl Settings {
    pub fn load() -> Result<Settings, String> {
        let path = settings_file();
        if !path.exists() {
            return Ok(Settings::default());
        }
        let text = std::fs::read(&path).unwrap_or_default();
        let found = serde_json::from_slice(&text).ok().map(|SettingsFile { chat }| chat);
        found.filter(|chat| !chat.command.is_empty()).ok_or_else(|| {
            let path = path.display();
            format!("canopy can't read the chat settings in {path}. `canopy cli --default` puts the default back.")
        })
    }

    pub fn save(&self) -> Result<(), String> {
        let path = settings_file();
        if let Some(folder) = path.parent() {
            std::fs::create_dir_all(folder).map_err(|error| format!("{} can't be made: {error}", folder.display()))?;
        }
        write(&path, &pretty(&SettingsFile { chat: self.clone() }))
    }
}

/// One conversation. The CLI runs in `work`, which stays empty, and keeps its session there.
#[derive(Clone)]
struct Talk {
    home: PathBuf,
    session: Option<String>,
}

impl Talk {
    fn work(&self) -> PathBuf {
        self.home.join("work")
    }

    fn proposals(&self) -> PathBuf {
        self.home.join("proposals.jsonl")
    }

    fn tools(&self) -> PathBuf {
        self.home.join("mcp.json")
    }
}

pub struct Chat {
    target: PathBuf,
    home: tempfile::TempDir,
    talks: Mutex<HashMap<String, Talk>>,
    busy: Mutex<()>,
    running: Mutex<Option<Child>>,
    stopped: AtomicBool,
}

fn lock<T>(of: &Mutex<T>) -> MutexGuard<'_, T> {
    of.lock().unwrap_or_else(|broken| broken.into_inner())
}

/// What the system says went wrong, without its number.
pub fn reason(error: &std::io::Error) -> String {
    let text = error.to_string();
    text.split(" (os error").next().unwrap_or_default().to_string()
}

fn is_program(path: &Path) -> bool {
    use std::os::unix::fs::PermissionsExt;
    path.metadata().is_ok_and(|about| about.is_file() && about.permissions().mode() & 0o111 != 0)
}

fn is_installed(program: &str) -> bool {
    if program.contains('/') {
        return is_program(Path::new(program));
    }
    std::env::var_os("PATH").is_some_and(|path| std::env::split_paths(&path).any(|folder| is_program(&folder.join(program))))
}

fn file_name(program: &str) -> String {
    Path::new(program).file_name().map_or_else(String::new, |name| name.to_string_lossy().into_owned())
}

fn read_all(from: Option<impl Read + Send + 'static>, done: mpsc::Sender<()>) -> std::thread::JoinHandle<String> {
    std::thread::spawn(move || {
        let mut found = vec![];
        if let Some(mut from) = from {
            from.read_to_end(&mut found).ok();
        }
        done.send(()).ok();
        String::from_utf8_lossy(&found).into_owned()
    })
}

/// The answer, its session and whether it failed, from JSON like Claude Code's or else from plain text.
fn read_answer(out: &str) -> (String, Option<String>, bool) {
    let value: Value = serde_json::from_str(out).unwrap_or_default();
    match value["result"].as_str() {
        Some(answer) => {
            (answer.to_string(), value["session_id"].as_str().map(String::from), value["is_error"] == true)
        }
        None => (out.to_string(), None, false),
    }
}

impl Chat {
    pub fn new(target: &Path) -> Result<Chat, String> {
        let home = tempfile::Builder::new().prefix("canopy-chat-").tempdir();
        Ok(Chat {
            target: target.to_path_buf(),
            home: home.map_err(|error| format!("can't make a temporary folder: {error}"))?,
            talks: Mutex::default(),
            busy: Mutex::default(),
            running: Mutex::default(),
            stopped: AtomicBool::new(false),
        })
    }

    pub fn state(&self) -> Value {
        match Settings::load() {
            Err(problem) => json!({"on": false, "problem": problem}),
            Ok(now) => json!({
                "on": now.on, "cli": file_name(&now.command[0]), "found": is_installed(&now.command[0]),
                "command": now.command,
            }),
        }
    }

    pub fn ask(&self, message: &str, talk: Option<&str>) -> Result<Value, String> {
        let _busy = match self.busy.try_lock() {
            Ok(busy) => busy,
            Err(std::sync::TryLockError::Poisoned(broken)) => broken.into_inner(),
            Err(std::sync::TryLockError::WouldBlock) => {
                return Err("The CLI is still answering the last message.".to_string());
            }
        };
        let now = Settings::load()?;
        if !now.on {
            return Err("Chat is off. `canopy cli --on` turns it on.".to_string());
        }
        let known = talk.and_then(|id| Some((id.to_string(), lock(&self.talks).get(id)?.clone())));
        let (id, mut talk) = match known {
            Some(known) => known,
            None => self.start().map_err(|error| format!("can't start a conversation: {error}"))?,
        };
        let answer = self.run(message, &now, &mut talk)?;
        let proposals = std::fs::read_to_string(talk.proposals()).unwrap_or_default();
        let proposals: Vec<Value> = proposals.lines().filter_map(|row| serde_json::from_str(row).ok()).collect();
        lock(&self.talks).insert(id.clone(), talk);
        Ok(json!({"talk": id, "answer": answer.trim(), "proposals": proposals}))
    }

    fn start(&self) -> std::io::Result<(String, Talk)> {
        // Random, so that a page from before a restart can't join another conversation
        let id = format!("{:016x}{:016x}", RandomState::new().hash_one(0), RandomState::new().hash_one(1));
        let mut talks = lock(&self.talks);
        let talk = Talk { home: self.home.path().join(format!("talk-{}", talks.len() + 1)), session: None };
        std::fs::create_dir_all(talk.work())?;
        let canopy = std::env::current_exe()?;
        let args = [Path::new("mcp"), &self.target, Path::new("--proposals"), &talk.proposals()].map(Path::to_path_buf);
        let tools = json!({"mcpServers": {"canopy": {"type": "stdio", "command": canopy, "args": args}}});
        std::fs::write(talk.tools(), tools.to_string())?;
        talks.insert(id.clone(), talk.clone());
        Ok((id, talk))
    }

    fn run(&self, message: &str, now: &Settings, talk: &mut Talk) -> Result<String, String> {
        std::fs::write(talk.proposals(), "").map_err(|error| error.to_string())?;
        let resume = if talk.session.is_some() { &now.resume[..] } else { &[] };
        let words: Vec<&String> = now.command.iter().chain(resume).collect();
        let is_typed = !words.iter().any(|word| *word == "{message}");
        // Only whole arguments are filled in, so a message can't become anything but one argument
        let filled = |word: &&String| match word.as_str() {
            "{message}" => message.to_string(),
            "{mcp_config}" => talk.tools().to_string_lossy().into_owned(),
            "{session}" => talk.session.clone().unwrap_or_default(),
            word => word.to_string(),
        };
        let command: Vec<String> = words.iter().map(filled).collect();
        self.stopped.store(false, Ordering::SeqCst);
        // In a group of its own, so that what it starts can be stopped with it
        let started = Command::new(&command[0])
            .args(&command[1..])
            .current_dir(talk.work())
            .process_group(0)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn();
        let mut child = started.map_err(|error| {
            format!("canopy couldn't run {}: {}. `canopy cli` shows the command.", command[0], reason(&error))
        })?;
        let (done, wait) = mpsc::channel();
        let (out, err) = (read_all(child.stdout.take(), done.clone()), read_all(child.stderr.take(), done));
        if let Some(mut input) = child.stdin.take() {
            let typed = if is_typed { message.to_string() } else { String::new() };
            // On its own, because the CLI may not read it all before it answers
            std::thread::spawn(move || input.write_all(typed.as_bytes()).ok());
        }
        *lock(&self.running) = Some(child);
        let end = Instant::now() + LONGEST;
        // Its output has to end, and so does the CLI itself
        let finished = (0..2).all(|_| wait.recv_timeout(end.saturating_duration_since(Instant::now())).is_ok());
        let status = if finished { self.finish(end) } else { None };
        let Some(status) = status else {
            self.stop();
            self.finish(Instant::now() + TO_STOP);
            return Err(format!("The CLI took more than {} minutes, so canopy stopped it.", LONGEST.as_secs() / 60));
        };
        if self.stopped.load(Ordering::SeqCst) {
            return Err("Stopped.".to_string());
        }
        let (out, err) = (out.join().unwrap_or_default(), err.join().unwrap_or_default());
        let (answer, session, failed) = read_answer(&out);
        if failed || !status.success() {
            let said = [&answer, &err, &out].into_iter().find(|said| !said.is_empty()).map_or("", |said| said.trim());
            let start = said.char_indices().rev().nth(1499).map_or(0, |(at, _)| at);
            let code = status.code().map_or_else(|| status.to_string(), |code| format!("code {code}"));
            let why = if said.is_empty() { format!(" with {code}.") } else { format!(": {}", &said[start..]) };
            return Err(format!("{} failed{why}", file_name(&command[0])));
        }
        talk.session = session.or(talk.session.take());
        Ok(answer)
    }

    /// Waits for the CLI to end. None if it takes too long.
    fn finish(&self, end: Instant) -> Option<std::process::ExitStatus> {
        loop {
            let mut running = lock(&self.running);
            // Its number stays taken until this, so `stop` can't hit another program
            if let Ok(Some(status)) = running.as_mut()?.try_wait() {
                *running = None;
                return Some(status);
            }
            drop(running);
            if Instant::now() > end {
                return None;
            }
            std::thread::sleep(SHORT);
        }
    }

    /// Stops the CLI and whatever it started, such as canopy's own tool server.
    pub fn stop(&self) {
        let send = |signal| {
            let running = lock(&self.running);
            let group = running.as_ref().and_then(|child| Pid::from_raw(child.id() as i32));
            group.is_some_and(|group| kill_process_group(group, signal).is_ok())
        };
        if lock(&self.running).is_none() {
            return;
        }
        self.stopped.store(true, Ordering::SeqCst);
        if !send(Signal::TERM) {
            return;
        }
        let end = Instant::now() + TO_STOP;
        while Instant::now() < end {
            if lock(&self.running).is_none() {
                return;
            }
            std::thread::sleep(SHORT);
        }
        send(Signal::KILL);
    }

    pub fn close(&self) {
        self.stop();
        std::fs::remove_dir_all(self.home.path()).ok();
    }
}
