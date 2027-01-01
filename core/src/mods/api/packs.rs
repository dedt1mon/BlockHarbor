//! Modpack metadata shares the v2 HTTP rate limiter and response cache with
//! mods. A version ID supplied by the UI is always resolved again by Rust.
use super::{
    client_sides, endpoint, hash_ok, key, query_url, valid_game, Api, ModFile, Project, Result,
    Search, Version, BAD, META_TTL,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashSet;
use url::Url;

const KIND: &str = "modpack";
const PAGE: usize = 64;
const MAX_PAGES: usize = 32;
const NOT_PACK: &str = "Проект Modrinth не является клиентской сборкой.";
const NO_FILE: &str =
    "В выбранной версии нет подходящего файла .mrpack с проверяемой суммой SHA-512.";

use super::releases::Release;

// Separate from the install APIs. One compact, verified set of display fields
// serves every filter combination. A release id never supplies a download URL.
#[derive(Serialize, Deserialize)]
struct PackIndex {
    project: String,
    rows: Vec<Release>,
}

impl PackIndex {
    fn new(project: &str, versions: Vec<Version>) -> Result<Self> {
        if versions.len() >= PAGE * MAX_PAGES {
            return Err(super::http::LARGE.into());
        }
        let rows = versions
            .into_iter()
            .filter_map(|v| {
                let size = archive(project, &v)?.size;
                Some(Release::new(v, size))
            })
            .collect();
        Ok(Self {
            project: project.into(),
            rows,
        })
    }
}

fn filters(game: &str, loader: &str) -> Result<()> {
    if !game.is_empty() && (game.trim() != game || !valid_game(game)) {
        return Err("Проверь версию Minecraft в фильтре каталога.".into());
    }
    if !matches!(loader, "" | "forge" | "fabric" | "neoforge" | "vanilla") {
        return Err("Проверь загрузчик в фильтре каталога.".into());
    }
    Ok(())
}

fn search_url(game: &str, loader: &str, query: &str, sort: &str, offset: u32) -> Result<Url> {
    filters(game, loader)?;
    let mut facets = vec![vec![format!("project_type:{KIND}")]];
    if !game.is_empty() {
        facets.push(vec![format!("versions:{game}")]);
    }
    if !loader.is_empty() {
        facets.push(vec![format!("categories:{loader}")]);
    }
    facets.push(client_sides());
    query_url(query, sort, offset, facets)
}

fn list_url(project: &str, game: &str, loader: &str, offset: usize) -> Result<Url> {
    let mut url = endpoint(&format!("project/{}/version", key(project)?));
    {
        let mut query = url.query_pairs_mut();
        if !game.is_empty() {
            query.append_pair("game_versions", &json!([game]).to_string());
        }
        if !loader.is_empty() {
            query.append_pair("loaders", &json!([loader]).to_string());
        }
        query
            .append_pair("limit", &PAGE.to_string())
            .append_pair("offset", &offset.to_string());
    }
    Ok(url)
}

fn archive<'a>(project: &str, ver: &'a Version) -> Option<&'a ModFile> {
    if ver.project_id != project || key(&ver.id).is_err() || !ver.client_jar() {
        return None;
    }
    // Do not guess which client pack to install when the primary is ambiguous.
    let file = match ver.files.as_slice() {
        [file] => file,
        files => {
            let mut primary = files.iter().filter(|f| f.primary);
            let first = primary.next()?;
            if primary.next().is_some() {
                return None;
            }
            first
        }
    };
    if !super::compatible::matches_asset(ver, file)
        || !(1..=512 * 1024 * 1024).contains(&file.size)
        || !hash_ok(&file.sha512)
        || !crate::safe_part(&file.filename)
        || !file.filename.to_ascii_lowercase().ends_with(".mrpack")
        || file.url.len() > 8192
        || file.url.contains('\\')
        || file
            .url
            .chars()
            .any(|c| c.is_control() || c.is_whitespace())
    {
        return None;
    }
    let url = Url::parse(&file.url).ok()?;
    // Legacy CDN locations contain the version number instead of the API ID.
    let path = url
        .path()
        .strip_prefix(&format!("/data/{project}/versions/"))?;
    let (version, name) = path.split_once('/')?;
    if url.scheme() != "https"
        || url.host_str() != Some("cdn.modrinth.com")
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port().is_some()
        || url.fragment().is_some()
        || url.query().is_some()
        || version.is_empty()
        || name.contains('/')
        || !name.to_ascii_lowercase().ends_with(".mrpack")
    {
        return None;
    }
    Some(file)
}

