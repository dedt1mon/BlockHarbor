use crate::{Ctx, Result};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::sync::OnceLock;

const FORGE: &str = "https://maven.minecraftforge.net/net/minecraftforge/forge";
const PROMOS: &str =
    "https://files.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json";
const NEOFORGE: &str = "https://maven.neoforged.net/releases/net/neoforged/neoforge";

// Snapshot of Forge promotions, both official Maven indexes and installer SHA-1
// sidecars, checked against the actual JARs on 2026-12-20. The first entry
// for each game is the recommended (or newest stable) release at build time.
type Snapshot = BTreeMap<String, BTreeMap<String, Vec<Pin>>>;
#[derive(Deserialize)]
pub(super) struct Pin {
    pub version: String,
    pub sha1: String,
}

pub(super) fn pins(game: &str, loader: &str) -> &'static [Pin] {
    static DATA: OnceLock<Snapshot> = OnceLock::new();
    DATA.get_or_init(|| serde_json::from_slice(include_bytes!("catalog.json")).unwrap_or_default())
        .get(loader)
        .and_then(|games| games.get(game))
        .map_or(&[], Vec::as_slice)
}

pub(super) fn checksum(game: &str, loader: &str, version: &str) -> Option<&'static str> {
    pins(game, loader)
        .iter()
        .find(|p| p.version == version)
        .map(|p| p.sha1.as_str())
}

#[derive(Deserialize)]
struct Metadata {
    versioning: Versioning,
}
#[derive(Deserialize)]
struct Versioning {
    versions: Releases,
}
#[derive(Deserialize)]
struct Releases {
    version: Vec<String>,
}

fn numbers(value: &str) -> Option<Vec<u32>> {
    if value.len() > 48 || !value.bytes().all(|b| b.is_ascii_digit() || b == b'.') {
        return None;
    }
    value.split('.').map(|s| s.parse().ok()).collect()
}

fn repository(game: &str, loader: &str) -> Result<&'static str> {
    let v = numbers(game).unwrap_or_default();
    let supported = match v.as_slice() {
        [1, 12, 2] => true,
        [1, minor] | [1, minor, _] => *minor >= 13,
        [major, _] | [major, _, _] => *major >= 26,
        _ => false,
    };
    if supported {
        match loader {
            "forge" => return Ok(FORGE),
            "neoforge" if v[0] >= 26 || (v[1] >= 21 || (v[1] == 20 && v.get(2) >= Some(&2))) => {
                return Ok(NEOFORGE)
            }
            _ => {}
        }
    }
    Err(format!(
        "Для Minecraft {game} эта версия загрузчика не поддерживается"
    ))
}

fn compatible(game: &str, loader: &str, pin: &str) -> bool {
    let Some(v) = numbers(pin) else { return false };
    if loader == "forge" {
        return matches!(v.len(), 3 | 4)
            && (game != "1.12.2" || matches!(v.as_slice(), [14, 23, 5, build] if *build >= 2859));
    }
    let Some(mc) = numbers(game) else {
        return false;
    };
    // NeoForge 21.1.x targets 1.21.1. From MC 26.1 on the major number is retained.
    match mc.as_slice() {
        [1, minor] => matches!(v.as_slice(), [m,0,_] if m == minor),
        [1, minor, patch] => matches!(v.as_slice(), [m,p,_] if m == minor && p == patch),
        [major, minor] => matches!(v.as_slice(), [y,m,0,_] if y == major && m == minor),
        [major, minor, patch] => {
            matches!(v.as_slice(), [y,m,p,_] if y == major && m == minor && p == patch)
        }
        _ => false,
    }
}

// Group an official index once instead of downloading it once per Minecraft
// release. Reuse exactly the installation rules and reject partial indexes.
fn picker_releases(xml: &[u8], loader: &str) -> Result<BTreeMap<String, Vec<String>>> {
    let bad = "Не удалось проверить публикации Maven.";
    let mut groups: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let data: Metadata = quick_xml::de::from_reader(xml).map_err(|_| bad)?;
    for item in &data.versioning.versions.version {
        let (game, pin) = if loader == "forge" {
            let Some((id, v)) = item.split_once('-') else {
                continue;
            };
            (id.to_owned(), v)
        } else {
            let Some(parts) = numbers(item) else { continue };
            let id = match parts.as_slice() {
                [a, 0, _] => format!("1.{a}"),
                [a, b, _] => format!("1.{a}.{b}"),
                [a, b, 0, _] => format!("{a}.{b}"),
                [a, b, c, _] => format!("{a}.{b}.{c}"),
                _ => continue,
            };
            (id, item.as_str())
        };
        if repository(&game, loader).is_ok() && compatible(&game, loader, pin) {
            groups.entry(game).or_default().push(pin.to_owned());
        }
    }
    if groups.len() < 5 || !groups.contains_key("1.21.1") {
        return Err(bad.into());
    }
    for list in groups.values_mut() {
        list.sort_by_cached_key(|s| std::cmp::Reverse(numbers(s)));
        list.dedup();
    }
    Ok(groups)
}

