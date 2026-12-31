//! Exercise the public commands used by the desktop UI, in disposable instances.
//! Fixtures are inert descriptors. Live tests verify downloads, never load Java.
use bh_core::{manager::Manager, profiles::Op, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha512};
use std::fs;
use std::io::Write;
use std::path::Path;
use std::sync::Arc;
use std::time::Instant;

fn create(m: &Manager, loader: &str, game: &str) -> String {
    m.library(Some(Op::Create {
        optimize: true,
        name: format!("Тест · {loader}"),
        version: game.into(),
        loader: loader.into(),
        loader_version: None,
    }))
    .unwrap()
    .active
}

fn call(m: &Arc<Manager>, id: &str, args: Value) -> Result<Value> {
    m.mods(id, serde_json::from_value(args).unwrap())
}

fn items(v: &Value) -> &[Value] {
    v["items"].as_array().unwrap()
}

fn list(m: &Arc<Manager>, id: &str) -> Value {
    call(m, id, json!({"action":"list"})).unwrap()
}

fn edit(m: &Arc<Manager>, id: &str, mode: &str, files: &[&str]) -> Result<Value> {
    call(m, id, json!({"action":"edit", "files":files, "mode":mode}))
}

fn commit(m: &Arc<Manager>, id: &str, plan: &Value) -> Value {
    assert_eq!(plan["blocked"], false, "{plan}");
    assert!(plan["token"].as_str().is_some_and(|s| !s.is_empty()));
    call(m, id, json!({"action":"confirm", "token":plan["token"]})).unwrap()
}

fn jar(path: &Path, id: &str, depends: Value) {
    let mut zip = zip::ZipWriter::new(fs::File::create(path).unwrap());
    zip.start_file("fabric.mod.json", zip::write::SimpleFileOptions::default())
        .unwrap();
    let descriptor = json!({
        "schemaVersion":1, "id":id, "name":format!("Тест {id}"), "version":"1.0.0",
        "depends":depends
    });
    zip.write_all(descriptor.to_string().as_bytes()).unwrap();
    zip.finish().unwrap();
}

#[test]
fn offline_batch_preview_and_undo_survive_restart() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("Новая сборка").join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    m.preferences("Player_5".into(), 2048).unwrap();
    let id = create(&m, "fabric", "1.20.1");
    let folder = data.join("instances").join(&id).join("mods");
    let files = ["Основа 1.jar", "Addon.jar"];
    jar(&folder.join(files[0]), "base", json!({}));
    jar(&folder.join(files[1]), "addon", json!({"base":">=1.0"}));
    fs::write(folder.join("keep.txt"), b"keep").unwrap();
    let original = files.map(|name| fs::read(folder.join(name)).unwrap());
    let before = list(&m, &id);
    assert_eq!(items(&before).len(), 2);
    assert!(items(&before).iter().all(|i| i["enabled"] == true));
    let unsafe_plan = edit(&m, &id, "disable", &files[..1]).unwrap();
    // The dependency must not be disabled silently while Addon is active.
    assert!(
        unsafe_plan["blocked"] == true
            || !unsafe_plan["warnings"].as_array().unwrap().is_empty()
            || unsafe_plan["changes"].as_array().unwrap().len() == 2,
        "{unsafe_plan}"
    );
    let preview = edit(&m, &id, "disable", &files).unwrap();
    assert_eq!(preview["changes"].as_array().unwrap().len(), 2);
    assert!(files.iter().all(|f| folder.join(f).exists()));
    let disabled = commit(&m, &id, &preview);
    assert_eq!(disabled["canUndo"], true);
    let mut off = vec![];
    for row in items(&disabled) {
        assert_eq!(row["enabled"], false);
        let name = row["file"].as_str().unwrap();
        assert!(name.ends_with(".jar.disabled") && folder.join(name).is_file());
        off.push(name);
    }
    let replay = json!({"action":"confirm", "token":preview["token"]});
    assert!(call(&m, &id, replay).is_err());
    let enabled = commit(&m, &id, &edit(&m, &id, "enable", &off).unwrap());
    assert!(items(&enabled).iter().all(|i| i["enabled"] == true));
    let removed = commit(&m, &id, &edit(&m, &id, "remove", &files).unwrap());
    assert!(items(&removed).is_empty());
    assert!(files.iter().all(|f| !folder.join(f).exists()));
    m.library(Some(Op::Delete { id: id.clone() })).unwrap();
    assert!(call(&m, &id, json!({"action":"undo"})).is_err());
    drop(m);
    let m = Manager::open(data).unwrap();
    let active = m
        .library(Some(Op::Restore { id: id.clone() }))
        .unwrap()
        .active;
    let restored = call(&m, &id, json!({"action":"undo"})).unwrap();
    assert_eq!(items(&restored).len(), 2);
    assert_eq!(
        original,
        files.map(|name| fs::read(folder.join(name)).unwrap())
    );
    assert_eq!(fs::read(folder.join("keep.txt")).unwrap(), b"keep");
    let state = m.library(None).unwrap();
    assert_eq!(state.active, active);
    assert_eq!(state.nickname, "Player_5");
    assert_eq!(state.memory_mb, 2048);
}

