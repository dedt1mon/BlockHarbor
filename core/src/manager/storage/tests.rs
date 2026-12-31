use super::*;
use crate::{manager::Progress, profiles::Op as ProfileOp};
use rusqlite::Connection;
use serde_json::json;
use std::{fs, path::PathBuf, sync::Arc};

fn fixture() -> (tempfile::TempDir, Arc<Manager>, String, PathBuf) {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let id = m.library(None).unwrap().active;
    (tmp, m, id, data)
}
fn put(p: impl AsRef<Path>, data: &[u8]) {
    let p = p.as_ref();
    fs::create_dir_all(p.parent().unwrap()).unwrap();
    fs::write(p, data).unwrap();
}
fn view(m: &Manager) -> Stats {
    m.storage(Op::Stats {}).unwrap()
}
fn erase(s: &Stats) -> Op {
    Op::DeleteInstances {
        count: s.count,
        token: s.token.clone(),
    }
}

#[test]
fn only_explicit_categories_and_no_untrusted_paths() {
    for op in [
        json!({"action":"stats","path":"."}),
        json!({"action":"clean","category":"instances"}),
        json!({"action":"clean","category":"logs","root":".."}),
        json!({"action":"deleteInstances","count":1}),
        json!({"action":"clean","category":"libraries"}),
        json!({"action":"deleteInstances","count":0,"token":"","paths":[]}),
    ] {
        assert!(serde_json::from_value::<Op>(op).is_err());
    }
}

#[test]
fn measures_active_trash_and_auxiliary_windows_once_and_preserves_personal_files() {
    let (_tmp, m, id, data) = fixture();
    let root = data.join("instances").join(&id);
    let run = data.join(format!("game-runs/{id}/slot-1"));
    let saved = [
        root.join("saves/World/level.dat"),
        root.join("saves/World/logs/blockharbor-12345678901234567890123456789012.log"),
        root.join("mods/sodium.jar"),
        root.join("screenshots/screen.png"),
        root.join("logs/latest.log"),
        root.join("logs/family.txt"),
        root.join("logs/current.zip"),
        root.join("crash-reports/notes.txt"),
        root.join("options.txt"),
        run.join("logs/debug.log"),
        root.join("cache/icons/custom.png"),
    ];
    let logs = [
        root.join("crash-reports/crash-2026-12-27_00.00.00-client.txt"),
        root.join("logs/2025-04-22-2.log.gz"),
        run.join("hs_err_pid2345.log"),
        run.join("logs/blockharbor-12345678901234567890123456789012.log"),
    ];
    for path in saved.iter().chain(logs.iter()) {
        put(path, b"123");
    }
    let outsider = data.join("instances/unmanaged/logs/2026-12-22-4.log.gz");
    put(&outsider, b"unknown");
    let stats = view(&m);
    assert_eq!(stats.count, 1);
    assert_eq!(stats.instances, 3 * (saved.len() + logs.len()) as u64);
    assert_eq!(stats.logs, 12);
    let s = m
        .storage(Op::Clean {
            category: Category::Logs,
        })
        .unwrap();
    assert_eq!((s.removed_files, s.removed, s.logs), (4, 12, 0));
    assert!(logs.iter().all(|p| !p.exists()));
    assert!(saved.iter().all(|p| p.exists()));
    assert!(outsider.exists());
    assert_eq!(m.storage(erase(&stats)).unwrap_err(), STALE);
    m.library(Some(ProfileOp::Delete { id })).unwrap();
    let trash = view(&m);
    assert_eq!(
        (trash.count, trash.deleted_count, trash.instances),
        (1, 1, 3 * saved.len() as u64)
    );
}

