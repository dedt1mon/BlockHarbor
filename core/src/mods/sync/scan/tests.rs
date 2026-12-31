use super::*;
use crate::{mods::journal::Action, NetworkMode};
use serde_json::json;
use std::io::{Cursor, Write};
use std::path::Path;
use std::sync::{atomic::Ordering, Arc};
use std::time::Instant;

fn fixture(loader: &str, run: impl FnOnce(&Work, &Path)) {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-4");
    let profile = Profile {
        id: uuid::Uuid::new_v4().simple().to_string(),
        name: "Приватное имя профиля".into(),
        loader: loader.into(),
        version: "1.20.1".into(),
        loader_version: None,
        favorite: false,
    };
    let work = Work {
        history: Default::default(),
        p: &profile,
        root: data.join("instances").join(&profile.id),
        data: &data,
        stop: Arc::new(AtomicBool::new(false)),
        mode: NetworkMode::Auto,
        stage: &|_, _, _| {},
    };
    let mods = work.root.join("mods");
    fs::create_dir_all(&mods).unwrap();
    run(&work, &mods);
}

fn archive(files: &[(&str, &[u8])]) -> Vec<u8> {
    let mut zip = zip::ZipWriter::new(Cursor::new(vec![]));
    for (name, bytes) in files {
        zip.start_file(*name, zip::write::SimpleFileOptions::default())
            .unwrap();
        zip.write_all(bytes).unwrap();
    }
    zip.finish().unwrap().into_inner()
}
fn fabric(id: &str, env: &str) -> Vec<u8> {
    archive(&[(
        "fabric.mod.json",
        json!({
            "schemaVersion":1,"id":id,"version":"1.0","environment":env
        })
        .to_string()
        .as_bytes(),
    )])
}

#[test]
fn nested_files_disabled_archives_and_private_paths() {
    fixture("fabric", |work, dir| {
        let sub = dir.join("1.20.1");
        fs::create_dir(&sub).unwrap();
        let data = fabric("tools", "client");
        fs::write(sub.join("Инструменты.ZIP"), &data).unwrap();
        fs::write(dir.join("off.jar.disabled"), fabric("off", "both")).unwrap();
        fs::write(dir.join("server.jar"), fabric("host", "server")).unwrap();
        fs::write(dir.join("options.txt"), "private").unwrap();
        let items = scan(work, false, false).unwrap();
        assert_eq!(items.len(), 3);
        assert_eq!(items[0].local.path, "mods/1.20.1/Инструменты.ZIP");
        assert_eq!(items[0].local.state, State::Active);
        assert_eq!(items[0].local.sha512, hex::encode(Sha512::digest(&data)));
        assert_eq!(items[0].sha1, hex::encode(Sha1::digest(&data)));
        assert_eq!(items[1].local.state, State::Disabled);
        assert_eq!(items, scan(work, false, true).unwrap());
        let manifest = build(work, &items, false).unwrap();
        assert_eq!(manifest.files.len(), 2);
        let client = manifest.files.iter().find(|f| f.mod_id == "tools").unwrap();
        assert_eq!((client.side, client.role), (Side::Client, Role::Optional));
        assert_eq!(manifest.files[1].side, Side::Server);
        assert!(manifest.files.iter().all(|f| f.sources.is_empty()));
        let serialized = serde_json::to_string(&manifest).unwrap();
        for secret in [
            "off.jar",
            "private",
            "BlockHarbor-4",
            &work.p.id,
            &work.p.name,
        ] {
            assert!(!serialized.contains(secret));
        }
        assert!(!work.data.join("modrinth.sqlite3").exists());
    });
}

