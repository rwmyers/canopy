//! The canopy command.

use canopy::chat::{settings_file, Settings};
use canopy::compare::Comparison;
use canopy::files::{self, Graph};
use canopy::scan::{self, deep, IGNORE};
use canopy::server::{is_local, Server};
use canopy::tools;
use canopy::versions::Repository;
use clap::{Args, Parser, Subcommand};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::Arc;

const PORT: u16 = 8421;

/// Class and sequence diagrams from a syntax-only scan of a codebase.
#[derive(Parser)]
#[command(version)]
struct Canopy {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Read code and write its graph to a target directory
    Scan {
        /// The code to scan. Leave out to scan the same folder again
        folder: Option<PathBuf>,
        /// Where to write. Never inside the code
        #[arg(long, value_name = "TARGET")]
        out: PathBuf,
        /// Also skip this folder or file. Remembered in project.json
        #[arg(long, value_name = "PATTERN")]
        ignore: Vec<String>,
    },
    /// Serve the web UI for a target directory
    Open {
        target: PathBuf,
        /// Address to listen on. Only this machine by default
        #[arg(long, default_value = "127.0.0.1")]
        host: String,
        /// 8421 by default, or any free one if that's taken
        #[arg(long)]
        port: Option<u16>,
    },
    /// Show what changed between two scans, in class and sequence diagrams
    Diff {
        /// The target directory of the older scan, or its graph.json
        old: PathBuf,
        /// The same for the newer one
        new: PathBuf,
        /// Address to listen on. Only this machine by default
        #[arg(long, default_value = "127.0.0.1")]
        host: String,
        /// 8421 by default, or any free one if that's taken
        #[arg(long)]
        port: Option<u16>,
        /// Only print how much changed
        #[arg(long)]
        summary: bool,
    },
    /// Scan a Git repo as it is now and serve the web UI for it, which can also compare its versions
    ///
    /// It includes edits and new files that aren't committed. The page can scan again, and compare any branch, tag
    /// or commit with another one or with the code as it is now. It never writes to the repo.
    Serve {
        /// The repo, or a folder in it
        repo: PathBuf,
        /// Where to keep the graphs and saved views. Its own folder below ~/.local/share/canopy by default
        #[arg(long, value_name = "TARGET")]
        out: Option<PathBuf>,
        /// Also skip this folder or file. Remembered in project.json
        #[arg(long, value_name = "PATTERN")]
        ignore: Vec<String>,
        /// Address to listen on. Only this machine by default
        #[arg(long, default_value = "127.0.0.1")]
        host: String,
        /// 8421 by default, or any free one if that's taken
        #[arg(long)]
        port: Option<u16>,
    },
    /// Show or change the CLI that the chat box runs
    ///
    /// It runs once per message. It needs to print an answer and to work with MCP. These words are filled in:
    /// {mcp_config} is a file that gives it canopy's tools, {message} is your message (without it, the message
    /// goes to standard input) and {session} is the session_id it printed last time.
    Cli(Change),
    /// Canopy's tools for the chat's CLI, over MCP. The chat box starts this itself
    Mcp {
        target: PathBuf,
        /// File that takes the filters the CLI proposes
        #[arg(long)]
        proposals: Option<PathBuf>,
    },
    /// Show what the scanners find, to compare it
    #[command(hide = true)]
    Facts { folder: PathBuf, ignore: Vec<String> },
}

#[derive(Args)]
struct Change {
    /// Turn the chat box on
    #[arg(long)]
    on: bool,
    /// Turn it off. Canopy then runs no CLI at all
    #[arg(long, conflicts_with = "on")]
    off: bool,
    /// Go back to Claude Code
    #[arg(long)]
    default: bool,
    /// The command, in quotes
    #[arg(long, value_name = "COMMAND", allow_hyphen_values = true)]
    set: Option<String>,
    /// What to add for follow-up messages, in quotes
    #[arg(long, value_name = "ARGUMENTS", allow_hyphen_values = true)]
    resume: Option<String>,
}

fn main() -> ExitCode {
    let done = match Canopy::parse().command {
        Command::Scan { folder, out, ignore } => scan(folder.as_deref(), &out, &ignore),
        Command::Open { target, host, port } => open(&target, &host, port),
        Command::Diff { old, new, host, port, summary } => diff(&old, &new, &host, port, summary),
        Command::Serve { repo, out, ignore, host, port } => serve_repo(&repo, out.as_deref(), &ignore, &host, port),
        Command::Cli(change) => configure(change),
        Command::Mcp { target, proposals } => tools::serve(&target, proposals),
        Command::Facts { folder, ignore } => facts(&folder, &ignore),
    };
    match done {
        Ok(()) => ExitCode::SUCCESS,
        Err(why) => {
            eprintln!("canopy: {why}");
            ExitCode::FAILURE
        }
    }
}

