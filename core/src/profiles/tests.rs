use super::*;
use serde_json::json;

fn root() -> (tempfile::TempDir, PathBuf) {
    let owner = tempfile::tempdir().unwrap();
    let data = owner.path().join("BlockHarbor-4");
    (owner, data)
}

fn create_fabric(data: &Path) -> State {
    let op = serde_json::from_value(json!({
        "action":"create","name":"  Второй 🐝  ","version":"1.21.1",
        "loader":"fabric","loaderVersion":"0.16.9"
    }))
    .unwrap();
    apply(data, op).unwrap()
}

fn new_named_profile(name: &str) -> Op {
    Op::Create {
        name: name.to_owned(),
        version: "1.20.1".into(),
        loader: "vanilla".into(),
        loader_version: None,
        optimize: false,
    }
}

#[test]
fn d8_profile_names_fill_gaps_and_keep_originals_restorable() {
    let (_owner, data) = root();
    let add = |name: &str| {
        let created = apply(&data, new_named_profile(name)).unwrap();
        get(&data, &created.active).unwrap()
    };
    let first = add("Зима");
    let reserved = add("зима (1)");
    add("ЗИМА (3)");
    apply(&data, Op::Delete { id: reserved.id.clone() }).unwrap();
    assert_eq!(add("  зИма  ").name, "зИма (2)");
    assert_eq!(add("Зима").name, "Зима (4)");
    apply(&data, Op::Restore { id: reserved.id.clone() }).unwrap();
    assert_eq!(get(&data, &reserved.id).unwrap(), reserved);
    assert_eq!(get(&data, &first.id).unwrap(), first);
    add("Cafe\u{301}");
    assert_eq!(add("CAFÉ").name, "CAFÉ (1)");

    let long = "🐝".repeat(24);
    assert_eq!(add(&long).name, long);
    for n in 1..=10 {
        let suffix = format!(" ({n})");
        let copy = add(&long);
        assert_eq!(copy.name, format!("{}{suffix}", "🐝".repeat(24 - suffix.len())));
    }
}

#[test]
fn d8_concurrent_creation_allocates_one_uuid_and_folder_per_request() {
    let (_owner, data) = root();
    let original = create_fabric(&data).active;
    let world = data.join(ACTIVE).join(&original).join("saves/fixture");
    fs::create_dir_all(&world).unwrap();
    fs::write(world.join("level.dat"), b"unchanged").unwrap();
    let start = std::sync::Barrier::new(6);
    let results = std::thread::scope(|scope| {
        let handles: Vec<_> = (0..6)
            .map(|_| scope.spawn(|| {
                start.wait();
                let op = new_named_profile("Второй 🐝");
                let (state, _, id) = operate(&data, Some(op), Some(&original)).unwrap();
                assert_eq!(state.active, original);
                id.unwrap()
            }))
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect::<Vec<_>>()
    });
    let mut names = Vec::new();
    for id in results {
        let dir = data.join(ACTIVE).join(&id);
        assert!(dir.join("mods").is_dir());
        assert!(!dir.join("saves/fixture").exists());
        names.push(get(&data, &id).unwrap().name);
    }
    names.sort();
    assert_eq!(names, (1..=6).map(|n| format!("Второй 🐝 ({n})")).collect::<Vec<_>>());
    assert_eq!(fs::read(world.join("level.dat")).unwrap(), b"unchanged");
    assert_eq!(get(&data, &original).unwrap().loader_version.as_deref(), Some("0.16.9"));
}

