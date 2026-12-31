use super::*;

fn fixture() -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    fs::create_dir(root.join("mods")).unwrap();
    fs::create_dir(root.join(".bh")).unwrap();
    fs::write(root.join("mods/Мод 1.jar"), b"1").unwrap();
    fs::write(root.join("mods/tool.jar"), b"tool").unwrap();
    fs::write(root.join(".bh/test.bin"), b"2").unwrap();
    dir
}

fn remove(name: &str) -> Action {
    Action::Remove { name: name.into() }
}

fn add(root: &Path, name: &str) -> Action {
    Action::Add {
        sha512: hex::encode(Sha512::digest(b"2")),
        src: root.join(".bh/test.bin"),
        name: name.into(),
    }
}

fn group(root: &Path) -> Vec<Action> {
    vec![
        remove("Мод 1.jar"),
        add(root, "Мод 1.jar"),
        Action::Rename {
            from: "tool.jar".into(),
            to: "tool.jar.disabled".into(),
        },
        add(root, "dep.JAR"),
    ]
}

fn original(root: &Path) {
    assert_eq!(fs::read(root.join("mods/Мод 1.jar")).unwrap(), b"1");
    assert_eq!(fs::read(root.join("mods/tool.jar")).unwrap(), b"tool");
    assert_eq!(fs::read_dir(root.join("mods")).unwrap().count(), 2);
    assert!(!can_undo(root));
}

#[test]
fn one_undo_restores_group_without_downloads() {
    let dir = fixture();
    let root = dir.path();
    apply(root, group(root)).unwrap();
    fs::remove_file(root.join(".bh/test.bin")).unwrap();
    assert!(can_undo(root));
    assert_eq!(fs::read(root.join("mods/Мод 1.jar")).unwrap(), b"2");
    assert_eq!(
        fs::read(root.join("mods/tool.jar.disabled")).unwrap(),
        b"tool"
    );
    assert_eq!(fs::read(root.join("mods/dep.JAR")).unwrap(), b"2");
    undo(root).unwrap();
    original(root);
    assert!(undo(root).is_err());
}

#[test]
fn recover_after_every_move_in_install_and_undo() {
    // Drop all RAM state and restart at each possible interruption point,
    // including the window between the final move and the commit.
    for reverse in [false, true] {
        for n in 0..=4 {
            let dir = fixture();
            let root = dir.path();
            let batch = if reverse {
                apply(root, group(root)).unwrap();
                Book::load(root).unwrap().history.pop().unwrap()
            } else {
                prepare(root, group(root)).unwrap()
            };
            let book = Book {
                pending: Some(batch),
                history: vec![],
            };
            book.save(root).unwrap();
            let batch = book.pending.as_ref().unwrap();
            for j in 0..n {
                let (from, to) = batch.paths(root, if reverse { 3 - j } else { j });
                if reverse {
                    move_new(&to, &from).unwrap();
                } else {
                    move_new(&from, &to).unwrap();
                }
            }
            drop(book);
            recover(root).unwrap();
            recover(root).unwrap();
            original(root);
        }
    }
}

#[test]
fn modified_file_or_occupied_destination_blocks_the_whole_undo() {
    let dir = fixture();
    let root = dir.path();
    apply(root, group(root)).unwrap();
    fs::write(root.join("mods/Мод 1.jar"), b"x").unwrap();
    assert!(undo(root).is_err());
    assert_eq!(fs::read(root.join("mods/Мод 1.jar")).unwrap(), b"x");
    assert!(root.join("mods/dep.JAR").exists());
    fs::write(root.join("mods/Мод 1.jar"), b"2").unwrap();
    fs::write(root.join("mods/tool.jar"), b"other").unwrap();
    assert!(undo(root).is_err());
    assert_eq!(fs::read(root.join("mods/tool.jar")).unwrap(), b"other");
    assert!(root.join("mods/dep.JAR").exists());
    assert!(can_undo(root));
    fs::remove_file(root.join("mods/tool.jar")).unwrap();
    undo(root).unwrap();
    original(root);
}

