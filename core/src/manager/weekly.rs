//! Only append new Mojang releases. A downloaded list can never replace an
//! existing embedded pin or supply an arbitrary URL. Keep the last good cache.
mod updates;
use super::{auth, versions, Game, Manager};
use crate::{atomic_write, ensure_real, safe_part, Ctx, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;
use std::path::Path;
use std::sync::{atomic::AtomicBool, Arc, Mutex, OnceLock, RwLock};
use std::time::{SystemTime, UNIX_EPOCH};

const WEEK: u64 = 7 * 24 * 3600;
const LIMIT: u64 = 8 * 1024 * 1024;
const MANIFEST: &str = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json";
const BAD: &str = "Не удалось проверить список версий Minecraft.";
#[derive(Serialize, Deserialize, Default)]
struct Cache {
    checked: u64,
    entries: Vec<Value>,
}
static CATALOG: OnceLock<RwLock<Cache>> = OnceLock::new();
static CHECKING: Mutex<()> = Mutex::new(());
fn catalog() -> &'static RwLock<Cache> {
    CATALOG.get_or_init(|| RwLock::new(Cache::default()))
}
fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}
fn due(last: u64, time: u64) -> bool {
    last == 0 || last > time || time - last >= WEEK
}
fn validate(entry: &Value) -> Option<Game> {
    let id = entry.get("id")?.as_str()?;
    let sha = entry.get("sha1")?.as_str()?;
    let kind = entry.get("type")?.as_str()?;
    if !matches!(kind, "release" | "snapshot")
        || !safe_part(id)
        || id.len() > 90
        || !id
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-+".contains(&c))
        || sha.len() != 40
        || !sha.bytes().all(|c| c.is_ascii_hexdigit())
        || entry.get("url")?.as_str()?
            != format!("https://piston-meta.mojang.com/v1/packages/{sha}/{id}.json")
    {
        return None;
    }
    Some(Game {
        id: id.to_owned(),
        kind: kind.to_owned(),
    })
}
fn supplemental(list: &[Value], prior: &[Value]) -> Result<Vec<Value>> {
    let mut keys: HashSet<_> = versions()?
        .iter()
        .map(|g| g.id.to_ascii_lowercase())
        .collect();
    Ok(list
        .iter()
        .chain(prior)
        .filter_map(|v| {
            let game = validate(v)?;
            if !keys.insert(game.id.to_ascii_lowercase()) {
                return None;
            }
            Some(serde_json::json!({"id":game.id,"type":game.kind,"url":v["url"],"sha1":v["sha1"]}))
        })
        .take(4096)
        .collect())
}
pub(crate) fn entry(id: &str) -> Option<Value> {
    catalog()
        .read()
        .ok()?
        .entries
        .iter()
        .find(|r| r["id"] == id)
        .cloned()
}
pub(super) fn restore(root: &Path) {
    let file = root.join("minecraft-versions-v1.json");
    if ensure_real(&file).is_err()
        || !file
            .metadata()
            .is_ok_and(|m| m.is_file() && m.len() <= LIMIT)
    {
        return;
    }
    if let Some(mut value) = std::fs::read(&file)
        .ok()
        .and_then(|b| serde_json::from_slice::<Cache>(&b).ok())
    {
        if let Ok(entries) = supplemental(&value.entries, &[]) {
            if value.entries.len() != entries.len() {
                value.checked = 0;
            }
            value.entries = entries;
            if let Ok(mut state) = catalog().write() {
                *state = value;
            }
        }
    }
}

// A loader list is only an aid for manual selection. The installer always
// resolves pins and download checksums independently of this presentation cache.
#[derive(Serialize, Deserialize)]
struct Pins {
    checked: u64,
    choices: Vec<String>,
}
fn valid_versions(list: &[String]) -> bool {
    !list.is_empty() && list.len() <= 4096 && list.iter().all(|v| safe_part(v) && v.len() <= 128)
}
#[derive(Deserialize, Serialize)]
struct Preview {
    games: Vec<String>,
    choices: Vec<String>,
}

type Lists = std::collections::BTreeMap<String, Vec<Preview>>;

fn previews() -> &'static Lists {
    static LISTS: OnceLock<Lists> = OnceLock::new();
    LISTS.get_or_init(|| {
        let mut lists: Lists =
            serde_json::from_slice(include_bytes!("loader-preview.json")).unwrap_or_default();
        // Even when Fabric advertises a snapshot, its ID still has to be
        // accepted by our profile installer. In particular, some old
        // snapshots have spaces in their names and cannot form a safe URL.
        {
            let loader = "fabric";
            if let Some(groups) = lists.get_mut(loader) {
                for group in groups {
                    group.games.retain(|game| crate::fabric::token(game));
                }
            }
        }
        lists
    })
}

fn bundled(game: &str, loader: &str) -> Option<&'static [String]> {
    previews()
        .get(loader)?
        .iter()
        .find(|group| group.games.iter().any(|g| g == game))
        .map(|group| group.choices.as_slice())
}