#[test]
fn existing_root_and_first_run() {
    let (_owner, data) = root();
    fs::create_dir(&data).unwrap();
    fs::create_dir(data.join("game")).unwrap();
    let s = state(&data).unwrap();
    assert_eq!(s.profiles.len(), 1);
    let p = &s.profiles[0];
    assert!(valid_id(&p.id));
    assert_eq!(s.active, p.id);
    assert_eq!(s.season, "auto");
    assert_eq!(p.name, "Моя сборка");
    assert_eq!(p.loader, "forge");
    assert_eq!(p.version, "1.20.1");
    assert_eq!(p.loader_version, None);
    for kind in KINDS {
        assert!(data.join(ACTIVE).join(&p.id).join(kind).is_dir());
    }
    assert_eq!(state(&data).unwrap(), s);
    assert_eq!(get(&data, &p.id).unwrap(), *p);
}

#[test]
fn profile_wire_compatibility_and_stale_rename() {
    let (_owner, data) = root();
    let s = create_fabric(&data);
    assert_eq!(s.profiles.len(), 2);
    let first = s.profiles[0].id.clone();
    let id = s.active.clone();
    let p = get(&data, &id).unwrap();
    assert_eq!(p.name, "Второй 🐝");
    assert_eq!(p.loader_version.as_deref(), Some("0.16.9"));
    assert_eq!(serde_json::to_value(&p).unwrap()["loaderVersion"], "0.16.9");
    let rename = Op::Rename {
        id: id.clone(),
        name: "  Осень  ".into(),
        expected: Some(p.name),
    };
    apply(&data, rename.clone()).unwrap();
    assert!(apply(&data, rename).is_err());
    apply(
        &data,
        Op::Favorite {
            id: id.clone(),
            favorite: true,
        },
    )
    .unwrap();
    apply(&data, Op::Select { id: first.clone() }).unwrap();
    let s = apply(
        &data,
        Op::Season {
            season: "autumn".into(),
        },
    )
    .unwrap();
    assert_eq!(state(&data).unwrap(), s);
    assert_eq!(s.active, first);
    assert_eq!(s.profiles[0].id, id);
    assert_eq!(s.profiles[0].name, "Осень");
    assert!(s.profiles[0].favorite);
    let db = open(&data).unwrap();
    assert_eq!(setting(&db, "uiSeason").unwrap().as_deref(), Some("autumn"));
    assert_eq!(setting(&db, "active").unwrap(), Some(first));
    assert_eq!(setting(&db, NEW).unwrap(), None);
    assert_eq!(
        db.query_row(
            "SELECT favorite FROM build_details WHERE profile=?1",
            [id],
            |r| r.get::<_, i64>(0)
        )
        .unwrap(),
        1
    );
}

#[test]
fn trash_keeps_world_marker_and_build_settings() {
    let (_owner, data) = root();
    let s = create_fabric(&data);
    let id = s.active;
    let active = data.join(ACTIVE).join(&id);
    let trash = data.join(TRASH).join(&id);
    fs::create_dir_all(active.join("saves/world")).unwrap();
    fs::write(active.join("saves/world/level.dat"), b"world data").unwrap();
    fs::write(active.join("bh-install.json"), b"{}").unwrap();
    let before = apply(
        &data,
        Op::Favorite {
            id: id.clone(),
            favorite: true,
        },
    )
    .unwrap();
    let delete = Op::Delete { id: id.clone() };
    let restore = Op::Restore { id: id.clone() };
    let s = apply(&data, delete.clone()).unwrap();
    assert_eq!(s.active, s.profiles[0].id);
    assert_eq!(s.deleted[0], before.profiles[0]);
    assert!(!active.exists());
    assert_eq!(
        fs::read(trash.join("saves/world/level.dat")).unwrap(),
        b"world data"
    );
    assert!(get(&data, &id).is_err());
    assert!(apply(&data, Op::Select { id: id.clone() }).is_err());
    assert_eq!(apply(&data, delete).unwrap(), s);
    apply(&data, Op::Delete { id: s.active }).unwrap();
    let empty = state(&data).unwrap();
    assert!(empty.profiles.is_empty());
    assert_eq!(empty.active, "");
    assert_eq!(empty.deleted.len(), 2);
    let s = apply(&data, restore.clone()).unwrap();
    assert_eq!(s.profiles[0], before.profiles[0]);
    assert_eq!(s.active, id);
    assert_eq!(apply(&data, restore).unwrap(), s);
    assert!(!trash.exists());
    assert_eq!(
        fs::read(active.join("saves/world/level.dat")).unwrap(),
        b"world data"
    );
    assert_eq!(fs::read(active.join("bh-install.json")).unwrap(), b"{}");
}

