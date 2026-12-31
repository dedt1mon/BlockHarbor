use super::*;
use std::thread::sleep;
use tempfile::{tempdir, TempDir};

fn new() -> (TempDir, Arc<Manager>) {
    let temp = tempdir().unwrap();
    let m = Manager::open(temp.path().join("BlockHarbor-4")).unwrap();
    (temp, m)
}
fn call(m: &Arc<Manager>, op: Op) -> Result<State> {
    m.migration(op, || panic!("unexpected picker"))
}
fn done(m: &Arc<Manager>, op: Op) -> State {
    let mut v = call(m, op).unwrap();
    let start = Instant::now();
    while v.busy {
        assert!(start.elapsed() < Duration::from_secs(30));
        sleep(Duration::from_millis(3));
        v = call(m, Op::Status {}).unwrap()
    }
    v
}
fn prepare(m: &Arc<Manager>, action: Action, id: Option<String>) -> String {
    let v = done(m, Op::Preview { action, id });
    assert_eq!(v.error, "");
    let p = v.preview.unwrap();
    assert!(p.can_apply);
    p.token
}
fn run(m: &Arc<Manager>, action: Action, id: Option<String>) -> State {
    let token = prepare(m, action, id);
    let s = done(m, Op::Apply { token });
    assert_eq!(s.error, "");
    if s.reload {
        call(m, Op::Ack {}).unwrap();
    }
    s
}
fn put(p: &Path, v: &[u8]) {
    fs::create_dir_all(p.parent().unwrap()).unwrap();
    fs::write(p, v).unwrap()
}
fn snapshot(m: &Manager, id: &str) -> PathBuf {
    vault::vault(&m.data, false).unwrap().join(id)
}

#[test]
fn restores_and_undoes_across_restart_without_replacing_current_credentials_or_updates() {
    let (_temp, m) = new();
    let data = m.data.clone();
    let world = data.join("game-runs/team/slot-1/saves/Mир/level.dat");
    let skin = data.join("skins/private.png");
    let backup = data.join("recovery/team/old.zip");
    let update = data.join("updates/fixture.bin");
    let game = data.join("game/test");
    let old_account = "DO_NOT_PUBLISH_THIS_ACCOUNT_REFERENCE";
    profiles::save_key(&data, auth::STORE, old_account).unwrap();
    for file in [&world, &skin, &backup, &game, &update] {
        put(file, b"v1")
    }
    let v = run(&m, Action::Backup, None);
    assert!(!v.reload);
    assert!(v.rollback_id.is_none());
    let id = v.backups[0].id.clone();
    let root = snapshot(&m, &id).join("BlockHarbor-4");
    assert!(!root.join("updates").exists() && !root.join("game").exists());
    assert!(!fs::read(root.join(DB))
        .unwrap()
        .windows(old_account.len())
        .any(|s| s == old_account.as_bytes()));
    assert_eq!(done(&m, Op::Verify { id: id.clone() }).error, "");
    profiles::save_key(&data, auth::STORE, "CURRENT").unwrap();
    for file in [&world, &game, &update] {
        put(file, b"v2")
    }
    for file in [&skin, &backup] {
        fs::remove_file(file).unwrap()
    }
    let v = run(&m, Action::Restore, Some(id));
    assert!(v.reload);
    let undo = v.rollback_id.unwrap();
    assert_eq!(v.backups.len(), 2);
    assert_eq!(
        profiles::load_key(&data, auth::STORE).unwrap().unwrap(),
        "CURRENT"
    );
    for file in [&world, &skin, &backup] {
        assert_eq!(fs::read(file).unwrap(), b"v1")
    }
    for file in [&game, &update] {
        assert_eq!(fs::read(file).unwrap(), b"v2")
    }
    assert_eq!(run(&m, Action::Backup, None).rollback_id, Some(undo));
    drop(m);
    let m = Manager::open(data.clone()).unwrap();
    let state = run(&m, Action::Rollback, None);
    assert!(state.rollback_id.is_some());
    assert_eq!(fs::read(&world).unwrap(), b"v2");
    assert!(!skin.exists() && !backup.exists());
    run(&m, Action::Rollback, None);
    assert_eq!(fs::read(&world).unwrap(), b"v1");
    assert!(skin.exists() && backup.exists());
    assert!(!data.join(".bh-migration").exists());
}

