//! New, empty profiles and a narrow repair of the R42 starter. One transaction per working set,
//! using the same resolver, descriptor inspection and journal as manual mods.
use super::{check, jar, journal, resolve, scan, Action, Work};
use crate::{disk, ensure_real, profiles, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha512};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

pub(super) const SODIUM: &str = "AANobbMI";
pub(super) const EMBEDDIUM: &str = "sk9rgfiA";
pub(super) const IRIS: &str = "YL57xq9U";
pub(super) const LITHIUM: &str = "gvQqBUqZ";
pub(super) const RUBIDIUM: &str = "4ZqxOvjD";
pub(super) const OCULUS: &str = "GchcoXML";
pub(super) const FABRIC_API: &str = "P7dR8mSH";
pub(super) const FERRITECORE: &str = "uXXizFIs";
pub(super) const MOD_MENU: &str = "mOgUt4GM";
pub(super) const MODERNFIX: &str = "nmDcB62a";
pub(super) fn is_optimizer(id: &str) -> bool {
    matches!(
        id,
        SODIUM
            | EMBEDDIUM
            | IRIS
            | LITHIUM
            | RUBIDIUM
            | OCULUS
            | FERRITECORE
            | MOD_MENU
            | MODERNFIX
    )
}

// Do not look up every project on every loader. Keep legacy alternatives
// for game versions without an eligible release of the preferred renderer.
fn candidates(loader: &str) -> &'static [&'static str] {
    match loader {
        "fabric" => &[FABRIC_API, SODIUM, IRIS, LITHIUM, FERRITECORE, MOD_MENU],
        "neoforge" => &[SODIUM, IRIS, LITHIUM, FERRITECORE, EMBEDDIUM, OCULUS],
        "forge" => &[EMBEDDIUM, OCULUS, FERRITECORE, MODERNFIX, RUBIDIUM],
        _ => &[],
    }
}

