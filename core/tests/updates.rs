//! Public update commands in disposable Development trees. Only the opted-in
//! integration test contacts Modrinth. None of these tests execute a JAR.
use bh_core::{manager::Manager, mods::Op, profiles, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha512};
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

fn create(m: &Manager, loader: &str) -> String {
    m.library(Some(profiles::Op::Create {
        optimize: true,
        name: format!("Обновления · {loader}"),
        version: "1.20.1".into(),
        loader: loader.into(),
        loader_version: None,
    }))
    .unwrap()
    .active
}

fn call(m: &Manager, id: &str, request: Value) -> Result<Value> {
    m.mods(id, serde_json::from_value(request).unwrap())
}

fn updates(m: &Manager, id: &str) -> Value {
    call(m, id, json!({"action":"updates","beta":false})).unwrap()
}

fn request(scan: &Value, files: &[&str]) -> Value {
    json!({"action":"planUpdates","token":scan["token"],"files":files})
}

fn confirm(plan: &Value) -> Value {
    assert_eq!(plan["blocked"], false, "{plan}");
    assert!(plan["token"].as_str().is_some_and(|s| !s.is_empty()));
    json!({"action":"confirm","token":plan["token"]})
}

fn snapshot(dir: &Path) -> BTreeMap<String, String> {
    fs::read_dir(dir)
        .unwrap()
        .map(|entry| {
            let entry = entry.unwrap();
            let name = entry.file_name().into_string().unwrap();
            let sha = hex::encode(Sha512::digest(fs::read(entry.path()).unwrap()));
            (name, sha)
        })
        .collect()
}

#[test]
fn ipc_rejects_external_targets_invalid_tokens_and_vanilla() {
    let temp = tempfile::tempdir().unwrap();
    let m = Manager::open(temp.path().join("BlockHarbor-Dev4")).unwrap();
    let id = create(&m, "fabric");
    let vanilla = create(&m, "vanilla");
    for args in [
        json!({"action":"updates","beta":false,"path":"external"}),
        json!({"action":"updates","beta":"false"}),
        json!({"action":"planUpdates","files":["a.jar"]}),
        json!({"action":"planUpdates","token":"x","files":["a.jar"],"url":"https://example.invalid"}),
        json!({"action":"rollback","token":"x","files":[]}),
        json!({"action":"rollback"}),
    ] {
        assert!(serde_json::from_value::<Op>(args).is_err());
    }
    for args in [
        json!({"action":"updates","beta":true}),
        json!({"action":"planUpdates","token":"","files":[]}),
        json!({"action":"rollback","token":"invalid"}),
    ] {
        assert!(call(&m, &vanilla, args.clone()).is_err());
        assert!(call(&m, "../", args).is_err());
    }
    let empty = updates(&m, &id);
    assert_eq!(empty["token"], "");
    assert_eq!(empty["items"], json!([]));
    assert_eq!(empty["skipped"], json!([]));
    assert_eq!(empty["checked"], 0);
    assert_eq!(empty["disabled"], 0);
    assert_eq!(empty["current"], 0);
    assert!(call(&m, &id, request(&empty, &["a.jar"])).is_err());
    assert!(call(&m, &id, json!({"action":"confirm","token":""})).is_err());
    for args in [
        json!({"action":"planUpdates","token":"invalid","files":[]}),
        json!({"action":"planUpdates","token":"invalid","files":["../outside.jar"]}),
        json!({"action":"rollback","token":""}),
    ] {
        assert!(call(&m, &id, args).is_err());
    }
    assert!(!m.progress().running);
}

#[test]
fn offline_disabled_and_broken_files_do_not_become_update_targets() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = create(&m, "fabric");
    let other = create(&m, "fabric");
    let dir = data.join("instances").join(&id).join("mods");
    fs::write(dir.join("Старый.jar.disabled"), b"disabled").unwrap();
    fs::write(dir.join("keep.txt"), b"other").unwrap();
    let off = updates(&m, &id);
    assert_eq!(off["checked"], 0);
    assert_eq!(off["disabled"], 1);
    assert_eq!(off["items"], json!([]));
    fs::write(dir.join("Испорчен.jar"), b"not a zip").unwrap();
    let original = snapshot(&dir);
    let scan = updates(&m, &id);
    assert_eq!(scan["disabled"], 1);
    assert_eq!(scan["checked"], 1);
    assert_eq!(scan["current"], 0);
    assert_eq!(scan["items"], json!([]));
    let skipped = scan["skipped"].as_array().unwrap();
    assert_eq!(skipped.len(), 1);
    assert_eq!(skipped[0]["file"], "Испорчен.jar");
    for key in ["reason", "code"] {
        assert!(skipped[0][key].as_str().is_some_and(|s| !s.is_empty()));
    }
    assert_eq!(updates(&m, &other)["checked"], 0);
    assert_eq!(snapshot(&dir), original);
    drop(m);
    let m = Manager::open(data).unwrap();
    let list = call(&m, &id, json!({"action":"list"})).unwrap();
    assert_eq!(list["canUndo"], false);
    assert!(list["rollback"].is_null());
    assert_eq!(snapshot(&dir), original);
}