#[test]
fn interrupted_recovery_can_resume_after_external_conflict() {
    let dir = fixture();
    let root = dir.path();
    let book = Book {
        pending: Some(prepare(root, vec![remove("tool.jar")]).unwrap()),
        history: vec![],
    };
    book.save(root).unwrap();
    book.pending.unwrap().forward(root).unwrap();
    let file = root.join("mods/tool.jar");
    fs::write(&file, b"another tool").unwrap();
    assert!(recover(root).is_err());
    assert_eq!(fs::read(&file).unwrap(), b"another tool");
    fs::remove_file(file).unwrap();
    recover(root).unwrap();
    original(root);
}

#[test]
fn no_overwrite_no_duplicate_and_no_outside_staging() {
    let dir = fixture();
    let root = dir.path();
    for actions in [
        vec![remove("Мод 1.jar"), add(root, "tool.jar")],
        vec![add(root, "TOOL.JAR")],
        vec![remove("tool.jar"), remove("tool.jar")],
        vec![add(root, "One.jar"), add(root, "ONE.JAR")],
        vec![Action::Add {
            sha512: hex::encode(Sha512::digest(b"2")),
            src: root.join(".bh/../mods/tool.jar"),
            name: "n.jar".into(),
        }],
        vec![Action::Add {
            sha512: hex::encode(Sha512::digest(b"2")),
            src: root.join("mods/tool.jar"),
            name: "n.jar".into(),
        }],
    ] {
        assert!(apply(root, actions).is_err());
        original(root);
    }
    assert!(move_new(&root.join("mods/Мод 1.jar"), &root.join("mods/tool.jar")).is_err());
    original(root);
}

#[test]
fn malformed_names_and_tampered_ledger_are_rejected() {
    for name in [
        ".jar",
        "mod.exe",
        "x.jar.",
        "x.jar ",
        "x.jar.disabled.disabled",
        "dir/mod.jar",
        "dir\\mod.jar",
        "../x.jar",
        "C:x.jar",
        "NUL.jar",
        "x:alt.jar",
        "CONIN$.jar",
        "COM¹.jar",
        "PRN .jar",
        "x\u{202e}.jar",
    ] {
        assert!(!valid(name), "{name}");
    }
    assert!(valid("Мод 1 + [test].JAR.DISABLED"));
    let dir = fixture();
    let root = dir.path();
    let mut batch = prepare(root, group(root)).unwrap();
    batch.moves[0].from = Some("../bad.jar".into());
    Book {
        pending: Some(batch),
        history: vec![],
    }
    .save(root)
    .unwrap();
    assert!(recover(root).is_err());
    original(root);
    assert!(!root.join("bad.jar").exists());
}

#[test]
fn history_is_bounded_and_unmanaged_files_are_kept() {
    let dir = fixture();
    let root = dir.path();
    apply(root, vec![remove("tool.jar")]).unwrap();
    let folder = Book::load(root).unwrap().history[0].trash(root);
    fs::write(folder.join("user.txt"), b"save").unwrap();
    for i in 0..LIMIT {
        apply(root, vec![add(root, &format!("m{i}.jar"))]).unwrap();
    }
    assert_eq!(fs::read(folder.join("user.txt")).unwrap(), b"save");
    assert!(!folder.join("0.bin").exists());
    for _ in 0..LIMIT {
        undo(root).unwrap();
    }
    assert!(!can_undo(root));
    assert!(!root.join("mods/tool.jar").exists());
}

