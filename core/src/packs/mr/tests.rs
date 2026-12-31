use super::*;
use crate::NetworkMode;
use serde_json::{json, Value};
use sha2::{Digest, Sha512};
use std::fs;
use std::io::Write;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

fn work(path: &Path) -> Work<'_> {
    Work {
        history: Default::default(),
        data: path,
        mode: NetworkMode::System,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    }
}

fn index(files: Vec<Value>) -> Value {
    json!({
        "name":"Тестовая сборка",
        "game":"minecraft",
        "formatVersion":1,
        "versionId":"v1",
        "dependencies":{"minecraft":"1.21.1","fabric-loader":"0.16.0"},
        "files":files,
    })
}

fn remote(path: &str, data: &[u8]) -> Value {
    json!({
        "path":path,
        "fileSize":data.len(),
        "hashes":{"sha512":hex::encode(Sha512::digest(data))},
        "downloads":["https://cdn.modrinth.com/data/project/file.jar"]
    })
}

fn pack(dir: &Path, index: Value, files: &[(&str, &str)]) -> Archive {
    let path = dir.join("сборка.mrpack");
    let mut zip = zip::ZipWriter::new(fs::File::create(&path).unwrap());
    let mut file = |name: &str, contents: &str| {
        zip.start_file(name, zip::write::SimpleFileOptions::default())
            .unwrap();
        zip.write_all(contents.as_bytes()).unwrap();
    };
    file(INDEX, &index.to_string());
    for (name, data) in files {
        file(name, data);
    }
    zip.finish().unwrap();
    Archive::open(&path).unwrap()
}

fn parse_test(index: Value, files: &[(&str, &str)]) -> Result<Plan> {
    let dir = tempfile::tempdir().unwrap();
    parse(&mut pack(dir.path(), index, files))
}

#[test]
fn game_and_one_pinned_loader_are_read_from_index() {
    for (key, loader) in [
        ("fabric-loader", "fabric"),
        ("forge", "forge"),
        ("neoforge", "neoforge"),
        ("", "vanilla"),
    ] {
        let mut i = index(vec![]);
        i["dependencies"] = json!({"minecraft":"1.21.1"});
        if !key.is_empty() {
            i["dependencies"][key] = json!("1.2.3");
        }
        let info = parse_test(i, &[]).unwrap().info;
        assert_eq!(info.loader, loader);
        assert_eq!(info.pin.as_deref(), (!key.is_empty()).then_some("1.2.3"));
        assert_eq!(info.version, "1.21.1");
        assert_eq!(info.name, "Тестовая сборка");
    }
}

#[test]
fn reject_invalid_indices_conflicting_and_unknown_loaders() {
    for (key, value) in [
        ("game", json!("minecraft-server")),
        ("formatVersion", json!(2)),
        ("dependencies", json!({"forge":"1"})),
        (
            "dependencies",
            json!({"minecraft":"1.20","quilt-loader":"0.30.2"}),
        ),
        (
            "dependencies",
            json!({"minecraft":"1.20","forge":"1","fabric-loader":"2"}),
        ),
        ("dependencies", json!({"minecraft":"1.20","new-loader":"3"})),
    ] {
        let mut i = index(vec![]);
        i[key] = value;
        assert!(parse_test(i, &[]).is_err());
    }
}

