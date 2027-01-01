//! Modrinth v2 usually indexes data packs as mods, including server-only
//! projects. The controlling facet is "datapack", never the mod loader.
use super::{
    covers, endpoint, key, query_url, valid_game, visual, Api, Cache, ModFile, Search, Version,
    BAD, META_TTL,
};
use crate::Result;
use serde_json::{json, Value};
use std::path::Path;
use url::Url;

pub(crate) const MISSING: &str =
    "Нет подходящего ZIP для этой версии Minecraft. Альфа-версии можно выбрать вручную.";

fn search_url(game: &str, query: &str, sort: &str, category: &str, offset: u32) -> Result<Url> {
    if !valid_game(game) {
        return Err(BAD.into());
    }
    let mut filters = vec![
        vec!["categories:datapack".into()],
        vec![format!("versions:{game}")],
    ];
    if !category.is_empty() {
        filters.push(vec![format!("categories:{}", key(category)?)]);
    }
    query_url(query, sort, offset, filters)
}

pub(super) fn list_url(game: &str, project: &str) -> Result<Url> {
    if !valid_game(game) {
        return Err(BAD.into());
    }
    let mut url = endpoint(&format!("project/{}/version", key(project)?));
    url.query_pairs_mut()
        .append_pair("game_versions", &json!([game]).to_string())
        .append_pair("loaders", r#"["datapack"]"#);
    Ok(url)
}

pub(crate) fn archive<'a>(version: &'a Version, project: &str, game: &str) -> Option<&'a ModFile> {
    if version.project_id != project
        || key(&version.id).is_err()
        || !version.downloadable()
        || visual::channel(version) == u8::MAX
        || !version.game_versions.iter().any(|g| g == game)
        || !version.loaders.iter().any(|l| l == "datapack")
    {
        return None;
    }
    // An ambiguous selection must never silently install a mod JAR.
    let mut candidates = version.files.iter().filter(|file| {
        file.url.starts_with("https://cdn.modrinth.com/data/")
            && visual::cdn(file, Some(version)).is_some()
    });
    let first = candidates.next()?;
    if candidates.next().is_none() {
        return Some(first);
    }
    let mut primary = version.files.iter().filter(|file| file.primary);
    let one = primary.next()?;
    if primary.next().is_some() || !one.url.starts_with("https://cdn.modrinth.com/data/") {
        return None;
    }
    visual::cdn(one, Some(version))?;
    Some(one)
}

impl Api {
    pub(crate) fn data_search(
        &self,
        game: &str,
        query: &str,
        sort: &str,
        category: &str,
        offset: u32,
    ) -> Result<Search> {
        let url = search_url(game, query, sort, category, offset)?;
        let (mut page, stale) = self.search_response(url)?;
        page.offline = stale;
        page.hits.retain(|hit| {
            matches!(hit.project_type.as_str(), "mod" | "datapack") && key(&hit.id).is_ok()
        });
        page.hits.truncate(20);
        for hit in &mut page.hits {
            hit.icon_asset = hit
                .icon_asset
                .take()
                .and_then(|url| covers::asset(&hit.id, &url).map(str::to_owned));
        }
        self.compatible(page, "datapack", game, "", false)
    }
    pub(super) fn data_versions(&self, game: &str, project: &str) -> Result<(Vec<Version>, bool)> {
        let (mut rows, stale) = self.get::<Vec<Version>>(list_url(game, project)?, META_TTL)?;
        rows.retain(|v| archive(v, project, game).is_some());
        rows.sort_by(|a, b| {
            visual::channel(a)
                .cmp(&visual::channel(b))
                .then_with(|| b.date_published.cmp(&a.date_published))
                .then_with(|| a.id.cmp(&b.id))
        });
        Ok((rows, stale))
    }
    pub(crate) fn data_choices(&self, game: &str, project: &str) -> Result<Value> {
        let (rows, offline) = self.data_versions(game, project)?;
        let choices = rows.into_iter().filter_map(|v| {
            let file = archive(&v, project, game)?;
            Some(json!({"id":v.id, "name":v.name, "number":v.version_number, "kind":v.version_type,
                "size":file.size, "sha512":file.sha512}))
        }).collect::<Vec<_>>();
        Ok(json!({"versions":choices,"offline":offline}))
    }
    pub(crate) fn data_file(
        &self,
        game: &str,
        project: &str,
        version: &str,
    ) -> Result<(Version, ModFile)> {
        if !version.is_empty() {
            key(version)?;
        }
        let (rows, _) = self.data_versions(game, project)?;
        let row = rows
            .into_iter()
            .find(|row| {
                if version.is_empty() {
                    row.version_type != "alpha"
                } else {
                    row.id == version
                }
            })
            .ok_or(MISSING)?;
        let file = archive(&row, project, game).ok_or(MISSING)?.clone();
        Ok((row, file))
    }
    pub(crate) fn cached_data(&self, hash: &str) -> Option<Version> {
        let (row, _) = self
            .cache
            .read::<Version>(&format!("datapack-version/{hash}"), META_TTL)?;
        row.files.iter().any(|f| f.sha512 == hash).then_some(row)
    }
    pub(crate) fn remember_data(&self, file: &ModFile, release: &Version) {
        self.cache
            .store(&format!("datapack-version/{}", file.sha512), release);
        self.cache.store(
            &format!("datapack/{}", file.sha512),
            &(&release.project_id, &release.id),
        );
    }
}

