use super::*;
use std::fs;

fn entry() -> Value {
    serde_json::from_str(include_str!("../starter.json")).unwrap()
}
fn feed(row: Value, version: u32) -> Vec<u8> {
    serde_json::to_vec(&json!({"schema":1,"revision":version,"maps":[row]})).unwrap()
}
#[test]
fn invalid_rows_are_rejected_as_a_unit() {
    assert!(parse(&feed(entry(), 1)).is_ok());
    for (field, value) in [
        ("tag", json!("../v2")),
        ("asset", json!("file://map.zip")),
        ("asset", json!("%2e.zip")),
        ("url", json!("https://example.invalid")),
        ("name", json!("NUL")),
        ("name", json!("a/b")),
        ("tag", json!("x?test")),
        ("size", json!(0)),
        ("size", json!(536870913)),
        ("sha512", json!("a".repeat(127))),
        ("category", json!("other")),
        ("games", json!(["1.12.2", "1.12.2"])),
        ("games", json!(["latest"])),
        ("author", json!("")),
        ("icon", json!(STANDARD.encode("<svg/>"))),
        ("icon", json!(STANDARD.encode([0; 32769]))),
        ("main", json!("folder/level.dat")),
    ] {
        let mut row = entry();
        row[field] = value;
        assert!(parse(&feed(row, 1)).is_err(), "{field}");
    }
    let mut other = entry();
    other["name"] = json!(starter().name.to_uppercase());
    assert!(parse(
        &serde_json::to_vec(&json!({"schema":1,"revision":1,"maps":[entry(),other]})).unwrap()
    )
    .is_err());
    assert!(parse(&feed(entry(), 0)).is_err());
    assert!(parse(&vec![0; MAX + 1]).is_err());
}
#[test]
fn no_rollback_or_cache_damage_when_update_fails() {
    let dir = tempfile::tempdir().unwrap();
    let cache = dir.path().join("cache/last.json");
    let source = Source {
        cache: cache.clone(),
        preview: Some(dir.path().into()),
    };
    let path = dir.path().join("Repository/catalog-v1.json");
    atomic_write(&path, &feed(entry(), 2)).unwrap();
    assert!(source.update(NetworkMode::Auto).unwrap());
    assert!(!source.update(NetworkMode::Auto).unwrap());
    assert!(!source.accept(&feed(entry(), 1)).unwrap());
    assert!(source.accept(b"[broken").is_err());
    fs::remove_file(path).unwrap();
    assert!(source.update(NetworkMode::Auto).is_err());
    assert_eq!(fs::read(cache).unwrap(), feed(entry(), 2));
    assert!(source.accept(&feed(entry(), 3)).unwrap());
    assert_eq!(source.load().unwrap().revision, 3);
}
#[test]
fn no_duplicate_or_change_during_install() {
    super::super::super::tests::fixture(|work, root| {
        let base = catalog()
            .iter()
            .find(|m| m.compatible(&work.p.version))
            .unwrap();
        let count = super::super::library(work).unwrap()["catalog"]
            .as_array()
            .unwrap()
            .len();
        let mut row = entry();
        row["games"] = json!([work.p.version]);
        row["name"] = json!(base.name);
        let source = Source::new(work.data);
        assert!(source.accept(&feed(row, 7)).unwrap());
        let shelf = super::super::library(work).unwrap();
        let rows = shelf["catalog"].as_array().unwrap();
        assert_eq!(rows.len(), count);
        assert_eq!(shelf["revision"], 7);
        assert_eq!(
            rows.iter()
                .filter(|v| v["project"] == base.name && v["key"] == starter().sha512)
                .count(),
            1
        );
        assert_eq!(
            install_selected(work, &base.name, &base.sha512).unwrap_err(),
            STALE
        );
        assert!(install_selected(work, "unknown", &starter().sha512).is_err());
        assert!(!root.join("saves").exists());
    })
}
#[test]
fn altered_archive_and_repeat_catalog_install_are_blocked_but_manual_import_is_allowed() {
    super::super::super::tests::fixture(|work, root| {
        let source = Source {
            cache: work.data.join("cache.json"),
            preview: Some(work.data.into()),
        };
        let row = starter();
        let zip = work.data.join("Releases").join(&row.tag).join(&row.asset);
        let mut bytes = include_bytes!("../skyblock-8170478.zip").to_vec();
        bytes[20] ^= 1;
        atomic_write(&zip, &bytes).unwrap();
        assert!(install_release(work, &source, row).is_err());
        assert!(!root.join("saves").exists());
        bytes[20] ^= 1;
        atomic_write(&zip, &bytes).unwrap();
        let first = install_release(work, &source, row).unwrap();
        assert_eq!(first["mapKey"], row.sha512);
        std::fs::remove_file(&zip).unwrap();
        assert_eq!(install_release(work, &source, row).unwrap_err(), super::super::DUPLICATE);
        atomic_write(&zip, &bytes).unwrap();
        let second = super::super::import(work, &zip).unwrap();
        assert_eq!(second["mapKey"], row.sha512);
        assert_ne!(first["folder"], second["folder"]);
        for id in [first, second] {
            let world = root.join("saves").join(id["folder"].as_str().unwrap());
            assert!(world.join("level.dat").is_file());
            assert!(world.join("region").is_dir());
            assert!(!world.join("session.lock").exists());
        }
    })
}
#[test]
fn scoped_release_urls_and_typed_ipc() {
    let from = Url::parse(&format!("{RELEASES}/maps-r1/world.zip")).unwrap();
    for (target, expected) in [
        (
            "https://release-assets.githubusercontent.com/github-production-release-asset/123/a",
            true,
        ),
        ("https://raw.githubusercontent.com/test/file", false),
        ("https://github.com/a/b", false),
        (
            "https://release-assets.githubusercontent.com/unrelated",
            false,
        ),
        ("https://example.com/github-production-release-asset", false),
    ] {
        assert_eq!(
            release_redirect(&from, &Url::parse(target).unwrap()),
            expected
        );
    }
    let raw =
        json!({"action":"downloadCatalogMap","project":"My map","key":"abc","url":"file:///fake"});
    assert!(serde_json::from_value::<crate::worlds::Op>(raw).is_err());
    for raw in [
        json!({"action":"refreshMaps"}),
        json!({"action":"downloadCatalogMap","project":"Example","key":"abc"}),
    ] {
        assert!(serde_json::from_value::<crate::worlds::Op>(raw)
            .unwrap()
            .permitted(true)
            .is_ok());
    }
}

