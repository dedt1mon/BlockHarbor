//! Display filtering is repeated before cards enter any UI cache. Version
//! and loader tags at project level may refer to *different* releases. Known
//! concrete file lists therefore take precedence over project facets.
use super::{
    cdn, datapacks, endpoint, key, packs, releases, versions_url, visual, Api, Hit, Problem,
    Result, Search, Version, META_TTL,
};
use crate::{mods::resolve, visual::Kind};

/// The same predicate for a full project list, a search result's exact
/// version, or a cached release. In particular, two separate releases
/// cannot collectively satisfy the game, loader and file requirements.
pub(in crate::mods) fn jar_release(v: &Version, id: &str, game: &str, loader: &str) -> bool {
    v.project_id == id
        && !v.id.starts_with("BHghV")
        && resolve::eligible(v, game, loader)
        && v.consistent_requirements()
        && resolve::primary(v).is_some_and(|file| cdn(file).is_ok() && matches_asset(v, file))
}

/// Older uploads use a version number in the path, newer ones an ID.
/// Both must still belong to this project, this release and this filename.
pub(super) fn matches_asset(v: &Version, file: &super::ModFile) -> bool {
    let Some((owner, tail)) = file
        .url
        .strip_prefix("https://cdn.modrinth.com/data/")
        .and_then(|p| p.split_once("/versions/"))
    else {
        return false;
    };
    let Some((version, name)) = tail.split_once('/') else {
        return false;
    };
    owner == v.project_id
        && visual::segment(version)
            .is_some_and(|n| !n.is_empty() && (n == v.id || n == v.version_number))
        && visual::segment(name).as_deref() == Some(file.filename.as_str())
}

/// "Install" is a single action. Do not offer an alpha-only project,
/// even when the user could have picked its alpha release explicitly.
fn automatic(v: &Version, id: &str, game: &str, loader: &str, kind: &str) -> bool {
    if !matches!(v.version_type.as_str(), "release" | "beta") || v.id.starts_with("BHghV") {
        return false;
    }
    match kind {
        "mod" => jar_release(v, id, game, loader),
        "datapack" => datapacks::archive(v, id, game).is_some(),
        "shader" | "resourcepack" => {
            let ty = if kind == "shader" {
                Kind::Shader
            } else {
                Kind::Resource
            };
            visual::archive(ty, game, id, v).is_some()
        }
        "modpack" => packs::matching_release(v, id, game, loader),
        _ => false,
    }
}

// Sparse offline preview index built by the opt-in compiler below. Each
// project / kind / release / game row is backed by one specific, verified
// ZIP descriptor. URLs are intentionally absent. Installation always reads
// the full project data again and verifies the download against SHA-512.
fn zip_snapshot(id: &str, kind: &str, game: &str) -> bool {
    use std::{collections::HashMap, sync::OnceLock};
    type Proofs = HashMap<&'static str, Vec<(&'static str, &'static str)>>;
    static DATA: OnceLock<Proofs> = OnceLock::new();
    DATA.get_or_init(|| {
        let mut map = Proofs::new();
        for line in include_str!("zip_releases.tsv").lines() {
            let mut fields = line.splitn(4, '\t');
            if let (Some(project), Some(category), Some(version), Some(games)) =
                (fields.next(), fields.next(), fields.next(), fields.next())
            {
                if key(version).is_ok() {
                    map.entry(project).or_default().push((category, games));
                }
            }
        }
        map
    })
    .get(id)
    .is_some_and(|rows| {
        rows.iter()
            .any(|(k, g)| *k == kind && g.split_ascii_whitespace().any(|v| v == game))
    })
}

