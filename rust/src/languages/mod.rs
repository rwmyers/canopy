//! One file per language. Nothing else in canopy looks at the language.

mod cpp;
mod python;
mod rust;

use crate::scan::ProjectFiles;
use venation::facts::{File, Language, Relation};

pub trait Scanner {
    fn extensions(&self) -> &'static [&'static str];

    /// What `venation` needs to know about the language.
    fn language(&self) -> Language;

    /// The facts in one file. `path` and `language` are filled in afterwards.
    fn read(&mut self, path: &str, source: &[u8]) -> File;

    /// Fills in what's only known once every file has been read. The files are this language's, in that order.
    fn finish(&mut self, _: &mut [&mut File]) {}
}

/// Every language, by name.
pub fn load(project: &ProjectFiles) -> Vec<Box<dyn Scanner>> {
    vec![Box::new(cpp::Cpp::new()), Box::new(python::Python::new(project)), Box::new(rust::Rust::new(project))]
}

/// Library methods whose result has a known relation to what they're called on.
fn library(same: &[&str], element: &[&str]) -> std::collections::HashMap<String, Relation> {
    let entries = |names: &[&str], relation| names.iter().map(|name| (name.to_string(), relation)).collect::<Vec<_>>();
    entries(same, Relation::Same).into_iter().chain(entries(element, Relation::Element)).collect()
}
