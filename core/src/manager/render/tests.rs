use super::*;

fn image(fill: u8) -> Vec<u8> {
    let mut raw = vec![];
    let mut encoder = png::Encoder::new(&mut raw, 64, 64);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    let mut writer = encoder.write_header().unwrap();
    writer.write_image_data(&vec![fill; 64 * 64 * 4]).unwrap();
    writer.finish().unwrap();
    normalize(&raw).unwrap()
}

fn sample<'a>(nick: &'a str, png: &'a [u8]) -> Texture<'a> {
    Texture {
        cape: None,
        hd_skin: None,
        hd_cape: None,
        nick,
        png,
        model: Model::Classic,
    }
}
fn show(root: &Path, players: &[Texture<'_>]) -> Result<()> {
    refresh(root, players, |_| Ok(()))
}
fn fresh() -> tempfile::TempDir {
    let dir = tempfile::tempdir().unwrap();
    configure_local(dir.path(), true).unwrap();
    dir
}

#[test]
fn no_provider_no_changes_and_no_existing_config_replacement() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    assert!(!status(root).unwrap());
    update(root, &[sample("Any", b"unknown")]).unwrap();
    configure(root, false).unwrap();
    assert_eq!(fs::read_dir(root).unwrap().count(), 0);
    assert_eq!(configure(root, true).unwrap_err(), PROVIDER);
    files::create(&root.join(CONF), b"my config").unwrap();
    assert!(configure_local(root, true).is_err());
    assert_eq!(fs::read(root.join(CONF)).unwrap(), b"my config");
    assert!(!root.join(STATE).exists());
}

#[test]
fn private_cache_reconciles_nicknames_across_restarts_and_changes() {
    let dir = fresh();
    let root = dir.path();
    let site = root.join(SITE);
    let a = image(42);
    let b = image(255);
    let set = [sample("HarborFriend", &a), sample("GuestPlayer", &a)];
    show(root, &set).unwrap();
    let profile = site.join("HarborFriend.json");
    let last = fs::metadata(&profile).unwrap().modified().unwrap();
    show(root, &set).unwrap();
    assert_eq!(fs::metadata(&profile).unwrap().modified().unwrap(), last);
    assert_eq!(fs::read_dir(site.join("textures")).unwrap().count(), 1);
    let single = Texture {
        cape: None,
        hd_skin: None,
        hd_cape: None,
        nick: "HarborFriend",
        png: &b,
        model: Model::Slim,
    };
    show(root, &[single]).unwrap();
    assert!(!site.join("GuestPlayer.json").exists());
    assert!(!site.join(format!("textures/{}.png", digest(&a))).exists());
    let json: Value = serde_json::from_slice(&fs::read(&profile).unwrap()).unwrap();
    assert_eq!(json["skins"]["slim"], format!("{}.png", digest(&b)));
    update(root, &[]).unwrap();
    assert!(!profile.exists());
    assert_eq!(fs::read_dir(site.join("textures")).unwrap().count(), 0);
    assert!(status(root).unwrap());
    show(root, &set).unwrap();
    configure(root, false).unwrap();
    assert!(!status(root).unwrap());
    assert!(!profile.exists());
    files::check_config(root).unwrap();
    configure_local(root, true).unwrap();
    assert!(status(root).unwrap());
}

#[test]
fn cleanup_reclaims_accessible_files_and_keeps_inventory_for_retry() {
    let dir = fresh();
    let root = dir.path();
    let site = root.join(SITE);
    let a = image(42);
    let b = image(255);
    show(root, &[sample("First", &a), sample("Last", &b)]).unwrap();
    let path = site.join("First.json");
    let original = fs::read(&path).unwrap();
    fs::write(&path, b"external").unwrap();
    assert!(update(root, &[]).is_err());
    assert_eq!(fs::read(&path).unwrap(), b"external");
    assert!(!site.join("Last.json").exists());
    assert_eq!(fs::read_dir(site.join("textures")).unwrap().count(), 0);
    assert_eq!(State::load(root).unwrap().unwrap().players.len(), 2);
    fs::write(&path, original).unwrap();
    update(root, &[]).unwrap();
    assert!(!path.exists());
    assert!(State::load(root).unwrap().unwrap().players.is_empty());
}

#[test]
fn rejects_bogus_nicks_duplicate_aliases_non_png_and_extra_providers() {
    let dir = fresh();
    let root = dir.path();
    let png = image(13);
    for bad in ["..", "../skin", "AUX", "CoM1", "x/y", "X\\Y", "err 👻"] {
        assert!(show(root, &[sample(bad, &png)]).is_err());
    }
    assert!(show(root, &[sample("Harbor", &png), sample("harBOR", &png)]).is_err());
    assert!(show(root, &[sample("Harbor", b"bad")]).is_err());
    // Ten distinct players used to exceed the renderer cap of nine.
    show(
        root,
        &(0..10)
            .map(|i| sample(&"1234567890123456"[i..], &png))
            .collect::<Vec<_>>(),
    )
    .unwrap();
    assert_eq!(State::load(root).unwrap().unwrap().players.len(), 10);
    show(root, &[sample("Harbor", &png)]).unwrap();
    files::create(&root.join("CustomSkinLoader/ExtraList/site.json"), b"{}").unwrap();
    assert!(show(root, &[sample("Harbor", &png)]).is_err());
    assert!(!root.join(SITE).join("Harbor.json").exists());
}