#[test]
fn corrupt_copy_cannot_replace_live_files_even_after_review() {
    let (_d, m) = new();
    let file = m.data.join("instances/test.dat");
    put(&file, b"snapshot");
    let id = run(&m, Action::Backup, None).backups[0].id.clone();
    put(&file, b"live");
    let token = prepare(&m, Action::Restore, Some(id.clone()));
    let dir = snapshot(&m, &id);
    let payload = dir.join("BlockHarbor-4/instances/test.dat");
    put(&payload, b"snApshot");
    let result = done(&m, Op::Apply { token });
    assert!(!result.error.is_empty() && !result.reload);
    assert_eq!(fs::read(&file).unwrap(), b"live");
    assert!(result.rollback_id.is_none());
    put(&payload, b"snapshot");
    put(&dir.join("BlockHarbor-4/updates/new.exe"), b"extra");
    assert!(!done(&m, Op::Verify { id: id.clone() }).error.is_empty());
    fs::remove_dir_all(dir.join("BlockHarbor-4/updates")).unwrap();
    put(&dir.join("files.json"), b"{}");
    assert!(!done(&m, Op::Verify { id: id.clone() }).error.is_empty());
    put(&dir.join("backup.json"), b"{}");
    assert!(call(&m, Op::Status {}).unwrap().backups.is_empty());
    assert_eq!(fs::read(&file).unwrap(), b"live");
}

#[test]
fn tokens_are_exact_once_and_bound_to_reviewed_database_and_tree() {
    let (_d, m) = new();
    let token = prepare(&m, Action::Backup, None);
    assert!(call(
        &m,
        Op::Apply {
            token: "wrong".into()
        }
    )
    .is_err());
    profiles::save_key(&m.data, "lab", "1").unwrap();
    assert!(!done(
        &m,
        Op::Apply {
            token: token.clone()
        }
    )
    .error
    .is_empty());
    assert!(call(&m, Op::Apply { token }).is_err());
    let token = prepare(&m, Action::Backup, None);
    put(&m.data.join("recovery/addition.dat"), b"changed");
    let s = done(&m, Op::Apply { token });
    assert!(!s.error.is_empty() && s.backups.is_empty());
    let token = prepare(&m, Action::Backup, None);
    let next = prepare(&m, Action::Backup, None);
    assert!(call(&m, Op::Apply { token }).is_err());
    assert!(done(
        &m,
        Op::Apply {
            token: next.clone()
        }
    )
    .error
    .is_empty());
    assert!(call(&m, Op::Apply { token: next }).is_err());
}

#[test]
fn games_competing_requests_and_paths_are_rejected() {
    let (_d, m) = new();
    for bad in [
        r#"{"kind":"pick","source":"C:\\bad"}"#,
        r#"{"kind":"apply","token":"x","action":"restore"}"#,
        r#"{"kind":"delete"}"#,
    ] {
        assert!(serde_json::from_str::<Op>(bad).is_err())
    }
    assert!(call(
        &m,
        Op::Verify {
            id: "../".repeat(25)
        }
    )
    .is_err());
    assert!(call(
        &m,
        Op::Preview {
            action: Action::Rollback,
            id: Some("0".repeat(64))
        }
    )
    .is_err());
    assert!(m
        .migration(Op::Pick {}, || Ok(Some(m.data.clone())))
        .is_err());
    m.job().playing = true;
    let s = done(
        &m,
        Op::Preview {
            action: Action::Backup,
            id: None,
        },
    );
    assert!(s.preview.is_none() && !s.error.is_empty());
    m.job().playing = false;
    let read = m.user_access().unwrap();
    let s = call(
        &m,
        Op::Preview {
            action: Action::Backup,
            id: None,
        },
    )
    .unwrap();
    assert!(s.busy && m.user_access().is_err());
    assert!(call(
        &m,
        Op::Preview {
            action: Action::Backup,
            id: None
        }
    )
    .is_err());
    assert!(!call(&m, Op::Cancel {}).unwrap().cancellable);
    drop(read);
    let s = done(&m, Op::Status {});
    assert!(s.preview.is_none() && !s.error.is_empty() && s.backups.is_empty());
    assert!(m.user_access().is_ok());
}