#[test]
fn offline_wrong_instance_paths_tokens_and_external_edits() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = create(&m, "fabric", "1.20.1");
    let other = create(&m, "fabric", "1.20.1");
    let vanilla = create(&m, "vanilla", "1.20.1");
    let root = data.join("instances").join(&id);
    let path = root.join("mods/sample.jar");
    jar(&path, "sample", json!({}));
    fs::write(root.join("outside.jar"), b"untouched").unwrap();
    assert!(call(&m, "../", json!({"action":"list"})).is_err());
    assert!(edit(&m, &id, "remove", &["../outside.jar"]).is_err());
    assert!(edit(&m, &vanilla, "enable", &["sample.jar"]).is_err());
    let plan = edit(&m, &id, "remove", &["sample.jar"]).unwrap();
    let approve = json!({"action":"confirm", "token":plan["token"]});
    assert!(call(&m, &other, approve).is_err());
    assert!(call(&m, &id, json!({"action":"confirm","token":"invalid"})).is_err());
    assert!(path.exists());
    let new_plan = edit(&m, &id, "remove", &["sample.jar"]).unwrap();
    let discard = json!({"action":"discard", "token":new_plan["token"]});
    call(&m, &id, discard).unwrap();
    assert!(call(
        &m,
        &id,
        json!({"action":"confirm", "token":new_plan["token"]})
    )
    .is_err());
    let final_plan = edit(&m, &id, "remove", &["sample.jar"]).unwrap();
    jar(&path, "external_change", json!({}));
    let approve = json!({"action":"confirm", "token":final_plan["token"]});
    assert!(call(&m, &id, approve).is_err());
    assert_eq!(items(&list(&m, &id))[0]["ids"][0], "external_change");
    assert_eq!(fs::read(root.join("outside.jar")).unwrap(), b"untouched");
}

#[test]
fn offline_three_hundred_descriptors_and_cache_invalidation() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = create(&m, "fabric", "1.20.1");
    let folder = data.join("instances").join(&id).join("mods");
    for n in 0..300 {
        jar(
            &folder.join(format!("mod-{n}.jar")),
            &format!("mod_{n}"),
            json!({}),
        );
    }
    let begin = Instant::now();
    let first = list(&m, &id);
    let cold = begin.elapsed();
    let begin = Instant::now();
    let second = list(&m, &id);
    eprintln!(
        "300 synthetic descriptors, first {cold:?}, second {:?}",
        begin.elapsed()
    );
    assert_eq!(items(&first).len(), 300);
    assert_eq!(first, second);
    fs::write(folder.join("mod-77.jar"), b"corrupted").unwrap();
    let third = list(&m, &id);
    let damaged = items(&third)
        .iter()
        .find(|i| i["file"] == "mod-77.jar")
        .unwrap();
    assert!(!damaged["issues"].as_array().unwrap().is_empty());
}