#[cfg(unix)]
#[test]
fn redirected_paths_and_hardlinks_are_never_followed() {
    use std::os::unix::fs::symlink;
    let dir = fixture();
    let root = dir.path();
    let outside = tempfile::tempdir().unwrap();
    symlink(outside.path(), root.join(".bh/trash")).unwrap();
    assert!(apply(root, group(root)).is_err());
    assert_eq!(fs::read_dir(outside.path()).unwrap().count(), 0);
    fs::remove_file(root.join(".bh/trash")).unwrap();
    let fake = root.join("mods/other.jar");
    symlink(root.join("mods/tool.jar"), &fake).unwrap();
    assert!(apply(root, vec![remove("other.jar")]).is_err());
    fs::remove_file(&fake).unwrap();
    fs::hard_link(root.join("mods/tool.jar"), &fake).unwrap();
    assert!(apply(root, vec![remove("other.jar")]).is_err());
    fs::remove_file(fake).unwrap();
    original(root);
}

#[test]
fn changed_download_cannot_reach_the_mods_folder() {
    let dir = fixture();
    let root = dir.path();
    let actions = group(root);
    fs::write(root.join(".bh/test.bin"), b"3").unwrap();
    assert!(apply(root, actions).is_err());
    original(root);
    assert_eq!(fs::read_dir(root.join(".bh/trash")).unwrap().count(), 0);
}

// Model the journal boundary with small, distinct literal payloads. Real JAR
// metadata is read and validated by the planner before this boundary.
fn replacements() -> Vec<Update> {
    vec![
        Update {
            from: "Мод 1.jar".into(),
            to: "Мод 1.jar".into(),
            before: "1.0".into(),
            after: "2.0".into(),
        },
        Update {
            from: "tool.jar".into(),
            to: "tool-next.jar".into(),
            before: "3b".into(),
            after: "3".into(),
        },
    ]
}

fn mixed(root: &Path) -> Vec<Action> {
    fs::write(root.join("mods/latent.jar.disabled"), b"disabled").unwrap();
    // An update planner may insert a dependency before its parent.
    vec![
        add(root, "zzz.jar"),
        remove("tool.jar"),
        add(root, "tool-next.jar"),
        remove("Мод 1.jar"),
        add(root, "Мод 1.jar"),
        Action::Rename {
            from: "latent.jar.disabled".into(),
            to: "latent.jar".into(),
        },
    ]
}

fn unchanged(root: &Path) {
    assert_eq!(fs::read(root.join("mods/Мод 1.jar")).unwrap(), b"1");
    assert_eq!(fs::read(root.join("mods/tool.jar")).unwrap(), b"tool");
    assert_eq!(
        fs::read(root.join("mods/latent.jar.disabled")).unwrap(),
        b"disabled"
    );
    assert!(!root.join("mods/latent.jar").exists());
    assert!(!root.join("mods/tool-next.jar").exists());
    assert!(last_update(root).is_none());
}

#[test]
fn update_explains_every_move_and_undo_requires_latest_operation_token() {
    let dir = fixture();
    let root = dir.path();
    apply_update(root, mixed(root), replacements()).unwrap();
    let preview = last_update(root).unwrap();
    assert_eq!(preview.updates, replacements());
    assert_eq!(preview.added, ["zzz.jar"]);
    assert_eq!(preview.enabled, ["latent.jar"]);
    assert_eq!(last_update(root).unwrap().token, preview.token);
    assert!(undo(root).is_err());
    assert!(rollback(root, "").is_err());
    assert_eq!(fs::read(root.join("mods/Мод 1.jar")).unwrap(), b"2");
    // Interleaving an ordinary edit never lets a stale action revert it.
    apply(root, vec![add(root, "extra.jar")]).unwrap();
    assert!(last_update(root).is_none());
    assert!(rollback(root, &preview.token).is_err());
    assert!(root.join("mods/extra.jar").exists());
    undo(root).unwrap();
    let current = last_update(root).unwrap();
    assert_eq!(current.updates, replacements());
    rollback(root, &current.token).unwrap();
    unchanged(root);
    assert!(!root.join("mods/zzz.jar").exists());
    assert!(!can_undo(root));
    assert!(rollback(root, &current.token).is_err());
    apply_update(root, mixed(root), replacements()).unwrap();
    assert!(rollback(root, &current.token).is_err());
    let last = last_update(root).unwrap();
    fs::remove_file(root.join(".bh/test.bin")).unwrap();
    rollback(root, &last.token).unwrap();
    unchanged(root);
    assert_eq!(fs::read_dir(root.join(".bh/trash")).unwrap().count(), 0);
}

