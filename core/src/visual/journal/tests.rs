use super::*;
use Kind::{Resource, Shader};

const FIRST: &str = "Север 🌊.zip";
const SECOND: &str = "雲 ZIP.zip";
const DISABLED: &str = "雲 ZIP.zip.disabled";
const EXTRA: &str = "Шейдер.zip";

fn preview(root: &Path) -> PathBuf {
    root.join(".bh/visual-preview")
        .join("a".repeat(32))
        .join("new.bin")
}

fn sha(bytes: &[u8]) -> String {
    hex::encode(Sha512::digest(bytes))
}

fn fixture() -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let file = preview(root);
    fs::create_dir_all(file.parent().unwrap()).unwrap();
    fs::write(file, b"new").unwrap();
    for kind in [Resource, Shader] {
        let live = root.join(kind.dir());
        fs::create_dir(&live).unwrap();
        fs::write(live.join(FIRST), b"first").unwrap();
        fs::write(live.join(SECOND), b"second").unwrap();
    }
    dir
}

fn add(root: &Path, file: &str) -> Action {
    Action::Add {
        source: preview(root),
        file: file.into(),
        sha512: sha(b"new"),
    }
}

fn change(from: &str, to: Option<&str>, body: &[u8]) -> Action {
    Action::Change {
        from: from.into(),
        to: to.map(str::to_owned),
        sha512: sha(body),
    }
}

fn batch(root: &Path) -> Vec<Action> {
    vec![
        change(FIRST, None, b"first"),
        add(root, FIRST),
        change(SECOND, Some(DISABLED), b"second"),
        add(root, EXTRA),
    ]
}

fn original(root: &Path, kind: Kind) {
    let live = root.join(kind.dir());
    assert_eq!(fs::read(live.join(FIRST)).unwrap(), b"first");
    assert_eq!(fs::read(live.join(SECOND)).unwrap(), b"second");
    assert_eq!(fs::read_dir(live).unwrap().count(), 2);
    assert!(!can_undo(root, kind));
}

#[test]
fn same_name_replacement_disable_enable_and_undo_without_original_preview() {
    let dir = fixture();
    let root = dir.path();
    let live = root.join(Resource.dir());
    apply(root, Resource, batch(root)).unwrap();
    assert_eq!(fs::read(live.join(FIRST)).unwrap(), b"new");
    assert_eq!(fs::read(live.join(DISABLED)).unwrap(), b"second");
    assert!(!live.join(SECOND).exists());
    apply(
        root,
        Resource,
        vec![change(DISABLED, Some(SECOND), b"second")],
    )
    .unwrap();
    assert!(live.join(SECOND).exists());
    fs::remove_file(preview(root)).unwrap();
    undo(root, Resource).unwrap();
    assert!(live.join(DISABLED).exists());
    undo(root, Resource).unwrap();
    original(root, Resource);
    original(root, Shader);
    assert!(undo(root, Resource).is_err());
}

#[test]
fn crash_at_every_boundary_in_both_directions() {
    for reverse in [false, true] {
        for moved in 0..=4 {
            let dir = fixture();
            let root = dir.path();
            let store = Store::new(root, Shader);
            let work = if reverse {
                apply(root, Shader, batch(root)).unwrap();
                store.load().unwrap().history.pop().unwrap()
            } else {
                prepare(&store, batch(root)).unwrap()
            };
            let book = Book {
                kind: Shader,
                history: vec![],
                pending: Some(work),
            };
            store.save(&book).unwrap();
            let tx = book.pending.unwrap();
            for j in 0..moved {
                let (from, to) = tx.paths(&store, if reverse { 3 - j } else { j }, reverse);
                move_new(&from, &to).unwrap();
            }
            recover(root, Shader).unwrap();
            recover(root, Shader).unwrap();
            original(root, Shader);
        }
    }
}

