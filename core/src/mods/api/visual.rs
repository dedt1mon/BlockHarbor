//! Modrinth v2 catalog scoped to one game version and project type.
//! A shader loader (Iris, OptiFine, ...) is distinct from a mod loader.
//! Never apply Forge/Fabric filters to a shader or resource pack.
use super::{
    client_sides, endpoint, hash_ok, key, query_url, valid_game, Api, ModFile, Project, Result,
    Search, Version, BAD, META_TTL,
};
use crate::{safe_part, visual::Kind};
use serde_json::json;
use std::collections::HashSet;
use std::path::Path;
use url::Url;

pub(super) const PAGE: usize = 64;
pub(super) const PAGES: usize = 32;
const MAX_ZIP: u64 = 512 * 1024 * 1024;
const TYPE: &str = "Тип проекта Modrinth не подходит для выбранного раздела.";
const MISSING: &str =
    "Нет подходящего выпуска. Если доступны только альфа-версии, выбери одну вручную.";
const ZIP: &str = "Для этой версии Minecraft нет подходящего ZIP с проверяемой суммой SHA-512.";
const INTEGRITY: &str = "Размер или SHA-512 архива не совпадает с данными Modrinth.";

fn validate(game: &str) -> Result<()> {
    if !valid_game(game) || game.trim() != game {
        return Err("Проверь версию Minecraft в сборке.".into());
    }
    Ok(())
}

fn search_url(
    kind: Kind,
    game: &str,
    query: &str,
    sort: &str,
    category: &str,
    offset: u32,
) -> Result<Url> {
    validate(game)?;
    let mut facets = vec![
        vec![format!("project_type:{}", kind.project_type())],
        vec![format!("versions:{game}")],
        client_sides(),
    ];
    if !category.is_empty() {
        // The resource-pack resolution "512x+" contains a literal plus.
        if !(kind == Kind::Resource && category == "512x+") {
            key(category)?;
        }
        facets.push(vec![format!("categories:{category}")]);
    }
    query_url(query, sort, offset, facets)
}

pub(super) fn list_url(project: &str, game: &str, offset: usize) -> Result<Url> {
    let mut url = endpoint(&format!("project/{}/version", key(project)?));
    url.query_pairs_mut()
        .append_pair("game_versions", &json!([game]).to_string())
        .append_pair("limit", &PAGE.to_string())
        .append_pair("offset", &offset.to_string());
    Ok(url)
}

pub(super) fn channel(v: &Version) -> u8 {
    match v.version_type.as_str() {
        "release" => 0,
        "beta" => 1,
        "alpha" => 2,
        _ => u8::MAX,
    }
}

// URL path segments, unlike form fields, must preserve literal '+'.
pub(super) fn segment(raw: &str) -> Option<String> {
    let mut segment = Vec::with_capacity(raw.len());
    let mut bytes = raw.as_bytes().iter().copied();
    while let Some(b) = bytes.next() {
        segment.push(if b == b'%' {
            let pair = [bytes.next()?, bytes.next()?];
            let mut out = [0];
            hex::decode_to_slice(pair, &mut out).ok()?;
            out[0]
        } else {
            b
        });
    }
    String::from_utf8(segment).ok()
}

pub(super) fn cdn(file: &ModFile, owner: Option<&Version>) -> Option<Url> {
    if !(1..=MAX_ZIP).contains(&file.size)
        || !hash_ok(&file.sha512)
        || !safe_part(&file.filename)
        || file.filename.len() <= 4
        || !file.filename.to_ascii_lowercase().ends_with(".zip")
        || file.url.len() > 8192
        || file.url.contains(['\\', '#', '?'])
        || file
            .url
            .chars()
            .any(|c| c.is_control() || c.is_whitespace())
    {
        return None;
    }
    if super::authors::trusted(file, owner) {
        return Url::parse(&file.url).ok();
    }
    // Parse the raw path before Url normalizes '.' or '..' segments.
    let path = file.url.strip_prefix("https://cdn.modrinth.com/data/")?;
    let (project, rest) = path.split_once("/versions/")?;
    key(project).ok()?;
    let (version, filename) = rest.split_once('/')?;
    let version = segment(version)?;
    if !safe_part(&version) || segment(filename)? != file.filename {
        return None;
    }
    if let Some(v) = owner {
        // Older uploads use the version number instead of the API ID.
        if project != v.project_id || !(version == v.id || version == v.version_number) {
            return None;
        }
    }
    Url::parse(&file.url).ok()
}

