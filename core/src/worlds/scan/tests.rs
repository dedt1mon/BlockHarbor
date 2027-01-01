use super::*;
use crate::{profiles::Profile, NetworkMode};
use flate2::{write::GzEncoder, Compression};
use std::io::Write;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

pub(super) fn fixture(run: impl FnOnce(&mut Work<'_>, &Path)) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let p = Profile {
        id: "7".repeat(32),
        name: "Тест".into(),
        version: "1.21.1".into(),
        loader: "vanilla".into(),
        loader_version: None,
        favorite: false,
    };
    let root = data.join("instances").join(&p.id);
    fs::create_dir_all(&root).unwrap();
    let mut work = Work {
        history: Default::default(),
        data: &data,
        root: &root,
        p: &p,
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    run(&mut work, &root)
}

const WORLD: &str = "Северный порт 1 🦊";
const TIME: u64 = 1_775_310_009_321;

fn raw_nbt(name: &str) -> Vec<u8> {
    let mut buf = b"\x0a\0\0\x0a\0\x04Data".to_vec();
    buf.extend(b"\x08\0\x09LevelName");
    buf.extend((name.len() as u16).to_be_bytes());
    buf.extend(name.as_bytes());
    buf.extend(b"\x0a\0\x07Version\x08\0\x04Name\0\x061.21.1\0");
    buf.extend(b"\x03\0\x08GameType\0\0\0\0\x01\0\x08hardcore\x01");
    buf.extend(b"\x04\0\x0aLastPlayed");
    buf.extend(TIME.to_be_bytes());
    buf.extend(b"\x07\0\x03Mod\0\0\0\x06\xff\0\x0b\x01\xde\xad\0\0");
    buf
}

fn world_fixture(root: &Path) -> PathBuf {
    let dir = root.join("saves").join(WORLD);
    fs::create_dir_all(dir.join("region")).unwrap();
    let mut gzip = GzEncoder::new(Vec::new(), Compression::default());
    gzip.write_all(&raw_nbt("Мой остров")).unwrap();
    fs::write(dir.join("level.dat"), gzip.finish().unwrap()).unwrap();
    fs::write(dir.join("session.lock"), "☃").unwrap();
    fs::write(dir.join("region/r.0.0.mca"), "chunks").unwrap();
    dir
}

#[test]
fn discovery_uses_unicode_exact_folder_and_reencoded_icon() {
    fixture(|work, root| {
        assert!(list(work).unwrap().is_empty());
        assert!(!root.join("saves").exists());
        let dir = world_fixture(root);
        let mut bytes = Vec::new();
        let mut encoder = png::Encoder::new(&mut bytes, 64, 64);
        encoder.set_color(png::ColorType::Grayscale);
        encoder
            .add_text_chunk("Tag".into(), "hidden!".into())
            .unwrap();
        let mut writer = encoder.write_header().unwrap();
        writer.write_image_data(&[127; 4096]).unwrap();
        writer.finish().unwrap();
        fs::write(dir.join("icon.png"), &bytes).unwrap();
        let w = list(work).unwrap().pop().unwrap();
        assert_eq!(w.folder, WORLD);
        assert_eq!(w.name, "Мой остров");
        assert_eq!(w.version.as_deref(), Some("1.21.1"));
        assert_eq!(w.last_played, TIME);
        assert_eq!(w.mode.as_deref(), Some("Выживание"));
        assert!(w.hardcore && !w.locked && w.warning.is_none());
        assert_eq!(
            w.bytes,
            fs::metadata(dir.join("level.dat")).unwrap().len() + bytes.len() as u64 + 6
        );
        let png = STANDARD
            .decode(
                w.icon
                    .unwrap()
                    .strip_prefix("data:image/png;base64,")
                    .unwrap(),
            )
            .unwrap();
        assert!(!png.windows(7).any(|s| s == b"hidden!"));
        assert_eq!(world(root, WORLD).unwrap(), dir);
        for invalid in [
            "Мой остров",
            "..",
            "a/b",
            "C:",
            "NUL",
            "..\\outside",
            &WORLD.to_uppercase(),
        ] {
            assert!(world(root, invalid).is_err());
        }
    });
}

#[test]
fn stale_or_missing_lock_does_not_prevent_edit_but_an_active_lock_does() {
    fixture(|work, root| {
        let dir = world_fixture(root);
        let lock = dir.join("session.lock");
        let f = File::options().read(true).write(true).open(&lock).unwrap();
        f.try_lock().unwrap();
        assert!(check_idle(&dir).is_err());
        assert!(list(work).unwrap()[0].locked);
        assert!(rename(work, WORLD, "A").is_err());
        assert!(duplicate(work, WORLD, "A").is_err());
        f.unlock().unwrap();
        drop(f);
        check_idle(&dir).unwrap();
        assert_eq!(fs::read_to_string(&lock).unwrap(), "☃");
        fs::remove_file(&lock).unwrap();
        check_idle(&dir).unwrap();
        assert!(!lock.exists());
    });
}

#[test]
fn malformed_level_data_uses_old_metadata_without_writing() {
    fixture(|work, root| {
        let dir = world_fixture(root);
        fs::rename(dir.join("level.dat"), dir.join("level.dat_old")).unwrap();
        let r = list(work).unwrap().pop().unwrap();
        assert!(r.warning.unwrap().contains("level.dat_old"));
        assert_eq!(r.name, "Мой остров");
        assert!(!dir.join("level.dat").exists());
        fs::write(dir.join("level.dat"), b"broken").unwrap();
        fs::write(dir.join("level.dat_old"), b"broken too").unwrap();
        fs::write(dir.join("icon.png"), b"<svg/>").unwrap();
        assert!(rename(work, WORLD, "Новое имя").is_err());
        assert!(duplicate(work, WORLD, "Копия").is_err());
        let w = list(work).unwrap().pop().unwrap();
        assert_eq!(w.name, WORLD);
        assert!(w.icon.is_none() && w.warning.is_some());
        assert_eq!(fs::read(dir.join("level.dat")).unwrap(), b"broken");
    });
}

#[test]
fn rename_preserves_unrelated_nbt_and_duplicate_does_not_change_original() {
    fixture(|work, root| {
        let dir = world_fixture(root);
        let level = dir.join("level.dat");
        for bad in [" ", "x\n", "a\u{202e}b", &"ю".repeat(65)] {
            assert!(rename(work, WORLD, bad).is_err());
        }
        rename(work, WORLD, "Новая гавань").unwrap();
        let original = fs::read(&level).unwrap();
        let mut raw = Vec::new();
        flate2::read::GzDecoder::new(&original[..])
            .read_to_end(&mut raw)
            .unwrap();
        assert_eq!(raw, raw_nbt("Новая гавань"));
        let first = duplicate(work, WORLD, "Море 🌊").unwrap();
        let second = duplicate(work, WORLD, "Море 🌊").unwrap();
        assert_ne!(first, second);
        let clone = world(root, &first).unwrap();
        assert_eq!(
            nbt::read(&clone.join("level.dat")).unwrap().name.as_deref(),
            Some("Море 🌊")
        );
        assert_eq!(fs::read(clone.join("region/r.0.0.mca")).unwrap(), b"chunks");
        assert!(!clone.join("session.lock").exists());
        fs::write(clone.join("region/r.0.0.mca"), b"new").unwrap();
        assert_eq!(fs::read(dir.join("region/r.0.0.mca")).unwrap(), b"chunks");
        assert_eq!(fs::read(level).unwrap(), original);
        assert_eq!(names(root).unwrap().len(), 3);
    });
}

#[test]
fn cancelled_duplicate_leaves_no_partial_world_or_staging() {
    fixture(|work, root| {
        let dir = world_fixture(root);
        let stop = work.stop.clone();
        let cancel = move |_: &str, d: u64, _: u64| {
            if d > 0 {
                stop.store(true, Ordering::Release)
            }
        };
        let interrupted = Work {
            history: work.history.clone(),
            stop: work.stop.clone(),
            root,
            p: work.p,
            data: work.data,
            mode: work.mode,
            stage: &cancel,
        };
        assert!(duplicate(&interrupted, WORLD, "Копия").is_err());
        assert!(dir.is_dir());
        assert_eq!(names(root).unwrap(), [WORLD]);
        assert_eq!(fs::read_dir(root).unwrap().count(), 1);
    });
}

#[cfg(unix)]
#[test]
fn hardlinks_and_symlinks_are_never_cloned_or_edited() {
    use std::os::unix::fs::symlink;
    fixture(|work, root| {
        let dir = world_fixture(root);
        symlink(&dir, root.join("saves/alias")).unwrap();
        assert_eq!(names(root).unwrap(), [WORLD]);
        assert!(world(root, "alias").is_err());
        let link = dir.join("region/link");
        symlink(root, &link).unwrap();
        assert!(duplicate(work, WORLD, "Копия").is_err());
        fs::remove_file(link).unwrap();
        fs::hard_link(dir.join("level.dat"), root.join("other")).unwrap();
        assert!(rename(work, WORLD, "Новое имя").is_err());
        assert!(duplicate(work, WORLD, "Копия").is_err());
        assert_eq!(
            fs::read(dir.join("level.dat")).unwrap(),
            fs::read(root.join("other")).unwrap()
        );
    });
}

fn map_archive(root: &Path, rows: &[(&str, &[u8])]) -> PathBuf {
    use zip::{write::SimpleFileOptions, ZipWriter};
    let path = root.join("example.zip");
    let mut zip = ZipWriter::new(File::create(&path).unwrap());
    for (name, data) in rows {
        zip.start_file(*name, SimpleFileOptions::default()).unwrap();
        zip.write_all(data).unwrap();
    }
    zip.finish().unwrap();
    path
}

#[test]
fn map_import_is_additive_cancellable_and_save_only() {
    fixture(|work, root| {
        let level = raw_nbt("Harbor");
        let zip = map_archive(
            root,
            &[
                ("mods/not.jar", b"no"),
                ("wrap/level.dat", &level),
                ("wrap/session.lock", b"no"),
                ("wrap/shaderpacks/bad.zip", b"no"),
                ("wrap/datapacks/test/pack.mcmeta", b"ok"),
                ("wrap/region/r.0.0.mca", b"region"),
            ],
        );
        for expected in ["Harbor", "Harbor (1)", "Harbor (2)"] {
            assert_eq!(maps::import(work, &zip).unwrap()["folder"], expected);
            let dir = root.join("saves").join(expected);
            assert_eq!(fs::read(dir.join("level.dat")).unwrap(), level);
            assert_eq!(fs::read(dir.join("region/r.0.0.mca")).unwrap(), b"region");
            assert!(dir.join("datapacks/test/pack.mcmeta").is_file());
            assert!(
                !dir.join("session.lock").exists()
                    && !dir.join("shaderpacks").exists()
                    && !root.join("mods").exists()
            );
        }
        work.stop.store(true, Ordering::Release);
        assert!(maps::import(work, &zip).is_err());
        assert_eq!(names(root).unwrap().len(), 3);
        let old = root.join("saves/Harbor");
        let new = root.join("saves/Harbor (1)");
        assert_ne!(save_id(&old).unwrap(), save_id(&new).unwrap());
        fs::write(new.join("region/r.0.0.mca"), b"new").unwrap();
        assert_eq!(fs::read(old.join("region/r.0.0.mca")).unwrap(), b"region");
    })
}

#[test]
fn map_import_refuses_escapes_conflicts_ambiguous_worlds_and_failed_validation() {
    fixture(|work, root| {
        let level = raw_nbt("Залив");
        for rogue in [
            "../bad",
            "C:/file",
            "game/level.dat",
            "LEVEL.DAT",
            "region/AUX.dat",
            "bad\\bad.dat",
            "world:stream",
        ] {
            let zip = map_archive(root, &[("level.dat", &level), (rogue, b"bad")]);
            assert!(maps::import(work, &zip).is_err(), "{rogue}");
        }
        let bad = map_archive(root, &[("level.dat", b"bad"), ("region/r.mca", b"ok")]);
        assert!(maps::import(work, &bad).is_err());
        assert!(names(root).unwrap().is_empty());
        assert!(!root.join("bad").exists());
        assert!(!fs::read_dir(root).unwrap().any(|r| r
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with(".bh-map-")));
    })
}

#[test]
fn maps_accept_only_matching_catalog_ids_and_no_injected_paths() {
    fixture(|work, _| {
        let shelf = maps::library(work).unwrap();
        assert!(shelf["catalog"].as_array().unwrap().len() >= 5);
        assert!(!shelf.to_string().contains("https://"));
        assert!(maps::download(work, "https://invalid").is_err());
        for input in [
            r#"{"action":"downloadMap","project":"OneBlock","url":"file://x"}"#,
            r#"{"action":"importMap","path":"x"}"#,
        ] {
            assert!(serde_json::from_str::<crate::worlds::Op>(input).is_err());
        }
        assert!(crate::worlds::Op::ImportMap { path: None }
            .permitted(true)
            .is_ok());
    })
}

#[test]
fn remote_map_is_verified_prior_to_unpack_and_never_overwrites() {
    use sha1::{Digest, Sha1};
    fixture(|work, root| {
        let level = raw_nbt("Harbor");
        let zip = map_archive(
            root,
            &[
                ("Harbor/level.dat", &level),
                ("Harbor/region/a.mca", b"region"),
                ("Harbor/run.exe", b"no"),
            ],
        );
        let bytes = fs::read(&zip).unwrap();
        let hash: [u8; 20] = Sha1::digest(&bytes).into();
        let size = bytes.len() as u64;
        for (n, h) in [(size + 1, hash), (size, [0; 20])] {
            assert_eq!(
                maps::install_online(work, &zip, "Harbor", n, h, 123, 456).unwrap_err(),
                "CURSE_INTEGRITY"
            );
            assert_eq!(names(root).unwrap().len(), 0);
        }
        let online = || maps::install_online(work, &zip, "Harbor", size, hash, 123, 456);
        let first = online().unwrap();
        assert_eq!(first["curseProject"], 123);
        assert_eq!(first["curseFile"], 456);
        assert_eq!(first["mapKey"], hex::encode(sha2::Sha512::digest(&bytes)));
        assert_eq!(online().unwrap_err(), maps::DUPLICATE);
        assert_eq!(maps::installed_curse(work, 123).unwrap(), vec![456]);
        assert!(maps::installed_curse(work, 124).unwrap().is_empty());
        let rows = maps::library(work).unwrap();
        assert_eq!(rows["worlds"][0]["mapKey"], first["mapKey"]);
        assert_eq!(rows["worlds"][0]["curseFile"], 456);
        for folder in ["Harbor", "Harbor (1)", "Harbor (2)"] {
            let result = if folder == "Harbor" { first.clone() } else { maps::import(work, &zip).unwrap() };
            let dir = root.join("saves").join(folder);
            assert_eq!(result["folder"], folder);
            assert!(dir.join("level.dat").is_file());
            assert!(!dir.join("run.exe").exists());
        }
        fs::rename(root.join("saves/Harbor"), root.join("saves/Renamed")).unwrap();
        assert_eq!(maps::installed_curse(work, 123).unwrap(), vec![456]);
        fs::rename(root.join("saves"), root.join("trash")).unwrap();
        fs::create_dir_all(root.join("saves/Harbor")).unwrap();
        fs::write(root.join("saves/Harbor/level.dat"), &level).unwrap();
        assert!(maps::installed_curse(work, 123).unwrap().is_empty());
        assert_eq!(online().unwrap()["folder"], "Harbor (1)");
    })
}

#[test]
fn catalog_is_independent_of_inaccessible_local_inventory() {
    use crate::worlds::Op;
    fixture(|work, root| {
        fs::write(root.join("saves"), b"not a directory").unwrap();
        assert!(work.read_inventory(Op::InstalledWorlds {}).is_err());
        let op = serde_json::from_str::<Op>(r#"{"action":"mapCatalog"}"#).unwrap();
        assert!(op.permitted(true).is_ok());
        let shelf = work.read_inventory(op).unwrap();
        assert!(shelf["catalog"].as_array().unwrap().len() >= 5);
        assert!(shelf.get("worlds").is_none());
        assert_eq!(fs::read(root.join("saves")).unwrap(), b"not a directory");
    });
}

#[test]
fn visible_map_icons_are_bounded_scoped_and_invalidated() {
    use crate::worlds::Op;
    fixture(|work, root| {
        let dir = world_fixture(root);
        let png = dir.join("icon.png");
        let write = |gray: u8| {
            let mut encoder = png::Encoder::new(File::create(&png).unwrap(), 64, 64);
            encoder.set_color(png::ColorType::Grayscale);
            let mut writer = encoder.write_header().unwrap();
            writer.write_image_data(&[gray; 4096]).unwrap();
            writer.finish().unwrap();
        };
        let load = || {
            let op=serde_json::from_value::<Op>(serde_json::json!({"action":"mapIcons","worlds":[WORLD,WORLD,"missing",WORLD.to_lowercase()]})).unwrap();
            assert!(op.permitted(true).is_ok());
            work.read_inventory(op).unwrap()["icons"].clone()
        };
        assert_eq!(load(), serde_json::json!({}));
        write(90);
        assert!(targets(work).unwrap()[0].icon.is_none());
        let old = load();
        assert_eq!(old.as_object().unwrap().len(), 1);
        assert!(old[WORLD]
            .as_str()
            .unwrap()
            .starts_with("data:image/png;base64,"));
        assert_eq!(load(), old);
        write(170);
        assert_ne!(load()[WORLD], old[WORLD]);
        fs::remove_file(&png).unwrap();
        assert!(load()[WORLD].is_null());
        let src = root.join("source.png");
        fs::write(&src, b"other").unwrap();
        fs::hard_link(src, &png).unwrap();
        assert!(load()[WORLD].is_null());
        for names in [
            vec![],
            vec![WORLD.into(); 21],
            vec!["..".into()],
            vec!["x/../abc".into()],
            vec![".bh-cache".into()],
        ] {
            assert!(map_icons(work, names,96).is_err());
        }
        assert!(
            serde_json::from_str::<Op>(r#"{"action":"mapIcons","worlds":[],"path":"x"}"#).is_err()
        );
    });
}

#[test]
fn map_icon_sizes_are_scoped_and_keep_aspect(){
    fixture(|work,root|{
        let dir=world_fixture(root);
        let mut encoder = png::Encoder::new(File::create(dir.join("icon.png")).unwrap(),384,192);
        encoder.set_color(png::ColorType::Rgba);
        let mut writer = encoder.write_header().unwrap();
        writer.write_image_data(&vec![172;384*192*4]).unwrap();
        writer.finish().unwrap();
        for size in [96,192,256,128,96] {
            let icons = map_icons(work,vec![WORLD.into()],size).unwrap();
            let bytes=STANDARD.decode(icons[WORLD].strip_prefix("data:image/png;base64,").unwrap()).unwrap();
            assert_eq!(&bytes[16..20],&(size as u32).to_be_bytes());
            assert_eq!(&bytes[20..24],&(size as u32/2).to_be_bytes());
        }
        assert!(map_icons(work,vec![WORLD.into()],65535).is_err());
        assert!(map_icons(work,vec![WORLD.into();7],256).is_err());
    });
}
