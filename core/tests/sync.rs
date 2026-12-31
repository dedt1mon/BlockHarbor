//! Public commands as invoked by the desktop UI, using two disposable profiles.
use bh_core::{manager::Manager, mods::Op, profiles, Result};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::fs;
use std::io::Write;
use std::path::Path;

fn profile(m: &Manager, name: &str, loader: &str) -> String {
    m.library(Some(profiles::Op::Create {
        optimize: true,
        name: name.into(),
        version: "1.20.1".into(),
        loader: loader.into(),
        loader_version: None,
    }))
    .unwrap()
    .active
}
fn op(m: &Manager, id: &str, args: Value) -> Result<Value> {
    m.mods(id, serde_json::from_value(args).unwrap())
}
fn jar(path: &Path, id: &str, version: &str, side: &str) {
    let mut zip = zip::ZipWriter::new(fs::File::create(path).unwrap());
    zip.start_file("fabric.mod.json", zip::write::SimpleFileOptions::default())
        .unwrap();
    let json = json!({"schemaVersion":1,"id":id,"version":version,"environment":side});
    zip.write_all(json.to_string().as_bytes()).unwrap();
    zip.finish().unwrap();
}
fn snapshot(path: &Path) -> BTreeMap<String, Vec<u8>> {
    let mut items = BTreeMap::new();
    for f in fs::read_dir(path).unwrap() {
        let f = f.unwrap();
        let name = f.file_name().to_str().unwrap().to_string();
        if f.path().is_dir() {
            for (file, bytes) in snapshot(&f.path()) {
                items.insert(format!("{name}/{file}"), bytes);
            }
        } else {
            items.insert(name, fs::read(f.path()).unwrap());
        }
    }
    items
}
fn build(m: &Manager, id: &str) -> Value {
    op(m, id, json!({"action":"syncBuild"})).unwrap()["manifest"].clone()
}
fn load(m: &Manager, id: &str, list: &Value) -> Value {
    op(
        m,
        id,
        json!({"action":"syncLoad","kind":"text","value":list.to_string()}),
    )
    .unwrap()
}
fn fix(m: &Manager, id: &str, preview: &Value) -> Result<Value> {
    op(
        m,
        id,
        json!({"action":"syncFix","token":preview["token"],"large":false}),
    )
}
#[test]
fn sync_two_profiles_mixed_actions_converge_and_reverse_once_after_restart() {
    let t = tempfile::tempdir().unwrap();
    let data = t.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let a = profile(&m, "Хост", "fabric");
    let b = profile(&m, "Гость", "fabric");
    let mods = |id: &str| data.join("instances").join(id).join("mods");
    let host = mods(&a);
    let guest = mods(&b);
    fs::create_dir(guest.join("отдельно")).unwrap();
    jar(&host.join("required.jar"), "stone", "2.0", "*");
    jar(&host.join("server.jar"), "hosting", "1.0", "server");
    jar(&host.join("ui.jar"), "mapui", "1.0", "client");
    jar(&host.join("tool.jar"), "tools", "1.0", "*");
    fs::copy(host.join("tool.jar"), guest.join("инструмент.jar")).unwrap();
    fs::copy(
        host.join("required.jar"),
        guest.join("отдельно/камень.jar.disabled"),
    )
    .unwrap();
    jar(&guest.join("отдельно/камень.jar"), "stone", "1.0", "*");
    jar(&guest.join("добавка.jar"), "extra", "1.0", "*");
    jar(&guest.join("local.jar"), "personal", "1.0", "client");
    jar(&guest.join("prohibited.jar"), "cheat", "1.0", "client");
    fs::write(guest.join("readme.txt"), "не мод").unwrap();
    let original = snapshot(&guest);
    let before_host = snapshot(&host);
    let mut list = build(&m, &a);
    assert!(!list.to_string().contains(t.path().to_str().unwrap()));
    list["forbidden"] = json!([{"modId":"cheat"}]);
    let view = load(&m, &b, &list);
    assert_eq!(view["plan"]["canFix"], true, "{view}");
    assert_eq!(view["plan"]["downloadBytes"], 0);
    assert_eq!(snapshot(&guest), original);
    let after = fix(&m, &b, &view).unwrap();
    assert_eq!(after["plan"]["allowed"], true);
    assert_eq!(after["plan"]["canFix"], false);
    assert!(fix(&m, &b, &view).is_err());
    assert_eq!(
        fs::read(guest.join("отдельно/камень.jar")).unwrap(),
        before_host["required.jar"]
    );
    assert!(!guest.join("отдельно/камень.jar.disabled").exists());
    assert!(!guest.join("добавка.jar").exists());
    assert!(!guest.join("prohibited.jar").exists());
    assert!(guest.join("local.jar").exists());
    assert!(guest.join("инструмент.jar").exists());
    assert!(!guest.join("tool.jar").exists());
    let again = load(&m, &b, &list);
    assert_eq!(again["plan"]["allowed"], true);
    assert!(fix(&m, &b, &again).is_err());
    let undo = json!({"action":"syncUndo","token":after["undo"]});
    assert!(op(&m, &a, undo.clone()).is_err());
    assert!(op(&m, &b, json!({"action":"undo"})).is_err());
    drop(m);
    let reopened = Manager::open(data.clone()).unwrap();
    assert_eq!(
        op(&reopened, &b, json!({"action":"syncStatus"})).unwrap()["undo"],
        after["undo"]
    );
    op(&reopened, &b, undo.clone()).unwrap();
    assert!(op(&reopened, &b, undo).is_err());
    assert_eq!(snapshot(&host), before_host);
    assert_eq!(snapshot(&guest), original);
}

