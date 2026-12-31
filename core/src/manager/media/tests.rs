use super::*;
use std::sync::Arc;
fn fixture() -> (tempfile::TempDir, Arc<Manager>, String, PathBuf) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let id = m.library(None).unwrap().active;
    let path = root(&data, &id, 0).unwrap();
    fs::create_dir(&path).unwrap();
    (temp, m, id, path)
}
fn png() -> &'static [u8] {
    include_bytes!("../../../../docs/Dev13-Slim-64x64.png")
}

#[test]
fn direct_download_preserves_source_and_never_replaces_existing_file() {
    let (t, m, _, dir) = fixture();
    let downloads = t.path().join("Загрузки");
    fs::create_dir(&downloads).unwrap();
    let name = "Мой снимок.PNG";
    fs::write(downloads.join(name), b"already here").unwrap();
    let v = shots::download_to(&m.data, &downloads, name, png()).unwrap();
    assert_eq!(v, json!({"name":"Мой снимок (1).png"}));
    assert_eq!(fs::read(downloads.join(name)).unwrap(), b"already here");
    assert_eq!(
        fs::read(downloads.join("Мой снимок (1).png")).unwrap(),
        png()
    );
    assert!(shots::download_to(&m.data, &downloads, "плохой.png", b"bad").is_err());
    assert!(shots::download_to(&m.data, &downloads, "../x.png", png()).is_err());
    assert!(shots::download_to(&m.data, &dir, "x.png", png()).is_err());
    assert!(serde_json::from_value::<Op>(
        json!({"kind":"download","slot":0,"id":"x","path":"/tmp/test","image":{"name":"x.png","batch":"","token":"x"}})
    ).is_err());
}