#[test]
fn clearing_uses_real_download_names_and_api_db_not_settings_or_user_content() {
    let (_tmp, m, id, data) = fixture();
    let cached = [
        data.join("pack-cache-v1").join("a".repeat(128)),
        data.join("pack-cache-v1/pack-A67Nri.part"),
        data.join("game/libraries/org/thing/.tmp1k2m3N.part"),
        data.join(format!("cache/icons/{}.png", "c".repeat(64))),
        data.join(format!("cache/http/{}.json", "3".repeat(64))),
    ];
    let keep = [
        data.join("pack-cache-v1/MyMap.zip"),
        data.join("cache/icons/custom.png"),
        data.join("shell-icons/winter.ico"),
        data.join("downloads/export.zip"),
        data.join("game/versions/1.8/1.8.jar"),
        data.join("game/assets/objects/abc"),
        data.join(format!("instances/{id}/resourcepacks/map.zip")),
        data.join("settings.sqlite3"),
        data.join("game/libraries/org/thing/custom.part"),
        data.join("recovery/save.zip"),
    ];
    for path in &cached {
        put(path, b"abcd");
    }
    for path in &keep {
        if !path.exists() {
            put(path, b"keep");
        }
    }
    let path = data.join("modrinth.sqlite3");
    {
        let db = Connection::open(&path).unwrap();
        db.execute_batch("CREATE TABLE responses_v1(key TEXT PRIMARY KEY,created INTEGER,body BLOB);
            CREATE TABLE response_budget(id INTEGER PRIMARY KEY,newest INTEGER,entries INTEGER,bytes INTEGER);
            INSERT INTO responses_v1 VALUES('icon',0,zeroblob(100000));
            INSERT INTO response_budget VALUES(1,0,1,100000);").unwrap();
    }
    let n = fs::metadata(&path).unwrap().len();
    assert_eq!(view(&m).cache, n + 20);
    let done = m
        .storage(Op::Clean {
            category: Category::Cache,
        })
        .unwrap();
    assert_eq!(done.removed_files, 5);
    assert_eq!(done.removed, 20 + n - fs::metadata(&path).unwrap().len());
    assert_eq!(done.cache, 0);
    assert!(keep.iter().all(|p| p.exists()));
    assert!(cached.iter().all(|p| !p.exists()));
    let db = Connection::open(&path).unwrap();
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM responses_v1", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        0
    );
    assert_eq!(m.library(None).unwrap().active, id);
    assert_eq!(
        m.storage(Op::Clean {
            category: Category::Cache
        })
        .unwrap()
        .removed,
        0
    );
}

#[test]
fn locked_or_foreign_catalog_is_not_recreated() {
    let (_tmp, m, _, data) = fixture();
    let path = data.join("modrinth.sqlite3");
    let db = Connection::open(&path).unwrap();
    db.execute_batch("CREATE TABLE notes(name); INSERT INTO notes VALUES('precious');")
        .unwrap();
    for sql in ["BEGIN EXCLUSIVE", "ROLLBACK"] {
        db.execute_batch(sql).unwrap();
        let s = m
            .storage(Op::Clean {
                category: Category::Cache,
            })
            .unwrap();
        assert!(s.skipped > 0);
        assert_eq!(s.removed, 0);
    }
    assert_eq!(
        db.query_row("SELECT name FROM notes", [], |r| r.get::<_, String>(0))
            .unwrap(),
        "precious"
    );
}

#[test]
fn games_and_writers_only_allow_reading() {
    let (_tmp, m, _, data) = fixture();
    let file = data.join("pack-cache-v1/pack-abcdef.part");
    put(&file, b"cache");
    for running in [true, false] {
        *m.job() = Progress {
            running,
            playing: !running,
            ..Default::default()
        };
        let s = view(&m);
        assert!(s.locked && s.token.is_empty());
        assert_eq!(s.cache, 5);
        for category in [Category::Cache, Category::Logs, Category::Runtimes] {
            assert_eq!(m.storage(Op::Clean { category }).unwrap_err(), BUSY);
        }
        assert!(file.exists());
    }
    *m.job() = Progress::default();
    let _read = m.user_access().unwrap();
    assert_eq!(
        m.storage(Op::Clean {
            category: Category::Cache
        })
        .unwrap_err(),
        BUSY
    );
    assert!(file.exists());
}

