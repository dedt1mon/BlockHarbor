use super::*;
use serde_json::json;

fn profile() -> Profile {
    Profile {
        id: "1234567890abcdef1234567890abcdef".into(),
        name: "Join".into(),
        version: "1.20.1".into(),
        loader: "fabric".into(),
        loader_version: Some("0.16.0".into()),
        favorite: false,
    }
}
fn manifest() -> Manifest {
    serde_json::from_value(json!({
        "format":"blockharbor.sync","formatVersion":1,
        "game":{"minecraft":"1.20.1","loader":"fabric","loaderVersion":"0.16.0"},
        "policy":{"extraMods":"strict"},"files":[]
    }))
    .unwrap()
}
fn prepared(dir: &Path) -> integrity::Prepared {
    integrity::Prepared {
        java: PathBuf::new(),
        major: 17,
        dir: dir.to_owned(),
        quick_play: true,
        plan: crate::launch_plan::Plan {
            args: vec!["Minecraft".into()],
            files: vec![],
        },
    }
}
fn pending(data: &Path, p: &Profile) -> Pending {
    Pending::new(
        data,
        p,
        target("play.example.com:25565").unwrap(),
        legacy_game(&p.version),
        manifest(),
    )
    .unwrap()
}

#[test]
fn explicit_server_only_and_one_argument() {
    for s in [
        "",
        "http://host.com",
        "https://host.com/",
        "play.example.org?x=y",
        "play.example.org ",
        "\tserver.net",
        "play.example.com:0",
        "a.example.net:-1",
        "a.example.net:65536",
        "foo.example.org:",
        "localhost",
        "play.example.com\n--accessToken",
        "--gameDir",
        "127.0.0.1:42",
        "127.1",
        "0x7f.0x1",
        "10.1.1.1:5",
        "[::1]",
        "[::ffff:127.0.0.1]:123",
        "255.255.255.255",
        "10.1.1.1#user",
        "news.local",
        "a..com",
        "foo:bar@site.net",
        "foo.server.org:123:456",
        "0.0.0.0",
    ] {
        assert!(target(s).is_err(), "{s:?}");
    }
    assert_eq!(target("Example.ORG:01234").unwrap(), "example.org:1234");
    assert_eq!(target("play.example.com").unwrap(), "play.example.com");
    assert_eq!(
        target("[2606:4700:4700::1111]:10").unwrap(),
        "[2606:4700:4700::1111]:10"
    );
    assert_eq!(target("8.8.8.8:25565").unwrap(), "8.8.8.8:25565");
    assert!(serde_json::from_value::<JoinRequest>(
        json!({"address":"server.example.net","token":"x","extra":["anything"]})
    )
    .is_err());
}

#[test]
fn quick_play_uses_verified_feature_and_does_not_replace_an_existing_target() {
    let catalog: serde_json::Value =
        serde_json::from_slice(include_bytes!("../../mojang.json")).unwrap();
    for (version, expected) in [
        ("1.19.4", false),
        ("1.20", true),
        ("1.20.1", true),
        ("1.21.1", true),
        ("26.1.2", true),
    ] {
        let entry = catalog["versions"]
            .as_array()
            .unwrap()
            .iter()
            .find(|e| e["id"] == version)
            .unwrap();
        let data = crate::bundled::lookup(&crate::Artifact {
            url: String::new(),
            path: format!("versions/{version}/{version}.json").into(),
            sha1: Some(entry["sha1"].as_str().unwrap().to_string()),
            size: None,
        })
        .unwrap();
        let base = serde_json::from_slice(&data).unwrap();
        assert_eq!(supports_quick_play(&base), expected, "{version}");
    }
    assert!(!supports_quick_play(
        &json!({"arguments":{"game":["--server","example.com"]}})
    ));
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    let p = profile();
    let mut game = prepared(data);
    let intent = pending(data, &p);
    let record = read_record(&data.join(RECORD)).unwrap();
    assert_eq!(record.instance, p.id);
    assert_eq!(record.manifest_sha512, fingerprint(&manifest()).unwrap());
    assert!(record.expires_at <= time().unwrap() + 900);
    intent.consume(&p, &mut game).unwrap();
    assert_eq!(
        game.plan.args,
        [
            "Minecraft",
            "--quickPlayMultiplayer",
            "play.example.com:25565"
        ]
    );
    assert!(!data.join(RECORD).exists());
    assert!(!data.join("servers.dat").exists());
    assert!(pending(data, &p).consume(&p, &mut game).is_err());
    game = prepared(data);
    game.quick_play = false;
    assert!(pending(data, &p).consume(&p, &mut game).is_err());
    assert!(!data.join("servers.dat").exists());
}

