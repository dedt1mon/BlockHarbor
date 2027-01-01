//! Public Modrinth v2 plus the signed, embedded publisher catalog.
//! No UI-provided URLs or auth headers. Catalog entries stay separate from the launcher's account store.
pub(crate) mod authors;
mod cache;
pub(super) mod compatible;
mod covers;
pub(crate) mod descriptions;
pub(crate) mod datapacks;
#[cfg(test)]
pub(crate) mod fixture;
mod http;
mod packs;
pub(crate) mod preview;
mod range;
mod releases;
mod requirements;
mod sync;
pub(in crate::mods) use sync::LocalSides;
#[cfg(test)]
mod tests;
mod updates;
pub(in crate::mods) use updates::run_batch;
pub(crate) mod visual;

use crate::{disk, ensure_real, NetworkMode, Result};
use cache::Cache;
use http::{Http, Problem};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha512};
use std::collections::{BTreeSet, HashMap};
use std::io::Write;
use std::path::Path;
use std::sync::{atomic::AtomicBool, Arc};
use std::time::{Duration, Instant};
use url::Url;

const SEARCH_TTL: u64 = 300;
const META_TTL: u64 = 3600;
const BAD: &str = "Modrinth вернул некорректные данные. Повтори попытку позже.";
const MISS: &str = "Каталог ещё не загружен.";
const MAX_FILE: u64 = 256 * 1024 * 1024;
const MAX_JSON: usize = 12 * 1024 * 1024;
const FILE_ERROR: &str = "Размер или SHA-512 мода не совпадает с данными Modrinth.";
const MAX_FALLBACK: usize = 64;
const LOCAL_LOOKUP_BUDGET: Duration = Duration::from_secs(3);
const FALLBACK_LIMIT:&str="Сеть не разрешает пакетные запросы Modrinth. Проверить за один раз можно до 64 файлов по отдельности. Проверь настройки сети и повтори попытку.";

fn fallback_deadline(count: usize) -> Result<Instant> {
    if count > MAX_FALLBACK {
        return Err(FALLBACK_LIMIT.into());
    }
    Ok(Instant::now() + Duration::from_secs(90))
}

#[derive(Default, Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Search {
    pub hits: Vec<Hit>,
    #[serde(alias = "total_hits")]
    pub total: u32,
    #[serde(default)]
    pub offline: bool,
}
#[derive(Default, Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Hit {
    #[serde(alias = "project_id")]
    pub id: String,
    pub title: String,
    pub description: String,
    pub author: String,
    pub downloads: u64,
    #[serde(default, alias = "icon_url", skip_serializing_if = "Option::is_none")]
    pub icon_asset: Option<String>,
    #[serde(alias = "client_side", default)]
    pub client_side: String,
    #[serde(alias = "project_type", default)]
    pub project_type: String,
    // Provider declarations are used only during native filtering. Older
    // SQLite responses lack these fields and require a local recheck.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub versions: Option<Vec<String>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub categories: Option<Vec<String>>,
    #[serde(
        default,
        alias = "latest_version",
        skip_serializing_if = "Option::is_none"
    )]
    pub latest_version: Option<String>,
}
#[derive(Default, Debug, Clone, Serialize, Deserialize)]
pub(crate) struct Project {
    pub id: String,
    pub title: String,
    pub description: String,
    pub client_side: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub server_side: String,
    pub project_type: String,
}
#[derive(Default, Debug, Clone, Serialize, Deserialize)]
pub(crate) struct Version {
    pub id: String,
    pub project_id: String,
    pub name: String,
    pub version_number: String,
    pub version_type: String,
    // Some v2 responses and all legacy inventory rows omit these fields.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub environment: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub status: Option<String>,
    pub date_published: String,
    pub game_versions: Vec<String>,
    pub loaders: Vec<String>,
    #[serde(default)]
    pub dependencies: Vec<Dependency>,
    pub files: Vec<ModFile>,
}
#[derive(Default, Debug, Clone, Serialize, Deserialize)]
pub(crate) struct Dependency {
    pub project_id: Option<String>,
    pub version_id: Option<String>,
    pub dependency_type: String,
}
#[derive(Default, Debug, Clone, Serialize, Deserialize)]
pub(crate) struct ModFile {
    pub url: String,
    pub filename: String,
    #[serde(default, alias = "hashes", deserialize_with = "file_hash")]
    pub sha512: String,
    pub size: u64,
    pub primary: bool,
}
// The API sends a nested hashes object, while the compact cache only contains
// SHA-512. There is deliberately no fallback to weaker hashes.
fn file_hash<'de, D: serde::Deserializer<'de>>(d: D) -> std::result::Result<String, D::Error> {
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum Wire {
        Api { sha512: Option<String> },
        Cached(String),
    }
    // Keep a missing digest invalid without discarding the entire list of
    // otherwise usable releases in the same response.
    Ok(match Option::<Wire>::deserialize(d)? {
        Some(Wire::Api { sha512: Some(s) } | Wire::Cached(s)) => s.to_ascii_lowercase(),
        _ => String::new(),
    })
}

