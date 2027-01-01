use super::*;
#[test]
fn uploads_are_bounded_scoped_and_ordered() {
    let mut inbox = Inbox::default();
    for name in [
        "../a.jar",
        "C:\\temp\\b.jar",
        "a.exe",
        "a.jar:stream",
        "NUL.jar",
    ] {
        assert!(inbox
            .begin(Kind::Mod, name.into(), 4, Some("a".into()), None)
            .is_err());
    }
    assert!(inbox
        .begin(Kind::Mod, "x.jar".into(), 513 * MIB, Some("a".into()), None)
        .is_err());
    let key = inbox
        .begin(Kind::Pack, "Остров.zip".into(), 4, None, None)
        .unwrap();
    let k = key.as_str().unwrap();
    assert!(inbox.append("bad", 0, "YQ==").is_err());
    assert!(inbox.append(k, 1, "YQ==").is_err());
    assert!(inbox.append(k, 0, "%%").is_err());
    assert!(inbox.append(k, 0, "YWJjZA==").is_ok());
    assert!(inbox.append(k, 4, "ZA==").is_err());
    let target = inbox.input(k).unwrap().path.clone();
    assert_eq!(std::fs::read(&target).unwrap(), b"abcd");
    drop(inbox);
    assert!(!target.exists());
}

use crate::{mods::api::fixture, profiles};
use std::{fs, io::Cursor};
fn archive(items: &[(&str, &[u8])]) -> Vec<u8> {
    let mut zip = zip::ZipWriter::new(Cursor::new(Vec::new()));
    for &(name, bytes) in items {
        zip.start_file(name, zip::write::SimpleFileOptions::default())
            .unwrap();
        zip.write_all(bytes).unwrap();
    }
    zip.finish().unwrap().into_inner()
}

fn create(m: &Manager, name: &str) -> String {
    m.library(Some(profiles::Op::Create {
        name: name.into(),
        version: "1.21.1".into(),
        loader: "fabric".into(),
        loader_version: None,
        optimize: false,
    }))
    .unwrap()
    .active
}
fn select(m: &Manager, id: &str) {
    m.library(Some(profiles::Op::Select { id: id.into() }))
        .unwrap();
}

// Use the wire protocol. Switch profiles during the upload and once more
// between preview and commit. Neither change may retarget a dropped file.
fn transfer(
    m: &Manager,
    kind: Kind,
    name: &str,
    bytes: &[u8],
    id: &str,
    other: &str,
    world: Option<&str>,
) -> Result<Value> {
    let original = m.data.parent().unwrap().join(name);
    fs::write(&original, bytes).unwrap();
    let source = fs::read(&original).unwrap();
    if !id.is_empty() {
        select(m, id);
    }
    let ticket = m
        .file_drop(Op::Begin {
            kind,
            name: name.into(),
            size: source.len() as u64,
            id: (!id.is_empty()).then(|| id.into()),
            world: world.map(str::to_owned),
        })?
        .as_str()
        .unwrap()
        .to_owned();
    let path = m.drops.lock().unwrap().input(&ticket).unwrap().path.clone();
    let attempt = (|| -> Result<Value> {
        for (i, chunk) in source.chunks(83).enumerate() {
            let offset = i * 83;
            assert_eq!(
                m.file_drop(Op::Append {
                    ticket: ticket.clone(),
                    bytes: STANDARD.encode(chunk),
                    offset: offset as u64
                })?,
                json!(offset + chunk.len())
            );
            if i == 0 && !other.is_empty() {
                select(m, other);
            }
        }
        let plan = m.file_drop(Op::Consume {
            ticket: ticket.clone(),
        })?;
        if kind == Kind::Map {
            return Ok(plan);
        }
        assert_ne!(plan["blocked"], true, "{plan}");
        let token = plan["token"].as_str().unwrap().to_string();
        if !id.is_empty() {
            select(m, id);
            select(m, other);
        }
        match kind {
            Kind::Pack => m.packs(packs::Op::Import {
                token,
                name: plan["name"].as_str().unwrap().into(),
                optional: false,
            }),
            Kind::Mod => m.mods(id, mods::Op::Confirm { token }),
            Kind::Data => m.worlds(
                id,
                worlds::Op::Confirm {
                    token,
                    backup: false,
                },
            ),
            Kind::Shader | Kind::Resource => m.visual(
                id,
                visual::Op::Confirm {
                    kind: if kind == Kind::Shader {
                        visual::Kind::Shader
                    } else {
                        visual::Kind::Resource
                    },
                    token,
                },
            ),
            Kind::Map => unreachable!(),
        }
    })();
    m.file_drop(Op::Discard {
        ticket: ticket.clone(),
    })
    .unwrap();
    assert!(m.file_drop(Op::Consume { ticket }).is_err());
    assert!(!path.exists());
    assert_eq!(fs::read(original).unwrap(), bytes);
    attempt
}