#[test]
fn external_edits_and_conflicts_block_whole_undo() {
    let dir = fixture();
    let root = dir.path();
    let live = root.join(Shader.dir());
    apply(root, Shader, batch(root)).unwrap();
    fs::write(live.join(FIRST), b"player changed this").unwrap();
    assert!(undo(root, Shader).is_err());
    assert_eq!(fs::read(live.join(FIRST)).unwrap(), b"player changed this");
    assert!(live.join(DISABLED).exists() && live.join(EXTRA).exists());
    fs::write(live.join(FIRST), b"new").unwrap();
    fs::write(live.join(SECOND), b"foreign").unwrap();
    assert!(undo(root, Shader).is_err());
    assert_eq!(fs::read(live.join(SECOND)).unwrap(), b"foreign");
    assert!(live.join(DISABLED).exists() && live.join(EXTRA).exists());
    fs::remove_file(live.join(SECOND)).unwrap();
    let store = Store::new(root, Shader);
    let slot = store.load().unwrap().history[0].paths(&store, 0, true).0;
    fs::write(&slot, b"edited trash").unwrap();
    assert!(undo(root, Shader).is_err());
    assert!(live.join(DISABLED).exists() && live.join(EXTRA).exists());
    assert!(can_undo(root, Shader));
    fs::write(slot, b"first").unwrap();
    undo(root, Shader).unwrap();
    original(root, Shader);
}

#[test]
fn recovery_waits_for_conflicting_player_file_to_be_moved() {
    let dir = fixture();
    let root = dir.path();
    let store = Store::new(root, Resource);
    let tx = prepare(&store, vec![change(FIRST, None, b"first")]).unwrap();
    let book = Book {
        kind: Resource,
        history: vec![],
        pending: Some(tx),
    };
    store.save(&book).unwrap();
    book.pending.unwrap().forward(&store).unwrap();
    let path = store.live.join(FIRST);
    fs::write(&path, b"external").unwrap();
    assert!(recover(root, Resource).is_err());
    assert_eq!(fs::read(&path).unwrap(), b"external");
    fs::remove_file(path).unwrap();
    recover(root, Resource).unwrap();
    original(root, Resource);
}

#[test]
fn reject_tampered_paths_hashes_and_duplicate_names_before_mutating() {
    let dir = fixture();
    let root = dir.path();
    for actions in [
        vec![change(FIRST, None, b"stale")],
        vec![change(FIRST, Some(EXTRA), b"first")],
        vec![change(FIRST, None, b"first"), add(root, SECOND)],
        vec![change(FIRST, None, b"first"), change(FIRST, None, b"first")],
        vec![add(root, "сЕВЕР 🌊.zip")],
        vec![add(root, "Café.zip"), add(root, "Cafe\u{301}.ZIP")],
        vec![add(root, "Zip.zip"), add(root, "ZIP.ZIP")],
        vec![Action::Add {
            source: root.join("shaderpacks").join(FIRST),
            file: EXTRA.into(),
            sha512: sha(b"first"),
        }],
        vec![Action::Add {
            source: preview(root).join("../new.bin"),
            file: EXTRA.into(),
            sha512: sha(b"new"),
        }],
    ] {
        assert!(apply(root, Resource, actions).is_err());
        original(root, Resource);
    }
    fs::write(preview(root), b"edited preview").unwrap();
    assert!(apply(root, Resource, batch(root)).is_err());
    original(root, Resource);
}

#[test]
fn only_zip_leaf_names_and_no_unpacked_directories() {
    for bad in [
        ".zip",
        "..zip",
        "x.zip.",
        "x.zip ",
        "x.zip.disabled.disabled",
        "../x.zip",
        r"dir\x.zip",
        "x.jar",
        "x.zip:alt",
        "CLOCK$.zip",
        "CONIN$.zip",
        "NUL.zip",
        "LPT².zip",
        "COM1 .zip",
        "MODS~1.zip",
        "dir/x.zip",
        "x\u{202e}.zip",
    ] {
        assert!(!valid(bad), "{bad}");
    }
    assert!(valid("Красота ＋ [a].ZIP.DISABLED"));
    let dir = fixture();
    let root = dir.path();
    let unpacked = root.join(Shader.dir()).join(EXTRA);
    fs::create_dir(&unpacked).unwrap();
    fs::write(unpacked.join("private"), b"preserve").unwrap();
    assert!(apply(root, Shader, vec![change(EXTRA, None, b"")]).is_err());
    assert!(apply(root, Shader, vec![add(root, EXTRA)]).is_err());
    assert_eq!(fs::read(unpacked.join("private")).unwrap(), b"preserve");
}