#[test]
fn crash_after_creation_and_before_move_commit() {
    let (_owner, data) = root();
    state(&data).unwrap();
    let mut db = open(&data).unwrap();
    let tx = db.transaction().unwrap();
    create(&tx, &data, "Восстановление", "1.21", "vanilla", None).unwrap();
    let id = setting(&tx, NEW).unwrap().unwrap();
    tx.commit().unwrap();
    let active = data.join(ACTIVE).join(&id);
    let trash = data.join(TRASH).join(&id);
    fs::create_dir_all(active.join("mods")).unwrap();
    fs::write(active.join("mods/demo.jar"), b"test").unwrap();
    let before = state(&data).unwrap();
    for kind in KINDS {
        assert!(active.join(kind).is_dir());
    }
    assert_eq!(setting(&db, NEW).unwrap(), None);
    {
        let tx = db.transaction().unwrap();
        change_location(&tx, &data, &id, false).unwrap();
        assert!(trash.is_dir());
        // Dropped transaction rolls back the database only.
    }
    assert_eq!(state(&data).unwrap(), before);
    assert_eq!(fs::read(active.join("mods/demo.jar")).unwrap(), b"test");
    let deleted = apply(&data, Op::Delete { id: id.clone() }).unwrap();
    {
        let tx = db.transaction().unwrap();
        change_location(&tx, &data, &id, true).unwrap();
        assert!(active.is_dir());
    }
    assert_eq!(state(&data).unwrap(), deleted);
    assert_eq!(fs::read(trash.join("mods/demo.jar")).unwrap(), b"test");
}

#[test]
fn never_merge_or_overwrite_folders() {
    let (_owner, data) = root();
    let s = state(&data).unwrap();
    let id = s.active.clone();
    let active = data.join(ACTIVE).join(&id);
    let trash = data.join(TRASH).join(&id);
    fs::write(active.join("keep"), b"first").unwrap();
    fs::create_dir(&trash).unwrap();
    fs::write(trash.join("keep"), b"second").unwrap();
    assert!(apply(&data, Op::Delete { id }).is_err());
    assert_eq!(fs::read(active.join("keep")).unwrap(), b"first");
    assert_eq!(fs::read(trash.join("keep")).unwrap(), b"second");
    assert_eq!(state(&data).unwrap(), s);
}

#[test]
fn rejects_bad_inputs_without_modifying_existing_builds() {
    let (_owner, data) = root();
    let s = state(&data).unwrap();
    for id in [
        "../other",
        "C:\\Windows",
        "..",
        "00000000000000000000000000000000",
        "",
    ] {
        assert!(apply(&data, Op::Delete { id: id.into() }).is_err());
        assert!(apply(&data, Op::Restore { id: id.into() }).is_err());
        assert!(get(&data, id).is_err());
    }
    for name in [" ", "\u{202e}test", "a\nb", &"ё".repeat(49)] {
        assert!(apply(
            &data,
            Op::Rename {
                id: s.active.clone(),
                name: name.into(),
                expected: None
            }
        )
        .is_err());
    }
    for (version, loader, pin) in [
        ("../", "forge", None),
        ("1.20", "unsafe", None),
        ("1.20", "vanilla", Some("1")),
        ("1.21", "quilt", Some("CON")),
        ("1.20", "fabric", Some("../extra")),
    ] {
        assert!(apply(
            &data,
            Op::Create {
                optimize: true,
                name: "A".into(),
                version: version.into(),
                loader: loader.into(),
                loader_version: pin.map(String::from)
            }
        )
        .is_err());
    }
    assert!(apply(
        &data,
        Op::Season {
            season: "unsupported".into()
        }
    )
    .is_err());
    assert!(
        serde_json::from_value::<Op>(json!({"action":"select","id":s.active,"root":"other"}))
            .is_err()
    );
    assert_eq!(state(&data).unwrap(), s);
}

