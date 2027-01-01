use super::*;
use std::path::PathBuf;
use tempfile::tempdir;
fn mock(dir: &Path) {
    fs::create_dir_all(dir).unwrap();
    fs::write(dir.join(ID), OWNED).unwrap();
    fs::write(dir.join("BlockHarbor.exe"), b"v1").unwrap();
    fs::write(dir.join("Uninstall.exe"), b"v1").unwrap();
}

#[test]
fn no_takeover_of_foreign_folders() {
    let t = tempdir().unwrap();
    let dest = t.path().join("Programs").join(DIR);
    for other in [
        t.path().join("Other"),
        t.path().join("BlockHarbor").join(DIR),
        t.path().join("BlockHarbor-4").join(DIR),
        t.path().join("Programs/BlockHarbor 4").join(DIR),
        t.path().join("Programs/BlockHarbor Development").join(DIR),
        t.path().join("BlockHarbor-4-Backups").join(DIR),
        t.path().join("BlockHarbor-Development-D1").join(DIR),
        t.path().join("BlockHarbor-Development-D1-Backups").join(DIR),
        t.path().join("child").join("..").join(DIR),
        PathBuf::from(DIR),
    ] {
        assert!(inspect(&other, true).is_err());
    }
    fs::create_dir_all(&dest).unwrap();
    assert!(inspect(&dest, true).unwrap());
    assert!(inspect(&dest, false).is_err());
    fs::write(dest.join("Uninstall.exe"), b"other").unwrap();
    assert!(inspect(&dest, true).is_err());
    mock(&dest);
    assert!(inspect(&dest, false).unwrap());
    fs::write(dest.join("notes.txt"), b"personal").unwrap();
    assert!(remove(&dest, t.path(), true).is_err());
    assert_eq!(fs::read(dest.join("notes.txt")).unwrap(), b"personal");
}

#[test]
fn new_name_keeps_old_repairs_and_never_uses_legacy_data() {
    let t = tempdir().unwrap();
    let local = t.path();
    let legacy = local.join("BlockHarbor");
    assert_eq!(install(local, &legacy, &local.join("BlockHarbor-4")), Err(PATH));
    assert!(!legacy.exists());
    mock(&legacy);
    assert_eq!(remove(&legacy, local, true), Err(PATH));
    assert!(legacy.join(ID).exists());
    let separate = local.join("Programs/BlockHarbor Development");
    mock(&separate);
    assert_eq!(remove(&separate, local, true), Err(PATH));
    assert!(separate.join(ID).exists());
    let old = local.join("Programs/BlockHarbor 4");
    mock(&old);
    assert!(inspect(&old, true).unwrap());
    remove(&old, local, false).unwrap();
    assert!(!old.exists());
}

#[test]
fn application_only_keeps_worlds_full_removal_excludes_stable() {
    for purge in [false, true] {
        let t = tempdir().unwrap();
        let base = t.path();
        let dest = base.join("Programs").join(DIR);
        let data = base.join("BlockHarbor-4");
        let stable = base.join("BlockHarbor");
        let development = base.join("BlockHarbor-Development-D1");
        let browser = base.join("dev.dedtimon.blockharbor.v4/WebView2");
        mock(&dest);
        for root in [&data, &stable, &browser, &development] {
            fs::create_dir_all(root).unwrap();
            fs::write(root.join("example"), b"keep").unwrap();
        }
        let guard = Manager::setup_lock(&data, false).unwrap();
        assert_eq!(remove(&dest, base, purge), Err(BUSY));
        assert!(dest.exists() && data.exists());
        drop(guard);
        remove(&dest, base, purge).unwrap();
        assert!(!dest.exists());
        assert_eq!(data.join("example").exists(), !purge);
        assert_eq!(browser.join("example").exists(), !purge);
        assert_eq!(fs::read(stable.join("example")).unwrap(), b"keep");
        assert_eq!(fs::read(development.join("example")).unwrap(), b"keep");
    }
}

#[test]
fn invalid_bundle_does_not_replace_program() {
    let t = tempdir().unwrap();
    let dest = t.path().join("Programs").join(DIR);
    mock(&dest);
    fs::write(t.path().join("BlockHarbor.bhupdate"), b"BHUPD1\r\nbad").unwrap();
    assert_eq!(
        install(t.path(), &dest, &t.path().join("BlockHarbor-4")),
        Err(INVALID)
    );
    assert_eq!(
        fs::read(dest.join("BlockHarbor.exe")).unwrap(),
        b"v1"
    );
}