#[test]
fn reject_malformed_or_cross_kind_book_without_touching_live_files() {
    let dir = fixture();
    let root = dir.path();
    let store = Store::new(root, Resource);
    let mut tx = prepare(&store, batch(root)).unwrap();
    tx.steps[0].from = Some("../bad.zip".into());
    let mut book = Book {
        kind: Resource,
        history: vec![],
        pending: Some(tx),
    };
    store.save(&book).unwrap();
    assert!(recover(root, Resource).is_err());
    original(root, Resource);
    book.pending.as_mut().unwrap().steps[0].from = Some(FIRST.into());
    book.kind = Shader;
    store.save(&book).unwrap();
    assert!(recover(root, Resource).is_err());
    original(root, Resource);
    original(root, Shader);
}

#[test]
fn histories_are_independent_bounded_and_preserve_unmanaged_files() {
    let dir = fixture();
    let root = dir.path();
    let store = Store::new(root, Resource);
    apply(root, Shader, batch(root)).unwrap();
    apply(root, Resource, vec![change(FIRST, None, b"first")]).unwrap();
    let slot = store.load().unwrap().history[0].paths(&store, 0, true).0;
    let user = slot.with_file_name("user.txt");
    fs::write(&user, b"never remove").unwrap();
    for i in 0..LIMIT {
        apply(root, Resource, vec![add(root, &format!("Pack {i}.zip"))]).unwrap();
    }
    assert_eq!(fs::read(&user).unwrap(), b"never remove");
    assert!(!slot.exists());
    assert_eq!(store.load().unwrap().history.len(), LIMIT);
    for _ in 0..LIMIT {
        undo(root, Resource).unwrap();
    }
    assert!(!can_undo(root, Resource));
    assert!(can_undo(root, Shader));
    undo(root, Shader).unwrap();
    original(root, Shader);
}

#[cfg(unix)]
#[test]
fn reject_symlinked_paths_and_hardlinks() {
    use std::os::unix::fs::symlink;
    let dir = fixture();
    let root = dir.path();
    let outside = tempfile::tempdir().unwrap();
    let store = Store::new(root, Resource);
    fs::create_dir(store.vault.parent().unwrap()).unwrap();
    symlink(outside.path(), &store.vault).unwrap();
    assert!(apply(root, Resource, batch(root)).is_err());
    assert_eq!(fs::read_dir(outside.path()).unwrap().count(), 0);
    fs::remove_file(&store.vault).unwrap();
    let fake = store.live.join(EXTRA);
    symlink(preview(root), &fake).unwrap();
    assert!(apply(root, Resource, vec![change(EXTRA, None, b"new")]).is_err());
    fs::remove_file(&fake).unwrap();
    fs::hard_link(preview(root), &fake).unwrap();
    assert!(apply(root, Resource, vec![change(EXTRA, None, b"new")]).is_err());
    assert!(apply(root, Resource, batch(root)).is_err());
    fs::remove_file(&fake).unwrap();
    original(root, Resource);
}

#[test]
fn same_content_under_an_alias_cannot_hide_a_pending_restoration() {
    let dir = fixture();
    let root = dir.path();
    let store = Store::new(root, Resource);
    let work = prepare(&store, vec![change(FIRST, None, b"first")]).unwrap();
    let book = Book {
        kind: Resource,
        history: vec![],
        pending: Some(work),
    };
    store.save(&book).unwrap();
    book.pending.unwrap().forward(&store).unwrap();
    let alias = store.live.join("север 🌊.ZIP");
    fs::write(&alias, b"first").unwrap();
    assert!(recover(root, Resource).is_err());
    assert!(store.load().unwrap().pending.is_some());
    fs::remove_file(alias).unwrap();
    recover(root, Resource).unwrap();
    original(root, Resource);
}