fn saved_list(root: &Path, game: &str, loader: &str) -> Result<(std::path::PathBuf, Option<Pins>)> {
    let path = root
        .join("loader-lists")
        .join(loader)
        .join(format!("{game}.json"));
    ensure_real(&path)?;
    let saved = if path
        .metadata()
        .is_ok_and(|m| m.is_file() && m.len() <= 1024 * 1024)
    {
        std::fs::read(&path)
            .ok()
            .and_then(|b| serde_json::from_slice::<Pins>(&b).ok())
            .filter(|s| valid_versions(&s.choices))
    } else {
        None
    };
    Ok((path, saved))
}

impl Manager {
    /// One local IPC supplies the Minecraft picker and all three loader lists.
    /// A shared list (Fabric) crosses the bridge only once. Never infer
    /// availability of *new* games from a snapshot built before their release.
    pub fn editor_catalog(&self) -> Result<Value> {
        let games = self.game_versions(false)?;
        Ok(serde_json::json!({
            "versions": games,
            "bundledCount": versions()?.len(),
            "loaders": previews(),
        }))
    }

    /// Display only. Avoid setting up a network client, interrupting a pending lookup,
    /// or treating the preview as a new seven-day cache entry.
    pub fn loader_preview(&self, game: &str, loader: &str) -> Result<Vec<String>> {
        super::known(game)?;
        if !matches!(loader, "forge" | "neoforge" | "fabric") {
            return Ok(Vec::new());
        }
        let (_, cached) = saved_list(&self.data.join("game"), game, loader)?;
        Ok(cached
            .map(|p| p.choices)
            .unwrap_or_else(|| bundled(game, loader).unwrap_or_default().to_vec()))
    }
}

/// A weekly cache hit should not require Windows proxy discovery or a TLS client.
pub(super) fn fresh_loader(root: &Path, game: &str, loader: &str) -> Result<Option<Vec<String>>> {
    if !matches!(loader, "forge" | "neoforge" | "fabric") {
        return Ok(None);
    }
    let (_, saved) = saved_list(root, game, loader)?;
    Ok(saved.filter(|p| !due(p.checked, now())).map(|p| p.choices))
}

pub(super) fn loader_versions(ctx: &Ctx, game: &str, loader: &str) -> Result<Vec<String>> {
    if !matches!(loader, "forge" | "neoforge" | "fabric") {
        return super::choices(ctx, game, loader);
    }
    let (path, saved) = saved_list(&ctx.root, game, loader)?;
    if let Some(value) = &saved {
        if !due(value.checked, now()) {
            return Ok(value.choices.clone());
        }
    }
    match super::choices(ctx, game, loader) {
        Ok(choices) => {
            ctx.check()?;
            if valid_versions(&choices) {
                let value = Pins {
                    checked: now(),
                    choices: choices.clone(),
                };
                if let Ok(bytes) = serde_json::to_vec(&value) {
                    let _ = atomic_write(&path, &bytes);
                }
            }
            Ok(choices)
        }
        Err(err) => {
            ctx.check()?;
            saved.map(|s| s.choices).ok_or(err)
        }
    }
}