#[test]
fn offline_diagnostics_use_only_active_mods_in_this_instance() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = create(&m, "fabric", "1.20.1");
    let forge = create(&m, "forge", "1.20.1");
    let folder = data.join("instances").join(&id).join("mods");
    let forge_folder = data.join("instances").join(&forge).join("mods");
    jar(&folder.join("duplicate-a.jar"), "duplicate", json!({}));
    jar(&folder.join("duplicate-b.jar"), "duplicate", json!({}));
    jar(&folder.join("base.jar.disabled"), "base", json!({}));
    jar(&folder.join("client.jar"), "client", json!({"base":"*"}));
    jar(
        &folder.join("future.jar"),
        "future",
        json!({"minecraft":">=1.21"}),
    );
    jar(
        &folder.join("healthy.jar"),
        "healthy",
        json!({"minecraft":"1.20.1"}),
    );
    jar(&folder.join("copy.jar.disabled"), "healthy", json!({}));
    jar(&forge_folder.join("wrong.jar"), "base", json!({}));
    let view = list(&m, &id);
    let problems = |name: &str| {
        items(&view).iter().find(|row| row["file"] == name).unwrap()["issues"]
            .as_array()
            .unwrap()
    };
    for file in [
        "duplicate-a.jar",
        "duplicate-b.jar",
        "future.jar",
        "client.jar",
    ] {
        assert!(!problems(file).is_empty(), "{file}");
    }
    assert!(problems("healthy.jar").is_empty());
    let findings = call(&m, &id, json!({"action":"check"})).unwrap();
    assert!(
        findings.as_array().unwrap().iter().any(|message| {
            message
                .as_str()
                .is_some_and(|s| s.contains("client") && s.contains("base"))
        }),
        "{findings}"
    );
    let other = list(&m, &forge);
    assert_eq!(items(&other).len(), 1);
    assert!(!items(&other)[0]["issues"].as_array().unwrap().is_empty());
}

/// Known Modrinth releases and independent SHA-512 values of their primary JARs.
/// The resolver chooses compatible dependencies at test time.
struct Case {
    loader: &'static str,
    game: &'static str,
    project: &'static str,
    release: &'static str,
    ids: &'static [&'static str],
    sha512: &'static str,
}

fn live(c: Case) {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = create(&m, c.loader, c.game);
    let folder = data.join("instances").join(&id).join("mods");
    let versions = call(&m, &id, json!({"action":"versions","project":c.project})).unwrap();
    assert!(versions
        .as_array()
        .unwrap()
        .iter()
        .any(|v| v["id"] == c.release));
    let request = json!({"action":"plan", "project":c.project, "version":c.release});
    let plan = call(&m, &id, request.clone()).unwrap();
    eprintln!("{} {} • {}", c.loader, c.game, plan["changes"]);
    if c.loader == "fabric" {
        assert_eq!(plan["optional"].as_array().unwrap().len(), 2);
    }
    assert_eq!(
        plan["changes"].as_array().unwrap().len(),
        c.ids.len(),
        "{plan}"
    );
    assert_eq!(fs::read_dir(&folder).unwrap().count(), 0);
    let installed = commit(&m, &id, &plan);
    assert_eq!(items(&installed).len(), c.ids.len());
    for (n, name) in c.ids.iter().enumerate() {
        let matching: Vec<_> = items(&installed)
            .iter()
            .filter(|row| row["ids"].as_array().unwrap().iter().any(|i| i == *name))
            .collect();
        assert_eq!(matching.len(), 1, "{installed}");
        let row = matching[0];
        assert_eq!(row["enabled"], true);
        assert_eq!(row["source"], "Modrinth");
        let path = folder.join(row["file"].as_str().unwrap());
        let bytes = fs::read(&path).unwrap();
        assert_eq!(row["size"], bytes.len());
        if n == 0 {
            assert_eq!(hex::encode(Sha512::digest(bytes)), c.sha512);
        }
    }
    // Re-requesting the exact version must neither append a second copy nor
    // rewrite the existing package and its already satisfied dependencies.
    match call(&m, &id, request.clone()) {
        Ok(repeat) => assert!(repeat["changes"].as_array().unwrap().is_empty(), "{repeat}"),
        Err(msg) => assert!(msg.to_lowercase().contains("уже"), "{msg}"),
    }
    assert_eq!(fs::read_dir(&folder).unwrap().count(), c.ids.len());
    // A user may disable a whole chain, then request the root mod again.
    // Reuse every disabled file, and undo each batch independently.
    let names: Vec<_> = items(&installed)
        .iter()
        .map(|row| row["file"].as_str().unwrap())
        .collect();
    let off = commit(&m, &id, &edit(&m, &id, "disable", &names).unwrap());
    assert!(items(&off).iter().all(|i| i["enabled"] == false));
    let reactivation = call(&m, &id, request).unwrap();
    let on = commit(&m, &id, &reactivation);
    assert_eq!(items(&on), items(&installed));
    assert_eq!(fs::read_dir(&folder).unwrap().count(), c.ids.len());
    for expected in [&off, &installed] {
        let previous = call(&m, &id, json!({"action":"undo"})).unwrap();
        assert_eq!(items(&previous), items(expected));
    }
    if c.loader == "forge" {
        // Simulate an externally removed dependency, then run the same repair
        // action the launcher exposes to the user. Repair must only add Balm.
        let balm = items(&installed)
            .iter()
            .find(|row| row["ids"][0] == "balm")
            .unwrap();
        let missing = folder.join(balm["file"].as_str().unwrap());
        let backup = tmp.path().join("moved.jar");
        fs::rename(&missing, &backup).unwrap();
        assert!(!call(&m, &id, json!({"action":"check"}))
            .unwrap()
            .as_array()
            .unwrap()
            .is_empty());
        let repair = call(&m, &id, json!({"action":"repair"})).unwrap();
        assert_eq!(repair["changes"].as_array().unwrap().len(), 1, "{repair}");
        assert!(!missing.exists());
        let fixed = commit(&m, &id, &repair);
        assert_eq!(items(&fixed), items(&installed));
        assert_eq!(fs::read(&missing).unwrap(), fs::read(&backup).unwrap());
        call(&m, &id, json!({"action":"undo"})).unwrap();
        assert!(!missing.exists());
        fs::rename(backup, missing).unwrap();
    }
    let undone = call(&m, &id, json!({"action":"undo"})).unwrap();
    assert!(items(&undone).is_empty());
    assert_eq!(fs::read_dir(folder).unwrap().count(), 0);
}