pub(crate) fn picker(ctx: &Ctx, loader: &str) -> Result<BTreeMap<String, Vec<String>>> {
    let repo = repository("1.21.1", loader)?;
    picker_releases(
        &ctx.bytes(&format!("{repo}/maven-metadata.xml"), 4 * 1024 * 1024)?,
        loader,
    )
}

fn releases(
    xml: &[u8],
    game: &str,
    loader: &str,
    recommended: Option<&str>,
) -> Result<Vec<String>> {
    let data: Metadata = quick_xml::de::from_reader(xml)
        .map_err(|_| "Публикации Maven загрузчика недоступны".to_string())?;
    let prefix = format!("{game}-");
    let mut list: Vec<String> = data
        .versioning
        .versions
        .version
        .iter()
        .filter_map(|s| {
            if loader == "forge" {
                s.strip_prefix(&prefix)
            } else {
                Some(s.as_str())
            }
        })
        .filter(|s| compatible(game, loader, s))
        .map(String::from)
        .collect();
    list.sort_by_cached_key(|s| std::cmp::Reverse((recommended == Some(s.as_str()), numbers(s))));
    list.dedup();
    Ok(list)
}

fn online(ctx: &Ctx, game: &str, loader: &str) -> Result<Vec<String>> {
    let repo = repository(game, loader)?;
    let xml = ctx.bytes(&format!("{repo}/maven-metadata.xml"), 4 * 1024 * 1024)?;
    let promos = if loader == "forge" {
        ctx.json(PROMOS).ok()
    } else {
        None
    };
    ctx.check()?;
    let recommended = promos
        .as_ref()
        .and_then(|v| v["promos"][format!("{game}-recommended")].as_str());
    releases(&xml, game, loader, recommended)
}

fn with_snapshot(online: Result<Vec<String>>, game: &str, loader: &str) -> Result<Vec<String>> {
    if online.as_ref().is_ok_and(|v| !v.is_empty()) || pins(game, loader).is_empty() {
        return online;
    }
    Ok(pins(game, loader)
        .iter()
        .map(|p| p.version.clone())
        .collect())
}

pub fn versions(ctx: &Ctx, game: &str, loader: &str) -> Result<Vec<String>> {
    let remote = online(ctx, game, loader);
    ctx.check()?;
    with_snapshot(remote, game, loader)
}