#[test]
#[ignore = "requires the local TLS server from core/tests/github_https.py"]
fn local_https_feed() {
    let port = std::env::var("BH_GITHUB_TLS_PORT")
        .unwrap()
        .parse::<u16>()
        .unwrap();
    let route = Route::pinned(true, None).unwrap();
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .unwrap();
    let fetch = |file: &str| {
        let url = Url::parse(&format!("https://127.0.0.1:{port}/{file}")).unwrap();
        rt.block_on(fetch_manifest(&route, &url))
    };
    if std::env::var_os("BH_TEST_UNTRUSTED").is_some() {
        assert!(fetch("catalog-v1.json").is_err());
        return;
    }
    let temp = tempfile::tempdir().unwrap();
    let store = Source::new(temp.path());
    let body = fetch("catalog-v1.json").unwrap();
    assert!(store.accept(&body).unwrap());
    assert!(!store.accept(&body).unwrap());
    assert!(store
        .accept(&fetch("older").unwrap())
        .is_ok_and(|updated| !updated));
    assert!(store.accept(&fetch("malformed").unwrap()).is_err());
    for path in ["redirect", "large", "missing", "broken"] {
        assert!(fetch(path).is_err())
    }
    assert_eq!(store.load().unwrap().revision, 9);
}

#[test]
fn shipped_feed_covers_all_pinned_maps_and_matches_loader() {
    assert_eq!(
        bundled_bytes(),
        include_bytes!("../blockharbor-v1.json").as_slice(),
        "run python tools/pack_world_catalog.py"
    );
    let feed = builtin();
    assert_eq!(feed.revision, 2);
    let mut digests = HashSet::new();
    let mut pairs = HashSet::new();
    let mut projects = HashSet::new();
    let mut versions = HashSet::new();
    for m in &feed.maps {
        assert!(digests.insert(&m.sha512));
        assert!(m.icon.is_some());
        projects.insert(&m.name);
        let required = if let Some(p) = m.pin() {
            assert_eq!((&m.games, &m.name), (&p.games, &p.name));
            assert_eq!(
                m.asset,
                format!("cf-{}-{}.zip", p.source.unwrap(), p.file.unwrap())
            );
            p.loader.as_deref()
        } else {
            assert_eq!(starter().sha512, m.sha512);
            None
        };
        for game in &m.games {
            assert!(pairs.insert((&m.name, game)));
            versions.insert(game);
            for loader in ["forge", "vanilla", "fabric", "neoforge"] {
                assert_eq!(
                    m.eligible(game, loader),
                    required.is_none_or(|wanted| loader == wanted)
                );
            }
        }
        assert!(!m.eligible("0.0.0", "forge"));
    }
    assert!(catalog()
        .iter()
        .filter(|v| v.file.is_some())
        .all(|v| digests.contains(&v.sha512)));
    assert_eq!(
        (digests.len(), projects.len(), versions.len(), pairs.len()),
        (162, 101, 94, 1033)
    );
}