#[test]
fn leaves_legacy_storage_and_unknown_schema_untouched() {
    let (owner, data) = root();
    for name in ["BlockHarbor", "BlockHarbor-Dev"] {
        let old = owner.path().join(name);
        fs::create_dir(&old).unwrap();
        assert!(state(&old).is_err());
        assert!(state(&old.join("BlockHarbor-4")).is_err());
        assert_eq!(fs::read_dir(old).unwrap().count(), 0);
    }
    let db = open(&data).unwrap();
    db.execute_batch("PRAGMA user_version=1;").unwrap();
    assert!(state(&data).is_err());
    assert_eq!(
        db.query_row("SELECT count(*) FROM sqlite_master", [], |row| row
            .get::<_, u32>(0))
            .unwrap(),
        0
    );
}

#[test]
fn rejects_hardlinked_database() {
    let (owner, data) = root();
    fs::create_dir(&data).unwrap();
    let outside = owner.path().join("outside");
    fs::write(&outside, b"").unwrap();
    fs::hard_link(&outside, data.join("settings.sqlite3")).unwrap();
    assert!(state(&data).is_err());
    assert_eq!(fs::metadata(outside).unwrap().len(), 0);
}

#[cfg(unix)]
#[test]
fn never_follows_redirects() {
    use std::os::unix::fs::symlink;
    let (owner, data) = root();
    let outside = owner.path().join("outside");
    fs::create_dir(&outside).unwrap();
    symlink(&outside, &data).unwrap();
    assert!(state(&data).is_err());
    fs::remove_file(&data).unwrap();
    let ancestor = owner.path().join("redirect");
    symlink(&outside, &ancestor).unwrap();
    assert!(state(&ancestor.join("BlockHarbor-4")).is_err());
    fs::create_dir(&data).unwrap();
    for path in [
        "settings.sqlite3",
        "settings.sqlite3-journal",
        "settings.sqlite3-shm",
        "settings.sqlite3-wal",
        "instances",
        "deleted-instances",
    ] {
        let path = data.join(path);
        symlink(outside.join("dangling"), &path).unwrap();
        assert!(state(&data).is_err());
        fs::remove_file(path).unwrap();
    }
    let id = state(&data).unwrap().active;
    let folder = data.join(ACTIVE).join(&id);
    fs::remove_dir(folder.join("mods")).unwrap();
    symlink(&outside, folder.join("mods")).unwrap();
    assert!(get(&data, &id).is_err());
    fs::rename(&folder, data.join("backup")).unwrap();
    symlink(&outside, &folder).unwrap();
    assert!(apply(&data, Op::Delete { id }).is_err());
    assert_eq!(fs::read_dir(&outside).unwrap().count(), 0);
}