fn declared(hit: &Hit, kind: &str, game: &str, loader: &str) -> bool {
    if !game.is_empty()
        && hit
            .versions
            .as_ref()
            .is_some_and(|v| !v.iter().any(|g| g == game))
    {
        return false;
    }
    if let Some(tags) = &hit.categories {
        if !loader.is_empty() && !tags.iter().any(|l| l == loader) {
            return false;
        }
        if kind == "modpack"
            && !tags.iter().any(|l| {
                matches!(
                    l.as_str(),
                    "vanilla" | "minecraft" | "fabric" | "neoforge" | "forge"
                )
            })
        {
            return false;
        }
        if kind == "datapack" && !tags.iter().any(|l| l == "datapack") {
            return false;
        }
    }
    true
}

impl Api {
    fn release_exists(
        &self,
        id: &str,
        kind: &str,
        game: &str,
        loader: &str,
        offline: bool,
    ) -> Option<bool> {
        let read = |url: &url::Url| {
            let (rows, fresh) = self.cache.read::<Vec<Version>>(url.as_str(), META_TTL)?;
            (fresh || offline).then_some(rows)
        };
        let matches = |v: &Version| automatic(v, id, game, loader, kind);
        match kind {
            "mod" => {
                let mut rows = read(&versions_url(id, game, &[loader]).ok()?)?;
                self.filter_jars(&mut rows, id, game, loader);
                Some(rows.iter().any(|v| v.version_type != "alpha"))
            }
            "datapack" => Some(
                read(&datapacks::list_url(game, id).ok()?)?
                    .iter()
                    .any(matches),
            ),
            "shader" | "resourcepack" => {
                let mut found = false;
                for i in 0..visual::PAGES {
                    let rows = read(&visual::list_url(id, game, i * visual::PAGE).ok()?)?;
                    if rows.len() > visual::PAGE {
                        return Some(false);
                    }
                    found |= rows.iter().any(matches);
                    if rows.len() < visual::PAGE {
                        return Some(found);
                    }
                }
                // The installer also rejects an unbounded release list.
                Some(false)
            }
            "modpack" => self.matching_pack(id, game, loader, offline),
            _ => None,
        }
    }

    fn exact_download(&self, id: &str, kind: &str, game: &str, loader: &str) -> Result<bool> {
        self.http.check()?;
        let rows = match kind {
            "mod" => self.versions(id, game, loader)?,
            "modpack" => return self.exact_pack(id, game, loader),
            "datapack" => self.data_versions(game, id)?.0,
            "shader" | "resourcepack" => {
                self.visual_versions_with_status(
                    if kind == "shader" {
                        Kind::Shader
                    } else {
                        Kind::Resource
                    },
                    game,
                    id,
                )?
                .0
            }
            _ => return Ok(false),
        };
        Ok(rows.iter().any(|v| automatic(v, id, game, loader, kind)))
    }

    fn accepted(
        &self,
        hit: &Hit,
        kind: &str,
        game: &str,
        loader: &str,
        bundled: bool,
    ) -> Option<bool> {
        if !declared(hit, kind, game, loader) {
            return Some(false);
        }
        let local = bundled || self.cache_only;
        if let Some(ok) = self.release_exists(&hit.id, kind, game, loader, local) {
            return Some(ok);
        }
        // Never treat search tags alone as proof of a usable release.
        if let Some(pin) = hit.latest_version.as_deref().filter(|pin| key(pin).is_ok()) {
            let addr = endpoint(&format!("version/{pin}"));
            if let Some((v, fresh)) = self.cache.read::<Version>(addr.as_str(), META_TTL) {
                if (fresh || local) && v.id == pin && automatic(&v, &hit.id, game, loader, kind) {
                    if kind != "mod" || self.pins_fit(&v, game, loader) {
                        return Some(true);
                    }
                    // The latest release is unusable. Only a complete list can
                    // establish whether an earlier compatible release exists.
                    return None;
                }
            }
        }
        if local || hit.latest_version.is_none() {
            let known = match kind {
                "mod" | "modpack" => releases::indexed_match(kind, &hit.id, game, loader),
                _ => zip_snapshot(&hit.id, kind, game).then_some(true),
            };
            if known == Some(true) {
                return known;
            }
        }
        None
    }