#[test]
fn repair_and_failed_rename_preserve_previous_program() {
    let t = tempdir().unwrap();
    let dest = t.path().join(DIR);
    mock(&dest);
    let next = t.path().join("staging");
    let prev = t.path().join("backup");
    assert_eq!(publish(&next, &dest, &prev), Err(IO));
    assert_eq!(
        fs::read(dest.join("BlockHarbor.exe")).unwrap(),
        b"v1"
    );
    assert!(!prev.exists());
    mock(&next);
    fs::write(next.join("BlockHarbor.exe"), b"v2").unwrap();
    publish(&next, &dest, &prev).unwrap();
    assert_eq!(
        fs::read(dest.join("BlockHarbor.exe")).unwrap(),
        b"v2"
    );
    assert_eq!(
        fs::read(prev.join("BlockHarbor.exe")).unwrap(),
        b"v1"
    );
}

#[cfg(unix)]
#[test]
fn reject_redirected_directory_and_nested_symlink() {
    let t = tempdir().unwrap();
    let base = t.path();
    let dest = base.join("Programs").join(DIR);
    fs::create_dir_all(dest.parent().unwrap()).unwrap();
    let data = base.join("BlockHarbor-4");
    let other = base.join("other");
    mock(&other);
    std::os::unix::fs::symlink(&other, &dest).unwrap();
    assert!(inspect(&dest, true).is_err());
    fs::remove_file(&dest).unwrap();
    mock(&dest);
    fs::create_dir(&data).unwrap();
    std::os::unix::fs::symlink(&other, data.join("link")).unwrap();
    assert_eq!(remove(&dest, base, true), Err(PATH));
    assert!(other.join(ID).exists());
}

#[test]
#[ignore = "set BH_SETUP_FIXTURE to a matching signed package"]
fn signed_setup_roundtrip() {
    let src = PathBuf::from(std::env::var_os("BH_SETUP_FIXTURE").unwrap());
    let t = tempdir().unwrap();
    let base = t.path();
    let dest = base.join("Тест с пробелами").join(DIR);
    let data = base.join("BlockHarbor-4");
    fs::copy(src, base.join("BlockHarbor.bhupdate")).unwrap();
    for x in EXTRAS {
        fs::write(base.join(x), b"test").unwrap();
    }
    let run = || install(base, &dest, &data).unwrap();
    run();
    assert!(bh_core::seasonal::installed_icon(&dest).unwrap().is_some());
    for i in 0..4 {
        assert!(bh_core::seasonal::check_link_icon(&dest, i).unwrap());
    }
    let icon = dest.join(bh_core::seasonal::LINK_ICONS[0]);
    fs::write(&icon, b"custom").unwrap();
    assert!(inspect(&dest, true).is_err());
    assert!(inspect(&dest, false).is_err());
    fs::remove_file(icon).unwrap();
    // Upgrading while SQLite has an exclusive writer must not persist the
    // calendar fallback in place of a previously selected manual season.
    let settings = data.join("settings.sqlite3");
    let db = rusqlite::Connection::open(&settings).unwrap();
    db.execute_batch(
        "CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
         INSERT INTO settings VALUES ('uiSeason','spring');",
    )
    .unwrap();
    let previous = fs::read(&settings).unwrap();
    db.execute_batch("BEGIN EXCLUSIVE").unwrap();
    assert_eq!(preferred_season(&data), None);
    assert_eq!(install(base, &dest, &data), Err(BUSY));
    db.execute_batch("ROLLBACK").unwrap();
    drop(db);
    assert_eq!(fs::read(&settings).unwrap(), previous);
    assert_eq!(preferred_season(&data).as_deref(), Some("spring"));
    run();
    let package = base.join("BlockHarbor.bhupdate");
    maintenance::verify_distribution(&dest, &package).unwrap();
    fs::write(dest.join("WebView2Loader.dll"), b"damage").unwrap();
    assert!(maintenance::verify_distribution(&dest, &package).is_err());
    run();
    assert_eq!(bh_core::seasonal::installed_icon(&dest).unwrap(), Some(1));
    assert_eq!(fs::read(&settings).unwrap(), previous);
    maintenance::verify_distribution(&dest, &package).unwrap();
    remove(&dest, base, false).unwrap();
    assert!(data.exists() && !dest.exists());
}