#[test]
fn destructive_review_expires_is_consumed_and_rejects_changes() {
    let (_tmp, m, id, data) = fixture();
    let s = view(&m);
    let action = Op::DeleteInstances {
        count: 2,
        token: s.token.clone(),
    };
    assert_eq!(m.storage(action).unwrap_err(), STALE);
    assert_eq!(m.storage(erase(&s)).unwrap_err(), STALE);
    let s = view(&m);
    m.storage_preview.lock().unwrap().as_mut().unwrap().when -= LIFETIME;
    assert_eq!(m.storage(erase(&s)).unwrap_err(), STALE);
    let s = view(&m);
    let world = data.join(format!("instances/{id}/saves/World/level.dat"));
    put(&world, b"new");
    assert_eq!(m.storage(erase(&s)).unwrap_err(), STALE);
    let s = view(&m);
    m.library(Some(ProfileOp::Rename {
        id: id.clone(),
        name: "Rename".into(),
        expected: None,
    }))
    .unwrap();
    assert_eq!(m.storage(erase(&s)).unwrap_err(), STALE);
    assert!(world.is_file());
}

#[test]
fn bulk_erase_covers_the_reviewed_trash_and_runs_but_excludes_external_backups() {
    let (_tmp, m, id, data) = fixture();
    let trash = data.join(format!("instances/{id}/saves/x/level.dat"));
    put(&trash, b"a");
    m.library(Some(ProfileOp::Delete { id: id.clone() }))
        .unwrap();
    let new = m
        .library(Some(ProfileOp::Create {
            name: "World".into(),
            version: "1.20.1".into(),
            loader: "fabric".into(),
            loader_version: None,
            optimize: true,
        }))
        .unwrap()
        .active;
    let root = data.join(format!("instances/{new}"));
    put(root.join("saves/2/level.dat"), b"ab");
    put(
        data.join(format!("game-runs/{new}/slot-1/screenshots/x.png")),
        b"abcd",
    );
    let keep = [
        data.join(format!("recovery/{id}/save.zip")),
        data.join("instances/custom/readme"),
        data.join("game/shared.jar"),
    ];
    for p in &keep {
        put(p, b"keep");
    }
    m.library(Some(ProfileOp::Season {
        season: "summer".into(),
    }))
    .unwrap();
    let s = view(&m);
    assert_eq!((s.count, s.deleted_count, s.instances), (2, 1, 7));
    let done = m.storage(erase(&s)).unwrap();
    assert_eq!(
        (done.count, done.removed_count, done.removed, done.skipped),
        (0, 2, 7, 0)
    );
    assert!(done.removed_ids.contains(&new) && done.removed_ids.contains(&id));
    let state = m.library(None).unwrap();
    assert!(state.profiles.is_empty() && state.deleted.is_empty() && state.active.is_empty());
    assert_eq!(state.season, "summer");
    assert!(keep.iter().all(|p| p.exists()));
    assert!(!root.exists() && !data.join(format!("deleted-instances/{id}")).exists());
    assert_eq!(m.storage(erase(&s)).unwrap_err(), STALE);
    drop(m);
    assert!(Manager::open(data)
        .unwrap()
        .library(None)
        .unwrap()
        .profiles
        .is_empty());
}

