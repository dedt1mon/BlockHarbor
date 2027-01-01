use super::*;
use crate::{manager::Manager, profiles::importing::Import};
use std::io::Write;
use zip::{write::SimpleFileOptions, ZipWriter};

fn fixture() -> (tempfile::TempDir, PathBuf, Arc<Manager>) {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("Новая папка").join("BlockHarbor-4");
    let service = Manager::open(data.clone()).unwrap();
    (tmp, data, service)
}
fn work(data: &Path) -> Work<'_> {
    Work {
        history: Default::default(),
        data,
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    }
}
fn write_archive(path: &Path, entries: &[(&str, &str)]) {
    let mut zip = ZipWriter::new(fs::File::create(path).unwrap());
    for (name, content) in entries {
        zip.start_file(*name, SimpleFileOptions::default()).unwrap();
        zip.write_all(content.as_bytes()).unwrap();
    }
    zip.finish().unwrap();
}
fn launch_import(token: &str) -> Op {
    Op::Import {
        token: token.to_string(),
        name: "Тестовая копия".into(),
        optional: false,
    }
}
const LEGACY: &str = r#"{"format":"BlockHarbor","formatVersion":1,"name":"Сборка","minecraft":"1.20.1","loader":"forge","loaderVersion":"47.4.32"}"#;
const INDEX: &str = r#"{"formatVersion":1,"game":"minecraft","versionId":"7","name":"Сборка","dependencies":{"minecraft":"1.20.1","fabric-loader":"0.16.0"},"files":[]}"#;

#[test]
fn ipc_never_accepts_paths_urls_or_a_free_form_install() {
    for op in [
        json!({"action":"local","path":"C:\\unapproved.zip"}),
        json!({"action":"catalog","project":"a","version":"b","url":"https://example.org/a.mrpack"}),
        json!({"action":"import","token":"x","name":"a","optional":false,"id":"forged"}),
        json!({"action":"export","id":"a","config":false,"dest":"D:\\x.zip"}),
        json!({"action":"export","id":"a"}),
        json!({"action":"raw"}),
    ] {
        assert!(serde_json::from_value::<Op>(op).is_err());
    }
}
#[test]
fn export_then_reimport_new_instance_with_unicode_and_no_personal_data() {
    let (tmp, data, m) = fixture();
    let w = work(&data);
    let mut p = profiles::state(&data).unwrap().profiles.remove(0);
    p.loader_version = Some("47.4.32".into());
    let src = data.join("instances").join(&p.id);
    for rel in [
        "mods/мод.jar.disabled",
        "mods/мод2.jar",
        "resourcepacks/снег.zip",
        "shaderpacks/night.zip",
        "shaderpacks/Осенние тени.zip.disabled",
        "resourcepacks/Старая тема.zip.disabled",
        "config/settings.toml",
        "config/accounts.json",
        "logs/latest.log",
        "saves/мир/level.dat",
        "config/custom.json",
        "servers.dat",
        "options.txt",
        ".bh/history.json",
    ] {
        let file = src.join(rel);
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(
            file,
            match rel {
                "config/custom.json" => r#"{"accessToken":"private-example"}"#,
                "options.txt" => {
                    "lastServer:private-example\nresourcePacks:[\"vanilla\",\"file/снег.zip\"]"
                }
                _ => rel,
            },
        )
        .unwrap();
    }
    let out = tmp.path().join("Зима.zip");
    w.export(&p, true, &out).unwrap();
    let snapshot = fs::read(&out).unwrap();
    assert!(!snapshot.windows(15).any(|s| s == b"private-example"));
    assert!(w.export(&p, false, &out).is_err());
    assert_eq!(snapshot, fs::read(&out).unwrap());
    for dest in [
        data.join("test.zip"),
        src.join("mods/other.zip"),
        tmp.path().join("bad.cmd"),
    ] {
        assert!(w.export(&p, false, &dest).is_err());
        assert!(!dest.exists());
    }
    let mut slot = None;
    let v = w.preview(out.clone(), None, &mut slot).unwrap();
    let token = v["token"].as_str().unwrap();
    assert_eq!(v["pin"], "47.4.32");
    assert_eq!(v["format"], "zip");
    assert!(!v.to_string().contains("Зима.zip"));
    assert!(w
        .execute(launch_import("unknown"), &mut slot, None)
        .is_err());
    let reply = w.execute(launch_import(token), &mut slot, None).unwrap();
    assert!(w.execute(launch_import(token), &mut slot, None).is_err());
    let state = m.library(None).unwrap();
    assert_eq!(state.profiles.len(), 2);
    assert_eq!(state.active, reply["id"]);
    assert_ne!(p.id, state.active);
    let root = data.join("instances").join(&state.active);
    for rel in [
        "mods/мод.jar.disabled",
        "mods/мод2.jar",
        "resourcepacks/снег.zip",
        "shaderpacks/night.zip",
        "shaderpacks/Осенние тени.zip.disabled",
        "resourcepacks/Старая тема.zip.disabled",
        "config/settings.toml",
    ] {
        assert_eq!(
            fs::read(src.join(rel)).unwrap(),
            fs::read(root.join(rel)).unwrap()
        );
    }
    assert_eq!(
        fs::read_to_string(root.join("options.txt")).unwrap(),
        "resourcePacks:[\"vanilla\",\"file/снег.zip\"]\n"
    );
    for rel in [
        "config/custom.json",
        "saves",
        "servers.dat",
        "logs",
        ".bh",
        "config/accounts.json",
        "bh-install.json",
        ".bh-import-owner",
    ] {
        assert!(!root.join(rel).exists(), "{rel}");
    }
    let out = tmp.path().join("Без настроек.zip");
    w.export(&p, false, &out).unwrap();
    let ar = Archive::open(&out).unwrap();
    assert!(!ar.entries().iter().any(|e| e.name.starts_with("config/")));
    drop(m);
    let m = Manager::open(data).unwrap();
    assert_eq!(m.library(None).unwrap().active, state.active);
}