fn key(id: &str) -> Result<&str> {
    if id.is_empty()
        || id.len() > 96
        || !id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
    {
        return Err("Некорректный идентификатор Modrinth.".into());
    }
    Ok(id)
}
fn valid_game(game: &str) -> bool {
    !game.is_empty()
        && game.len() <= 150
        && game
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._+ -".contains(&c))
}

fn target(game: &str, loader: &str) -> Result<()> {
    if !matches!(loader, "fabric" | "forge" | "neoforge") || !valid_game(game) {
        return Err("Выбери сборку с поддерживаемым загрузчиком модов.".into());
    }
    Ok(())
}
fn endpoint(path: &str) -> Url {
    Url::parse(&format!("https://api.modrinth.com/v2/{path}")).expect("validated API path")
}
fn versions_url(project: &str, game: &str, loaders: &[&str]) -> Result<Url> {
    for loader in loaders {
        target(game, loader)?
    }
    let mut url = endpoint(&format!("project/{}/version", key(project)?));
    url.query_pairs_mut()
        .append_pair("game_versions", &json!([game]).to_string())
        .append_pair("loaders", &json!(loaders).to_string());
    Ok(url)
}
fn hash_ok(hash: &str) -> bool {
    hash.len() == 128 && hash.bytes().all(|c| c.is_ascii_hexdigit())
}

fn search_url(
    game: &str,
    loader: &str,
    query: &str,
    sort: &str,
    category: &str,
    offset: u32,
) -> Result<Url> {
    target(game, loader)?;
    let mut facets = vec![
        vec!["project_type:mod".to_owned()],
        vec![format!("versions:{game}")],
        vec![format!("categories:{loader}")],
        client_sides(),
    ];
    if !category.is_empty() {
        facets.push(vec![format!("categories:{}", key(category)?)]);
    }
    query_url(query, sort, offset, facets)
}

fn client_sides() -> Vec<String> {
    ["optional", "required", "unknown"]
        .map(|side| format!("client_side:{side}"))
        .into()
}

fn query_url(query: &str, sort: &str, offset: u32, facets: Vec<Vec<String>>) -> Result<Url> {
    if query.chars().count() > 160
        || query.chars().any(char::is_control)
        || offset > 100_000
        || !matches!(sort, "relevance" | "downloads" | "newest" | "updated")
    {
        return Err("Проверь строку поиска и сортировку.".into());
    }
    let mut url = endpoint("search");
    url.query_pairs_mut()
        .append_pair("query", query.trim())
        .append_pair("facets", &json!(facets).to_string())
        .append_pair("index", sort)
        .append_pair("offset", &offset.to_string())
        .append_pair("limit", "20");
    Ok(url)
}

pub(crate) struct Api {
    history: crate::transfer::history::History,
    prefer_authors: bool,
    cache_only: bool,
    http: Http,
    cache: Cache,
}
impl Api {
    pub(crate) fn new(data: &Path, mode: NetworkMode, stop: Arc<AtomicBool>) -> Result<Self> {
        Ok(Self {
            history: Default::default(),
            prefer_authors: false,
            cache_only: false,
            http: Http::new(mode, stop)?,
            cache: Cache::open(data)?,
        })
    }

    pub(crate) fn snapshot(data: &Path, stop: Arc<AtomicBool>) -> Result<Self> {
        Ok(Self {
            history: Default::default(),
            prefer_authors: false,
            cache_only: true,
            http: Http::new(NetworkMode::System, stop)?,
            cache: Cache::snapshot(data)?,
        })
    }

    /// Restrict short network budgets to the public catalog. Install planning,
    /// downloads, dependency resolution and updates retain normal retry limits.
    pub(crate) fn browse(mut self) -> Self {
        self.http.browsing = true;
        self
    }