#[test]
fn every_update_and_rollback_interruption_restores_names_content_and_flags() {
    for reverse in [false, true] {
        for n in 0..=6 {
            let dir = fixture();
            let root = dir.path();
            apply_update(root, mixed(root), replacements()).unwrap();
            let mut book = Book::load(root).unwrap();
            let batch = book.history.pop().unwrap();
            assert_eq!(batch.moves.len(), 6);
            if !reverse {
                // Return every item to staging without discarding the slots.
                batch.restore(root).unwrap();
            }
            book.pending = Some(batch);
            book.save(root).unwrap();
            let pending = book.pending.as_ref().unwrap();
            for offset in 0..n {
                let (from, to) = pending.paths(root, if reverse { 5 - offset } else { offset });
                if reverse {
                    move_new(&to, &from).unwrap()
                } else {
                    move_new(&from, &to).unwrap()
                }
            }
            drop(book);
            assert!(last_update(root).is_none());
            recover(root).unwrap();
            recover(root).unwrap();
            unchanged(root);
            assert_eq!(fs::read_dir(root.join("mods")).unwrap().count(), 3);
            assert_eq!(fs::read_dir(root.join(".bh/trash")).unwrap().count(), 0);
        }
    }
}

#[test]
fn unrelated_writer_on_last_move_rolls_back_earlier_replacements() {
    let dir = fixture();
    let root = dir.path();
    apply_update(root, mixed(root), replacements()).unwrap();
    let mut book = Book::load(root).unwrap();
    let batch = book.history.pop().unwrap();
    batch.restore(root).unwrap();
    book.save(root).unwrap();
    batch.preflight(root, false).unwrap();
    // A foreign file appears after preflight but before the last move.
    fs::write(root.join("mods/zzz.jar"), b"external").unwrap();
    assert!(commit_batch(root, || Ok(batch)).is_err());
    unchanged(root);
    assert_eq!(fs::read(root.join("mods/zzz.jar")).unwrap(), b"external");
    assert!(Book::load(root).unwrap().pending.is_none());
}

#[test]
fn changed_backup_or_occupied_disabled_name_stops_update_rollback_before_first_move() {
    let dir = fixture();
    let root = dir.path();
    apply_update(root, mixed(root), replacements()).unwrap();
    let preview = last_update(root).unwrap();
    let backup = Book::load(root).unwrap().history[0].paths(root, 0).1;
    let occupied = root.join("mods/latent.jar.disabled");
    fs::write(&backup, b"tampered").unwrap();
    assert!(rollback(root, &preview.token).is_err());
    fs::write(&backup, b"1").unwrap();
    fs::write(&occupied, b"operator").unwrap();
    assert!(rollback(root, &preview.token).is_err());
    assert_eq!(fs::read(&occupied).unwrap(), b"operator");
    for name in ["zzz.jar", "Мод 1.jar", "tool-next.jar"] {
        assert_eq!(fs::read(root.join("mods").join(name)).unwrap(), b"2");
    }
    fs::remove_file(occupied).unwrap();
    rollback(root, &preview.token).unwrap();
    unchanged(root);
}