#[test]
fn stale_changed_or_interrupted_join_can_never_start_a_game() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    let p = profile();
    let mut game = prepared(data);
    let mut intent = pending(data, &p);
    let mut other = p.clone();
    other.id = "0".repeat(32);
    assert!(intent.validate(&other).is_err());
    intent.manifest.as_mut().unwrap().game.loader = "forge".into();
    assert!(intent.consume(&p, &mut game).is_err());
    assert!(!data.join(RECORD).exists());
    let mut intent = pending(data, &p);
    intent.issued -= TTL;
    assert!(intent.consume(&p, &mut game).is_err());
    let intent = pending(data, &p);
    let mut changed = read_record(&intent.path).unwrap();
    changed.target = "someone.example.com".into();
    fs::write(&intent.path, serde_json::to_vec(&changed).unwrap()).unwrap();
    assert!(intent.consume(&p, &mut game).is_err());
    assert!(data.join(RECORD).exists());
    discard_interrupted(data);
    assert!(!data.join(RECORD).exists());
    let intent = pending(data, &p);
    discard_interrupted(data);
    assert!(intent.consume(&p, &mut game).is_err());
    fs::write(data.join(RECORD), "user file").unwrap();
    discard_interrupted(data);
    assert!(Pending::new(data, &p, "play.example.com".into(), false, manifest()).is_err());
    assert_eq!(fs::read(data.join(RECORD)).unwrap(), b"user file");
    assert_eq!(game.plan.args, ["Minecraft"]);
}

#[test]
fn legacy_user_consent_adds_once_with_backup_and_preserves_every_previous_byte() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    let mut p = profile();
    p.version = "1.19.4".into();
    let mut game = prepared(data);
    game.quick_play = false;
    let path = data.join("servers.dat");
    assert!(
        Pending::new(data, &p, "play.example.com".into(), false, manifest())
            .unwrap()
            .consume(&p, &mut game)
            .is_err()
    );
    assert!(!path.exists());
    let mut old = b"\x0a\0\0\x09\0\x07servers\x0a\0\0\0\x01".to_vec();
    old.extend(b"\x08\0\x04name\0\x02ab\x08\0\x02ip\0\x0bfoo.bar.com\x01\0\x04hide\x01\0\0");
    fs::write(&path, &old).unwrap();
    pending(data, &p).consume(&p, &mut game).unwrap();
    let new = fs::read(&path).unwrap();
    assert_eq!(&new[18..old.len() - 1], &old[18..old.len() - 1]);
    let backup = fs::read_dir(data.join(".bh/server-list-backups"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    assert_eq!(fs::read(backup).unwrap(), old);
    legacy::add(data, "play.example.com").unwrap();
    assert_eq!(fs::read(&path).unwrap(), new);
    assert_eq!(game.plan.args, ["Minecraft"]);
    fs::remove_file(&path).unwrap();
    legacy::add(data, "fresh.example.org").unwrap();
    let first = fs::read(&path).unwrap();
    legacy::add(data, "fresh.example.org:25565").unwrap();
    assert_eq!(fs::read(&path).unwrap(), first);
    for end in 0..first.len() {
        fs::write(&path, &first[..end]).unwrap();
        assert!(legacy::add(data, "test.example.com").is_err());
        assert_eq!(fs::read(&path).unwrap(), &first[..end]);
    }
    fs::hard_link(&path, data.join("link")).unwrap();
    assert!(legacy::add(data, "test.example.com").is_err());
}

#[test]
fn active_installed_profile_rechecks_guest_manifest_after_diagnostics_and_before_spawn() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let lib = m
        .library(Some(Op::Create {
            optimize: true,
            name: "Join".into(),
            version: "1.20.1".into(),
            loader: "fabric".into(),
            loader_version: None,
        }))
        .unwrap();
    let p = profiles::get(&data, &lib.active).unwrap();
    assert_eq!(p.loader, "fabric");
    let installed = super::super::Receipt {
        id: p.id.clone(),
        game: p.version.clone(),
        loader: p.loader.clone(),
        pin: Some("0.16.0".into()),
        target: "fabric-1.20.1".into(),
        java: "runtime/java/bin/java.exe".into(),
        java_major: 17,
        complete: true,
    };
    save(&marker(&data, &p, false), &installed).unwrap();
    let ctx = Ctx::new(data.join("game")).unwrap();
    let op = crate::mods::Op::SyncLoad {
        kind: "text".into(),
        value: serde_json::to_string(&manifest()).unwrap(),
    };
    let result = m.mods(&p.id, op).unwrap();
    assert_eq!(result["plan"]["allowed"], true);
    let request = || JoinRequest {
        coop: false,
        address: "play.example.com".into(),
        token: result["token"].as_str().unwrap().into(),
        legacy: false,
    };
    m.check_launch(&p, None).unwrap();
    let mut intent = m.begin_join(&ctx, &p, request()).unwrap();
    assert!(m.begin_join(&ctx, &p, request()).is_err());
    m.check_join(&ctx, &p, &mut intent).unwrap();
    let mods = data.join("instances").join(&p.id).join("mods");
    fs::create_dir_all(&mods).unwrap();
    fs::write(mods.join("user.jar"), b"new file").unwrap();
    assert!(m.check_join(&ctx, &p, &mut intent).is_err());
    drop(intent);
    assert!(!data.join(RECORD).exists());
}