#[cfg(unix)]
#[test]
fn symlinks_hardlinks_and_read_only_files_are_skipped() {
    use std::os::unix::fs::symlink;
    let (tmp, m, id, data) = fixture();
    let file = tmp.path().join("keep");
    put(&file, b"safe");
    let root = data.join("pack-cache-v1");
    fs::create_dir_all(&root).unwrap();
    fs::hard_link(&file, root.join("c".repeat(128))).unwrap();
    symlink(&file, root.join("d".repeat(128))).unwrap();
    symlink(tmp.path(), data.join("cache")).unwrap();
    let read_only = root.join("e".repeat(128));
    put(&read_only, b"locked");
    let mut perm = read_only.metadata().unwrap().permissions();
    perm.set_readonly(true);
    fs::set_permissions(&read_only, perm).unwrap();
    let clean = root.join("f".repeat(128));
    put(&clean, b"clear");
    symlink(&file, data.join(format!("instances/{id}/link"))).unwrap();
    let done = m
        .storage(Op::Clean {
            category: Category::Cache,
        })
        .unwrap();
    assert_eq!(done.removed, 5);
    assert!(done.skipped >= 5 && done.token.is_empty());
    assert_eq!(fs::read(&file).unwrap(), b"safe");
    assert!(read_only.exists());
    assert!(!clean.exists());
}

#[test]
fn log_cleanup_only_removes_generated_names_in_managed_folders() {
    let (_tmp, m, id, data) = fixture();
    let root = data.join("instances").join(&id);
    let run = data.join("game-runs").join(&id);
    let archive = "logs/2026-12-27-12.log.gz";
    let crash = "crash-reports/crash-2026-12-27_12.30.00-server.txt";
    let keep = [
        root.join("crash-reports/crash-notes.txt"),
        root.join("crash-reports/crash-2026-12-27_12.30.00-personal.txt"),
        root.join("logs/2026-12-27--.log.gz"),
        root.join("logs/latest.log"),
        root.join("saves/world").join(crash),
        run.join("slot-0").join(archive),
        run.join("slot-01").join(archive),
        run.join("slot-127/screenshots").join(crash),
    ];
    let purge = [
        root.join(crash),
        root.join(archive),
        run.join("slot-127").join(crash),
    ];
    for file in keep.iter().chain(purge.iter()) {
        put(file, b"123");
    }
    assert_eq!(view(&m).logs, 9);
    let stats = m
        .storage(Op::Clean {
            category: Category::Logs,
        })
        .unwrap();
    assert_eq!((stats.removed_files, stats.removed, stats.logs), (3, 9, 0));
    assert!(keep.iter().all(|p| p.exists()));
    assert!(purge.iter().all(|p| !p.exists()));
}

#[test]
fn cache_scan_without_profiles_still_respects_directory_boundaries() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path();
    let keep = [
        data.join("game/assets-private/.tmpX2Y3Z4.part"),
        data.join("game/worlds/.tmpX2Y3Z4.part"),
        data.join("cache/icons/sub")
            .join(format!("{}.png", "1".repeat(64))),
        data.join("backups/pack-cache-v1").join("a".repeat(128)),
        data.join("game/assets/objects/01").join("1".repeat(40)),
    ];
    for file in &keep {
        put(file, b"keep");
    }
    let eligible = data.join("game/assets/objects/01/.tmpX2Y3Z4.part");
    put(&eligible, b"temp");
    let mut report = Stats::default();
    super::inventory::clean(
        data,
        &crate::profiles::State {
            profiles: vec![],
            deleted: vec![],
            active: String::new(),
            home: None,
            season: String::new(),
        },
        Category::Cache,
        &mut report,
    )
    .unwrap();
    assert_eq!(report.removed, 4);
    assert!(keep.iter().all(|p| p.exists()));
    assert!(!eligible.exists());
}

