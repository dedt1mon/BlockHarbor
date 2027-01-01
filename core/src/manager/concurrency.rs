//! Admission and isolation checks with the writer paused between two progress events.
use super::*;
use std::time::Duration;

fn create(name: &str) -> Op {
    Op::Create {
        optimize: true,
        name: name.into(),
        version: "1.20.1".into(),
        loader: "fabric".into(),
        loader_version: None,
    }
}

fn paused(kind: &str) -> (tempfile::TempDir, Arc<Manager>, String) {
    let dir = tempfile::tempdir().unwrap();
    let m = Manager::open(dir.path().join("BlockHarbor-4")).unwrap();
    let id = m.library(Some(create("Первая"))).unwrap().active;
    *m.job() = Progress {
        kind: kind.into(),
        id: id.clone(),
        running: true,
        stage: "Скачиваем файлы".into(),
        done: 37,
        total: 99,
        ..Default::default()
    };
    (dir, m, id)
}

#[test]
fn try_progress_never_waits_for_writer_or_serves_cached_job() {
    let (_dir, m, id) = paused("install");
    let status = m.try_progress().unwrap();
    assert_eq!(status.id, id);
    assert_eq!(status.done, 37);
    {
        let mut job = m.job();
        job.done = 56;
        assert!(m.try_progress().is_none());
    }
    assert_eq!(m.try_progress().unwrap().done, 56);
    assert_eq!(m.progress().done, 56);
}

#[test]
fn views_and_preferences_leave_download_and_cancellation_alone() {
    let (_dir, m, id) = paused("install");
    m.cancel();
    m.mods(&id, crate::mods::Op::List {}).unwrap();
    for kind in [crate::visual::Kind::Resource, crate::visual::Kind::Shader] {
        m.visual(&id, crate::visual::Op::List { kind }).unwrap();
    }
    m.worlds(&id, crate::worlds::Op::InstalledWorlds {})
        .unwrap();
    m.worlds(&id, crate::worlds::Op::Datapacks { world: None })
        .unwrap();
    m.packs(crate::packs::Op::Featured {}).unwrap();
    m.media(media::Op::List {
        id: id.clone(),
        slot: 0,
        page: 0,
        removed: false,
    })
    .unwrap();
    m.diagnostics(&id, crate::diagnostics::Op::History {})
        .unwrap();
    m.skins(skins::Op::Status {}).unwrap();
    m.hub(hub::Op::Home { id: id.clone() }).unwrap();
    m.preferences("Steve".into(), 1024).unwrap();
    let status = m
        .maintenance(crate::maintenance::Op::Settings {
            channel: crate::maintenance::Channel::Development,
            automatic: false,
        })
        .unwrap();
    assert_eq!(status["automatic"], false);
    m.library(Some(Op::Season {
        season: "winter".into(),
    }))
    .unwrap();
    assert!(m.mods(&id, crate::mods::Op::Undo {}).is_err());
    assert!(m.start(&id).is_err());
    let job = m.progress();
    assert_eq!(job.kind, "install");
    assert_eq!(job.id, id);
    assert_eq!((job.done, job.total), (37, 99));
    assert_eq!(job.stage, "Скачиваем файлы");
    assert!(job.running && m.stop.load(Ordering::Acquire));
}

#[test]
fn editing_selection_neither_moves_the_target_nor_retargets_a_queued_write() {
    let (_dir, m, id) = paused("mods");
    let original = profiles::lookup(&m.data, &id).unwrap();
    let other = m.library(Some(create("Вторая"))).unwrap().active;
    assert_ne!(other, id);
    m.library(Some(Op::Rename {
        id: id.clone(),
        name: "Новый текст".into(),
        expected: Some(original.name.clone()),
    }))
    .unwrap();
    m.library(Some(Op::Favorite {
        id: id.clone(),
        favorite: true,
    }))
    .unwrap();
    assert!(original.same_target(&profiles::lookup(&m.data, &id).unwrap()));
    assert!(!original.same_target(&profiles::lookup(&m.data, &other).unwrap()));
    assert!(m.library(Some(Op::Delete { id: id.clone() })).is_err());
    m.library(Some(Op::Delete { id: other.clone() })).unwrap();
    m.library(Some(Op::Restore { id: other.clone() })).unwrap();
    m.library(Some(Op::Select { id: other.clone() })).unwrap();
    let queued = || {
        m.worlds(
            &id,
            crate::worlds::Op::Settings {
                before: false,
                after: false,
                keep: 8,
            },
        )
    };
    assert!(queued().is_err());
    assert_eq!(m.progress().id, id);
    *m.job() = Progress::default();
    queued().unwrap();
    let keep =
        |id: &str| m.worlds(id, crate::worlds::Op::List {}).unwrap()["settings"]["keep"].clone();
    assert_eq!(keep(&id), 8);
    assert_eq!(keep(&other), 10);
    assert_eq!(m.library(None).unwrap().active, other);
}