#[test]
fn aliases_and_bundled_libraries_are_not_primary_mods() {
    fixture("fabric", |work, dir| {
        let child = fabric("library", "client");
        let desc=br#"{"schemaVersion":1,"id":"actual","version":"2.2","provides":["alias"],"jars":[{"file":"libs/lib.jar"}]}"#;
        let jar = archive(&[("fabric.mod.json", desc), ("libs/lib.jar", &child)]);
        fs::write(dir.join("bundle.jar"), jar).unwrap();
        let items = scan(work, false, false).unwrap();
        assert_eq!(items[0].local.ids, ["actual"]);
        assert_eq!(items[0].local.embedded, ["alias", "library"]);
        let manifest = build(work, &items, false).unwrap();
        assert_eq!(manifest.files.len(), 1);
        assert_eq!(manifest.files[0].side, Side::Both);
    });
}

#[test]
fn one_forge_archive_can_provide_multiple_ids_and_cached_sides_are_digest_specific() {
    fixture("forge", |work, dir| {
        let desc =
            b"[[mods]]\nmodId=\"alpha\"\nversion=\"1\"\n[[mods]]\nmodId=\"bravo\"\nversion=\"2\"\n";
        let file = dir.join("multi.jar");
        fs::write(&file, archive(&[("META-INF/mods.toml", desc)])).unwrap();
        let items = scan(work, false, false).unwrap();
        assert_eq!(items[0].local.ids, ["alpha", "bravo"]);
        assert_eq!(items[0].local.version, "1");
        assert_eq!(items[0].local.side, Side::Unknown);
        Index::open(work.data)
            .unwrap()
            .remember_sides(&[(&items[0].local.sha512, Side::Server)])
            .unwrap();
        assert_eq!(scan(work, false, true).unwrap()[0].local.side, Side::Server);
        fs::write(&file, fabric("another", "client")).unwrap();
        assert_eq!(
            scan(work, false, false).unwrap()[0].local.side,
            Side::Client
        );
    });
}

#[test]
fn host_rejects_an_overlap_between_secondary_and_primary_ids() {
    fixture("forge", |work, dir| {
        let desc =
            b"[[mods]]\nmodId=\"main\"\nversion=\"1\"\n[[mods]]\nmodId=\"shared\"\nversion=\"2\"\n";
        fs::write(
            dir.join("multi.jar"),
            archive(&[("META-INF/mods.toml", desc)]),
        )
        .unwrap();
        fs::write(dir.join("other.jar"), fabric("shared", "both")).unwrap();
        let items = scan(work, false, false).unwrap();
        assert!(build(work, &items, false).unwrap_err().contains("shared"));
    });
}

#[test]
fn fresh_inventory_bypasses_cached_hashes_and_metadata() {
    fixture("fabric", |work, dir| {
        fs::write(dir.join("cache.jar"), fabric("original", "both")).unwrap();
        let original = scan(work, false, false).unwrap();
        let db = crate::profiles::open(work.data).unwrap();
        db.execute(
            "UPDATE bh11_sync_index SET summary=replace(summary,?1,?2)",
            [&original[0].local.sha512, &"a".repeat(128)],
        )
        .unwrap();
        assert_eq!(scan(work, false, true).unwrap(), original);
        assert_eq!(scan(work, false, false).unwrap(), original);
        work.stop.store(true, Ordering::Release);
        assert!(scan(work, false, false).is_err());
    });
}

#[test]
fn broken_archive_is_visible_but_no_id_is_invented_for_export() {
    fixture("fabric", |work, dir| {
        fs::write(dir.join("valid.jar"), fabric("valid", "both")).unwrap();
        fs::write(dir.join("broken.jar"), b"not a zip").unwrap();
        let items = scan(work, false, false).unwrap();
        assert_eq!(items.len(), 2);
        assert!(items[0].local.ids.is_empty());
        assert_eq!(items[0].local.side, Side::Unknown);
        assert!(build(work, &items, false)
            .unwrap_err()
            .contains("broken.jar"));
    });
}