#[test]
fn shared_sizes_track_nested_writes_even_when_folder_entries_do_not_change() {
    let (_tmp, m, id, data) = fixture();
    let asset = data.join("game/assets/objects/62/file");
    let jar = data.join("game/libraries/org/example/module.jar");
    let world = data.join("instances").join(id).join("saves/Мир/level.dat");
    put(&asset, b"a");
    put(&jar, b"jar");
    put(&world, b"world");
    let initial = view(&m);
    let warm = view(&m);
    assert_eq!(initial.total, warm.total);
    assert_ne!(initial.token, warm.token);
    put(&asset, &[5; 1001]);
    let after_asset = view(&m);
    assert_eq!(after_asset.total, warm.total + 1000);
    put(&jar, &[6; 303]);
    let after_jar = view(&m);
    assert_eq!(after_jar.total, warm.total + 1300);
    fs::remove_file(&asset).unwrap();
    assert_eq!(view(&m).total, warm.total + 299);
    put(&world, b"world changed");
    assert_eq!(m.storage(erase(&after_jar)).unwrap_err(), STALE);
    let current = view(&m);
    assert_eq!(current.instances, 13);
    assert!(m.storage(erase(&current)).is_ok());
    assert_eq!(fs::metadata(jar).unwrap().len(), 303);
}

#[test]
fn added_download_is_not_hidden_by_a_warm_shared_total() {
    let (_tmp, m, _id, data) = fixture();
    let root = data.join("game/assets");
    let regular = root.join("objects/00/original");
    put(&regular, b"keep");
    let before = view(&m);
    let abandoned = root.join("new/nested/.tmpA12345.part");
    put(&abandoned, b"remove");
    let changed = view(&m);
    assert_eq!(changed.cache, before.cache + 6);
    assert_eq!(changed.total, before.total + 6);
    let result = m
        .storage(Op::Clean {
            category: Category::Cache,
        })
        .unwrap();
    assert_eq!(result.removed_files, 1);
    assert_eq!(result.cache, before.cache);
    assert_eq!(result.total, before.total);
    assert!(!abandoned.exists());
    assert_eq!(fs::read(regular).unwrap(), b"keep");
}

#[cfg(target_os = "linux")]
#[test]
fn a_read_reuses_only_a_live_snapshot_and_discards_lost_roots() {
    use std::{os::unix::fs::symlink, time::Duration};
    let (tmp, m, _, data) = fixture();
    let game = data.join("game");
    let tree = game.join("assets");
    put(tree.join("objects/00/1"), b"12");
    let a = view(&m);
    let taken = || {
        m.storage_totals.lock().unwrap().0[0]
            .as_ref()
            .unwrap()
            .taken
    };
    let first = taken();
    assert_eq!(view(&m).total, a.total);
    assert_eq!(first, taken());
    m.storage_totals.lock().unwrap().0[0]
        .as_mut()
        .unwrap()
        .taken -= Duration::from_secs(61);
    assert_eq!(view(&m).total, a.total);
    assert_ne!(first, taken());
    fs::rename(&tree, tmp.path().join("moved")).unwrap();
    put(tree.join("objects/00/1"), b"longer");
    assert_eq!(view(&m).total, a.total + 4);
    let foreign = tmp.path().join("foreign");
    put(foreign.join(".tmp123456.part"), b"external");
    symlink(&foreign, tree.join("redirect")).unwrap();
    let after = view(&m);
    assert!(after.skipped > 0);
    assert_eq!(after.total, a.total + 4);
    assert!(m.storage_totals.lock().unwrap().0[0].is_none());
    assert_eq!(
        m.storage(Op::Clean {
            category: Category::Cache
        })
        .unwrap()
        .removed_files,
        0
    );
    assert!(foreign.join(".tmp123456.part").exists());
}

#[test]
fn a_warm_game_total_cannot_authorize_an_old_review() {
    let (_tmp, m, id, data) = fixture();
    put(data.join("game/libraries/example/module.jar"), b"library");
    let world = data.join("instances").join(id).join("saves/Мир/level.dat");
    put(&world, b"abc");
    view(&m);
    let a = view(&m);
    put(&world, b"new world");
    assert_eq!(m.storage(erase(&a)).unwrap_err(), STALE);
    assert_eq!(fs::read(world).unwrap(), b"new world");
}