#[cfg(unix)]
#[test]
fn direct_download_rejects_directory_or_filename_redirection() {
    use std::os::unix::fs::symlink;
    let (t, m, _, dir) = fixture();
    let link = t.path().join("link");
    symlink(&dir, &link).unwrap();
    assert!(shots::download_to(&m.data, &link, "x.png", png()).is_err());
    symlink(dir.join("x.png"), t.path().join("x.png")).unwrap();
    assert!(shots::download_to(&m.data, t.path(), "x.png", png()).is_err());
    assert!(!dir.join("x.png").exists());
}
fn images(m: &Manager, id: &str, removed: bool) -> Vec<Image> {
    m.media(Op::List {
        id: id.into(),
        slot: 0,
        removed,
        page: 0,
    })
    .unwrap()["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|e| serde_json::from_value(e["image"].clone()).unwrap())
        .collect()
}
fn request(m: &Manager, op: Op) -> String {
    m.media(op).unwrap()["token"].as_str().unwrap().to_string()
}
fn confirm(m: &Manager, token: String, name: &str) -> Result<Value> {
    m.media(Op::Confirm {
        token,
        name: name.into(),
    })
}
fn plan(m: &Manager, id: &str, action: Action, images: Vec<Image>) -> String {
    request(
        m,
        Op::PlanImages {
            id: id.into(),
            slot: 0,
            action,
            images,
        },
    )
}
fn trash(m: &Manager, id: &str) {
    m.library(Some(profiles::Op::Delete { id: id.into() }))
        .unwrap();
}
fn purge(m: &Manager, id: &str, backups: bool) -> String {
    request(
        m,
        Op::PlanBuild {
            id: id.into(),
            backups,
        },
    )
}
#[test]
fn gallery_bounded_preview_identity_and_content() {
    let (_t, m, id, path) = fixture();
    fs::write(path.join("Игра 01.PNG"), png()).unwrap();
    fs::write(path.join("не картинка.jpg"), b"x").unwrap();
    let mut list = images(&m, &id, false);
    assert_eq!(list.len(), 1);
    let mut image = list.remove(0);
    let preview = m
        .media(Op::Preview {
            id: id.clone(),
            slot: 0,
            image: image.clone(),
            edge: None,
            large: true,
        })
        .unwrap();
    assert_eq!(preview["width"], 64);
    assert_eq!(preview["height"], 64);
    assert!(preview["png"].as_str().unwrap().starts_with("iVBOR"));
    fs::write(path.join(&image.name), b"invalid").unwrap();
    assert!(m
        .media(Op::Preview {
            id: id.clone(),
            slot: 0,
            image: image.clone(),
            edge: None,
            large: false
        })
        .is_err());
    image.name = "../test.png".into();
    assert!(m
        .media(Op::Preview {
            id: id.clone(),
            slot: 0,
            image,
            edge: None,
            large: false
        })
        .is_err());
    let image = images(&m, &id, false).remove(0);
    assert!(m
        .media(Op::Preview {
            id,
            slot: 0,
            image,
            edge: None,
            large: false
        })
        .is_err());
    for name in ["..\\src.png", ":bad.png", "nul.png", "../x.png", "x.jar"] {
        assert!(shots::read(
            &path,
            &Image {
                name: name.into(),
                batch: "".into(),
                token: "".into()
            }
        )
        .is_err());
    }
}

#[test]
fn group_trash_restore_conflicts_and_single_use() {
    let (_t, m, id, path) = fixture();
    for f in ["1.png", "2.png"] {
        fs::write(path.join(f), png()).unwrap();
    }
    let key = plan(&m, &id, Action::Trash, images(&m, &id, false));
    assert!(path.join("1.png").is_file());
    confirm(&m, key.clone(), "").unwrap();
    assert!(confirm(&m, key, "").is_err());
    assert_eq!(images(&m, &id, true).len(), 2);
    assert!(images(&m, &id, false).is_empty());
    let key = plan(&m, &id, Action::Restore, images(&m, &id, true));
    fs::write(path.join("1.png"), b"new").unwrap();
    assert!(confirm(&m, key, "").is_err());
    assert_eq!(fs::read(path.join("1.png")).unwrap(), b"new");
    assert_eq!(images(&m, &id, true).len(), 2);
    fs::remove_file(path.join("1.png")).unwrap();
    confirm(
        &m,
        plan(&m, &id, Action::Restore, images(&m, &id, true)),
        "",
    )
    .unwrap();
    assert_eq!(fs::read(path.join("2.png")).unwrap(), png());
    assert!(images(&m, &id, true).is_empty());
    let shown = images(&m, &id, false);
    assert!(m
        .media(Op::PlanImages {
            id: id.clone(),
            slot: 0,
            action: Action::Erase,
            images: shown.clone()
        })
        .is_err());
    confirm(&m, plan(&m, &id, Action::Trash, shown), "").unwrap();
    let key = plan(&m, &id, Action::Erase, images(&m, &id, true));
    confirm(&m, key, "").unwrap();
    assert!(images(&m, &id, true).is_empty());
}
#[test]
fn protects_modified_files_and_cancelled_requests() {
    let (_t, m, id, path) = fixture();
    fs::write(path.join("snap.png"), png()).unwrap();
    let key = plan(&m, &id, Action::Trash, images(&m, &id, false));
    m.media(Op::Discard { token: key.clone() }).unwrap();
    assert!(confirm(&m, key, "").is_err());
    let key = plan(&m, &id, Action::Trash, images(&m, &id, false));
    fs::write(path.join("snap.png"), b"changed").unwrap();
    assert!(confirm(&m, key, "").is_err());
    assert_eq!(fs::read(path.join("snap.png")).unwrap(), b"changed");
    assert!(serde_json::from_value::<Op>(
        json!({"kind":"list","slot":0,"id":id,"page":0,"removed":false,"path":"ignored"})
    )
    .is_err());
}

#[test]
fn deleted_photos_keep_whole_batches_and_deletion_dates() {
    let (_t, m, id, path) = fixture();
    for batch in 0..2 {
        for n in 0..15 {
            fs::write(path.join(format!("{batch}-{n}.png")), png()).unwrap();
        }
        let token = plan(&m, &id, Action::Trash, images(&m, &id, false));
        confirm(&m, token, "").unwrap();
    }
    let mut groups = std::collections::BTreeSet::new();
    for page in 0..2 {
        let view = m
            .media(Op::List {
                id: id.clone(),
                slot: 0,
                removed: true,
                page,
            })
            .unwrap();
        assert_eq!(view["total"], 30);
        assert_eq!(view["pages"], 2);
        let entries = view["items"].as_array().unwrap();
        assert_eq!(entries.len(), 15);
        assert!(groups.insert(entries[0]["image"]["batch"].as_str().unwrap().to_string()));
        assert!(entries[0]["deletedAt"].as_u64().unwrap() > 0);
        for row in entries {
            assert_eq!(row["image"]["batch"], entries[0]["image"]["batch"]);
            assert_eq!(row["deletedAt"], entries[0]["deletedAt"]);
        }
    }
}

#[test]
fn pagination_and_secondary_slots() {
    let (_t, m, id, path) = fixture();
    for i in 0..25 {
        fs::write(path.join(format!("{i}.png")), png()).unwrap();
    }
    let dir = m
        .data
        .join("game-runs")
        .join(&id)
        .join("slot-3/screenshots");
    fs::create_dir_all(&dir).unwrap();
    fs::write(dir.join("slot.png"), png()).unwrap();
    assert_eq!(images(&m, &id, false).len(), 24);
    let view = m
        .media(Op::List {
            id: id.clone(),
            slot: 0,
            page: 1,
            removed: false,
        })
        .unwrap();
    assert_eq!(view["total"], 25);
    assert_eq!(view["slots"], json!([0, 3]));
    assert_eq!(view["items"].as_array().unwrap().len(), 1);
    let view = m
        .media(Op::List {
            id,
            slot: 3,
            page: 0,
            removed: false,
        })
        .unwrap();
    assert_eq!(view["items"][0]["image"]["name"], "slot.png");
}

#[test]
fn purge_uses_exact_trashed_profile_and_discards_stale_preview() {
    let (_t, m, id, _path) = fixture();
    let trash_path = m.data.join("deleted-instances").join(&id);
    let build = profiles::get(&m.data, &id).unwrap();
    assert!(m
        .media(Op::PlanBuild {
            id: id.clone(),
            backups: false
        })
        .is_err());
    trash(&m, &id);
    let key = purge(&m, &id, false);
    assert!(confirm(&m, key, "wrong").is_err());
    assert!(trash_path.exists());
    let key = purge(&m, &id, false);
    fs::write(trash_path.join("another"), b"changed").unwrap();
    assert!(confirm(&m, key, &build.name).is_err());
    assert!(trash_path.exists());
    let key = purge(&m, &id, false);
    m.library(Some(profiles::Op::Restore { id: id.clone() }))
        .unwrap();
    trash(&m, &id);
    assert!(confirm(&m, key, &build.name).is_err());
    let dir = m.data.join("game-runs").join(&id).join("slot-2");
    fs::create_dir_all(&dir).unwrap();
    fs::write(dir.join("options.txt"), b"slot").unwrap();
    confirm(&m, purge(&m, &id, false), &build.name).unwrap();
    assert!(!dir.exists() && !trash_path.exists());
    let lib = m.library(None).unwrap();
    assert!(lib.deleted.is_empty() && lib.profiles.is_empty());
    assert!(m.library(Some(profiles::Op::Restore { id })).is_err());
}

#[test]
fn only_owned_recovery_archives_are_eligible_and_require_opt_in() {
    for backups in [false, true] {
        let (_t, m, id, _) = fixture();
        let name = profiles::get(&m.data, &id).unwrap().name;
        let rec = m.data.join("recovery").join(&id);
        fs::create_dir_all(&rec).unwrap();
        let sid = uuid::Uuid::new_v4().simple().to_string();
        let file = rec.join(format!("{sid}.zip"));
        fs::write(&file, b"snapshot").unwrap();
        fs::write(rec.join("unknown.zip"), b"external").unwrap();
        let db = profiles::open(&m.data).unwrap();
        db.execute_batch("CREATE TABLE bh4_world_backups (id TEXT PRIMARY KEY,pid TEXT)")
            .unwrap();
        db.execute("INSERT INTO bh4_world_backups VALUES(?1,?2)", [&sid, &id])
            .unwrap();
        trash(&m, &id);
        confirm(&m, purge(&m, &id, backups), &name).unwrap();
        assert_eq!(file.exists(), !backups);
        assert!(rec.join("unknown.zip").exists());
    }
}
#[cfg(unix)]
#[test]
fn links_in_screenshots_and_trashed_builds_are_never_followed() {
    let (t, m, id, path) = fixture();
    let outside = t.path().join("untouched.png");
    fs::write(&outside, png()).unwrap();
    std::os::unix::fs::symlink(&outside, path.join("sym.png")).unwrap();
    fs::hard_link(&outside, path.join("link.png")).unwrap();
    assert!(images(&m, &id, false).is_empty());
    trash(&m, &id);
    assert!(m.media(Op::PlanBuild { id, backups: true }).is_err());
    assert_eq!(fs::read(outside).unwrap(), png());
}
