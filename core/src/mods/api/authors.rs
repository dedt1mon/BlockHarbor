//! Reviewed publisher index, embedded into the signed launcher.
//! The WebView receives IDs, never a download URL or an editable hash.
use super::{hash_ok, key, Api, Dependency, ModFile, Project, Search, Version};
use crate::{mods::resolve, safe_part, visual::Kind, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::sync::OnceLock;
use url::Url;

const INDEX: &str = include_str!("author_releases.json");
const BAD: &str = "Некорректный встроенный каталог авторских выпусков.";

#[derive(Deserialize, Default, PartialEq, Eq, Clone, Copy)]
#[serde(rename_all = "lowercase")]
pub enum Source {
    #[default]
    All,
    Github,
    Modrinth,
}

#[derive(Deserialize)]
struct Index {
    format: u32,
    projects: Vec<Author>,
}
#[derive(Deserialize)]
struct Author {
    id: String,
    title: String,
    slug: String,
    description: String,
    author: String,
    #[serde(default)]
    icon_url: String,
    repo: String,
    project_type: String,
    categories: Vec<String>,
    published: String,
    releases: Vec<Release>,
}
#[derive(Deserialize)]
struct Release {
    id: String,
    name: String,
    version_number: String,
    version_type: String,
    date_published: String,
    game_versions: Vec<String>,
    loaders: Vec<String>,
    dependencies: Vec<Dependency>,
    #[serde(default)]
    community_version: Option<String>,
    #[serde(skip)]
    targets: HashSet<(String, String)>,
    downloads: u64,
    file: Asset,
}
#[derive(Deserialize)]
struct Asset {
    filename: String,
    size: u64,
    url: String,
    sha512: String,
}

impl Release {
    fn version(&self, project: &Author) -> Version {
        Version {
            id: self.id.clone(),
            project_id: project.id.clone(),
            name: self.name.clone(),
            version_number: self.version_number.clone(),
            version_type: self.version_type.clone(),
            date_published: self.date_published.clone(),
            game_versions: self.game_versions.clone(),
            loaders: self.loaders.clone(),
            dependencies: self.dependencies.clone(),
            files: vec![ModFile {
                url: self.file.url.clone(),
                filename: self.file.filename.clone(),
                size: self.file.size,
                sha512: self.file.sha512.clone(),
                primary: true,
            }],
            ..Default::default()
        }
    }
    fn fits(&self, game: Option<&str>, loader: Option<&str>) -> bool {
        game.is_none_or(|v| self.game_versions.iter().any(|g| g == v))
            && loader.is_none_or(|l| self.loaders.iter().any(|k| k == l))
    }
    fn available(&self, p: &Author, game: Option<&str>, loader: Option<&str>) -> bool {
        if p.project_type != "mod" {
            return self.fits(game, loader);
        }
        self.targets.iter().any(|(g, l)| {
            game.is_none_or(|v| v == g) && loader.is_none_or(|v| v == l)
        })
    }
    fn details(&self) -> Value {
        json!({"id":self.id,"name":self.name,"number":self.version_number,
        "kind":self.version_type,"date":self.date_published,"size":self.file.size,
        "loaders":self.loaders,"games":self.game_versions,"publisher":true,
        "communityVersion":self.community_version})
    }
}
// Only reviewed JARs can satisfy a dependency here. In particular, never
// infer a match from a title, an icon, a Maven coordinate or a search hit.
struct Embedded<'a>(&'a [Author]);
impl Embedded<'_> {
    fn mods(&self) -> impl Iterator<Item = (&Author, &Release)> {
        self.0.iter().filter(|p| p.project_type == "mod")
            .flat_map(|p| p.releases.iter().map(move |r| (p, r)))
    }
}
impl resolve::Catalog for Embedded<'_> {
    fn list(&self, id: &str, game: &str, loader: &str) -> Result<Vec<Version>> {
        Ok(self.mods().filter(|(p, r)| p.id == id && r.fits(Some(game), Some(loader)))
            .map(|(p, r)| r.version(p)).collect())
    }
    fn one(&self, id: &str) -> Result<Version> {
        self.mods().find(|(_, r)| r.id == id).map(|(p, r)| r.version(p)).ok_or_else(|| BAD.into())
    }
    fn title(&self, id: &str) -> Option<String> {
        self.0.iter().find(|p| p.id == id).map(|p| p.title.clone())
    }
    fn graphics(&self, _: &str, _: &str, _: &str) -> Result<Option<(Kind, Version)>> {
        Ok(None)
    }
}
fn check_dependencies(rows: &mut [Author]) {
    let catalog = Embedded(rows);
    let mut passed = Vec::new();
    for (p, r) in catalog.mods() {
        let mut targets = HashSet::new();
        for game in &r.game_versions {
            for loader in &r.loaders {
                if resolve::available(&catalog, game, loader, &p.id, &r.id) {
                    targets.insert((game.clone(), loader.clone()));
                }
            }
        }
        passed.push(targets);
    }
    for (r, targets) in rows.iter_mut().filter(|p| p.project_type == "mod")
        .flat_map(|p| &mut p.releases).zip(passed)
    {
        r.targets = targets;
    }
}
fn checked(raw: &str) -> Result<Vec<Author>> {
    let mut data: Index = serde_json::from_str(raw).map_err(|_| BAD)?;
    let mut ids = HashSet::new();
    let mut assets = HashSet::new();
    let mut sums = HashSet::new();
    let mut mirrored = HashSet::new();
    if data.format != 1 || data.projects.is_empty() {
        return Err(BAD.into());
    }
    for p in &data.projects {
        let suffix = match p.project_type.as_str() {
            "mod" => ".jar",
            "modpack" => ".mrpack",
            "resourcepack" | "shader" => ".zip",
            _ => return Err(BAD.into()),
        };
        if !ids.insert(key(&p.id)?)
            || p.releases.is_empty()
            || p.repo.split('/').count() != 2
            || !p.repo.split('/').all(safe_part)
        {
            return Err(BAD.into());
        }
        let prefix = format!("https://github.com/{}/releases/download/", p.repo);
        for r in &p.releases {
            let f = &r.file;
            let (tag, name) = f
                .url
                .strip_prefix(&prefix)
                .and_then(|x| x.split_once('/'))
                .ok_or(BAD)?;
            let url = Url::parse(&f.url).map_err(|_| BAD)?;
            if !ids.insert(key(&r.id)?)
                || !r.id.strip_prefix("BHghV").is_some_and(|s| {
                    !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit())
                })
                || r.community_version.as_deref().is_some_and(|v| {
                    p.id.starts_with("BHghP") || v.len() != 8
                        || !v.bytes().all(|c| c.is_ascii_alphanumeric()) || !mirrored.insert(v)
                })
                || !matches!(r.version_type.as_str(), "release" | "beta" | "alpha")
                || !hash_ok(&f.sha512)
                || !sums.insert(&f.sha512)
                || !assets.insert(&f.url)
                || !safe_part(&f.filename)
                || !f.filename.to_ascii_lowercase().ends_with(suffix)
                || !(1..=super::MAX_FILE).contains(&f.size)
                || name.contains('/')
                || url.as_str() != f.url
                || url.query().is_some()
                || url.fragment().is_some()
                || !super::visual::segment(tag).is_some_and(|s| safe_part(&s))
                || super::visual::segment(name).as_deref() != Some(&f.filename)
                || r.game_versions.is_empty()
                || r.loaders.is_empty()
            {
                return Err(BAD.into());
            }
        }
    }
    check_dependencies(&mut data.projects);
    Ok(data.projects)
}
/// Only a pinned modpack can be resolved via the pack IPC. A project ID
/// plus a version from another publisher or another asset kind never match.
pub(super) fn pack_file(project: &str, version: &str) -> Result<ModFile> {
    let (_, r) = releases()
        .find(|(p, r)| p.id == project && r.id == version && p.project_type == "modpack")
        .ok_or(BAD)?;
    let f = &r.file;
    Ok(ModFile {
        url: f.url.clone(),
        sha512: f.sha512.clone(),
        size: f.size,
        filename: f.filename.clone(),
        primary: true,
    })
}
pub(crate) fn pack_redirect(from: &Url, to: &Url) -> bool {
    from.host_str() == Some("github.com") && asset(from) && handoff(to.as_str()).is_some()
}
fn index() -> Result<&'static [Author]> {
    static DATA: OnceLock<Result<Vec<Author>>> = OnceLock::new();
    DATA.get_or_init(|| checked(INDEX))
        .as_deref()
        .map_err(Clone::clone)
}
fn releases() -> impl Iterator<Item = (&'static Author, &'static Release)> {
    index()
        .unwrap_or_default()
        .iter()
        .flat_map(|p| p.releases.iter().map(move |r| (p, r)))
}
pub(crate) fn by_hash(sha: &str, kind: &str) -> Option<Version> {
    releases()
        .find(|(p, r)| p.project_type == kind && r.file.sha512 == sha)
        .map(|(p, r)| r.version(p))
}
pub(super) fn version(id: &str) -> Option<Version> {
    releases()
        .find(|(_, r)| r.id == id)
        .map(|(p, r)| r.version(p))
}
pub(super) fn project(id: &str) -> Option<Project> {
    index().ok()?.iter().find(|p| p.id == id).map(|p| Project {
        id: p.id.clone(),
        title: p.title.clone(),
        description: p.description.clone(),
        server_side: String::new(),
        client_side: "optional".into(),
        project_type: p.project_type.clone(),
    })
}
pub(in crate::mods) fn versions(id: &str, game: &str, loader: &str) -> Vec<Version> {
    releases()
        .filter(|(p, r)| p.id == id && p.project_type == "mod" && r.available(p, Some(game), Some(loader)))
        .map(|(p, r)| r.version(p))
        .collect()
}
pub(in crate::mods) fn trusted(file: &ModFile, owner: Option<&Version>) -> bool {
    releases().any(|(p, r)| {
        r.file.url == file.url
            && r.file.filename == file.filename
            && r.file.size == file.size
            && r.file.sha512 == file.sha512
            && owner.is_none_or(|v| v.project_id == p.id && v.id == r.id)
    })
}
pub(super) fn asset(url: &Url) -> bool {
    releases().any(|(_, r)| r.file.url == url.as_str())
}
/// Bind the GitHub download to its reviewed release and name its source in
/// the confirmation dialog, including each dependency in a mixed-source plan.
pub(crate) fn annotate(v: &Version, f: &ModFile, reason: &mut String) -> Result<()> {
    if v.id.starts_with("BHghV") || trusted(f, None) {
        let (p, r) = releases()
            .find(|(p, r)| p.id == v.project_id && r.id == v.id && r.file.url == f.url)
            .filter(|_| trusted(f, Some(v)))
            .ok_or(BAD)?;
        reason.push_str(&format!(" · GitHub · {} · {}", p.repo, r.version_type));
    }
    Ok(())
}
pub(super) fn handoff(raw: &str) -> Option<Url> {
    if raw.len() > 8192
        || raw.contains(['\\', '#'])
        || raw.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return None;
    }
    let url = Url::parse(raw).ok()?;
    (url.scheme() == "https"
        && matches!(
            url.host_str(),
            Some("release-assets.githubusercontent.com" | "objects.githubusercontent.com")
        )
        && url.username().is_empty()
        && url.password().is_none()
        && url.port().is_none()
        && (url.path().starts_with("/github-production-release-asset/")
            || url
                .path()
                .starts_with("/github-production-release-asset-2e65be/")))
    .then_some(url)
}
// A distinct publisher SHA does not imply that this game/loader pair
// is absent from Modrinth. Rank automatic installs by the same channels
// and release dates as the resolver. Keep the normal resolver (including
// its alternatives) for the community winner and for ties.
pub(in crate::mods) fn automatic_pin(
    project: &str,
    game: &str,
    loader: &str,
    community: impl FnOnce() -> Result<Vec<Version>>,
) -> Option<String> {
    if project.starts_with("BHghP") {
        return None;
    }
    let best = |rows: Vec<Version>| {
        resolve::sorted(rows, game, loader).into_iter().find(|v| {
            v.project_id == project && v.version_type != "alpha"
        })
    };
    let author = best(releases()
        .filter(|(p, r)| p.project_type == "mod" && p.id == project
            && r.community_version.is_none() && r.available(p, Some(game), Some(loader)))
        .map(|(p, r)| r.version(p))
        .collect())?;
    if let Some(remote) = best(community().unwrap_or_default()) {
        if remote.version_type == author.version_type {
            if !resolve::newer(&author, &remote) {
                return None;
            }
        } else if remote.version_type == "release" {
            return None;
        }
    }
    Some(author.id)
}

