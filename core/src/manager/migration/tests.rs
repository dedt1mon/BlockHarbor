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