#[test]
fn preview_guards_replacement_expiry_and_ambiguous_format() {
    let (tmp, data, m) = fixture();
    let w = work(&data);
    let mut pending = None;
    let file = tmp.path().join("v.zip");
    for invalid in [
        vec![("blockharbor.json", LEGACY), ("modrinth.index.json", INDEX)],
        vec![("manifest.json", "{}")],
        vec![(
            "modrinth.index.json",
            r#"{"game":"minecraft","name":"a","versionId":"7","formatVersion":1,"files":[],"dependencies":{"minecraft":"invalid"}}"#,
        )],
    ] {
        write_archive(&file, &invalid);
        assert!(w.preview(file.clone(), None, &mut pending).is_err());
    }
    write_archive(&file, &[("blockharbor.json", LEGACY)]);
    assert!(w
        .preview(file.clone(), Some(&"0".repeat(128)), &mut pending)
        .is_err());
    let v = w.preview(file.clone(), None, &mut pending).unwrap();
    let token = v["token"].as_str().unwrap();
    write_archive(&file, &[("modrinth.index.json", INDEX)]);
    assert_eq!(
        w.execute(launch_import(token), &mut pending, None)
            .unwrap_err(),
        CHANGED
    );
    pending.as_mut().unwrap().expires = Instant::now();
    assert_eq!(
        w.execute(launch_import(token), &mut pending, None)
            .unwrap_err(),
        EXPIRED
    );
    assert!(pending.is_none());
    assert_eq!(m.library(None).unwrap().profiles.len(), 1);
}