#[test]
fn selecting_during_download_does_not_wait_on_worker_plan_mutex() {
    let (_dir, m, id) = paused("visual");
    let guard = m.visual_pending.lock().unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    let worker = m.clone();
    let handle = std::thread::spawn(move || {
        tx.send(worker.library(Some(Op::Select { id })).is_ok())
            .unwrap();
    });
    let outcome = rx.recv_timeout(Duration::from_secs(5));
    drop(guard);
    handle.join().unwrap();
    assert_eq!(outcome, Ok(true));
}

#[test]
fn import_does_not_steal_a_new_selection_at_commit() {
    let (_dir, m, id) = paused("packs");
    m.job().id.clear();
    let stage = profiles::importing::Import::begin(&m.data).unwrap();
    let added = m.library(Some(create("Вторая"))).unwrap();
    let other = added.active;
    assert_eq!(added.created_id.as_ref(), Some(&other));
    let (imported, name) = stage.finish("вТОРАЯ", "1.20.1", "fabric", None).unwrap();
    assert_eq!(name, "вТОРАЯ (1)");
    assert_ne!(other, id);
    assert_ne!(other, imported);
    assert_eq!(m.library(None).unwrap().active, other);
    assert!(profiles::lookup(&m.data, &imported).is_ok());
}

#[test]
fn launch_auth_and_unknown_jobs_remain_exclusive() {
    let (_dir, m, id) = paused("launch");
    for kind in ["launch", "auth", "migration", "coop", "unknown"] {
        m.job().kind = kind.into();
        assert!(m.library(Some(create("Вторая"))).is_err());
        assert!(m.preferences("Steve".into(), 1024).is_err());
        assert!(m.mods(&id, crate::mods::Op::List {}).is_err());
    }
}

#[test]
fn running_game_only_protects_its_own_loaded_files() {
    let (_dir, m, id) = paused("launch");
    let game = Progress {
        kind: "launch".into(),
        id: id.clone(),
        playing: true,
        pid: Some(128),
        success: true,
        ..Default::default()
    };
    *m.job() = game;
    m.preferences("Steve".into(), 6144).unwrap();
    m.library(Some(Op::Season {
        season: "spring".into(),
    }))
    .unwrap();
    let other = m
        .library(Some(create("Вторая")))
        .unwrap()
        .profiles
        .into_iter()
        .find(|p| p.profile.name == "Вторая")
        .unwrap()
        .profile
        .id;
    m.library(Some(Op::Select { id: other.clone() })).unwrap();
    assert_eq!(m.library(Some(create("Третья"))).unwrap().active, other);
    assert!(m.install_beside_game(&id).is_err());
    assert!(m.library(Some(Op::Delete { id: id.clone() })).is_err());
    for target in [&id, &other] {
        m.mods(target, crate::mods::Op::List {}).unwrap();
        m.visual(
            target,
            crate::visual::Op::List {
                kind: crate::visual::Kind::Resource,
            },
        )
        .unwrap();
        m.worlds(target, crate::worlds::Op::InstalledWorlds {})
            .unwrap();
        m.diagnostics(target, crate::diagnostics::Op::History {})
            .unwrap();
        m.diagnostics(target, crate::diagnostics::Op::Scan {})
            .unwrap();
        m.library(Some(Op::Favorite {
            id: target.clone(),
            favorite: true,
        }))
        .unwrap();
    }
    m.worlds(
        &other,
        crate::worlds::Op::Settings {
            before: false,
            after: false,
            keep: 4,
        },
    )
    .unwrap();
    m.library(Some(Op::Delete { id: other })).unwrap();
    assert_eq!(m.progress().pid, Some(128));
    assert!(m.progress().playing && !m.progress().running);
    assert!(!m.can_uninstall());
}

