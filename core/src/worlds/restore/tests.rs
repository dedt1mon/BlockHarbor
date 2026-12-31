use super::*;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::io::Write;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

const PID: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const SID: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const OTHER: &str = "cccccccccccccccccccccccccccccccc";
const WORLD: &str = "Новый мир ☃";
const BASE: &str = ".bh/world-restore";

fn fixture(test: impl FnOnce(&Work<'_>, &Path, &Path)) {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-4");
    let root = data.join("instances").join(PID);
    fs::create_dir_all(&root).unwrap();
    let p = crate::profiles::Profile {
        id: PID.into(),
        name: "Тест".into(),
        version: "1.21.1".into(),
        loader: "vanilla".into(),
        loader_version: None,
        favorite: false,
    };
    let work = Work {
        history: Default::default(),
        data: &data,
        root: &root,
        p: &p,
        mode: crate::NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    test(
        &work,
        &root.join("saves").join(WORLD),
        &tmp.path().join("копия.zip"),
    )
}

fn make_world(at: &Path, body: &str) {
    fs::create_dir_all(at).unwrap();
    fs::write(at.join("level.dat"), body).unwrap();
}

fn archive(at: &Path, edit: impl FnOnce(&mut Value)) {
    let mut zip = ZipWriter::new(File::create(at).unwrap());
    let opts = SimpleFileOptions::default()
        .compression_method(CompressionMethod::Deflated)
        .large_file(true);
    let mut records = vec![];
    for (rel, bytes) in [("level.dat", "new"), ("region/r.0.0.mca", "chunks")] {
        let path = format!("saves/{WORLD}/{rel}");
        zip.start_file(format!("payload/{path}"), opts).unwrap();
        zip.write_all(bytes.as_bytes()).unwrap();
        records.push(json!({"path":path,"size":bytes.len(),"sha256":hex::encode(Sha256::digest(bytes.as_bytes()))}));
    }
    let mut meta = json!({
        "format":"BlockHarborRecovery","version":1,"id":SID,"profile":{"id":PID,"version":"1.21.1"},
        "scope":"world","world":WORLD,"sections":[format!("saves/{WORLD}")],"files":records,
        "created":1700000000.125,"pins":[],"settings":{"extra":"ignored"},"content":[]
    });
    edit(&mut meta);
    zip.start_file("recovery.json", opts).unwrap();
    zip.write_all(&serde_json::to_vec(&meta).unwrap()).unwrap();
    zip.finish().unwrap();
}

#[test]
fn zip64_world_swap_undo_and_redo_preserve_both_versions() {
    fixture(|work, active, zip| {
        make_world(active, "old");
        fs::write(active.join("old.txt"), "keep").unwrap();
        archive(zip, |_| {});
        restore(work, zip, SID, WORLD).unwrap();
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"new");
        assert_eq!(
            fs::read(active.join("region/r.0.0.mca")).unwrap(),
            b"chunks"
        );
        assert!(!active.join("old.txt").exists());
        assert_eq!(fs::read_dir(active.parent().unwrap()).unwrap().count(), 1);
        let previous_list = previous(work.root).unwrap();
        assert_eq!(previous_list.len(), 1);
        let token = &previous_list[0].token;
        assert!(rollback(work, "Другое имя", token).is_err());
        assert!(rollback(work, WORLD, "../saves").is_err());
        rollback(work, WORLD, token).unwrap();
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"old");
        assert_eq!(fs::read(active.join("old.txt")).unwrap(), b"keep");
        assert!(!active.join("region").exists());
        assert!(rollback(work, WORLD, token).is_err());
        let next = previous(work.root).unwrap();
        assert_eq!(next.len(), 1);
        assert_ne!(&next[0].token, token);
        rollback(work, WORLD, &next[0].token).unwrap();
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"new");
    })
}