#[test]
fn migration_preserves_3x_and_can_be_undone_after_a_new_process() {
    let (temp, m) = new();
    let stable = temp.path().join("BlockHarbor");
    let data = m.data.clone();
    let old_id = profiles::state(&data).unwrap().active;
    let name = "До переноса";
    let rel = PathBuf::from("instances")
        .join(&old_id)
        .join("saves/мир/level.dat");
    put(&stable.join(&rel), b"3.x");
    put(&data.join(&rel), b"4.x");
    let db = rusqlite::Connection::open(stable.join(DB)).unwrap();
    db.execute_batch(
        "CREATE TABLE profiles(id TEXT PRIMARY KEY,name TEXT,version TEXT,loader TEXT);
       CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT);
       CREATE TABLE deleted_profiles(id TEXT PRIMARY KEY,name TEXT,version TEXT,loader TEXT);",
    )
    .unwrap();
    db.execute(
        "INSERT INTO profiles VALUES (?1,?2,'1.20.1','vanilla')",
        [&old_id, name],
    )
    .unwrap();
    drop(db);
    let initial = fs::read(stable.join(DB)).unwrap();
    let original = profiles::state(&data).unwrap();
    let token = prepare(&m, Action::Migrate, None);
    put(&stable.join(&rel), b"3.y");
    assert!(!done(&m, Op::Apply { token }).error.is_empty());
    assert_eq!(profiles::state(&data).unwrap(), original);
    put(&stable.join(&rel), b"3.x");
    run(&m, Action::Migrate, None);
    let after = profiles::state(&data).unwrap();
    let id = &after.profiles.iter().find(|p| p.name == name).unwrap().id;
    assert_ne!(*id, old_id);
    assert_eq!(
        fs::read(data.join("instances").join(id).join("saves/мир/level.dat")).unwrap(),
        b"3.x"
    );
    assert_eq!(fs::read(data.join(&rel)).unwrap(), b"4.x");
    assert_eq!(
        profiles::load_key(&data, "bh4:cache:3x")
            .unwrap()
            .as_deref(),
        Some("1")
    );
    drop(m);
    let m = Manager::open(data.clone()).unwrap();
    run(&m, Action::Rollback, None);
    assert_eq!(profiles::state(&data).unwrap(), original);
    assert_eq!(profiles::load_key(&data, "bh4:cache:3x").unwrap(), None);
    assert_eq!(fs::read(stable.join(DB)).unwrap(), initial);
    assert_eq!(fs::read(stable.join(rel)).unwrap(), b"3.x");
}