    pub(crate) fn with_history(mut self, history: &crate::transfer::history::History) -> Self {
        self.history = history.clone();
        self
    }
    fn get<T: DeserializeOwned + Serialize>(&self, url: Url, ttl: u64) -> Result<(T, bool)> {
        self.http.check()?;
        let old = self.cache.read::<T>(url.as_str(), ttl);
        if let Some((value, true)) = old {
            return Ok((value, false));
        }
        if self.cache_only {
            return old.map(|(v, _)| (v, true)).ok_or_else(|| MISS.into());
        }
        match self.http.json::<T>(&url, None) {
            Ok(value) => {
                self.cache.store(url.as_str(), &value);
                Ok((value, false))
            }
            Err(err) if err.temporary() => {
                self.http.check()?;
                old.map(|(v, _)| (v, true)).ok_or_else(|| err.message())
            }
            Err(err) => Err(err.message()),
        }
    }

    /// The project and its first release page are independent public reads.
    /// Always validate both before exposing data. With a fresh cache, skip
    /// the helper thread and deserialize the page only once.
    fn first_versions(
        &self,
        url: Url,
        project: impl FnOnce() -> Result<bool> + Send,
    ) -> Result<(Vec<Version>, bool)> {
        self.http.check()?;
        if let Some((rows, fresh)) = self.cache.read::<Vec<Version>>(url.as_str(), META_TTL) {
            if fresh || self.cache_only {
                return Ok((rows, project()? || !fresh));
            }
        } else if self.cache_only {
            // A local preview never needs a worker or a second SQL lookup.
            return Err(MISS.into());
        }
        self.with_project(project, || self.get::<Vec<Version>>(url, META_TTL))
    }

    fn with_project<T>(
        &self,
        project: impl FnOnce() -> Result<bool> + Send,
        fetch: impl FnOnce() -> Result<(T, bool)>,
    ) -> Result<(T, bool)> {
        std::thread::scope(|scope| {
            let check = std::thread::Builder::new()
                .name("bh-project".into())
                .spawn_scoped(scope, project)
                .map_err(disk)?;
            let result = fetch();
            let stale = check.join().map_err(|_| BAD)??;
            let (rows, offline) = result?;
            Ok((rows, offline || stale))
        })
    }

    pub(super) fn search(
        &self,
        game: &str,
        loader: &str,
        query: &str,
        sort: &str,
        category: &str,
        offset: u32,
    ) -> Result<Search> {
        let url = search_url(game, loader, query, sort, category, offset)?;
        self.compatible(self.page(url, "mod")?, "mod", game, loader, false)
    }

    /// A preview has the same compatibility and source filters as the
    /// live query. Consume this API handle so it can never be reused for
    /// planning, verification, or file downloads.
    pub(crate) fn addon_catalog(
        mut self,
        filter: authors::Query<'_>,
        retained: Option<&[(String, String)]>,
    ) -> Result<serde_json::Value> {
        use crate::visual::Kind;
        let local = retained.is_some();
        self.cache_only = local;
        let authors::Query {
            kind,
            game,
            loader,
            query,
            sort,
            category,
            offset,
            ..
        } = filter;
        let loader = loader.unwrap_or("");
        // Distinguish a built-in preview from stale disk data. The renderer
        // can navigate to the next exact preview while the live page loads.
        let preview_used = std::cell::Cell::new(false);
        let fallback = |error: String| {
            // Invalid filters, cancellations and errors other than a cache
            // miss must never be replaced with plausible-looking results.
            if !local || error != MISS {
                return Err(error);
            }
            let default = query.trim().is_empty()
                && category.is_empty()
                && sort == "relevance"
                && (kind != "modpack" || (loader.is_empty() && game.is_empty()));
            let saved = if default {
                preview::lookup(kind, game, loader, offset).or_else(|err| {
                    // For a new game / loader pair with no curated pages,
                    // paginate the whole local match set consistently.
                    if offset == 0 || preview::lookup(kind, game, loader, 0).is_err() {
                        preview::filters::find(&filter).ok_or(err)
                    } else {
                        Err(err)
                    }
                })
            } else {
                preview::filters::find(&filter).ok_or(error)
            };
            let saved = self.compatible(saved?, kind, game, loader, true)?;
            preview_used.set(true);
            Ok(saved)
        };
        let mut page = match kind {
            "mod" => {
                target(game, loader)?;
                filter.run(|| {
                    self.search(game, loader, query, sort, category, offset)
                        .or_else(fallback)
                })
            }
            "resourcepack" | "shader" if valid_game(game) && loader.is_empty() => {
                let t = if kind == "resourcepack" {
                    Kind::Resource
                } else {
                    Kind::Shader
                };
                filter.run(|| {
                    self.visual_search(t, game, query, sort, category, offset)
                        .or_else(fallback)
                })
            }
            "datapack" if valid_game(game) && loader.is_empty() => Ok(json!(self
                .data_search(game, query, sort, category, offset)
                .or_else(fallback)?)),
            "modpack" if category.is_empty() => filter.run(|| {
                self.search_packs(game, loader, query, sort, offset)
                    .or_else(fallback)
            }),
            _ => Err(BAD.into()),
        }?;
        if preview_used.get() {
            page["preview"] = json!(true);
        }
        self.attach_new_covers(&mut page, retained.unwrap_or_default());
        Ok(page)
    }