#[test]
fn branch_totals_track_game_changes_and_never_authorize_stale_erasure() {
    let (_tmp, m, id, data) = fixture();
    let root = data.join("instances").join(&id);
    for name in ["saves", "mods", "resourcepacks", "shaderpacks"] {
        for i in 0..70 {
            put(root.join(name).join(format!("test/file{i}")), b"ab");
        }
    }
    let first = view(&m);
    assert_eq!(first.instances, 560);
    let warmed = view(&m);
    assert_eq!(warmed.instances, first.instances);
    #[cfg(target_os = "linux")]
    assert_eq!(m.storage_totals.lock().unwrap().1.len(), 4);
    let log = root.join("logs/2026-12-28-2.log.gz");
    put(&log, b"abcdef");
    assert_eq!(view(&m).logs, 6);
    let clean = m
        .storage(Op::Clean {
            category: Category::Logs,
        })
        .unwrap();
    assert_eq!(clean.instances, 560);
    let world = root.join("saves/test/file6");
    put(&world, b"changed");
    assert_eq!(m.storage(erase(&clean)).unwrap_err(), STALE);
    assert_eq!(view(&m).instances, 565);
    fs::remove_file(root.join("mods/test/file4")).unwrap();
    fs::rename(root.join("resourcepacks"), root.join("saved-old")).unwrap();
    put(root.join("resourcepacks/new"), b"new");
    assert_eq!(view(&m).instances, 566);
    let ok = view(&m);
    assert_eq!(m.storage(erase(&ok)).unwrap().removed_count, 1);
}

#[test]
fn trash_all_checks_every_running_profile_before_moving_anything() {
    let (_tmp, m, id, data) = fixture();
    let op = || ProfileOp::TrashAll {
        ids: vec![id.clone()],
    };
    *m.job() = Progress {
        playing: true,
        id: id.clone(),
        ..Progress::default()
    };
    assert!(m.library(Some(op())).is_err());
    assert!(data.join("instances").join(&id).is_dir());
    *m.job() = Progress::default();
    assert_eq!(m.library(Some(op())).unwrap().deleted.len(), 1);
}

#[test]
fn r64_cold_roots_merge_while_playing_and_keep_review_checks() {
    let (_tmp, m, id, data) = fixture();
    let root = data.join("instances").join(&id);
    let world = root.join("saves/world/level.dat");
    let log = root.join("logs/2026-12-30-1.log.gz");
    let asset = data.join("game/assets/objects/00/01");
    let cache = data.join("pack-cache-v1").join("d".repeat(128));
    put(&world, b"saved");
    put(&log, b"log");
    put(&cache, b"cache");
    put(&asset, b"resource");
    *m.job() = Progress {
        playing: true,
        ..Default::default()
    };
    let first = view(&m);
    assert_eq!((first.instances, first.logs, first.cache), (8, 3, 5));
    assert!(first.locked && first.token.is_empty());
    assert!(m.storage_totals.lock().unwrap().1.is_empty());
    put(&world, b"changed");
    put(&asset, b"file");
    let second = view(&m);
    assert_eq!(second.total, first.total - 2);
    assert_eq!(second.instances, 10);
    assert!(second.locked && second.token.is_empty());
    *m.job() = Progress::default();
    let unlocked = view(&m);
    assert_eq!(unlocked.total, second.total);
    assert!(!unlocked.token.is_empty());
    put(&world, b"another saved world");
    assert_eq!(m.storage(erase(&unlocked)).unwrap_err(), STALE);
    assert!(world.exists() && log.exists() && asset.exists() && cache.exists());
}

#[test]
fn r64_branch_crosses_cache_boundary_without_losing_file_changes() {
    let (_tmp, m, id, data) = fixture();
    let pack = data.join("instances").join(&id).join("resourcepacks");
    for i in 0..63 {
        put(pack.join(format!("pack-{i}.zip")), b"abc");
    }
    assert_eq!(view(&m).instances, 189);
    assert!(m.storage_totals.lock().unwrap().1.is_empty());
    put(pack.join("extra.zip"), b"abc");
    let old = view(&m);
    assert_eq!(old.instances, 192);
    #[cfg(target_os = "linux")]
    assert_eq!(m.storage_totals.lock().unwrap().1.len(), 1);
    fs::remove_file(pack.join("pack-2.zip")).unwrap();
    assert_eq!(m.storage(erase(&old)).unwrap_err(), STALE);
    assert_eq!(view(&m).instances, 189);
    assert!(m.storage_totals.lock().unwrap().1.is_empty());
}

