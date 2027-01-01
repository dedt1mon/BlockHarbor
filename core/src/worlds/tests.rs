use super::*;
use crate::manager::Manager;
use flate2::{write::GzEncoder, Compression};
use std::fs;
use std::io::Write;

const FOLDER: &str = "Мой мир 雪";
const CHECK: &str = "BlockHarbor-Check-1.21.1.zip";
const ZIP: &[u8] = include_bytes!("../../../docs/BlockHarbor-Check-1.21.1.zip");

pub(super) fn fixture(test: impl FnOnce(&Manager, Work<'_>, &Path)) {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("Мои игры").join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let id = m
        .library(Some(profiles::Op::Create {
            optimize: true,
            name: "Проверка 07".into(),
            loader: "neoforge".into(),
            version: "1.21.1".into(),
            loader_version: None,
        }))
        .unwrap()
        .active;
    let p = profiles::get(&data, &id).unwrap();
    let root = data.join("instances").join(&p.id);
    let world = root.join("saves").join(FOLDER);
    fs::create_dir_all(world.join("region")).unwrap();
    let mut gz = GzEncoder::new(
        fs::File::create(world.join("level.dat")).unwrap(),
        Compression::fast(),
    );
    gz.write_all(b"\x0a\0\0\x0a\0\x04Data\x08\0\x09LevelName\0\x04Port\0\0")
        .unwrap();
    gz.finish().unwrap();
    fs::write(world.join("region/r.0.0.mca"), b"region 1").unwrap();
    fs::write(world.join("session.lock"), "☃").unwrap();
    let w = Work {
        history: Default::default(),
        data: &data,
        root: &root,
        p: &p,
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    test(&m, w, &world)
}
fn op(raw: Value) -> Op {
    serde_json::from_value(raw).unwrap()
}

#[test]
fn ipc_world_inventory_rename_clone_trash_recover_and_conflicts() {
    fixture(|m, w, world| {
        let api = |v| m.worlds(&w.p.id, op(v));
        let list = || api(json!({"action":"list"})).unwrap();
        let initial = list();
        assert_eq!(initial["worlds"][0]["name"], "Port");
        assert_eq!(initial["worlds"][0]["folder"], FOLDER);
        assert!(api(json!({"action":"trash","world":"../saves"})).is_err());
        api(json!({"action":"rename","world":FOLDER,"name":"Бухта 🌊"})).unwrap();
        assert!(world.is_dir());
        let next = list();
        assert_eq!(next["backups"][0]["kind"], "manual");
        assert_eq!(next["worlds"][0]["name"], "Бухта 🌊");
        api(json!({"action":"duplicate","world":FOLDER,"name":"Остров"})).unwrap();
        let rows = list();
        let rows = rows["worlds"].as_array().unwrap();
        assert_eq!(rows.len(), 2);
        let clone = rows.iter().find(|r| r["name"] == "Остров").unwrap();
        let copied = world
            .parent()
            .unwrap()
            .join(clone["folder"].as_str().unwrap());
        assert!(!copied.join("session.lock").exists());
        assert_eq!(
            fs::read(copied.join("region/r.0.0.mca")).unwrap(),
            b"region 1"
        );
        api(json!({"action":"trash","world":FOLDER})).unwrap();
        assert!(!world.exists() && copied.exists());
        let restore = json!({"action":"recover","token":list()["trash"][0]["token"]});
        fs::create_dir(world).unwrap();
        assert!(api(restore.clone()).is_err());
        assert_eq!(list()["trash"][0]["world"], FOLDER);
        fs::remove_dir(world).unwrap();
        api(restore.clone()).unwrap();
        assert!(api(restore).is_err());
        assert!(list()["trash"].as_array().unwrap().is_empty());
        assert_eq!(fs::read_to_string(world.join("session.lock")).unwrap(), "☃");
    });
}

#[test]
fn backup_restore_undo_import_and_recreate_missing_world() {
    fixture(|m, w, world| {
        let api = |v| m.worlds(&w.p.id, op(v));
        let list = || api(json!({"action":"list"})).unwrap();
        let reg = world.join("region/r.0.0.mca");
        api(json!({"action":"backupAll","live":false})).unwrap();
        let first = &list()["backups"][0];
        let id = first["id"].as_str().unwrap();
        assert_eq!(first["files"], 2);
        let (_, file) = backup::path(&w, id).unwrap();
        let external = w.data.join("Старая копия.zip");
        fs::copy(file, &external).unwrap();
        fs::write(&reg, b"region 2").unwrap();
        api(json!({"action":"restore","backup":id})).unwrap();
        assert_eq!(fs::read(&reg).unwrap(), b"region 1");
        assert!(!world.join("session.lock").exists());
        let undo = &list()["previous"][0];
        api(json!({"action":"rollback","world":FOLDER,"token":undo["token"]})).unwrap();
        assert_eq!(fs::read(&reg).unwrap(), b"region 2");
        api(json!({"action":"removeBackup","world":FOLDER,"backup":id})).unwrap();
        assert!(list()["backups"].as_array().unwrap().is_empty());
        api(json!({"action":"trash","world":FOLDER})).unwrap();
        let mut slot = None;
        let view = w.preview(external, Input::Recovery, &mut slot).unwrap();
        assert_eq!(view["world"], FOLDER);
        let restore = json!({"action":"restoreFile","token":view["token"]});
        w.execute(op(restore.clone()), &mut slot, false).unwrap();
        assert!(w.execute(op(restore), &mut slot, false).is_err());
        assert_eq!(fs::read(&reg).unwrap(), b"region 1");
        assert_eq!(list()["trash"][0]["world"], FOLDER);
    });
}

#[test]
fn datapack_sample_checks_preview_and_rejects_stale_removal_without_rotating() {
    fixture(|m, w, world| {
        let src = w.data.join(CHECK);
        fs::write(&src, ZIP).unwrap();
        let mut slot = None;
        let v = w
            .preview(src.clone(), Input::Datapack(Some(FOLDER.into())), &mut slot)
            .unwrap();
        assert_eq!(v["format"], "48");
        assert!(v.get("dest").is_none());
        let install = json!({"action":"confirm","token":v["token"]});
        let dest = world.join("datapacks").join(CHECK);
        fs::write(&src, b"changed").unwrap();
        assert!(w.execute(op(install.clone()), &mut slot, false).is_err());
        assert!(!dest.exists() && backup::list(&w).unwrap().is_empty());
        fs::write(&src, ZIP).unwrap();
        w.execute(op(install.clone()), &mut slot, false).unwrap();
        assert!(w.execute(op(install), &mut slot, false).is_err());
        assert_eq!(fs::read(&dest).unwrap(), ZIP);
        let api = |v| m.worlds(&w.p.id, op(v));
        let rows = api(json!({"action":"datapacks","world":FOLDER})).unwrap();
        assert_eq!(rows[0]["sha512"], v["sha512"]);
        let remove =
            json!({"action":"removePack","file":CHECK,"world":FOLDER,"sha512":rows[0]["sha512"]});
        fs::write(&dest, b"other").unwrap();
        assert!(api(remove.clone()).is_err());
        assert_eq!(backup::list(&w).unwrap().len(), 1);
        fs::write(&dest, ZIP).unwrap();
        api(remove).unwrap();
        assert!(!dest.exists());
        assert_eq!(backup::list(&w).unwrap().len(), 2);
        assert!(world.join("level.dat").exists());
    });
}

#[test]
fn strict_ipc_and_preview_bound_to_profile_expiry_and_action() {
    for invalid in [
        json!({"action":"local"}),
        json!({"action":"openBackup","path":"C:/anything"}),
        json!({"action":"removePack","file":"a.zip","sha512":"xx"}),
        json!({"action":"backup","world":"a"}),
        json!({"action":"confirm","token":"t","world":null}),
    ] {
        assert!(serde_json::from_value::<Op>(invalid).is_err());
    }
    fixture(|_, w, _| {
        let src = w.data.join(CHECK);
        fs::write(&src, ZIP).unwrap();
        let mut slot = None;
        let view = w
            .preview(src, Input::Datapack(Some(FOLDER.into())), &mut slot)
            .unwrap();
        let token = view["token"].as_str().unwrap();
        assert!(w.confirm(token, &mut slot, true, false).is_err());
        slot.as_mut().unwrap().profile.id = "other".into();
        assert!(w.confirm(token, &mut slot, false, false).is_err());
        slot.as_mut().unwrap().profile.id = w.p.id.clone();
        slot.as_mut().unwrap().expires = Instant::now();
        assert!(w.confirm(token, &mut slot, false, false).is_err());
        assert!(backup::list(&w).unwrap().is_empty());
    });
}

#[test]
fn standalone_datapack_rechecks_game_loader_and_pin_before_backup() {
    fixture(|_, w, world| {
        let src = w.data.join(CHECK);
        fs::write(&src, ZIP).unwrap();
        let mut slot = None;
        let view = w
            .preview(src.clone(), Input::Datapack(Some(FOLDER.into())), &mut slot)
            .unwrap();
        let token = view["token"].as_str().unwrap();
        let dest = world.join("datapacks").join(CHECK);
        for profile in [
            Profile { version: "1.21.2".into(), ..w.p.clone() },
            Profile { loader: "fabric".into(), ..w.p.clone() },
            Profile { loader_version: Some("21.1.80".into()), ..w.p.clone() },
        ] {
            let changed = Work {
                p: &profile,
                history: w.history.clone(),
                stop: w.stop.clone(),
                ..w
            };
            assert_eq!(changed.confirm(token, &mut slot, false, true).unwrap_err(), EXPIRED);
            assert!(!dest.exists());
            assert!(backup::list(&w).unwrap().is_empty());
        }
        assert_eq!(fs::read(&src).unwrap(), ZIP);
        w.confirm(token, &mut slot, false, true).unwrap();
        assert_eq!(fs::read(&dest).unwrap(), ZIP);
    });
}

#[test]
#[ignore = "Downloads pinned Modrinth dependencies into a temporary profile"]
fn live_global_datapack_with_world_protection_and_removal() {
    fixture(|_, w, _| {
        let src = w.data.join(CHECK);
        fs::write(&src, ZIP).unwrap();
        let mut slot = None;
        let v = w.preview(src, Input::Datapack(None), &mut slot).unwrap();
        assert_eq!(v["required"].as_array().unwrap().len(), 2);
        w.execute(
            op(json!({"action":"confirm","token":v["token"]})),
            &mut slot,
            false,
        )
        .unwrap();
        let global = w.root.join("config/paxi/datapacks").join(CHECK);
        assert_eq!(fs::read(&global).unwrap(), ZIP);
        let rows = w
            .execute(
                op(json!({"action":"datapacks","world":null})),
                &mut slot,
                false,
            )
            .unwrap();
        assert_eq!(rows[0]["file"], CHECK);
        w.execute(
            op(json!({"action":"removePack","world":null,"file":CHECK,"sha512":v["sha512"]})),
            &mut slot,
            false,
        )
        .unwrap();
        assert!(!global.exists());
        assert_eq!(backup::list(&w).unwrap().len(), 2);
        assert!(paxi::preview(&w).unwrap().required().is_empty());
    });
}

#[test]
fn remote_data_pack_tokens_bind_world_hash_and_staging_lifetime() {
    use sha2::{Digest, Sha512};
    for bad in [
        json!({"action":"remote","project":"p","version":"v"}),
        json!({"action":"remote","project":"p","version":"v","world":null}),
        json!({"action":"remote","project":"p","version":"v","world":FOLDER,"url":"https://example.com/x.zip"}),
        json!({"action":"search","query":"","category":"","sort":"downloads","offset":0,"world":FOLDER}),
    ] {
        assert!(serde_json::from_value::<Op>(bad).is_err());
    }
    fixture(|m, w, world| {
        let dest = world.join("datapacks").join(CHECK);
        let mut slot = None;
        let hash = hex::encode(Sha512::digest(ZIP));
        let stage = |expected: &str, slot: &mut Option<Pending>| {
            let tmp = tempfile::tempdir_in(w.data).unwrap();
            let path = tmp.path().join(CHECK);
            fs::write(&path, ZIP).unwrap();
            let view = w.stage_pack(
                FOLDER.into(),
                path.clone(),
                tmp,
                expected,
                vec!["dependency".into()],
                slot,
            );
            (view, path)
        };
        let (bad, path) = stage("wrong", &mut slot);
        assert!(bad.is_err() && slot.is_none() && !path.exists());
        let (ok, path) = stage(&hash, &mut slot);
        let view = ok.unwrap();
        assert!(path.exists() && !dest.exists());
        assert_eq!(view["warnings"], json!(["dependency"]));
        w.execute(
            op(json!({"action":"discard","token":view["token"]})),
            &mut slot,
            false,
        )
        .unwrap();
        assert!(slot.is_none() && !path.exists());
        let (ok, path) = stage(&hash, &mut slot);
        let confirm = json!({"action":"confirm","token":ok.unwrap()["token"],"backup":false});
        assert!(w.execute(op(confirm.clone()), &mut slot, true).is_err());
        assert!(path.exists() && !dest.exists());
        w.execute(op(confirm.clone()), &mut slot, false).unwrap();
        assert_eq!(fs::read(dest).unwrap(), ZIP);
        assert!(!path.exists() && backup::list(&w).unwrap().is_empty());
        assert!(w.execute(op(confirm), &mut slot, false).is_err());
        assert!(m
            .worlds(
                &w.p.id,
                op(json!({"action":"remote","world":"../other","project":"p","version":""}))
            )
            .is_err());
    });
}

#[test]
#[ignore = "Live Modrinth v2 data pack search and installation in one disposable world"]
fn live_modrinth_datapack() {
    fixture(|m, w, world| {
        let action = |payload| m.worlds(&w.p.id, op(payload)).unwrap();
        let page = action(
            json!({"action":"search","query":"","category":"","sort":"relevance","offset":0}),
        );
        assert!(!page["hits"].as_array().unwrap().is_empty());
        let project = "OhduvhIc";
        let choices = action(json!({"action":"versions","project":project}));
        assert!(!choices["versions"].as_array().unwrap().is_empty());
        let preview =
            action(json!({"action":"remote","world":FOLDER,"saveId":scan::save_id(world).unwrap(),"project":project,"version":""}));
        assert!(!world.join("datapacks").exists());
        action(json!({"action":"confirm","token":preview["token"],"backup":false}));
        let files = action(json!({"action":"datapacks","world":FOLDER}));
        assert_eq!(files[0]["sha512"], preview["sha512"]);
        assert_eq!(files[0]["project"], project);
        assert!(world
            .join("datapacks")
            .join(preview["file"].as_str().unwrap())
            .is_file());
        assert!(backup::list(&w).unwrap().is_empty());
        eprintln!(
            "Verified {} hits, {} versions, {} bytes, PNG icon {}",
            page["hits"].as_array().unwrap().len(),
            choices["versions"].as_array().unwrap().len(),
            preview["bytes"],
            files[0]["icon"].is_string()
        );
    });
}

#[test]
fn batch_datapacks_recheck_all_targets_and_never_change_another_world() {
    fixture(|m, w, world| {
        let run = |raw: Value| m.worlds(&w.p.id, op(raw));
        let list = || run(json!({"action":"datapacks","world":FOLDER})).unwrap();
        let packs = world.join("datapacks");
        fs::create_dir(&packs).unwrap();
        for f in ["a.zip", "b.zip"] {
            fs::write(packs.join(f), ZIP).unwrap();
        }
        let targets = || {
            list()
                .as_array()
                .unwrap()
                .iter()
                .map(|r| json!({"file":r["file"],"sha512":r["sha512"]}))
                .collect::<Vec<_>>()
        };
        let edit = |mode: &str, files: Vec<Value>| {
            run(json!({"action":"editPacks","world":FOLDER,"mode":mode,"files":files}))
        };
        let mut bad = targets();
        bad[1]["sha512"] = json!("0".repeat(128));
        assert!(edit("remove", bad).is_err());
        assert_eq!(list().as_array().unwrap().len(), 2);
        let old = targets();
        assert_eq!(edit("disable", old.clone()).unwrap(), true);
        assert!(list()
            .as_array()
            .unwrap()
            .iter()
            .all(|i| i["enabled"] == false));
        assert!(edit("remove", old).is_err());
        assert_eq!(edit("enable", targets()).unwrap(), true);
        assert!(list()
            .as_array()
            .unwrap()
            .iter()
            .all(|i| i["enabled"] == true));
        assert_eq!(edit("remove", targets()).unwrap(), true);
        assert_eq!(list(), json!([]));
        assert_eq!(
            fs::read(world.join("region/r.0.0.mca")).unwrap(),
            b"region 1"
        );
        assert!(serde_json::from_value::<Op>(
            json!({"action":"editPacks","mode":"remove","files":[]})
        )
        .is_err());
    })
}

#[test]
fn selected_local_datapack_pulls_related_files_into_one_world() {
    use crate::mods::api::fixture as test;
    let _offline = test::offline();
    fixture(|_, w, dir| {
        let mut profile = w.p.clone();
        profile.loader = "fabric".into();
        let w = Work { p: &profile, ..w };
        let source = w.data.join("Локальная карта.zip");
        fs::write(
            &source,
            test::seed(w.data, "Sea", "datapack", &["SeaBase", "Sand"]),
        )
        .unwrap();
        test::seed(w.data, "SeaBase", "datapack", &["Addon"]);
        test::seed(w.data, "Sand", "minecraft", &["Addon"]);
        test::seed(w.data, "Addon", "fabric", &["Bridge", "Shadows", "Sand"]);
        test::seed(w.data, "Shadows", "iris", &["Bridge"]);
        test::seed(w.data, "Bridge", "fabric", &[]);
        let mut slot = None;
        let view = w.selected_pack(FOLDER.into(), source, &mut slot).unwrap();
        let paths = [
            dir.join("datapacks/Локальная карта.zip"),
            dir.join("datapacks/SeaBase.zip"),
            w.root.join("resourcepacks/Sand.zip"),
            w.root.join("shaderpacks/Shadows.zip"),
            w.root.join("mods/Addon.jar"),
            w.root.join("mods/Bridge.jar"),
        ];
        assert!(paths.iter().all(|p| !p.exists()));
        w.execute(
            op(json!({"action":"confirm","token":view["token"],"backup":false})),
            &mut slot,
            false,
        )
        .unwrap();
        for path in &paths {
            assert!(path.exists(), "{}", path.display());
        }
        assert_eq!(fs::read_dir(dir.join("datapacks")).unwrap().count(), 2);
        assert_eq!(fs::read_dir(w.root.join("mods")).unwrap().count(), 2);
    })
}

#[test]
fn mod_update_retains_distinct_verified_copies_in_a_separate_rotation() {
    fixture(|m, w, world| {
        let api = |v| m.worlds(&w.p.id, op(v)).unwrap();
        api(json!({"action":"settings","before":false,"after":false,"keep":1}));
        w.snapshot(FOLDER, "manual", 1).unwrap();
        w.snapshot(FOLDER, "before", 1).unwrap();
        let protect = || w.protect_mod_update(&|_, _, _| {}).unwrap();
        let current = || {
            let all = backup::list(&w).unwrap();
            assert_eq!(all.len(), 3);
            assert!(all.iter().any(|x| x.kind == "manual"));
            assert!(all.iter().any(|x| x.kind == "before"));
            all.into_iter().find(|x| x.kind == "mods").unwrap().id
        };
        protect();
        let first = current();
        protect();
        assert_eq!(current(), first);
        let region = world.join("region/r.0.0.mca");
        fs::write(&region, b"region 2").unwrap();
        protect();
        let second = current();
        assert_ne!(first, second);
        let (_, path) = backup::path(&w, &second).unwrap();
        fs::write(path, b"damaged").unwrap();
        protect();
        let latest = backup::list(&w)
            .unwrap()
            .into_iter()
            .find(|s| s.kind == "mods" && s.id != second)
            .unwrap();
        fs::write(&region, b"region 3").unwrap();
        api(json!({"action":"restore","backup":latest.id}));
        let result = api(json!({"action":"list"}));
        assert_eq!(fs::read(&region).unwrap(), b"region 2");
        api(json!({"action":"rollback","world":FOLDER,"token":result["previous"][0]["token"]}));
        assert_eq!(fs::read(region).unwrap(), b"region 3");
    });
}

#[test]
fn mod_update_rejects_busy_or_unsafe_world_and_new_saves() {
    fixture(|_, w, world| {
        let locked = fs::File::open(world.join("session.lock")).unwrap();
        locked.try_lock().unwrap();
        assert!(w.protect_mod_update(&|_, _, _| {}).is_err());
        drop(locked);
        assert!(backup::list(&w).unwrap().is_empty());
        let path = world.join("other");
        fs::hard_link(world.join("level.dat"), &path).unwrap();
        assert!(w.protect_mod_update(&|_, _, _| {}).is_err());
        fs::remove_file(path).unwrap();
        assert!(backup::list(&w).unwrap().is_empty());
        let other = w.root.join("saves/Other");
        assert!(w
            .protect_mod_update(&|_, _, _| {
                fs::create_dir_all(&other).unwrap();
                fs::write(other.join("level.dat"), b"old world").unwrap();
            })
            .is_err());
        w.protect_mod_update(&|_, _, _| {}).unwrap();
        assert_eq!(backup::list(&w).unwrap().len(), 2);
    });
}

#[test]
fn local_datapack_is_not_rejected_for_missing_catalog_game_or_api() {
    use crate::mods::api::fixture as test;
    let _offline = test::offline();
    fixture(|_, w, dir| {
        for (name, body) in [
            ("original.zip", ZIP.to_vec()),
            ("untagged.zip", test::seed_game(w.data, "Unknown", "datapack", &["Other"], "1.20.1")),
        ] {
            let source = w.data.join(name);
            fs::write(&source, &body).unwrap();
            let mut slot = None;
            let view = w.selected_pack(FOLDER.into(), source.clone(), &mut slot).unwrap();
            assert!(!view["warnings"].to_string().contains("зависимости датапака"));
            assert!(!dir.join("datapacks").join(name).exists());
            assert_eq!(fs::read(&source).unwrap(), body);
            assert!(slot.is_some());
        }
    });
}

#[test]
fn map_copy_removal_is_scoped_verified_cancellable_and_leaves_worlds_untouched() {
    fixture(|m, w, world| {
        let second = world.parent().unwrap().join("Second");
        fs::create_dir(&second).unwrap();
        fs::copy(world.join("level.dat"), second.join("level.dat")).unwrap();
        let selected = backup::create(&w, FOLDER, "manual", 1).unwrap();
        let other = backup::create(&w, "Second", "manual", 1).unwrap();
        let saved = backup::create(&w, FOLDER, "manual", 1).unwrap();
        let (_, zip) = backup::path(&w, &selected.id).unwrap();
        let (_, foreign) = backup::path(&w, &other.id).unwrap();
        let original = fs::read(&zip).unwrap();
        let remove = || op(json!({"action":"removeBackup","world":FOLDER,"backup":selected.id}));
        assert!(serde_json::from_value::<Op>(json!({"action":"removeBackup","backup":selected.id})).is_err());
        assert!(m.worlds(&w.p.id, op(json!({"action":"removeBackup","world":FOLDER,"backup":other.id}))).is_err());
        assert_eq!(w.execute(remove(), &mut None, true).unwrap_err(), PLAYING);
        let lock = fs::File::open(world.join("session.lock")).unwrap();
        lock.lock().unwrap();
        assert!(m.worlds(&w.p.id, remove()).is_err());
        drop(lock);
        fs::copy(&foreign, &zip).unwrap();
        assert!(m.worlds(&w.p.id, remove()).is_err());
        assert_eq!(fs::read(&zip).unwrap(), fs::read(&foreign).unwrap());
        fs::write(&zip, b"broken").unwrap();
        assert!(m.worlds(&w.p.id, remove()).is_err());
        fs::write(&zip, &original).unwrap();
        w.stop.store(true, Ordering::Release);
        assert!(w.execute(remove(), &mut None, false).is_err());
        w.stop.store(false, Ordering::Release);
        assert_eq!(fs::read(&zip).unwrap(), original);
        m.worlds(&w.p.id, remove()).unwrap();
        assert!(m.worlds(&w.p.id, remove()).is_err());
        assert!(!zip.exists());
        assert_eq!(fs::read(zip.parent().unwrap().join(".trash").join(zip.file_name().unwrap())).unwrap(), original);
        assert_eq!(backup::for_world(&w, FOLDER).unwrap()[0].id, saved.id);
        assert_eq!(backup::for_world(&w, "Second").unwrap()[0].id, other.id);
        assert_eq!(fs::read(world.join("region/r.0.0.mca")).unwrap(), b"region 1");
        assert!(second.join("level.dat").exists());
        let back = || op(json!({"action":"returnBackup","world":FOLDER,"backup":selected.id}));
        let inventory = || m.worlds(&w.p.id, op(json!({"action":"worldBackups","world":FOLDER}))).unwrap();
        let bin = zip.parent().unwrap().join(".trash").join(zip.file_name().unwrap());
        assert_eq!(inventory()["deleted"][0]["id"], selected.id);
        assert!(backup::trashed(&w, "Second").unwrap().is_empty());
        assert!(m.worlds(&w.p.id, op(json!({"action":"returnBackup","world":"Second","backup":selected.id}))).is_err());
        assert_eq!(w.execute(back(), &mut None, true).unwrap_err(), PLAYING);
        fs::write(&zip,b"occupied").unwrap();
        assert!(m.worlds(&w.p.id,back()).is_err());
        assert_eq!(fs::read(&zip).unwrap(), b"occupied");
        fs::remove_file(&zip).unwrap();
        fs::copy(&foreign,&bin).unwrap();
        assert!(m.worlds(&w.p.id,back()).is_err());
        fs::write(&bin,b"corrupt").unwrap();
        assert!(m.worlds(&w.p.id,back()).is_err());
        fs::write(&bin,&original).unwrap();
        m.worlds(&w.p.id,back()).unwrap();
        assert!(m.worlds(&w.p.id,back()).is_err());
        assert_eq!(fs::read(&zip).unwrap(),original);
        assert!(inventory()["deleted"].as_array().unwrap().is_empty());
        assert_eq!(inventory()["backups"].as_array().unwrap().len(),2);
        assert_eq!(fs::read(world.join("region/r.0.0.mca")).unwrap(), b"region 1");
    });
}

#[test]
fn map_restore_checks_for_late_locks_before_commit() {
    use std::sync::Mutex;
    fixture(|_, w, world| {
        let item = backup::create(&w, FOLDER, "manual", 1).unwrap();
        let region = world.join("region/r.0.0.mca");
        fs::write(&region, b"current").unwrap();
        let lock = Mutex::new(None);
        let stage = |label: &str, _: u64, _: u64| {
            if label == "Переключаем версию мира" {
                let file=fs::File::open(world.join("session.lock")).unwrap();
                file.lock().unwrap();
                *lock.lock().unwrap()=Some(file);
            }
        };
        let w=Work { stage:&stage, ..w };
        let restore=op(json!({"action":"restoreWorld","world":FOLDER,"backup":item.id}));
        assert!(w.execute(restore, &mut None, false).is_err());
        assert!(lock.lock().unwrap().is_some());
        assert_eq!(fs::read(region).unwrap(), b"current");
        assert!(restore::previous(w.root).unwrap().is_empty());
        assert!(!w.root.join(".bh/world-restore/pending.json").exists());
    });
}

#[test]
fn map_restore_scoped_to_existing_world_and_safety_copy_is_selectable() {
    fixture(|m, w, world| {
        let api = |v| m.worlds(&w.p.id, op(v));
        let inventory = || api(json!({"action":"worldBackups","world":FOLDER})).unwrap();
        assert_eq!(inventory()["backups"], json!([]));
        let second = world.parent().unwrap().join("Second");
        fs::create_dir(&second).unwrap();
        fs::copy(world.join("level.dat"), second.join("level.dat")).unwrap();
        fs::write(second.join("only-here.txt"), b"stay").unwrap();
        api(json!({"action":"backupAll","live":false})).unwrap();
        let list = inventory();
        assert_eq!(list["backups"].as_array().unwrap().len(), 1);
        let copy = &list["backups"][0];
        assert_eq!(copy["world"], FOLDER);
        assert!(copy["created"].as_u64().unwrap() > 0 && copy["bytes"].as_u64().unwrap() > 0);
        let restore = |folder, id: &Value| {
            api(json!({"action":"restoreWorld","world":folder,"backup":id}))
        };
        let region = world.join("region/r.0.0.mca");
        fs::write(&region, b"new state").unwrap();
        assert!(restore("Second", &copy["id"]).is_err());
        assert!(restore("../saves", &copy["id"]).is_err());
        assert!(restore("Missing", &copy["id"]).is_err());
        assert_eq!(fs::read(&region).unwrap(), b"new state");
        restore(FOLDER, &copy["id"]).unwrap();
        assert_eq!(fs::read(&region).unwrap(), b"region 1");
        let list = inventory();
        assert_eq!(list["backups"].as_array().unwrap().len(), 2);
        let safety = &list["backups"][0];
        assert_eq!(safety["kind"], "restore");
        assert_ne!(safety["id"], copy["id"]);
        restore(FOLDER, &safety["id"]).unwrap();
        assert_eq!(fs::read(&region).unwrap(), b"new state");
        assert_eq!(fs::read(second.join("only-here.txt")).unwrap(), b"stay");
        assert!(!second.join("region").exists());
    })
}

#[test]
fn map_restore_blocks_playing_locked_cancelled_and_damaged_archives() {
    fixture(|m, w, world| {
        let item = backup::create(&w, FOLDER, "manual", 1).unwrap();
        let restore = || op(json!({"action":"restoreWorld","world":FOLDER,"backup":item.id}));
        let region = world.join("region/r.0.0.mca");
        fs::write(&region, b"current").unwrap();
        assert_eq!(w.execute(restore(), &mut None, true).unwrap_err(), PLAYING);
        let lock = fs::File::open(world.join("session.lock")).unwrap();
        lock.lock().unwrap();
        assert!(m.worlds(&w.p.id, restore()).is_err());
        drop(lock);
        let stop = w.stop.clone();
        let cancel = |stage: &str, _: u64, _: u64| {
            if stage.starts_with("Создаём копию") {
                stop.store(true, Ordering::Release);
            }
        };
        let w = Work { stage: &cancel, ..w };
        assert!(w.execute(restore(), &mut None, false).unwrap_err().contains("отменена"));
        stop.store(false, Ordering::Release);
        let (_, path) = backup::path(&w, &item.id).unwrap();
        fs::write(path, b"bad").unwrap();
        assert!(m.worlds(&w.p.id, restore()).is_err());
        assert_eq!(backup::for_world(&w, FOLDER).unwrap().len(), 1);
        assert_eq!(fs::read(region).unwrap(), b"current");
        assert!(restore::previous(w.root).unwrap().is_empty());
        assert!(!w.root.join(".bh/world-restore/pending.json").exists());
    })
}

#[test]
fn map_restore_recovers_when_safety_copy_cannot_commit() {
    fixture(|m, w, world| {
        let item = backup::create(&w, FOLDER, "manual", 1).unwrap();
        let region = world.join("region/r.0.0.mca");
        fs::write(&region, b"must survive").unwrap();
        profiles::open(w.data)
            .unwrap()
            .execute_batch(
                "CREATE TRIGGER deny_restore BEFORE INSERT ON bh4_world_backups
                 BEGIN SELECT RAISE(ABORT,'fixture'); END;",
            )
            .unwrap();
        let restore = op(json!({"action":"restoreWorld","world":FOLDER,"backup":item.id}));
        assert!(m.worlds(&w.p.id, restore).is_err());
        assert_eq!(fs::read(region).unwrap(), b"must survive");
        assert_eq!(backup::for_world(&w, FOLDER).unwrap().len(), 1);
        assert!(!w.root.join(".bh/world-restore/pending.json").exists());
    })
}

#[test]
fn d7_datapack_requires_an_explicit_available_save_even_when_only_one_exists() {
    fixture(|m, w, world| {
        let api = |v| m.worlds(&w.p.id, op(v));
        let inventory = api(json!({"action":"installedWorlds"})).unwrap();
        let target = &inventory["worlds"][0];
        let id = target["saveId"].as_str().unwrap();
        assert!(!id.is_empty());
        let inspect = || api(json!({"action":"datapackTarget","world":FOLDER}));
        assert_eq!(inspect().unwrap()["saveId"], id);
        assert!(api(json!({"action":"local","world":null})).is_err());
        for world in ["", "missing", "../elsewhere", "other/saves", ".bh-temp"] {
            assert!(api(json!({"action":"datapackTarget","world":world})).is_err());
            assert!(api(json!({"action":"remote","world":world,"project":"p","version":"v"})).is_err());
        }
        // The gate precedes any network call or native file chooser.
        assert!(api(json!({"action":"remote","world":FOLDER,"project":"p","version":"v"})).is_err());
        assert!(api(json!({"action":"remote","world":FOLDER,"saveId":"stale","project":"p","version":"v"})).is_err());
        let lock = fs::File::options().read(true).write(true).open(world.join("session.lock")).unwrap();
        lock.try_lock().unwrap();
        assert_eq!(inspect().unwrap()["locked"], true);
        assert!(api(json!({"action":"local","world":FOLDER})).is_err());
        assert!(!world.join("datapacks").exists());
        assert!(!w.root.join("config/paxi/datapacks").exists());
    });
}

#[test]
fn d7_datapack_rejects_disappeared_or_replaced_save_before_commit() {
    fixture(|_, w, world| {
        let source = w.data.join(CHECK);
        fs::write(&source, ZIP).unwrap();
        let mut slot = None;
        let view = w.preview(source, Input::Datapack(Some(FOLDER.into())), &mut slot).unwrap();
        let token = view["token"].as_str().unwrap();
        let moved = world.with_file_name("neighbour");
        fs::rename(world, &moved).unwrap();
        assert!(w.confirm(token, &mut slot, false, false).is_err());
        assert!(!world.exists());
        fs::create_dir(world).unwrap();
        fs::copy(moved.join("level.dat"), world.join("level.dat")).unwrap();
        assert_ne!(view["saveId"], scan::save_id(world).unwrap());
        assert!(w.confirm(token, &mut slot, false, true).is_err());
        assert!(backup::list(&w).unwrap().is_empty());
        assert!(!moved.join("datapacks").exists());
        assert!(!world.join("datapacks").exists());
    });
}

#[test]
fn d9_world_pack_rejects_catalog_repeat_and_keeps_local_copies_and_shared_dependencies() {
    use crate::mods::api::fixture as test;
    let _offline = test::offline();
    fixture(|_, w, dir| {
        let mut slot = None;
        let main = test::seed(w.data, "Sea", "datapack", &["SeaBase"]);
        let base = test::seed(w.data, "SeaBase", "datapack", &[]);
        let source = w.data.join("Sea.zip");
        fs::write(&source, &main).unwrap();
        let packs = dir.join("datapacks");
        fs::create_dir(&packs).unwrap();
        let disabled = packs.join("SEA.zip.disabled");
        fs::write(&disabled, &main).unwrap();
        let other = dir.parent().unwrap().join("Other");
        fs::create_dir(&other).unwrap();
        fs::copy(dir.join("level.dat"), other.join("level.dat")).unwrap();
        let save_id = scan::save_id(dir).unwrap();
        let remote = || op(json!({"action":"remote","world":FOLDER,"saveId":save_id,
            "project":"Sea","version":"Sea1"}));
        assert_eq!(w.execute(remote(), &mut slot, false).unwrap_err(), crate::mods::CATALOG_INSTALLED);
        assert_eq!(fs::read(&disabled).unwrap(), main);
        assert_eq!(fs::read_dir(&packs).unwrap().count(), 1);
        fs::remove_file(&disabled).unwrap();
        for n in 1..=3 {
            let request = if n == 1 {
                remote()
            } else {
                Op::Local { world: Some(FOLDER.into()), path: Some(source.clone()) }
            };
            let view = w.execute(request, &mut slot, false).unwrap();
            let file = if n == 1 { "Sea.zip".into() } else { format!("Sea ({}).zip", n-1) };
            assert_eq!(view["file"], file);
            assert_eq!(view["saveId"], save_id);
            w.execute(
                op(json!({"action":"confirm","token":view["token"],"backup":false})),
                &mut slot, false,
            ).unwrap();
            assert_eq!(fs::read(packs.join(file)).unwrap(), main);
            assert_eq!(w.execute(remote(), &mut slot, false).unwrap_err(), crate::mods::CATALOG_INSTALLED);
            let rows = datapacks::list(&w, Some(FOLDER)).unwrap();
            assert!(rows.iter().any(|r| r.version_id.as_deref() == Some("Sea1")));
            assert_eq!(fs::read(packs.join("SeaBase.zip")).unwrap(), base);
            assert_eq!(fs::read_dir(&packs).unwrap().count(), n + 1);
            assert!(!other.join("datapacks").exists());
        }
        assert!(backup::list(&w).unwrap().is_empty());
        assert_eq!(fs::read(dir.join("region/r.0.0.mca")).unwrap(), b"region 1");
    });
}