    fn page(&self, url: Url, kind: &str) -> Result<Search> {
        let (mut page, stale) = self.search_response(url)?;
        page.offline = stale;
        Ok(Self::clean_page(page, kind))
    }
    fn clean_page(mut page: Search, kind: &str) -> Search {
        page.hits.retain(|h| {
            h.project_type == kind && h.client_side != "unsupported" && key(&h.id).is_ok()
        });
        page.hits.truncate(20);
        for item in &mut page.hits {
            item.icon_asset = item
                .icon_asset
                .take()
                .and_then(|url| covers::asset(&item.id, &url).map(str::to_owned));
        }
        page
    }

    pub(crate) fn project(&self, id: &str) -> Result<Project> {
        if self.prefer_authors || id.starts_with("BHghP") {
            if let Some(p) = authors::project(id) {
                return Ok(p);
            }
            if id.starts_with("BHghP") {
                return Err(BAD.into());
            }
        }
        let url = endpoint(&format!("project/{}", key(id)?));
        let (project, _) = self.get::<Project>(url, META_TTL)?;
        key(&project.id)?;
        Ok(project)
    }

    pub(crate) fn version(&self, id: &str) -> Result<Version> {
        if id.starts_with("BHghV") {
            return authors::version(id)
                .filter(|v| self.prefer_authors || v.project_id.starts_with("BHghP"))
                .ok_or_else(|| "Неизвестный авторский выпуск.".to_string());
        }
        let url = endpoint(&format!("version/{}", key(id)?));
        let (version, _) = self.get::<Version>(url, META_TTL)?;
        if version.id != id
            || crate::mods::resolve::primary(&version).is_some_and(|file| {
                cdn(file).is_err() || !compatible::matches_asset(&version, file)
            })
        {
            return Err(BAD.into());
        }
        key(&version.project_id)?;
        Ok(version)
    }

    pub(super) fn versions(&self, project: &str, game: &str, loader: &str) -> Result<Vec<Version>> {
        self.versions_with_status(project, game, loader)
            .map(|(rows, _)| rows)
    }

    fn versions_with_status(
        &self,
        project: &str,
        game: &str,
        loader: &str,
    ) -> Result<(Vec<Version>, bool)> {
        if self.prefer_authors || project.starts_with("BHghP") {
            let curated = authors::versions(project, game, loader);
            if !curated.is_empty() || project.starts_with("BHghP") {
                return Ok((curated, false));
            }
        }
        let url = versions_url(project, game, &[loader])?;
        let (mut versions, offline) = self.get::<Vec<Version>>(url, META_TTL)?;
        self.filter_jars(&mut versions, project, game, loader);
        Ok((versions, offline))
    }

    // A network miss for an unknown hash must not erase a local hit
    // in the same batch. Recheck the full file digest before reuse.
    pub(super) fn cached_identities(&self, hashes: &[String]) -> HashMap<String, Version> {
        hashes.iter().filter_map(|sha| {
            if !hash_ok(sha) {
                return None;
            }
            let (row, _) = self.cache.read::<Option<Version>>(sha, META_TTL)?;
            let v = row.filter(|v| v.files.iter().any(|f| f.sha512 == *sha))?;
            Some((sha.clone(), v))
        }).collect()
    }