#[test]
fn external_legacy_copy_is_bound_to_preview_and_can_recreate_missing_world() {
    fixture(|work, active, zip| {
        archive(zip, |v| v["profile"]["id"] = json!(OTHER));
        let info = preview(work, zip).unwrap();
        assert_eq!(info.version, "1.21.1");
        assert_eq!(info.world, WORLD);
        assert_eq!(info.files, 2);
        assert_eq!(info.created, 1_700_000_000_125);
        assert_eq!(info.bytes, 9);
        assert_eq!(info.sha512.len(), 128);
        assert!(restore(work, zip, SID, WORLD).is_err());
        archive(zip, |_| {});
        assert!(restore_file(work, zip, &info).is_err());
        assert!(restore(work, zip, OTHER, WORLD).is_err());
        assert!(restore(work, zip, SID, "Другой мир").is_err());
        assert!(!active.exists());
        archive(zip, |v| v["profile"]["id"] = json!(OTHER));
        let new_info = preview(work, zip).unwrap();
        restore_file(work, zip, &new_info).unwrap();
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"new");
        assert!(previous(work.root).unwrap().is_empty());
    })
}

#[test]
fn checksum_or_descriptor_failure_keeps_the_original_and_no_partial_files() {
    fixture(|work, active, zip| {
        make_world(active, "old");
        for (field, invalid) in [
            ("scope", json!("build")),
            ("version", json!(2)),
            ("world", json!("../world")),
            ("sections", json!(["saves"])),
        ] {
            archive(zip, |v| v[field] = invalid);
            assert!(restore(work, zip, SID, WORLD).is_err());
        }
        archive(zip, |v| v["files"][1]["sha256"] = json!("0".repeat(64)));
        assert!(restore(work, zip, SID, WORLD)
            .unwrap_err()
            .contains("сумма"));
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"old");
        assert!(!active.join("region").exists());
        assert_eq!(fs::read_dir(work.root.join(BASE)).unwrap().count(), 0);
    })
}

#[test]
fn unsafe_paths_aliases_and_file_directory_conflicts() {
    let path = |s: &str| format!("saves/{WORLD}/{s}");
    for leaf in [
        "",
        "level.dat/",
        "dir//x",
        "dir/../x",
        "../test",
        "/foo",
        "a\\file",
        "name:stream",
        "aux.dat",
        "CLOCK$",
        "DIR~1/x",
        "ПАПКА~1/x",
        "session.LOCK",
        "a./foo",
    ] {
        assert!(validate_files([path(leaf).as_str()]).is_err(), "{leaf}");
    }
    for (a, b) in [
        ("a", "A"),
        ("a", "a/b"),
        ("a/z", "A/b"),
        ("a", "a"),
        ("É/x", "E\u{301}/y"),
    ] {
        assert!(
            validate_files([path(a).as_str(), path(b).as_str()]).is_err(),
            "{a} {b}"
        );
    }
    assert!(validate_files([path("a/x").as_str(), path("a/y").as_str()]).is_ok());
}

#[test]
fn locked_nonworld_and_case_colliding_targets_are_preserved() {
    fixture(|work, active, zip| {
        archive(zip, |_| {});
        let alias = active.with_file_name(WORLD.to_uppercase());
        make_world(&alias, "other");
        assert!(restore(work, zip, SID, WORLD).is_err());
        assert_eq!(fs::read(alias.join("level.dat")).unwrap(), b"other");
        fs::remove_dir_all(alias).unwrap();
        fs::create_dir_all(active).unwrap();
        fs::write(active.join("not-a-world.txt"), "keep").unwrap();
        assert!(restore(work, zip, SID, WORLD).is_err());
        make_world(active, "in use");
        let guard = File::create(active.join("session.lock")).unwrap();
        guard.lock().unwrap();
        assert!(restore(work, zip, SID, WORLD).is_err());
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"in use");
        assert!(previous(work.root).unwrap().is_empty());
    })
}