#[test]
fn rollback_cannot_replace_ordinary_undo_or_reuse_an_edit_token() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = create(&m, "fabric");
    let dir = data.join("instances").join(&id).join("mods");
    fs::write(dir.join("old.jar.disabled"), b"keep original bytes").unwrap();
    let original = snapshot(&dir);
    let remove = call(
        &m,
        &id,
        json!({"action":"edit","mode":"remove","files":["old.jar.disabled"]}),
    )
    .unwrap();
    let result = call(&m, &id, confirm(&remove)).unwrap();
    assert_eq!(result["canUndo"], true);
    assert!(result["rollback"].is_null());
    assert!(call(
        &m,
        &id,
        json!({"action":"rollback","token":remove["token"]})
    )
    .is_err());
    assert!(snapshot(&dir).is_empty());
    call(&m, &id, json!({"action":"undo"})).unwrap();
    assert_eq!(snapshot(&dir), original);
}

// Both pinned Forge releases have no required dependencies. Install them
// through the catalog, then transfer just their bytes to a new database to
// exercise hash identification independently of cached catalog provenance.
const FIXTURES: [(&str, &str, &str); 2] = [
    ("EsAfCjCV", "lH9KEmGA", "Яблоко 1.jar"),
    ("uXXizFIs", "ULSumfl4", "Память.jar"),
];

fn seed(dir: &Path) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = create(&m, "forge");
    let source = data.join("instances").join(&id).join("mods");
    for (project, version, name) in FIXTURES {
        let plan = call(
            &m,
            &id,
            json!({"action":"plan","project":project,"version":version}),
        )
        .unwrap();
        let items = call(&m, &id, confirm(&plan)).unwrap();
        let row = items["items"]
            .as_array()
            .unwrap()
            .iter()
            .find(|row| row["project"] == project)
            .unwrap();
        fs::copy(source.join(row["file"].as_str().unwrap()), dir.join(name)).unwrap();
    }
}