pub(super) fn matching_release(v: &Version, project: &str, game: &str, loader: &str) -> bool {
    archive(project, v).is_some()
        && !v.game_versions.is_empty()
        && (game.is_empty() || v.game_versions.iter().any(|g| g == game))
        && v.loaders.iter().any(|l| {
            matches!(
                l.as_str(),
                "fabric" | "forge" | "neoforge" | "minecraft" | "vanilla"
            ) && (loader.is_empty() || l == loader)
        })
}

impl Api {
    pub(crate) fn cached_packs(&self) -> Result<super::Search> {
        let url = search_url("", "", "", "relevance", 0)?;
        let (mut page, fresh) = self
            .cache
            .read::<super::Search>(url.as_str(), super::SEARCH_TTL)
            .ok_or("Каталог ещё не загружен.")?;
        page.offline = !fresh;
        self.compatible(Self::clean_page(page, KIND), KIND, "", "", false)
    }

    pub(crate) fn search_packs(
        &self,
        game: &str,
        loader: &str,
        query: &str,
        sort: &str,
        offset: u32,
    ) -> Result<Search> {
        self.compatible(
            self.page(search_url(game, loader, query, sort, offset)?, KIND)?,
            KIND,
            game,
            loader,
            false,
        )
    }

    pub(super) fn matching_pack(
        &self,
        id: &str,
        game: &str,
        loader: &str,
        offline: bool,
    ) -> Option<bool> {
        let (info, fresh) = self
            .cache
            .read::<PackIndex>(&format!("display-packs-v2/{id}"), META_TTL)?;
        if (!fresh && !offline) || info.project != id || info.rows.len() >= PAGE * MAX_PAGES {
            return None;
        }
        Some(
            Release::filter(info.rows, KIND, game, loader)
                .iter()
                .any(|v| v.kind != "alpha"),
        )
    }

    pub(super) fn exact_pack(&self, id: &str, game: &str, loader: &str) -> Result<bool> {
        Ok(self
            .indexed_versions(id, game, loader)?
            .0
            .iter()
            .any(|v| v.kind != "alpha"))
    }
    fn client_pack(&self, id: &str) -> Result<bool> {
        let url = endpoint(&format!("project/{}", key(id)?));
        let (p, stale) = self.get::<Project>(url, META_TTL)?;
        if p.id != id || p.project_type != KIND || p.client_side == "unsupported" {
            return Err(NOT_PACK.into());
        }
        Ok(stale)
    }

    pub(crate) fn pack_choices(
        mut self,
        project: &str,
        game: &str,
        loader: &str,
        preview: bool,
    ) -> Result<Value> {
        filters(game, loader)?;
        key(project)?;
        self.cache_only = preview;
        self.http.check()?;
        let result = self.indexed_versions(project, game, loader);
        self.http.check()?;
        let (versions, offline) = match result {
            Ok(pair) => pair,
            Err(error) if preview && error == super::MISS => {
                (super::releases::snapshot(KIND, project, game, loader), true)
            }
            Err(error) => return Err(error),
        };
        let mut reply = json!({ "offline": offline });
        reply["versions"] = Value::Array(versions.into_iter().map(Release::pack_label).collect());
        if preview {
            reply["preview"] = json!(offline);
        }
        Ok(reply)
    }