#[test]
fn installer_season_is_read_only_scoped_and_handles_old_installations() {
    let dir = tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-4");
    assert_eq!(preferred_season(&data), None);
    assert!(!data.exists());
    fs::create_dir(&data).unwrap();
    let db = data.join("settings.sqlite3");
    let connection = rusqlite::Connection::open(&db).unwrap();
    connection
        .execute_batch("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);")
        .unwrap();
    for season in ["spring", "winter", "autumn", "summer", "auto", "tampered"] {
        connection
            .execute(
                "INSERT OR REPLACE INTO settings VALUES ('uiSeason', ?1)",
                [season],
            )
            .unwrap();
        let before = fs::read(&db).unwrap();
        assert_eq!(
            preferred_season(&data).as_deref(),
            bh_core::seasonal::fixed(season).map(|_| season)
        );
        assert_eq!(fs::read(&db).unwrap(), before);
    }
    assert_eq!(preferred_season(&dir.path().join("BlockHarbor")), None);
}

#[test]
#[ignore = "set BH_SETUP_FIXTURE, optional BH_PREVIOUS_SETUP_FIXTURE is the official v4.0.8 .bhupdate"]
fn upgrade_keeps_summer_and_worlds() {
    use bh_core::seasonal::{check_link_icon, installed_icon};
    use std::io::{Read, Seek, SeekFrom, Write};
    let current = PathBuf::from(std::env::var_os("BH_SETUP_FIXTURE").unwrap());
    let previous = std::env::var_os("BH_PREVIOUS_SETUP_FIXTURE").map(PathBuf::from);
    let t = tempdir().unwrap();
    let base = t.path();
    let dest = base.join("Игры на ПК").join(DIR);
    let data = base.join("BlockHarbor-4");
    let world = data.join("instances/one/saves/Мир/level.dat");
    fs::create_dir_all(world.parent().unwrap()).unwrap();
    fs::write(&world, b"world fixture").unwrap();
    // Keep the original bytes of application-independent game and mod preferences.
    let instance = data.join("instances/one");
    fs::create_dir_all(instance.join("config")).unwrap();
    let user_files = [
        (
            "options.txt",
            b"lang:fr_fr\r\nfullscreen:true\r\nkey_key.jump:key.keyboard.p".as_slice(),
        ),
        ("config/preferences.toml", b"distance=17".as_slice()),
        ("optionsshaders.txt", b"shaderPack=Ocean.zip".as_slice()),
        ("servers.dat", b"server list".as_slice()),
    ];
    for (file, bytes) in user_files {
        fs::write(instance.join(file), bytes).unwrap();
    }
    let folder = data.join("skins/0123456789abcdef0123456789abcdef");
    fs::create_dir_all(&folder).unwrap();
    let mut skin = Vec::new();
    let mut encoder = png::Encoder::new(&mut skin, 64, 64);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.write_header().unwrap().write_image_data(&[27, 157, 191, 255].repeat(64 * 64)).unwrap();
    let skin = bh_skin::normalize(&skin).unwrap();
    let id = "fedcba9876543210fedcba9876543210";
    let skin_file = folder.join(format!("{id}.png"));
    let skin_index = folder.join("index-v1.json");
    let index = serde_json::to_vec(&serde_json::json!({
        "active":id,"consent":false,"send":false,"receive":false,
        "items":[{"id":id,"name":"Тест","hash":bh_skin::digest(&skin),"model":"slim","created":1000}]
    })).unwrap();
    fs::write(&skin_file, &skin).unwrap();
    fs::write(&skin_index, &index).unwrap();
    let settings = data.join("settings.sqlite3");
    let db = rusqlite::Connection::open(&settings).unwrap();
    db.execute_batch(
        "CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT);
        INSERT INTO settings VALUES('uiSeason','winter');",
    )
    .unwrap();
    drop(db);
    let package = base.join("BlockHarbor.bhupdate");
    for x in EXTRAS {
        fs::write(base.join(x), b"test").unwrap();
    }
    // The production installer accepts only its own release. Recreate an
    // earlier installation from the exact published, signed v4.0.8 bundle.
    if let Some(path) = previous.as_ref() {
        use base64::{engine::general_purpose::STANDARD, Engine};
        use minisign_verify::{PublicKey, Signature};
        use sha2::{Digest, Sha256};
        let raw = fs::read(path).unwrap();
        assert_eq!(hex::encode(Sha256::digest(&raw)),
            "5f7787dcdd49b96212317c347a7c727082abec2839256ab9fafbd2a73929d19e");
        assert_eq!(&raw[..8], b"BHUPD1\r\n");
        let size = u32::from_be_bytes(raw[8..12].try_into().unwrap()) as usize;
        let (proof, payload) = raw[12..].split_at(size);
        let decode = |bytes: &[u8]| {
            String::from_utf8(STANDARD.decode(std::str::from_utf8(bytes).unwrap().trim()).unwrap()).unwrap()
        };
        let key = PublicKey::decode(&decode(include_bytes!("../../src/maintenance/public.key"))).unwrap();
        let verify = |data: &[u8], sig: &[u8], name: &str| {
            let signature = Signature::decode(&decode(sig)).unwrap();
            key.verify(data, &signature, false).unwrap();
            assert!(signature.trusted_comment().ends_with(&format!("\tfile:{name}\tversion:4.0.8")));
        };
        verify(payload, proof, "payload.zip");
        let mut archive = zip::ZipArchive::new(std::io::Cursor::new(payload)).unwrap();
        assert_eq!(archive.len(), 7);
        mock(&dest);
        for &name in FILES {
            if name != ID && name != bh_core::seasonal::ICON_NAME {
                let mut file = archive.by_name(name).unwrap();
                let mut target = fs::File::create(dest.join(name)).unwrap();
                std::io::copy(&mut file, &mut target).unwrap();
            }
        }
        let manifest = fs::read(dest.join("release.json")).unwrap();
        verify(&manifest, &fs::read(dest.join("release.json.sig")).unwrap(), "release.json");
        let meta: serde_json::Value = serde_json::from_slice(&manifest).unwrap();
        assert_eq!(meta["version"], "4.0.8");
        for entry in meta["files"].as_array().unwrap() {
            let bytes = fs::read(dest.join(entry["name"].as_str().unwrap())).unwrap();
            assert_eq!(entry["size"].as_u64().unwrap(), bytes.len() as u64);
            assert_eq!(entry["sha256"], hex::encode(Sha256::digest(&bytes)));
        }
        for name in EXTRAS {
            fs::copy(base.join(name), dest.join(name)).unwrap();
        }
        bh_core::seasonal::sync_icon(&dest, 0).unwrap();
        bh_core::seasonal::install_link_icons(&dest).unwrap();
        assert!(inspect(&dest, false).is_ok());
    } else {
        fs::copy(&current, &package).unwrap();
        install(base, &dest, &data).unwrap();
    }
    assert_eq!(installed_icon(&dest).unwrap(), Some(0));
    let old_exe = fs::read(dest.join("BlockHarbor.exe")).unwrap();
    let db = rusqlite::Connection::open(&settings).unwrap();
    db.execute_batch("UPDATE settings SET value='summer' WHERE key='uiSeason';")
        .unwrap();
    drop(db);
    let saved = fs::read(&settings).unwrap();
    let journal = data.join("updates/state-400-v1.json");
    fs::create_dir_all(journal.parent().unwrap()).unwrap();
    let disabled = br#"{"schema":1,"base":"3.1.0","channel":"beta","automatic":false,"active":{"version":"3.1.0","id":null},"previous":null,"pending":null,"attempts":0,"notice":null}"#;
    fs::write(&journal, disabled).unwrap();
    let check_profile = || {
        assert_eq!(fs::read(&settings).unwrap(), saved);
        assert_eq!(fs::read(&journal).unwrap(), disabled);
        assert_eq!(fs::read(&world).unwrap(), b"world fixture");
        assert_eq!(fs::read(&skin_file).unwrap(), skin);
        assert_eq!(fs::read(&skin_index).unwrap(), index);
        for (file, bytes) in user_files {
            assert_eq!(fs::read(instance.join(file)).unwrap(), bytes);
        }
    };

    let assert_rejected = || {
        assert_eq!(install(base, &dest, &data), Err(INVALID));
        assert!(old_exe == fs::read(dest.join("BlockHarbor.exe")).unwrap());
        assert_eq!(installed_icon(&dest).unwrap(), Some(0));
        check_profile();
    };
    // First simulate an interrupted copy of the incoming package.
    let mut prefix = [0; 1024];
    fs::File::open(&current)
        .unwrap()
        .read_exact(&mut prefix)
        .unwrap();
    fs::write(&package, prefix).unwrap();
    assert_rejected();
    // Then corrupt one byte in a full-sized disposable copy. Its header,
    // declared length and signature are still those of the intact package.
    let len = fs::copy(&current, &package).unwrap();
    {
        let mut copy = fs::File::options()
            .read(true)
            .write(true)
            .open(&package)
            .unwrap();
        copy.seek(SeekFrom::Start(len / 2)).unwrap();
        let mut byte = [0];
        copy.read_exact(&mut byte).unwrap();
        copy.seek(SeekFrom::Current(-1)).unwrap();
        copy.write_all(&[byte[0] ^ 1]).unwrap();
        assert_eq!(copy.metadata().unwrap().len(), len);
    }
    assert_rejected();
    // Recovery uses the original package, the same directory and the same data.
    fs::copy(&current, &package).unwrap();
    install(base, &dest, &data).unwrap();
    if previous.is_some() {
        assert!(old_exe != fs::read(dest.join("BlockHarbor.exe")).unwrap());
    }
    maintenance::verify_distribution(&dest, &package).unwrap();
    assert_eq!(installed_icon(&dest).unwrap(), Some(2));
    for i in 0..4 {
        assert!(check_link_icon(&dest, i).unwrap());
    }
    check_profile();
}