fn room(port: u16, loader: &str) -> coop::Target {
    coop::Target {
        port,
        lobby: "109775241012345678".into(),
        manifest: (loader != "vanilla").then(manifest),
    }
}

#[test]
fn tunnel_requires_fresh_binding_and_never_uses_ipc_address_or_saved_intent() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let ctx = Ctx::new(data.join("game")).unwrap();
    let p = profile();
    for req in [
        json!({"coop":true,"token":"fresh","address":"127.0.0.1:42"}),
        json!({"coop":true,"token":"fresh","address":"server.example.com"}),
        json!({"coop":true,"token":"","address":""}),
        json!({"coop":true,"token":"no-active-session","address":""}),
        json!({"token":"fresh","address":"127.0.0.1:42"}),
    ] {
        let request = serde_json::from_value(req).unwrap();
        assert!(m.begin_join(&ctx, &p, request).is_err());
    }
    assert!(serde_json::from_value::<JoinRequest>(
        json!({"coop":true,"token":"fresh","port":4242})
    )
    .is_err());
    let mut game = prepared(&data);
    let intent =
        Pending::from_session(&data, &p, "secret-capability".into(), room(45678, "fabric"))
            .unwrap();
    let receipt = read_record(&data.join(RECORD)).unwrap();
    assert_eq!(receipt.lobby.unwrap(), "109775241012345678");
    assert_eq!(receipt.manifest_sha512, fingerprint(&manifest()).unwrap());
    assert!(!fs::read_to_string(data.join(RECORD))
        .unwrap()
        .contains("secret-capability"));
    assert!(intent.consume(&p, &mut game).is_err());
    assert_eq!(game.plan.args, ["Minecraft"]);
    assert!(!data.join(RECORD).exists());
    for bad in [room(0, "fabric"), room(40010, "vanilla")] {
        assert!(Pending::from_session(&data, &p, "test".into(), bad).is_err());
    }
}

