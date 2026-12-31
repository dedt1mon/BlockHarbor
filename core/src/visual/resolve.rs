//! Compute a complete, read-only Modrinth plan before staging any ZIP.
//! ZIPs retain their destination throughout resolution. JAR requirements
//! go through the separate loader-aware mod solver.
mod graph;
#[cfg(test)]
mod tests;

use super::Kind;
use crate::mods::api::{Api, ModFile, Version};
use crate::Result;
use std::collections::BTreeMap;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Destination {
    Visual(Kind),
    Data,
}

impl From<Kind> for Destination {
    fn from(kind: Kind) -> Self {
        Self::Visual(kind)
    }
}

#[derive(Clone, Debug)]
pub(crate) struct Installed {
    pub dest: Destination,
    pub file: String,
    pub sha512: String,
    pub enabled: bool,
    pub origin: Option<Version>,
}

#[derive(Debug, Clone)]
pub(crate) struct Pick {
    pub dest: Destination,
    pub version: Version,
    pub file: ModFile,
    pub reason: String,
    pub replace: Option<String>,
}

#[derive(Default, Debug)]
pub(super) struct Plan {
    pub picks: Vec<Pick>,
    pub mods: BTreeMap<String, String>,
    pub selected: Vec<Version>,
    pub optional: Vec<String>,
    pub warnings: Vec<String>,
    pub description: String,
}

pub(super) fn plan(
    api: &Api,
    kind: Destination,
    game: &str,
    project: &str,
    version: &str,
    installed: &[Installed],
) -> Result<Plan> {
    graph::solve(api, kind, game, project, version, installed)
}