#[test]
fn legacy_handoff_checks_owner_and_backup_before_switching_only_the_program() {
    use sha2::{Digest, Sha256};
    let temp = tempdir().unwrap();
    let local = temp.path();
    let old = local.join("Программы с пробелами/BlockHarbor");
    let new = local.join("Игры на диске F").join(DIR);
    let worker = local.join("worker.exe");
    let exe = old.join(legacy::APP);
    let original = b"example-v301";
    let digest = hex::encode(Sha256::digest(original));
    let expected = (original.len() as u64, digest.as_str());
    let saved = local.join("BlockHarbor/updates/rollback/BlockHarbor-3.0.1.exe");
    let world = local.join("BlockHarbor/instances/old/saves/myworld/level.dat");
    fs::create_dir_all(world.parent().unwrap()).unwrap();
    fs::write(&world, b"my world").unwrap();
    fs::create_dir_all(&old).unwrap();
    fs::write(&exe, original).unwrap();
    fs::write(old.join("Uninstall.exe"), b"keep").unwrap();
    fs::write(&worker, b"forwarder").unwrap();
    assert_eq!(legacy::prepare(&old, &new, local, legacy::V301), Err(INVALID));
    assert!(!saved.exists());
    legacy::prepare(&old, &new, local, expected).unwrap();
    assert_eq!(fs::read(&saved).unwrap(), original);
    assert!(legacy::activate(&old, &new, local, &worker, expected).is_err());
    mock(&new);
    assert!(legacy::target(&new).is_err());
    for name in ["release.json", "release.json.sig"] {
        fs::write(new.join(name), b"v4").unwrap();
    }
    fs::write(&saved, b"wrong backup").unwrap();
    assert_eq!(legacy::activate(&old, &new, local, &worker, expected), Err(INVALID));
    assert_eq!(fs::read(&saved).unwrap(), b"wrong backup");
    assert_eq!(fs::read(&exe).unwrap(), original);
    fs::write(&saved, original).unwrap();
    fs::write(&exe, b"changed-v301").unwrap();
    assert_eq!(legacy::activate(&old, &new, local, &worker, expected), Err(INVALID));
    assert_eq!(fs::read(&exe).unwrap(), b"changed-v301");
    fs::write(&exe, original).unwrap();
    legacy::activate(&old, &new, local, &worker, expected).unwrap();
    assert_eq!(fs::read(&exe).unwrap(), b"forwarder");
    assert_eq!(fs::read(old.join("Uninstall.exe")).unwrap(), b"keep");
    assert_eq!(fs::read(&saved).unwrap(), original);
    assert_eq!(fs::read(&world).unwrap(), b"my world");
    assert_eq!(legacy::target(&new).unwrap(), new.join(legacy::APP));
    assert_eq!(legacy::prepare(&old, &new, local, expected), Err(INVALID));
}