#[test]
fn changing_tunnel_identity_or_manifest_invalidates_launch_even_with_connected_socket() {
    let dir = tempfile::tempdir().unwrap();
    let p = profile();
    let original = room(45555, "fabric");
    let mut intent = Pending::from_session(
        dir.path(),
        &p,
        "session".into(),
        room(original.port, "fabric"),
    )
    .unwrap();
    let mut new_lobby = room(original.port, "fabric");
    new_lobby.lobby.push('5');
    let mut changed = room(original.port, "fabric");
    changed.manifest.as_mut().unwrap().game.loader_version = "0.16.1".into();
    let mut game = prepared(dir.path());
    for bad in [
        room(45556, "fabric"),
        new_lobby,
        changed,
        room(original.port, "vanilla"),
    ] {
        let tunnel = intent.tunnel.as_mut().unwrap();
        tunnel.recheck(&original, intent.manifest.as_ref()).unwrap();
        assert!(tunnel.recheck(&bad, intent.manifest.as_ref()).is_err());
        assert!(tunnel.require_verified().is_err());
    }
    assert_eq!(game.plan.args, ["Minecraft"]);
    assert!(intent.consume(&p, &mut game).is_err());
    assert!(!dir.path().join(RECORD).exists());
}

#[test]
fn local_steam_guest_uses_the_lan_list_and_still_requires_approval() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path();
    for loader in ["forge", "fabric", "vanilla"] {
        for version in ["1.20.1", "1.19.4"] {
            let mut p = profile();
            p.loader = loader.into();
            p.loader_version = match loader {
                "vanilla" => None,
                "forge" => Some("47.2.0".into()),
                _ => p.loader_version,
            };
            p.version = version.into();
            let remote = || {
                let mut target = room(54321, loader);
                if let Some(m) = &mut target.manifest {
                    m.game.minecraft = version.into();
                    m.game.loader = loader.into();
                    m.game.loader_version = p.loader_version.clone().unwrap();
                }
                target
            };
            let fresh = || Pending::from_session(data, &p, "join".into(), remote()).unwrap();
            let mut game = prepared(data);
            game.quick_play = version == "1.20.1";
            assert!(fresh().consume(&p, &mut game).is_err());
            let mut pending = fresh();
            pending
                .tunnel
                .as_mut()
                .unwrap()
                .recheck(&remote(), pending.manifest.as_ref())
                .unwrap();
            pending.consume(&p, &mut game).unwrap();
            assert_eq!(game.plan.args, ["Minecraft"]);
            assert!(!data.join("servers.dat").exists());
            assert!(!data.join(RECORD).exists());
        }
    }
}

#[test]
fn vanilla_18_host_and_guest_use_same_lan_patch() {
    let dir = tempfile::tempdir().unwrap();
    let mut p = profile();
    p.loader = "vanilla".into();
    p.loader_version = None;
    p.version = "1.8".into();
    let mut pending =
        Pending::from_session(dir.path(), &p, "join".into(), room(54321, "vanilla")).unwrap();
    let choose = |profile: &Profile| lan_client(profile, true, Some(&pending));
    let runtime = choose(&p).unwrap();
    let host = lan_client(&p, true, None).unwrap();
    assert_eq!(host, runtime);
    assert!(lan_client(&p, false, None).is_none());
    assert_eq!(lan_client(&p, false, Some(&pending)), Some(runtime.clone()));
    known(&host.version).unwrap();
    assert_eq!(runtime.version, "1.8.9");
    assert_eq!(runtime.id, p.id);
    assert_eq!(p.version, "1.8");
    for v in ["1.8.1", "1.8.9", "1.18", "1.20.1"] {
        assert!(choose(&Profile {
            version: v.into(),
            ..p.clone()
        })
        .is_none());
    }
    for loader in ["forge", "fabric", "neoforge"] {
        assert!(choose(&Profile {
            loader: loader.into(),
            ..p.clone()
        })
        .is_none());
    }
    assert!(choose(&Profile {
        id: "other".into(),
        ..p.clone()
    })
    .is_none());
    let remote = room(54321, "vanilla");
    pending
        .tunnel
        .as_mut()
        .unwrap()
        .recheck(&remote, None)
        .unwrap();
    let mut game = prepared(dir.path());
    pending.consume(&p, &mut game).unwrap();
    assert_eq!(game.plan.args, ["Minecraft"]);
    assert!(!dir.path().join("servers.dat").exists());
    let ordinary =
        Pending::new(dir.path(), &p, "play.example.org".into(), true, manifest()).unwrap();
    assert!(lan_client(&p, true, Some(&ordinary)).is_none());
}