#[test]
fn missing_or_modified_receipt_cannot_redirect_or_block_a_confirmed_rollback() {
    for absent in [false, true] {
        let dir = fixture();
        let root = dir.path();
        apply_update(root, mixed(root), replacements()).unwrap();
        let before = last_update(root).unwrap();
        let receipt = Book::load(root).unwrap().history[0]
            .trash(root)
            .join("update-v1.json");
        if absent {
            fs::remove_file(&receipt).unwrap()
        } else {
            fs::write(&receipt, b"user file").unwrap()
        }
        let after = last_update(root).unwrap();
        assert_ne!(before.token, after.token);
        assert!(rollback(root, &before.token).is_err());
        assert_eq!(after.added, before.added);
        assert_eq!(after.enabled, before.enabled);
        for (row, wanted) in after.updates.iter().zip(replacements()) {
            assert_eq!(
                (row.from.as_str(), row.to.as_str()),
                (wanted.from.as_str(), wanted.to.as_str())
            );
            assert_eq!(row.before, "—");
            assert_eq!(row.after, "—");
        }
        rollback(root, &after.token).unwrap();
        unchanged(root);
        if !absent {
            assert_eq!(fs::read(receipt).unwrap(), b"user file")
        }
    }
}

#[test]
fn undeclared_removal_and_mismatched_target_fail_without_side_effects() {
    let dir = fixture();
    let root = dir.path();
    let mut rows = replacements();
    rows.pop();
    assert!(apply_update(root, mixed(root), rows).is_err());
    let mut rows = replacements();
    rows[0].to = "not-in-this-batch.jar".into();
    assert!(apply_update(root, mixed(root), rows).is_err());
    assert!(apply_update(root, mixed(root), vec![]).is_err());
    unchanged(root);
    assert!(!ledger(root).exists());
}

#[test]
fn replacement_can_consume_a_different_disabled_release_and_restore_both() {
    let dir = fixture();
    let root = dir.path();
    fs::write(root.join("mods/tool-next.jar.disabled"), b"new").unwrap();
    apply_update(
        root,
        vec![
            remove("tool.jar"),
            Action::Rename {
                from: "tool-next.jar.disabled".into(),
                to: "tool-next.jar".into(),
            },
        ],
        vec![replacements().pop().unwrap()],
    )
    .unwrap();
    assert_eq!(fs::read(root.join("mods/tool-next.jar")).unwrap(), b"new");
    let preview = last_update(root).unwrap();
    assert_eq!(preview.reenabled, ["tool-next.jar"]);
    rollback(root, &preview.token).unwrap();
    assert_eq!(
        fs::read(root.join("mods/tool-next.jar.disabled")).unwrap(),
        b"new"
    );
    assert_eq!(fs::read(root.join("mods/tool.jar")).unwrap(), b"tool");
}

#[cfg(windows)]
#[test]
fn windows_locked_backup_does_not_start_a_partial_rollback() {
    use std::os::windows::fs::OpenOptionsExt;
    use windows_sys::Win32::Storage::FileSystem::{FILE_SHARE_READ, FILE_SHARE_WRITE};
    let dir = fixture();
    let root = dir.path();
    apply_update(root, mixed(root), replacements()).unwrap();
    let preview = last_update(root).unwrap();
    let backup = Book::load(root).unwrap().history[0].paths(root, 0).1;
    let lock = File::options()
        .read(true)
        .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE)
        .open(backup)
        .unwrap();
    assert!(rollback(root, &preview.token).is_err());
    assert!(Book::load(root).unwrap().pending.is_none());
    assert!(root.join("mods/zzz.jar").exists());
    drop(lock);
    rollback(root, &preview.token).unwrap();
    unchanged(root);
}

#[test]
fn a_changed_later_source_cannot_leave_earlier_replacements_in_place() {
    let dir = fixture();
    let root = dir.path();
    apply_update(root, mixed(root), replacements()).unwrap();
    let mut book = Book::load(root).unwrap();
    let batch = book.history.pop().unwrap();
    batch.restore(root).unwrap();
    book.save(root).unwrap();
    batch.preflight(root, false).unwrap();
    fs::write(root.join("mods/tool.jar"), b"external").unwrap();
    assert!(commit_batch(root, || Ok(batch)).is_err());
    assert_eq!(fs::read(root.join("mods/Мод 1.jar")).unwrap(), b"1");
    assert_eq!(fs::read(root.join("mods/tool.jar")).unwrap(), b"external");
    assert_eq!(
        fs::read(root.join("mods/latent.jar.disabled")).unwrap(),
        b"disabled"
    );
    assert_eq!(fs::read_dir(root.join("mods")).unwrap().count(), 3);
    assert!(Book::load(root).unwrap().pending.is_none());
    assert!(!can_undo(root));
}