#[test]
fn zip_import_reuses_verified_name_once_and_never_overwrites_namesakes() {
    let (tmp, data, m) = fixture();
    let w = work(&data);
    let src = tmp.path().join("Same.ZIP");
    let mut slot = None;
    let mut ids = Vec::new();
    for bytes in ["first", "second"] {
        write_archive(&src, &[("blockharbor.json", LEGACY), ("mods/fixture.jar", bytes)]);
        let plan = w.execute(Op::Local { path: Some(src.clone()) }, &mut slot, None).unwrap();
        assert_eq!(plan["chooseOptional"], false);
        let token = plan["token"].as_str().unwrap();
        let op = Op::Import {
            token: token.into(),
            name: plan["name"].as_str().unwrap().into(),
            optional: false,
        };
        let reply = w.execute(op, &mut slot, None).unwrap();
        assert!(w.execute(launch_import(token), &mut slot, None).is_err());
        ids.push(reply["id"].as_str().unwrap().to_owned());
    }
    assert_ne!(ids[0], ids[1]);
    assert_eq!(m.library(None).unwrap().profiles.len(), 3);
    for (id, expected) in ids.iter().zip(["first", "second"]) {
        assert_eq!(fs::read_to_string(data.join("instances").join(id).join("mods/fixture.jar")).unwrap(), expected);
    }
}

#[test]
fn d8_same_zip_and_verified_catalog_archive_install_into_separate_instances() {
    use sha2::{Digest, Sha512};
    for catalog in [false, true] {
        let (tmp, data, m) = fixture();
        let w = work(&data);
        let path = tmp.path().join(if catalog { "same.mrpack" } else { "same.zip" });
        if catalog {
            write_archive(&path, &[
                ("modrinth.index.json", INDEX),
                ("overrides/mods/fixture.jar", "payload"),
            ]);
        } else {
            write_archive(&path, &[("blockharbor.json", LEGACY), ("mods/fixture.jar", "payload")]);
        }
        let sha = hex::encode(Sha512::digest(fs::read(&path).unwrap()));
        let mut ids = std::collections::HashSet::new();
        let mut original = None;
        for name in ["Сборка", "Сборка (1)", "Сборка (2)", "Сборка (3)"] {
            let mut pending = None;
            let plan = if catalog {
                // Enter at the catalog's verified-archive boundary, offline.
                let plan = w.preview(path.clone(), Some(&sha), &mut pending).unwrap();
                pending.as_mut().unwrap().catalog = Some(("project1".into(), "version1".into()));
                plan
            } else {
                w.execute(Op::Local { path: Some(path.clone()) }, &mut pending, None).unwrap()
            };
            let install = Op::Import {
                token: plan["token"].as_str().unwrap().into(),
                name: plan["name"].as_str().unwrap().into(),
                optional: false,
            };
            let reply = w.execute(install, &mut pending, None).unwrap();
            let id = reply["id"].as_str().unwrap();
            assert!(ids.insert(id.to_owned()));
            assert_eq!(reply["name"], name);
            let profile = profiles::get(&data, id).unwrap();
            assert_eq!(profile.name, name);
            let root = data.join("instances").join(id);
            assert_eq!(fs::read(root.join("mods/fixture.jar")).unwrap(), b"payload");
            assert!(!root.join("saves/fixture").exists());
            if original.is_none() {
                fs::create_dir_all(root.join("saves/fixture")).unwrap();
                fs::write(root.join("saves/fixture/level.dat"), b"world").unwrap();
                fs::write(root.join("options.txt"), b"custom").unwrap();
                fs::write(root.join("mods/fixture.jar"), b"changed").unwrap();
                original = Some((profile, root));
            }
        }
        let (profile, root) = original.unwrap();
        assert_eq!(profiles::get(&data, &profile.id).unwrap(), profile);
        assert_eq!(fs::read(root.join("saves/fixture/level.dat")).unwrap(), b"world");
        assert_eq!(fs::read(root.join("options.txt")).unwrap(), b"custom");
        assert_eq!(fs::read(root.join("mods/fixture.jar")).unwrap(), b"changed");
        assert_eq!(m.library(None).unwrap().profiles.len(), 5);
    }
}

