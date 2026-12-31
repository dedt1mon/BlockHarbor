use bh_core::{
    manager::{versions, Manager, Progress},
    profiles::Op,
};
use serde_json::json;
use std::fs;
use std::path::Path;
use std::time::{Duration, Instant};

fn create(loader: &str, game: &str) -> Op {
    serde_json::from_value(json!({"action":"create","name":format!("Тихая гавань · {loader}"),"version":game,"loader":loader,"loaderVersion":null})).unwrap()
}

fn wait(m: &Manager, timeout: u64) -> Progress {
    let start = Instant::now();
    loop {
        let p = m.progress();
        if !p.running {
            return p;
        }
        assert!(
            start.elapsed().as_secs() < timeout,
            "Timeout in {} {}/{}",
            p.stage,
            p.done,
            p.total
        );
        std::thread::sleep(Duration::from_millis(50));
    }
}

#[test]
fn exclusivity_and_offline_ipc() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    assert!(Manager::open(data.clone()).is_err());
    let games = serde_json::to_value(versions().unwrap()).unwrap();
    assert!(games
        .as_array()
        .unwrap()
        .iter()
        .any(|g| g["id"] == "1.20.1" && g["type"] == "release"));
    assert!(games[0].get("url").is_none());
    assert!(m.library(Some(create("vanilla", "not-listed"))).is_err());
    assert!(m.start("missing").is_err());
    let state = m.library(Some(create("vanilla", "1.20.1"))).unwrap();
    let id = state.active.clone();
    let view = serde_json::to_value(state).unwrap();
    let p = view["profiles"]
        .as_array()
        .unwrap()
        .iter()
        .find(|p| p["id"] == id)
        .unwrap();
    assert_eq!(p["installed"], false);
    assert_eq!(p["loader"], "vanilla");
    assert!(p["loaderVersion"].is_null());
    assert!(p["javaMajor"].is_null());
    drop(m);
    let reopened = Manager::open(data).unwrap();
    assert_eq!(reopened.library(None).unwrap().active, id);
}
#[test]
fn failed_job_is_not_installed() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-Dev4");
    let m = Manager::open(data.clone()).unwrap();
    let id = m.library(Some(create("vanilla", "1.20.1"))).unwrap().active;
    fs::write(data.join("game"), b"occupied").unwrap();
    m.start(&id).unwrap();
    let p = wait(&m, 20);
    assert!(!p.success && !p.cancelled && p.error.is_some());
    let history = m
        .diagnostics(&id, bh_core::diagnostics::Op::History {})
        .unwrap();
    assert_eq!(history[0]["stage"], "install");
    assert_eq!(history.as_array().unwrap().len(), 1);
    assert!(!data
        .join("instances")
        .join(id)
        .join("bh-install.json")
        .exists());
    assert_eq!(fs::read(data.join("game")).unwrap(), b"occupied");
}
fn copy_dir(src: &Path, dest: &Path) {
    fs::create_dir_all(dest).unwrap();
    for file in fs::read_dir(src).unwrap() {
        let file = file.unwrap();
        let kind = file.file_type().unwrap();
        let dst = dest.join(file.file_name());
        if kind.is_dir() {
            copy_dir(&file.path(), &dst);
        } else if kind.is_file() {
            fs::copy(file.path(), dst).unwrap();
        }
    }
}
/// Downloads the official files into disposable storage. No account or real user profile.
/// BH_FIXTURE_GAME is optional. Only test on a cache containing original game files.
#[test]
#[ignore = "network and several hundred megabytes of disk space"]
fn live_install() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("тест с пробелами").join("BlockHarbor-Dev4");
    if let Some(cache) = std::env::var_os("BH_FIXTURE_GAME") {
        copy_dir(Path::new(&cache), &data.join("game"));
        // Ensure that the verification pass must obtain fresh copies over HTTPS.
        for rel in [
            "versions/1.20.1/1.20.1.jar",
            "runtime/java-runtime-gamma/windows-x64/java-runtime-gamma/bin/java.exe",
        ] {
            let path = data.join("game").join(rel);
            if path.exists() {
                fs::write(path, b"broken").unwrap();
            }
        }
    }
    let m = Manager::open(data.clone()).unwrap();
    for loader in ["vanilla", "fabric"] {
        let id = m.library(Some(create(loader, "1.20.1"))).unwrap().active;
        if loader == "vanilla" {
            m.start(&id).unwrap();
            assert!(m.start(&id).is_err());
            assert!(m.mods(&id, bh_core::mods::Op::Undo {}).is_err());
            assert!(m.library(Some(Op::Delete { id: id.clone() })).is_err());
            m.cancel();
            let status = wait(&m, 60);
            assert!(status.cancelled && !status.success);
        }
        m.start(&id).unwrap();
        let status = wait(&m, 3600);
        assert!(
            status.success,
            "{loader} {} {:?}",
            status.stage, status.error
        );
        let state = m.library(None).unwrap();
        let row = state.profiles.iter().find(|p| p.profile.id == id).unwrap();
        assert!(row.installed);
        assert_eq!(row.java_major, Some(17));
        println!(
            "{loader} {:?}, Java {:?}",
            row.installed_version, row.java_major
        );
        if loader != "vanilla" {
            assert!(row.installed_version.is_some());
        }
        let deleted = m.library(Some(Op::Delete { id: id.clone() })).unwrap();
        assert!(deleted
            .deleted
            .iter()
            .any(|p| p.profile.id == id && p.installed));
        let restored = m.library(Some(Op::Restore { id: id.clone() })).unwrap();
        assert!(restored
            .profiles
            .iter()
            .any(|p| p.profile.id == id && p.installed));
        if loader == "fabric" {
            m.start(&id).unwrap();
            m.cancel();
            assert!(wait(&m, 20).cancelled);
            let recheck = m.library(None).unwrap();
            assert!(recheck
                .profiles
                .iter()
                .any(|p| p.profile.id == id && p.installed));
            m.start(&id).unwrap();
            let status = wait(&m, 3600);
            assert!(status.success, "{:?}", status.error);
            let check = m.library(None).unwrap();
            assert!(check.profiles.iter().any(|p| p.profile.id == id
                && p.installed
                && p.installed_version == row.installed_version));
        }
    }
}