#[test]
fn r66_partial_asset_rescan_matches_a_fresh_walk_after_each_kind_of_edit() {
    let (tmp, m, _, data) = fixture();
    let root = data.join("game/assets/objects");
    let file = root.join("00/object");
    let stable = root.join("01/object");
    let neighbour = root.join("11/object");
    put(&file, b"ab");
    put(&stable, b"cd");
    put(&neighbour, b"ef");
    let initial = view(&m);
    #[cfg(target_os = "linux")]
    let unchanged = {
        let saved = m.storage_totals.lock().unwrap();
        assert_eq!(saved.2.entries.len(), 3);
        saved.2.entries[stable.parent().unwrap()].taken
    };
    put(&file, b"abcdef");
    let resized = view(&m);
    assert_eq!(resized.total, initial.total + 4);
    #[cfg(target_os = "linux")]
    {
        let saved = m.storage_totals.lock().unwrap();
        assert_eq!(saved.2.entries[stable.parent().unwrap()].taken, unchanged);
        assert_eq!(saved.2.entries[file.parent().unwrap()].bytes, 6);
    }
    // A parent root hit is only safe if its replacement watch saw reused
    // folders too. Modify that folder immediately after a partial refresh.
    put(&stable, b"g");
    assert_eq!(view(&m).total, initial.total + 3);
    let nested = root.join("01/subdir/file");
    put(&nested, b"x");
    assert_eq!(view(&m).total, initial.total + 4);
    assert!(!m
        .storage_totals
        .lock()
        .unwrap()
        .2
        .entries
        .contains_key(stable.parent().unwrap()));
    put(&nested, b"abcd");
    assert_eq!(view(&m).total, initial.total + 7);
    fs::rename(root.join("11"), tmp.path().join("old-shard")).unwrap();
    put(&neighbour, b"xyz");
    assert_eq!(view(&m).total, initial.total + 8);
    let part = root.join("00/.tmpA12345.part");
    put(&part, b"");
    let before = view(&m);
    assert_eq!(before.total, initial.total + 8);
    assert!(m.storage_totals.lock().unwrap().0[0].is_none());
    put(&part, b"ready");
    let dirty = view(&m);
    assert_eq!(dirty.cache, 5);
    let done = m
        .storage(Op::Clean {
            category: Category::Cache,
        })
        .unwrap();
    assert_eq!((done.total, done.removed_files), (before.total, 1));
    *m.storage_totals.lock().unwrap() = Default::default();
    let full = view(&m);
    assert_eq!((full.total, full.cache), (done.total, done.cache));
    assert_eq!(fs::read(&file).unwrap(), b"abcdef");
    assert_eq!(fs::read(&nested).unwrap(), b"abcd");
}

#[test]
fn r66_partial_profile_probe_cannot_double_count_or_validate_an_old_review() {
    let (_tmp, m, id, data) = fixture();
    let dir = data.join("instances").join(&id).join("saves");
    for i in 0..60 {
        put(dir.join(format!("a/{i}")), b"xx");
    }
    put(dir.join("b/0"), b"abc");
    assert_eq!(view(&m).instances, 123);
    for i in 1..=5 {
        put(dir.join(format!("b/{i}")), b"abcd");
    }
    let reviewed = view(&m);
    assert_eq!(reviewed.instances, 143);
    assert!(!reviewed.token.is_empty());
    put(dir.join("a/2"), b"abc");
    assert_eq!(m.storage(erase(&reviewed)).unwrap_err(), STALE);
    assert_eq!(view(&m).instances, 144);
}