// Synchronisation can combine removals, a disabled local version, and
// staged downloads. The old active name can be taken by either kind of
// replacement. Use nested non-ASCII names to exercise all path checks.
const SYNC_ZIP: &str = "Клиент/Моды/extra.ZIP";
const SYNC_JAR: &str = "Клиент/Моды/client.jar";
const SYNC_OFF: &str = "Клиент/Моды/client.jar.disabled";

fn sync_fixture() -> tempfile::TempDir {
    let dir = fixture();
    let mods = dir.path().join("mods");
    fs::create_dir_all(mods.join("Клиент/Моды")).unwrap();
    fs::write(mods.join(SYNC_ZIP), b"extra").unwrap();
    fs::write(mods.join(SYNC_JAR), b"before").unwrap();
    fs::write(mods.join(SYNC_OFF), b"host").unwrap();
    dir
}

fn sync_group(root: &Path) -> Vec<Action> {
    vec![
        remove(SYNC_ZIP),
        remove(SYNC_JAR),
        remove("Мод 1.jar"),
        Action::Rename {
            from: SYNC_OFF.into(),
            to: SYNC_JAR.into(),
        },
        add(root, "Мод 1.jar"),
        add(root, "new.zip"),
    ]
}

fn expected(root: &Path) -> HashMap<String, String> {
    [SYNC_ZIP, SYNC_JAR, SYNC_OFF, "Мод 1.jar"]
        .into_iter()
        .map(|s| (s.to_owned(), hash(&root.join("mods").join(s)).unwrap()))
        .collect()
}

fn before_sync(root: &Path) {
    let mods = root.join("mods");
    assert_eq!(fs::read(mods.join(SYNC_ZIP)).unwrap(), b"extra");
    assert_eq!(fs::read(mods.join(SYNC_JAR)).unwrap(), b"before");
    assert_eq!(fs::read(mods.join(SYNC_OFF)).unwrap(), b"host");
    assert_eq!(fs::read(mods.join("Мод 1.jar")).unwrap(), b"1");
    assert_eq!(fs::read(mods.join("tool.jar")).unwrap(), b"tool");
    assert!(!mods.join("new.zip").exists());
    assert!(last_sync(root).is_none());
    assert!(sync_trash(root).unwrap().is_empty());
}

fn after_sync(root: &Path) {
    let mods = root.join("mods");
    assert!(!mods.join(SYNC_ZIP).exists());
    assert_eq!(fs::read(mods.join(SYNC_JAR)).unwrap(), b"host");
    assert!(!mods.join(SYNC_OFF).exists());
    assert_eq!(fs::read(mods.join("Мод 1.jar")).unwrap(), b"2");
    assert_eq!(fs::read(mods.join("tool.jar")).unwrap(), b"tool");
    assert_eq!(fs::read(mods.join("new.zip")).unwrap(), b"2");
}

#[test]
fn sync_verification_runs_before_commit_and_reverts_the_entire_batch_on_failure() {
    let dir = sync_fixture();
    let root = dir.path();
    let result = apply_sync_checked(root, sync_group(root), &expected(root), || {
        after_sync(root);
        assert!(Book::load(root)?.pending.is_some());
        assert!(last_sync(root).is_none());
        assert!(sync_trash(root)?.is_empty());
        Err("Повторная проверка не пройдена.".into())
    });
    assert_eq!(result.unwrap_err(), "Повторная проверка не пройдена.");
    before_sync(root);
    assert!(Book::load(root).unwrap().pending.is_none());
    assert_eq!(fs::read_dir(root.join(".bh/trash")).unwrap().count(), 0);
    recover(root).unwrap();
    before_sync(root);
}

