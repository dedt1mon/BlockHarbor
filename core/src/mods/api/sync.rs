//! Host lookup with consent plus offline project-side hints for locally known JARs.
use super::{endpoint, key, Api, Result, BAD, META_TTL};
use bh_sync::Side;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeSet, HashMap};

#[derive(Serialize, Deserialize)]
struct ProjectSide {
    id: String,
    project_type: String,
    #[serde(default)]
    client_side: String,
    #[serde(default)]
    server_side: String,
}

fn classify(client: &str, server: &str) -> Side {
    // Supporting both sides does not imply the mod is required for joining.
    match (client, server) {
        ("required" | "optional", "unsupported") => Side::Client,
        ("unsupported", "required" | "optional") => Side::Server,
        ("required", "required") => Side::Both,
        _ => Side::Unknown,
    }
}

/// Read project metadata saved during installation. Never make a request to
/// Modrinth to inspect the guest's mods or upload the guest's inventory.
pub(in crate::mods) struct LocalSides(super::cache::Cache);

impl LocalSides {
    pub(in crate::mods) fn open(data: &std::path::Path) -> Option<Self> {
        super::cache::Cache::snapshot(data).ok().map(Self)
    }

    pub(in crate::mods) fn side(&self, id: &str) -> Option<Side> {
        let url = endpoint(&format!("project/{}", key(id).ok()?));
        let (row, _) = self.0.read::<ProjectSide>(url.as_str(), META_TTL)?;
        if row.id != id || row.project_type != "mod" {
            return None;
        }
        Some(classify(&row.client_side, &row.server_side))
    }
}

impl Api {
    pub(in crate::mods) fn sync_sides(
        &self,
        projects: BTreeSet<&str>,
    ) -> Result<HashMap<String, Side>> {
        let mut sides = HashMap::new();
        let projects = projects.into_iter().map(key).collect::<Result<Vec<_>>>()?;
        for batch in projects.chunks(50) {
            let mut url = endpoint("projects");
            url.query_pairs_mut()
                .append_pair("ids", &serde_json::to_string(batch).map_err(|_| BAD)?);
            let (rows, _) = self.get::<Vec<ProjectSide>>(url, META_TTL)?;
            for row in rows {
                if row.project_type != "mod" || batch.binary_search(&row.id.as_str()).is_err() {
                    continue;
                }
                sides.insert(row.id, classify(&row.client_side, &row.server_side));
            }
        }
        Ok(sides)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn r42_cached_side_does_not_create_a_catalog_or_trust_a_different_project() {
        let tmp = tempfile::tempdir().unwrap();
        let read = || LocalSides::open(tmp.path()).unwrap().side("camera42");
        assert_eq!(read(), None);
        assert!(!tmp.path().join("modrinth.sqlite3").exists());
        let cache = super::super::cache::Cache::open(tmp.path()).unwrap();
        let put = |id: &str, kind: &str, side: &str| {
            cache.store(
                endpoint("project/camera42").as_str(),
                &super::super::Project {
                    id: id.into(),
                    project_type: kind.into(),
                    client_side: "required".into(),
                    server_side: side.into(),
                    ..Default::default()
                },
            );
        };
        put("camera42", "mod", "unsupported");
        assert_eq!(read(), Some(Side::Client));
        put("unknown", "mod", "unsupported");
        assert_eq!(read(), None);
        put("camera42", "shader", "unsupported");
        assert_eq!(read(), None);
        put("camera42", "mod", "");
        assert_eq!(read(), Some(Side::Unknown));
    }
    #[test]
    fn distinguishes_side_support_from_a_requirement() {
        assert_eq!(classify("optional", "unsupported"), Side::Client);
        assert_eq!(classify("unsupported", "required"), Side::Server);
        assert_eq!(classify("required", "required"), Side::Both);
        assert_eq!(classify("optional", "optional"), Side::Unknown);
        assert_eq!(classify("unknown", "unsupported"), Side::Unknown);
        assert_eq!(classify("unsupported", "unsupported"), Side::Unknown);
    }
}