#[test]
fn cancellation_during_extraction_never_publishes_any_files() {
    fixture(|work, active, zip| {
        make_world(active, "old");
        archive(zip, |_| {});
        let stop = work.stop.clone();
        let cancel = |s: &str, _, _| {
            if s.starts_with("Восстанавливаем") {
                stop.store(true, Ordering::Relaxed)
            }
        };
        let request = Work {
            history: work.history.clone(),
            stop: stop.clone(),
            stage: &cancel,
            ..*work
        };
        assert!(restore(&request, zip, SID, WORLD).is_err());
        assert!(stop.load(Ordering::Relaxed));
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"old");
        assert_eq!(fs::read_dir(work.root.join(BASE)).unwrap().count(), 0);
    })
}

#[test]
fn startup_reconciles_either_crash_boundary_and_is_idempotent() {
    for completed in [false, true] {
        fixture(|work, active, _| {
            let event = Previous {
                world: WORLD.into(),
                token: SID.into(),
                created: 1700000000000,
            };
            let base = work.root.join(BASE);
            let slot = base.join(&event.token);
            let held = slot.join(format!("{WORLD}.before-restore-{}", event.created));
            let staging = slot.join("incoming");
            let journal = base.join("pending.json");
            make_world(active, "original");
            make_world(&staging, "replacement");
            fs::write(
                slot.join("previous.json"),
                serde_json::to_vec(&event).unwrap(),
            )
            .unwrap();
            let pending = json!({"event":event,"source":null,"occupied":true,"swapping":true});
            fs::write(&journal, serde_json::to_vec(&pending).unwrap()).unwrap();
            fs::rename(active, &held).unwrap();
            if completed {
                fs::rename(&staging, active).unwrap();
            }
            recover(work.root).unwrap();
            recover(work.root).unwrap();
            let expected = if completed { "replacement" } else { "original" };
            assert_eq!(
                fs::read_to_string(active.join("level.dat")).unwrap(),
                expected
            );
            assert_eq!(previous(work.root).unwrap().len(), usize::from(completed));
            if completed {
                assert_eq!(fs::read(held.join("level.dat")).unwrap(), b"original");
            }
            assert!(!staging.exists() && !journal.exists());
        })
    }
}

#[cfg(unix)]
#[test]
fn symlinked_world_archive_or_restore_slot_cannot_redirect_writes() {
    use std::os::unix::fs::symlink;
    fixture(|work, active, zip| {
        archive(zip, |_| {});
        let outside = zip.with_file_name("outside");
        make_world(&outside, "untouched");
        fs::create_dir_all(active.parent().unwrap()).unwrap();
        symlink(&outside, active).unwrap();
        assert!(restore(work, zip, SID, WORLD).is_err());
        fs::remove_file(active).unwrap();
        make_world(active, "original");
        symlink(&outside, active.join("region")).unwrap();
        assert!(restore(work, zip, SID, WORLD).is_err());
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"original");
        fs::remove_dir_all(active).unwrap();
        let alias = zip.with_file_name("alias.zip");
        symlink(zip, &alias).unwrap();
        assert!(restore(work, &alias, SID, WORLD).is_err());
        fs::remove_dir(work.root.join(BASE)).unwrap();
        fs::remove_dir(work.root.join(".bh")).unwrap();
        symlink(&outside, work.root.join(".bh")).unwrap();
        assert!(restore(work, zip, SID, WORLD).is_err());
        assert!(!active.exists());
        assert_eq!(fs::read(outside.join("level.dat")).unwrap(), b"untouched");
        assert_eq!(fs::read_dir(outside).unwrap().count(), 1);
    })
}

