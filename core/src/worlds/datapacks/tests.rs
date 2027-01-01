use super::*;
use crate::{profiles::Profile, NetworkMode};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

const NAME: &str = "Мой мир";
const SECOND: &str = "Другая карта";
const META: &str = r#"{"pack":{"description":{"text":"Лес","extra":[{"text":" и горы","color":"green"}]},"pack_format":48}}"#;
const DATA: &str = "data/trees/worldgen/biome/forest.json";

fn fixture(f: impl FnOnce(&Work<'_>, &Path)) {
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path();
    let root = data.join("instances/test");
    for name in [NAME, SECOND] {
        let dir = root.join("saves").join(name);
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("level.dat"), b"level").unwrap();
    }
    let p = Profile {
        id: "test".into(),
        name: "Профиль".into(),
        version: "1.21.1".into(),
        loader: "neoforge".into(),
        loader_version: None,
        favorite: false,
    };
    let work = Work {
        history: Default::default(),
        data,
        root: &root,
        p: &p,
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    let source = data.join("Снег.ZIP");
    archive_file(&source, &[("pack.mcmeta", META), (DATA, "{}")]);
    f(&work, &source);
}

fn archive_file(path: &Path, entries: &[(&str, &str)]) {
    let mut writer = ZipWriter::new(File::create(path).unwrap());
    for (name, body) in entries {
        writer
            .start_file(
                *name,
                SimpleFileOptions::default().compression_method(CompressionMethod::Stored),
            )
            .unwrap();
        writer.write_all(body.as_bytes()).unwrap();
    }
    writer.finish().unwrap();
}

fn parse(fields: &str, game: &str) -> Result<String> {
    let json = format!(r#"{{"pack":{{"description":"ok",{fields}}}}}"#);
    metadata::parse(json.as_bytes(), game).map(|p| p.format)
}

#[test]
fn legacy_versions_and_supported_ranges() {
    for (version, format) in [
        ("1.19.3", 10),
        ("1.20.1", 15),
        ("1.20.2", 18),
        ("1.21.1", 48),
    ] {
        let single = format!(r#""pack_format":{format}"#);
        assert_eq!(parse(&single, version).unwrap(), format.to_string());
    }
    let range = r#""pack_format":18, "supported_formats":[15,48]"#;
    assert_eq!(parse(range, "1.21.1").unwrap(), "15–48");
    // 1.20.1 predates supported_formats and reads pack_format only.
    assert!(parse(range, "1.20.1").is_err());
    let object = r#""pack_format":48, "supported_formats":{"min_inclusive":18,"max_inclusive":48}"#;
    assert_eq!(parse(object, "1.20.2").unwrap(), "18–48");
    assert!(parse(object, "1.21.2").is_err());
    assert!(parse(object, "snapshot").is_err());
    assert!(parse(r#""pack_format":48,"supported_formats":[18,30]"#, "1.20.2").is_err());
}

#[test]
fn major_minor_bounds_are_inclusive() {
    for (version, major, minor) in [
        ("1.21.11", 94, 1),
        ("26.1.2", 101, 1),
        ("26.2", 107, 1),
        ("26.3", 121, 0),
        ("26.4.1", 129, 0),
    ] {
        let fields = format!(r#""min_format":[{major},{minor}], "max_format":[{major},{minor}]"#);
        assert_eq!(parse(&fields, version).unwrap(), format!("{major}.{minor}"));
    }
    assert!(parse(r#""min_format":[101],"max_format":101"#, "26.1.2").is_ok());
    assert!(parse(r#""min_format":101,"max_format":[101,0]"#, "26.1.2").is_err());
    assert!(parse(r#""min_format":[101,2],"max_format":[101,1]"#, "26.1.2").is_err());
    assert!(parse(r#""pack_format":101"#, "26.1.2").is_err());
    let mixed = r#""pack_format":48,"supported_formats":[48,81],"min_format":48,"max_format":101"#;
    assert!(parse(mixed, "26.1.2").is_ok());
    assert!(parse(mixed, "1.21.1").is_ok());
    assert!(parse(r#""min_format":48,"max_format":101"#, "26.1.2").is_err());
}

#[test]
fn malformed_metadata_is_rejected() {
    for meta in [
        r#"{"pack":{"description":"ok","pack_format":15,"pack_format":48}}"#,
        r#"{"pack":{"description":{"text":"abc","text":"def"},"pack_format":48}}"#,
        r#"{"pack":{"description":{"text":"abc","extra":[{"text":"def","clickEvent":{}}]},"pack_format":48}}"#,
        r#"{"pack":{"description":"ok","pack_format":true}}"#,
        r#"{"pack":{"description":"ok","pack_format":48,"supported_formats":[48,47]}}"#,
        r#"{"pack":{"description":"ok","pack_format":48,"max_format":49}}"#,
    ] {
        assert!(
            metadata::parse(meta.as_bytes(), "1.21.1").is_err(),
            "{meta}"
        );
    }
}

#[test]
fn preview_install_list_and_trash_are_scoped() {
    fixture(|w, src| {
        let one = Some(NAME);
        let plan = preview(w, one, src).unwrap();
        assert_eq!(plan.description, "Лес и горы");
        assert_eq!(plan.file, "Снег.zip");
        assert_eq!(plan.format, "48");
        assert_eq!(plan.warnings.len(), 2);
        assert!(serde_json::to_value(&plan).unwrap().get("dest").is_none());
        assert!(!plan.dest.parent().unwrap().exists());
        assert!(list(w, one).unwrap().is_empty());
        install(w, NAME, src, &plan).unwrap();
        let data = fs::read(src).unwrap();
        assert_eq!(
            check_removal(w, one, &plan.file, &plan.sha512).unwrap(),
            plan.dest
        );
        assert_eq!(fs::read(&plan.dest).unwrap(), data);
        assert!(install(w, NAME, src, &plan).is_err());
        let installed = list(w, one).unwrap();
        assert_eq!(installed.len(), 1);
        assert_eq!(installed[0].sha512, plan.sha512);
        assert!(installed[0].warning.is_some());
        let other = preview(w, Some(SECOND), src).unwrap();
        install(w, SECOND, src, &other).unwrap();
        let alias = w.data.join("new.zip");
        fs::copy(src, &alias).unwrap();
        assert_eq!(preview(w, one, &alias).unwrap().file, "new.zip");
        assert!(preview(w, None, &alias).is_err());
        assert!(remove(w, one, "../x.zip", &plan.sha512).is_err());
        assert!(remove(w, one, "снег.zip", &plan.sha512).is_err());
        assert!(remove(w, one, &plan.file, &"0".repeat(128)).is_err());
        assert_eq!(fs::read(&plan.dest).unwrap(), data);
        remove(w, one, &plan.file, &plan.sha512).unwrap();
        assert!(list(w, one).unwrap().is_empty());
        assert_eq!(fs::read(&other.dest).unwrap(), data);
        let trash = fs::read_dir(w.root.join(".bh/datapack-trash"))
            .unwrap()
            .next()
            .unwrap()
            .unwrap()
            .path();
        assert_eq!(fs::read(trash.join(&plan.file)).unwrap(), data);
        assert_eq!(fs::read(src).unwrap(), data);
    });
}

#[test]
fn global_rechecks_all_worlds_and_refuses_duplicate_disabled_or_busy() {
    fixture(|w, src| {
        let p = preview(w, None, src).unwrap();
        assert_eq!(p.dest, global(w.root).join("Снег.zip"));
        let check = || check_global(w, &p.dest, &p.sha512, p.bytes);
        let second = w.root.join("saves").join(SECOND);
        fs::rename(second.join("level.dat"), second.join("level.dat_old")).unwrap();
        let lock = File::create(second.join("session.lock")).unwrap();
        lock.lock().unwrap();
        assert!(check().is_err());
        drop(lock);
        check().unwrap();
        let dir = second.join("datapacks");
        fs::create_dir(&dir).unwrap();
        let disabled = dir.join("СНЕГ.zip.disabled");
        fs::write(&disabled, "damaged").unwrap();
        assert!(check().is_err());
        let item = list(w, Some(SECOND)).unwrap().remove(0);
        assert!(item.warning.is_some());
        remove(w, Some(SECOND), &item.file, &item.sha512).unwrap();
        check().unwrap();
        fs::create_dir_all(global(w.root)).unwrap();
        fs::copy(src, &p.dest).unwrap();
        assert_eq!(list(w, None).unwrap().len(), 1);
        assert_eq!(preview(w, Some(NAME), src).unwrap().file, "Снег (1).zip");
        assert!(preview_scoped(w, Some(NAME), src, &["root.zip".into()]).is_err());
        remove(w, None, &p.file, &p.sha512).unwrap();
        assert!(!p.dest.exists());
    });
}

#[test]
fn stale_source_locked_world_and_cancellation_never_publish() {
    fixture(|w, src| {
        let p = preview(w, Some(NAME), src).unwrap();
        assert!(install(w, SECOND, src, &p).is_err());
        let lock = File::create(w.root.join("saves").join(NAME).join("session.lock")).unwrap();
        lock.lock().unwrap();
        assert!(install(w, NAME, src, &p).is_err());
        drop(lock);
        fs::write(src, vec![0; p.bytes as usize]).unwrap();
        assert!(install(w, NAME, src, &p).is_err());
        assert!(!p.dest.exists());
        assert_eq!(fs::read_dir(p.dest.parent().unwrap()).unwrap().count(), 0);
        w.stop.store(true, Ordering::Relaxed);
        assert!(list(w, Some(NAME)).is_err());
        assert!(install(w, NAME, src, &p).is_err());
    });
}

#[test]
fn nested_data_requires_an_overlay_declaration() {
    fixture(|w, src| {
        let nested = format!("trees/{DATA}");
        archive_file(src, &[("pack.mcmeta", META), (&nested, "{}")]);
        assert!(preview(w, Some(NAME), src).is_err());
        let meta = r#"{"pack":{"description":"Trees","pack_format":48},"overlays":{"entries":[{"directory":"trees","formats":48}]}}"#;
        archive_file(src, &[("pack.mcmeta", meta), (&nested, "{}")]);
        let plan = preview(w, Some(NAME), src).unwrap();
        assert!(plan.warnings.iter().any(|w| w.contains("генерацию")));
    });
}

#[test]
fn reject_corrupt_and_misdirected_zip_contents() {
    fixture(|w, src| {
        for entries in [
            vec![("other/pack.mcmeta", META), (DATA, "{}")],
            vec![
                ("pack.mcmeta", META),
                ("assets/example/textures/file", "png"),
            ],
            vec![("pack.mcmeta", META), (DATA, "{}"), ("../ignored", "bad")],
            vec![("pack.mcmeta", META), (DATA, "{}"), ("PACK.MCMETA", META)],
            vec![
                (
                    "pack.mcmeta",
                    r#"{"pack":{"description":"test","pack_format":15}}"#,
                ),
                (DATA, "{}"),
            ],
        ] {
            archive_file(src, &entries);
            assert!(preview(w, Some(NAME), src).is_err());
        }
        let marker = "corruption-test";
        archive_file(src, &[("pack.mcmeta", META), (DATA, marker)]);
        let mut bytes = fs::read(src).unwrap();
        let pos = bytes
            .windows(marker.len())
            .position(|v| v == marker.as_bytes())
            .unwrap();
        bytes[pos] ^= 1;
        fs::write(src, bytes).unwrap();
        assert!(preview(w, Some(NAME), src).is_err());
    });
}

#[cfg(unix)]
#[test]
fn links_are_never_followed_or_moved() {
    use std::os::unix::fs::symlink;
    fixture(|w, src| {
        let dir = w.root.join("saves").join(NAME).join("datapacks");
        symlink(w.data, &dir).unwrap();
        assert!(preview(w, Some(NAME), src).is_err());
        fs::remove_file(&dir).unwrap();
        fs::create_dir(&dir).unwrap();
        symlink(src, dir.join("a.zip")).unwrap();
        fs::hard_link(src, dir.join("b.zip")).unwrap();
        let rows = list(w, Some(NAME)).unwrap();
        assert_eq!(rows.len(), 2);
        assert!(rows
            .iter()
            .all(|i| i.warning.is_some() && i.sha512.is_empty()));
        assert!(preview(w, Some(NAME), src).is_err());
        assert!(src.exists());
    });
}

#[test]
fn sibling_datapacks_reserve_names_against_disabled_and_global_files() {
    fixture(|w, main| {
        let world = Some(NAME);
        let folder = w.root.join("saves").join(NAME).join("datapacks");
        let shared = global(w.root);
        fs::create_dir_all(&folder).unwrap();
        fs::create_dir_all(&shared).unwrap();
        let disabled = folder.join("СНЕГ.zip.disabled");
        let global = shared.join("снег (2).ZIP");
        fs::write(&disabled, b"disabled").unwrap();
        fs::write(&global, b"shared").unwrap();
        let dep = w.data.join("dependency/Снег.zip");
        fs::create_dir(dep.parent().unwrap()).unwrap();
        archive_file(&dep, &[("pack.mcmeta", META), (DATA, "{\"different\":1}")]);
        let first = preview(w, world, main).unwrap();
        let second = preview_scoped(w, world, &dep, std::slice::from_ref(&first.file)).unwrap();
        assert_eq!(first.file, "Снег (1).zip");
        assert_eq!(second.file, "Снег (3).zip");
        install(w, NAME, &dep, &second).unwrap();
        install(w, NAME, main, &first).unwrap();
        assert_eq!(fs::read(&global).unwrap(), b"shared");
        assert_eq!(fs::read(&disabled).unwrap(), b"disabled");
        assert_eq!(fs::read(first.dest).unwrap(), fs::read(main).unwrap());
        assert_eq!(fs::read(second.dest).unwrap(), fs::read(dep).unwrap());
        assert_eq!(preview(w, world, main).unwrap().file, "Снег (4).zip");
    });
}