#[test]
fn previous_public_snapshot_cannot_mask_embedded_catalog() {
    let dir = tempfile::tempdir().unwrap();
    let source = Source {
        cache: dir.path().join("public.json"),
        preview: None,
    };
    atomic_write(&source.cache, &feed(entry(), 1)).unwrap();
    assert!(source.active().is_none());
    assert!(!source.accept(&feed(entry(), 1)).unwrap());
    assert!(source.accept(&feed(entry(), 2)).unwrap());
    assert_eq!(source.active().unwrap().revision, 2);
}

#[test]
fn multi_world_selection_is_only_available_for_pinned_bytes() {
    let row = builtin()
        .maps
        .iter()
        .find(|m| m.name == "One Chunk")
        .unwrap();
    let original = row.pin().unwrap();
    assert_eq!(
        original.root_for("1.21.4"),
        Some("One Chunk 1.3/One Chunk/level.dat")
    );
    assert_eq!(original.root_for("26.3"), Some("One Chunk 1.3/level.dat"));
    let mut other: Entry = serde_json::from_value(entry()).unwrap();
    other.size = row.size;
    other.name.clone_from(&row.name);
    assert!(other.pin().is_none());
}

#[test]
fn map_requirements_follow_active_descriptors_across_add_disable_and_remove() {
    use std::io::Write;
    super::super::super::tests::fixture(|w, root| {
        let mut profile = w.p.clone();
        profile.loader = "forge".into();
        profile.version = "1.20.1".into();
        let work = Work {
            p: &profile,
            history: w.history.clone(),
            stop: w.stop.clone(),
            ..*w
        };
        let first = builtin()
            .maps
            .iter()
            .find(|m| {
                m.eligible("1.20.1", "forge")
                    && m.pin()
                        .is_some_and(|p| p.required_mod() == Some("Reign of Nether"))
            })
            .unwrap();
        let count = || {
            let entries = super::super::shelf(&work);
            let rows = entries["catalog"].as_array().unwrap();
            assert!(rows.iter().any(|row| row["project"]
                .as_str()
                .is_some_and(|p| p.starts_with("BedWars Map"))));
            rows.iter()
                .filter(|row| row["requiresMod"] == "Reign of Nether")
                .count()
        };
        assert_eq!(count(), 0);
        let mods = root.join("mods");
        fs::create_dir_all(&mods).unwrap();
        let path = mods.join("unknown-name.jar");
        let mut zip = zip::ZipWriter::new(fs::File::create(&path).unwrap());
        zip.start_file(
            "META-INF/mods.toml",
            zip::write::SimpleFileOptions::default(),
        )
        .unwrap();
        zip.write_all(
            br#"modLoader="javafml"
loaderVersion="[47,)"
license="MIT"
[[mods]]
modId="reignofnether"
version="1.0.0"
displayName="Reign of Nether"
"#,
        )
        .unwrap();
        drop(zip.finish().unwrap());
        assert_eq!(count(), 26);
        let off = mods.join("unknown-name.jar.disabled");
        fs::rename(&path, &off).unwrap();
        assert_eq!(count(), 0);
        assert_eq!(
            install_selected(&work, &first.name, &first.sha512).unwrap_err(),
            STALE
        );
        assert!(!root.join("saves").exists());
        fs::rename(&off, &path).unwrap();
        assert_eq!(count(), 26);
        fs::remove_file(path).unwrap();
        assert_eq!(count(), 0);
    });
}

#[test]
fn legacy_download_map_rejects_missing_required_mod_before_http() {
    super::super::super::tests::fixture(|w, root| {
        let mut profile = w.p.clone();
        profile.loader = "forge".into();
        profile.version = "1.20.1".into();
        let work = Work {
            p: &profile,
            history: w.history.clone(),
            stop: w.stop.clone(),
            ..*w
        };
        let map = catalog()
            .iter()
            .find(|m| m.allows("1.20.1", "forge") && m.required_mod() == Some("Reign of Nether"))
            .unwrap();
        let op = serde_json::from_value::<crate::worlds::Op>(
            json!({"action":"downloadMap","project":map.name}),
        )
        .unwrap();
        assert_eq!(
            work.execute(op, &mut None, false).unwrap_err(),
            super::super::INCOMPATIBLE
        );
        assert!(!root.join("saves").exists());
    });
}