#[test]
fn cancelled_import_and_export_publish_nothing_and_allow_retry() {
    let (tmp, data, m) = fixture();
    let mut w = work(&data);
    let before = profiles::state(&data).unwrap();
    let src = tmp.path().join("pack.mrpack");
    write_archive(
        &src,
        &[
            ("modrinth.index.json", INDEX),
            ("overrides/config/a.json", "{}"),
            ("overrides/mods/b.jar", "payload"),
        ],
    );
    let mut slot = None;
    let v = w.preview(src, None, &mut slot).unwrap();
    let token = v["token"].as_str().unwrap();
    let stop = w.stop.clone();
    let cancel = |stage: &str, _: u64, _: u64| {
        if stage.contains("Распаковываем") || stage.contains("Проверяем готовый ZIP")
        {
            stop.store(true, Ordering::Release)
        }
    };
    w.stage = &cancel;
    assert!(w.execute(launch_import(token), &mut slot, None).is_err());
    assert_eq!(before, profiles::state(&data).unwrap());
    assert_eq!(fs::read_dir(data.join(".bh-import")).unwrap().count(), 0);
    assert_eq!(fs::read_dir(data.join("instances")).unwrap().count(), 1);
    stop.store(false, Ordering::Release);
    let out = tmp.path().join("dest.zip");
    assert!(w.export(&before.profiles[0], false, &out).is_err());
    assert!(!out.exists());
    assert!(!fs::read_dir(tmp.path()).unwrap().any(|e| e
        .unwrap()
        .path()
        .extension()
        .is_some_and(|ext| ext == "part")));
    w.stage = &|_, _, _| {};
    stop.store(false, Ordering::Release);
    w.execute(launch_import(token), &mut slot, None).unwrap();
    assert_eq!(m.library(None).unwrap().profiles.len(), 2);
}

#[test]
fn crash_recovery_cleans_uncommitted_stage_or_moved_folder_only() {
    for moved in [false, true] {
        let (_tmp, data, m) = fixture();
        let state = profiles::state(&data).unwrap();
        let stage = Import::begin(&data).unwrap();
        fs::write(stage.root.join("partial"), "unpublished").unwrap();
        if moved {
            fs::rename(
                &stage.root,
                data.join("instances").join(stage.root.file_name().unwrap()),
            )
            .unwrap();
        }
        let other = data.join(".bh-import/other");
        fs::write(&other, "keep").unwrap();
        std::mem::forget(stage);
        drop(m);
        let _m = Manager::open(data.clone()).unwrap();
        assert_eq!(state, profiles::state(&data).unwrap());
        assert_eq!(fs::read_dir(data.join("instances")).unwrap().count(), 1);
        assert_eq!(fs::read_dir(data.join(".bh-import")).unwrap().count(), 1);
        assert_eq!(fs::read_to_string(other).unwrap(), "keep");
    }
}

#[test]
#[ignore = "Live Modrinth public API and CDN, no game launch or account required"]
fn live_catalog_import() {
    let (_tmp, data, m) = fixture();
    let old = m.library(None).unwrap().active;
    let preview = m
        .packs(Op::Catalog {
            project: "1KVo5zza".into(),
            version: "N276l2ON".into(),
        })
        .unwrap();
    assert_eq!(preview["format"], "mrpack");
    assert_eq!(preview["version"], "1.21.1");
    assert_eq!(preview["loader"], "fabric");
    assert_eq!(preview["pin"], "0.19.3");
    assert!(preview["files"].as_u64().unwrap() >= 48);
    assert_eq!(m.library(None).unwrap().active, old);
    let token = preview["token"].as_str().unwrap();
    let id = m
        .packs(Op::Import {
            token: token.into(),
            name: "Тест Fabulously Optimized".into(),
            optional: true,
        })
        .unwrap();
    assert!(m.packs(launch_import(token)).is_err());
    let lib = m.library(None).unwrap();
    assert_eq!(lib.active, id["id"]);
    assert_eq!(lib.profiles.len(), 2);
    let p = profiles::get(&data, &lib.active).unwrap();
    let root = data.join("instances").join(&p.id);
    let mods = fs::read_dir(root.join("mods")).unwrap().count();
    eprintln!(
        "{} files, {} bytes, {} mods",
        preview["files"], preview["bytes"], mods
    );
    assert_eq!(mods, 48);
    let ctx = crate::Ctx::new(data.join("game")).unwrap();
    crate::fabric::install(&ctx, &p.version, &p.loader, p.loader_version.as_deref()).unwrap();
    fs::write(root.join("bh-install.json"), "{}").unwrap();
    let findings = m.mods(&p.id, crate::mods::Op::Check {}).unwrap();
    eprintln!("Loader-aware diagnosis: {findings}");
    assert!(!findings.to_string().contains("mixinextras"));
    fs::remove_file(root.join("bh-install.json")).unwrap();
    assert!(!m.progress().running);
    let out = data.parent().unwrap().join("Fabulously Optimized.zip");
    let w = work(&data);
    w.export(&p, true, &out).unwrap();
    let mut pending = None;
    let v = w.preview(out, None, &mut pending).unwrap();
    let imported = w
        .execute(
            launch_import(v["token"].as_str().unwrap()),
            &mut pending,
            None,
        )
        .unwrap();
    let copied = data
        .join("instances")
        .join(imported["id"].as_str().unwrap())
        .join("mods");
    for f in fs::read_dir(root.join("mods")).unwrap().flatten() {
        assert_eq!(
            fs::read(f.path()).unwrap(),
            fs::read(copied.join(f.file_name())).unwrap()
        );
    }
    assert_eq!(m.library(None).unwrap().profiles.len(), 3);
}

