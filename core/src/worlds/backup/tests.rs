use super::*;
use std::io::Read;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

const NAME: &str = "Зимняя бухта ☃";
fn with_world(f: impl FnOnce(&Work<'_>, &Path)) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let p = profiles::state(&data).unwrap().profiles.remove(0);
    let root = data.join("instances").join(&p.id);
    let world = root.join("saves").join(NAME);
    fs::create_dir_all(world.join("region")).unwrap();
    fs::write(world.join("level.dat"), b"test level").unwrap();
    fs::write(world.join("session.lock"), b"keep").unwrap();
    fs::write(world.join("region/r.0.0.mca"), b"region").unwrap();
    let work = Work {
        history: Default::default(),
        data: &data,
        root: &root,
        p: &p,
        mode: crate::NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    f(&work, &world);
}

#[test]
fn legacy_manifest_and_unicode_payload_do_not_include_locks_or_other_profiles() {
    with_world(|w, dir| {
        fs::write(dir.join("region/session.lock"), b"skip").unwrap();
        fs::write(w.root.join("personal.dat"), b"private").unwrap();
        let held = File::options()
            .read(true)
            .write(true)
            .open(dir.join("session.lock"))
            .unwrap();
        held.try_lock().unwrap();
        let s = create(w, NAME, "live", 10).unwrap();
        let (found, file) = path(w, &s.id).unwrap();
        assert_eq!(found.created, s.created);
        assert_eq!(found.files, 2);
        assert_eq!(found.kind, "live");
        assert_eq!(found.bytes, fs::metadata(&file).unwrap().len());
        assert_eq!(
            file,
            w.data
                .join("recovery")
                .join(&w.p.id)
                .join(format!("{}.zip", s.id))
        );
        drop(held);
        assert_eq!(fs::read(dir.join("session.lock")).unwrap(), b"keep");
        let mut zip = zip::ZipArchive::new(File::open(file).unwrap()).unwrap();
        assert_eq!(zip.len(), 3);
        let m: serde_json::Value =
            serde_json::from_reader(zip.by_name("recovery.json").unwrap()).unwrap();
        assert_eq!(m["format"], "BlockHarborRecovery");
        assert_eq!(m["version"], 1);
        assert_eq!(m["id"], s.id);
        assert_eq!(m["profile"]["id"], w.p.id);
        assert_eq!(m["profile"]["version"], w.p.version);
        assert_eq!(m["scope"], "world");
        assert_eq!(m["world"], NAME);
        assert_eq!(m["sections"], serde_json::json!([format!("saves/{NAME}")]));
        for item in m["files"].as_array().unwrap() {
            let name = item["path"].as_str().unwrap();
            let original = fs::read(w.root.join(name)).unwrap();
            let mut bytes = Vec::new();
            zip.by_name(&format!("payload/{name}"))
                .unwrap()
                .read_to_end(&mut bytes)
                .unwrap();
            assert_eq!(bytes, original);
            assert_eq!(item["sha256"], hex::encode(Sha256::digest(&bytes)));
            assert_eq!(item["size"], bytes.len());
        }
    })
}

#[test]
fn auto_retention_keeps_manual_live_legacy_and_other_world() {
    with_world(|w, dir| {
        let first = create(w, NAME, "before", 2).unwrap();
        let old_archive = path(w, &first.id).unwrap().1;
        let db = profiles::open(w.data).unwrap();
        db.execute("DELETE FROM bh4_world_backups WHERE id=?1", [&first.id])
            .unwrap();
        let other = dir.with_file_name("Другой");
        fs::create_dir(&other).unwrap();
        fs::write(other.join("level.dat"), b"other").unwrap();
        let saved = create(w, "Другой", "after", 2).unwrap();
        let manual = create(w, NAME, "manual", 2).unwrap();
        let live = create(w, NAME, "live", 2).unwrap();
        let expired = create(w, NAME, "datapack", 2).unwrap();
        let path_expired = path(w, &expired.id).unwrap().1;
        let a = create(w, NAME, "after", 2).unwrap();
        let b = create(w, NAME, "before", 2).unwrap();
        assert_eq!(list(w).unwrap().len(), 6);
        for id in [&first.id, &saved.id, &manual.id, &live.id, &a.id, &b.id] {
            assert!(path(w, id).unwrap().1.is_file());
        }
        assert!(old_archive.is_file());
        assert!(!path_expired.exists());
        assert!(path(w, &expired.id).is_err());
    })
}

#[test]
fn cancellation_and_source_changes_never_publish_or_prune() {
    with_world(|w, dir| {
        let old = create(w, NAME, "before", 1).unwrap();
        let stop = w.stop.clone();
        let interrupt = |_: &str, d: u64, _: u64| {
            if d > 0 {
                stop.store(true, Ordering::Release);
            }
        };
        let mut busy = Work {
            history: w.history.clone(),
            stop: stop.clone(),
            data: w.data,
            root: w.root,
            p: w.p,
            mode: w.mode,
            stage: &interrupt,
        };
        assert!(create(&busy, NAME, "after", 1).is_err());
        stop.store(false, Ordering::Release);
        let change = |_: &str, d: u64, _: u64| {
            if d > 0 {
                fs::write(dir.join("new-chunk"), b"changed").unwrap();
            }
        };
        busy.stage = &change;
        assert!(create(&busy, NAME, "after", 1).is_err());
        assert_eq!(list(w).unwrap()[0].id, old.id);
        assert_eq!(fs::read_dir(folder(w).unwrap()).unwrap().count(), 1);
    })
}

#[test]
fn manual_removal_only_moves_the_selected_copy_to_trash() {
    with_world(|w, dir| {
        let s = create(w, NAME, "manual", 10).unwrap();
        let original = path(w, &s.id).unwrap().1;
        let bytes = fs::read(&original).unwrap();
        for id in ["../other", "C:/other", &"a".repeat(32)] {
            assert!(remove(w, id).is_err());
        }
        let mut foreign = w.p.clone();
        foreign.id = "b".repeat(32);
        let other = Work {
            history: w.history.clone(),
            p: &foreign,
            root: w.root,
            data: w.data,
            mode: w.mode,
            stop: w.stop.clone(),
            stage: w.stage,
        };
        assert!(remove(&other, &s.id).is_err());
        remove(w, &s.id).unwrap();
        assert!(list(w).unwrap().is_empty());
        assert!(!original.exists());
        assert_eq!(
            fs::read(
                folder(w)
                    .unwrap()
                    .join(".trash")
                    .join(format!("{}.zip", s.id))
            )
            .unwrap(),
            bytes
        );
        assert_eq!(fs::read(dir.join("level.dat")).unwrap(), b"test level");
        assert!(remove(w, &s.id).is_err());
    })
}

#[test]
fn sqlite_failures_do_not_destroy_existing_backups() {
    with_world(|w, _| {
        let old = create(w, NAME, "before", 1).unwrap();
        let file = path(w, &old.id).unwrap().1;
        let payload = fs::read(&file).unwrap();
        let db = profiles::open(w.data).unwrap();
        for (setting, expected) in [("trusted_schema", 0), ("synchronous", 2)] {
            let actual: i32 = db
                .pragma_query_value(None, setting, |row| row.get(0))
                .unwrap();
            assert_eq!(actual, expected);
        }
        db.execute_batch(
            "CREATE TRIGGER stop_write BEFORE INSERT ON bh4_world_backups
             BEGIN SELECT RAISE(ABORT, 'simulate failed insert'); END;",
        )
        .unwrap();
        assert!(create(w, NAME, "after", 1).is_err());
        assert_eq!(list(w).unwrap().len(), 1);
        assert_eq!(fs::read_dir(folder(w).unwrap()).unwrap().count(), 1);
        // A deferred constraint lets DELETE succeed, but fails at COMMIT,
        // after the archive has physically moved into the trash directory.
        db.execute_batch(
            "DROP TRIGGER stop_write;
             CREATE TABLE pinned (id TEXT REFERENCES care_snapshots(id)
                DEFERRABLE INITIALLY DEFERRED);
             INSERT INTO pinned SELECT id FROM care_snapshots;",
        )
        .unwrap();
        let next = create(w, NAME, "after", 1).unwrap();
        assert!(path(w, &next.id).is_ok());
        assert_eq!(list(w).unwrap().len(), 2);
        // Pruning failed its deferred commit. Both files must still
        // exist. User trash uses a separate, rename-only path now.
        assert!(path(w, &old.id).is_ok());
        assert_eq!(fs::read(&file).unwrap(), payload);
        db.execute_batch("DROP TABLE pinned;").unwrap();
        let current = create(w, NAME, "after", 1).unwrap();
        let snapshots = list(w).unwrap();
        assert_eq!(snapshots.len(), 1);
        assert_eq!(snapshots[0].id, current.id);
        assert!(!file.exists());
    });
}

#[test]
fn path_limits_and_disk_budget_are_checked_before_writing() {
    assert!(budget(50 * MIB, 82 * MIB).is_ok());
    assert!(budget(50 * MIB, 82 * MIB - 1).is_err());
    with_world(|w, dir| {
        assert!(create(w, "../other", "manual", 1).is_err());
        fs::write(dir.join("level.dat"), b"").unwrap();
        assert!(create(w, NAME, "manual", 1).is_err());
        assert!(list(w).unwrap().is_empty());
    })
}

#[cfg(unix)]
#[test]
fn hard_links_junctions_and_unsafe_recovery_paths_are_refused() {
    with_world(|w, dir| {
        let private = w.root.join("private.dat");
        fs::write(&private, b"private").unwrap();
        let link = dir.join("via-link");
        fs::hard_link(&private, &link).unwrap();
        assert!(create(w, NAME, "manual", 1).is_err());
        fs::remove_file(&link).unwrap();
        std::os::unix::fs::symlink(w.data, &link).unwrap();
        assert!(create(w, NAME, "manual", 1).is_err());
        fs::remove_file(link).unwrap();
        std::os::unix::fs::symlink(w.root, w.data.join("recovery")).unwrap();
        assert!(create(w, NAME, "manual", 1).is_err());
        assert_eq!(fs::read(private).unwrap(), b"private");
    })
}
