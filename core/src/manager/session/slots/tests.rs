use super::*;
use tempfile::TempDir;

fn fixture() -> (TempDir, Arc<Manager>, Profile, Ctx) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let p = profiles::get(&data, &m.library(None).unwrap().active).unwrap();
    let ctx = Ctx::new(data.join("game")).unwrap();
    (temp, m, p, ctx)
}
fn write(base: &Path, name: &str, value: &[u8]) {
    let path = base.join(name);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, value).unwrap();
}
fn running(p: &Profile, pid: u32) -> Session {
    Session {
        id: p.id.clone(),
        lan_patch: false,
        pid,
        started: pid as u64 + 1,
        java: "runtime/test/bin/javaw.exe".into(),
        log: format!("blockharbor-{pid}.log"),
        exit: None,
    }
}
fn receipt(m: &Manager, p: &Profile) {
    let r = Receipt {
        id: p.id.clone(),
        game: p.version.clone(),
        loader: p.loader.clone(),
        pin: Some("47.4.32".into()),
        target: p.version.clone(),
        java: "runtime/test/bin/java.exe".into(),
        java_major: 17,
        complete: true,
    };
    save(&marker(&m.data, p, false), &r).unwrap();
    write(&m.data, "game/runtime/test/bin/javaw.exe", b"fixture");
}
fn register(m: &Manager, p: &Profile) -> (Session, Session) {
    let a = running(p, 51);
    let b = running(p, 52);
    m.register_primary(&a);
    *m.job() = a.running();
    a.save(&m.data).unwrap();
    let mut book = m.windows();
    book.active.insert(1, b.clone());
    book.persist(&m.data).unwrap();
    (a, b)
}