pub(crate) fn archive<'a>(
    kind: Kind,
    game: &str,
    project: &str,
    v: &'a Version,
) -> Option<&'a ModFile> {
    if v.project_id != project
        || key(&v.id).is_err()
        || !v.client_jar()
        || channel(v) == u8::MAX
        || !v.game_versions.iter().any(|g| g == game)
        || !v.loaders.iter().any(|loader| match kind {
            Kind::Resource => loader == "minecraft",
            Kind::Shader => matches!(loader.as_str(), "iris" | "optifine" | "canvas" | "vanilla"),
        })
    {
        return None;
    }
    let file = match v.files.as_slice() {
        [single] => single,
        files => {
            let mut primary = files.iter().filter(|f| f.primary);
            let one = primary.next()?;
            if primary.next().is_some() {
                return None;
            }
            one
        }
    };
    cdn(file, Some(v))?;
    Some(file)
}

impl Api {
    /// This path is only for the ZIP explicitly selected for installation.
    /// No world path, unselected save file or archive content leaves the PC.
    pub(crate) fn selected_zip(self, hash: &str) -> Result<Option<Version>> {
        let api = self.browse();
        let found = api.hashes(&[hash.to_string()]);
        api.http.check()?;
        let Some(row) = found?.remove(hash) else {
            return Ok(None);
        };
        key(&row.project_id)?;
        key(&row.id)?;
        if !row
            .files
            .iter()
            .any(|f| f.sha512 == hash && cdn(f, Some(&row)).is_some())
        {
            return Err(BAD.into());
        }
        Ok(Some(row))
    }

    pub(crate) fn visual_search(
        &self,
        kind: Kind,
        game: &str,
        query: &str,
        sort: &str,
        category: &str,
        offset: u32,
    ) -> Result<Search> {
        let page = self.page(
            search_url(kind, game, query, sort, category, offset)?,
            kind.project_type(),
        )?;
        self.compatible(page, kind.project_type(), game, "", false)
    }

    fn visual_project(&self, kind: Kind, project: &str) -> Result<bool> {
        if self.prefer_authors
            && super::authors::project(project)
                .is_some_and(|p| p.project_type == kind.project_type())
        {
            return Ok(false);
        }
        let url = endpoint(&format!("project/{}", key(project)?));
        let (p, stale) = self.get::<Project>(url, META_TTL)?;
        if p.id != project
            || p.project_type != kind.project_type()
            || p.client_side == "unsupported"
        {
            return Err(TYPE.into());
        }
        Ok(stale)
    }

    pub(crate) fn visual_versions_with_status(
        &self,
        kind: Kind,
        game: &str,
        project: &str,
    ) -> Result<(Vec<Version>, bool)> {
        validate(game)?;
        let mut stale = false;
        let mut versions = Vec::new();
        let mut seen = HashSet::new();
        for page in 0..PAGES {
            let url = list_url(project, game, page * PAGE)?;
            let (rows, offline) = if page == 0 {
                self.first_versions(url, || self.visual_project(kind, project))?
            } else {
                self.get::<Vec<Version>>(url, META_TTL)?
            };
            stale |= offline;
            let count = rows.len();
            if count > PAGE {
                return Err(BAD.into());
            }
            for v in rows {
                if archive(kind, game, project, &v).is_some() && seen.insert(v.id.clone()) {
                    versions.push(v);
                }
            }
            if count < PAGE {
                versions.sort_by(|a, b| {
                    channel(a)
                        .cmp(&channel(b))
                        .then_with(|| b.date_published.cmp(&a.date_published))
                        .then_with(|| a.id.cmp(&b.id))
                });
                return Ok((versions, stale));
            }
        }
        Err("Для этой версии игры найдено слишком много выпусков проекта.".into())
    }

    pub(crate) fn visual_versions(
        &self,
        kind: Kind,
        game: &str,
        project: &str,
    ) -> Result<Vec<Version>> {
        self.visual_versions_with_status(kind, game, project)
            .map(|(versions, _)| versions)
    }

    pub(crate) fn visual_file(
        &self,
        kind: Kind,
        game: &str,
        project: &str,
        version: &str,
    ) -> Result<(Version, ModFile)> {
        validate(game)?;
        let v = if version.is_empty() {
            self.visual_versions(kind, game, project)?
                .into_iter()
                .find(|row| row.version_type != "alpha")
                .ok_or(MISSING)?
        } else {
            key(version)?;
            self.visual_project(kind, project)?;
            self.version(version)?
        };
        let file = archive(kind, game, project, &v).ok_or(ZIP)?.clone();
        Ok((v, file))
    }

    pub(crate) fn visual_download(&self, file: &ModFile, dest: &Path) -> Result<()> {
        self.http.check()?;
        let url = cdn(file, None).ok_or(ZIP)?;
        let mismatch = if url.host_str() == Some("github.com") {
            "Размер или SHA-512 архива не совпадает с авторским каталогом."
        } else {
            INTEGRITY
        };
        self.download_checked(file, dest, &url, mismatch)
    }
}

#[cfg(test)]
mod tests;
