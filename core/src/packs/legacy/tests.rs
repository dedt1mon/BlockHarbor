use super::*;
use serde_json::json;
use sha1::{Digest, Sha1};
use sha2::Sha256;
use std::sync::{atomic::AtomicBool, Arc};
use tempfile::tempdir;

fn work(path: &Path) -> Work<'_> {
    Work {
        history: Default::default(),
        data: path,
        mode: crate::NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    }
}

fn profile() -> Profile {
    Profile {
        name: "Моя Сборка".into(),
        id: "a".repeat(32),
        version: "1.20.1".into(),
        loader: "fabric".into(),
        loader_version: Some("0.16.0".into()),
        favorite: false,
    }
}

fn add(root: &Path, rel: &str, bytes: &[u8]) {
    let path = root.join(rel);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, bytes).unwrap();
}

fn write_zip(path: &Path, meta: serde_json::Value, files: &[(&str, &[u8])]) {
    let mut f = File::create(path).unwrap();
    let mut z = ZipWriter::new(&mut f);
    start(&mut z, META).unwrap();
    z.write_all(&serde_json::to_vec(&meta).unwrap()).unwrap();
    for (name, bytes) in files {
        start(&mut z, name).unwrap();
        z.write_all(bytes).unwrap();
    }
    z.finish().unwrap();
}