fn plans(has: &BTreeSet<&'static str>) -> Vec<Vec<&'static str>> {
    let mut options = vec![];
    for (engine, shader) in [(SODIUM, IRIS), (EMBEDDIUM, OCULUS), (RUBIDIUM, OCULUS)] {
        if !has.contains(engine) {
            continue;
        }
        let mut pair = vec![engine];
        if has.contains(shader) {
            pair.push(shader)
        }
        if has.contains(LITHIUM) {
            let mut full = pair.clone();
            full.push(LITHIUM);
            options.push(full)
        }
        options.push(pair);
    }
    for engine in [SODIUM, EMBEDDIUM, RUBIDIUM] {
        if !has.contains(engine) {
            continue;
        }
        for v in [vec![engine, LITHIUM], vec![engine]] {
            if v.iter().all(|k| has.contains(k)) && !options.contains(&v) {
                options.push(v)
            }
        }
    }
    if has.contains(LITHIUM) {
        options.push(vec![LITHIUM])
    }
    // Fabric API is a shared library, not a client-only optimization.
    // Always keep it in a compatible Fabric plan, including fallback plans.
    if has.contains(FABRIC_API) {
        for set in &mut options {
            set.push(FABRIC_API);
        }
        options.push(vec![FABRIC_API]);
    }
    // Try the complete set in one transaction. An incompatible auxiliary
    // project must not cost us a working renderer or shader loader. Try
    // utilities once per renderer family. Only the first choice gets the
    // two single-omission retries, capping full installs at 11 proposals.
    let extras: Vec<_> = [FERRITECORE, MOD_MENU, MODERNFIX]
        .into_iter()
        .filter(|p| has.contains(p))
        .collect();
    if extras.is_empty() {
        return options;
    }
    if options.is_empty() {
        options.push(vec![]);
    }
    let mut result = vec![];
    let mut engines = BTreeSet::new();
    for (index, core) in options.into_iter().enumerate() {
        let with = |mods: &[&'static str]| core.iter().chain(mods).copied().collect::<Vec<_>>();
        let new_engine = core
            .first()
            .is_some_and(|&id| matches!(id, SODIUM | EMBEDDIUM | RUBIDIUM) && engines.insert(id));
        if index == 0 || new_engine {
            result.push(with(&extras));
        }
        if index == 0 && extras.len() == 2 {
            for single in extras.chunks(1) {
                result.push(with(single));
            }
        }
        if !core.is_empty() {
            result.push(core);
        }
    }
    result
}

fn marker(id: &str) -> String {
    format!("bh4:starter:{id}")
}
pub(crate) fn starter_pending(data: &Path, p: &profiles::Profile) -> bool {
    profiles::open(data)
        .and_then(|db| profiles::setting(&db, &marker(&p.id)))
        .is_ok_and(|s| s.as_deref() == Some("pending"))
}

struct Optifine {
    game: &'static str,
    forge: &'static str,
    name: &'static str,
    size: u64,
    digest: &'static str,
}
fn pins() -> impl Iterator<Item = Optifine> {
    include_str!("optifine.sha512").lines().filter_map(|s| {
        let mut it = s.split_ascii_whitespace();
        Some(Optifine {
            game: it.next()?,
            forge: it.next()?,
            name: it.next()?,
            size: it.next()?.parse().ok()?,
            digest: it.next()?,
        })
    })
}
#[cfg(test)]
pub(super) fn is_optifine_hash(sha: &str) -> bool {
    sha.len() == 128 && pins().any(|p| p.digest == sha)
}
pub(super) fn optifine_meta(hash: &str) -> Option<jar::Meta> {
    let pin = pins().find(|p| p.digest == hash)?;
    Some(jar::Meta {
        id: "optifine".into(),
        name: "OptiFine".into(),
        version: pin
            .name
            .strip_prefix("OptiFine_")?
            .strip_suffix(".jar")?
            .into(),
        loader: "forge".into(),
        side: "client".into(),
        deps: vec![jar::Dep {
            id: "minecraft".into(),
            range: format!("={}", pin.game),
            kind: "required".into(),
        }],
        ..Default::default()
    })
}
impl Optifine {
    fn accepts(&self, forge: &str) -> bool {
        let min = self.forge.trim_start_matches('#');
        if !min.contains('.') {
            return forge
                .split('.')
                .next_back()
                .and_then(|s| s.parse::<u32>().ok())
                .zip(min.parse::<u32>().ok())
                .is_some_and(|(a, b)| a >= b);
        }
        let parts = |s: &str| {
            s.split('.')
                .map(str::parse::<u32>)
                .collect::<std::result::Result<Vec<_>, _>>()
                .ok()
        };
        parts(forge)
            .zip(parts(min))
            .is_some_and(|(a, b)| a.first() == b.first() && a >= b)
    }
}
impl Work<'_> {
    fn optifine(&self) -> Result<bool> {
        if self.p.loader != "forge" {
            return Ok(false);
        }
        let Some(pin) = pins().find(|p| p.game == self.p.version) else {
            return Ok(false);
        };
        let Some(forge) = self
            .p
            .loader_version
            .as_deref()
            .or_else(|| crate::forge::starter_pin(&self.p.version))
        else {
            return Ok(false);
        };
        if !pin.accepts(forge) {
            return Ok(false);
        }
        (self.stage)("Загружаем OptiFine с optifine.net", 0, pin.size);
        let bytes = self.api()?.optifine(pin.name, pin.size)?;
        if bytes.len() as u64 != pin.size || hex::encode(Sha512::digest(&bytes)) != pin.digest {
            return Err("Файл OptiFine не прошёл проверку SHA-512.".into());
        }
        let dir = self.root.join(".bh");
        ensure_real(&dir)?;
        std::fs::create_dir_all(&dir).map_err(disk)?;
        let staging = tempfile::Builder::new()
            .prefix("mod-preview-")
            .rand_bytes(24)
            .tempdir_in(dir)
            .map_err(disk)?;
        let src = staging.path().join(pin.name);
        std::fs::write(&src, bytes).map_err(disk)?;
        if !scan::snapshot(&self.root)?.is_empty() {
            return Err(scan::CHANGED.into());
        }
        check(&self.stop)?;
        journal::apply(
            &self.root,
            vec![Action::Add {
                src,
                name: pin.name.into(),
                sha512: pin.digest.into(),
            }],
        )?;
        Ok(true)
    }

    fn choose_starter(&self) -> Result<bool> {
        if !scan::snapshot(&self.root)?.is_empty() {
            return Ok(false);
        }
        let game = &self.p.version;
        let loader = &self.p.loader;
        let query = self.api()?.browse();
        let mut has = BTreeSet::new();
        let mut failure = None;
        (self.stage)("Подбираем оптимизацию для сборки", 0, 0);
        // Do not infer support from a project's name or the year the game
        // came out. Query the exact loader + game in parallel. An outage
        // while checking the shared API must not silently drop it from all
        // plans and mark first setup complete.
        let projects = candidates(loader);
        let check_project = |id: &'static str| -> Result<bool> {
            let rows = query.versions(id, game, loader)?;
            Ok(rows.iter().any(|v| {
                v.project_id == id
                    && v.version_type != "alpha"
                    && resolve::eligible(v, game, loader)
            }))
        };
        let availability = std::thread::scope(|scope| {
            #[cfg(test)]
            if super::api::fixture::active() {
                return projects
                    .iter()
                    .copied()
                    .map(check_project)
                    .collect::<Vec<_>>();
            }
            let tasks = projects
                .iter()
                .copied()
                .map(|id| {
                    let check = &check_project;
                    std::thread::Builder::new()
                        .name("bh-starter".into())
                        .spawn_scoped(scope, move || check(id))
                })
                .collect::<Vec<_>>();
            tasks
                .into_iter()
                .map(|t| {
                    t.map_err(disk).and_then(|thread| {
                        thread
                            .join()
                            .unwrap_or_else(|_| Err("Не удалось проверить мод.".into()))
                    })
                })
                .collect::<Vec<_>>()
        });
        for (id, result) in projects.iter().copied().zip(availability) {
            match result {
                Ok(true) => {
                    has.insert(id);
                }
                Ok(false) => {}
                Err(error) if id == FABRIC_API => return Err(error),
                Err(error) => failure = Some(error),
            }
        }
        let mut checked_optifine = false;
        for combo in plans(&has) {
            check(&self.stop)?;
            if combo
                .iter()
                .all(|&id| matches!(id, FABRIC_API | FERRITECORE | MOD_MENU | MODERNFIX))
            {
                // Do not finalize setup with just utilities after an outage.
                if failure.is_some() {
                    break;
                }
                // A pinned legacy renderer takes priority over utilities alone.
                if loader == "forge" && !checked_optifine {
                    checked_optifine = true;
                    if self.optifine()? {
                        return Ok(true);
                    }
                }
            }
            let roots = combo
                .iter()
                .map(|&p| (p.to_owned(), String::new()))
                .collect::<BTreeMap<_, _>>();
            match self.prepare_batch(&roots, &[], true) {
                Ok((Some(required), extra)) if extra.is_empty() => return required.apply(self),
                Err(e) => failure = Some(e),
                _ => {}
            }
        }
        check(&self.stop)?;
        if let Some(e) = failure {
            return Err(e);
        }
        if checked_optifine {
            Ok(false)
        } else {
            self.optifine()
        }
    }

    // A one-time, add-only migration for R42's complete Fabric starter.
    // Run before local launch diagnostics, never after agreeing on a mod
    // manifest for an invitation. No network lookup for a custom build.
    pub(crate) fn complete_fabric_starter(&self) -> Result<bool> {
        let key = marker(&self.p.id);
        if self.p.loader != "fabric" || profiles::load_key(self.data, &key)?.is_some() {
            return Ok(false);
        }
        check(&self.stop)?;
        super::recover(&self.root)?;
        let changed = self.add_missing_api()?;
        profiles::save_key(self.data, &key, "checked")?;
        Ok(changed)
    }

    fn add_missing_api(&self) -> Result<bool> {
        let original = [SODIUM, IRIS, LITHIUM].into_iter().collect::<BTreeSet<_>>();
        if scan::snapshot(&self.root)?.len() != original.len() {
            return Ok(false);
        }
        let (before, entries) =
            scan::Cache::open(self.data)?.scan(&self.root, self.p, &self.stop)?;
        let active = entries
            .iter()
            .filter(|e| e.enabled() && e.error.is_none())
            .filter_map(|e| e.origin.as_ref())
            .filter(|v| resolve::eligible(v, &self.p.version, "fabric"))
            .map(|v| v.project_id.as_str())
            .collect::<BTreeSet<_>>();
        if entries.len() != original.len()
            || active != original
            || entries
                .iter()
                .any(|e| e.has("fabric-api") || e.has("fabric"))
            || !journal::sole_install(&self.root, &entries)?
        {
            return Ok(false);
        }
        let dir = self.root.join("mods");
        for e in &entries {
            if scan::digest(&dir.join(&e.file), &self.stop)? != e.sha {
                return Err(scan::CHANGED.into());
            }
        }
        (self.stage)("Добавляем Fabric API", 0, 0);
        let roots = [(FABRIC_API.to_owned(), String::new())]
            .into_iter()
            .collect();
        let (required, extra) = self.prepare_required(&roots, &[])?;
        match required {
            Some(plan) if extra.is_empty() => plan.add_only(self, &before),
            _ => Ok(false),
        }
    }

    pub(crate) fn optimize(&self) -> Result<Value> {
        if !matches!(self.p.loader.as_str(), "forge" | "neoforge" | "fabric")
            || !starter_pending(self.data, self.p)
        {
            return Ok(json!({"changed":false}));
        }
        check(&self.stop)?;
        super::recover(&self.root)?;
        let changed = self.choose_starter()?;
        let db = profiles::open(self.data)?;
        db.execute(
            if self.p.loader == "fabric" {
                "UPDATE settings SET value='checked' WHERE key=?1 AND value='pending'"
            } else {
                "DELETE FROM settings WHERE key=?1 AND value='pending'"
            },
            [marker(&self.p.id)],
        )
        .map_err(|_| "Не удалось сохранить результат подбора модов.")?;
        Ok(json!({"changed":changed}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn starter_plans_are_exclusive_and_ordered() {
        let mut all = vec![];
        for (loader, primary) in [
            (
                "fabric",
                vec![SODIUM, IRIS, LITHIUM, FABRIC_API, FERRITECORE, MOD_MENU],
            ),
            ("neoforge", vec![SODIUM, IRIS, LITHIUM, FERRITECORE]),
            ("forge", vec![EMBEDDIUM, OCULUS, FERRITECORE, MODERNFIX]),
        ] {
            let choices = plans(&candidates(loader).iter().copied().collect());
            assert_eq!(choices[0], primary);
            assert!(choices.len() <= 11);
            assert_eq!(choices.len(), choices.iter().collect::<BTreeSet<_>>().len());
            assert!(choices.iter().all(|p| !p.is_empty()));
            all.extend(choices);
        }
        assert!(candidates("vanilla").is_empty());
        for p in &all {
            assert!(
                p.iter()
                    .filter(|&&id| matches!(id, SODIUM | EMBEDDIUM | RUBIDIUM))
                    .count()
                    <= 1
            );
            assert!(!p.contains(&IRIS) || p.contains(&SODIUM));
            assert!(!p.contains(&OCULUS) || p.contains(&EMBEDDIUM) || p.contains(&RUBIDIUM));
        }
        assert_eq!(
            plans(&[EMBEDDIUM, RUBIDIUM, OCULUS].into_iter().collect())[0],
            vec![EMBEDDIUM, OCULUS]
        );
        assert_eq!(
            plans(&[RUBIDIUM, OCULUS].into_iter().collect())[0],
            vec![RUBIDIUM, OCULUS]
        );
        assert!(plans(&[IRIS, OCULUS].into_iter().collect()).is_empty());
    }
    #[test]
    fn starter_last_resort_pins_are_strict() {
        assert!(pins().count() >= 20);
        let mut games = BTreeSet::new();
        for pin in pins() {
            assert!(games.insert(pin.game));
            assert!(is_optifine_hash(pin.digest));
            assert!(pin.digest.bytes().all(|c| c.is_ascii_hexdigit()));
            assert!(
                pin.name.starts_with("OptiFine_")
                    && pin.name.ends_with(".jar")
                    && crate::safe_part(pin.name)
            );
            assert_eq!(optifine_meta(pin.digest).unwrap().side, "client");
        }
        assert!(!is_optifine_hash(&"0".repeat(128)));
        let pin = pins().find(|p| p.game == "1.8.9").unwrap();
        assert!(pin.accepts("11.15.1.2318"));
        assert!(!pin.accepts("11.15.1.1901"));
    }
}