fn scan(folder: Option<&Path>, target: &Path, ignore: &[String]) -> Result<(), String> {
    describe(&Graph::read(files::scan(folder, target, ignore)?)?);
    Ok(())
}

fn serve_repo(repo: &Path, out: Option<&Path>, ignore: &[String], host: &str, port: Option<u16>) -> Result<(), String> {
    let repo = Repository::open(repo, out, ignore)?;
    describe(&*repo.now.graph()?);
    println!("Graphs and saved views are in {}", repo.now.folder.display());
    serve(Server::repository(repo, host, port, PORT)?, host)
}

fn describe(graph: &Graph) {
    let count = |kind| graph.items.iter().filter(|item| item.kind == kind).count();
    println!(
        "{}: {} files, {} classes, {} fields, {} methods, {} functions",
        graph.project,
        graph.files.len(),
        count("class"),
        count("field"),
        count("method"),
        count("function")
    );
    let mut bad: Vec<_> = graph.files.iter().filter(|file| file.parse_errors > 0).collect();
    if !bad.is_empty() {
        println!("{} files have syntax canopy couldn't read, so parts of them may be missing:", bad.len());
        bad.sort_by_key(|file| std::cmp::Reverse(file.parse_errors));
        for file in bad.iter().take(5) {
            println!("  {}: {}", file.path, file.parse_errors);
        }
    }
}

fn facts(folder: &Path, ignore: &[String]) -> Result<(), String> {
    let folder = folder.canonicalize().map_err(|error| format!("{}: {error}", folder.display()))?;
    let name = folder.file_name().map_or("project".into(), |name| name.to_string_lossy());
    let ignore: Vec<&str> = IGNORE.iter().copied().chain(ignore.iter().map(String::as_str)).collect();
    let found = deep(|| {
        serde_json::to_string(&scan::read_folder(&folder, &name, &ignore)?).map_err(|error| error.to_string())
    })?;
    println!("{found}");
    Ok(())
}

fn split(words: &str) -> Result<Vec<String>, String> {
    shlex::split(words).ok_or_else(|| format!("a quote in {words} has no end"))
}

fn join(words: &[String]) -> String {
    shlex::try_join(words.iter().map(String::as_str)).unwrap_or_else(|_| words.join(" "))
}

fn configure(change: Change) -> Result<(), String> {
    if change.default {
        Settings::default().save()?;
    }
    let mut now = Settings::load()?;
    if let Some(command) = &change.set {
        // Another CLI doesn't know Claude Code's --resume
        (now.command, now.resume) = (split(command)?, vec![]);
        if now.command.is_empty() {
            return Err("the command is empty".to_string());
        }
    }
    if let Some(resume) = &change.resume {
        now.resume = split(resume)?;
    }
    now.on = (now.on || change.on) && !change.off;
    if change.set.is_some() || change.resume.is_some() || change.on || change.off {
        now.save()?;
    }
    println!("The chat box is {}. It runs:\n  {}", if now.on { "on" } else { "off" }, join(&now.command));
    if !now.resume.is_empty() {
        println!("and for follow-up messages adds:\n  {}", join(&now.resume));
    }
    println!("Settings: {}", settings_file().display());
    Ok(())
}

fn open(target: &Path, host: &str, port: Option<u16>) -> Result<(), String> {
    serve(Server::new(target, host, port, PORT)?, host)
}

fn diff(old: &Path, new: &Path, host: &str, port: Option<u16>, summary: bool) -> Result<(), String> {
    let two = Comparison::open(old, new)?;
    println!("{}", two.summary()?);
    if summary {
        return Ok(());
    }
    serve(Server::compare(two, host, port, PORT)?, host)
}

fn serve(server: Server, host: &str) -> Result<(), String> {
    let server = Arc::new(server);
    if !is_local(host) {
        eprintln!("canopy has no sign-in. Anyone who can reach this address can read the scanned code.");
    }
    let signals = [signal_hook::consts::SIGINT, signal_hook::consts::SIGTERM];
    let mut signals = signal_hook::iterator::Signals::new(signals).map_err(|error| error.to_string())?;
    println!("canopy is at {} (Ctrl+C stops it)", server.address());
    let serving = server.clone();
    std::thread::spawn(move || serving.run());
    signals.forever().next();
    println!();
    server.close();
    Ok(())
}