impl Manager {
    fn refresh_games(&self) -> Result<()> {
        let _guard = CHECKING.try_lock().map_err(|_| BAD)?;
        let time = now();
        if !due(catalog().read().map_err(|_| BAD)?.checked, time) {
            return Ok(());
        }
        let ctx = Ctx::with_network(
            self.data.join("game"),
            Arc::new(AtomicBool::new(false)),
            auth::network(&self.data)?,
            |_, _, _| {},
        )?;
        let root: Value =
            serde_json::from_slice(&ctx.bytes(MANIFEST, LIMIT as usize)?).map_err(|_| BAD)?;
        let rows = root["versions"].as_array().ok_or(BAD)?;
        let release = root["latest"]["release"].as_str().ok_or(BAD)?;
        if rows.len() < 100
            || !rows
                .iter()
                .any(|v| validate(v).is_some_and(|g| g.id == release && g.kind == "release"))
        {
            return Err(BAD.into());
        }
        let entries = supplemental(rows, &catalog().read().map_err(|_| BAD)?.entries)?;
        let cache = Cache {
            checked: time,
            entries,
        };
        atomic_write(
            &self.data.join("minecraft-versions-v1.json"),
            &serde_json::to_vec(&cache).map_err(|_| BAD)?,
        )?;
        *catalog().write().map_err(|_| BAD)? = cache;
        Ok(())
    }
    pub fn game_versions(&self, refresh: bool) -> Result<Vec<Game>> {
        if refresh {
            let _ = self.refresh_games();
        }
        let mut merged: Vec<Game> = catalog()
            .read()
            .map_err(|_| BAD)?
            .entries
            .iter()
            .filter_map(validate)
            .collect();
        merged.extend_from_slice(versions()?);
        Ok(merged)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    // Generate only from the same filtered Rust data used for installation
    // previews. No local cache, download URLs or user entries go into the UI.
    #[test]
    fn bundled_editor_preview_matches_rust() {
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("../desktop/ui/editor-preview.js");
        let data = serde_json::json!({
            "versions": versions().unwrap(),
            "bundledCount": versions().unwrap().len(),
            "loaders": previews(),
        });
        let prefix = "// Generated by bundled_editor_preview_matches_rust.\nfunction bundledEditorPreview() { return ";
        let suffix = "; }\n";
        if std::env::var("BH_WRITE_EDITOR_PREVIEW").as_deref() == Ok("1") {
            std::fs::write(&path, format!("{prefix}{data}{suffix}")).unwrap();
        }
        let src = std::fs::read_to_string(path).unwrap().replace("\r\n", "\n");
        let body = src
            .strip_prefix(prefix)
            .unwrap()
            .strip_suffix(suffix)
            .unwrap();
        assert!(body.len() < 160 * 1024);
        let saved: Value = serde_json::from_str(body).unwrap();
        assert!(saved == data, "Use BH_WRITE_EDITOR_PREVIEW=1 cargo test -p bh_core bundled_editor_preview_matches_rust");
    }

    #[test]
    fn editor_index_is_local_compact_and_covers_only_the_pinned_catalog() {
        let temp = tempfile::tempdir().unwrap();
        let manager = Manager::open(temp.path().join("BlockHarbor-4")).unwrap();
        let catalog = manager.editor_catalog().unwrap();
        let rows = catalog["versions"].as_array().unwrap();
        let count = catalog["bundledCount"].as_u64().unwrap() as usize;
        assert_eq!(count, versions().unwrap().len());
        assert!(rows[rows.len() - count..]
            .iter()
            .zip(versions().unwrap())
            .all(|(item, game)| item["id"] == game.id));
        assert!(serde_json::to_vec(&catalog).unwrap().len() < 160 * 1024);
        for id in ["fabric", "neoforge"] {
            assert!(bundled("1.8", id).is_none());
            assert!(bundled("1.21.1", id).is_some());
        }
        let forge = bundled("1.8", "forge").unwrap();
        assert_eq!(forge, ["11.14.4.1563"]);
        assert!(crate::forge::pinned("1.8", "forge", &forge[0]));
        assert!(bundled("1.14 Pre-Release 1", "fabric").is_none());
        assert!(bundled("1.20.1", "neoforge").is_none());
        assert!(bundled("1.20.2", "neoforge").is_some());
        for list in previews().values() {
            let mut ids = HashSet::new();
            for group in list {
                assert!(valid_versions(&group.choices));
                assert!(group.games.iter().all(|game| ids.insert(game)));
            }
        }
    }

    #[test]
    fn preview_contains_manual_choices_before_network_access() {
        for (engine, game) in [
            ("forge", "1.20.1"),
            ("neoforge", "1.21.1"),
            ("fabric", "1.20.1"),
        ] {
            let options = bundled(game, engine).unwrap();
            assert!(options.len() > 5 && valid_versions(options));
        }
        assert!(bundled("1.20.1", "neoforge").is_none());
        assert!(bundled("../1.20.1", "fabric").is_none());
        assert!(bundled("1.20.1", "custom").is_none());
        let lists: std::collections::BTreeMap<String, Vec<Preview>> =
            serde_json::from_slice(include_bytes!("loader-preview.json")).unwrap();
        for list in lists.values().flatten() {
            assert!(valid_versions(&list.choices));
            assert!(list
                .games
                .iter()
                .all(|game| super::super::known(game).is_ok()));
        }
    }

    #[test]
    fn fast_list_only_uses_valid_current_choices() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let file = root.join("loader-lists/forge/1.20.1.json");
        std::fs::create_dir_all(file.parent().unwrap()).unwrap();
        let check = || fresh_loader(root, "1.20.1", "forge").unwrap();
        let write = |checked, choice: &str| {
            let item = Pins {
                checked,
                choices: vec![choice.to_owned()],
            };
            std::fs::write(&file, serde_json::to_vec(&item).unwrap()).unwrap();
        };
        assert_eq!(check(), None);
        write(now(), "47.4.0");
        assert_eq!(check(), Some(vec!["47.4.0".to_owned()]));
        write(now() - WEEK, "47.4.0");
        assert_eq!(check(), None);
        write(now(), "../bad");
        assert_eq!(check(), None);
    }

    #[test]
    fn checks_weekly_and_recovers_after_clock_reset() {
        assert!(!due(100, 100 + WEEK - 1));
        assert!(due(100, 100 + WEEK));
        assert!(due(100, 99));
        assert!(due(0, 0));
    }
    #[test]
    fn supplements_only_new_official_content_addressed_entries() {
        let entry = |id: &str| {
            let hash = "a".repeat(40);
            serde_json::json!({"id":id,"type":"release","sha1":hash,
                "url":format!("https://piston-meta.mojang.com/v1/packages/{hash}/{id}.json")})
        };
        let mut bad = entry("27.0");
        bad["url"] = "https://example.org/a.json".into();
        let data = supplemental(
            &[entry("1.20.1"), bad, entry("../other"), entry("test-99")],
            &[entry("test-99"), entry("test-98")],
        )
        .unwrap();
        assert_eq!(data, vec![entry("test-99"), entry("test-98")]);
    }
}