#[test]
#[ignore = "live Modrinth API and CDN, two old Forge 1.20.1 mods"]
fn live_renamed_pair_atomic_update_reopen_and_rollback() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("Чистая база").join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let other = create(&m, "fabric");
    let id = create(&m, "forge");
    let dir = data.join("instances").join(&id).join("mods");
    seed(&dir);
    fs::write(dir.join("keep.txt"), b"unrelated").unwrap();
    fs::write(dir.join("off.jar.disabled"), b"disabled").unwrap();
    let original = snapshot(&dir);
    let files = FIXTURES.map(|(_, _, name)| name);
    let first = updates(&m, &id);
    assert_eq!(first["checked"], 2);
    assert_eq!(first["disabled"], 1);
    let items = first["items"].as_array().unwrap();
    assert_eq!(items.len(), 2, "{first}");
    for (project, _, name) in FIXTURES {
        let row = items.iter().find(|row| row["project"] == project).unwrap();
        assert_eq!(row["file"], name);
        assert_eq!(row["kind"], "release");
        assert_ne!(row["from"], row["to"]);
        assert!(row["size"].as_u64().unwrap() > 0);
    }
    eprintln!("Forge 1.20.1 candidates: {}", first["items"]);
    assert_eq!(snapshot(&dir), original);
    assert!(call(
        &m,
        &id,
        json!({"action":"planUpdates","token":"","files":files})
    )
    .is_err());
    for invalid in [
        vec![],
        vec!["../outside.jar"],
        vec!["off.jar.disabled"],
        vec![files[0], files[0]],
    ] {
        assert!(call(&m, &id, request(&first, &invalid)).is_err());
    }
    assert!(call(&m, &other, request(&first, &files)).is_err());
    let replaced = updates(&m, &id);
    let scan = updates(&m, &id);
    assert!(call(&m, &id, request(&replaced, &files)).is_err());
    let subset = call(&m, &id, request(&scan, &files[..1])).unwrap();
    assert_eq!(subset["updates"].as_array().unwrap().len(), 1);
    let discarded = confirm(&subset);
    call(&m, &id, json!({"action":"discard","token":subset["token"]})).unwrap();
    assert!(call(&m, &id, discarded).is_err());
    assert_eq!(snapshot(&dir), original);

    // Cancel preparation before any confirmation. The same check may be
    // reused after a discarded preview, but never after a refresh.
    let cancel = request(&scan, &files);
    std::thread::scope(|scope| {
        let task = scope.spawn(|| call(&m, &id, cancel));
        while !task.is_finished() {
            if m.progress().running {
                m.cancel();
                break;
            }
            std::thread::yield_now();
        }
        let error = task.join().unwrap().unwrap_err();
        assert!(error.contains("отмен"), "{error}");
    });
    assert!(!m.progress().running);
    assert_eq!(snapshot(&dir), original);
    let stale_scan = updates(&m, &id);
    let moved = dir.join("Переименован.jar");
    fs::rename(dir.join(files[0]), &moved).unwrap();
    assert!(call(&m, &id, request(&stale_scan, &files)).is_err());
    fs::rename(moved, dir.join(files[0])).unwrap();
    let scan = updates(&m, &id);
    let stale = call(&m, &id, request(&scan, &files)).unwrap();
    let path = dir.join(files[0]);
    let saved = fs::read(&path).unwrap();
    fs::write(&path, b"external edit").unwrap();
    let edited = snapshot(&dir);
    assert!(call(&m, &id, confirm(&stale)).is_err());
    assert_eq!(snapshot(&dir), edited);
    fs::write(path, saved).unwrap();

    let scan = updates(&m, &id);
    let plan = call(&m, &id, request(&scan, &files)).unwrap();
    let replacements = plan["updates"].as_array().unwrap();
    assert_eq!(replacements.len(), 2);
    for change in replacements {
        assert!(files.contains(&change["from"].as_str().unwrap()));
        assert_ne!(change["before"], change["after"]);
    }
    assert_eq!(snapshot(&dir), original);
    let approve = confirm(&plan);
    assert!(call(&m, &other, approve.clone()).is_err());
    let result = call(&m, &id, approve.clone()).unwrap();
    let rollback = &result["rollback"];
    assert_eq!(rollback["updates"], plan["updates"]);
    assert_eq!(rollback["added"], json!([]));
    assert_eq!(rollback["enabled"], json!([]));
    let token = rollback["token"].as_str().unwrap();
    assert!(!token.is_empty());
    assert!(call(&m, &id, approve).is_err());
    assert!(call(&m, &id, request(&scan, &files)).is_err());
    let upgraded = snapshot(&dir);
    for change in replacements {
        let to = change["to"].as_str().unwrap();
        let from = change["from"].as_str().unwrap();
        assert_ne!(upgraded[to], original[from]);
    }
    assert_eq!(upgraded.len(), original.len());
    for name in ["keep.txt", "off.jar.disabled"] {
        assert_eq!(original[name], upgraded[name]);
    }
    let refreshed = updates(&m, &id);
    assert_eq!(refreshed["current"], 2, "{refreshed}");
    assert_eq!(refreshed["items"], json!([]));
    drop(m);

    let m = Manager::open(data).unwrap();
    let undo = json!({"action":"rollback","token":token});
    let list = call(&m, &id, json!({"action":"list"})).unwrap();
    assert_eq!(list["rollback"], *rollback);
    assert!(call(&m, &id, json!({"action":"undo"})).is_err());
    assert!(call(&m, &other, undo.clone()).is_err());
    assert!(call(&m, &id, json!({"action":"rollback","token":"wrong"})).is_err());
    assert_eq!(snapshot(&dir), upgraded);
    let path = dir.join(replacements[1]["to"].as_str().unwrap());
    let saved = fs::read(&path).unwrap();
    fs::write(&path, b"keep user edit").unwrap();
    let edited = snapshot(&dir);
    assert!(call(&m, &id, undo.clone()).is_err());
    assert_eq!(snapshot(&dir), edited);
    fs::write(path, saved).unwrap();
    let restored = call(&m, &id, undo.clone()).unwrap();
    assert!(restored["rollback"].is_null());
    assert_eq!(restored["canUndo"], false);
    assert!(call(&m, &id, undo).is_err());
    assert_eq!(snapshot(&dir), original);
}
