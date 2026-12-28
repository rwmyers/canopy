//! `canopy diff`: two scans, and what changed from one to the other. Venation finds the differences.

use crate::files::Target;
use serde_json::{json, Value};
use std::path::Path;
use std::sync::Arc;

pub struct Comparison {
    pub old: Arc<Target>,
    pub new: Arc<Target>,
}

impl Comparison {
    /// Each one is a target directory or a graph file.
    pub fn open(old: &Path, new: &Path) -> Result<Comparison, String> {
        Ok(Comparison { old: Arc::new(Target::open_either(old)?), new: Arc::new(Target::open_either(new)?) })
    }

    /// Both graphs as one, as venation's `DIFF.md` has it. `renames` pairs old ids with new ones.
    pub fn graph(&self, renames: &[(String, String)]) -> Result<String, String> {
        let (old, new) = (self.old.graph()?, self.new.graph()?);
        venation::diff::diff(old.text.as_bytes(), new.text.as_bytes(), renames)
    }

    /// How much changed, in one line.
    pub fn summary(&self) -> Result<String, String> {
        let found: Items = serde_json::from_str(&self.graph(&[])?).map_err(|error| error.to_string())?;
        let count = |change: &str| found.items.iter().filter(|item| item["change"] == change).count();
        let parts = [
            (count("added"), "added"),
            (count("removed"), "removed"),
            (count("changed"), "changed"),
            (count("targets"), "with calls that go elsewhere"),
            (count("doc"), "with only another comment"),
        ];
        let parts: Vec<_> = parts.iter().filter(|(count, _)| *count > 0).map(|(count, what)| format!("{count} {what}")).collect();
        let what = if parts.is_empty() { "nothing changed".to_string() } else { parts.join(", ") };
        // Two checkouts of one project often have other folder names
        let before = &self.old.graph()?.project;
        let names = if *before == found.project { found.project } else { format!("{before} to {}", found.project) };
        Ok(format!("{names}: {what}"))
    }
}

/// The part of the answer that the summary needs. Steps can be nested deeply, so they're skipped.
#[derive(serde::Deserialize)]
struct Items {
    project: String,
    items: Vec<Value>,
}

impl Target {
    /// Where a scan is and what it's of, for people.
    pub fn place(&self) -> Value {
        json!({"target": self.folder, "code": self.code})
    }
}