    /// The batch endpoint receives SHA-512 only, never paths or file names.
    pub(crate) fn hashes(&self, hashes: &[String]) -> Result<HashMap<String, Version>> {
        self.http.check()?;
        if hashes.len() > 10_000 || !hashes.iter().all(|s| hash_ok(s)) {
            return Err("Проверь контрольные суммы модов.".into());
        }
        let mut found = HashMap::new();
        let mut missing = Vec::new();
        for hash in hashes
            .iter()
            .map(|h| h.to_ascii_lowercase())
            .collect::<BTreeSet<_>>()
        {
            if let Some((entry, true)) = self.cache.read::<Option<Version>>(&hash, META_TTL) {
                if let Some(v) = entry.filter(|v| v.files.iter().any(|f| f.sha512 == hash)) {
                    found.insert(hash, v);
                }
            } else {
                missing.push(hash)
            }
        }
        // Manual imports need only an optional identity lookup. Bound the
        // whole operation, including proxies which require individual GETs,
        // instead of granting a new timeout for every file in an archive.
        let until = self.http.browsing.then(|| Instant::now() + LOCAL_LOOKUP_BUDGET);
        for batch in missing.chunks(100) {
            let body = json!({"hashes":batch, "algorithm":"sha512"}).to_string();
            let endpoint = endpoint("version_files");
            let mut answer = match self
                .http
                .json_until::<HashMap<String, Version>>(&endpoint, Some(&body), until)
            {
                Ok(map) => map,
                // Use a bounded fallback when a proxy disallows POST.
                Err(Problem::Status(403 | 405 | 501)) => self.single_hashes(batch, until)?,
                Err(err) => return Err(err.message()),
            };
            let mut rows = Vec::new();
            for hash in batch {
                let v = answer.remove(hash);
                if v.as_ref()
                    .is_some_and(|v| !v.files.iter().any(|f| f.sha512 == *hash))
                {
                    return Err(BAD.into());
                }
                rows.push((hash, v));
            }
            self.cache
                .store_batch(rows.iter().map(|(h, v)| (h.as_str(), v)));
            for (hash, v) in rows {
                if let Some(value) = v {
                    found.insert(hash.clone(), value);
                }
            }
        }
        Ok(found)
    }
    fn single_hashes(&self, batch: &[String], until: Option<Instant>) -> Result<HashMap<String, Version>> {
        let limit = fallback_deadline(batch.len())?;
        let deadline = until.unwrap_or(limit).min(limit);
        let mut answer = HashMap::new();
        for hash in batch {
            let mut url = endpoint(&format!("version_file/{hash}"));
            url.query_pairs_mut().append_pair("algorithm", "sha512");
            match self.http.json_until::<Version>(&url, None, Some(deadline)) {
                Ok(v) => {
                    answer.insert(hash.clone(), v);
                }
                Err(Problem::Status(404)) => (),
                Err(err) => return Err(err.message()),
            }
        }
        Ok(answer)
    }

    pub(crate) fn download(&self, file: &ModFile, dest: &Path) -> Result<()> {
        self.http.check()?;
        let url = cdn(file)?;
        let mismatch = if url.host_str() == Some("github.com") {
            "Размер или SHA-512 мода не совпадает с авторским каталогом."
        } else {
            FILE_ERROR
        };
        self.download_checked(file, dest, &url, mismatch)
    }

    /// The caller validates the file kind, CDN and size policy first.
    /// No destination becomes visible before length and SHA-512 both match.
    fn download_checked(
        &self,
        file: &ModFile,
        dest: &Path,
        url: &Url,
        mismatch: &str,
    ) -> Result<()> {
        self.http.check()?;
        ensure_real(dest)?;
        let folder = dest.parent().ok_or("Недопустимый путь загрузки файла.")?;
        let mut tmp = tempfile::Builder::new()
            .prefix("fetch-")
            .rand_bytes(24)
            .suffix(".part")
            .tempfile_in(folder)
            .map_err(disk)?;
        let mut sum = Sha512::new();
        let ticket = self
            .history
            .begin(Path::new(&file.filename), file.size, self.http.stop());
        ticket.start(0, file.size);
        let bytes = self.http.stream(url, file.size, |chunk| {
            tmp.write_all(chunk).map_err(disk)?;
            sum.update(chunk);
            ticket.received(chunk.len());
            Ok(())
        })?;
        ticket.verify();
        if bytes != file.size || !hex::encode(sum.finalize()).eq_ignore_ascii_case(&file.sha512) {
            return Err(mismatch.into());
        }
        tmp.as_file().sync_all().map_err(disk)?;
        self.http.check()?;
        tmp.persist_noclobber(dest).map_err(|e| disk(e.error))?;
        ticket.done();
        Ok(())
    }
}

pub(super) fn cdn(file: &ModFile) -> Result<Url> {
    if !hash_ok(&file.sha512) || !(1..=MAX_FILE).contains(&file.size) {
        return Err(FILE_ERROR.into());
    }
    let url = Url::parse(&file.url).map_err(|_| BAD)?;
    if file.filename.to_ascii_lowercase().ends_with(".jar") && authors::trusted(file, None) {
        return Ok(url);
    }
    if url.scheme() != "https"
        || url.host_str() != Some("cdn.modrinth.com")
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port().is_some()
        || url.fragment().is_some()
        || url.query().is_some()
        || !url.path().starts_with("/data/")
        || !url.path().to_ascii_lowercase().ends_with(".jar")
        || !file.filename.to_ascii_lowercase().ends_with(".jar")
        || !super::journal::valid(&file.filename)
    {
        return Err("Недопустимый источник или формат мода Modrinth.".into());
    }
    Ok(url)
}