#[test]
#[ignore = "live Modrinth API and CDN"]
fn live_fabric() {
    live(Case {
        loader: "fabric",
        game: "1.20.1",
        project: "PtjYWJkn",
        release: "mDbF0LZT",
        ids: &["sodium-extra", "sodium", "fabric-api"],
        sha512: concat!(
            "c47b765f8e062ca7e3471fe5e74aabdf56160d5b67b64dfcca8c177ede914715",
            "097ae4e94defe2a6b02bf86ccba1e7bf471073c71bb126e51adf21e54c5864e3"
        ),
    })
}

#[test]
#[ignore = "live Modrinth API and CDN"]
fn live_forge() {
    live(Case {
        loader: "forge",
        game: "1.20.1",
        project: "LOpKHB2A",
        release: "Y0IgdaoP",
        ids: &["waystones", "balm"],
        sha512: concat!(
            "3798eef2f81c2f6066d9dc2dc22bbe9d1c4b62d5aa494c592ffe67ee7f4fb802",
            "1361505b3c0b1358d4f9af27e50b1f12d29afb3b4b0b362b5ab227e8be171047"
        ),
    })
}

#[test]
#[ignore = "live Modrinth API and CDN"]
fn live_neoforge() {
    live(Case {
        loader: "neoforge",
        game: "1.21.1",
        project: "LOpKHB2A",
        release: "EpHwPiaA",
        ids: &["waystones", "balm"],
        sha512: concat!(
            "470a7141d90b55fe0cb615ecec2f8d39b503cbd8a9203f6f9e906dca3ffdc1fb",
            "f98a0662440658af012829a4dcf36f0b412c102e3bddcd61366a2ed8efcd78f0"
        ),
    })
}

#[test]
#[ignore = "live SHA-512 lookup and Modrinth CDN for a synthetic local mod"]
fn live_repair_a_manually_copied_mod() {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = create(&m, "fabric", "1.20.1");
    let folder = data.join("instances").join(&id).join("mods");
    let local = folder.join("Мой мод.jar");
    jar(&local, "custom_local", json!({"fabric-api": "*"}));
    let before = fs::read(&local).unwrap();
    let inspect = || call(&m, &id, json!({"action":"check"})).unwrap();
    assert!(inspect().to_string().contains("fabric-api"));
    let plan = call(&m, &id, json!({"action":"repair"})).unwrap();
    assert_eq!(plan["changes"].as_array().unwrap().len(), 1, "{plan}");
    assert_eq!(plan["changes"][0]["name"], "Fabric API");
    assert_eq!(fs::read_dir(&folder).unwrap().count(), 1);
    let view = commit(&m, &id, &plan);
    assert_eq!(items(&view).len(), 2);
    assert!(items(&view)
        .iter()
        .any(|i| i["source"] == "Локальный" && i["ids"][0] == "custom_local"));
    assert!(items(&view)
        .iter()
        .any(|i| i["source"] == "Modrinth" && i["ids"][0] == "fabric-api"));
    let findings = inspect();
    assert!(findings.as_array().unwrap().is_empty(), "{findings}");
    let undone = call(&m, &id, json!({"action":"undo"})).unwrap();
    assert_eq!(items(&undone).len(), 1);
    assert_eq!(fs::read(local).unwrap(), before);
    assert!(inspect().to_string().contains("fabric-api"));
}