#[test]
fn respects_existing_settings_and_details() {
    let (_owner, data) = root();
    let db = open(&data).unwrap();
    let id = "0000000000000000000000000000000a";
    // Simulate an existing 3.x-compatible schema inside the isolated Dev4 root.
    db.execute_batch(
        "CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
         CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
         CREATE TABLE build_details(profile TEXT PRIMARY KEY, favorite INTEGER NOT NULL DEFAULT 0, description TEXT DEFAULT '');
         INSERT INTO settings VALUES ('uiSeason','winter'), ('other','keep');
         INSERT INTO profiles VALUES ('0000000000000000000000000000000a','Тест','1.21','fabric');
         INSERT INTO build_details VALUES ('0000000000000000000000000000000a',1,'Описание');"
    ).unwrap();
    fs::create_dir(data.join(ACTIVE).join(id)).unwrap();
    let s = state(&data).unwrap();
    assert_eq!(s.profiles.len(), 1);
    assert_eq!(s.active, id);
    assert!(s.profiles[0].favorite);
    assert_eq!(s.season, "winter");
    apply(
        &data,
        Op::Favorite {
            id: id.into(),
            favorite: false,
        },
    )
    .unwrap();
    assert!(!state(&data).unwrap().profiles[0].favorite);
    assert_eq!(setting(&db, "other").unwrap().as_deref(), Some("keep"));
    assert_eq!(
        db.query_row(
            "SELECT description FROM build_details WHERE profile=?1",
            [id],
            |r| r.get::<_, String>(0)
        )
        .unwrap(),
        "Описание"
    );
}

#[test]
fn conflicting_rows_or_pending_purge_never_move_files() {
    let (_owner, data) = root();
    let id = state(&data).unwrap().active;
    let active = data.join(ACTIVE).join(&id);
    let trash = data.join(TRASH).join(&id);
    fs::rename(&active, &trash).unwrap();
    let db = open(&data).unwrap();
    db.execute("INSERT INTO deleted_profiles SELECT * FROM profiles", [])
        .unwrap();
    assert!(state(&data).is_err());
    assert!(trash.is_dir());
    db.execute("DELETE FROM deleted_profiles WHERE id=?1", [&id])
        .unwrap();
    db.execute("INSERT INTO build_purges (id) VALUES (?1)", [&id])
        .unwrap();
    assert!(apply(&data, Op::Delete { id }).is_err());
    assert!(trash.is_dir());
    assert!(!active.exists());
}

#[test]
fn removed_loader_neither_breaks_other_builds_nor_converts_or_deletes_legacy_worlds() {
    let (_owner, data) = root();
    state(&data).unwrap();
    let db = open(&data).unwrap();
    let id = "0000000000000000000000000000000b";
    db.execute(
        "INSERT INTO profiles VALUES (?1,'Legacy','1.17','quilt')",
        [id],
    )
    .unwrap();
    let world = data.join(ACTIVE).join(id).join("saves/World");
    fs::create_dir_all(&world).unwrap();
    fs::write(world.join("level.dat"), b"old world").unwrap();
    let next = state(&data).unwrap();
    assert!(next.profiles.iter().all(|p| p.id != id));
    assert!(check_settings("1.17", "quilt", None).is_err());
    assert_eq!(
        db.query_row("SELECT loader FROM profiles WHERE id=?1", [id], |r| r
            .get::<_, String>(0))
            .unwrap(),
        "quilt"
    );
    assert_eq!(fs::read(world.join("level.dat")).unwrap(), b"old world");
}

#[test]
fn optimization_belongs_only_to_the_new_instance() {
    let (_owner, data) = root();
    let existing = state(&data).unwrap().active;
    for loader in ["fabric", "neoforge", "forge", "vanilla"] {
        for value in [Some(false), Some(true), None] {
            let mut raw =
                json!({"action":"create","name":"Coast","version":"1.21.1","loader":loader});
            if let Some(choice) = value {
                raw["optimize"] = json!(choice);
            }
            let s = apply(&data, serde_json::from_value(raw).unwrap()).unwrap();
            let reopened = state(&data).unwrap();
            let current = reopened.profiles.iter().find(|p| p.id == s.active).unwrap();
            assert_eq!(
                crate::mods::starter_pending(&data, current),
                loader != "vanilla" && value.unwrap_or_default()
            );
            let first = reopened.profiles.iter().find(|p| p.id == existing).unwrap();
            assert!(!crate::mods::starter_pending(&data, first));
        }
    }
}