impl Api {
    /// Only a reviewed root switches resolution to publisher-first. Existing
    /// Modrinth projects, hashes and the update feed keep their original policy.
    pub(crate) fn with_author(
        mut self,
        project: &str,
        id: &str,
        kind: &str,
        game: &str,
        loader: Option<&str>,
    ) -> Result<Self> {
        if id.starts_with("BHghV") {
            if !releases().any(|(p, r)| {
                p.id == project
                    && r.id == id
                    && p.project_type == kind
                    && r.available(p, Some(game), loader)
            }) {
                return Err("Авторский выпуск не подходит для выбранной сборки.".into());
            }
            self.prefer_authors = true;
        }
        Ok(self)
    }
}

#[derive(Clone, Copy)]
pub(crate) struct Query<'a> {
    pub kind: &'a str,
    pub game: &'a str,
    pub loader: Option<&'a str>,
    pub source: Source,
    pub query: &'a str,
    pub sort: &'a str,
    pub category: &'a str,
    pub offset: u32,
}
impl Query<'_> {
    fn matches(&self) -> Result<Vec<(&Author, Vec<&Release>)>> {
        let text = self.query.to_lowercase();
        let game = (self.kind != "modpack" || !self.game.is_empty()).then_some(self.game);
        let mut results = Vec::new();
        for p in index()? {
            if p.project_type != self.kind {
                continue;
            }
            let haystack = format!(
                "{} {} {} {} {}",
                p.title, p.author, p.repo, p.slug, p.description
            )
            .to_lowercase();
            if !text.split_whitespace().all(|word| haystack.contains(word)) {
                continue;
            }
            let category_match =
                self.category.is_empty() || p.categories.iter().any(|c| c == self.category);
            let mut rows: Vec<_> = p
                .releases
                .iter()
                .filter(|r| {
                    r.available(p, game, self.loader)
                        && (category_match || r.loaders.iter().any(|l| l == self.category))
                })
                .collect();
            if !rows.iter().any(|r| r.version_type != "alpha") {
                continue;
            }
            rows.sort_by(|a, b| b.date_published.cmp(&a.date_published));
            results.push((p, rows));
        }
        match self.sort {
            "downloads" => results.sort_by_key(|(_, rows)| {
                std::cmp::Reverse(rows.iter().map(|r| r.downloads).sum::<u64>())
            }),
            "newest" => results.sort_by(|a, b| b.0.published.cmp(&a.0.published)),
            "updated" => results.sort_by(|a, b| b.1[0].date_published.cmp(&a.1[0].date_published)),
            _ => (),
        }
        Ok(results)
    }
    pub(crate) fn run(self, remote: impl FnOnce() -> Result<Search>) -> Result<Value> {
        if self.source == Source::Modrinth {
            return Ok(json!(remote()?));
        }
        if self.query.chars().count() > 160
            || self.query.chars().any(char::is_control)
            || self.offset > 100_000
            || self.category.len() > 96
            || !matches!(self.sort, "relevance" | "downloads" | "newest" | "updated")
        {
            return Err("Проверь строку поиска и сортировку.".into());
        }
        let authors = self.matches()?;
        let mut partial = false;
        let page = if self.source == Source::Github {
            Search::default()
        } else {
            match remote() {
                Ok(page) => page,
                Err(_) if !authors.is_empty() && self.offset == 0 => {
                    partial = true;
                    Search::default()
                }
                Err(e) => return Err(e),
            }
        };
        let mut seen = HashSet::new();
        let mut hits: Vec<Value> = page.hits.iter().filter(|h| seen.insert(&h.id))
            .map(|h| json!(h)).collect();
        let remote_count = hits.len();
        let mut extra = Vec::new();
        for (p, rows) in authors {
            let versions: Vec<_> = rows.iter().map(|r| {
                let mut entry = r.details();
                if matches!(p.project_type.as_str(), "resourcepack" | "shader" | "mod" | "datapack") {
                    entry["sha512"] = json!(r.file.sha512);
                }
                entry
            }).collect();
            let wire = json!({"repo":p.repo,"versions":versions});
            let image = super::covers::asset(&p.id, &p.icon_url);
            if let Some(hit) = hits.iter_mut().find(|h| h["id"] == p.id) {
                hit["publisher"] = wire;
                if hit["iconAsset"].is_null() && image.is_some() {
                    hit["iconAsset"] = json!(image);
                }
            } else if self.offset == 0 {
                extra.push(
                    json!({"id":p.id,"title":p.title,"description":p.description,
                    "author":p.author,"iconAsset":image,"downloads":rows.iter().map(|r|r.downloads).sum::<u64>(),
                    "projectType":p.project_type,"publisher":wire,"githubOnly":true}),
                );
            }
        }
        let total = page.total.saturating_sub((page.hits.len() - hits.len()) as u32)
            .saturating_add(extra.len() as u32);
        hits.extend(extra);
        Ok(
            json!({"hits":hits,"total":total,"offline":page.offline,"partial":partial,
            "remoteCount":remote_count,"remoteTotal":page.total,"more":self.offset+20<page.total}),
        )
    }
}

#[cfg(test)]
mod tests;
