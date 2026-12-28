//! For now, this only shows what the scanners find and the graph it makes, to compare with Python's.

use canopy::scan::{deep, read_folder, IGNORE};
use std::path::Path;
use std::process::ExitCode;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [command, folder, ignore @ ..] = &args[..] else { return usage() };
    if command != "facts" && command != "graph" {
        return usage();
    }
    match deep(|| read(command, Path::new(folder), ignore)) {
        Ok(found) => print!("{found}"),
        Err(error) => {
            eprintln!("{error}");
            return ExitCode::FAILURE;
        }
    }
    ExitCode::SUCCESS
}

fn usage() -> ExitCode {
    eprintln!("usage: canopy facts|graph FOLDER [IGNORE...]");
    ExitCode::from(2)
}

fn read(command: &str, folder: &Path, ignore: &[String]) -> Result<String, String> {
    let folder = folder.canonicalize().map_err(|error| format!("{}: {error}", folder.display()))?;
    let name = folder.file_name().map_or("project".into(), |name| name.to_string_lossy());
    let ignore: Vec<&str> = IGNORE.iter().copied().chain(ignore.iter().map(String::as_str)).collect();
    let found = read_folder(&folder, &name, &ignore)?;
    if command == "graph" {
        return Ok(venation::link::link(&found)?.text());
    }
    serde_json::to_string(&found).map_err(|error| error.to_string())
}