pub(super) fn installer(game: &str, loader: &str, pin: &str) -> Result<(String, String)> {
    let repo = repository(game, loader)?;
    if !compatible(game, loader, pin) {
        return Err(format!("Некорректная версия {loader} для Minecraft {game}"));
    }
    let (release, id) =
        if loader == "forge" && game == "1.20.3" && matches!(pin, "49.0.1" | "49.0.2") {
            // These two installers omit the final dash in both installer and version IDs.
            (format!("{game}-{pin}"), format!("{game}-forge{pin}"))
        } else if loader == "forge" {
            (format!("{game}-{pin}"), format!("{game}-forge-{pin}"))
        } else {
            (pin.to_owned(), format!("neoforge-{pin}"))
        };
    Ok((
        format!("{repo}/{release}/{loader}-{release}-installer.jar"),
        id,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn picker_groups_exact_releases_and_rejects_partial_or_beta_data() {
        let make = |items: &[&str]| {
            format!(
            "<metadata><versioning><versions><version>{}</version></versions></versioning></metadata>",
            items.join("</version><version>"))
        };
        let data = make(&[
            "21.1.1",
            "21.1.3",
            "21.2.1",
            "26.1.0.4",
            "26.1.2.7",
            "26.3.2.8",
            "26.4.0.1-beta",
        ]);
        let neo = picker_releases(data.as_bytes(), "neoforge").unwrap();
        assert_eq!(neo["1.21.1"], ["21.1.3", "21.1.1"]);
        assert_eq!(neo["26.1"], ["26.1.0.4"]);
        assert_eq!(neo["26.1.2"], ["26.1.2.7"]);
        assert!(!neo.contains_key("26.4"));
        assert!(picker_releases(make(&["21.1.1"]).as_bytes(), "neoforge").is_err());
        let data = make(&[
            "1.21.1-52.1.3",
            "1.21.2-52.1.4",
            "1.21.3-52.1.5",
            "1.21.5-52.1.3",
            "1.21.4-52.1.4",
            "1.8-11.14.4.1563",
        ]);
        let forge = picker_releases(data.as_bytes(), "forge").unwrap();
        assert_eq!(forge["1.21.1"], ["52.1.3"]);
        // Legacy releases are independently pinned and never replaced.
        assert!(!forge.contains_key("1.8"));
    }

    #[test]
    fn snapshot_keeps_verified_versions_for_exact_game() {
        assert_eq!(
            with_snapshot(Err("TLS".into()), "1.20.1", "forge").unwrap()[0],
            "47.4.32"
        );
        assert_eq!(
            with_snapshot(Ok(vec![]), "1.21.1", "neoforge").unwrap()[0],
            "21.1.268"
        );
        assert!(with_snapshot(Err("TLS".into()), "1.20.1", "neoforge").is_err());
        assert_eq!(
            with_snapshot(Ok(vec!["47.5.0".into()]), "1.20.1", "forge").unwrap(),
            ["47.5.0"]
        );
        assert_eq!(
            checksum("1.20.1", "forge", "47.4.32"),
            Some("f0cc7ca229a7df939e17357ebf8078401879bd29")
        );
        assert!(checksum("1.20.2", "forge", "47.4.32").is_none());
        assert!(checksum("1.20.1", "forge", "999.999.999").is_none());
        assert_eq!(
            installer("1.20.3", "forge", "49.0.2").unwrap().1,
            "1.20.3-forge49.0.2"
        );
    }

    #[test]
    fn every_snapshot_pin_has_a_valid_installer_and_checksum() {
        let all: Snapshot = serde_json::from_slice(include_bytes!("catalog.json")).unwrap();
        for (loader, games) in all {
            for (game, builds) in games {
                assert!(!builds.is_empty());
                let mut seen = std::collections::BTreeSet::new();
                for p in builds {
                    assert!(seen.insert(p.version.clone()));
                    let (url, id) = installer(&game, &loader, &p.version).unwrap();
                    assert!(url.ends_with("-installer.jar") && crate::safe_part(&id));
                    assert_eq!(super::super::hash(&p.sha1).unwrap(), p.sha1);
                }
            }
        }
    }

    #[test]
    fn auto_picks_recommended_and_never_ignores_cancellation() {
        let temp = tempfile::tempdir().unwrap();
        let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
        let ctx = Ctx::with_progress(temp.path().into(), stop.clone(), |_, _, _| {}).unwrap();
        for (g, v) in [
            ("1.7.10", "10.13.4.1614"),
            ("1.12.2", "14.23.5.2859"),
            ("1.16.5", "36.2.34"),
            ("1.20.1", "47.4.32"),
            ("1.21.1", "52.1.22"),
        ] {
            assert_eq!(super::super::recommended(&ctx, g, "forge").unwrap(), v);
            assert!(super::super::pinned(g, "forge", v));
        }
        stop.store(true, std::sync::atomic::Ordering::Release);
        assert!(super::super::recommended(&ctx, "1.20.1", "forge").is_err());
        assert!(super::super::versions(&ctx, "1.20.1", "forge").is_err());
    }
    #[test]
    fn exact_game_and_stable_first() {
        let xml = br#"<metadata><versioning><versions>
         <version>1.20.1-47.4.8</version><version>1.20.1-47.4.10</version>
         <version>1.20.1-47.4.12-beta</version><version>1.20.1-47.3.8</version>
         <version>1.20.11-47.5.0</version><version>1.20.1-47.4.8</version>
        </versions></versioning></metadata>"#;
        assert_eq!(
            releases(xml, "1.20.1", "forge", Some("47.3.8")).unwrap(),
            ["47.3.8", "47.4.10", "47.4.8"]
        );
        assert_eq!(
            releases(xml, "1.20.1", "forge", None).unwrap()[0],
            "47.4.10"
        );
    }
    #[test]
    fn known_release_conventions() {
        assert!(installer("1.12.1", "forge", "14.22.1.2478").is_err());
        assert!(installer("1.12.2", "forge", "14.23.5.2847").is_err());
        assert!(installer("1.12.2", "forge", "14.23.5.2859").is_ok());
        assert!(installer("1.21.1", "neoforge", "21.1.268").is_ok());
        assert!(installer("1.21.1", "neoforge", "21.10.268").is_err());
        assert!(installer("1.21", "neoforge", "21.0.100").is_ok());
        assert!(installer("26.1", "neoforge", "26.1.0.10").is_ok());
        assert!(installer("26.1.2", "neoforge", "26.1.2.130").is_ok());
        assert!(installer("1.20.1", "neoforge", "20.1.1").is_err());
        assert!(installer("1.20.1", "forge", "47.4.32/../x").is_err());
        assert!(installer("1.20.1", "forge", "47.4.32")
            .unwrap()
            .0
            .ends_with("/1.20.1-47.4.32/forge-1.20.1-47.4.32-installer.jar"));
    }
}