#[test]
fn later_layers_win_even_if_zip_order_is_reversed() {
    let d = tempfile::tempdir().unwrap();
    let w = work(d.path());
    let root = d.path().join("stage");
    let mut ar = pack(
        d.path(),
        index(vec![remote("config/example.toml", b"remote")]),
        &[
            ("client-overrides/config/example.toml", "client"),
            ("server-overrides/config/example.toml", "server"),
            ("server-overrides/mods/server.jar", "server"),
            ("overrides/config/example.toml", "common"),
            ("overrides/kubejs/startup_scripts/main.js", "startup"),
            ("overrides/options.txt", "options"),
            ("overrides/saves/world/level.dat", "world"),
            ("overrides/launcher_accounts.json", "private"),
            ("overrides/logs/latest.log", "private"),
            ("extra.txt", "unrelated"),
        ],
    );
    let plan = parse(&mut ar).unwrap();
    assert_eq!(plan.info.files, 3);
    assert_eq!(plan.info.bytes, 20);
    assert_eq!(plan.info.warnings.len(), 1);
    plan.install(&mut ar, &w, &root, false).unwrap();
    assert_eq!(
        fs::read(root.join("config/example.toml")).unwrap(),
        b"client"
    );
    assert_eq!(fs::read(root.join("options.txt")).unwrap(), b"options");
    assert_eq!(
        fs::read(root.join("kubejs/startup_scripts/main.js")).unwrap(),
        b"startup"
    );
    for absent in [
        "mods",
        "saves",
        "logs",
        "launcher_accounts.json",
        "extra.txt",
    ] {
        assert!(!root.join(absent).exists());
    }
    assert!(!d.path().join("pack-cache-v1").exists());
}

#[test]
fn remote_files_offline_duplicates_and_optional_choice_are_independent() {
    let d = tempfile::tempdir().unwrap();
    let w = work(d.path());
    let cache = d.path().join("pack-cache-v1");
    fs::create_dir(&cache).unwrap();
    for data in [b"primary".as_slice(), b"always", b"optional"] {
        fs::write(cache.join(hex::encode(Sha512::digest(data))), data).unwrap();
    }
    let mut server = remote("mods/server.jar", b"server");
    server["env"] = json!({"client":"unsupported","server":"required"});
    let mut opt = remote("mods/opt.jar", b"optional");
    opt["env"] = json!({"client":"optional","server":"optional"});
    let mut req = remote("mods/required.jar", b"always");
    req["env"] = json!({"client":"required","server":"unsupported"});
    let mut ar = pack(
        d.path(),
        index(vec![
            remote("mods/первый.jar", b"primary"),
            remote("config/duplicate.dat", b"primary"),
            req,
            opt,
            server,
        ]),
        &[],
    );
    let plan = parse(&mut ar).unwrap();
    assert_eq!(plan.info.files, 4);
    assert_eq!(plan.info.optional, 1);
    for optional in [false, true] {
        let root = d.path().join(optional.to_string());
        plan.install(&mut ar, &w, &root, optional).unwrap();
        assert_eq!(root.join("mods/opt.jar").exists(), optional);
        assert!(!root.join("mods/server.jar").exists());
        assert_eq!(fs::read(root.join("mods/required.jar")).unwrap(), b"always");
        assert_eq!(fs::read(root.join("mods/первый.jar")).unwrap(), b"primary");
        fs::write(root.join("mods/первый.jar"), b"edited").unwrap();
        assert_eq!(
            fs::read(root.join("config/duplicate.dat")).unwrap(),
            b"primary"
        );
        assert_eq!(
            fs::read(cache.join(hex::encode(Sha512::digest(b"primary")))).unwrap(),
            b"primary"
        );
    }
}

#[test]
fn preview_refuses_internals_aliases_and_file_directory_conflicts() {
    for name in [
        "../outside",
        "C:/file",
        "mods/../outside",
        "mods/NUL.jar",
        ".bh-import-owner",
        ".bh/mod-history-v1.json",
        "bh-install.json",
        "versions/a/a.json",
        "libraries/b.jar",
        "JRE/bin/javaw.exe",
        "runtime/config",
        "mods/hidden.ps1",
        "Mods/untrusted.LnK",
        "natives/x",
        "config/tmp.dll",
        "config",
    ] {
        assert!(
            parse_test(index(vec![remote(name, b"file")]), &[]).is_err(),
            "{name}"
        );
    }
    for (base, overlay) in [
        ("mods/a.jar", "mods/A.jar"),
        ("mods/a.jar", "mods/a.jar/foo"),
        ("mods/file/x", "mods/file"),
    ] {
        assert!(parse_test(
            index(vec![remote(base, b"file")]),
            &[(&format!("client-overrides/{overlay}"), "other")]
        )
        .is_err());
    }
    assert!(parse_test(
        index(vec![remote("mods/a.jar", b"a"), remote("mods/a.jar", b"b")]),
        &[]
    )
    .is_err());
    assert!(parse_test(index(vec![]), &[("overrides/.bh/foo", "x")]).is_err());
}