#[test]
fn starter_preference_is_opt_in_and_never_rewrites_existing_builds() {
    use crate::manager::Manager;

    let (_owner, data) = root();
    let manager = Manager::open(data.clone()).unwrap();
    assert!(!manager.library(None).unwrap().starter_enabled);
    let clean = create_fabric(&data).active;
    let pending = apply(
        &data,
        Op::Create {
            name: "Optimized".into(),
            version: "1.20.1".into(),
            loader: "forge".into(),
            loader_version: None,
            optimize: true,
        },
    )
    .unwrap()
    .active;
    drop(manager);
    for choice in [None, Some(true), Some(false)] {
        if let Some(enabled) = choice {
            apply(&data, Op::StarterPreference { enabled }).unwrap();
        }
        let reopened = Manager::open(data.clone()).unwrap();
        assert_eq!(
            reopened.library(None).unwrap().starter_enabled,
            choice.unwrap_or_default()
        );
        for (id, expected) in [(&clean, "off"), (&pending, "pending")] {
            assert_eq!(
                load_key(&data, &format!("bh4:starter:{id}"))
                    .unwrap()
                    .as_deref(),
                Some(expected)
            );
        }
    }
}

#[test]
fn trash_all_requires_a_complete_list_and_can_be_undone_per_build() {
    let (_owner, data) = root();
    let s = create_fabric(&data);
    let ids: Vec<_> = s.profiles.iter().map(|p| p.id.clone()).collect();
    let world = data
        .join(ACTIVE)
        .join(&ids[0])
        .join("saves/world/level.dat");
    fs::create_dir_all(world.parent().unwrap()).unwrap();
    fs::write(&world, b"world").unwrap();
    for bad in [
        vec![],
        vec![ids[0].clone()],
        vec![ids[1].clone(); 2],
        vec![ids[0].clone(), "..".into()],
    ] {
        assert!(apply(&data, Op::TrashAll { ids: bad }).is_err());
        assert_eq!(state(&data).unwrap(), s);
    }
    let collision = data.join(TRASH).join(&ids[1]);
    fs::create_dir_all(&collision).unwrap();
    assert!(apply(&data, Op::TrashAll { ids: ids.clone() }).is_err());
    assert!(world.is_file());
    fs::remove_dir(&collision).unwrap();
    let empty = apply(&data, Op::TrashAll { ids: ids.clone() }).unwrap();
    assert!(empty.profiles.is_empty() && empty.active.is_empty());
    assert_eq!(empty.deleted.len(), 2);
    assert!(!world.exists());
    apply(&data, Op::Restore { id: ids[0].clone() }).unwrap();
    assert_eq!(fs::read(&world).unwrap(), b"world");
    assert_eq!(state(&data).unwrap().deleted.len(), 1);
}

#[test]
fn selected_profiles_only_and_atomic_favorites() {
    let (_owner, data) = root();
    let s = create_fabric(&data);
    let first = s.profiles[0].id.clone();
    let other = s.profiles[1].id.clone();
    for bad in [
        vec![],
        vec![first.clone(), first.clone()],
        vec![first.clone(), "..".into()],
    ] {
        assert!(apply(
            &data,
            Op::FavoriteSelected {
                ids: bad.clone(),
                favorite: true
            }
        )
        .is_err());
        assert!(apply(&data, Op::TrashSelected { ids: bad }).is_err());
        assert_eq!(state(&data).unwrap(), s);
    }
    let star = apply(
        &data,
        Op::FavoriteSelected {
            ids: vec![first.clone()],
            favorite: true,
        },
    )
    .unwrap();
    assert!(
        star.profiles
            .iter()
            .find(|p| p.id == first)
            .unwrap()
            .favorite
    );
    assert!(
        !star
            .profiles
            .iter()
            .find(|p| p.id == other)
            .unwrap()
            .favorite
    );
    let left = apply(
        &data,
        Op::TrashSelected {
            ids: vec![first.clone()],
        },
    )
    .unwrap();
    assert_eq!(left.active, other);
    assert_eq!(left.deleted[0].id, first);
    assert_eq!(left.profiles.len(), 1);
    assert!(apply(
        &data,
        Op::TrashSelected {
            ids: vec![other.clone(), first.clone()]
        }
    )
    .is_err());
    assert_eq!(state(&data).unwrap(), left);
    apply(&data, Op::Restore { id: first.clone() }).unwrap();
    assert!(get(&data, &first).unwrap().favorite);
    assert!(data.join(ACTIVE).join(other).is_dir());
}