fn example_path() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("docs/BlockHarbor-Dev10-Check.mrpack")
}

#[test]
fn bundled_update_example_previews_an_isolated_two_mod_profile() {
    let (_tmp, data, m) = fixture();
    let w = work(&data);
    let active = m.library(None).unwrap().active;
    let mut slot = None;
    let preview = w.preview(example_path(), None, &mut slot).unwrap();
    assert_eq!(preview["format"], "mrpack");
    assert_eq!(preview["loader"], "forge");
    assert_eq!(preview["version"], "1.20.1");
    assert_eq!(preview["pin"], "47.4.32");
    assert_eq!(preview["files"], 2);
    assert_eq!(m.library(None).unwrap().active, active);
}

#[test]
#[ignore = "Live Modrinth download, update and rollback of the exact bundled .mrpack"]
fn live_dev10_example_import_update_and_rollback() {
    use crate::mods::Op as Mod;
    let (_tmp, data, m) = fixture();
    let w = work(&data);
    let mut slot = None;
    let preview = w.preview(example_path(), None, &mut slot).unwrap();
    let import = w
        .execute(
            launch_import(preview["token"].as_str().unwrap()),
            &mut slot,
            None,
        )
        .unwrap();
    let id = import["id"].as_str().unwrap();
    let dir = data.join("instances").join(id).join("mods");
    let snapshot = || {
        fs::read_dir(&dir)
            .unwrap()
            .map(|file| {
                let file = file.unwrap();
                (file.file_name(), fs::read(file.path()).unwrap())
            })
            .collect::<std::collections::BTreeMap<_, _>>()
    };
    let original = snapshot();
    assert_eq!(original.len(), 2);
    let scan = m
        .mods(
            id,
            Mod::Updates {
                beta: false,
                alpha: false,
            },
        )
        .unwrap();
    let items = scan["items"].as_array().unwrap();
    assert_eq!(items.len(), 2, "{scan}");
    let files = items
        .iter()
        .map(|v| v["file"].as_str().unwrap().into())
        .collect();
    let plan = m
        .mods(
            id,
            Mod::PlanUpdates {
                token: scan["token"].as_str().unwrap().into(),
                files,
            },
        )
        .unwrap();
    assert_eq!(plan["blocked"], false, "{plan}");
    assert_eq!(plan["updates"].as_array().unwrap().len(), 2);
    assert_eq!(snapshot(), original);
    let list = m
        .mods(
            id,
            Mod::Confirm {
                token: plan["token"].as_str().unwrap().into(),
            },
        )
        .unwrap();
    assert_ne!(snapshot(), original);
    let token = list["rollback"]["token"].as_str().unwrap().into();
    drop(m);
    let reopened = Manager::open(data.clone()).unwrap();
    assert_eq!(reopened.library(None).unwrap().active, id);
    reopened.mods(id, Mod::Rollback { token }).unwrap();
    assert_eq!(snapshot(), original);
}