#[test]
fn no_untrusted_sources_weak_hashes_or_oversized_downloads() {
    for (key, val) in [
        ("hashes", json!({"sha1":"a".repeat(40)})),
        ("hashes", json!({"sha512":"z".repeat(128)})),
        ("fileSize", json!(0)),
        ("fileSize", json!(512 * 1024 * 1024 + 1)),
        (
            "downloads",
            json!(["https://cdn.modrinth.com/x", "https://example.com/y"]),
        ),
        ("downloads", json!(["http://cdn.modrinth.com/a"])),
        ("downloads", json!(vec!["https://cdn.modrinth.com/a"; 17])),
        ("env", json!({"client":"unknown"})),
    ] {
        let mut item = remote("mods/a.jar", b"data");
        item[key] = val;
        assert!(parse_test(index(vec![item]), &[]).is_err(), "{key}");
    }
    let mut files = vec![];
    for i in 0..17 {
        let mut item = remote(&format!("mods/a-{i}.jar"), b"bytes");
        item["fileSize"] = json!(512 * 1024 * 1024);
        files.push(item);
    }
    assert!(parse_test(index(files), &[]).is_err());
}

#[test]
fn cancellation_and_existing_files_are_respected() {
    let d = tempfile::tempdir().unwrap();
    let w = work(d.path());
    let root = d.path().join("stage");
    let mut ar = pack(d.path(), index(vec![]), &[("overrides/options.txt", "new")]);
    let plan = parse(&mut ar).unwrap();
    w.stop.store(true, Ordering::Release);
    assert!(plan.install(&mut ar, &w, &root, false).is_err());
    assert!(!root.exists());
    w.stop.store(false, Ordering::Release);
    fs::create_dir(&root).unwrap();
    fs::write(root.join("options.txt"), "original").unwrap();
    assert!(plan.install(&mut ar, &w, &root, false).is_err());
    assert_eq!(fs::read(root.join("options.txt")).unwrap(), b"original");
}

#[test]
#[ignore = "Downloads a pinned Fabulously Optimized pack and its client files (~42 MiB)"]
fn live_fabulously_optimized_client() {
    let temp = tempfile::tempdir().unwrap();
    let w = work(temp.path());
    let net = Downloader::new(w.data, w.mode, w.stop.clone()).unwrap();
    let path = net.fetch_named(
        &["https://cdn.modrinth.com/data/1KVo5zza/versions/TZx5yt37/Fabulously.Optimized-v16.1.0-alpha.2.mrpack".into()],
        "7cc20eb5f6b253edcbbe77af36d0c580fa1e48b0968f3d6c2ada24d1f6714d159638216915e187454914a3e3e0faf01b7634dda184b0ff2d3c340b9c428c6584",
        173069,
        &w.history,
        std::path::Path::new("Fabulously.Optimized-v16.1.0-alpha.2.mrpack"),
    ).unwrap();
    let mut ar = Archive::open(&path).unwrap();
    let plan = parse(&mut ar).unwrap();
    assert_eq!(plan.info.files, 92);
    assert_eq!(plan.info.loader, "fabric");
    assert_eq!(plan.info.version, "26.4.1");
    assert_eq!(plan.info.pin.as_deref(), Some("0.20.1"));
    let root = temp.path().join("stage");
    plan.install(&mut ar, &w, &root, true).unwrap();
    assert!(root
        .join("config/isxander-main-menu-credits.json")
        .is_file());
    assert!(root
        .join("mods/BetterGrassify-1.8.8+fabric.26.3.jar")
        .is_file());
}