#[test]
fn guest_only_reads_matching_committed_trash_and_skips_tampering() {
    fixture("fabric", |work, dir| {
        fs::write(dir.join("wanted.jar"), fabric("wanted", "both")).unwrap();
        let host = build(work, &scan(work, false, false).unwrap(), false).unwrap();
        fs::write(dir.join("irrelevant.jar"), fabric("irrelevant", "both")).unwrap();
        journal::apply(
            &work.root,
            ["wanted.jar", "irrelevant.jar"]
                .into_iter()
                .map(|name| Action::Remove { name: name.into() })
                .collect(),
        )
        .unwrap();
        assert_eq!(scan(work, true, false).unwrap().len(), 2);
        let items = guest(work, &host, false).unwrap();
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].local.path, "trash/wanted.jar");
        assert_eq!(items[0].local.state, State::Trash);
        assert_eq!(guest(work, &host, true).unwrap(), items);
        fs::write(&items[0].path, fabric("tampered", "both")).unwrap();
        assert!(guest(work, &host, true).unwrap().is_empty());
    });
}

#[cfg(unix)]
#[test]
fn rejects_symlinked_folders_and_hardlinked_jars() {
    fixture("fabric", |work, dir| {
        let target = work.data.join("other");
        fs::create_dir(&target).unwrap();
        let file = target.join("outside.jar");
        fs::write(&file, fabric("outside", "both")).unwrap();
        std::os::unix::fs::symlink(&target, dir.join("alias")).unwrap();
        assert!(scan(work, false, false).is_err());
        fs::remove_file(dir.join("alias")).unwrap();
        fs::hard_link(file, dir.join("copy.jar")).unwrap();
        assert!(scan(work, false, true).is_err());
    });
}

#[test]
fn warm_inventory_of_three_hundred_mods() {
    fixture("fabric", |work, dir| {
        for i in 0..300 {
            fs::write(
                dir.join(format!("{i}.jar")),
                fabric(&format!("example{i}"), "both"),
            )
            .unwrap();
        }
        let items = scan(work, false, false).unwrap();
        let manifest = build(work, &items, false).unwrap();
        let start = Instant::now();
        let warm = guest(work, &manifest, false).unwrap();
        assert_eq!(warm, items);
        let locals: Vec<_> = warm.into_iter().map(|r| r.local).collect();
        let plan = bh_sync::diff(&manifest, &manifest.game, &locals).unwrap();
        assert!(plan.allowed);
        eprintln!(
            "Warm scan and comparison for 300 mods: {:?}",
            start.elapsed()
        );
    });
}

#[test]
#[ignore = "Live Modrinth hash lookup and verified release file in a temporary profile"]
fn live_sync_sources_for_renamed_mod() {
    fixture("forge", |work, dir| {
        let api = work.api().unwrap();
        let v = api.version("lH9KEmGA").unwrap();
        let file = v.files.iter().find(|f| f.primary).unwrap();
        api.download(file, &dir.join("Переименовано.jar")).unwrap();
        let items = scan(work, false, false).unwrap();
        assert_eq!(items[0].sha1, "7688bc34a0b222d65c0d7e1e959cc78bcb6eb989");
        let manifest = build(work, &items, true).unwrap();
        assert_eq!(manifest.files.len(), 1);
        assert_eq!(manifest.files[0].mod_id, "appleskin");
        assert_eq!(manifest.files[0].sources[0].url, file.url);
        assert_eq!(manifest.files[0].sources[0].version_id, "lH9KEmGA");
        let sides = api.sync_sides(BTreeSet::from(["EsAfCjCV"])).unwrap();
        assert!(sides.contains_key("EsAfCjCV"));
    });
}