#[test]
#[ignore = "Imports the Dev 11 guest, checks both official releases and undoes the entire sync"]
fn live_dev11_bundled_sync_then_undo() {
    use crate::mods::Op as Mod;
    let (_tmp, data, m) = fixture();
    let w = work(&data);
    let docs = example_path().parent().unwrap().to_path_buf();
    let mut slot = None;
    let preview = w
        .preview(docs.join("BlockHarbor-Dev11-Guest.mrpack"), None, &mut slot)
        .unwrap();
    let import = w
        .execute(
            launch_import(preview["token"].as_str().unwrap()),
            &mut slot,
            None,
        )
        .unwrap();
    let id = import["id"].as_str().unwrap();
    let dir = data.join("instances").join(id).join("mods");
    let snapshot = || {
        fs::read_dir(&dir)
            .unwrap()
            .map(|file| {
                let file = file.unwrap();
                (file.file_name(), fs::read(file.path()).unwrap())
            })
            .collect::<std::collections::BTreeMap<_, _>>()
    };
    let original = snapshot();
    let open = || Mod::SyncLoad {
        kind: "text".into(),
        value: fs::read_to_string(docs.join("BlockHarbor-Dev11-Host.bhsync.json")).unwrap(),
    };
    let diff = m.mods(id, open()).unwrap();
    assert_eq!(diff["plan"]["canFix"], true, "{diff}");
    assert_eq!(diff["plan"]["downloadBytes"], 170462);
    assert_eq!(snapshot(), original);
    let after = m
        .mods(
            id,
            Mod::SyncFix {
                token: diff["token"].as_str().unwrap().into(),
                large: false,
            },
        )
        .unwrap();
    assert_eq!(after["plan"]["allowed"], true);
    let fixed = snapshot();
    assert_eq!(fixed.len(), 2);
    assert_ne!(fixed, original);
    let second = m.mods(id, open()).unwrap();
    assert_eq!(second["plan"]["downloadBytes"], 0);
    assert_eq!(second["plan"]["canFix"], false);
    assert_eq!(second["plan"]["allowed"], true);
    // Host identification uses the real API for both renamed or original releases.
    let generated = m.mods(id, Mod::SyncBuild { online: true }).unwrap();
    for file in generated["manifest"]["files"].as_array().unwrap() {
        assert_eq!(file["sources"][0]["type"], "modrinth", "{file}");
    }
    drop(m);
    let reopened = Manager::open(data).unwrap();
    let undo = reopened.mods(id, Mod::SyncStatus {}).unwrap();
    assert_eq!(undo["undo"], after["undo"]);
    reopened
        .mods(
            id,
            Mod::SyncUndo {
                token: undo["undo"].as_str().unwrap().into(),
            },
        )
        .unwrap();
    assert_eq!(snapshot(), original);
}

#[test]
fn manifest_size_conflict_aborts_the_whole_import_and_preserves_existing_world() {
    use sha2::{Digest, Sha512};
    let (tmp, data, _manager) = fixture();
    let before = profiles::state(&data).unwrap();
    let world = data.join("instances").join(&before.active).join("saves/disposable");
    fs::create_dir_all(&world).unwrap();
    fs::write(world.join("level.dat"), "original").unwrap();
    let src = tmp.path().join("fixture.mrpack");
    let cache = data.join("pack-cache-v1");
    fs::create_dir_all(&cache).unwrap();
    let digest = hex::encode(Sha512::digest(b"verified"));
    fs::write(cache.join(&digest), b"verified").unwrap();
    let mut index: Value = serde_json::from_str(INDEX).unwrap();
    index["files"] = json!([{
        "path": "mods/fixture.jar",
        "hashes": { "sha512": digest },
        "fileSize": 9,
        "downloads": ["https://cdn.modrinth.com/test.jar"]
    }]);
    write_archive(&src, &[("modrinth.index.json", &index.to_string())]);
    let w = work(&data);
    let mut slot = None;
    let preview = w.preview(src, None, &mut slot).unwrap();
    let token = preview["token"].as_str().unwrap();
    let error = w.execute(launch_import(token), &mut slot, None).unwrap_err();
    assert!(error.contains("манифесте"), "{error}");
    assert_eq!(before, profiles::state(&data).unwrap());
    assert_eq!(fs::read(world.join("level.dat")).unwrap(), b"original");
    assert_eq!(fs::read(cache.join(&digest)).unwrap(), b"verified");
    assert_eq!(fs::read_dir(data.join(".bh-import")).unwrap().count(), 0);
}

