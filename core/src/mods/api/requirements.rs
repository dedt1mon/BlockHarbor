//! Local preflight shared by catalog results, version pickers and updates.
//! Unknown dependencies stay with the actual resolver. No extra HTTP during
//! typeahead, no guesses from file names or project-wide version facets.
use super::{compatible::jar_release, endpoint, key, visual, Api, Version, META_TTL};
use crate::visual::Kind;
use std::collections::{BTreeMap, BTreeSet, HashMap};

impl Version {
    pub(in crate::mods) fn client_jar(&self) -> bool {
        // Unlisted and archived files can still be legitimate required pins.
        // Mixed projects can have a server-only file next to a client build.
        self.downloadable() && !matches!(self.environment.as_deref(), Some("server_only"))
    }

    pub(super) fn downloadable(&self) -> bool {
        !matches!(
            self.status.as_deref(),
            Some("draft" | "scheduled" | "private" | "rejected" | "removed" | "deleted")
        )
    }

    pub(super) fn consistent_requirements(&self) -> bool {
        if self.dependencies.is_empty() {
            return true;
        }
        let mut projects = BTreeMap::from([(self.project_id.as_str(), Some(self.id.as_str()))]);
        let mut versions = BTreeMap::from([(self.id.as_str(), Some(self.project_id.as_str()))]);
        for edge in self
            .dependencies
            .iter()
            .filter(|e| e.dependency_type == "required")
        {
            let project = edge.project_id.as_deref();
            let version = edge.version_id.as_deref();
            if project.is_none() && version.is_none() {
                return false;
            }
            if let Some(project) = project {
                let pin = projects.entry(project).or_default();
                if let Some(version) = version {
                    if pin.replace(version).is_some_and(|other| other != version) {
                        return false;
                    }
                }
            }
            if let Some(version) = version {
                let owner = versions.entry(version).or_default();
                if let Some(project) = project {
                    if owner.replace(project).is_some_and(|other| other != project) {
                        return false;
                    }
                }
            }
        }
        // A project-only requirement plus an incompatibility with *one*
        // specific build is satisfiable. Do not hide the other builds.
        self.dependencies
            .iter()
            .filter(|e| e.dependency_type == "incompatible")
            .all(
                |edge| match (edge.project_id.as_deref(), edge.version_id.as_deref()) {
                    (Some(project), Some(pin)) => projects.get(project) != Some(&Some(pin)),
                    (Some(project), None) => !projects.contains_key(project),
                    (None, Some(pin)) => !versions.contains_key(pin),
                    (None, None) => true,
                },
            )
    }
}

#[derive(Default)]
struct Pins(HashMap<String, Version>);

impl Pins {
    fn load(api: &Api, rows: &[Version]) -> Self {
        let pins = rows
            .iter()
            .flat_map(|v| &v.dependencies)
            .filter(|d| d.dependency_type == "required")
            .filter_map(|d| d.version_id.as_deref())
            .filter(|id| key(id).is_ok())
            .take(512)
            .collect::<BTreeSet<_>>();
        if pins.is_empty() {
            return Self::default();
        }
        let urls: Vec<_> = pins
            .into_iter()
            .map(|id| endpoint(&format!("version/{id}")))
            .collect();
        let cached = api.cache.read_many::<Version>(
            urls.iter().map(url::Url::as_str),
            META_TTL,
            256 * 1024,
            2 * 1024 * 1024,
        );
        Self(
            cached
                .into_iter()
                .filter_map(|(url, (v, fresh))| {
                    (fresh && url.rsplit('/').next() == Some(v.id.as_str()))
                        .then(|| (v.id.clone(), v))
                })
                .collect(),
        )
    }

    fn compatible(&self, root: &Version, game: &str, loader: &str) -> bool {
        root.dependencies
            .iter()
            .filter(|d| d.dependency_type == "required")
            .all(|edge| {
                let Some(v) = edge.version_id.as_ref().and_then(|id| self.0.get(id)) else {
                    return true;
                };
                let owner = edge.project_id.as_deref().unwrap_or(&v.project_id);
                // The solver also supports required shaders and resource packs.
                // A ZIP has its own loaders, independent of the mod's loader.
                jar_release(v, owner, game, loader)
                    || [Kind::Shader, Kind::Resource]
                        .into_iter()
                        .any(|kind| visual::archive(kind, game, owner, v).is_some())
            })
    }
}

impl Api {
    pub(super) fn filter_jars(
        &self,
        rows: &mut Vec<Version>,
        project: &str,
        game: &str,
        loader: &str,
    ) {
        rows.retain(|v| jar_release(v, project, game, loader));
        let pins = Pins::load(self, rows);
        if !pins.0.is_empty() {
            rows.retain(|v| pins.compatible(v, game, loader));
        }
    }

    pub(super) fn pins_fit(&self, v: &Version, game: &str, loader: &str) -> bool {
        Pins::load(self, std::slice::from_ref(v)).compatible(v, game, loader)
    }
}