#[test]
fn python_zipfile_v1_with_zip64_sizes_offsets_and_eocd() {
    // Python zipfile, same stream API as the 3.x writer with ZIP64_LIMIT=10
    // to exercise an actual ZIP64 EOCD without shipping gigabytes of data.
    use base64::{engine::general_purpose::STANDARD, Engine};
    let bytes = STANDARD
        .decode(concat!(
            "UEsDBC0AAAgIAAAAIQCcZmk0//////////8tABQAcGF5bG9hZC9zYXZlcy/QndC+0LLRi9C5INC8",
            "0LjRgCDimIMvbGV2ZWwuZGF0AQAQAAsAAAAAAAAADQAAAAAAAABLK8rPVQioLMnIzwMAUEsDBC0A",
            "AAAIAIGTlF1x+Dd+//////////8NABQAcmVjb3ZlcnkuanNvbgEAEADkAQAAAAAAABkBAAAAAAAA",
            "hVExTsQwEPxK5BrlsknsSyipqGlPFI694SJCHNlWEESRkCj5AA2foAIJ8QbfF3gJXu4aJMRt4117",
            "ZnZ2PbPW2Bvp2WnCznqjrs+lbYy9QGUmtHfsJGHxdJ0ZIgJi1WmCNkeCeKM1bddjhM8HljwSv7sx",
            "SHNIgS1RyykzkhK7NbbXhNsn8Sa8hM/wunsK70n4CG+7h+Tr+ZEQDpWPvl2kbZiTE7rV39hLMtvt",
            "gZQ79L4brog4U3NlBo8DrWhDzzTUj+jMRum35Oof9VWPE/apjism6e6exgDapNvKnAuiQ9uKUoOq",
            "oKgr2UBe1AKwkapWnBclYCWBl5XMJAehYc2FqAAypbO6BVEjW8iXsig90vfAOjtECjlfvgFQSwEC",
            "LQMtAAAICAAAACEAnGZpNP//////////LQAUAAAAAAAAAAAAgAEAAAAAcGF5bG9hZC9zYXZlcy/Q",
            "ndC+0LLRi9C5INC80LjRgCDimIMvbGV2ZWwuZGF0AQAQAAsAAAAAAAAADQAAAAAAAABQSwECLQMt",
            "AAAACACBk5Rdcfg3fv//////////DQAcAAAAAAAAAAAAgAH/////cmVjb3ZlcnkuanNvbgEAGADk",
            "AQAAAAAAABkBAAAAAAAAbAAAAAAAAABQSwYGLAAAAAAAAAAtAC0AAAAAAAAAAAACAAAAAAAAAAIA",
            "AAAAAAAAxgAAAAAAAADEAQAAAAAAAFBLBgcAAAAAigIAAAAAAAABAAAAUEsFBgAAAAACAAIAxgAA",
            "AMQBAAAAAA==",
        ))
        .unwrap();
    fixture(|work, active, zip| {
        fs::write(zip, bytes).unwrap();
        restore(work, zip, SID, WORLD).unwrap();
        assert_eq!(fs::read(active.join("level.dat")).unwrap(), b"from Python");
    });
}

#[test]
fn crc_is_checked_even_when_local_header_matches_directory_and_sha256_is_valid() {
    fixture(|work, active, zip| {
        archive(zip, |_| {});
        let mut bytes = fs::read(zip).unwrap();
        let directory = bytes.windows(4).position(|w| w == b"PK\x01\x02").unwrap();
        bytes[14] ^= 1;
        bytes[directory + 16] ^= 1;
        fs::write(zip, bytes).unwrap();
        assert!(restore(work, zip, SID, WORLD).is_err());
        assert!(!active.exists());
    });
}

#[test]
fn symlink_entry_and_duplicate_name_are_never_extracted() {
    fixture(|work, active, zip| {
        archive(zip, |_| {});
        let mut bytes = fs::read(zip).unwrap();
        let directory = bytes.windows(4).position(|w| w == b"PK\x01\x02").unwrap();
        bytes[directory + 5] = 3; // Unix
        bytes[directory + 38..directory + 42].copy_from_slice(&(0o120777u32 << 16).to_le_bytes());
        fs::write(zip, bytes).unwrap();
        assert!(restore(work, zip, SID, WORLD).is_err());
        archive(zip, |v| v["files"][1] = v["files"][0].clone());
        assert!(restore(work, zip, SID, WORLD).is_err());
        archive(zip, |v| {
            v["files"][1]["path"] = json!(format!("saves/{WORLD}/../outside"))
        });
        assert!(restore(work, zip, SID, WORLD).is_err());
        assert!(!active.exists());
        assert!(!work.root.join("saves/outside").exists());
    });
}
