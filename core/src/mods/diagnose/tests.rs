//! Local ZIP fixtures. The 3.x backport case deliberately uses a renamed JAR.
mod compatibility;

use super::*;
use crate::{
    mods::{
        api::{Dependency, Version},
        Op,
    },
    NetworkMode,
};
use serde_json::{json, Value};
use std::{
    fs,
    io::Write,
    path::Path,
    sync::{atomic::AtomicBool, Arc},
};

fn fixture(loader: &str, game: &str, test: impl FnOnce(&Work<'_>, &Path)) {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-4");
    let p = Profile {
        id: "sample".into(),
        name: "Тест".into(),
        version: game.into(),
        loader: loader.into(),
        loader_version: None,
        favorite: false,
    };
    let root = data.join("instances").join(&p.id);
    let mods = root.join("mods");
    fs::create_dir_all(&mods).unwrap();
    let work = Work {
        history: Default::default(),
        data: &data,
        root,
        p: &p,
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    test(&work, &mods)
}

fn archive(path: &Path, files: &[(&str, &str)]) {
    let mut zip = zip::ZipWriter::new(fs::File::create(path).unwrap());
    for (name, body) in files {
        zip.start_file(*name, zip::write::SimpleFileOptions::default())
            .unwrap();
        zip.write_all(body.as_bytes()).unwrap();
    }
    zip.finish().unwrap();
}
fn fabric(path: &Path, body: Value) {
    archive(path, &[("fabric.mod.json", &body.to_string())]);
}

#[test]
fn forge_backport_uses_valid_target_metadata_and_rechecks_when_game_changes() {
    const MODERN: &str = r#"modLoader="javafml"
[[mods]]
modId="entityculling"
version="1.6.3"
[[dependencies.entityculling]]
modId="minecraft"
mandatory=true
versionRange="[1.17.1,)"
side="CLIENT"
"#;
    fixture("forge", "1.12.2", |work, mods| {
        let path = mods.join("renamed.jar");
        let rewrite = |legacy: &str| {
            archive(
                &path,
                &[("META-INF/mods.toml", MODERN), ("mcmod.info", legacy)],
            )
        };
        let check = |game: &str, loader: &str| {
            let p = Profile {
                version: game.into(),
                loader: loader.into(),
                ..work.p.clone()
            };
            let other = Work {
                history: work.history.clone(),
                p: &p,
                root: work.root.clone(),
                stop: work.stop.clone(),
                ..*work
            };
            report(&other).unwrap().findings
        };
        rewrite(
            r#"[{"modid":"entityculling","mcversion":"1.12.2","name":"Backport","version":"1.6.3"}]"#,
        );
        for game in ["1.16.5", "1.12.2", "1.16.5", "1.12.2"] {
            assert_eq!(check(game, "forge").is_empty(), game == "1.12.2");
        }
        let view = work.execute(Op::List {}, &mut None).unwrap();
        assert_eq!(view["items"][0]["name"], "Backport");
        rewrite(
            r#"[{"modid":"backport","mcversion":"1.12.2","useDependencyInformation":true,"requiredMods":["example@[2.0,)"]}]"#,
        );
        let findings = check("1.12.2", "forge");
        assert_eq!(findings.len(), 1);
        assert_eq!(findings[0].id, "missing_dependency");
        assert_eq!(findings[0].params["dependency"], "example");
        assert_eq!(findings[0].params["required"], "[2.0,)");
        for (game, loader) in [
            ("1.12.1", "forge"),
            ("1.12.2", "neoforge"),
            ("1.16.5", "forge"),
        ] {
            assert!(check(game, loader)
                .iter()
                .any(|f| f.id == "game_version" && f.severity == Severity::Error));
        }
        for unrelated in [
            "[",
            "[]",
            "[{}]",
            r#"[{"modid":"bad id","mcversion":"1.12.2"}]"#,
            r#"[{"modid":"other","mcversion":"1.7.10"}]"#,
        ] {
            rewrite(unrelated);
            assert_eq!(check("1.12.2", "forge")[0].id, "game_version");
        }
    })
}

#[test]
fn aliases_and_disabled_jars_do_not_create_false_duplicates_or_dependencies() {
    fixture("fabric", "1.21.1", |work, mods| {
        let base = json!({"id":"base","version":"1.0","provides":["alias"]});
        fabric(&mods.join("a.jar"), base.clone());
        fabric(
            &mods.join("addon.jar"),
            json!({"id":"addon","version":"1.0","depends":{"alias":">=1"},"suggests":{"missing":"*"}}),
        );
        fabric(&mods.join("c.jar.disabled"), base.clone());
        let initial = report(work).unwrap();
        assert!(initial.findings.is_empty());
        fs::write(mods.join("broken.jar.disabled"), b"corrupt").unwrap();
        let same = report(work).unwrap();
        assert_eq!(initial.fingerprint, same.fingerprint);
        assert!(same.findings.is_empty());
        fabric(&mods.join("b.jar"), base);
        let after = report(work).unwrap();
        assert_ne!(after.fingerprint, initial.fingerprint);
        assert_eq!((after.active, after.disabled), (3, 2));
        assert_eq!(after.ids, ["addon", "base"]);
        assert_eq!(after.findings.len(), 1);
        let f = &after.findings[0];
        assert_eq!(f.id, "duplicate");
        assert_eq!(f.files, ["a.jar", "b.jar"]);
        assert_eq!(
            work.execute(Op::Check {}, &mut None).unwrap(),
            json!([f.message])
        );
        let view = work.execute(Op::List {}, &mut None).unwrap();
        for row in view["items"].as_array().unwrap() {
            let expected = if f.files.contains(&row["file"].as_str().unwrap().to_string()) {
                json!([f.message])
            } else {
                json!([])
            };
            assert_eq!(row["issues"], expected);
        }
    })
}

#[test]
fn explicit_and_known_conflicts_deduplicate_and_warnings_are_not_blockers() {
    fixture("fabric", "1.21.1", |work, mods| {
        fabric(
            &mods.join("some.jar"),
            json!({"id":"sodium","version":"0.6.0"}),
        );
        fabric(
            &mods.join("other.jar"),
            json!({"id":"indium","version":"1.0.35"}),
        );
        let known = report(work).unwrap();
        assert_eq!(known.findings.len(), 1);
        assert_eq!(known.findings[0].id, "known_conflict");
        assert_eq!(known.findings[0].severity, Severity::Warning);
        fabric(
            &mods.join("other.jar"),
            json!({"id":"indium","version":"1.0.35","breaks":{"sodium":">=0.6.0"}}),
        );
        fabric(
            &mods.join("some.jar"),
            json!({"id":"sodium","version":"0.6.0","breaks":{"indium":"*"}}),
        );
        let declared = report(work).unwrap();
        assert_eq!(declared.findings.len(), 1);
        assert_eq!(declared.findings[0].id, "incompatible");
        assert_eq!(declared.findings[0].files.len(), 2);
        assert_eq!(declared.findings[0].severity, Severity::Error);
        fabric(
            &mods.join("other.jar"),
            json!({"id":"unrelated","version":"2.2","conflicts":{"sodium":"*"}}),
        );
        let advisory = report(work).unwrap();
        assert_eq!(advisory.findings.len(), 1);
        assert_eq!(advisory.findings[0].severity, Severity::Warning);
    })
}

#[test]
fn receipt_is_scoped_and_unrecognized_predicates_are_unknown() {
    fixture("fabric", "1.20.1", |work, mods| {
        fabric(
            &mods.join("addon.jar"),
            json!({"id":"addon","version":"1","depends":{"java":">=21","fabricloader":">=0.16","base":">=bad"}}),
        );
        fabric(&mods.join("base.jar"), json!({"id":"base","version":"42"}));
        let receipt = |id: &str| {
            fs::write(work.root.join("bh-install.json"),json!({"id":id,"game":"1.20.1","loader":"fabric","pin":"0.15.7","target":"valid","java":"runtime/17/bin/java.exe","javaMajor":17,"complete":true}).to_string()).unwrap()
        };
        receipt("other");
        assert!(!report(work)
            .unwrap()
            .findings
            .iter()
            .any(|f| f.severity == Severity::Error));
        receipt("sample");
        let findings = report(work).unwrap().findings;
        assert_eq!(findings.len(), 3);
        for id in ["loader_version", "java_version"] {
            assert!(findings
                .iter()
                .any(|f| f.id == id && f.severity == Severity::Error));
        }
        let f = findings.iter().find(|f| f.id == "unknown_version").unwrap();
        assert_eq!(f.severity, Severity::Unknown);
        assert_eq!(f.files, ["addon.jar", "base.jar"]);
        assert!(!f.actions.iter().any(|s| s == "repair"));
    })
}

#[test]
fn a_pinned_modrinth_edge_checks_all_matching_releases_and_both_files() {
    fixture("fabric", "1.21.1", |work, _| {
        let entry = |id: &str, project: &str, version: &str| Entry {
            file: format!("{id}.jar"),
            size: 0,
            sha: String::new(),
            meta: vec![jar::Meta {
                id: id.into(),
                name: id.into(),
                loader: "fabric".into(),
                version: "1".into(),
                ..Default::default()
            }],
            error: None,
            icon: None,
            origin: Some(Version {
                id: version.into(),
                project_id: project.into(),
                ..Default::default()
            }),
        };
        let mut rows = [
            entry("addon", "P1", "V1"),
            entry("first", "P2", "V2"),
            entry("second", "P2", "V3"),
        ];
        let dep = |kind: &str| Dependency {
            dependency_type: kind.into(),
            project_id: Some("P2".into()),
            version_id: Some("V2".into()),
        };
        rows[0].origin.as_mut().unwrap().dependencies =
            vec![dep("required"), dep("optional"), dep("embedded")];
        assert!(analyze(&rows, work).is_empty());
        rows[0].origin.as_mut().unwrap().dependencies = vec![dep("incompatible")];
        let conflict = analyze(&rows, work).pop_first().unwrap();
        assert_eq!(conflict.detail.files, ["addon.jar", "first.jar"]);
        assert!(conflict.hard());
        rows[1].file.push_str(".disabled");
        assert!(analyze(&rows, work).is_empty());
        rows[0].origin.as_mut().unwrap().dependencies = vec![dep("required")];
        let missing = analyze(&rows, work).pop_first().unwrap();
        assert_eq!(missing.project, Some(("P2".into(), "V2".into())));
        assert_eq!(missing.detail.files, ["addon.jar", "second.jar"]);
    })
}

#[test]
fn wrong_loader_broken_archive_and_server_only_mod_do_not_request_dependencies() {
    fixture("fabric", "1.20.1", |work, mods| {
        let forge = r#"[[mods]]
modId="forgeonly"
version="1"
[[dependencies.forgeonly]]
modId="other"
mandatory=true
"#;
        archive(&mods.join("forge.jar"), &[("META-INF/mods.toml", forge)]);
        fs::write(mods.join("bad.jar"), b"not an archive").unwrap();
        fabric(
            &mods.join("server.jar"),
            json!({"id":"servermod","version":"1","environment":"server","depends":{"fake":"*"}}),
        );
        archive(&mods.join("library.jar"), &[("a.class", "")]);
        let findings = report(work).unwrap().findings;
        assert_eq!(
            findings.iter().map(|f| f.id.as_str()).collect::<Vec<_>>(),
            ["damaged_jar", "server_only", "wrong_loader", "unknown_jar"]
        );
        assert!(findings
            .iter()
            .all(|f| !f.actions.iter().any(|a| a == "repair")));
        assert_eq!(findings.last().unwrap().severity, Severity::Unknown);
    })
}

#[test]
fn fml_recommendation_is_not_a_minecraft_pin_but_a_bracketed_version_is() {
    for (loader, file) in [
        ("neoforge", "META-INF/neoforge.mods.toml"),
        ("forge", "META-INF/mods.toml"),
    ] {
        fixture(loader, "1.21.10", |work, mods| {
            let path = mods.join("renderer.jar");
            let check = |range: &str| {
                let toml = format!(
                    r#"
[[mods]]
modId="sodium"
version="0.7.3+mc1.21.10"
[[dependencies.sodium]]
modId="minecraft"
type="required"
versionRange="{range}"
side="CLIENT"
"#
                );
                archive(&path, &[(file, &toml)]);
                report(work).unwrap().findings
            };
            assert!(check("1.21.4").is_empty());
            assert!(check("[1.21.4,1.22)").is_empty());
            for range in ["[1.21.4]", "[1.21.4,1.21.5)"] {
                let findings = check(range);
                assert_eq!(findings.len(), 1);
                assert_eq!(findings[0].id, "game_version");
                assert_eq!(findings[0].severity, Severity::Error);
            }
        });
    }
    fixture("fabric", "1.21.10", |work, mods| {
        fabric(
            &mods.join("renderer.jar"),
            json!({
                "schemaVersion":1, "id":"renderer", "version":"1", "depends":{"minecraft":"1.21.4"}
            }),
        );
        assert_eq!(report(work).unwrap().findings[0].id, "game_version");
    });
}

#[test]
fn incorrect_interval_is_unknown_and_neoforge_discouraged_is_advisory() {
    fixture("neoforge", "1.21.1", |work, mods| {
        let neo = r#"[[mods]]
modId="first"
version="1"
[[dependencies.first]]
modId="second"
type="discouraged"
versionRange="[1,2)"
[[dependencies.first]]
modId="minecraft"
type="required"
versionRange="[1.22,1.20]"
"#;
        archive(
            &mods.join("first.jar"),
            &[("META-INF/neoforge.mods.toml", neo)],
        );
        archive(
            &mods.join("second.jar"),
            &[(
                "META-INF/neoforge.mods.toml",
                "[[mods]]\nmodId=\"second\"\nversion=\"1.5\"",
            )],
        );
        let findings = report(work).unwrap().findings;
        assert_eq!(findings.len(), 2);
        assert_eq!(findings[0].severity, Severity::Warning);
        assert_eq!(findings[0].files, ["first.jar", "second.jar"]);
        assert_eq!(findings[1].severity, Severity::Unknown);
        assert_eq!(findings[1].params["dependency"], "minecraft");
    })
}

#[test]
fn replacement_preserving_size_and_mtime_invalidates_the_mod_cache() {
    fixture("fabric", "1.20.1", |work, mods| {
        let file = mods.join("same.jar");
        let write = |id: &str| fabric(&file, json!({"id":id,"version":"1"}));
        write("alpha");
        let first = report(work).unwrap();
        let before = fs::metadata(&file).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(20));
        write("delta");
        fs::File::options()
            .write(true)
            .open(&file)
            .unwrap()
            .set_modified(before.modified().unwrap())
            .unwrap();
        assert_eq!(fs::metadata(&file).unwrap().len(), before.len());
        let next = report(work).unwrap();
        assert_eq!(next.ids, ["delta"]);
        assert_ne!(first.fingerprint, next.fingerprint);
    })
}

#[test]
fn unknown_dependency_version_allows_manual_enable_but_never_proposes_a_download() {
    fixture("fabric", "1.20.1", |work, mods| {
        fabric(
            &mods.join("base.jar"),
            json!({"id":"base","version":"nightly"}),
        );
        fabric(
            &mods.join("addon.jar.disabled"),
            json!({"id":"addon","version":"1","depends":{"base":">=5.0"}}),
        );
        assert!(report(work).unwrap().findings.is_empty());
        let mut slot = None;
        let preview = work
            .execute(
                Op::Edit {
                    files: vec!["addon.jar.disabled".into()],
                    mode: crate::mods::Edit::Enable,
                },
                &mut slot,
            )
            .unwrap();
        assert_eq!(preview["blocked"], false);
        assert_eq!(preview["changes"].as_array().unwrap().len(), 1);
        assert!(mods.join("addon.jar.disabled").exists());
        work.execute(
            Op::Confirm {
                token: preview["token"].as_str().unwrap().to_owned(),
            },
            &mut slot,
        )
        .unwrap();
        let findings = report(work).unwrap().findings;
        assert_eq!(findings.len(), 1);
        assert_eq!(findings[0].severity, Severity::Unknown);
        assert_eq!(findings[0].actions, ["mods"]);
        assert_eq!(preview["warnings"], json!([findings[0].message]));
    })
}

#[test]
fn unavailable_index_still_binds_consent_to_the_file_set_and_rejects_races() {
    fixture("fabric", "1.20.1", |work, dir| {
        fs::write(dir.join("first.jar"), b"1").unwrap();
        let fallback_report = || fallback(&work.root, "cache".into()).unwrap();
        let before = fallback_report();
        assert_eq!(before.findings[0].id, "unreadable_mods");
        assert_eq!(before.active, 1);
        assert!(fallback(&work.root, super::super::scan::CHANGED.into()).is_err());
        fs::write(dir.join("off.jar.disabled"), b"2").unwrap();
        assert_eq!(fallback_report().fingerprint, before.fingerprint);
        fs::write(dir.join("second.jar"), b"3").unwrap();
        assert_ne!(fallback_report().fingerprint, before.fingerprint);
    });
}

#[test]
fn villages_revamped_neoforge_catalog_gap_is_not_a_game_failure() {
    fixture("neoforge", "26.1.2", |work, mods| {
        let file = "villages-revamped-v2.8.jar";
        let descriptor = r#"[[mods]]
modId="villages_revamped"
displayName="Villages Revamped"
version="2.8"
"#;
        let path = mods.join(file);
        archive(&path, &[("META-INF/neoforge.mods.toml", descriptor)]);
        let mut row = Entry::inspect(&path, file.into(), work.p, &work.stop).unwrap();
        assert!(row.error.is_none(), "{row:?}");
        row.origin = Some(Version {
            id: "VFixtures".into(),
            project_id: "VillagesTest".into(),
            game_versions: vec!["26.1.1".into()],
            loaders: vec!["forge".into()],
            ..Default::default()
        });
        assert!(analyze(std::slice::from_ref(&row), work).is_empty());
        // Real loader declarations still win even when catalog tags are absent.
        row.meta[0].deps.push(jar::Dep {
            id: "minecraft".into(),
            kind: "required".into(),
            range: "[1.20.1]".into(),
        });
        let actual = analyze(&[row], work);
        assert!(actual.iter().any(|f| f.hard() && f.detail.id == "game_version"));
    });
}