    /// Modrinth supplies the ID of a matching release on current search
    /// pages. Validate those IDs together in one request. A response is
    /// evidence for one release, never a complete list of project versions.
    fn verify_batch(
        &self,
        hits: &[Hit],
        verify: &[usize],
        kind: &str,
        game: &str,
        loader: &str,
        accepted: &mut [bool],
    ) -> Result<bool> {
        let ids = verify
            .iter()
            .filter_map(|&i| hits[i].latest_version.as_deref())
            .filter(|id| key(id).is_ok() && !id.starts_with("BHghV"))
            .collect::<std::collections::BTreeSet<_>>();
        if ids.is_empty() {
            return Ok(true);
        }
        let mut url = endpoint("versions");
        url.query_pairs_mut()
            .append_pair("ids", &serde_json::json!(ids).to_string());
        let rows = match self.http.json::<Vec<Version>>(&url, None) {
            Ok(rows) => rows,
            // Unsupported batch endpoint: use the filtered project list.
            Err(Problem::Status(400 | 403 | 404 | 405 | 422 | 501)) => return Ok(true),
            // One timeout / rate-limit must not fan out to 20 retries.
            Err(_) => {
                self.http.check()?;
                return Ok(false);
            }
        };
        self.http.check()?;
        let mut cache = vec![];
        for &i in verify {
            let hit = &hits[i];
            let Some(pin) = hit.latest_version.as_deref().filter(|id| ids.contains(id)) else {
                continue;
            };
            let mut matching = rows.iter().filter(|v| v.id == pin);
            if let Some(v) = matching.next() {
                if matching.next().is_none()
                    && automatic(v, &hit.id, game, loader, kind)
                    && (kind != "mod" || self.pins_fit(v, game, loader))
                {
                    accepted[i] = true;
                    cache.push((endpoint(&format!("version/{pin}")), v));
                }
            }
        }
        self.cache
            .store_batch(cache.iter().map(|(url, v)| (url.as_str(), *v)));
        Ok(true)
    }