#[test]
fn legacy_never_overwrites_a_program_within_either_data_tree() {
    use sha2::{Digest, Sha256};
    let temp = tempdir().unwrap();
    let local = temp.path();
    let new = local.join("Programs").join(DIR);
    let digest = hex::encode(Sha256::digest(b"test"));
    for sub in [
        "BlockHarbor", "BlockHarbor-4", "Programs/BlockHarbor", "Programs/BlockHarbor 4",
        "BlockHarbor-4-Backups", "BlockHarbor-Development-D1", "BlockHarbor-Development-D1-Backups",
        "Programs/BlockHarbor Development",
    ] {
        let old = local.join(sub).join("nested program");
        fs::create_dir_all(&old).unwrap();
        let exe = old.join(legacy::APP);
        fs::write(&exe, b"test").unwrap();
        assert_eq!(legacy::prepare(&old, &new, local, (4, &digest)), Err(PATH));
        assert_eq!(fs::read(&exe).unwrap(), b"test");
    }
}

#[test]
fn legacy_default_location_is_only_for_the_exact_stock_handoff() {
    use sha2::{Digest, Sha256};
    let temp = tempdir().unwrap();
    let local = temp.path();
    let old = local.join("Programs/BlockHarbor");
    let new = local.join("Programs/DedTimon/BlockHarbor");
    fs::create_dir_all(&old).unwrap();
    let exe = old.join(legacy::APP);
    fs::write(&exe, b"test").unwrap();
    fs::write(old.join("Uninstall.exe"), b"keep").unwrap();
    assert_eq!(legacy::default_301_handoff(&old, &new, local), Ok(()));
    assert_eq!(legacy::prepare(&old, &new, local, legacy::V301), Err(INVALID));
    let digest = hex::encode(Sha256::digest(b"test"));
    assert_eq!(legacy::prepare(&old, &new, local, (4, &digest)), Err(PATH));
    for wrong in [old.clone(), old.join(DIR), local.join("Programs/Other/BlockHarbor")] {
        assert_eq!(legacy::default_301_handoff(&old, &wrong, local), Err(PATH));
    }
    assert_eq!(legacy::default_301_handoff(&old.join("nested"), &new, local), Err(PATH));
    for marker in [ID, "release.json", "release.json.sig"] {
        fs::write(old.join(marker), b"keep").unwrap();
        assert_eq!(legacy::default_301_handoff(&old, &new, local), Err(PATH));
        fs::remove_file(old.join(marker)).unwrap();
    }
    assert_eq!(fs::read(&exe).unwrap(), b"test");
    assert!(!local.join("BlockHarbor/updates/rollback/BlockHarbor-3.0.1.exe").exists());
    assert!(!new.exists());
}

