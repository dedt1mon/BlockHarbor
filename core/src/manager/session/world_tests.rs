use super::*;
use crate::worlds::Op as Command;
use serde_json::{json, Value};
use std::time::Instant;

fn test_game(f: impl FnOnce(Arc<Manager>, Profile, Session, PathBuf)) {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let p = profiles::get(&data, &m.library(None).unwrap().active).unwrap();
    let s = Session {
        id: p.id.clone(),
        lan_patch: false,
        pid: 42,
        started: 1,
        java: "runtime/test/bin/javaw.exe".into(),
        log: "blockharbor-test.log".into(),
        exit: None,
    };
    let folder = data.join("instances").join(&p.id).join("saves/Берег");
    fs::create_dir_all(&folder).unwrap();
    fs::write(folder.join("level.dat"), b"test").unwrap();
    f(m, p, s, folder);
}

fn inventory(m: &Manager, p: &Profile) -> Value {
    m.worlds(&p.id, Command::List {}).unwrap()
}

#[test]
fn live_copy_requires_consent_and_handover_preserves_all_three_backups() {
    test_game(|m, p, mut s, folder| {
        m.worlds(
            &p.id,
            Command::Settings {
                before: true,
                after: true,
                keep: 10,
            },
        )
        .unwrap();
        m.automatic(&p, true).unwrap();
        s.save(&m.data).unwrap();
        *m.job() = s.running();
        let lock = File::create(folder.join("session.lock")).unwrap();
        lock.try_lock().unwrap();
        assert!(m.worlds(&p.id, Command::BackupAll { live: false }).is_err());
        assert!(m
            .worlds(
                &p.id,
                Command::Trash {
                    world: "Берег".into()
                }
            )
            .is_err());
        m.worlds(&p.id, Command::BackupAll { live: true }).unwrap();
        assert!(m.progress().playing);
        assert_eq!(inventory(&m, &p)["backups"].as_array().unwrap().len(), 2);
        // Model the monitor receiving its exit signal before the world
        // worker restores the launch state and releases its guard.
        let guard = m.world_pending.lock().unwrap();
        drop(lock);
        let worker = m.clone();
        let (tx, rx) = std::sync::mpsc::channel();
        let monitor = thread::spawn(move || {
            tx.send(()).unwrap();
            worker.begin_exit(&s.id);
            s.exit = Some(0);
            worker.finish_exit(s, None, true, true);
        });
        rx.recv_timeout(Duration::from_secs(5)).unwrap();
        assert!(m.progress().playing);
        drop(guard);
        monitor.join().unwrap();
        let done = m.progress();
        assert!(done.success && !done.playing && !done.running && done.warning.is_none());
        let inventory = inventory(&m, &p);
        let copies = inventory["backups"].as_array().unwrap();
        assert_eq!(copies.len(), 3);
        for kind in ["before", "live", "after"] {
            assert!(copies.iter().any(|r| r["kind"] == kind));
        }
        assert_eq!(
            profiles::load_key(&m.data, KEY).unwrap().as_deref(),
            Some("")
        );
    });
}

#[test]
fn pending_exit_does_not_make_an_automatic_backup_on_reopen() {
    test_game(|m, p, s, _| {
        s.save(&m.data).unwrap();
        m.restore_using(|_, _, _| Ok(None)).unwrap();
        let start = Instant::now();
        while m.progress().running {
            assert!(start.elapsed() < Duration::from_secs(10));
            thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(inventory(&m, &p)["backups"], json!([]));
        m.restore_using(|_, _, _| panic!("repeated exit")).unwrap();
        assert_eq!(inventory(&m, &p)["backups"].as_array().unwrap().len(), 0);
    });
}

#[test]
fn policy_is_per_profile_and_backup_warning_does_not_hide_game_crash() {
    test_game(|m, p, mut s, folder| {
        assert_eq!(
            inventory(&m, &p)["settings"],
            json!({"before":false,"after":false,"keep":10})
        );
        assert!(m
            .worlds(
                &p.id,
                Command::Settings {
                    before: false,
                    after: false,
                    keep: 0
                }
            )
            .is_err());
        m.worlds(
            &p.id,
            Command::Settings {
                before: false,
                after: true,
                keep: 1,
            },
        )
        .unwrap();
        let other = m
            .library(Some(Op::Create {
                optimize: true,
                name: "Другой".into(),
                version: "1.21.1".into(),
                loader: "vanilla".into(),
                loader_version: None,
            }))
            .unwrap()
            .active;
        assert_eq!(
            m.worlds(&other, Command::List {}).unwrap()["settings"]["keep"],
            10
        );
        m.automatic(&p, true).unwrap();
        assert!(inventory(&m, &p)["backups"].as_array().unwrap().is_empty());
        fs::write(folder.join("level.dat"), []).unwrap();
        s.exit = Some(1);
        m.begin_exit(&p.id);
        m.finish_exit(s, Some("Тест сбоя".into()), true, true);
        let done = m.progress();
        assert_eq!(done.error.as_deref(), Some("Тест сбоя"));
        assert!(done.warning.unwrap().contains("после выхода"));
        assert!(inventory(&m, &p)["notice"].is_string());
        fs::write(folder.join("level.dat"), b"repaired").unwrap();
        m.automatic(&p, false).unwrap();
        assert!(inventory(&m, &p)["notice"].is_null());
        let data = m.data.clone();
        drop(m);
        let next = Manager::open(data).unwrap();
        let state = inventory(&next, &p);
        assert_eq!(
            state["settings"],
            json!({"before":false,"after":true,"keep":1})
        );
        assert_eq!(state["backups"].as_array().unwrap().len(), 1);
    });
}
