use super::*;
use crate::{profiles::Profile, NetworkMode};
use std::io::Write;
use std::path::PathBuf;
use std::sync::Arc;
use zip::{write::SimpleFileOptions, ZipWriter};

fn fixture(f: impl FnOnce(Work<'_>)) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let p = Profile {
        id: "00000000000000000000000000000007".into(),
        name: "Тест".into(),
        loader: "neoforge".into(),
        version: "1.21.1".into(),
        loader_version: None,
        favorite: false,
    };
    let root = data.join("instances").join(&p.id);
    fs::create_dir_all(root.join("mods")).unwrap();
    let w = Work {
        history: Default::default(),
        data: &data,
        root: &root,
        p: &p,
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    f(w)
}

fn zip(path: &Path, name: &str, body: &str) {
    let mut writer = ZipWriter::new(File::create(path).unwrap());
    writer
        .start_file(name, SimpleFileOptions::default())
        .unwrap();
    writer.write_all(body.as_bytes()).unwrap();
    writer.finish().unwrap();
}

fn pack(w: &Work<'_>) -> (PathBuf, PathBuf, String) {
    let src = w.data.join("source.zip");
    let dest = w.root.join(BASE).join("Снежный берег.zip");
    zip(
        &src,
        "pack.mcmeta",
        r#"{"pack":{"pack_format":48,"description":"Снежный берег"}}"#,
    );
    let digest = hash(&src, &w.stop).unwrap();
    (src, dest, digest)
}

fn jar(path: &Path, id: &str, version: &str, game_range: &str) {
    zip(
        path,
        "META-INF/neoforge.mods.toml",
        &format!(
            r#"
modLoader="javafml"
loaderVersion="[4,)"
license="test"
[[mods]]
modId="{id}"
version="{version}"
displayName="{id}"
[[dependencies.{id}]]
modId="minecraft"
type="required"
versionRange="{game_range}"
[[dependencies.{id}]]
modId="neoforge"
type="required"
versionRange="[21.0.0,)"
"#
        ),
    )
}

fn local_mods(w: &Work<'_>) {
    let dir = w.root.join("mods");
    jar(
        &dir.join("Поставщик.jar"),
        "paxi",
        "1.21.1-NeoForge-5.1.3",
        "[1.21, 1.22)",
    );
    jar(
        &dir.join("Вторая библиотека.jar"),
        "yungsapi",
        "1.21.1-NeoForge-5.1.4",
        "[1.21, 1.22)",
    );
}

#[test]
fn detect_by_metadata_only_and_reuse_compatible_renamed_mods_offline() {
    fixture(|w| {
        assert_eq!(
            preview(&w).unwrap().required(),
            vec!["YUNG’s API 5.1.9", "Paxi 5.1.3"]
        );
        local_mods(&w);
        let plan = preview(&w).unwrap();
        assert!(plan.required().is_empty());
        let (src, dest, digest) = pack(&w);
        install(&w, &plan, &src, &dest, &digest).unwrap();
        assert_eq!(hash(&dest, &w.stop).unwrap(), digest);
        assert_eq!(fs::read_dir(w.root.join("mods")).unwrap().count(), 2);
        assert!(install(&w, &plan, &src, &dest, &digest).is_err());
        assert!(!w.data.join("pack-cache-v1").exists());
    });
}

#[test]
fn unsupported_profile_or_mod_conflict_cannot_modify_files() {
    fixture(|w| {
        let p = Profile {
            loader: "fabric".into(),
            ..w.p.clone()
        };
        assert_eq!(preview(&Work { p: &p, ..w }).unwrap_err(), UNSUPPORTED);
    });
    fixture(|w| {
        let dir = w.root.join("mods");
        for (id, ver, range) in [
            ("paxi", "1.21.1-NeoForge-5.1.4", "*"),
            ("paxi", "1.21.1-NeoForge-5.1.3", "[1.21.2, 1.22)"),
            ("yungsapi", "1.21.1-NeoForge-5.1.3", "*"),
            ("yungsapi", "1.21.1-Forge-5.1.9", "*"),
        ] {
            jar(&dir.join("other.jar"), id, ver, range);
            assert!(preview(&w).is_err());
        }
        fs::remove_file(dir.join("other.jar")).unwrap();
        local_mods(&w);
        fs::copy(dir.join("Поставщик.jar"), dir.join("duplicate.jar")).unwrap();
        assert!(preview(&w).is_err());
        fs::remove_file(dir.join("duplicate.jar")).unwrap();
        fs::rename(dir.join("Поставщик.jar"), dir.join("old.jar.disabled")).unwrap();
        assert!(preview(&w).unwrap_err().contains("отключён"));
        assert_eq!(fs::read_dir(dir).unwrap().count(), 2);
    });
}

#[test]
fn plan_checks_other_enabled_mods_and_only_requests_the_missing_provider() {
    fixture(|w| {
        local_mods(&w);
        fs::remove_file(w.root.join("mods/Поставщик.jar")).unwrap();
        assert_eq!(preview(&w).unwrap().required(), vec!["Paxi 5.1.3"]);
        let other = w.root.join("mods/other.jar");
        zip(
            &other,
            "META-INF/neoforge.mods.toml",
            r#"
modLoader="javafml"
loaderVersion="[4,)"
license="test"
[[mods]]
modId="other"
version="1.0"
[[dependencies.other]]
modId="paxi"
type="incompatible"
versionRange="[1.21.1-NeoForge-5.1.3,)"
"#,
        );
        assert!(preview(&w).unwrap_err().contains("paxi"));
        fs::rename(&other, other.with_extension("jar.disabled")).unwrap();
        assert_eq!(preview(&w).unwrap().required(), vec!["Paxi 5.1.3"]);
    });
}

#[test]
fn author_load_order_and_base_datapacks_are_respected() {
    fixture(|w| {
        let (src, dest, digest) = pack(&w);
        let size = fs::metadata(&src).unwrap().len();
        let cfg = w.root.join("config/paxi-neoforge-1_21.toml");
        let order = w.root.join("config/paxi/datapack_load_order.json");
        fs::create_dir_all(order.parent().unwrap()).unwrap();
        let base = w.root.join("datapacks");
        fs::create_dir_all(&base).unwrap();
        fs::copy(&src, base.join("other.zip")).unwrap();
        assert!(check_dest(&w, &dest, &digest, size)
            .unwrap_err()
            .contains("под другим именем"));
        fs::remove_file(base.join("other.zip")).unwrap();
        fs::write(base.join("снежный БЕРЕГ.zip.disabled"), "preserve").unwrap();
        assert!(check_dest(&w, &dest, &digest, size).is_err());
        fs::write(
            &cfg,
            "[General]\n\"Load from base 'datapacks' directory\" = false",
        )
        .unwrap();
        check_dest(&w, &dest, &digest, size).unwrap();
        fs::write(&order, r#"{"loadOrder":["../escape.zip"]}"#).unwrap();
        assert!(preview(&w).is_err());
        let raw = r#"{"loadOrder":["datapacks/снежный БЕРЕГ.zip.disabled"]}"#;
        fs::write(&order, raw).unwrap();
        assert!(check_dest(&w, &dest, &digest, size).is_err());
        assert_eq!(fs::read_to_string(order).unwrap(), raw);
        assert!(check_dest(&w, &base.join("other.zip"), &digest, size).is_err());
    })
}

#[test]
fn reject_tampered_source_and_changed_dependency_before_commit() {
    fixture(|w| {
        local_mods(&w);
        let (src, dest, digest) = pack(&w);
        let plan = preview(&w).unwrap();
        assert!(install(&w, &plan, &src, &dest, &"a".repeat(128)).is_err());
        fs::remove_file(w.root.join("mods/Поставщик.jar")).unwrap();
        assert_eq!(
            install(&w, &plan, &src, &dest, &digest).unwrap_err(),
            CHANGED
        );
        assert!(!dest.exists() && !w.root.join(".bh/paxi-install-v1.json").exists());
    });
}

#[test]
fn concurrent_destination_must_not_be_replaced_even_with_identical_content() {
    fixture(|w| {
        local_mods(&w);
        let (src, dest, digest) = pack(&w);
        let plan = preview(&w).unwrap();
        let interrupt = |_: &str, _: u64, _: u64| {
            fs::copy(&src, &dest).unwrap();
        };
        let altered = Work {
            history: w.history.clone(),
            stage: &interrupt,
            stop: w.stop.clone(),
            ..w
        };
        assert!(install(&altered, &plan, &src, &dest, &digest).is_err());
        assert_eq!(hash(&dest, &w.stop).unwrap(), digest);
        assert!(!w.root.join(".bh/paxi-install-v1.json").exists());
    });
}

#[test]
fn invalid_journal_cannot_touch_a_file_outside_the_pack_folder() {
    fixture(|w| {
        let unrelated = w.root.join("saved.zip");
        fs::write(&unrelated, b"unchanged").unwrap();
        let book = w.root.join(".bh/paxi-install-v1.json");
        fs::create_dir_all(book.parent().unwrap()).unwrap();
        let invalid = serde_json::json!({"stage":"paxi-stage-Test07","files":[
            {"name":"../../../saved.zip","sha512":hash(&unrelated,&w.stop).unwrap(),"file":[1,2]}
        ]});
        fs::write(&book, invalid.to_string()).unwrap();
        assert!(recover(w.root).is_err());
        assert_eq!(fs::read_to_string(&unrelated).unwrap(), "unchanged");
    });
}

#[cfg(unix)]
#[test]
fn linked_mod_or_pack_tree_is_refused() {
    fixture(|w| {
        let (src, dest, digest) = pack(&w);
        let size = fs::metadata(&src).unwrap().len();
        std::os::unix::fs::symlink(w.data, w.root.join("config")).unwrap();
        assert!(check_dest(&w, &dest, &digest, size).is_err());
        fs::remove_file(w.root.join("config")).unwrap();
        fs::hard_link(src, w.root.join("mods/other.jar")).unwrap();
        assert!(preview(&w).is_err());
    });
}

#[test]
#[ignore = "Live verified Paxi and YUNG’s API releases from the Modrinth CDN"]
fn live_neoforge_provider_rolls_back_or_installs_both_components() {
    fixture(|w| {
        let (src, dest, digest) = pack(&w);
        let plan = preview(&w).unwrap();
        let stop = w.stop.clone();
        let cancel = |s: &str, i: u64, t: u64| {
            if s.starts_with("Устанавливаем") && i == 2 && t == 3 {
                stop.store(true, Ordering::Release)
            }
        };
        let interrupted = Work {
            history: w.history.clone(),
            stage: &cancel,
            stop: w.stop.clone(),
            ..w
        };
        assert!(install(&interrupted, &plan, &src, &dest, &digest).is_err());
        assert!(stop.swap(false, Ordering::AcqRel));
        assert_eq!(fs::read_dir(w.root.join("mods")).unwrap().count(), 0);
        assert!(!dest.exists());
        install(&w, &plan, &src, &dest, &digest).unwrap();
        assert_eq!(hash(&dest, &w.stop).unwrap(), digest);
        for expected in RELEASES {
            let target = w.root.join("mods").join(expected.name);
            assert_eq!(hash(&target, &w.stop).unwrap(), expected.hash);
            assert_eq!(fs::metadata(target).unwrap().len(), expected.size);
        }
        assert!(preview(&w).unwrap().required().is_empty());
        assert!(!w.root.join(".bh/paxi-install-v1.json").exists());
    });
}