#[test]
#[ignore = "set BH_V301_EXE to the official v3.0.1 BlockHarbor.exe"]
fn legacy_stock_default_path_preserves_backup_and_switches_only_the_executable() {
    let source = PathBuf::from(std::env::var_os("BH_V301_EXE").unwrap());
    let temp = tempdir().unwrap();
    let local = temp.path();
    let old = local.join("Programs/BlockHarbor");
    let new = local.join("Programs/DedTimon/BlockHarbor");
    let exe = old.join(legacy::APP);
    let backup = local.join("BlockHarbor/updates/rollback/BlockHarbor-3.0.1.exe");
    let worker = local.join("worker.exe");
    fs::create_dir_all(&old).unwrap();
    fs::copy(&source, &exe).unwrap();
    fs::write(old.join("Uninstall.exe"), b"keep").unwrap();
    fs::write(&worker, b"forwarder").unwrap();
    assert_eq!(legacy::prepare(&old, &old, local, legacy::V301), Err(PATH));
    fs::write(old.join(ID), OWNED).unwrap();
    assert_eq!(legacy::prepare(&old, &new, local, legacy::V301), Err(PATH));
    assert!(!backup.exists());
    fs::remove_file(old.join(ID)).unwrap();
    legacy::prepare(&old, &new, local, legacy::V301).unwrap();
    mock(&new);
    for marker in ["release.json", "release.json.sig"] {
        fs::write(new.join(marker), b"fixture").unwrap();
    }
    // A v4 marker added between the two installer phases must stop activation.
    fs::write(old.join("release.json"), b"keep").unwrap();
    assert_eq!(legacy::activate(&old, &new, local, &worker, legacy::V301), Err(PATH));
    fs::remove_file(old.join("release.json")).unwrap();
    legacy::activate(&old, &new, local, &worker, legacy::V301).unwrap();
    assert_eq!(fs::read(&exe).unwrap(), b"forwarder");
    assert_eq!(fs::read(old.join("Uninstall.exe")).unwrap(), b"keep");
    assert_eq!(fs::read(new.join(legacy::APP)).unwrap(), b"v1");
    assert!(fs::read(&backup).unwrap() == fs::read(&source).unwrap());
}