#[test]
fn an_exiting_game_cannot_be_resurrected_by_a_late_writer() {
    let (_dir, m, id) = paused("install");
    let other = m.library(Some(create("Вторая"))).unwrap().active;
    *m.job() = Progress {
        kind: "launch".into(),
        id: id.clone(),
        playing: true,
        pid: Some(321),
        success: true,
        ..Default::default()
    };
    let old = m.job().begin_work(Progress {
        kind: "install".into(),
        id: other.clone(),
        running: true,
        ..Default::default()
    });
    let status = m.progress();
    assert!(status.uses(&id));
    assert!(status.coop_available(&id));
    assert!(!status.coop_available(&other));
    assert_eq!(status.game().unwrap().pid, Some(321));
    assert_eq!(status.id, other);
    for target in [id.clone(), other.clone()] {
        assert!(m.library(Some(Op::Delete { id: target })).is_err());
    }
    let (tx, rx) = std::sync::mpsc::channel();
    let worker = m.clone();
    let handle = std::thread::spawn(move || {
        tx.send(false).unwrap();
        let mut job = worker.wait_for_writer();
        assert_eq!(job.pid, Some(321));
        *job = Progress {
            kind: "launch".into(),
            success: true,
            ..Default::default()
        };
        tx.send(true).unwrap();
    });
    assert!(!rx.recv().unwrap());
    assert!(rx.recv_timeout(Duration::from_millis(45)).is_err());
    m.cancel();
    assert!(m.stop.load(Ordering::Acquire));
    m.finish_work(old);
    assert!(rx.recv_timeout(Duration::from_secs(5)).unwrap());
    handle.join().unwrap();
    assert!(m.progress().game().is_none());
    assert!(m.can_uninstall());
}

#[test]
fn exit_handoff_queues_foreground_writer_but_not_catalog_reads() {
    let (_dir, m, id) = paused("launch");
    let other = m
        .library(None)
        .unwrap()
        .profiles
        .into_iter()
        .find(|b| b.profile.id != id)
        .unwrap()
        .profile
        .id;
    m.job().finalizing = true;
    let worker = m.clone();
    let (tx, rx) = std::sync::mpsc::channel();
    let handle = std::thread::spawn(move || {
        tx.send(false).unwrap();
        worker
            .diagnostics(&other, crate::diagnostics::Op::History {})
            .unwrap();
        tx.send(true).unwrap();
    });
    assert!(!rx.recv().unwrap());
    m.packs(crate::packs::Op::Featured {}).unwrap();
    assert!(rx.recv_timeout(Duration::from_millis(45)).is_err());
    m.finish_work(Progress {
        kind: "launch".into(),
        id: id.clone(),
        success: true,
        ..Default::default()
    });
    assert!(rx.recv_timeout(Duration::from_secs(3)).unwrap());
    handle.join().unwrap();
    assert_eq!(m.progress().id, id);
    assert!(!m.progress().running);
}

#[test]
fn update_scan_never_owns_the_writer_or_cancels_a_search() {
    let (_dir, m, id) = paused("install");
    let search = Arc::new(AtomicBool::new(false));
    *m.mod_query.lock().unwrap() = Some(search.clone());
    let scan = || {
        m.mods(
            &id,
            serde_json::from_str(r#"{"action":"updates"}"#).unwrap(),
        )
    };
    assert_eq!(scan().unwrap()["checked"], 0);
    assert_eq!(m.progress().done, 37);
    assert!(m.progress().running);
    assert!(!search.load(Ordering::Acquire));
    let old = Arc::new(AtomicBool::new(false));
    *m.update_scan.lock().unwrap() = Some(old.clone());
    {
        let _review = m.mod_pending.lock().unwrap();
        assert!(scan().is_err());
    }
    assert!(old.load(Ordering::Acquire));
    assert_eq!(scan().unwrap()["items"], serde_json::json!([]));
    assert!(!m.stop.load(Ordering::Acquire));
    assert!(!search.load(Ordering::Acquire));
}