#[test]
fn sync_interruptions_recover_at_every_move_during_fix_and_undo() {
    for reverse in [false, true] {
        for count in 0..=6 {
            let dir = sync_fixture();
            let root = dir.path();
            apply_sync_checked(root, sync_group(root), &expected(root), || Ok(())).unwrap();
            let mut book = Book::load(root).unwrap();
            let batch = book.history.pop().unwrap();
            assert_eq!(batch.moves.len(), 6);
            if !reverse {
                batch.restore(root).unwrap();
            }
            book.pending = Some(batch);
            book.save(root).unwrap();
            let pending = book.pending.as_ref().unwrap();
            for offset in 0..count {
                let (from, to) = pending.paths(root, if reverse { 5 - offset } else { offset });
                if reverse {
                    move_new(&to, &from).unwrap()
                } else {
                    move_new(&from, &to).unwrap()
                }
            }
            drop(book);
            recover(root).unwrap();
            recover(root).unwrap();
            before_sync(root);
            assert_eq!(fs::read_dir(root.join(".bh/trash")).unwrap().count(), 0);
        }
    }
}

#[test]
fn sync_binds_undo_to_the_latest_fix_and_preserves_old_trash_for_later_undo() {
    let dir = sync_fixture();
    let root = dir.path();
    apply_sync_checked(root, sync_group(root), &expected(root), || Ok(())).unwrap();
    after_sync(root);
    let stale = last_sync(root).unwrap();
    assert!(!can_undo(root));
    assert!(undo(root).is_err());
    assert!(last_update(root).is_none());
    assert!(rollback(root, &stale).is_err());
    let trash = sync_trash(root).unwrap();
    assert_eq!(trash.len(), 3);
    let (name, source, digest) = &trash[0];
    assert_eq!(name, "extra.ZIP");
    assert_eq!(*digest, hash(source).unwrap());

    // A previous quarantine slot can be reused without internet or
    // consuming the recovery copy on which an older undo still depends.
    let restore = Action::Add {
        src: source.clone(),
        name: name.clone(),
        sha512: digest.clone(),
    };
    apply_sync_checked(root, vec![restore], &HashMap::new(), || Ok(())).unwrap();
    assert_eq!(fs::read(root.join("mods/extra.ZIP")).unwrap(), b"extra");
    assert_eq!(fs::read(source).unwrap(), b"extra");
    assert!(undo_sync(root, &stale).is_err());
    let token = last_sync(root).unwrap();
    undo_sync(root, &token).unwrap();
    assert!(undo_sync(root, &token).is_err());
    assert!(!root.join("mods/extra.ZIP").exists());
    after_sync(root);
    assert_eq!(sync_trash(root).unwrap(), trash);

    apply(root, vec![remove("tool.jar")]).unwrap();
    assert!(last_sync(root).is_none());
    assert!(undo_sync(root, &stale).is_err());
    assert_eq!(sync_trash(root).unwrap()[0].0, "tool.jar");
    undo(root).unwrap();
    undo_sync(root, &last_sync(root).unwrap()).unwrap();
    before_sync(root);
}

#[test]
fn sync_rechecks_approved_digests_and_refuses_partial_undo_with_a_changed_backup() {
    let dir = sync_fixture();
    let root = dir.path();
    let mut stale = expected(root);
    stale.insert(SYNC_ZIP.into(), stale[SYNC_JAR].clone());
    assert!(apply_sync_checked(root, sync_group(root), &stale, || Ok(())).is_err());
    before_sync(root);
    stale.remove(SYNC_ZIP);
    assert!(apply_sync_checked(root, sync_group(root), &stale, || Ok(())).is_err());
    before_sync(root);

    apply_sync_checked(root, sync_group(root), &expected(root), || Ok(())).unwrap();
    let token = last_sync(root).unwrap();
    let backup = sync_trash(root).unwrap()[0].1.clone();
    fs::write(&backup, b"tampered").unwrap();
    assert!(undo_sync(root, &token).is_err());
    after_sync(root);
    fs::write(&backup, b"extra").unwrap();
    fs::write(root.join("mods").join(SYNC_OFF), b"outside").unwrap();
    assert!(undo_sync(root, &token).is_err());
    after_sync_occupied(root);
    fs::remove_file(root.join("mods").join(SYNC_OFF)).unwrap();
    undo_sync(root, &token).unwrap();
    before_sync(root);
}