#[test]
fn roundtrip_enabled_and_disabled_packs_settings_opt_in_and_no_private_files() {
    let temp = tempdir().unwrap();
    let root = temp.path();
    let p = profile();
    let work = work(root);
    let src = root.join("instances").join(&p.id);
    let assets = [
        ("mods/ручной.jar", "jar"),
        ("mods/off.jar.disabled", "off"),
        ("resourcepacks/grass.zip", "zip"),
        ("resourcepacks/Unpacked/pack.mcmeta", "{}"),
        ("shaderpacks/shader.zip", "shader"),
        ("shaderpacks/Tree/shaders/main.fsh", "shader tree"),
    ];
    let cfg = [
        ("config/renderer/options.toml", "fancy=true"),
        ("defaultconfigs/ore.cfg", "ores=true"),
        ("datapacks/data.zip", "pack"),
        ("config/paxi/datapacks/data2.zip", "pack2"),
    ];
    let private=[
        ("config/auth/accounts.json","protected"),
        ("config/example.toml","apiKey = 'protected'"),
        ("config/graphics.json",r#"{"password":"protected"}"#),
        ("config/webhook.txt","protected"),
        ("config/discord.txt","https://discord.com/api/webhooks/protected"),
        ("config/separate.cfg","Refresh_Token: protected"),
        ("config/playerData.cfg","protected"),
        ("config/private.ini","protected"),
        ("config/skinss/profile.json","protected"),
        ("mods/quickskin.jar","protected"),
        ("resourcepacks/Unpacked/native.dll","protected"),
        ("shaderpacks/Tree/servers.dat","protected"),
        ("servers.dat","protected"),
        ("logs/latest.log","protected"),
        ("saves/Island/level.dat","protected"),
        ("bh-install.json","protected"),
        ("options.txt","fov:80\nresourcePacks:[\"vanilla\",\"file/grass.zip\",\"file/protected.zip\"]\nlastServer:protected\n")
    ];
    for (file, body) in assets.into_iter().chain(cfg).chain(private) {
        add(&src, file, body.as_bytes());
    }
    fs::hard_link(src.join("servers.dat"), src.join("mods/link.jar")).unwrap();
    #[cfg(unix)]
    std::os::unix::fs::symlink(src.join("servers.dat"), src.join("config/link.toml")).unwrap();
    for opt in [false, true] {
        let file = root.join(format!("{opt}.zip"));
        let info = export(&work, &p, opt, &mut File::create(&file).unwrap()).unwrap();
        assert!(!info.warnings.is_empty());
        assert!(!fs::read(&file)
            .unwrap()
            .windows(9)
            .any(|s| s == b"protected"));
        let mut ar = Archive::open(&file).unwrap();
        let plan = parse(&mut ar).unwrap();
        assert_eq!(plan.info.version, p.version);
        assert_eq!(plan.info.pin, p.loader_version);
        assert_eq!(plan.info.name, p.name);
        let dest = tempdir().unwrap();
        plan.install(&mut ar, &work, dest.path()).unwrap();
        for (f, data) in assets {
            assert_eq!(fs::read(dest.path().join(f)).unwrap(), data.as_bytes());
        }
        for (f, data) in cfg {
            let target = dest.path().join(f);
            if opt {
                assert_eq!(fs::read(target).unwrap(), data.as_bytes());
            } else {
                assert!(!target.exists());
            }
        }
        if opt {
            assert_eq!(
                fs::read_to_string(dest.path().join("options.txt")).unwrap(),
                "resourcePacks:[\"vanilla\",\"file/grass.zip\"]\n"
            );
        } else {
            assert!(!dest.path().join("options.txt").exists());
        }
        assert!(!dest.path().join("saves").exists());
    }
}

fn plain() -> serde_json::Value {
    json!({"format":"BlockHarbor","formatVersion":1,"name":"Маяк","minecraft":"1.20.1","loader":"forge"})
}

#[test]
fn disallows_unknown_headers_unsafe_roots_and_options_injection() {
    let tmp = tempdir().unwrap();
    let path = tmp.path().join("pack.zip");
    for patch in [
        json!({"formatVersion":2}),
        json!({"formatVersion":4}),
        json!({"loaderFiles":true}),
        json!({"loaderVersion":"../forge"}),
        json!({"loaderVersion":""}),
        json!({"loader":"bta"}),
        json!({"packOptions":["resourcePacks:[\"ok\"]\nlastServer:private"]}),
        json!({"packOptions":["server:private"]}),
        json!({"format":"Other"}),
    ] {
        let mut meta = plain();
        meta.as_object_mut()
            .unwrap()
            .extend(patch.as_object().unwrap().clone());
        write_zip(&path, meta, &[]);
        assert!(parse(&mut Archive::open(&path).unwrap()).is_err());
    }
    for file in [
        "mods/file.exe",
        "other.jar",
        "accounts.json",
        "logs/latest.log",
        "config/accounts.dat",
        "saves/island/data",
        "loader-files/objects/evil",
        "bh-install.json",
        "mods/sub/f.jar",
    ] {
        write_zip(&path, plain(), &[(file, b"junk")]);
        assert!(parse(&mut Archive::open(&path).unwrap()).is_err());
    }
}

#[test]
fn sensitive_legacy_files_are_skipped_with_one_warning_without_losing_the_pack() {
    let tmp = tempdir().unwrap();
    let path = tmp.path().join("pack.zip");
    write_zip(
        &path,
        plain(),
        &[
            ("config/settings.toml", b"client_secret='private'"),
            (
                "defaultconfigs/notes.cfg",
                b"# password and token\nexample=true",
            ),
            ("config/auth/settings.json", b"{}"),
            ("config/graphics.json", b"{}"),
            ("mods/backpack.jar", b"mod"),
        ],
    );
    let mut ar = Archive::open(&path).unwrap();
    let plan = parse(&mut ar).unwrap();
    assert_eq!(plan.info.warnings.len(), 1);
    plan.install(&mut ar, &work(tmp.path()), tmp.path())
        .unwrap();
    assert!(!tmp.path().join("config/settings.toml").exists());
    assert!(!tmp.path().join("defaultconfigs/notes.cfg").exists());
    assert!(!tmp.path().join("config/auth/settings.json").exists());
    assert!(tmp.path().join("config/graphics.json").exists());
    assert!(tmp.path().join("mods/backpack.jar").exists());
}

#[test]
fn quick_export_preserves_recipe_scripts_and_skips_worlds_personal_and_executables() {
    let tmp = tempdir().unwrap();
    let root = tmp.path();
    let p = profile();
    let src = root.join("instances").join(&p.id);
    add(&src, "kubejs/server_scripts/test.js", b"recipe");
    add(&src, "scripts/start.zs", b"startup");
    add(&src, "mods/backpack.jar", b"mod");
    add(&src, "kubejs/startup_scripts/password.js", b"data");
    add(&src, "kubejs/server_scripts/danger.exe", b"binary");
    add(&src, "scripts/access.zs", b"client_secret='private'");
    add(&src, "saves/a/level.dat", b"world");
    add(&src, "config/recipes.json", b"{}");
    let downloads = root.join("Downloads");
    fs::create_dir(&downloads).unwrap();
    let data = root.join("dev");
    fs::create_dir(&data).unwrap();
    fs::rename(root.join("instances"), data.join("instances")).unwrap();
    let w = work(&data);
    let first = downloads.join("Моя Сборка.zip");
    fs::write(&first, b"existing").unwrap();
    let response = w.export_download(&p, &downloads).unwrap();
    assert_eq!(fs::read(first).unwrap(), b"existing");
    assert_eq!(response["filename"], "Моя Сборка (1).zip");
    let mut archive = Archive::open(&downloads.join("Моя Сборка (1).zip")).unwrap();
    let plan = parse(&mut archive).unwrap();
    assert_eq!(plan.info.files, 4);
    let dest = root.join("imported");
    plan.install(&mut archive, &w, &dest).unwrap();
    for f in [
        "kubejs/server_scripts/test.js",
        "scripts/start.zs",
        "mods/backpack.jar",
        "config/recipes.json",
    ] {
        assert!(dest.join(f).is_file());
    }
    for f in [
        "saves",
        "scripts/access.zs",
        "kubejs/server_scripts/danger.exe",
        "kubejs/startup_scripts/password.js",
    ] {
        assert!(!dest.join(f).exists());
    }
}

#[test]
fn saves_from_personal_legacy_zip_are_left_in_original_with_warning() {
    let tmp = tempdir().unwrap();
    let path = tmp.path().join("pack.zip");
    let mut meta = plain();
    meta["worlds"] = json!(true);
    write_zip(
        &path,
        meta,
        &[
            ("saves/island/level.dat", b"world"),
            ("mods/file.jar", b"mod"),
        ],
    );
    let mut ar = Archive::open(&path).unwrap();
    let plan = parse(&mut ar).unwrap();
    assert_eq!(plan.info.files, 1);
    assert!(!plan.info.warnings.is_empty());
    plan.install(&mut ar, &work(tmp.path()), tmp.path())
        .unwrap();
    assert!(!tmp.path().join("saves").exists());
    assert!(tmp.path().join("mods/file.jar").is_file());
}

fn neo_pack(path: &Path, v: u8, pin: &str, corrupt: bool, docs: bool) {
    let source = b"synthetic object";
    let key = hex::encode(Sha256::digest(source));
    let digest = json!({"sha1":hex::encode(Sha1::digest(source)),"sha256":key,"size":source.len()});
    let meta = json!({"format":"BlockHarbor","formatVersion":v,"name":"Test","minecraft":"1.21.1","loader":"neoforge","loaderFiles":true,"loaderVersion":pin});
    let mut loader = json!({"format":1,"loader":"neoforge","minecraft":"1.21.1","loaderVersion":pin,"libraries":[],"installer":digest});
    if docs {
        let mut item = digest;
        item["kind"] = json!("notice");
        item["name"] = json!("LICENSE.txt");
        loader["documents"] = json!([item]);
    }
    let raw = serde_json::to_vec(&loader).unwrap();
    let mut actual = *source;
    if corrupt {
        actual[0] = 0;
    }
    write_zip(
        path,
        meta,
        &[
            (neo::MANIFEST, &raw),
            (&format!("loader-files/objects/{key}"), &actual),
        ],
    );
}

#[test]
fn legacy_neo_v2_v3_verify_objects_and_never_promote_self_attested_cache() {
    let tmp = tempdir().unwrap();
    let path = tmp.path().join("pack.zip");
    for v in [2, 3] {
        for (pin, corrupt, ok) in [
            ("21.1.1", false, true),
            ("21.1.1", true, false),
            ("21.1.268", false, false),
        ] {
            neo_pack(&path, v, pin, corrupt, v == 3);
            let mut ar = Archive::open(&path).unwrap();
            let plan = parse(&mut ar).unwrap();
            let dest = tempdir().unwrap();
            assert_eq!(
                plan.install(&mut ar, &work(tmp.path()), dest.path())
                    .is_ok(),
                ok
            );
            assert!(!tmp.path().join("game").exists());
            assert_eq!(fs::read_dir(dest.path()).unwrap().count(), 0);
        }
        neo_pack(&path, v, "21.1.1", false, v != 3);
        assert!(parse(&mut Archive::open(&path).unwrap()).is_err());
    }
}

#[test]
#[ignore = "uses official NeoForge Maven repository"]
fn live_neoforge_zip_roundtrip_seeds_exact_installer_and_library() {
    let tmp = tempdir().unwrap();
    let src = tmp.path();
    let pin = "21.1.268";
    let p = Profile {
        version: "1.21.1".into(),
        loader: "neoforge".into(),
        loader_version: Some(pin.into()),
        ..profile()
    };
    fs::create_dir_all(src.join("instances").join(&p.id)).unwrap();
    let ctx = crate::Ctx::new(src.join("game")).unwrap();
    let installer=crate::Artifact{
        path:"installers/neoforge-21.1.268.jar".into(),
        sha1:Some("616fbe33217edd12e7a74b0264176efa831a1cdd".into()),
        size:None,
        url:"https://maven.neoforged.net/releases/net/neoforged/neoforge/21.1.268/neoforge-21.1.268-installer.jar".into(),
    };
    ctx.fetch(&installer).unwrap();
    let (_, libs) =
        crate::forge::neoforge_inputs(&p.version, pin, &ctx.root.join(&installer.path)).unwrap();
    let lib = libs
        .values()
        .find(|f| {
            f.url.starts_with("https://maven.neoforged.net/")
                && f.path.extension().is_some_and(|e| e == "jar")
                && f.size.is_some_and(|n| n < MIB)
        })
        .unwrap();
    ctx.fetch(lib).unwrap();
    let out = src.join("out.zip");
    let info = export(&work(src), &p, false, &mut File::create(&out).unwrap()).unwrap();
    assert_eq!(info.files, 2);
    let mut ar = Archive::open(&out).unwrap();
    let plan = parse(&mut ar).unwrap();
    assert!(plan.bundle.is_some());
    let other = tempdir().unwrap();
    let dest = tempdir().unwrap();
    plan.install(&mut ar, &work(other.path()), dest.path())
        .unwrap();
    for file in [&installer, lib] {
        assert!(ctx
            .verified(file, &other.path().join("game").join(&file.path))
            .unwrap());
    }
}