#[test]
fn only_removes_files_matching_last_committed_hash() {
    let dir = fresh();
    let root = dir.path();
    let png = image(88);
    let file = root.join(SITE).join("Harbor.json");
    files::create(&file, b"third party").unwrap();
    let set = [sample("Harbor", &png)];
    assert!(show(root, &set).is_err());
    assert_eq!(fs::read(&file).unwrap(), b"third party");
    fs::remove_file(&file).unwrap();
    show(root, &set).unwrap();
    fs::write(&file, b"external edit").unwrap();
    assert!(show(root, &set).is_err());
    assert!(update(root, &[]).is_err());
    assert_eq!(fs::read(&file).unwrap(), b"external edit");
    assert_eq!(
        fs::read_dir(root.join(SITE).join("textures"))
            .unwrap()
            .count(),
        0
    );
    fs::remove_file(&file).unwrap();
    update(root, &[]).unwrap();
}

#[cfg(unix)]
#[test]
fn stops_at_symlinks_and_hardlinks() {
    let dir = fresh();
    let root = dir.path();
    let elsewhere = tempfile::tempdir().unwrap();
    std::os::unix::fs::symlink(elsewhere.path(), root.join(SITE)).unwrap();
    let png = image(2);
    assert!(show(root, &[sample("Local", &png)]).is_err());
    assert_eq!(fs::read_dir(elsewhere.path()).unwrap().count(), 0);
    fs::remove_file(root.join(SITE)).unwrap();
    show(root, &[sample("Local", &png)]).unwrap();
    let name = root.join(SITE).join("Local.json");
    fs::hard_link(&name, root.join("linked")).unwrap();
    assert!(update(root, &[]).is_err());
    assert!(name.exists());
}

// The default suite tests the Rust representation without dependency on a
// Minecraft installation. To also run the real 15.2 provider, set BH_CSL_JAR
// to the absolute path of the Universal Modrinth artifact MIqTJrm5, and
// BH_CSL_GAME to 1.20.1 or 1.21.1 and BH_CSL_CLASSPATH to its libraries (authlib,
// Gson, Guava, commons-codec/io/lang3, log4j and slf4j). Requires a Java 21 JDK.
// cargo test -p bh_core --lib render::tests::provider_contract -- --nocapture
#[test]
fn provider_contract() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path();
    let a = image(152);
    let b = image(212);
    let set = [
        Texture {
            cape: None,
        hd_skin: None,
        hd_cape: None,
            nick: "HarborFriend",
            png: &a,
            model: Model::Slim,
        },
        sample("GuestPlayer", &b),
    ];
    let jar = std::env::var_os("BH_CSL_JAR");
    if let Some(path) = &jar {
        fs::create_dir(root.join("mods")).unwrap();
        fs::copy(path, root.join("mods/provider.jar")).unwrap();
        configure(root, true).unwrap();
        update(root, &set).unwrap();
    } else {
        configure_local(root, true).unwrap();
        show(root, &set).unwrap();
    }
    for (p, model) in set.iter().zip(["slim", "default"]) {
        let key = digest(p.png);
        let path = root.join(SITE).join(format!("{}.json", p.nick));
        let profile: Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
        assert_eq!(
            profile,
            json!({"username":p.nick,"skins":{(model):format!("{key}.png")}})
        );
        assert_eq!(
            fs::read(root.join(SITE).join(format!("textures/{key}.png"))).unwrap(),
            p.png
        );
    }
    if jar.is_some() {
        real_provider(root, &[digest(&a), digest(&b)]);
    }
    update(root, &[]).unwrap();
    assert_eq!(
        fs::read_dir(root.join(SITE).join("textures"))
            .unwrap()
            .count(),
        0
    );
}

fn real_provider(root: &Path, hashes: &[String; 2]) {
    use std::{io::Read, process::Command};
    let jar = fs::File::open(root.join("mods/provider.jar")).unwrap();
    let mut zip = zip::ZipArchive::new(jar).unwrap();
    let mut common = vec![];
    zip.by_name("META-INF/jar-jar/CustomSkinLoader-Common.jar")
        .unwrap()
        .read_to_end(&mut common)
        .unwrap();
    assert_eq!(
        digest(&common),
        "f3de6ba3fc7975da91f309bef894338d8bfbc24e7269c3a10dd5ba23b0f9c9a2"
    );
    fs::write(root.join("common.jar"), common).unwrap();
    fs::write(root.join("Check.java"), include_str!("Check.java")).unwrap();
    fs::write(root.join("Minecraft.java"), include_str!("Minecraft.java")).unwrap();
    let game = std::env::var("BH_CSL_GAME").unwrap_or_else(|_| "1.20.1".into());
    assert!(matches!(game.as_str(), "1.20.1" | "1.21.1" | "26.1.2"));
    fs::write(root.join("version.json"), json!({"name":game}).to_string()).unwrap();
    let libs = std::env::var_os("BH_CSL_CLASSPATH").unwrap();
    let paths = [root.to_path_buf(), root.join("common.jar")]
        .into_iter()
        .chain(std::env::split_paths(&libs));
    let cp = std::env::join_paths(paths).unwrap();
    let java = || {
        let mut cmd = Command::new("java");
        cmd.current_dir(root).env("CLASSPATH", &cp);
        cmd
    };
    assert!(java()
        .args([
            "-m",
            "jdk.compiler/com.sun.tools.javac.Main",
            "-proc:none",
            "-d",
            ".",
            "Minecraft.java",
            "Check.java"
        ])
        .status()
        .unwrap()
        .success());
    for _ in 0..3 {
        assert!(java().arg("Check").args(hashes).status().unwrap().success());
        preflight(root).unwrap();
    }
}