#[test]
fn title_limit_keeps_old_profiles_readable_and_new_preference_is_durable() {
    let (_owner, data) = root();
    let id = state(&data).unwrap().active;
    let old = "д".repeat(48);
    open(&data)
        .unwrap()
        .execute("UPDATE profiles SET name=?1", [&old])
        .unwrap();
    assert_eq!(get(&data, &id).unwrap().name, old);
    assert!(apply(
        &data,
        Op::Rename {
            id: id.clone(),
            name: "Я".repeat(25),
            expected: None
        }
    )
    .is_err());
    assert!(apply(
        &data,
        Op::Create {
            name: "Я".repeat(25),
            version: "1.20.1".into(),
            loader: "forge".into(),
            loader_version: None,
            optimize: false
        }
    )
    .is_err());
    let name = "🧊".repeat(24);
    apply(
        &data,
        Op::Rename {
            id: id.clone(),
            name: name.clone(),
            expected: Some(old),
        },
    )
    .unwrap();
    assert_eq!(get(&data, &id).unwrap().name, name);
    for enabled in [false, true] {
        apply(&data, Op::StarterPreference { enabled }).unwrap();
        assert_eq!(
            load_key(&data, "bh4:starterEnabled").unwrap().as_deref(),
            Some(if enabled { "1" } else { "0" })
        );
    }
}

#[test]
fn home_is_seeded_once_and_does_not_follow_the_working_profile() {
    let (_owner, data) = root();
    let first = state(&data).unwrap().active;
    let second = create_fabric(&data).active;
    let third = create_fabric(&data).active;
    let read_home = |s: &State| s.home.as_ref().unwrap_or(&s.active).clone();
    let context = |id: &str| Op::SelectContext { id: id.to_owned() };
    let select = |id: &str| Op::Select { id: id.to_owned() };
    // Simulate R67.5 with a non-first active profile and no Home key.
    let db = open(&data).unwrap();
    db.execute("DELETE FROM settings WHERE key=?1", [HOME]).unwrap();
    set(&db, "active", &second).unwrap();
    drop(db);
    let s = apply(&data, context(&third)).unwrap();
    assert_eq!(s.active, third);
    assert_eq!(read_home(&s), second);
    assert_eq!(state(&data).unwrap(), s);
    assert!(apply(&data, select("missing")).is_err());
    assert_eq!(state(&data).unwrap(), s);
    assert_eq!(read_home(&apply(&data, select(&first)).unwrap()), first);
    let fourth = create_fabric(&data).active;
    assert_eq!(read_home(&state(&data).unwrap()), first);
    apply(&data, context(&second)).unwrap();
    apply(&data, Op::Favorite { id: fourth.clone(), favorite: true }).unwrap();
    let s = apply(&data, Op::Delete { id: first.clone() }).unwrap();
    assert_eq!(s.active, second);
    assert_eq!(read_home(&s), s.profiles[0].id);
    assert_eq!(read_home(&s), fourth);
    let s = apply(&data, Op::Restore { id: first }).unwrap();
    assert_eq!(read_home(&s), fourth);
    let ids = s.profiles.into_iter().map(|p| p.id).collect();
    let s = apply(&data, Op::TrashAll { ids }).unwrap();
    assert_eq!(read_home(&s), "");
    let s = create_fabric(&data);
    assert_eq!(read_home(&s), s.profiles[0].id);
}