#[test]
fn missing_manual_source_and_incompatible_profile_never_quarantine_other_files() {
    let t = tempfile::tempdir().unwrap();
    let data = t.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let a = profile(&m, "Host", "fabric");
    let b = profile(&m, "Guest", "fabric");
    let c = profile(&m, "Forge", "forge");
    let mods = |id: &str| data.join("instances").join(id).join("mods");
    jar(&mods(&a).join("custom.jar"), "custom", "1.0", "*");
    jar(&mods(&b).join("extra.jar"), "extra", "1.0", "*");
    let old = snapshot(&mods(&b));
    let list = build(&m, &a);
    let manual = load(&m, &b, &list);
    assert_eq!(manual["plan"]["allowed"], false);
    assert_eq!(manual["plan"]["canFix"], false);
    assert!(fix(&m, &b, &manual).is_err());
    assert!(load(&m, &c, &list)["incompatible"].as_bool().unwrap());
    assert_eq!(snapshot(&mods(&b)), old);
    let mut large = list;
    let file = large["files"][0].clone();
    large["files"] = json!([]);
    for n in 0..3 {
        let mut f = file.clone();
        f["path"] = json!(format!("mods/test{n}.jar"));
        f["modId"] = json!(format!("test{n}"));
        f["size"] = json!(180 * 1024 * 1024);
        f["hashes"] = json!({"sha512":format!("{:0128x}",n+1)});
        f["sources"] = json!([{"type":"github","url":format!("https://github.com/example/test/releases/download/v1/test{n}.jar")}]);
        large["files"].as_array_mut().unwrap().push(f);
    }
    let view = load(&m, &b, &large);
    assert!(fix(&m, &b, &view).unwrap_err().contains("500"));
    assert_eq!(snapshot(&mods(&b)), old);
}

#[test]
fn quarantine_reuse_is_local_and_keeps_original_history() {
    let t = tempfile::tempdir().unwrap();
    let data = t.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let a = profile(&m, "A", "fabric");
    let b = profile(&m, "B", "fabric");
    let dir = data.join("instances").join(&b).join("mods");
    let empty = build(&m, &a);
    jar(&dir.join("one.jar"), "needed", "1.0", "*");
    let needed = build(&m, &b);
    let first = fix(&m, &b, &load(&m, &b, &empty)).unwrap();
    assert!(!dir.join("one.jar").exists());
    let restore = load(&m, &b, &needed);
    assert_eq!(restore["plan"]["items"][0]["action"], "restore");
    let second = fix(&m, &b, &restore).unwrap();
    assert!(dir.join("one.jar").exists());
    assert!(op(&m, &b, json!({"action":"syncUndo","token":first["undo"]})).is_err());
    let previous = op(&m, &b, json!({"action":"syncUndo","token":second["undo"]})).unwrap();
    assert!(!dir.join("one.jar").exists());
    op(
        &m,
        &b,
        json!({"action":"syncUndo","token":previous["undo"]}),
    )
    .unwrap();
    assert!(dir.join("one.jar").exists());
}