#[test]
fn r42_private_client_differences_survive_ready_and_extras_are_rechecked() {
    use crate::mods::{coop_guest, coop_host, guest_report, join_report, verify_join, Session};
    fixture("fabric", |work, dir| {
        let shared = dir.join("base.jar");
        fs::write(&shared, fabric("base", "*")).unwrap();
        let hud = dir.join("hud.jar");
        fs::write(&hud, fabric("hud", "client")).unwrap();
        let server = dir.join("dedicated.jar");
        fs::write(&server, fabric("dedicated", "server")).unwrap();
        let wire = coop_host(work, false, false).unwrap();
        let list = bh_sync::parse(wire.as_bytes()).unwrap();
        assert_eq!(list.policy.extra_mods, "strict");
        // Even if a server-only file also exists on the host, the guest cannot load it.
        assert!(verify_join(work, &list).is_err());
        fs::remove_file(&server).unwrap();
        assert!(guest_report(work, &list).unwrap().is_empty());
        fs::remove_file(&hud).unwrap();
        fs::write(dir.join("map.jar"), fabric("map", "client")).unwrap();
        let mut session = Session::default();
        let first = coop_guest(work, &mut session, wire.clone()).unwrap();
        assert_eq!(first["plan"]["allowed"], true);
        assert_eq!(first["plan"]["canFix"], false);
        let token = first["token"].as_str().unwrap();
        fs::write(&server, fabric("extra_shared", "*")).unwrap();
        assert!(join_report(work, &mut session, token).is_err());
        let blocked = coop_guest(work, &mut session, wire.clone()).unwrap();
        assert_eq!(blocked["plan"]["allowed"], false);
        assert!(join_report(work, &mut session, blocked["token"].as_str().unwrap()).is_err());
        fs::remove_file(&server).unwrap();
        let ready = coop_guest(work, &mut session, wire.clone()).unwrap();
        let (verified, diff) =
            join_report(work, &mut session, ready["token"].as_str().unwrap()).unwrap();
        assert_eq!(verified, list);
        assert_eq!(diff.len(), 2);
        assert!(diff.contains(&json!({"id":"map","host":null,"guest":"1.0"})));
        assert!(diff.contains(&json!({"id":"hud","host":"1.0","guest":null})));
        fs::remove_file(&shared).unwrap();
        assert!(verify_join(work, &list).is_err());
        let missing = coop_guest(work, &mut session, wire).unwrap();
        assert_eq!(missing["plan"]["allowed"], false);
        assert_eq!(missing["plan"]["canFix"], false);
    });
}

#[test]
fn r42_cached_release_and_declared_optimization_are_bound_to_exact_bytes() {
    use crate::mods::{
        api::{ModFile, Version},
        coop_host,
        scan::Cache,
        verify_join,
    };
    fixture("forge", |work, dir| {
        let initial = bh_sync::parse(coop_host(work, false, false).unwrap().as_bytes()).unwrap();
        let file = dir.join("renamed.jar");
        fs::write(
            &file,
            archive(&[(
                "META-INF/mods.toml",
                b"[[mods]]\nmodId=\"embeddium\"\nversion=\"1\"\n",
            )]),
        )
        .unwrap();
        assert!(verify_join(work, &initial).is_err());
        let local = &scan(work, false, true).unwrap()[0].local;
        let cache = Cache::open(work.data).unwrap();
        let version = |id: &str| Version {
            id: "file1234".to_owned(),
            project_id: id.into(),
            files: vec![ModFile {
                size: local.size,
                sha512: local.sha512.clone(),
                url: format!(
                    "https://cdn.modrinth.com/data/{id}/versions/file1234/performance.jar"
                ),
                ..Default::default()
            }],
            ..Default::default()
        };
        cache.remember(&local.sha512, &version("project1")).unwrap();
        assert!(verify_join(work, &initial).is_err());
        let list = bh_sync::parse(coop_host(work, false, false).unwrap().as_bytes()).unwrap();
        assert_eq!(list.files[0].sources.len(), 1);
        assert_eq!(list.files[0].role, Role::Required);
        cache.remember(&local.sha512, &version("sk9rgfiA")).unwrap();
        verify_join(work, &initial).unwrap();
        let list = bh_sync::parse(coop_host(work, false, false).unwrap().as_bytes()).unwrap();
        assert_eq!(list.files[0].role, Role::Optional);
        assert!(list.files[0].sources.is_empty());
        fs::write(
            &file,
            archive(&[(
                "META-INF/mods.toml",
                b"[[mods]]\nmodId=\"embeddium\"\nversion=\"2\"\n",
            )]),
        )
        .unwrap();
        assert!(verify_join(work, &initial).is_err());
    });
}