// Read only previously verified local associations. Never send a world name,
// a path, or a list of the user's ZIP hashes to a catalog server.
pub(crate) struct Origins(Cache);
impl Origins {
    pub(crate) fn open(data: &Path) -> Option<Self> {
        Cache::open(data).ok().map(Self)
    }
    pub(crate) fn get(&self, hash: &str) -> Option<(String, String)> {
        let ((project, version), _) = self
            .0
            .read::<(String, String)>(&format!("datapack/{hash}"), META_TTL)?;
        key(&project).ok()?;
        key(&version).ok()?;
        Some((project, version))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::NetworkMode;
    use std::sync::{atomic::AtomicBool, Arc};
    use tempfile::{tempdir, TempDir};
    const GAME: &str = "1.21.1";
    const PROJECT: &str = "Harbor";
    fn offline() -> (TempDir, Api) {
        let dir = tempdir().unwrap();
        let mut api = Api::new(
            dir.path(),
            NetworkMode::Auto,
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap();
        api.http.offline = true;
        (dir, api)
    }
    fn release(id: &str, channel: &str) -> Version {
        serde_json::from_value(json!({
            "project_id":PROJECT,"id":id,"version_type":channel,
            "game_versions":[GAME],"loaders":["datapack"],"date_published":"2026-03-19",
            "name":"Test","version_number":"v1", "files":[{
                "filename":"Harbor.zip","primary":true,"hashes":{"sha512":"a".repeat(128)},"size":128,
                "url":format!("https://cdn.modrinth.com/data/{PROJECT}/versions/{id}/Harbor.zip")
            }]
        })).unwrap()
    }
    #[test]
    fn search_keeps_server_data_packs_but_hides_unrelated_projects_and_urls() {
        let (_dir, api) = offline();
        let url = search_url(GAME, "", "relevance", "worldgen", 0).unwrap();
        let facets = url.query_pairs().find(|(k, _)| k == "facets").unwrap().1;
        assert_eq!(
            facets,
            r#"[["categories:datapack"],["versions:1.21.1"],["categories:worldgen"]]"#
        );
        let hit = |kind: &str, url: &str| json!({"project_id":PROJECT,"project_type":kind,"versions":[GAME],"categories":["datapack"],"title":"Test","description":"Land","author":"Test","downloads":12,"client_side":"unsupported","icon_url":url});
        let data = json!({"hits":[hit("mod","https://cdn.modrinth.com/data/Harbor/icon.png"),hit("datapack","https://example.com/image.jpg"),hit("shader","")],"total_hits":3});
        api.cache.store(url.as_str(), &data);
        api.cache.store(
            list_url(GAME, PROJECT).unwrap().as_str(),
            &vec![release("Stable", "release")],
        );
        let found = api
            .data_search(GAME, "", "relevance", "worldgen", 0)
            .unwrap();
        assert_eq!(found.hits.len(), 2);
        assert_eq!(found.hits[0].icon_asset.as_deref(), Some("icon.png"));
        assert!(found.hits[1].icon_asset.is_none());
        assert!(search_url(GAME, "", "relevance", "invalid:foo", 0).is_err());
    }
    #[test]
    fn ids_loader_file_hash_and_game_are_rechecked_before_install() {
        let (dir, api) = offline();
        let url = list_url(GAME, PROJECT).unwrap();
        assert!(url
            .query_pairs()
            .any(|(k, v)| k == "loaders" && v == r#"["datapack"]"#));
        let base = release("Stable", "release");
        api.cache.store(
            url.as_str(),
            &vec![
                release("Alpha", "alpha"),
                release("Beta", "beta"),
                base.clone(),
            ],
        );
        let choices = api.data_choices(GAME, PROJECT).unwrap();
        assert_eq!(choices["versions"][0]["id"], "Stable");
        assert_eq!(choices["versions"][0]["sha512"], base.files[0].sha512);
        assert_eq!(choices["versions"][0]["size"], base.files[0].size);
        assert!(!choices.to_string().contains("https:"));
        let (row, file) = api.data_file(GAME, PROJECT, "").unwrap();
        assert_eq!(row.id, "Stable");
        api.remember_data(&file, &row);
        assert_eq!(
            Origins::open(dir.path()).unwrap().get(&file.sha512),
            Some((PROJECT.into(), "Stable".into()))
        );
        assert!(api.data_file(GAME, PROJECT, "Missing").is_err());
        assert!(api.data_file(GAME, "../x", "").is_err());
        api.cache
            .store(url.as_str(), &vec![release("Alpha", "alpha")]);
        assert!(api.data_file(GAME, PROJECT, "").is_err());
        assert!(api.data_file(GAME, PROJECT, "Alpha").is_ok());
        let mut bad = vec![base.clone(); 7];
        bad[0].game_versions.clear();
        bad[1].loaders = vec!["forge".into()];
        bad[2].files[0].sha512 = "aa".into();
        bad[3].files[0].url = "https://invalid.example/Harbor.zip".into();
        bad[4].project_id = "Wrong".into();
        bad[5].files[0].filename = "Harbor.jar".into();
        bad[6].files.push(base.files[0].clone());
        api.cache.store(url.as_str(), &bad);
        assert_eq!(
            api.data_choices(GAME, PROJECT).unwrap()["versions"],
            json!([])
        );
        assert!(api.data_file(GAME, PROJECT, "Stable").is_err());
    }
}