#[test]
fn local_pack_formats_import_without_the_picker() {
    let _offline = fixture::offline();
    let tmp = tempfile::tempdir().unwrap();
    let m = Manager::open(tmp.path().join("BlockHarbor-4")).unwrap();
    let before = m.library(None).unwrap().profiles.len();
    for (file, manifest, body) in [
        (
            "Блок.zip",
            "blockharbor.json",
            r#"{"format":"BlockHarbor","formatVersion":1,"name":"Блок","minecraft":"1.20.1","loader":"forge","loaderVersion":"47.4.32"}"#,
        ),
        (
            "Порт.mrpack",
            "modrinth.index.json",
            r#"{"formatVersion":1,"game":"minecraft","versionId":"7","name":"Порт","dependencies":{"minecraft":"1.20.1","fabric-loader":"0.16.0"},"files":[]}"#,
        ),
    ] {
        let bytes = archive(&[(manifest, body.as_bytes())]);
        let row = transfer(&m, Kind::Pack, file, &bytes, "", "", None).unwrap();
        assert!(m
            .data
            .join("instances")
            .join(row["id"].as_str().unwrap())
            .is_dir());
    }
    assert_eq!(m.library(None).unwrap().profiles.len(), before + 2);
}

#[test]
fn addons_remain_bound_to_the_drop_profile_and_save() {
    let _offline = fixture::offline();
    let tmp = tempfile::tempdir().unwrap();
    let m = Manager::open(tmp.path().join("BlockHarbor-4")).unwrap();
    let id = create(&m, "Маяк");
    let other = create(&m, "Другая");
    let root = m.data.join("instances").join(&id);
    let elsewhere = m.data.join("instances").join(&other);
    let send = |kind, name: &str, bytes: &[u8], world: Option<&str>| {
        transfer(&m, kind, name, bytes, &id, &other, world)
    };
    let level = b"\x0a\0\0\x0a\0\x04Data\x08\0\x09LevelName\0\x04Port\0\0";
    let map = archive(&[
        ("wrap/level.dat", level),
        ("wrap/region/r.0.0.mca", b"chunk"),
    ]);
    for folder in ["Port", "Port (1)", "Port (2)"] {
        assert_eq!(
            send(Kind::Map, "Карта.zip", &map, None).unwrap()["folder"],
            folder
        );
        assert_eq!(
            fs::read(root.join("saves").join(folder).join("level.dat")).unwrap(),
            level
        );
    }
    for (kind, loader, name, dir, world) in [
        (Kind::Mod, "fabric", "local.jar", "mods", None),
        (
            Kind::Resource,
            "minecraft",
            "Облака.zip",
            "resourcepacks",
            None,
        ),
        (Kind::Shader, "iris", "Лучи.zip", "shaderpacks", None),
        (
            Kind::Data,
            "datapack",
            "Данные.zip",
            "saves/Port/datapacks",
            Some("Port"),
        ),
    ] {
        let bytes = fixture::seed(&m.data, "dockfile", loader, &[]);
        send(kind, name, &bytes, world).unwrap();
        assert_eq!(fs::read(root.join(dir).join(name)).unwrap(), bytes);
        assert!(!elsewhere.join(dir).join(name).exists());
    }
    assert!(!root.join("saves/Port (1)/datapacks/Данные.zip").exists());
    assert!(!root.join("saves/Port (2)/datapacks/Данные.zip").exists());
    assert!(!elsewhere.join("saves/Port").exists());
    let provider = fixture::seed(&m.data, "baselib", "fabric", &[]);
    let consumer = fixture::seed(&m.data, "newmod", "fabric", &["baselib"]);
    let bundle = archive(&[("mods/first.jar", &consumer), ("mods/last.jar", &provider)]);
    send(Kind::Mod, "Моды.ZIP", &bundle, None).unwrap();
    assert_eq!(fs::read(root.join("mods/first.jar")).unwrap(), consumer);
    assert_eq!(fs::read(root.join("mods/last.jar")).unwrap(), provider);
    assert_eq!(
        m.mods(&id, mods::Op::List {}).unwrap()["items"]
            .as_array()
            .unwrap()
            .len(),
        3
    );
    assert_eq!(m.library(None).unwrap().active, other);
}

#[test]
fn malformed_bundle_does_not_publish_a_partial_install_or_block_retry() {
    let _offline = fixture::offline();
    let tmp = tempfile::tempdir().unwrap();
    let m = Manager::open(tmp.path().join("BlockHarbor-4")).unwrap();
    let id = create(&m, "Пляж");
    let other = create(&m, "Парк");
    let valid = fixture::seed(&m.data, "seamod", "fabric", &[]);
    let invalid = archive(&[("good.jar", &valid), ("broken.jar", b"corrupt")]);
    assert!(transfer(&m, Kind::Data, "Опыт.zip", &invalid, &id, &other, None).is_err());
    assert!(transfer(&m, Kind::Mod, "Набор.zip", &invalid, &id, &other, None).is_err());
    let file = m.data.join("instances").join(&id).join("mods/good.jar");
    assert!(!file.exists());
    transfer(&m, Kind::Mod, "good.jar", &valid, &id, &other, None).unwrap();
    assert_eq!(fs::read(file).unwrap(), valid);
}