#[test]
#[ignore = "Original v40 archive and first 47 SHA-512 cache entries in BH_D7_FIXTURES"]
fn d7_bmc2_v40_original_import_rolls_back_and_keeps_verified_objects() {
    use sha2::{Digest, Sha512};
    let fixtures = PathBuf::from(std::env::var_os("BH_D7_FIXTURES").unwrap());
    let src = fixtures.join("M5BnAIQy.mrpack");
    let sha = concat!(
        "a9ebbf5132f30fa89907fcb10f7d0a92064b325afbeabf053defdd41a26b5907",
        "cd709d253046bb43ba9164c3890b100577d822b9b899fe974c56bdfde7c572d9"
    );
    let (_tmp, data, _manager) = fixture();
    let before = profiles::state(&data).unwrap();
    let world = data.join("instances").join(&before.active).join("saves/disposable");
    fs::create_dir_all(&world).unwrap();
    fs::write(world.join("level.dat"), b"original").unwrap();
    let cache = data.join("pack-cache-v1");
    fs::create_dir_all(&cache).unwrap();
    // Seed the same authenticated object cache used by the download workers.
    // The archive, all relative paths and its installation plan stay intact.
    let mut hashes = Vec::new();
    for item in fs::read_dir(fixtures.join("d7_bmc_cache")).unwrap() {
        let item = item.unwrap();
        let raw = fs::read(item.path()).unwrap();
        let key = hex::encode(Sha512::digest(&raw));
        assert_eq!(item.file_name().to_str(), Some(key.as_str()));
        fs::write(cache.join(&key), raw).unwrap();
        hashes.push(key);
    }
    assert_eq!(hashes.len(), 47);
    let mut slot = None;
    let w = work(&data);
    let preview = w.preview(src, Some(sha), &mut slot).unwrap();
    assert_eq!(preview["format"], "mrpack");
    slot.as_mut().unwrap().catalog = Some(("shFhR8Vx".into(), "M5BnAIQy".into()));
    let token = preview["token"].as_str().unwrap();
    for attempt in 1..=2 {
        let err = w.execute(launch_import(token), &mut slot, None).unwrap_err();
        eprintln!("BMC2 v40 import attempt {attempt}: {err}");
        assert!(err.contains("манифесте") && err.contains("SHA-512"), "{err}");
        assert_eq!(before, profiles::state(&data).unwrap());
        assert_eq!(fs::read(world.join("level.dat")).unwrap(), b"original");
        assert_eq!(fs::read_dir(data.join(".bh-import")).unwrap().count(), 0);
        let log: Value = serde_json::from_slice(
            &fs::read(data.join("pack-install-last-error.json")).unwrap()
        ).unwrap();
        assert_eq!(log["manifest"]["catalog"], json!(["shFhR8Vx", "M5BnAIQy"]));
        assert_eq!(log["manifest"]["archive_sha512"], sha);
        assert!(log["cache"]["SizeConflict"].is_number());
        assert_eq!(fs::read_dir(&cache).unwrap().count(), hashes.len());
        for hash in &hashes {
            assert_eq!(hex::encode(Sha512::digest(fs::read(cache.join(hash)).unwrap())), *hash);
        }
        eprintln!("No new profile, empty staging, disposable world intact, 47 cached files intact");
    }
}