/// A pinned modpack must keep the original loader selection and all its
/// client files when the user then installs the official Minecraft runtime.
#[test]
#[ignore = "Live catalog, 48 mod JARs, official game files and Java. Never starts the game."]
fn live_modpack_then_install() {
    use bh_core::packs::Op as Pack;
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("Новый порт").join("BlockHarbor-Dev4");
    if let Some(cache) = std::env::var_os("BH_FIXTURE_GAME") {
        copy_dir(Path::new(&cache), &data.join("game"));
    }
    let m = Manager::open(data.clone()).unwrap();
    let preview = m
        .packs(Pack::Catalog {
            project: "1KVo5zza".into(),
            version: "2ZbcYfCj".into(),
        })
        .unwrap();
    assert_eq!(preview["pin"], "0.14.23");
    assert_eq!(preview["version"], "1.20.1");
    assert_eq!(preview["loader"], "fabric");
    let saved = m
        .packs(Pack::Import {
            token: preview["token"].as_str().unwrap().into(),
            name: "Тест FO".into(),
            optional: true,
        })
        .unwrap();
    let id = saved["id"].as_str().unwrap();
    let root = data.join("instances").join(id);
    let list = || {
        use sha2::{Digest, Sha512};
        fs::read_dir(root.join("mods"))
            .unwrap()
            .map(|f| {
                let p = f.unwrap().path();
                (p.clone(), Sha512::digest(fs::read(p).unwrap()))
            })
            .collect::<std::collections::BTreeMap<_, _>>()
    };
    let before = list();
    assert_eq!(before.len(), 48);
    m.start(id).unwrap();
    assert!(m
        .packs(Pack::Export {
            quick: false,
            id: id.into(),
            config: false
        })
        .is_err());
    let status = wait(&m, 3600);
    assert!(status.success, "{} {:?}", status.stage, status.error);
    assert_eq!(before, list());
    let lib = m.library(None).unwrap();
    let row = lib.profiles.iter().find(|p| p.profile.id == id).unwrap();
    assert!(row.installed);
    assert_eq!(row.installed_version.as_deref(), Some("0.14.23"));
    assert_eq!(row.java_major, Some(17));
    let issues = m.mods(id, bh_core::mods::Op::Check {}).unwrap();
    println!("Fabulously Optimized 5.4.1 + 1.20.1 + Fabric 0.14.23 + Java 17, 48 identical mod files. Diagnostic messages: {issues}");
}
