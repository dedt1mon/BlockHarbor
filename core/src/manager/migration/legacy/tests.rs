use super::super::files;
use super::*;
use tempfile::{tempdir, TempDir};

const A: &str = "0123456789abcdef0123456789abcdef";
const B: &str = "aaaaaaaaaaaaaaaabbbbbbbbbbbbbbbb";
const S: &str = "2d846c3476004e78a086f214a4b7158e";

/// A minimal 3.0.1 database, deliberately not initialized via profiles::open.
fn fixture() -> (TempDir, PathBuf, PathBuf) {
    let dir = tempdir().unwrap();
    let old = dir.path().join("Данные #1%").join("BlockHarbor");
    let dev = dir.path().join("BlockHarbor-4");
    fs::create_dir_all(&old).unwrap();
    Connection::open(old.join(DB)).unwrap().execute_batch("
    CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
    CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE deleted_profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
    CREATE TABLE build_purges(id TEXT PRIMARY KEY, completed INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE build_details(profile TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '', group_name TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0, color TEXT NOT NULL DEFAULT 'green', cover TEXT NOT NULL DEFAULT '');
    CREATE TABLE wardrobe(id TEXT PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL, model TEXT NOT NULL, created REAL NOT NULL);
    CREATE TABLE wardrobe_players(skin TEXT PRIMARY KEY, player INTEGER NOT NULL);
    CREATE TABLE play_activity_days(profile TEXT NOT NULL,day TEXT NOT NULL,first_seen REAL NOT NULL,PRIMARY KEY(profile,day));
    CREATE TABLE care_snapshots(id TEXT PRIMARY KEY,pid TEXT NOT NULL,scope TEXT NOT NULL,world TEXT NOT NULL,label TEXT NOT NULL,created REAL NOT NULL,size INTEGER NOT NULL,count INTEGER NOT NULL);
    ").unwrap();
    profiles::state(&dev).unwrap();
    (dir, old, dev)
}
fn db_at(root: &Path) -> Connection {
    Connection::open(root.join(DB)).unwrap()
}
fn write_at(root: &Path, path: &str, data: &[u8]) {
    let path = root.join(path);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, data).unwrap();
}
fn populated(root: &Path) {
    db_at(root).execute_batch(&format!("
      INSERT INTO profiles VALUES('{A}','Море','1.20.1','fabric');
      INSERT INTO deleted_profiles VALUES('{B}','Остров','1.21.1','vanilla');
      INSERT INTO build_details(profile,description,group_name,favorite,color) VALUES ('{A}','Заметки','Дом',1,'blue');
      INSERT INTO settings VALUES ('active','{A}'),('nickname','Fox_01'),('memory','3072'),('uiScale','110'),('uiFont','Tahoma'),('uiDetail:panel','#abcdef'),('uiDetail:toggle','notacolor'),('language','zh-CN'),('uiSeason','winter'),('uiAccentColor','#3aa18b'),('reducedMotion','1'),('mode','official'),('clientId','X'),('apiToken','SECRET'),('jvmArguments','-javaagent:SECRET'),('skinSharingEnabled','1');
      INSERT INTO play_activity_days VALUES('{A}','2026-10-28',1234.125);
      INSERT INTO care_snapshots VALUES('{S}','{A}','world','Дом','Снимок',1250.125,7,10);
    ")).unwrap();
    let base = root.join("instances").join(A);
    for name in [
        "saves/Дом/level.dat",
        "screenshots/Снимок.png",
        "mods/test.jar",
        "options.txt",
        "servers.dat",
        "config/opt.yml",
        "logs/latest.log",
        "bh-install.json",
        "launcher_accounts.json",
        ".bh/internal",
        "run.bat",
    ] {
        write_at(&base, name, b"user-content");
    }
    write_at(&base,".blockharbor-install.json",br#"{"version":"1.20.1","loader":"fabric","loader_version":"0.16.2","jvmArgs":["-javaagent:SECRET"]}"#);
    write_at(
        root,
        &format!("deleted-instances/{B}/saves/Old/level.dat"),
        b"archived",
    );
    write_at(root, &format!("recovery/{A}/{S}.zip"), b"archive");
    write_at(
        root,
        &format!("game-runs/{A}/slot-1/saves/Side/level.dat"),
        b"other",
    );
    write_at(
        root,
        &format!("game-runs/{A}/slot-1/mods/stale.jar"),
        b"stale",
    );
}
fn transfer(old: &Path, dev: &Path, plan: &Plan) {
    let inv = files::scan(old, &plan.copies, &mut |_| Ok(())).unwrap();
    files::copy(old, dev, &inv, &mut |_| Ok(())).unwrap();
    plan.ensure_sources(old).unwrap();
    apply(plan, dev).unwrap();
}
#[test]
fn fresh_import_preserves_profile_history_and_private_local_preferences_only() {
    let (_dir, old, dev) = fixture();
    populated(&old);
    let before = fs::read(old.join(DB)).unwrap();
    let plan = inspect(&old, &dev).unwrap();
    assert_eq!(
        (plan.profiles, plan.deleted, plan.skipped, plan.renamed),
        (1, 1, 0, 0)
    );
    assert_eq!(profiles::state(&dev).unwrap().profiles.len(), 1);
    transfer(&old, &dev, &plan);
    assert_eq!(before, fs::read(old.join(DB)).unwrap());
    assert!(!old.join("settings.sqlite3-wal").exists());
    let state = profiles::state(&dev).unwrap();
    assert_eq!(state.active, A);
    assert_eq!(state.deleted[0].id, B);
    assert!(state.profiles[0].favorite);
    assert_eq!(state.profiles[0].loader_version.as_deref(), Some("0.16.2"));
    assert_eq!(state.season, "winter");
    let player = Player::read(&dev, 1024).unwrap();
    assert_eq!(player.nickname, "Fox_01");
    assert_eq!(player.memory_mb, 3072);
    let db = db_at(&dev);
    for blocked in [
        "mode",
        "clientId",
        "apiToken",
        "skinSharingEnabled",
        "jvmArguments",
    ] {
        assert!(key(&db, blocked).unwrap().is_none());
    }
    let pref: Value =
        serde_json::from_str(&key(&db, "bh16:appearance:1").unwrap().unwrap()).unwrap();
    let extra: Value =
        serde_json::from_str(&key(&db, "bh19:appearance:1").unwrap().unwrap()).unwrap();
    assert_eq!(extra["detailColors"], json!({"panel":"#abcdef"}));
    assert_eq!(extra["fontFamily"], "Tahoma");
    assert_eq!(pref["language"], "zh-Hans");
    assert_eq!(pref["reduced"], true);
    assert_eq!(pref["scale"], 110);
    assert_eq!(pref["accentColor"], "#3aa18b");
    let count = |sql| db.query_row(sql, [], |r| r.get::<_, usize>(0)).unwrap();
    assert_eq!(count("PRAGMA user_version"), 0);
    assert_eq!(
        count("SELECT count(*) FROM play_activity_days WHERE day='2026-10-28' AND first_seen=1234"),
        1
    );
    assert_eq!(
        count("SELECT count(*) FROM care_snapshots WHERE world='Дом' AND size=7"),
        1
    );
    let base = dev.join("instances").join(A);
    for file in [
        "saves/Дом/level.dat",
        "mods/test.jar",
        "screenshots/Снимок.png",
        "config/opt.yml",
        "options.txt",
        "servers.dat",
    ] {
        assert_eq!(fs::read(base.join(file)).unwrap(), b"user-content");
    }
    for file in [
        "logs",
        "launcher_accounts.json",
        "run.bat",
        ".bh",
        "bh-install.json",
        ".blockharbor-install.json",
    ] {
        assert!(!base.join(file).exists());
    }
    assert!(dev
        .join(format!("deleted-instances/{B}/saves/Old/level.dat"))
        .is_file());
    assert!(dev.join(format!("recovery/{A}/{S}.zip")).is_file());
    let slot = dev.join(format!("game-runs/{A}/slot-1"));
    assert!(slot.join("saves/Side/level.dat").is_file());
    assert!(!slot.join("mods").exists());
    let marker: Value =
        serde_json::from_slice(&fs::read(slot.join(".blockharbor-run.json")).unwrap()).unwrap();
    assert_eq!(marker["format"], "BlockHarborGameRun/4");
    let next = inspect(&old, &dev).unwrap();
    assert!(next.empty());
    assert_eq!(next.skipped, 2);
}
#[test]
fn duplicate_ids_and_names_are_mapped_once_with_existing_dev_preferences_kept() {
    let (_dir, old, dev) = fixture();
    populated(&old);
    db_at(&dev).execute_batch(&format!("INSERT INTO profiles VALUES('{A}','море','1.21.1','vanilla');
        INSERT OR REPLACE INTO settings VALUES ('active','{A}'),('uiSeason','summer'),('bh4:player','{{\"nickname\":\"HarborFox\",\"memoryMb\":2048}}');")).unwrap();
    write_at(&dev, &format!("instances/{A}/options.txt"), b"untouched");
    let plan = inspect(&old, &dev).unwrap();
    assert_eq!(plan.renamed, 1);
    let id = plan.builds[0].id.clone();
    assert_ne!(id, A);
    assert_eq!(inspect(&old, &dev).unwrap().builds[0].id, id);
    transfer(&old, &dev, &plan);
    let state = profiles::state(&dev).unwrap();
    assert_eq!(state.profiles.len(), 3);
    assert_eq!(state.active, A);
    assert_eq!(state.season, "summer");
    assert_eq!(profiles::get(&dev, &id).unwrap().name, "Море (3.x)");
    assert!(dev
        .join(format!("instances/{id}/saves/Дом/level.dat"))
        .is_file());
    assert_eq!(
        fs::read(dev.join(format!("instances/{A}/options.txt"))).unwrap(),
        b"untouched"
    );
    assert_eq!(Player::read(&dev, 1024).unwrap().nickname, "HarborFox");
    assert_eq!(
        db_at(&dev)
            .query_row("SELECT profile FROM play_activity_days", [], |r| r
                .get::<_, String>(0))
            .unwrap(),
        id
    );
    assert!(plan.archives.is_empty()); // old ZIP carries the original profile id
    assert!(dev.join(format!("recovery/{id}/{S}.zip")).is_file());
    assert!(inspect(&old, &dev).unwrap().empty());
}
#[test]
fn explicit_primary_wardrobe_reencodes_hash_bound_skins_without_consent() {
    let (_dir, old, dev) = fixture();
    let mut buffer = Vec::new();
    let mut encoder = png::Encoder::new(&mut buffer, 64, 64);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    encoder
        .write_header()
        .unwrap()
        .write_image_data(&[3, 147, 21, 255].repeat(64 * 64))
        .unwrap();
    let hash = bh_skin::digest(&buffer);
    let file = format!("skins/{hash}.png");
    write_at(&old, &file, &buffer);
    db_at(&old).execute_batch(&format!("INSERT INTO settings VALUES('nickname','Zephyr'),('model','slim'),('skinDigest','{hash}'),('skinSharingEnabled','1');
    INSERT INTO wardrobe VALUES('{A}','Мой скин','{hash}','slim',1234.0),('{B}','Другой игрок','{hash}','classic',1222.0);
    INSERT INTO wardrobe_players VALUES('{B}',2);")).unwrap();
    let plan = inspect(&old, &dev).unwrap();
    assert!(!plan.empty());
    assert_eq!(plan.textures.len(), 1);
    write_at(&old, &file, b"tamper");
    assert!(plan.ensure_sources(&old).is_err());
    write_at(&old, &file, &buffer);
    transfer(&old, &dev, &plan);
    let wardrobe =
        manager::skins::local_wardrobe(&dev, &Player::read(&dev, 1024).unwrap()).unwrap();
    assert_eq!(wardrobe.view()["items"][0]["name"], "Мой скин");
    assert!(wardrobe.view().get("consent").is_none());
    assert!(wardrobe.sharing()["skin"].is_null());
    let (png, model) = wardrobe.active().unwrap().unwrap();
    assert_eq!(png, bh_skin::normalize(&buffer).unwrap());
    assert_eq!(model, bh_skin::Model::Slim);
    assert!(inspect(&old, &dev).unwrap().empty());
}
#[test]
fn unsupported_loaders_and_pending_purges_are_not_resurrected() {
    let (_dir, old, dev) = fixture();
    db_at(&old).execute_batch(&format!("INSERT INTO profiles VALUES('{A}','BTA','b1.7.3','bta');
        INSERT INTO deleted_profiles VALUES('{B}','Удаление','1.21.1','fabric'); INSERT INTO build_purges VALUES('{B}',0);")).unwrap();
    let plan = inspect(&old, &dev).unwrap();
    assert!(plan.empty());
    assert_eq!(plan.skipped, 2);
    assert_eq!(plan.notes.len(), 2);
}
#[test]
fn refuse_live_or_uncheckpointed_legacy_database_without_creating_sidecars() {
    let (_dir, old, dev) = fixture();
    let lock = old.join("activation-v10/.session/owner.lock");
    write_at(&old, "activation-v10/.session/owner.lock", b"old");
    let live = File::open(&lock).unwrap();
    live.try_lock_shared().unwrap();
    assert!(inspect(&old, &dev).is_err());
    drop(live);
    let plan = inspect(&old, &dev).unwrap();
    let guard = plan.lock_source(&old).unwrap().unwrap();
    assert!(File::open(&lock).unwrap().try_lock_shared().is_err());
    drop(guard);
    let wal = old.join("settings.sqlite3-wal");
    fs::write(&wal, b"outstanding").unwrap();
    assert!(inspect(&old, &dev).is_err());
    assert!(plan.ensure_sources(&old).is_err());
    assert_eq!(fs::read(&wal).unwrap(), b"outstanding");
    assert!(!old.join("settings.sqlite3-shm").exists());
}
#[test]
fn loader_stamp_is_observed_but_paths_and_unsafe_versions_are_never_imported() {
    let (_dir, old, dev) = fixture();
    populated(&old);
    let plan = inspect(&old, &dev).unwrap();
    write_at(
        &old,
        &format!("instances/{A}/.blockharbor-install.json"),
        br#"{"loader":"fabric","version":"1.20.1","loader_version":"../Other"}"#,
    );
    assert!(plan.ensure_sources(&old).is_err());
    assert!(!inspect(&old, &dev)
        .unwrap()
        .changes
        .contains_key(&format!("bh4:loaderVersion:{A}")));
}
#[test]
fn immutable_sql_rejects_bad_schema_version_and_malicious_ids() {
    let (_dir, old, dev) = fixture();
    db_at(&old).execute_batch("PRAGMA user_version=1;").unwrap();
    assert!(inspect(&old, &dev).is_err());
    db_at(&old).execute_batch("PRAGMA user_version=0; INSERT INTO profiles VALUES('../outside','ok','1.20.1','fabric');").unwrap();
    assert!(inspect(&old, &dev).is_err());
    db_at(&old)
        .execute_batch("DROP TABLE profiles; CREATE VIEW profiles AS SELECT 'x' AS id;")
        .unwrap();
    assert!(inspect(&old, &dev).is_err());
    assert_eq!(profiles::state(&dev).unwrap().profiles.len(), 1);
}
#[test]
fn sqlite_hardlinks_are_refused() {
    let (dir, old, dev) = fixture();
    fs::hard_link(old.join(DB), dir.path().join("also.sqlite3")).unwrap();
    assert!(inspect(&old, &dev).is_err());
}
#[cfg(unix)]
#[test]
fn junction_to_external_saves_is_never_followed() {
    let (dir, old, dev) = fixture();
    populated(&old);
    let base = old.join(format!("instances/{A}"));
    fs::rename(base.join("saves"), dir.path().join("outside")).unwrap();
    std::os::unix::fs::symlink(dir.path().join("outside"), base.join("saves")).unwrap();
    assert!(inspect(&old, &dev).is_err());
}
#[test]
fn new_sections_and_an_open_world_lock_invalidate_review() {
    let (_dir, old, dev) = fixture();
    populated(&old);
    let plan = inspect(&old, &dev).unwrap();
    let base = old.join("instances").join(A);
    fs::create_dir(base.join("datapacks")).unwrap();
    assert!(plan.ensure_sources(&old).is_err());
    let lock = File::create(base.join("saves/Дом/session.lock")).unwrap();
    lock.try_lock().unwrap();
    assert!(inspect(&old, &dev).is_err());
    drop(lock);
    assert!(inspect(&old, &dev).is_ok());
}
#[test]
fn nonempty_starter_keeps_its_selection() {
    let (_dir, old, dev) = fixture();
    populated(&old);
    let active = profiles::state(&dev).unwrap().active;
    write_at(&dev, &format!("instances/{active}/mods/my.jar"), b"current");
    let plan = inspect(&old, &dev).unwrap();
    assert!(!plan.changes.contains_key("active"));
    transfer(&old, &dev, &plan);
    assert_eq!(profiles::state(&dev).unwrap().active, active);
}

#[test]
fn memory_migration_keeps_dev18_fallback_and_dev19_request() {
    for (old_value, previous, expected, auto, compatible) in [
        ("auto", None, 2048, true, None),
        ("5376", None, 5376, false, Some(5120)),
        ("12288", None, 12288, false, Some(8192)),
        ("65536", None, 65536, false, Some(8192)),
        ("4096", Some((4864, false)), 4864, false, Some(5120)),
        ("4096", Some((3072, true)), 2048, true, None),
    ] {
        let (_dir, old, dev) = fixture();
        db_at(&old)
            .execute(
                "INSERT INTO settings VALUES ('nickname','Spyglass'),('memory',?1)",
                [old_value],
            )
            .unwrap();
        if let Some((memory_mb, auto)) = previous {
            let raw = Player {
                nickname: String::new(),
                memory_mb,
            }
            .preference_json(auto)
            .unwrap();
            profiles::save_key(&dev, "bh4:player", &raw).unwrap();
        }
        let plan = inspect(&old, &dev).unwrap();
        transfer(&old, &dev, &plan);
        let (p, is_auto) = Player::resolved(&dev, 2048).unwrap();
        assert_eq!(p.nickname, "Spyglass");
        assert_eq!(
            (p.memory_mb, is_auto),
            (expected.min(crate::manager::preferences::maximum()), auto)
        );
        let raw = profiles::load_key(&dev, "bh4:player").unwrap().unwrap();
        let (requested, stored_auto) = Player::parse_preference(&raw, 2048).unwrap();
        assert_eq!((requested.memory_mb, stored_auto), (expected, auto));
        let fallback: Player = serde_json::from_str(&raw).unwrap();
        assert!((1024..=8192).contains(&fallback.memory_mb));
        assert!(fallback.memory_mb.is_multiple_of(1024));
        if let Some(mb) = compatible {
            assert_eq!(fallback.memory_mb, mb);
        }
    }
}

#[test]
fn v401_preserves_unsupported_builds_as_archives_without_blocking_others() {
    for loader in ["quilt", "bta", "cleanroom"] {
        let (_dir, old, dev) = fixture();
        let cover = "a".repeat(64);
        db_at(&old).execute_batch(&format!(
            "INSERT INTO profiles VALUES('{A}','Старая сборка','1.20.1','{loader}'),
             ('{B}','Новая сборка','1.20.2','neoforge');
             INSERT INTO settings VALUES ('active','{B}'),('autoUpdate','0'),
             ('performanceMemory:{A}','3072'),('performancePreset:{A}','economy');
             INSERT INTO build_details(profile,favorite,cover) VALUES('{A}',1,'{cover}');
             INSERT INTO care_snapshots VALUES('{S}','{A}','world','World','Archive',1.0,3,1);"
        )).unwrap();
        write_at(&old, &format!("instances/{A}/saves/World/level.dat"), b"legacy");
        write_at(&old, &format!("instances/{A}/mods/old.jar"), b"old jar");
        write_at(&old, &format!("instances/{A}/options.txt"), b"config");
        write_at(&old, &format!("instances/{A}/launcher_accounts.json"), b"private");
        write_at(&old, &format!("instances/{B}/saves/New/level.dat"), b"new");
        write_at(&old, &format!("media-cache/{cover}.png"), b"cover");
        write_at(&old, &format!("recovery/{A}/{S}.zip"), b"zip");
        let before = fs::read(old.join(DB)).unwrap();
        let plan = inspect(&old, &dev).unwrap();
        assert_eq!((plan.profiles, plan.skipped), (1, 1));
        transfer(&old, &dev, &plan);
        let state = profiles::state(&dev).unwrap();
        assert_eq!(state.active, B);
        assert!(state.home.is_none());
        assert_eq!(key(&db_at(&dev), "bh4:legacyAutoUpdate").unwrap().as_deref(), Some("0"));
        assert!(!state.profiles.iter().any(|p| p.id == A));
        let folder = dev.join(format!("recovery/{A}/legacy-3x"));
        let meta: Value = serde_json::from_slice(&fs::read(folder.join("profile.json")).unwrap()).unwrap();
        assert_eq!(meta["loader"], loader);
        assert_eq!(meta["favorite"], true);
        assert_eq!(meta["preferences"]["performanceMemory"], "3072");
        assert_eq!(fs::read(folder.join("files/saves/World/level.dat")).unwrap(), b"legacy");
        assert_eq!(fs::read(folder.join("files/mods/old.jar")).unwrap(), b"old jar");
        assert_eq!(fs::read(folder.join("files/options.txt")).unwrap(), b"config");
        assert_eq!(fs::read(folder.join("cover.png")).unwrap(), b"cover");
        assert_eq!(fs::read(folder.join(format!("recovery/{S}.zip"))).unwrap(), b"zip");
        assert!(!folder.join("files/launcher_accounts.json").exists());
        assert_eq!(fs::read(dev.join(format!("instances/{B}/saves/New/level.dat"))).unwrap(), b"new");
        assert_eq!(before, fs::read(old.join(DB)).unwrap());
        assert!(inspect(&old, &dev).unwrap().empty());
    }
}

#[test]
fn v401_handles_long_duplicate_titles_missing_folders_and_keeps_v4_preferences() {
    let (_dir, old, dev) = fixture();
    let title = "Большая сборка 🌊 ".repeat(5);
    db_at(&old).execute_batch(&format!(
        "INSERT INTO profiles VALUES('{A}','{title}','1.20.1','forge'),
         ('{B}','{title}','1.20.1','forge'),('{S}','Missing','1.21','fabric');
         INSERT INTO settings VALUES ('active','{B}'),('autoUpdate','1');"
    )).unwrap();
    profiles::save_key(&dev, "bh4:legacyAutoUpdate", "0").unwrap();
    for pid in [A, B] {
        write_at(&old, &format!("instances/{pid}/saves/MyWorld/level.dat"), pid.as_bytes());
    }
    let plan = inspect(&old, &dev).unwrap();
    assert_eq!((plan.profiles, plan.renamed, plan.skipped), (2, 2, 1));
    transfer(&old, &dev, &plan);
    assert_eq!(key(&db_at(&dev), "bh4:legacyAutoUpdate").unwrap().as_deref(), Some("0"));
    let first = profiles::get(&dev, A).unwrap().name;
    let second = profiles::get(&dev, B).unwrap().name;
    assert_ne!(first, second);
    assert!(first.chars().count() <= 48 && second.chars().count() <= 48);
    for pid in [A, B] {
        let data = fs::read(dev.join(format!("recovery/{pid}/legacy-3x/profile.json"))).unwrap();
        let value: Value = serde_json::from_slice(&data).unwrap();
        assert_eq!(value["name"], title);
        assert_eq!(fs::read(dev.join(format!("instances/{pid}/saves/MyWorld/level.dat"))).unwrap(), pid.as_bytes());
    }
}

#[cfg(unix)]
#[test]
fn v401_slot_junction_is_not_followed_or_duplicated_and_private_saves_survive() {
    use std::os::unix::fs::symlink;
    let (_dir, old, dev) = fixture();
    populated(&old);
    let primary = old.join(format!("instances/{A}/saves"));
    let slot = old.join(format!("game-runs/{A}/slot-1"));
    let parked = format!("saves-before-sharing-{B}");
    fs::rename(slot.join("saves"), slot.join(&parked)).unwrap();
    symlink(&primary, slot.join("saves")).unwrap();
    let plan = inspect(&old, &dev).unwrap();
    transfer(&old, &dev, &plan);
    let imported = dev.join(format!("game-runs/{A}/slot-1"));
    assert!(!imported.join("saves").exists());
    assert_eq!(fs::read(imported.join(&parked).join("Side/level.dat")).unwrap(), b"other");
    assert!(dev.join(format!("instances/{A}/saves/Дом/level.dat")).exists());
    fs::remove_file(slot.join("saves")).unwrap();
    symlink(&dev, slot.join("saves")).unwrap();
    assert!(plan.ensure_sources(&old).is_err());
}

#[test]
fn v401_secondary_wardrobes_stay_separate_and_old_startup_opt_out_is_respected() {
    let (_dir, old, dev) = fixture();
    let mut buffer = Vec::new();
    let mut encoder = png::Encoder::new(&mut buffer, 64, 64);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.write_header().unwrap()
        .write_image_data(&[40, 100, 240, 255].repeat(4096)).unwrap();
    let hash = bh_skin::digest(&buffer);
    write_at(&old, &format!("skins/{hash}.png"), &buffer);
    db_at(&old).execute_batch(&format!(
        "INSERT INTO settings VALUES('nickname','Primary'),('launcherPlayer:2:nickname','Secondary'),
         ('launcherPlayer:2:skinDigest','{hash}'),('launcherPlayer:2:model','slim'),
         ('checkUpdatesOnStart','0');
         INSERT INTO wardrobe VALUES('{A}','Guest','{hash}','slim',1234.0);
         INSERT INTO wardrobe_players VALUES('{A}',2);"
    )).unwrap();
    let plan = inspect(&old, &dev).unwrap();
    assert_eq!(plan.textures.len(), 1);
    transfer(&old, &dev, &plan);
    let primary = Player::read(&dev, 2048).unwrap();
    assert_eq!(primary.nickname, "Primary");
    let secondary = Player { nickname: "Secondary".into(), memory_mb: 2048 };
    let first = manager::skins::local_wardrobe(&dev, &primary).unwrap();
    let second = manager::skins::local_wardrobe(&dev, &secondary).unwrap();
    assert!(first.active().unwrap().is_none());
    assert_eq!(second.active().unwrap().unwrap().1, bh_skin::Model::Slim);
    assert_eq!(second.view()["items"][0]["name"], "Guest");
    assert_eq!(key(&db_at(&dev), "bh4:legacyAutoUpdate").unwrap().as_deref(), Some("0"));
    assert!(inspect(&old, &dev).unwrap().empty());
}