    pub(super) fn compatible(
        &self,
        mut page: Search,
        kind: &str,
        game: &str,
        loader: &str,
        bundled: bool,
    ) -> Result<Search> {
        self.http.check()?;
        let mut accepted = vec![false; page.hits.len()];
        let mut verify = Vec::new();
        let local = bundled || page.offline;
        for (index, hit) in page.hits.iter_mut().enumerate() {
            match self.accepted(hit, kind, game, loader, local) {
                Some(ok) => accepted[index] = ok,
                None if self.cache_only || local => page.offline = true,
                None => verify.push(index),
            }
            hit.versions = None;
            hit.categories = None;
        }
        if !verify.is_empty() {
            if self.verify_batch(&page.hits, &verify, kind, game, loader, &mut accepted)? {
                verify.retain(|&i| !accepted[i]);
            } else {
                page.offline = true;
                verify.clear();
            }
        }
        // Unknown mixed-loader combinations are held back until a file for
        // BOTH facets has been checked. Never queue HTTP on the shelf path.
        // A bounded group shares the catalog cancellation flag and API quota.
        for chunk in verify.chunks(4) {
            self.http.check()?;
            std::thread::scope(|scope| {
                let mut requests = vec![];
                for &index in chunk {
                    let id = &page.hits[index].id;
                    if let Ok(worker) = std::thread::Builder::new()
                        .name("bh-compat".into())
                        .spawn_scoped(scope, move || self.exact_download(id, kind, game, loader))
                    {
                        requests.push((index, worker));
                    }
                }
                for (index, worker) in requests {
                    match worker.join() {
                        Ok(Ok(ok)) => accepted[index] = ok,
                        _ => page.offline = true,
                    }
                }
            });
        }
        let mut keep = accepted.into_iter();
        page.hits.retain_mut(|hit| {
            hit.latest_version = None;
            keep.next().unwrap_or(false)
        });
        self.http.check()?;
        Ok(page)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::NetworkMode;

    #[test]
    fn exact_version_and_loader_before_paint() {
        let mut hit = Hit {
            versions: Some(vec!["1.20.1".into()]),
            categories: Some(vec!["quilt".into()]),
            ..Default::default()
        };
        assert!(!declared(&hit, "mod", "1.20.1", "forge"));
        assert!(!declared(&hit, "modpack", "", ""));
        hit.categories.as_mut().unwrap().push("neoforge".into());
        assert!(declared(&hit, "modpack", "", ""));
        assert!(declared(&hit, "mod", "1.20.1", "neoforge"));
        for k in ["mod", "shader", "resourcepack", "datapack", "modpack"] {
            assert!(!declared(&hit, k, "1.20", ""));
            assert!(!declared(&hit, k, "1.20.10", ""));
        }
    }

    #[test]
    fn ambiguous_pairs_are_not_displayed_even_when_both_tags_match() {
        let dir = tempfile::tempdir().unwrap();
        let api = Api::snapshot(dir.path(), Default::default()).unwrap();
        let mut hit = Hit {
            id: "NoProof1".into(),
            project_type: "mod".into(),
            ..Default::default()
        };
        assert_eq!(api.accepted(&hit, "mod", "1.20.1", "forge", false), None);
        hit.versions = Some(vec!["1.20.1".into(), "1.21.1".into()]);
        hit.categories = Some(vec!["forge".into(), "fabric".into()]);
        assert_eq!(api.accepted(&hit, "mod", "1.20.1", "forge", false), None);
        let p = Search {
            hits: vec![hit.clone()],
            total: 1,
            offline: false,
        };
        let result = api.compatible(p, "mod", "1.20.1", "forge", false).unwrap();
        assert!(result.offline && result.hits.is_empty());
        hit.categories = Some(vec!["forge".into()]);
        assert_eq!(api.accepted(&hit, "mod", "1.20.1", "forge", false), None);
        hit.id = "AANobbMI".into();
        assert_ne!(
            api.accepted(&hit, "mod", "1.20.1", "forge", true),
            Some(true)
        );
    }

    #[test]
    fn zip_cards_require_a_non_alpha_release_with_one_exact_asset() {
        use super::super::ModFile;
        let game = "1.21.10";
        let id = "RightZip";
        for (kind, engine) in [
            ("datapack", "datapack"),
            ("shader", "iris"),
            ("resourcepack", "minecraft"),
        ] {
            let dir = tempfile::tempdir().unwrap();
            let api = Api::new(dir.path(), NetworkMode::Auto, Default::default()).unwrap();
            let hit = Hit {
                id: id.into(),
                latest_version: Some("Zip1010a".into()),
                categories: Some(vec![engine.into()]),
                versions: Some(vec![game.into()]),
                ..Default::default()
            };
            let good = Version {
                id: "Zip1010a".into(),
                project_id: id.into(),
                version_type: "beta".into(),
                game_versions: vec![game.into()],
                loaders: vec![engine.into()],
                files: vec![ModFile {
                    url: "https://cdn.modrinth.com/data/RightZip/versions/Zip1010a/pack.zip".into(),
                    filename: "pack.zip".into(),
                    size: 456,
                    sha512: "1".repeat(128),
                    primary: true,
                }],
                ..Default::default()
            };
            let shown = || api.accepted(&hit, kind, game, "", true) == Some(true);
            assert!(!shown());
            api.cache
                .store(endpoint("version/Zip1010a").as_str(), &good);
            assert!(shown(), "{kind}");
            let list = if kind == "datapack" {
                datapacks::list_url(game, id)
            } else {
                visual::list_url(id, game, 0)
            }
            .unwrap();
            let mut bad = vec![good.clone(); 7];
            bad[0].game_versions = vec!["1.21.4".into()];
            bad[1].loaders = vec!["fabric".into()];
            bad[2].version_type = "alpha".into();
            bad[3].files[0].sha512 = "0".into();
            bad[4].files[0].url = bad[4].files[0].url.replace(id, "OtherZip");
            bad[5].files.clear();
            bad[6].files.push(good.files[0].clone());
            api.cache.store(list.as_str(), &bad);
            assert!(!shown(), "{kind}");
            bad.push(good);
            api.cache.store(list.as_str(), &bad);
            assert!(shown(), "{kind}");
        }
    }
    #[test]
    fn bundled_zip_index_contains_only_scoped_public_release_ids() {
        let mut found = std::collections::HashSet::new();
        for row in include_str!("zip_releases.tsv").lines() {
            let mut fields = row.split('\t');
            let project = fields.next().unwrap();
            assert!(key(project).is_ok());
            let class = fields.next().unwrap();
            assert!(matches!(class, "shader" | "resourcepack" | "datapack"));
            assert!(key(fields.next().unwrap()).is_ok());
            let games = fields.next().unwrap().split_ascii_whitespace();
            assert_eq!(fields.next(), None);
            for game in games {
                if game == "1.21.10" {
                    found.insert(class);
                }
                assert!(zip_snapshot(project, class, game));
                assert!(!zip_snapshot(project, "mod", game));
            }
        }
        assert_eq!(found.len(), 3);
    }

    #[test]
    fn cached_empty_releases_suppress_fallback_cards() {
        let temp = tempfile::tempdir().unwrap();
        let api = Api::new(temp.path(), NetworkMode::Auto, Default::default()).unwrap();
        for kind in ["mod", "shader", "resourcepack", "datapack"] {
            let id = "Example9";
            let game = "1.20.1";
            let loader = if kind == "mod" { "fabric" } else { "" };
            let url = match kind {
                "mod" => versions_url(id, game, &[loader]),
                "datapack" => datapacks::list_url(game, id),
                _ => visual::list_url(id, game, 0),
            }
            .unwrap();
            api.cache.store(url.as_str(), &Vec::<Version>::new());
            let original = Search {
                hits: vec![Hit {
                    id: id.into(),
                    project_type: kind.into(),
                    ..Default::default()
                }],
                total: 1,
                offline: true,
            };
            for bundled in [false, true] {
                assert!(api
                    .compatible(original.clone(), kind, game, loader, bundled)
                    .unwrap()
                    .hits
                    .is_empty());
            }
        }
    }
}

/// Offline compiler. Input contains [kind, Modrinth v2 version] per line.
/// Stick to records already accepted by the launcher's own file selector.
/// This test never writes a project file. Inspect the output before replacing
/// zip_releases.tsv in a source release.
#[cfg(test)]
#[test]
#[ignore = "operator supplied snapshot input and output paths"]
fn compile_zip_proofs() {
    use std::{
        fs::File,
        io::{BufRead, BufReader},
    };
    let input = File::open(std::env::var_os("BH_ZIP_INPUT").unwrap()).unwrap();
    let mut out = std::collections::BTreeSet::new();
    for line in BufReader::new(input).lines() {
        let (kind, row): (String, Version) = serde_json::from_str(&line.unwrap()).unwrap();
        if !matches!(kind.as_str(), "datapack" | "resourcepack" | "shader")
            || key(&row.project_id).is_err()
        {
            continue;
        }
        let mut games = row
            .game_versions
            .iter()
            .filter(|game| {
                game.as_bytes().first().is_some_and(u8::is_ascii_digit)
                    && game.bytes().all(|b| b.is_ascii_digit() || b == b'.')
                    && automatic(&row, &row.project_id, game, "", &kind)
            })
            .map(String::as_str)
            .collect::<Vec<_>>();
        games.sort_unstable();
        games.dedup();
        if !games.is_empty() {
            out.insert(format!(
                "{}\t{}\t{}\t{}\n",
                row.project_id,
                kind,
                row.id,
                games.join(" ")
            ));
        }
    }
    assert!(!out.is_empty());
    eprintln!("{} verified ZIP releases", out.len());
    let mut dst = File::create_new(std::env::var_os("BH_ZIP_OUTPUT").unwrap()).unwrap();
    for row in out {
        std::io::Write::write_all(&mut dst, row.as_bytes()).unwrap();
    }
}