#[test]
fn slot_refresh_keeps_private_worlds_options_and_screenshots() {
    let (_tmp, m, p, ctx) = fixture();
    let base = directory(&m.data, &p.id, 0);
    let slot = directory(&m.data, &p.id, 1);
    let second = directory(&m.data, &p.id, 2);
    for f in [
        "mods/group/Мод.jar",
        "resourcepacks/Blue.zip",
        "shaderpacks/Dawn.zip",
        "scripts/pre.js",
        "config/test.cfg",
        "options.txt",
        "logs/latest.log",
        "saves/Home/level.dat",
        "screenshots/Main.png",
        "launcher_accounts.json",
    ] {
        write(&base, f, b"original");
    }
    assert!(!has_folders(&m.data, &p.id));
    mirror::prepare(&m.data, &p, 1, &ctx).unwrap();
    assert!(has_folders(&m.data, &p.id));
    assert!(m.library(None).unwrap().profiles[0].extra_game_folders);
    for f in [
        "mods/group/Мод.jar",
        "resourcepacks/Blue.zip",
        "shaderpacks/Dawn.zip",
        "scripts/pre.js",
        "config/test.cfg",
        "options.txt",
    ] {
        assert_eq!(fs::read(slot.join(f)).unwrap(), b"original");
    }
    for f in [
        "logs/latest.log",
        "saves/Home/level.dat",
        "screenshots/Main.png",
        "launcher_accounts.json",
    ] {
        assert!(!slot.join(f).exists());
    }
    for f in [
        "options.txt",
        "config/test.cfg",
        "saves/Other/level.dat",
        "screenshots/Other.png",
        "logs/latest.log",
    ] {
        write(&slot, f, b"per-window");
    }
    write(&base, "mods/group/Мод.jar", b"v2");
    write(&base, "options.txt", b"main");
    fs::remove_file(base.join("resourcepacks/Blue.zip")).unwrap();
    mirror::prepare(&m.data, &p, 1, &ctx).unwrap();
    mirror::prepare(&m.data, &p, 2, &ctx).unwrap();
    for f in [
        "options.txt",
        "config/test.cfg",
        "saves/Other/level.dat",
        "screenshots/Other.png",
        "logs/latest.log",
    ] {
        assert_eq!(fs::read(slot.join(f)).unwrap(), b"per-window");
    }
    assert_eq!(fs::read(second.join("options.txt")).unwrap(), b"main");
    assert!(!second.join("saves/Other/level.dat").exists());
    assert!(!slot.join("resourcepacks/Blue.zip").exists());
    assert_eq!(fs::read(slot.join("mods/group/Мод.jar")).unwrap(), b"v2");
    write(&slot, "mods/group/Мод.jar", b"user-change");
    assert_eq!(fs::read(base.join("mods/group/Мод.jar")).unwrap(), b"v2");
    mirror::prepare(&m.data, &p, 1, &ctx).unwrap();
    let backup = fs::read_dir(slot.join(".blockharbor-config-backups"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    assert_eq!(
        fs::read(backup.join("mods/group/Мод.jar")).unwrap(),
        b"user-change"
    );
    assert_eq!(fs::read(slot.join("mods/group/Мод.jar")).unwrap(), b"v2");
}
#[test]
fn slot_rejects_mismatched_marker_unknown_jars_and_busy_worlds() {
    let (_tmp, m, p, ctx) = fixture();
    let slot = directory(&m.data, &p.id, 1);
    let launch = || mirror::prepare(&m.data, &p, 1, &ctx);
    assert!(mirror::prepare(&m.data, &p, 0, &ctx).is_err());
    assert!(mirror::prepare(&m.data, &p, 128, &ctx).is_err());
    launch().unwrap();
    write(&slot, "mods/surprise.jar", b"other");
    assert!(launch().is_err());
    fs::remove_file(slot.join("mods/surprise.jar")).unwrap();
    write(&slot, "saves/first/session.lock", b"lock");
    let lock = File::open(slot.join("saves/first/session.lock")).unwrap();
    lock.try_lock().unwrap();
    assert!(launch().is_err());
    drop(lock);
    launch().unwrap();
    write(&slot, "saves/first/level.dat", b"private");
    let marker = slot.join(".blockharbor-run.json");
    let mut state: Value = serde_json::from_slice(&fs::read(&marker).unwrap()).unwrap();
    state["slot"] = json!(2);
    fs::write(&marker, state.to_string()).unwrap();
    assert!(launch().is_err());
    state["slot"] = json!(1);
    state["files"] = json!({"saves/first/level.dat":"a".repeat(64)});
    fs::write(&marker, state.to_string()).unwrap();
    assert!(launch().is_err());
    assert_eq!(
        fs::read(slot.join("saves/first/level.dat")).unwrap(),
        b"private"
    );
}

#[cfg(unix)]
#[test]
fn no_links_into_another_world_or_mod_directory() {
    let (temp, m, p, ctx) = fixture();
    let slot = directory(&m.data, &p.id, 1);
    let base = directory(&m.data, &p.id, 0);
    let launch = || mirror::prepare(&m.data, &p, 1, &ctx);
    write(&base, "mods/file.jar", b"mod");
    write(temp.path(), "outside.jar", b"private");
    launch().unwrap();
    fs::hard_link(temp.path().join("outside.jar"), base.join("mods/other.jar")).unwrap();
    assert!(launch().is_err());
    fs::remove_file(base.join("mods/other.jar")).unwrap();
    std::os::unix::fs::symlink(temp.path(), slot.join("saves")).unwrap();
    assert!(launch().is_err());
    fs::remove_file(slot.join("saves")).unwrap();
    fs::remove_file(slot.join("mods/file.jar")).unwrap();
    std::os::unix::fs::symlink(temp.path().join("outside.jar"), slot.join("mods/file.jar"))
        .unwrap();
    assert!(launch().is_err());
    assert_eq!(
        fs::read(temp.path().join("outside.jar")).unwrap(),
        b"private"
    );
}

#[test]
fn close_is_slot_scoped_and_exiting_primary_keeps_shared_job_owned() {
    let (_tmp, m, p, _ctx) = fixture();
    receipt(&m, &p);
    let (a, b) = register(&m, &p);
    assert!(unfinished(&profiles::open(&m.data).unwrap()).unwrap());
    assert!(super::super::unfinished(&m.data).unwrap());
    let list = m.sessions(&p.id, SlotOp::List {}).unwrap();
    assert_eq!(list["primary"], true);
    assert_eq!(list["slots"][1]["pid"], b.pid);
    assert!(!list.to_string().contains("runtime"));
    assert!(m.sessions(&p.id, SlotOp::Launch { slot: 1 }).is_err());
    assert!(m.sessions(&p.id, SlotOp::Launch { slot: 0 }).is_err());
    assert!(m.close_window(&p.id, 2, |_, _, _| panic!()).is_err());
    m.close_window(&p.id, 1, |pid, start, path| {
        assert_eq!(pid, b.pid);
        assert_eq!(start, b.started);
        assert!(path.ends_with("javaw.exe"));
        Ok(())
    })
    .unwrap();
    assert!(!m.release_window(0, &a, &None));
    assert!(m.progress().playing);
    assert_eq!(m.progress().pid, Some(b.pid));
    assert!(!m.release_window(0, &a, &None));
    assert!(m.library(Some(Op::Delete { id: p.id.clone() })).is_err());
    m.close_game_with(&p.id, |pid, _, _| {
        assert_eq!(pid, b.pid);
        Ok(())
    })
    .unwrap();
    assert!(m.release_window(1, &b, &None));
    assert!(!unfinished(&profiles::open(&m.data).unwrap()).unwrap());
    assert!(m.progress().running);
    m.finish_exit(b, None, false, false);
    assert!(!super::super::unfinished(&m.data).unwrap());
    assert!(!m.progress().playing);
    assert!(m.sessions(&p.id, SlotOp::Launch { slot: 1 }).is_err());
    assert!(m.sessions("../bad", SlotOp::Folder {}).is_err());
    assert!(serde_json::from_value::<SlotOp>(json!({"kind":"close","slot":0,"pid":111})).is_err());
}
#[test]
fn failed_launch_releases_only_its_reservation() {
    let (_tmp, m, p, _ctx) = fixture();
    let (a, b) = register(&m, &p);
    write(
        &directory(&m.data, &p.id, 2),
        ".blockharbor-run.json",
        b"corrupt",
    );
    assert!(m.sessions(&p.id, SlotOp::Launch { slot: 2 }).is_err());
    assert!(m.progress().playing && !m.progress().running);
    let list = m.window_list(&p);
    assert_eq!(list["slots"][2]["preparing"], false);
    assert!(list["slots"][2]["error"].is_string());
    assert_eq!(list["slots"][0]["pid"], a.pid);
    assert_eq!(list["slots"][1]["pid"], b.pid);
    assert!(!m.release_window(1, &b, &Some("Сбой".into())));
    assert_eq!(m.progress().pid, Some(a.pid));
    assert_eq!(m.window_list(&p)["slots"][1]["error"], "Сбой");
}

#[test]
fn corrupt_extra_marker_does_not_replace_the_primary_recovery_record() {
    let (_tmp, m, p, _ctx) = fixture();
    let primary = running(&p, 51);
    primary.save(&m.data).unwrap();
    profiles::save_key(&m.data, EXTRA, "broken").unwrap();
    assert!(unfinished(&profiles::open(&m.data).unwrap()).unwrap());
    assert!(!m.restore_windows(|_, _, _| panic!()).unwrap());
    assert_eq!(m.progress().warning.as_deref(), Some(UNVERIFIED));
    assert!(!unfinished(&profiles::open(&m.data).unwrap()).unwrap());
    assert!(super::super::unfinished(&m.data).unwrap());
}

#[test]
fn inaccessible_reused_pid_does_not_block_the_next_launcher_start() {
    let (_tmp, m, p, _ctx) = fixture();
    receipt(&m, &p);
    {
        let mut book = m.windows();
        book.active.insert(2, running(&p, 54));
        book.persist(&m.data).unwrap();
        book.active.clear();
    }
    assert!(unfinished(&profiles::open(&m.data).unwrap()).unwrap());
    assert!(!m
        .restore_windows(|pid, _, _| {
            assert_eq!(pid, 54);
            Err("access denied".into())
        })
        .unwrap());
    assert_eq!(m.progress().warning.as_deref(), Some(UNVERIFIED));
    assert!(!m.progress().playing);
    assert!(!unfinished(&profiles::open(&m.data).unwrap()).unwrap());
}

#[cfg(target_os = "linux")]
#[test]
fn recovers_two_real_processes_and_unlocks_only_after_both_have_exited() {
    use std::time::Instant;
    let (_tmp, m, p, ctx) = fixture();
    let data = m.data.clone();
    receipt(&m, &p);
    let java = data.join("game/runtime/test/bin/javaw.exe");
    fs::copy("/bin/sleep", &java).unwrap();
    mirror::prepare(&data, &p, 1, &ctx).unwrap();
    let mut running = BTreeMap::new();
    for (slot, delay) in [(0, "0.4"), (1, "1.7")] {
        let root = directory(&data, &p.id, slot);
        let proc = process::spawn(&java, &[delay.into()], &root, 17).unwrap();
        let s = Session {
            id: p.id.clone(),
            lan_patch: false,
            pid: proc.pid(),
            started: proc.started(),
            java: "runtime/test/bin/javaw.exe".into(),
            log: proc.log_name().into(),
            exit: None,
        };
        if slot == 0 {
            s.save(&data).unwrap();
        } else {
            let mut book = m.windows();
            book.active.insert(slot, s.clone());
            book.persist(&data).unwrap();
            book.active.clear();
        }
        assert!(root.join("logs").join(&s.log).is_file());
        running.insert(s.pid, proc);
    }
    let running = Mutex::new(running);
    assert!(m
        .restore_windows(|pid, start, image| {
            let proc = running.lock().unwrap().remove(&pid).unwrap();
            assert_eq!(proc.started(), start);
            assert_eq!(image, java);
            Ok(Some(proc))
        })
        .unwrap());
    assert_eq!(m.windows().active.len(), 2);
    let start = Instant::now();
    while m.window_list(&p)["primary"] == true {
        assert!(start.elapsed() < Duration::from_secs(8));
        thread::sleep(Duration::from_millis(20));
    }
    assert!(m.progress().playing);
    assert_eq!(m.window_list(&p)["slots"][1]["playing"], true);
    assert!(Manager::open(data.clone()).is_err());
    while m.progress().playing || m.progress().running {
        assert!(start.elapsed() < Duration::from_secs(12));
        thread::sleep(Duration::from_millis(20));
    }
    assert!(!super::super::unfinished(&data).unwrap());
    assert!(m.windows().active.is_empty());
    assert!(m.progress().success);
}

#[test]
fn desktop_wait_ignores_finished_jvms_before_cleanup_and_never_switches_profiles() {
    let (_tmp, m, p, _ctx) = fixture();
    let (a, b) = register(&m, &p);
    // Keep diagnostics, pending world writes and old process records back.
    // The launcher must still select the remaining live instance.
    let _job = m.job();
    let _world = m.world_pending.lock().unwrap();
    let mut exited = BTreeSet::new();
    let choose = |exited: &BTreeSet<u32>| {
        m.find_game(&p.id, |pid, started, java| {
            assert!(m.game_windows.try_lock().is_ok());
            assert_eq!(started, u64::from(pid) + 1);
            assert!(java.ends_with("runtime/test/bin/javaw.exe"));
            (!exited.contains(&pid)).then_some(pid)
        })
    };
    assert_eq!(choose(&exited), Some(a.pid));
    exited.insert(a.pid);
    assert_eq!(choose(&exited), Some(b.pid));
    exited.insert(b.pid);
    assert_eq!(choose(&exited), None);
    assert!(m
        .find_game::<()>("other", |_, _, _| unreachable!())
        .is_none());
}

#[test]
fn vanilla_slot_seeds_user_packs_without_the_first_windows_skin() {
    let (_tmp, m, p, ctx) = fixture();
    let base = directory(&m.data, &p.id, 0);
    let other = directory(&m.data, &p.id, 1);
    let raw = b"resourcePacks:[\"file/Blue.zip\"]\r\ngamma:0.5\r\n";
    write(&base, "options.txt", raw);
    write(&base, "resourcepacks/Blue.zip", b"user");
    let lease = render::begin_vanilla(
        &base,
        "1.20.1",
        "69646194c8de3215909028027f4c1393",
        include_bytes!("../../../../../docs/Dev13-Slim-64x64.png"),
        bh_skin::Model::Slim,
    )
    .unwrap();
    assert_eq!(fs::read_dir(base.join("resourcepacks")).unwrap().count(), 2);
    mirror::prepare(&m.data, &p, 1, &ctx).unwrap();
    assert_eq!(
        fs::read_dir(other.join("resourcepacks")).unwrap().count(),
        1
    );
    assert_eq!(
        fs::read(other.join("resourcepacks/Blue.zip")).unwrap(),
        b"user"
    );
    assert_eq!(fs::read(other.join("options.txt")).unwrap(), raw);
    drop(lease);
    assert_eq!(fs::read(base.join("options.txt")).unwrap(), raw);
}

#[test]
fn lan_windows_follow_extra_jvm_directories_and_remove_exited_games() {
    let (_tmp, m, p, _ctx) = fixture();
    let main = running(&p, 111);
    let extra = running(&p, 222);
    let mut retired = running(&p, 333);
    retired.exit = Some(0);
    m.register_primary(&main);
    m.windows().active.insert(2, extra);
    m.windows().active.insert(3, retired);
    let roots = m.lan_windows(&p.id);
    assert_eq!(roots.len(), 2);
    assert_eq!(roots[0].root, m.data.join("instances").join(&p.id));
    assert_eq!(
        roots[1].root,
        m.data.join("game-runs").join(&p.id).join("slot-2")
    );
    assert_eq!(roots[1].pid, 222);
    assert_eq!(roots[1].log, "blockharbor-222.log");
    assert!(m.lan_windows("other").is_empty());
    m.windows().active.remove(&0);
    assert_eq!(m.lan_windows(&p.id)[0].pid, 222);
}

#[test]
fn two_builds_own_separate_primary_sessions_and_cleanup_in_either_order() {
    for base_first in [false, true] {
        let (_tmp, m, p, _ctx) = fixture();
        let id = m
            .library(Some(Op::Create {
                optimize: true,
                name: "Вторая".into(),
                version: "1.20.1".into(),
                loader: "forge".into(),
                loader_version: None,
            }))
            .unwrap()
            .active;
        let q = profiles::get(&m.data, &id).unwrap();
        receipt(&m, &p);
        receipt(&m, &q);
        let a = running(&p, 51);
        let b = running(&q, 70);
        *m.job() = m.publish_primary(&a);
        *m.job() = m.publish_primary(&b);
        for s in [&a, &b] {
            assert!(m.progress().uses(&s.id));
            assert_eq!(m.progress().game_for(&s.id).unwrap().pid, Some(s.pid));
            assert!(m.library(Some(Op::Delete { id: s.id.clone() })).is_err());
            let lan = m.lan_windows(&s.id);
            assert_eq!(lan.len(), 1);
            assert_eq!(lan[0].pid, s.pid);
            assert_eq!(lan[0].root, m.data.join("instances").join(&s.id));
            m.close_game_with(&s.id, |pid, _, _| {
                assert_eq!(pid, s.pid);
                Ok(())
            })
            .unwrap();
        }
        let loaded = load(&profiles::open(&m.data).unwrap()).unwrap().unwrap();
        assert_eq!(loaded[0].0, 0);
        assert_eq!(loaded[0].1.id, b.id);
        let (first, last) = if base_first { (a, b) } else { (b, a) };
        assert!(m.release_window(0, &first, &None));
        assert!(m.job().uses(&last.id));
        m.finish_exit(first.clone(), None, true, true);
        assert!(m.progress().playing && m.progress().id == last.id);
        assert!(super::super::unfinished(&m.data).unwrap());
        assert!(!m.release_window(0, &first, &None));
        assert!(m.release_window(0, &last, &None));
        m.finish_exit(last, None, true, true);
        assert!(!m.progress().playing);
        assert!(!super::super::unfinished(&m.data).unwrap());
    }
}

#[test]
fn failed_parallel_launch_does_not_lose_the_running_build() {
    let (_tmp, m, p, _ctx) = fixture();
    let id = m
        .library(Some(Op::Create {
            optimize: true,
            name: "Вторая".into(),
            version: "1.20.1".into(),
            loader: "forge".into(),
            loader_version: None,
        }))
        .unwrap()
        .active;
    let q = profiles::get(&m.data, &id).unwrap();
    receipt(&m, &p);
    receipt(&m, &q);
    let a = running(&p, 51);
    *m.job() = m.publish_primary(&a);
    assert!(m.launch(&id).is_err());
    assert!(m.progress().uses(&p.id));
    assert_eq!(m.progress().pid, Some(51));
}

#[cfg(unix)]
#[test]
fn recovered_primary_windows_of_different_builds_keep_their_own_world_and_pid() {
    use std::time::{Duration, Instant};
    let (_tmp, m, p, _ctx) = fixture();
    let id = m
        .library(Some(Op::Create {
            optimize: true,
            name: "Вторая".into(),
            version: "1.20.1".into(),
            loader: "forge".into(),
            loader_version: None,
        }))
        .unwrap()
        .active;
    let q = profiles::get(&m.data, &id).unwrap();
    receipt(&m, &p);
    receipt(&m, &q);
    let java = m.data.join("game/runtime/test/bin/javaw.exe");
    fs::copy("/bin/sleep", &java).unwrap();
    let mut running = BTreeMap::new();
    for (profile, delay) in [(&p, "0.65"), (&q, "1.9")] {
        let root = directory(&m.data, &profile.id, 0);
        let proc = process::spawn(&java, &[delay.into()], &root, 17).unwrap();
        let s = Session {
            id: profile.id.clone(),
            lan_patch: false,
            pid: proc.pid(),
            started: proc.started(),
            java: "runtime/test/bin/javaw.exe".into(),
            log: proc.log_name().into(),
            exit: None,
        };
        m.publish_primary(&s);
        running.insert(s.pid, proc);
    }
    *m.windows() = Book::default();
    let running = Mutex::new(running);
    assert!(m
        .restore_windows(|pid, start, image| {
            let proc = running.lock().unwrap().remove(&pid).unwrap();
            assert_eq!(start, proc.started());
            assert_eq!(image, java);
            Ok(Some(proc))
        })
        .unwrap());
    assert!(m.progress().uses(&p.id) && m.progress().uses(&q.id));
    let start = Instant::now();
    while m.progress().uses(&p.id) {
        assert!(start.elapsed() < Duration::from_secs(10));
        thread::sleep(Duration::from_millis(15))
    }
    assert!(m.progress().uses(&q.id));
    assert!(m.library(Some(Op::Delete { id: q.id.clone() })).is_err());
    while m.progress().playing || m.progress().running {
        assert!(start.elapsed() < Duration::from_secs(10));
        thread::sleep(Duration::from_millis(15))
    }
    assert!(!super::super::unfinished(&m.data).unwrap());
}