fn after_sync_occupied(root: &Path) {
    let mods = root.join("mods");
    assert_eq!(fs::read(mods.join(SYNC_OFF)).unwrap(), b"outside");
    assert_eq!(fs::read(mods.join("new.zip")).unwrap(), b"2");
    assert_eq!(fs::read(mods.join(SYNC_JAR)).unwrap(), b"host");
    assert!(Book::load(root).unwrap().pending.is_none());
}

#[test]
fn sync_name_rules_reject_aliases_escape_and_non_mod_targets_without_loosening_edit_rules() {
    let dir = sync_fixture();
    let root = dir.path();
    for path in [
        "../bad.jar",
        "mods/../other.zip",
        "dir//name.jar",
        "/a.jar",
        "D:a.jar",
        "NUL/sub.jar",
        "a/.zip",
        "path/.jar.disabled",
        "foo/.hidden.exe",
        "CLOCK$/x.zip",
        "abc/file.jar:stream",
        "path\\bad.jar",
        "dir/../x.zip",
        "../.bh/trash/jar.zip",
        "x.zip.disabled.disabled",
    ] {
        assert!(!sync::valid(path), "{path}");
    }
    for path in [SYNC_OFF, SYNC_JAR, SYNC_ZIP, "zip.zip.disabled"] {
        assert!(sync::valid(path));
        assert!(!valid(path));
        assert!(apply(root, vec![add(root, path)]).is_err());
    }
    for op in [
        add(root, "Клиент/Моды/CLIENT.JAR"),
        add(root, "Клиент/Моды/test.jar.disabled"),
        add(root, "Клиент/Не существует/file.jar"),
        remove(SYNC_OFF),
        Action::Rename {
            from: SYNC_JAR.into(),
            to: "install.jar".into(),
        },
        Action::Rename {
            from: SYNC_OFF.into(),
            to: "install.zip".into(),
        },
    ] {
        assert!(apply_sync_checked(root, vec![op], &expected(root), || Ok(())).is_err());
        before_sync(root);
    }
}

#[cfg(unix)]
#[test]
fn sync_refuses_nested_links_both_before_fix_and_before_undo() {
    use std::os::unix::fs::symlink;
    let dir = sync_fixture();
    let root = dir.path();
    let external = tempfile::tempdir().unwrap();
    let link = root.join("mods/linked");
    symlink(external.path(), &link).unwrap();
    assert!(apply_sync_checked(
        root,
        vec![add(root, "linked/external.jar")],
        &HashMap::new(),
        || Ok(())
    )
    .is_err());
    assert!(!external.path().join("external.jar").exists());
    fs::remove_file(link).unwrap();
    apply_sync_checked(root, sync_group(root), &expected(root), || Ok(())).unwrap();
    let token = last_sync(root).unwrap();
    let parent = root.join("mods/Клиент/Моды");
    fs::rename(&parent, root.join("saved")).unwrap();
    symlink(external.path(), &parent).unwrap();
    assert!(undo_sync(root, &token).is_err());
    assert_eq!(fs::read_dir(external.path()).unwrap().count(), 0);
    fs::remove_file(parent.clone()).unwrap();
    fs::rename(root.join("saved"), parent).unwrap();
    after_sync(root);
    undo_sync(root, &token).unwrap();
    before_sync(root);
}
