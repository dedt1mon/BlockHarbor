use super::*;
use crate::{profiles::Profile, NetworkMode};
use std::io::Write;
use std::sync::Arc;
use zip::{write::SimpleFileOptions, ZipWriter};

fn fixture(loader: &str, f: impl FnOnce(&Work<'_>)) {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-4");
    let p = Profile {
        id: "8".repeat(32),
        name: "Шейдеры".into(),
        version: "1.21.1".into(),
        loader: loader.into(),
        loader_version: None,
        favorite: false,
    };
    let root = data.join("instances").join(&p.id);
    for name in ["config", "mods", "shaderpacks", "resourcepacks"] {
        fs::create_dir_all(root.join(name)).unwrap();
    }
    let work = Work {
        history: Default::default(),
        data: &data,
        root: &root,
        p: &p,
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    f(&work);
}

fn archive(path: &Path, entries: &[(&str, &str)]) {
    let mut zip = ZipWriter::new(File::create(path).unwrap());
    for (name, body) in entries {
        zip.start_file(
            *name,
            SimpleFileOptions::default().compression_method(zip::CompressionMethod::Stored),
        )
        .unwrap();
        zip.write_all(body.as_bytes()).unwrap();
    }
    zip.finish().unwrap();
}

fn pack(path: &Path, description: &str) {
    let meta = serde_json::json!({"pack":{"pack_format":34,"description":description}}).to_string();
    archive(
        path,
        &[
            ("pack.mcmeta", &meta),
            ("assets/example/file.txt", "example"),
        ],
    )
}

#[test]
fn inventory_disabled_folder_and_read_only_options() {
    fixture("vanilla", |w| {
        let dir = w.root.join("resourcepacks");
        let archive = dir.join("Пена 🌊.zip");
        pack(&archive, "Прибой");
        pack(&dir.join("Синий.ZIP.disabled"), "Ночь");
        fs::write(dir.join("inv.zip"), "bad zip").unwrap();
        fs::write(dir.join("ignored.txt"), "note").unwrap();
        let sub = dir.join("Тест");
        fs::create_dir_all(sub.join("assets/test")).unwrap();
        fs::write(sub.join("assets/test/example.txt"), "example").unwrap();
        fs::write(
            sub.join("pack.mcmeta"),
            r#"{"pack":{"pack_format":34,"description":"Лёд"}}"#,
        )
        .unwrap();
        let opts = w.root.join("options.txt");
        let content="fpsLimit:120\nresourcePacks:[\"vanilla\",\"file/Пена 🌊.zip\",\"file/Синий.ZIP.disabled\",\"Тест\"]\nlastServer:private\n";
        fs::write(&opts, content).unwrap();
        let rows = list(w, Kind::Resource).unwrap();
        assert_eq!(rows.len(), 4);
        let foam = rows.iter().find(|row| row.name == "Пена 🌊").unwrap();
        assert!(foam.selected && foam.enabled && !foam.folder && foam.warnings.is_empty());
        assert_eq!(foam.description, "Прибой");
        assert_eq!(
            foam.sha512,
            hex::encode(Sha512::digest(fs::read(&archive).unwrap()))
        );
        let blue = rows.iter().find(|r| r.name == "Синий").unwrap();
        assert!(!blue.selected && !blue.enabled && blue.sha512.len() == 128);
        let folder = rows.iter().find(|r| r.folder).unwrap();
        assert!(folder.selected && folder.sha512.is_empty() && folder.size > 0);
        let bad = rows.iter().find(|r| r.name == "inv").unwrap();
        assert!(!bad.warnings.is_empty() && bad.sha512.len() == 128);
        assert_eq!(fs::read_to_string(&opts).unwrap(), content);
        assert!(!serde_json::to_string(&rows).unwrap().contains("private"));
        fs::write(&opts, "resourcePacks:[]").unwrap();
        assert!(list(w, Kind::Resource).unwrap().iter().all(|r| !r.selected));
    });
}

#[test]
fn inventory_refreshes_after_same_size_replacement_and_prunes() {
    fixture("fabric", |w| {
        let path = w.root.join("resourcepacks/x.zip");
        pack(&path, "One");
        let first = list(w, Kind::Resource).unwrap().pop().unwrap();
        let index = profiles::open(w.data).unwrap();
        let count = || {
            index
                .query_row(
                    "SELECT COUNT(*) FROM bh8_visual_index WHERE section='resource'",
                    [],
                    |r| r.get::<_, usize>(0),
                )
                .unwrap()
        };
        assert_eq!(count(), 1);
        let modified = path.metadata().unwrap().modified().unwrap();
        std::thread::sleep(std::time::Duration::from_millis(15));
        pack(&path, "Two");
        File::options()
            .write(true)
            .open(&path)
            .unwrap()
            .set_modified(modified)
            .unwrap();
        let second = list(w, Kind::Resource).unwrap().pop().unwrap();
        assert_eq!(second.size, first.size);
        assert_ne!(second.sha512, first.sha512);
        assert_eq!(second.description, "Two");
        fs::remove_file(path).unwrap();
        assert!(list(w, Kind::Resource).unwrap().is_empty());
        assert_eq!(count(), 0);
    });
}

#[test]
fn shader_selection_uses_real_descriptor_and_decodes_java_properties() {
    fixture("fabric", |w| {
        let mods = w.root.join("mods");
        archive(
            &mods.join("Iris.jar"),
            &[("fabric.mod.json", r#"{"id":"other","version":"4.0"}"#)],
        );
        archive(
            &mods.join("disabled.jar.disabled"),
            &[("fabric.mod.json", r#"{"id":"iris","version":"1"}"#)],
        );
        archive(
            &mods.join("wrong.jar"),
            &[(
                "fabric.mod.json",
                r#"{"id":"iris","version":"1","depends":{"minecraft":"<1.17"}}"#,
            )],
        );
        archive(
            &mods.join("server.jar"),
            &[(
                "fabric.mod.json",
                r#"{"id":"iris","environment":"server","version":"1"}"#,
            )],
        );
        assert!(shader_mod(w).unwrap().is_none());
        archive(
            &mods.join("Custom.jar"),
            &[(
                "fabric.mod.json",
                r#"{"id":"iris","version":"1.0","environment":"client"}"#,
            )],
        );
        assert_eq!(shader_mod(w).unwrap().as_deref(), Some("Iris"));
        let src = w.root.join("shaderpacks/Свет 🌊.zip");
        archive(&src, &[("shaders/main.fsh", "void main(){}")]);
        let config = w.root.join("config/iris.properties");
        let body="# Java\nshaderPack=\\u0421\\u0432\\u0435\\u0442 \\uD83C\\uDF0A.zip\nenableShaders=true\n";
        fs::write(&config, body).unwrap();
        let item = list(w, Kind::Shader).unwrap().pop().unwrap();
        assert!(item.selected && item.enabled && item.warnings.is_empty());
        assert_eq!(fs::read_to_string(&config).unwrap(), body);
        let jar = mods.join("Custom.jar");
        let off = mods.join("Custom.jar.disabled");
        fs::rename(&jar, &off).unwrap();
        let (items, provider) = inventory(w, Kind::Shader).unwrap();
        assert!(provider.is_none() && !items[0].selected);
        fs::rename(off, jar).unwrap();
        fs::write(&config, format!("{body}enableShaders = false\n")).unwrap();
        assert!(!list(w, Kind::Shader).unwrap()[0].selected);
    });
}

#[test]
fn oculus_and_optifine_are_resolved_by_content_only_on_the_right_loader() {
    fixture("forge", |w| {
        let oculus = w.root.join("mods/провайдер.jar");
        archive(
            &oculus,
            &[(
                "META-INF/mods.toml",
                "[[mods]]\nmodId=\"oculus\"\nversion=\"1.7.0\"\n",
            )],
        );
        assert_eq!(shader_mod(w).unwrap().as_deref(), Some("Oculus"));
        fs::write(w.root.join("config/iris.properties"), "shaderPack=old.zip").unwrap();
        fs::write(
            w.root.join("config/oculus.properties"),
            "shaderPack=now.zip",
        )
        .unwrap();
        archive(
            &w.root.join("shaderpacks/now.zip"),
            &[("shaders/main.fsh", "void main(){}")],
        );
        assert!(list(w, Kind::Shader).unwrap()[0].selected);
        fs::remove_file(oculus).unwrap();
        archive(
            &w.root.join("mods/Custom.jar"),
            &[
                (
                    "META-INF/MANIFEST.MF",
                    "Manifest-Version: 1.0\r\nMain-Class: optifine.Installer\r\n\r\n",
                ),
                ("optifine/OptiFineTransformationService.class", "test"),
            ],
        );
        assert_eq!(shader_mod(w).unwrap().as_deref(), Some("OptiFine"));
    });
    fixture("vanilla", |w| {
        archive(
            &w.root.join("mods/Iris.jar"),
            &[("fabric.mod.json", r#"{"id":"iris","version":"1.0"}"#)],
        );
        assert_eq!(shader_mod(w).unwrap(), None);
    });
}

#[test]
fn oversized_file_duplicate_links_and_cancel_are_safe() {
    fixture("forge", |w| {
        let huge = w.root.join("resourcepacks/huge.zip");
        File::create(&huge).unwrap().set_len(MAX_BYTES + 1).unwrap();
        assert!(digest(&huge, &w.stop).is_err());
        let ordinary = w.root.join("resourcepacks/ordinary.zip");
        pack(&ordinary, "x");
        fs::hard_link(&ordinary, w.root.join("resourcepacks/alias.zip")).unwrap();
        let rows = list(w, Kind::Resource).unwrap();
        assert_eq!(rows.len(), 3);
        assert!(rows
            .iter()
            .all(|r| r.sha512.is_empty() && !r.warnings.is_empty()));
        w.stop.store(true, Ordering::Release);
        assert!(list(w, Kind::Resource).is_err());
        assert!(shader_mod(w).is_err());
    });
}

#[cfg(unix)]
#[test]
fn links_never_expose_private_configuration_or_external_packs() {
    use std::os::unix::fs::symlink;
    fixture("fabric", |w| {
        let private = w.data.join("external.zip");
        pack(&private, "PRIVATE");
        symlink(&private, w.root.join("resourcepacks/linked.zip")).unwrap();
        let local = w.root.join("resourcepacks/valid.zip");
        pack(&local, "Local");
        let cfg = w.data.join("outside-options");
        fs::write(&cfg, "resourcePacks:[\"file/valid.zip\"]\n").unwrap();
        symlink(&cfg, w.root.join("options.txt")).unwrap();
        let rows = list(w, Kind::Resource).unwrap();
        assert_eq!(rows.len(), 2);
        assert!(rows.iter().all(|r| !r.selected));
        let linked = rows.iter().find(|r| r.name == "linked").unwrap();
        assert!(
            linked.description.is_empty()
                && linked.sha512.is_empty()
                && !linked.warnings.is_empty()
        );
        assert!(!serde_json::to_string(&rows).unwrap().contains("PRIVATE"));
        assert!(digest(&private, &AtomicBool::new(true)).is_err());
    });
}