    fn indexed_versions(
        &self,
        project: &str,
        game: &str,
        loader: &str,
    ) -> Result<(Vec<Release>, bool)> {
        let address = format!("display-packs-v2/{project}");
        let previous = self
            .cache
            .read::<PackIndex>(&address, META_TTL)
            .filter(|(index, _)| index.project == project && index.rows.len() < PAGE * MAX_PAGES);
        let previous = match previous {
            Some((index, fresh)) if fresh || self.cache_only => {
                let stale = match self.client_pack(project) {
                    // The project's shorter row may have been evicted first.
                    // A previously verified display list is still useful.
                    Err(err) if self.cache_only && err == super::MISS => true,
                    other => other?,
                };
                return Ok((
                    Release::filter(index.rows, KIND, game, loader),
                    stale || !fresh,
                ));
            }
            // Profiles upgraded from R8 can already have a complete set of pages.
            None if self.cache_only => {
                self.client_pack(project)?;
                return self.pack_versions(project, game, loader);
            }
            other => other,
        };
        // Most packs fit in a single bounded v2 response. Keep the 12 MiB
        // wire and decompressed limits and the paged path for larger packs.
        let result = self.with_project(
            || self.client_pack(project),
            || {
                let url = endpoint(&format!("project/{project}/version"));
                match self.http.json::<Vec<Version>>(&url, None) {
                    Ok(rows) => PackIndex::new(project, rows).map(|index| (index, false)),
                    Err(err) if err.temporary() => previous
                        .map(|(index, _)| (index, true))
                        .ok_or_else(|| err.message()),
                    Err(err) => Err(err.message()),
                }
            },
        );
        match result {
            Err(err) if err == super::http::LARGE => self.pack_versions(project, game, loader),
            Err(err) => Err(err),
            Ok((index, stale)) => {
                self.http.check()?;
                if !stale {
                    self.cache.store(&address, &index);
                }
                Ok((Release::filter(index.rows, KIND, game, loader), stale))
            }
        }
    }

    fn pack_versions(
        &self,
        project: &str,
        game: &str,
        loader: &str,
    ) -> Result<(Vec<Release>, bool)> {
        filters(game, loader)?;
        let mut stale = false;
        let mut releases = Vec::new();
        let mut seen = HashSet::new();
        // Hundreds of versions with hundreds of dependencies each can exceed
        // our response size cap. Fetch bounded pages and keep only UI fields.
        for page in 0..MAX_PAGES {
            let url = list_url(project, game, loader, page * PAGE)?;
            let (rows, offline) = if page == 0 {
                self.first_versions(url, || self.client_pack(project))?
            } else {
                self.get::<Vec<Version>>(url, META_TTL)?
            };
            stale |= offline;
            let count = rows.len();
            if count > PAGE {
                return Err(BAD.into());
            }
            for v in rows {
                if !matching_release(&v, project, game, loader)
                    || !matches!(v.version_type.as_str(), "release" | "beta" | "alpha")
                {
                    continue;
                }
                let Some(size) = archive(project, &v).map(|file| file.size) else {
                    continue;
                };
                if !seen.insert(v.id.clone()) {
                    continue;
                }
                releases.push(Release::new(v, size));
            }
            if count < PAGE {
                releases.sort_by(|a, b| b.date.cmp(&a.date));
                return Ok((releases, stale));
            }
        }
        Err("Слишком много версий сборки. Укажи версию Minecraft и загрузчик.".into())
    }

    pub(crate) fn pack_file(&self, project: &str, version: &str) -> Result<ModFile> {
        key(version)?;
        if version.starts_with("BHghV") {
            return super::authors::pack_file(project, version);
        }
        self.client_pack(project)?;
        let ver = self.version(version)?;
        let file = archive(project, &ver).ok_or(NO_FILE)?;
        Ok(file.clone())
    }
}

#[cfg(test)]
mod tests;