const L: &str = "d0123456789abcdef0123456789abcde";
fn old_store(root: &Path, id: &str) -> PathBuf {
    let source = root.join("BlockHarbor");
    put(&source.join(format!("instances/{id}/saves/Остров/level.dat")), b"save301");
    put(&source.join(format!("instances/{id}/saves/Остров/region/r.-1.0.mca")), b"region301");
    put(&source.join(format!("instances/{id}/options.txt")), b"fov:0.6");
    put(&source.join(format!("instances/{id}/mods/m.jar")), b"mod");
    put(&source.join(format!("instances/{id}/config/a.toml")), b"active=true");
    let db = rusqlite::Connection::open(source.join(DB)).unwrap();
    db.execute_batch("CREATE TABLE profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE wardrobe_players(skin TEXT PRIMARY KEY, player INTEGER NOT NULL);
        CREATE TABLE deleted_profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
        CREATE TABLE build_errors(id INTEGER PRIMARY KEY, pid TEXT NOT NULL, created REAL NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL, advice TEXT NOT NULL, stage TEXT NOT NULL, evidence TEXT NOT NULL);
        CREATE TABLE build_purges(id TEXT PRIMARY KEY, completed INTEGER NOT NULL DEFAULT 0);
        INSERT INTO settings VALUES ('autoUpdate','0'),('memory','4096'),('nickname','Fox_01'),('uiSeason','winter'),('language','en');").unwrap();
    db.execute("INSERT INTO profiles VALUES (?1,'Моя сборка','1.20.1','fabric')",[id]).unwrap();
    db.execute("INSERT INTO settings VALUES ('active',?1)",[id]).unwrap();
    db.execute("INSERT INTO settings VALUES (?1,'3072')",[format!("performanceMemory:{id}")]).unwrap();
    drop(db);
    source
}

fn start401(data: &Path) -> Arc<Manager> {
    let Boot::Open(m,warning) = Manager::desktop(data.into()).unwrap() else { panic!("unexpected redirect") };
    assert_eq!(warning,None);
    m
}

#[test]
fn upgrade401_first_boot_exact_world_and_options_then_no_recopies() {
    let temp=tempdir().unwrap();
    let data=temp.path().join("BlockHarbor-4");
    let old=old_store(temp.path(),L);
    let initial=fs::read(old.join(DB)).unwrap();
    let m=start401(&data);
    let s=profiles::state(&data).unwrap();
    assert_eq!(s.profiles.len(),1);
    assert_eq!(s.active,L);
    for f in ["saves/Остров/level.dat","saves/Остров/region/r.-1.0.mca","options.txt","mods/m.jar","config/a.toml"] {
        let path=Path::new("instances").join(L).join(f);
        assert_eq!(fs::read(data.join(&path)).unwrap(),fs::read(old.join(path)).unwrap());
    }
    assert_eq!(profiles::load_key(&data,"uiSeason").unwrap().as_deref(),Some("winter"));
    let player=profiles::load_key(&data,"bh4:player").unwrap().unwrap();
    assert!(player.contains("Fox_01") && player.contains("4096"), "{player}");
    let memory = 3072.min(preferences::maximum());
    assert_eq!(preferences::game_memory(&data,L,4096).unwrap(),memory);
    let s = profiles::load_key(&data,&format!("bh4:worlds:manual_settings_v2:{L}")).unwrap().unwrap();
    assert_eq!(serde_json::from_str::<serde_json::Value>(&s).unwrap()["after"],true);
    m.preferences("Fox_02".into(),4096.min(preferences::maximum())).unwrap();
    assert_eq!(preferences::game_memory(&data,L,4096).unwrap(),memory);
    m.preferences("Fox_02".into(),0).unwrap();
    assert_eq!(preferences::game_memory(&data,L,4096).unwrap(),4096);
    assert!(profiles::load_key(&data,upgrade::COMPLETE).unwrap().is_some());
    let json:serde_json::Value=serde_json::from_slice(&fs::read(data.join("updates/state-400-v1.json")).unwrap()).unwrap();
    assert_eq!(json["automatic"],false);
    assert_eq!(vault::list(&data).unwrap().0.len(),1);
    drop(m);
    let level=data.join("instances").join(L).join("saves/Остров/level.dat");
    put(&level,b"updated");
    let m=start401(&data);
    assert_eq!(fs::read(&level).unwrap(),b"updated");
    assert_eq!(fs::read(old.join(DB)).unwrap(),initial);
    assert_eq!(profiles::state(&data).unwrap().profiles.len(),1);
    assert_eq!(vault::list(&data).unwrap().0.len(),1);
    run(&m, Action::Rollback, None);
    drop(m);
    let _m=start401(&data);
    assert!(profiles::state(&data).unwrap().profiles.is_empty());
    assert_eq!(fs::read(old.join(format!("instances/{L}/saves/Остров/level.dat"))).unwrap(),b"save301");
}

#[test]
fn upgrade401_merges_existing_400_respects_active_world_and_ledger() {
    let (td,m)=new();
    let data=m.data.clone();
    let id=profiles::state(&data).unwrap().active;
    let world=data.join("instances").join(&id).join("saves/Остров/level.dat");
    put(&world,b"world400");
    profiles::save_key(&data,"uiSeason","summer").unwrap();
    profiles::save_key(&data,"bh4:homeProfile",&id).unwrap();
    let ledger=data.join("updates/state-400-v1.json");
    put(&ledger,br#"{"schema":1,"base":"4.0.0","automatic":true,"channel":"development","active":{"version":"4.0.0","id":null},"attempts":0,"notice":null,"previous":null,"pending":null}"#);
    drop(m);
    let _old=old_store(td.path(),&id);
    let _m=start401(&data);
    let s=profiles::state(&data).unwrap();
    assert_eq!(s.active,id);
    assert_eq!(s.profiles.len(),2);
    assert_ne!(s.profiles[0].name,s.profiles[1].name);
    assert_eq!(profiles::load_key(&data,"uiSeason").unwrap().as_deref(),Some("summer"));
    assert_eq!(profiles::load_key(&data,"bh4:homeProfile").unwrap().unwrap(),id);
    let other=s.profiles.iter().find(|p|p.id!=id).unwrap();
    assert_eq!(fs::read(data.join("instances").join(&other.id).join("saves/Остров/level.dat")).unwrap(),b"save301");
    assert_eq!(fs::read(world).unwrap(),b"world400");
    let json:serde_json::Value=serde_json::from_slice(&fs::read(ledger).unwrap()).unwrap();
    assert_eq!(json["automatic"],true);
    assert_eq!(json["base"],env!("CARGO_PKG_VERSION"));
}

#[test]
fn upgrade401_defers_locked_source_without_publishing_then_retries() {
    let td=tempdir().unwrap();
    let data=td.path().join("BlockHarbor-4");
    let old=old_store(td.path(),L);
    let lock=old.join("activation-v10/.session/owner.lock");
    put(&lock,b"x");
    let f=File::open(&lock).unwrap();
    f.try_lock().unwrap();
    let Boot::Open(m,Some(note))=Manager::desktop(data.clone()).unwrap() else {panic!("no warning")};
    assert!(note.contains("отложен"),"{note}");
    assert!(profiles::load_key(&data,upgrade::COMPLETE).unwrap().is_none());
    assert!(!data.join("instances").join(L).exists());
    drop(m);
    drop(f);
    let _m=start401(&data);
    assert_eq!(profiles::state(&data).unwrap().active,L);
}