#[test]
fn changed_source_and_forged_target_cannot_reuse_a_preview() {
    let t = tempfile::tempdir().unwrap();
    let data = t.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let a = profile(&m, "A", "fabric");
    let b = profile(&m, "B", "fabric");
    let file = data.join("instances").join(&b).join("mods/edit.jar");
    jar(&file, "modone", "1.0", "*");
    let empty = build(&m, &a);
    let plan = load(&m, &b, &empty);
    jar(&file, "modtwo", "1.0", "*");
    let now = fs::read(&file).unwrap();
    assert!(fix(&m, &b, &plan).is_err());
    assert_eq!(now, fs::read(&file).unwrap());
    assert!(
        serde_json::from_value::<Op>(json!({"action":"syncFix","token":"fake","path":"x"}))
            .is_err()
    );
    let host = op(&m, &b, json!({"action":"syncBuild"})).unwrap();
    let mut forged = host["manifest"].clone();
    forged["files"][0]["modId"] = json!("another");
    assert!(op(
        &m,
        &b,
        json!({"action":"syncSave","token":host["token"],"manifest":forged})
    )
    .is_err());
    let new = load(&m, &b, &empty);
    assert!(fix(&m, &a, &new).is_err());
    assert_eq!(now, fs::read(&file).unwrap());
}

#[test]
fn same_leaf_name_in_two_host_subfolders_does_not_replace_a_retained_client_file() {
    let t = tempfile::tempdir().unwrap();
    let data = t.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let a = profile(&m, "Empty", "fabric");
    let b = profile(&m, "Guest", "fabric");
    let c = profile(&m, "Host", "fabric");
    let mods = |id: &str| data.join("instances").join(id).join("mods");
    let guest = mods(&b);
    let host = mods(&c);
    for id in ["one", "two"] {
        fs::create_dir(host.join(id)).unwrap();
        let path = host.join(id).join("same.jar");
        jar(&path, id, "1.0", "*");
        fs::copy(path, guest.join(format!("{id}.jar"))).unwrap();
    }
    let empty = build(&m, &a);
    let target = build(&m, &c);
    fix(&m, &b, &load(&m, &b, &empty)).unwrap();
    assert!(snapshot(&guest).is_empty());
    jar(&guest.join("same.jar"), "client_mod", "1.0", "client");
    let before = snapshot(&guest);
    let view = load(&m, &b, &target);
    let paths = view["destinations"].as_object().unwrap();
    assert_eq!(paths.len(), 2);
    assert!(paths
        .values()
        .all(|p| p.as_str().unwrap().starts_with("mods/bh-")));
    let done = fix(&m, &b, &view).unwrap();
    let files = snapshot(&guest);
    assert_eq!(files.len(), 3);
    assert_eq!(before["same.jar"], files["same.jar"]);
    for (from, to) in paths {
        assert_eq!(
            fs::read(data.join("instances").join(&c).join(from)).unwrap(),
            fs::read(data.join("instances").join(&b).join(to.as_str().unwrap())).unwrap()
        );
    }
    assert_eq!(load(&m, &b, &target)["plan"]["allowed"], true);
    op(&m, &b, json!({"action":"syncUndo","token":done["undo"]})).unwrap();
    assert_eq!(snapshot(&guest), before);
}

#[test]
fn host_cannot_export_required_wrong_loader_or_a_relabelled_server_file() {
    let t = tempfile::tempdir().unwrap();
    let data = t.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    for (loader, side) in [("forge", "*"), ("fabric", "server")] {
        let id = profile(&m, loader, loader);
        let path = data.join("instances").join(&id).join("mods/mod.jar");
        jar(&path, "mymod", "1.0", side);
        let mut host = op(&m, &id, json!({"action":"syncBuild"})).unwrap();
        host["manifest"]["files"][0]["side"] = json!("both");
        let save = json!({"action":"syncSave","token":host["token"],"manifest":host["manifest"]});
        assert!(op(&m, &id, save).is_err());
    }
}