#[test]
fn failed_launch_checks_clear_only_private_cache() {
    let dir = fresh();
    let root = dir.path();
    let png = image(140);
    let set = [sample("Harbor", &png)];
    show(root, &set).unwrap();
    let profile = root.join(SITE).join("Harbor.json");
    assert!(preflight(root).is_err());
    assert!(!profile.exists());
    show(root, &set).unwrap();
    fs::write(root.join(CONF), b"another profile").unwrap();
    assert!(preflight(root).is_err());
    assert!(!profile.exists());
    assert_eq!(fs::read(root.join(CONF)).unwrap(), b"another profile");
}

#[test]
fn complete_skin_index_roundtrips_with_sixty_four_full_length_names() {
    let dir = fresh();
    let root = dir.path();
    let png = image(77);
    let nicks: Vec<_> = (0..65).map(|n| format!("Player{n:010}")).collect();
    let players: Vec<_> = nicks.iter().map(|n| sample(n, &png)).collect();
    show(root, &players[..64]).unwrap();
    assert_eq!(State::load(root).unwrap().unwrap().players.len(), 64);
    assert_eq!(show(root, &players).unwrap_err(), INVALID);
    show(root, &[]).unwrap();
    assert!(State::load(root).unwrap().unwrap().players.is_empty());
}

#[test]
fn per_player_capes_are_scoped_and_reclaimed_by_both_renderers() {
    let dir = fresh();
    let root = dir.path();
    let png = image(100);
    let mut raw = vec![];
    let mut encoder = png::Encoder::new(&mut raw, 64, 32);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    let mut writer = encoder.write_header().unwrap();
    writer
        .write_image_data(&[9, 78, 211, 250].repeat(2048))
        .unwrap();
    writer.finish().unwrap();
    let cape = normalize(&raw).unwrap();
    let host = || Texture {
        cape: Some(&cape),
        ..sample("MySelf", &png)
    };
    let peer = || sample("OtherGuy", &png);
    let settings = || serde_json::from_slice::<Value>(&fs::read(root.join(CONF)).unwrap()).unwrap();
    assert_eq!(settings()["enableCape"], false);
    show(root, &[host(), peer()]).unwrap();
    assert_eq!(settings()["enableCape"], true);
    let site = root.join(SITE);
    let profile = |nick: &str| {
        serde_json::from_slice::<Value>(&fs::read(site.join(format!("{nick}.json"))).unwrap())
            .unwrap()
    };
    let file = format!("{}.png", digest(&cape));
    assert_eq!(profile("MySelf")["cape"], file);
    assert!(profile("OtherGuy").get("cape").is_none());
    assert_eq!(fs::read(site.join("textures").join(&file)).unwrap(), cape);
    let wearing = || Texture {
        cape: Some(&cape),
        ..peer()
    };
    show(root, &[host(), wearing()]).unwrap();
    assert_eq!(profile("OtherGuy")["cape"], file);
    show(root, &[sample("MySelf", &png), wearing()]).unwrap();
    assert!(profile("MySelf").get("cape").is_none());
    assert_eq!(profile("OtherGuy")["cape"], file);
    legacy_skins(root, &[host(), peer()]).unwrap();
    let frame = fs::read(root.join("skins")).unwrap();
    assert_eq!(&frame[..13], b"BHS1\x02\x06MySelf\x02");
    assert_eq!(&frame[13 + 16384..17 + 16384], &[250, 9, 78, 211]);
    assert_eq!(
        &frame[13 + 16384 + 8192..22 + 16384 + 8192],
        b"\x08OtherGuy"
    );
    legacy_skins(root, &[host(), wearing()]).unwrap();
    let frame = fs::read(root.join("skins")).unwrap();
    assert_eq!(
        &frame[13 + 16384 + 8192..23 + 16384 + 8192],
        b"\x08OtherGuy\x02"
    );
    assert_eq!(frame.len(), 23 + 2 * (16384 + 8192));
    show(root, &[]).unwrap();
    assert!(!site.join("textures").join(file).exists());
    assert_eq!(settings(), local_config());
}
