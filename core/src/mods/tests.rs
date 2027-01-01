use super::*;
use crate::{manager::Manager, profiles};
use std::fs;
use std::io::Write;

pub(super) fn fixture(loader: &str, game: &str, test: impl FnOnce(&Work, &Path)) {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-4");
    let manager = Manager::open(data.clone()).unwrap();
    let id = manager
        .library(Some(profiles::Op::Create {
            optimize: true,
            name: "Проверка".into(),
            version: game.into(),
            loader: loader.into(),
            loader_version: None,
        }))
        .unwrap()
        .active;
    let p = profiles::get(&data, &id).unwrap();
    let work = Work {
        history: Default::default(),
        data: &data,
        p: &p,
        root: data.join("instances").join(id),
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    test(&work, dir.path())
}
pub(super) fn jar(path: &Path, id: &str, deps: Value) {
    let mut zip = zip::ZipWriter::new(fs::File::create(path).unwrap());
    zip.start_file("fabric.mod.json", zip::write::SimpleFileOptions::default())
        .unwrap();
    zip.write_all(
        json!({"schemaVersion":1,"id":id,"version":"1.0","depends":deps})
            .to_string()
            .as_bytes(),
    )
    .unwrap();
    zip.finish().unwrap();
}

#[test]
fn no_paths_or_arbitrary_urls_from_ui() {
    for op in [
        json!({"action":"local","path":"C:\\untrusted.jar"}),
        json!({"action":"plan","project":"abc","url":"https://example.invalid/a.jar"}),
        json!({"action":"confirm","token":"abc","actions":[]}),
        json!({"action":"edit","files":[],"mode":"erase"}),
    ] {
        assert!(serde_json::from_value::<Op>(op).is_err());
    }
}
#[test]
fn reactivating_local_addon_also_reactivates_disabled_dependency() {
    fixture("fabric", "1.20.1", |work, _| {
        let mods = work.root.join("mods");
        jar(&mods.join("lib.jar.disabled"), "samplelib", json!({}));
        jar(
            &mods.join("addon.jar.disabled"),
            "addon",
            json!({"samplelib":">=1.0"}),
        );
        let mut slot = None;
        let result = work
            .execute(
                Op::Edit {
                    files: vec!["addon.jar.disabled".into()],
                    mode: Edit::Enable,
                },
                &mut slot,
            )
            .unwrap();
        assert_eq!(result["changes"].as_array().unwrap().len(), 2);
        assert!(mods.join("lib.jar.disabled").exists());
        work.execute(
            Op::Confirm {
                token: result["token"].as_str().unwrap().into(),
            },
            &mut slot,
        )
        .unwrap();
        assert!(mods.join("lib.jar").exists() && mods.join("addon.jar").exists());
        assert_eq!(work.execute(Op::Check {}, &mut slot).unwrap(), json!([]));
        work.execute(Op::Undo {}, &mut slot).unwrap();
        assert!(mods.join("lib.jar.disabled").exists() && mods.join("addon.jar.disabled").exists());
    })
}
#[test]
fn incompatible_enable_produces_no_confirmation_token() {
    fixture("fabric", "1.20.1", |work, _| {
        let mods = work.root.join("mods");
        jar(
            &mods.join("addon.jar.disabled"),
            "addon",
            json!({"minecraft":">=1.21"}),
        );
        let mut slot = None;
        let plan = work
            .execute(
                Op::Edit {
                    files: vec!["addon.jar.disabled".into()],
                    mode: Edit::Enable,
                },
                &mut slot,
            )
            .unwrap();
        assert!(slot.is_none());
        assert_eq!(plan["blocked"], true);
        assert_eq!(plan["token"], "");
        assert!(!mods.join("addon.jar").exists());
    })
}
#[test]
fn neoforge_1211_support_matrix_is_narrow() {
    for (game, compatible) in [("1.21.1", true), ("1.21.4", false)] {
        fixture("neoforge", game, |work, _| {
            let mut jar =
                zip::ZipWriter::new(fs::File::create(work.root.join("mods/api.jar")).unwrap());
            jar.start_file(
                "META-INF/neoforge.mods.toml",
                zip::write::SimpleFileOptions::default(),
            )
            .unwrap();
            jar.write_all(
                br#"
[[mods]]
modId="api"
version="1.0"
[[dependencies.api]]
modId="minecraft"
type="required"
versionRange="[1.21, 1.21.1)"
"#,
            )
            .unwrap();
            jar.finish().unwrap();
            let issues = work.execute(Op::Check {}, &mut None).unwrap();
            assert_eq!(issues == json!([]), compatible, "{issues}");
        });
    }
}
#[test]
fn expired_previews_cannot_touch_mods() {
    fixture("fabric", "1.20.1", |work, _| {
        let file = work.root.join("mods/keep.jar");
        jar(&file, "keep", json!({}));
        let mut slot = None;
        work.execute(
            Op::Edit {
                files: vec!["keep.jar".into()],
                mode: Edit::Remove,
            },
            &mut slot,
        )
        .unwrap();
        let pending = slot.as_mut().unwrap();
        pending.expires = Instant::now();
        let token = pending.token.clone();
        assert_eq!(
            work.execute(Op::Confirm { token }, &mut slot).unwrap_err(),
            EXPIRED
        );
        assert!(file.exists() && slot.is_none());
    })
}

#[test]
#[ignore = "uses the public Modrinth API and CDN to verify local JAR recognition and a dependency"]
fn local_import_identified_by_digest_not_name() {
    fixture("forge", "1.20.1", |work, tmp| {
        let api = work.api().unwrap();
        let version = api.version("Y0IgdaoP").unwrap();
        let file = version.files.iter().find(|f| f.primary).unwrap();
        let local = tmp.join("Переименованный файл.jar");
        api.download(file, &local).unwrap();
        let mut cache = Cache::open(work.data).unwrap();
        let (snapshot, entries) = cache.scan(&work.root, work.p, &work.stop).unwrap();
        let mut draft = plan::Draft::new(work, &cache, entries);
        draft.local(&local).unwrap();
        let mut slot = None;
        let preview = draft.finish(snapshot, &mut slot).unwrap();
        assert_eq!(preview["changes"].as_array().unwrap().len(), 2, "{preview}");
        assert_eq!(preview["changes"][1]["name"], "Balm");
        assert_eq!(fs::read_dir(work.root.join("mods")).unwrap().count(), 0);
        let installed = work
            .execute(
                Op::Confirm {
                    token: preview["token"].as_str().unwrap().into(),
                },
                &mut slot,
            )
            .unwrap();
        assert!(installed["items"]
            .as_array()
            .unwrap()
            .iter()
            .any(|e| e["file"] == "Переименованный файл.jar"
                && e["name"] == "Waystones"
                && e["source"] == "Modrinth"));
        assert_eq!(work.execute(Op::Check {}, &mut slot).unwrap(), json!([]));
        work.execute(Op::Undo {}, &mut slot).unwrap();
        assert_eq!(fs::read_dir(work.root.join("mods")).unwrap().count(), 0);
        assert!(local.exists());
    })
}

#[test]
fn abandoned_previews_are_cleaned_without_touching_unrelated_files() {
    let dir = tempfile::tempdir().unwrap();
    let preview = dir.path().join(".bh/mod-preview-0123456789abcdefghijkLMN");
    fs::create_dir_all(&preview).unwrap();
    let staged = preview.join("abcdabcdabcdabcdabcdabcdabcdabcd.part");
    let partial = preview.join("fetch-0123456789abcdefghijkLMN.part");
    let personal = preview.join("keep.jar");
    for path in [&staged, &partial, &personal] {
        fs::write(path, b"keep").unwrap();
    }
    clean_previews(dir.path());
    assert!(!staged.exists() && !partial.exists());
    assert_eq!(fs::read(personal).unwrap(), b"keep");
}

#[test]
fn jar_to_zip_to_jar_graph_is_atomic_and_diagnosed_by_content() {
    use api::fixture as test;
    let _offline = test::offline();
    fixture("fabric", "1.21.1", |work, _| {
        test::seed(work.data, "Addon", "fabric", &["Sand"]);
        test::seed(work.data, "Sand", "minecraft", &["Shadows", "Addon"]);
        test::seed(work.data, "Shadows", "iris", &["Lib"]);
        test::seed(work.data, "Lib", "fabric", &[]);
        let plan = || Op::Plan {
            project: "Addon".into(),
            version: "".into(),
        };
        let confirm = |v: &Value| Op::Confirm {
            token: v["token"].as_str().unwrap().to_string(),
        };
        let mut slot = None;
        let paths = [
            "mods/Addon.jar",
            "mods/Lib.jar",
            "resourcepacks/Sand.zip",
            "shaderpacks/Shadows.zip",
        ];
        let view = work.execute(plan(), &mut slot).unwrap();
        assert_eq!(view["blocked"], false, "{view}");
        assert_eq!(view["changes"].as_array().unwrap().len(), 4);
        for path in &paths {
            assert!(!work.root.join(path).exists());
        }
        // Force a late failure in the JAR journal, after both ZIPs have been
        // published. No graphics file may survive the rollback.
        let staged = slot.as_ref().unwrap()._dir.as_ref().unwrap().path();
        let file = fs::read_dir(staged)
            .unwrap()
            .next()
            .unwrap()
            .unwrap()
            .path();
        fs::write(file, b"corrupted").unwrap();
        assert!(work.execute(confirm(&view), &mut slot).is_err());
        for path in &paths {
            assert!(!work.root.join(path).exists(), "{path}");
        }
        let view = work.execute(plan(), &mut slot).unwrap();
        work.execute(confirm(&view), &mut slot).unwrap();
        for path in &paths {
            assert!(work.root.join(path).exists(), "{path}");
        }
        let check = || work.execute(Op::Check {}, &mut None).unwrap();
        assert_eq!(check(), json!([]));
        fs::rename(
            work.root.join(paths[2]),
            work.root.join("resourcepacks/moved.zip"),
        )
        .unwrap();
        assert_eq!(check(), json!([]));
        fs::remove_file(work.root.join("resourcepacks/moved.zip")).unwrap();
        assert!(!check().as_array().unwrap().is_empty());
        let repair = work.execute(Op::Repair {}, &mut slot).unwrap();
        work.execute(confirm(&repair), &mut slot).unwrap();
        assert_eq!(check(), json!([]));
        assert!(work.root.join(paths[2]).exists());
    })
}

#[test]
fn compatible_installed_zip_is_reused_and_disabled_copy_reactivated() {
    use api::fixture as test;
    let _offline = test::offline();
    fixture("fabric", "1.21.1", |work, _| {
        test::seed(work.data, "One", "fabric", &["Sea"]);
        test::seed(work.data, "Two", "fabric", &["Sea"]);
        test::seed(work.data, "Three", "fabric", &["Sea"]);
        let content = test::seed(work.data, "Sea", "minecraft", &[]);
        let mut slot = None;
        let mut install = |project: &str| {
            let view = work
                .execute(
                    Op::Plan {
                        project: project.into(),
                        version: String::new(),
                    },
                    &mut slot,
                )
                .unwrap();
            assert_eq!(view["blocked"], false, "{view}");
            work.execute(
                Op::Confirm {
                    token: view["token"].as_str().unwrap().into(),
                },
                &mut slot,
            )
            .unwrap();
            view["changes"].as_array().unwrap().len()
        };
        let dir = work.root.join("resourcepacks");
        let target = dir.join("Sea.zip");
        let renamed = dir.join("Любимое море.zip");
        assert_eq!(install("One"), 2);
        fs::rename(&target, &renamed).unwrap();
        assert_eq!(install("Two"), 1);
        assert!(renamed.is_file() && !target.exists());
        fs::rename(&renamed, dir.join("Любимое море.zip.disabled")).unwrap();
        assert_eq!(install("Three"), 2);
        assert_eq!(fs::read(renamed).unwrap(), content);
        assert_eq!(fs::read_dir(dir).unwrap().count(), 1);
    })
}

#[test]
fn starter_transaction_installs_dependencies_exactly_once() {
    fixture("fabric", "1.21.1", |work, _| {
        let _offline = api::fixture::offline();
        assert!(starter_pending(work.data, work.p));
        for (id, req) in [
            ("AANobbMI", vec![]),
            ("YL57xq9U", vec!["AANobbMI", "TestApi"]),
            ("gvQqBUqZ", vec![]),
            ("TestApi", vec![]),
            (starter::FABRIC_API, vec![]),
        ] {
            api::fixture::seed(work.data, id, "fabric", &req);
        }
        // Project exists but offers a different loader only.
        api::fixture::seed(work.data, "sk9rgfiA", "minecraft", &[]);
        assert_eq!(work.optimize().unwrap()["changed"], true);
        assert_eq!(scan::snapshot(&work.root).unwrap().len(), 5);
        assert!(!starter_pending(work.data, work.p));
        for name in scan::snapshot(&work.root).unwrap().keys() {
            fs::remove_file(work.root.join("mods").join(name)).unwrap();
        }
        assert_eq!(work.optimize().unwrap()["changed"], false);
        assert!(scan::snapshot(&work.root).unwrap().is_empty());
    });
}

#[test]
fn starter_fabric_api_is_shared_with_direct_and_transitive_dependencies() {
    fixture("fabric", "1.21.1", |w, _| {
        use starter::{FABRIC_API, IRIS, SODIUM};
        let _offline = api::fixture::offline();
        for (project, required) in [
            (SODIUM, vec![FABRIC_API]),
            (IRIS, vec![SODIUM, FABRIC_API]),
            (FABRIC_API, vec!["SharedLib"]),
            ("SharedLib", vec!["NestedLib"]),
            ("NestedLib", vec![]),
        ] {
            api::fixture::seed(w.data, project, "fabric", &required);
        }
        assert_eq!(w.optimize().unwrap()["changed"], true);
        let names = scan::snapshot(&w.root).unwrap();
        assert_eq!(names.len(), 5);
        for id in [SODIUM, IRIS, FABRIC_API, "SharedLib", "NestedLib"] {
            assert!(names.contains_key(&format!("{id}.jar")));
        }
        assert!(!starter::is_optimizer(FABRIC_API));
    });
}

#[test]
fn starter_off_still_installs_required_mod_dependencies() {
    fixture("fabric", "1.21.1", |w, _| {
        let _offline = api::fixture::offline();
        profiles::save_key(w.data, &format!("bh4:starter:{}", w.p.id), "off").unwrap();
        assert_eq!(w.optimize().unwrap()["changed"], false);
        for (id, deps) in [
            ("ManualMod", vec!["RequiredLib"]),
            ("RequiredLib", vec!["NestedLib"]),
            ("NestedLib", vec![]),
        ] {
            api::fixture::seed(w.data, id, "fabric", &deps);
        }
        let mut slot = None;
        let plan = w
            .execute(
                Op::Plan {
                    project: "ManualMod".into(),
                    version: String::new(),
                },
                &mut slot,
            )
            .unwrap();
        w.execute(
            Op::Confirm {
                token: plan["token"].as_str().unwrap().into(),
            },
            &mut slot,
        )
        .unwrap();
        let names = scan::snapshot(&w.root).unwrap();
        assert_eq!(names.len(), 3);
        for id in ["ManualMod", "RequiredLib", "NestedLib"] {
            assert!(names.contains_key(&format!("{id}.jar")));
        }
    });
}

#[test]
fn manual_renderer_download_does_not_install_undeclared_fabric_api() {
    for existing in [None, Some("Мой API.jar"), Some("Мой API.jar.disabled")] {
        fixture("fabric", "1.21.1", |w, _| {
            use starter::{FABRIC_API, SODIUM};
            let _offline = api::fixture::offline();
            api::fixture::seed(w.data, SODIUM, "fabric", &[]);
            api::fixture::seed(w.data, FABRIC_API, "fabric", &[]);
            if let Some(file) = existing {
                jar(&w.root.join("mods").join(file), "fabric-api", json!({}));
            }
            let mut slot = None;
            let preview = w
                .execute(
                    Op::Plan {
                        project: SODIUM.into(),
                        version: String::new(),
                    },
                    &mut slot,
                )
                .unwrap();
            w.execute(
                Op::Confirm {
                    token: preview["token"].as_str().unwrap().into(),
                },
                &mut slot,
            )
            .unwrap();
            let names = scan::snapshot(&w.root).unwrap();
            assert_eq!(names.len(), if existing.is_some() { 2 } else { 1 });
            assert!(!names.contains_key("P7dR8mSH.jar"));
            if let Some(file) = existing {
                assert!(names.contains_key(file));
            }
        });
    }
}

#[test]
fn starter_api_lookup_outage_leaves_retry_and_no_partial_install() {
    fixture("fabric", "1.21.1", |w, _| {
        let _offline = api::fixture::offline();
        api::fixture::seed(w.data, starter::SODIUM, "fabric", &[]);
        assert!(w.optimize().is_err());
        assert!(scan::snapshot(&w.root).unwrap().is_empty());
        assert!(starter_pending(w.data, w.p));
        api::fixture::seed(w.data, starter::FABRIC_API, "fabric", &[]);
        assert_eq!(w.optimize().unwrap()["changed"], true);
        assert_eq!(scan::snapshot(&w.root).unwrap().len(), 2);
    });
}

#[test]
fn starter_r42_only_completes_untouched_single_batch_once() {
    use starter::{FABRIC_API, IRIS, SODIUM};
    for change in ["none", "disabled", "manually-added", "changed", "no-ledger"] {
        fixture("fabric", "1.21.1", |w, _| {
            let _offline = api::fixture::offline();
            let ids = [SODIUM, IRIS, "gvQqBUqZ"];
            for id in ids {
                api::fixture::seed(w.data, id, "fabric", &[]);
            }
            // Simulate R42: the legacy transaction has no API root or marker.
            let roots = ids.into_iter().map(|p| (p.into(), String::new())).collect();
            let (plan, extra) = w.prepare_batch(&roots, &[], true).unwrap();
            assert!(extra.is_empty());
            assert!(plan.unwrap().apply(w).unwrap());
            profiles::open(w.data)
                .unwrap()
                .execute(
                    "DELETE FROM settings WHERE key=?1",
                    [format!("bh4:starter:{}", w.p.id)],
                )
                .unwrap();
            let dir = w.root.join("mods");
            let sodium = dir.join("AANobbMI.jar");
            match change {
                "disabled" => fs::rename(&sodium, dir.join("a.jar.disabled")).unwrap(),
                "manually-added" => jar(&dir.join("x.jar"), "local", json!({})),
                "changed" => jar(&sodium, "different", json!({})),
                "no-ledger" => fs::remove_file(w.root.join(".bh/mod-history-v1.json")).unwrap(),
                _ => {}
            };
            let old = scan::snapshot(&w.root).unwrap();
            api::fixture::seed(w.data, FABRIC_API, "fabric", &[]);
            let api_path = dir.join("P7dR8mSH.jar");
            assert_eq!(w.complete_fabric_starter().unwrap(), change == "none");
            assert_eq!(api_path.exists(), change == "none");
            if change == "none" {
                fs::remove_file(api_path).unwrap();
                assert!(!w.complete_fabric_starter().unwrap());
            }
            assert_eq!(old, scan::snapshot(&w.root).unwrap());
        });
    }
}

#[test]
fn starter_does_not_override_manual_files_or_vanilla() {
    fixture("vanilla", "1.21.1", |w, _| {
        assert!(!starter_pending(w.data, w.p))
    });
    fixture("forge", "1.20.1", |w, _| {
        fs::write(w.root.join("mods/manual.jar.disabled"), b"keep").unwrap();
        assert_eq!(w.optimize().unwrap()["changed"], false);
        assert!(!starter_pending(w.data, w.p));
        assert_eq!(
            fs::read(w.root.join("mods/manual.jar.disabled")).unwrap(),
            b"keep"
        );
    });
}

#[test]
#[ignore = "real Modrinth search, release metadata and JAR in a temporary profile"]
fn sodium_neoforge_live_catalog_install() {
    fixture("neoforge", "1.21.10", |work, _| {
        let project = starter::SODIUM;
        let page = work
            .browse(Op::Search {
                source: Source::Modrinth,
                query: "sodium".into(),
                sort: "relevance".into(),
                category: String::new(),
                offset: 0,
            })
            .unwrap();
        let hits = page["hits"].as_array().unwrap();
        assert!(hits.iter().any(|h| h["id"] == project));
        eprintln!(
            "Verified {} hits for Sodium on NeoForge 1.21.10",
            hits.len()
        );
        // Reopen via a new read-only SQLite snapshot before opening any
        // version picker. A cached batch must stand on its own.
        let started = Instant::now();
        let cached = Api::snapshot(work.data, Default::default())
            .unwrap()
            .search("1.21.10", "neoforge", "sodium", "relevance", "", 0)
            .unwrap();
        assert_eq!(
            cached
                .hits
                .iter()
                .map(|h| h.id.as_str())
                .collect::<Vec<_>>(),
            hits.iter()
                .map(|h| h["id"].as_str().unwrap())
                .collect::<Vec<_>>()
        );
        eprintln!(
            "Same ordered list from offline cache in {:?}",
            started.elapsed()
        );
        let list = |preview| {
            work.browse(Op::Versions {
                project: project.into(),
                preview,
            })
            .unwrap()
        };
        let versions = list(false);
        assert_eq!(list(true)["versions"], versions);
        assert!(versions
            .as_array()
            .unwrap()
            .iter()
            .any(|v| v["id"] == "PdQpfqPZ"));
        let mut pending = None;
        let plan = work
            .execute(
                Op::Plan {
                    project: project.into(),
                    version: "PdQpfqPZ".into(),
                },
                &mut pending,
            )
            .unwrap();
        assert_eq!(plan["blocked"], false, "{plan}");
        work.execute(
            Op::Confirm {
                token: plan["token"].as_str().unwrap().into(),
            },
            &mut pending,
        )
        .unwrap();
        let inventory = work.inventory().unwrap();
        let installed = &inventory["items"][0];
        assert_eq!(installed["project"], project);
        assert_eq!(installed["file"], "sodium-neoforge-0.7.3+mc1.21.10.jar");
        assert_eq!(installed["issues"], json!([]));
        eprintln!("Installed {} with no diagnostic issues", installed["file"]);
    });
}

#[test]
fn starter_installs_loader_specific_sets_with_shared_dependencies_once() {
    use starter::*;
    for (loader, game, expected) in [
        (
            "fabric",
            "1.21.1",
            vec![SODIUM, IRIS, LITHIUM, FABRIC_API, FERRITECORE, MOD_MENU],
        ),
        (
            "neoforge",
            "1.21.10",
            vec![SODIUM, IRIS, LITHIUM, FERRITECORE],
        ),
        (
            "forge",
            "1.20.1",
            vec![EMBEDDIUM, OCULUS, FERRITECORE, MODERNFIX],
        ),
    ] {
        fixture(loader, game, |work, _| {
            let _offline = api::fixture::offline();
            for &id in &expected {
                let required: &[&str] = match id {
                    IRIS => &[SODIUM],
                    OCULUS => &[EMBEDDIUM],
                    MOD_MENU => &[FABRIC_API],
                    _ => &[],
                };
                api::fixture::seed_game(work.data, id, loader, required, game);
            }
            assert_eq!(work.optimize().unwrap()["changed"], true, "{loader}");
            let names = scan::snapshot(&work.root).unwrap();
            assert_eq!(names.len(), expected.len(), "{loader} {names:?}");
            for id in expected {
                assert!(names.contains_key(&format!("{id}.jar")), "{loader} {id}");
            }
            assert_eq!(work.optimize().unwrap()["changed"], false);
            assert_eq!(scan::snapshot(&work.root).unwrap(), names);
        });
    }
}

#[test]
fn starter_skips_only_unresolvable_extra_and_wrong_game_release() {
    use starter::*;
    fixture("fabric", "1.21.1", |work, _| {
        let _offline = api::fixture::offline();
        for id in [FABRIC_API, SODIUM, IRIS, MOD_MENU] {
            api::fixture::seed(work.data, id, "fabric", &[]);
        }
        api::fixture::seed(work.data, FERRITECORE, "fabric", &["MissingLib"]);
        api::fixture::seed_game(work.data, LITHIUM, "fabric", &[], "1.20.1");
        assert_eq!(work.optimize().unwrap()["changed"], true);
        let names = scan::snapshot(&work.root).unwrap();
        assert_eq!(names.len(), 4, "{names:?}");
        for id in [FABRIC_API, SODIUM, IRIS, MOD_MENU] {
            assert!(names.contains_key(&format!("{id}.jar")));
        }
    });
}

#[test]
#[ignore = "opt in to official HTTPS sources (Modrinth and OptiFine)"]
fn starter_live_new_profiles() {
    for (loader, game, ids) in [
        (
            "forge",
            "1.20.1",
            &["embeddium", "oculus", "ferritecore", "modernfix"][..],
        ),
        (
            "fabric",
            "1.20.1",
            &[
                "sodium",
                "iris",
                "lithium",
                "fabric-api",
                "ferritecore",
                "modmenu",
            ],
        ),
        (
            "fabric",
            "1.21.1",
            &[
                "sodium",
                "iris",
                "lithium",
                "fabric-api",
                "ferritecore",
                "modmenu",
            ],
        ),
        (
            "fabric",
            "1.21.4",
            &[
                "sodium",
                "iris",
                "lithium",
                "fabric-api",
                "ferritecore",
                "modmenu",
            ],
        ),
        (
            "neoforge",
            "1.21.1",
            &["sodium", "iris", "lithium", "ferritecore"],
        ),
        (
            "neoforge",
            "1.21.10",
            &["sodium", "iris", "lithium", "ferritecore"],
        ),
        ("forge", "1.8.9", &["optifine"]),
    ] {
        if std::env::var("BH_STARTER_TARGET").is_ok_and(|v| v != format!("{loader}-{game}")) {
            continue;
        }
        fixture(loader, game, |work, _| {
            assert_eq!(work.optimize().unwrap()["changed"], true);
            let result = work.inventory().unwrap();
            let actual: Vec<_> = result["items"]
                .as_array()
                .unwrap()
                .iter()
                .flat_map(|row| {
                    row["ids"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .filter_map(Value::as_str)
                })
                .collect();
            let files = result["items"].as_array().unwrap();
            let names = files
                .iter()
                .map(|v| v["file"].as_str().unwrap())
                .collect::<Vec<_>>();
            let projects = files
                .iter()
                .filter_map(|v| v["project"].as_str())
                .collect::<Vec<_>>();
            assert!(
                projects
                    .iter()
                    .filter(|&&p| matches!(p, "sk9rgfiA" | "AANobbMI" | "4ZqxOvjD"))
                    .count()
                    <= 1
            );
            assert!(
                projects
                    .iter()
                    .filter(|&&p| matches!(p, "YL57xq9U" | "GchcoXML"))
                    .count()
                    <= 1
            );
            eprintln!("{loader}/{game} {names:?}");
            assert!(ids.iter().all(|id| actual.contains(id)));
        })
    }
}

/// Real installs stay inside a fresh temp directory. Minecraft is not executed.
#[test]
#[ignore = "HTTPS Modrinth and CDN. Exercise Waystones and Balm across supported mod loaders"]
fn live_dependency_matrix() {
    for (loader, game) in [
        ("forge", "1.20.1"),
        ("fabric", "1.20.1"),
        ("neoforge", "1.21.10"),
    ] {
        if std::env::var("BH_MATRIX_LOADER").is_ok_and(|s| s != loader) {
            continue;
        }
        fixture(loader, game, |work, _| {
            let mut pending = None;
            let mut apply = |op: Op| {
                let draft = work.execute(op, &mut pending).unwrap();
                assert_eq!(draft["blocked"], false, "{draft}");
                if draft["token"] != "" {
                    work.execute(
                        Op::Confirm {
                            token: draft["token"].as_str().unwrap().into(),
                        },
                        &mut pending,
                    )
                    .unwrap();
                }
                draft
            };
            let plan = || Op::Plan {
                project: "LOpKHB2A".into(),
                version: String::new(),
            };
            let install = apply(plan());
            let inventory = work.inventory().unwrap();
            let rows = inventory["items"].as_array().unwrap();
            eprintln!(
                "{loader}/{game} {:?}",
                rows.iter()
                    .map(|r| r["file"].as_str().unwrap())
                    .collect::<Vec<_>>()
            );
            assert!(install["changes"].as_array().unwrap().len() >= 2);
            for id in ["LOpKHB2A", "MBAkmtvl"] {
                assert_eq!(
                    rows.iter()
                        .filter(|v| v["project"] == id && v["enabled"] == true)
                        .count(),
                    1,
                    "{inventory}"
                );
            }
            assert!(rows.iter().all(|r| r["issues"] == json!([])), "{inventory}");
            let get = |id: &str| {
                rows.iter().find(|r| r["project"] == id).unwrap()["file"]
                    .as_str()
                    .unwrap()
                    .to_owned()
            };
            let balm = get("MBAkmtvl");
            let mods = work.root.join("mods");
            let data = fs::read(mods.join(&balm)).unwrap();
            assert_eq!(work.execute(plan(), &mut None).unwrap_err(), CATALOG_INSTALLED);
            apply(Op::Edit {
                files: vec![get("LOpKHB2A")],
                mode: Edit::Remove,
            });
            let renamed = "local-library.jar";
            fs::rename(mods.join(&balm), mods.join(format!("{renamed}.disabled"))).unwrap();
            let reactivate = apply(plan());
            assert!(reactivate["changes"]
                .as_array()
                .unwrap()
                .iter()
                .any(|c| c["action"] == "Включить"));
            assert_eq!(fs::read(mods.join(renamed)).unwrap(), data);
            assert_eq!(
                work.inventory().unwrap()["items"].as_array().unwrap().len(),
                rows.len()
            );
            assert_eq!(work.execute(Op::Check {}, &mut None).unwrap(), json!([]));
            eprintln!("{loader}/{game} PASS install, reject repeat, reuse renamed disabled library, no duplicate dependency, diagnostics clean");
        });
    }
}

#[test]
fn catalog_name_collision_and_dependency_collision_preserve_local_bytes() {
    fixture("fabric", "1.21.1", |work, _| {
        let _offline = api::fixture::offline();
        let library = api::fixture::seed(work.data, "Library", "fabric", &[]);
        let root = api::fixture::seed(work.data, "Example", "fabric", &["Library"]);
        let mods = work.root.join("mods");
        jar(&mods.join("EXAMPLE.jar"), "personal", json!({}));
        jar(&mods.join("Library.jar"), "unrelated", json!({}));
        let before = scan::snapshot(&work.root).unwrap();
        let mut slot = None;
        let plan = || Op::Plan {
            project: "Example".into(),
            version: String::new(),
        };
        let view = work.execute(plan(), &mut slot).unwrap();
        assert_eq!(view["blocked"], false, "{view}");
        assert_eq!(scan::snapshot(&work.root).unwrap(), before);
        work.execute(
            Op::Confirm {
                token: view["token"].as_str().unwrap().into(),
            },
            &mut slot,
        )
        .unwrap();
        for (prefix, expected) in [("Example (1).jar", root), ("Library-bh-", library)] {
            let name = fs::read_dir(&mods)
                .unwrap()
                .flatten()
                .find(|e| e.file_name().to_string_lossy().starts_with(prefix))
                .unwrap();
            assert_eq!(fs::read(name.path()).unwrap(), expected);
        }
        assert_eq!(work.execute(plan(), &mut slot).unwrap_err(), CATALOG_INSTALLED);
        assert!(slot.is_none());
        assert_eq!(scan::snapshot(&work.root).unwrap().len(), 4);
        work.execute(Op::Undo {}, &mut slot).unwrap();
        assert_eq!(scan::snapshot(&work.root).unwrap(), before);
    });
}

#[test]
fn disabled_dependency_with_occupied_active_name_gets_its_own_leaf() {
    fixture("fabric", "1.21.1", |work, _| {
        let _offline = api::fixture::offline();
        let lib = api::fixture::seed(work.data, "Library", "fabric", &[]);
        api::fixture::seed(work.data, "Example", "fabric", &["Library"]);
        let mods = work.root.join("mods");
        let occupied = mods.join("personal.jar");
        let inactive = mods.join("personal.jar.disabled");
        jar(&occupied, "other", json!({}));
        let original = fs::read(&occupied).unwrap();
        fs::write(&inactive, &lib).unwrap();
        let before = scan::snapshot(&work.root).unwrap();
        let mut slot = None;
        let view = work
            .execute(
                Op::Plan {
                    project: "Example".into(),
                    version: String::new(),
                },
                &mut slot,
            )
            .unwrap();
        assert_eq!(view["blocked"], false, "{view}");
        work.execute(
            Op::Confirm {
                token: view["token"].as_str().unwrap().into(),
            },
            &mut slot,
        )
        .unwrap();
        assert_eq!(fs::read(&occupied).unwrap(), original);
        assert!(!inactive.exists());
        assert_eq!(scan::snapshot(&work.root).unwrap().len(), 3);
        work.execute(Op::Undo {}, &mut slot).unwrap();
        assert_eq!(fs::read(&inactive).unwrap(), lib);
        assert_eq!(fs::read(&occupied).unwrap(), original);
        assert_eq!(
            scan::snapshot(&work.root)
                .unwrap()
                .keys()
                .collect::<Vec<_>>(),
            before.keys().collect::<Vec<_>>()
        );
    });
}

#[test]
fn manually_copied_library_satisfies_unpinned_edge_without_duplicate() {
    fixture("fabric", "1.21.1", |work, _| {
        let _offline = api::fixture::offline();
        api::fixture::seed(work.data, "Example", "fabric", &["MBAkmtvl"]);
        let original = work.root.join("mods/My Own Library.jar");
        jar(&original, "balm", json!({"minecraft":"1.21.1"}));
        let original_bytes = fs::read(&original).unwrap();
        let mut slot = None;
        let preview = work
            .execute(
                Op::Plan {
                    project: "Example".into(),
                    version: String::new(),
                },
                &mut slot,
            )
            .unwrap();
        assert_eq!(preview["blocked"], false, "{preview}");
        assert_eq!(preview["changes"].as_array().unwrap().len(), 1);
        work.execute(
            Op::Confirm {
                token: preview["token"].as_str().unwrap().into(),
            },
            &mut slot,
        )
        .unwrap();
        assert_eq!(fs::read(&original).unwrap(), original_bytes);
        assert_eq!(work.execute(Op::Check {}, &mut slot).unwrap(), json!([]));
        assert_eq!(scan::snapshot(&work.root).unwrap().len(), 2);
    });
}

#[test]
fn disabled_library_selection_checks_game_range_and_both_sides_of_a_conflict() {
    fixture("fabric", "1.20.1", |work, _| {
        let _offline = api::fixture::offline();
        let mods = work.root.join("mods");
        let add = |file: &str, version: &str, requires: Value, conflicts: Value| {
            let mut zip = zip::ZipWriter::new(fs::File::create(mods.join(file)).unwrap());
            zip.start_file("fabric.mod.json", zip::write::SimpleFileOptions::default())
                .unwrap();
            zip.write_all(json!({"schemaVersion":1,"id":"samplelib","version":version,"depends":requires, "breaks":conflicts}).to_string().as_bytes()).unwrap();
            zip.finish().unwrap();
        };
        add("a.jar.disabled", "1.0", json!({}), json!({}));
        add(
            "b.jar.disabled",
            "2.0",
            json!({"minecraft":">=1.21"}),
            json!({}),
        );
        add("c.jar.disabled", "2.1", json!({}), json!({"addon":"*"}));
        add("d.jar.disabled", "2.2", json!({"nestedlib":"*"}), json!({}));
        jar(&mods.join("nested.jar.disabled"), "nestedlib", json!({}));
        jar(
            &mods.join("parent.jar.disabled"),
            "addon",
            json!({"samplelib":">=2.0"}),
        );
        let mut slot = None;
        let contents = || {
            scan::snapshot(&work.root)
                .unwrap()
                .into_keys()
                .map(|name| (name.clone(), fs::read(mods.join(name)).unwrap()))
                .collect::<std::collections::BTreeMap<_, _>>()
        };
        let original = contents();
        let before = scan::snapshot(&work.root).unwrap();
        let view = work
            .execute(
                Op::Edit {
                    files: vec!["parent.jar.disabled".into()],
                    mode: Edit::Enable,
                },
                &mut slot,
            )
            .unwrap();
        assert_eq!(view["blocked"], false, "{view}");
        assert_eq!(scan::snapshot(&work.root).unwrap(), before);
        work.execute(
            Op::Confirm {
                token: view["token"].as_str().unwrap().into(),
            },
            &mut slot,
        )
        .unwrap();
        assert_eq!(work.execute(Op::Check {}, &mut slot).unwrap(), json!([]));
        for file in [
            "a.jar.disabled",
            "b.jar.disabled",
            "c.jar.disabled",
            "d.jar",
            "parent.jar",
            "nested.jar",
        ] {
            assert!(mods.join(file).is_file(), "{file}");
        }
        work.execute(Op::Undo {}, &mut slot).unwrap();
        assert_eq!(contents(), original);
    });
}

#[test]
fn forge_and_neoforge_reactivate_only_the_library_accepted_by_all_dependents() {
    for (loader, game, descriptor) in [
        ("forge", "1.20.1", "META-INF/mods.toml"),
        ("neoforge", "1.21.10", "META-INF/neoforge.mods.toml"),
    ] {
        fixture(loader, game, |work, _| {
            let _offline = api::fixture::offline();
            let mods = work.root.join("mods");
            let add = |file: &str, id: &str, version: &str, range: &str| {
                let mut zip = zip::ZipWriter::new(fs::File::create(mods.join(file)).unwrap());
                zip.start_file(descriptor, zip::write::SimpleFileOptions::default())
                    .unwrap();
                writeln!(zip, "[[mods]]\nmodId='{id}'\nversion='{version}'").unwrap();
                if !range.is_empty() {
                    let req = if loader == "forge" {
                        "mandatory=true"
                    } else {
                        "type='required'"
                    };
                    writeln!(
                        zip,
                        "[[dependencies.{id}]]\nmodId='samplelib'\n{req}\nversionRange='{range}'"
                    )
                    .unwrap();
                }
                zip.finish().unwrap();
            };
            add("api1.jar.disabled", "samplelib", "1.0", "");
            add("api2.jar.disabled", "samplelib", "2.0", "");
            add("api3.jar.disabled", "samplelib", "3.0", "");
            add("first.jar.disabled", "first", "1.0", "[1,3)");
            add("second.jar.disabled", "second", "1.0", "[2,4)");
            let mut slot = None;
            let view = work
                .execute(
                    Op::Edit {
                        files: vec!["first.jar.disabled".into(), "second.jar.disabled".into()],
                        mode: Edit::Enable,
                    },
                    &mut slot,
                )
                .unwrap();
            assert_eq!(view["blocked"], false, "{loader}: {view}");
            assert_eq!(view["changes"].as_array().unwrap().len(), 3);
            work.execute(
                Op::Confirm {
                    token: view["token"].as_str().unwrap().into(),
                },
                &mut slot,
            )
            .unwrap();
            assert_eq!(work.execute(Op::Check {}, &mut slot).unwrap(), json!([]));
            for file in [
                "api1.jar.disabled",
                "api2.jar",
                "api3.jar.disabled",
                "first.jar",
                "second.jar",
            ] {
                assert!(mods.join(file).is_file(), "{loader}: {file}");
            }
        });
    }
}

#[test]
fn offline_local_import_ignores_catalog_gaps_preserves_safety_and_content_identity() {
    let _offline = api::fixture::offline();
    fixture("fabric", "1.21.1", |w, tmp| {
        let known = tmp.join("my mod.jar");
        let body = api::fixture::seed_game(w.data, "KnownMod", "fabric", &[], "1.20.1");
        fs::write(&known, &body).unwrap();
        let custom = tmp.join("custom.jar");
        jar(&custom, "custom", json!({}));
        let mut slot = None;
        for path in [&known, &custom] {
            let preview = w.execute(Op::Local { path: Some(path.clone()) }, &mut slot).unwrap();
            assert_eq!(preview["warnings"], json!([]), "{preview}");
            assert_eq!(preview["blocked"], false);
            w.execute(Op::Confirm {
                token: preview["token"].as_str().unwrap().into(),
            }, &mut slot).unwrap();
            assert_eq!(fs::read(path).unwrap(),
                       fs::read(w.root.join("mods").join(path.file_name().unwrap())).unwrap());
        }
        let mut change = || w.execute(Op::Local { path: Some(custom.clone()) }, &mut slot);
        fs::write(&custom, &body).unwrap();
        let again = change().unwrap();
        assert_eq!(again["changes"].as_array().unwrap().len(), 1);
        assert_eq!(again["changes"][0]["file"], "custom (1).jar");
        assert_eq!(again["blocked"], false);
        assert_ne!(again["token"], "");
        jar(&custom, "wrong", json!({"minecraft": "1.20.1"}));
        let wrong = change().unwrap();
        assert_eq!(wrong["blocked"], true);
        assert_eq!(wrong["token"], "");
        fs::write(&custom, b"broken").unwrap();
        assert!(change().is_err());
        assert_eq!(scan::snapshot(&w.root).unwrap().len(), 2);
    });
}

#[test]
fn dependency_install_is_atomic_under_cancel_and_changed_target() {
    let _offline = api::fixture::offline();
    fixture("fabric", "1.21.1", |w, _| {
        for (project, deps) in [("RootMod", vec!["FirstLib", "OtherLib"]),
                                ("FirstLib", vec!["CommonLib"]),
                                ("OtherLib", vec!["CommonLib"]),
                                ("CommonLib", vec![])] {
            api::fixture::seed(w.data, project, "fabric", &deps);
        }
        let mut slot = None;
        let plan = || Op::Plan { project:"RootMod".into(), version:"RootMod1".into() };
        let preview = w.execute(plan(), &mut slot).unwrap();
        assert_eq!(preview["changes"].as_array().unwrap().len(), 4, "{preview}");
        let token = preview["token"].as_str().unwrap().to_owned();
        w.execute(Op::Discard { token: token.clone() }, &mut slot).unwrap();
        assert!(w.execute(Op::Confirm { token }, &mut slot).is_err());
        assert!(scan::snapshot(&w.root).unwrap().is_empty());
        let preview = w.execute(plan(), &mut slot).unwrap();
        let token = preview["token"].as_str().unwrap().to_owned();
        let unrelated = w.root.join("mods/own.jar");
        jar(&unrelated, "local", json!({}));
        let keep = fs::read(&unrelated).unwrap();
        assert!(w.execute(Op::Confirm { token }, &mut slot).is_err());
        assert_eq!(fs::read(&unrelated).unwrap(), keep);
        assert_eq!(scan::snapshot(&w.root).unwrap().len(), 1);
        let preview = w.execute(plan(), &mut slot).unwrap();
        let token = preview["token"].as_str().unwrap().to_owned();
        w.execute(Op::Confirm { token }, &mut slot).unwrap();
        assert_eq!(scan::snapshot(&w.root).unwrap().len(), 5);
        assert_eq!(w.execute(Op::Check {}, &mut slot).unwrap(), json!([]));
    });
}

#[test]
fn d9_catalog_checks_disabled_and_active_jar_while_local_copies_reuse_one_library() {
    let _offline = api::fixture::offline();
    fixture("fabric", "1.21.1", |work, _| {
        let library = api::fixture::seed(work.data, "HelperLib", "fabric", &[]);
        let latest = api::fixture::seed(work.data, "Example", "fabric", &["HelperLib"]);
        let mods = work.root.join("mods");
        let old = mods.join("EXAMPLE.jar");
        let disabled = mods.join("example (1).jar.disabled");
        fs::write(&disabled, &latest).unwrap();
        let mut archive = zip::ZipWriter::new(fs::File::create(&old).unwrap());
        archive.start_file("fabric.mod.json", zip::write::SimpleFileOptions::default()).unwrap();
        archive.write_all(br#"{"schemaVersion":1,"id":"example","version":"0.9"}"#).unwrap();
        archive.finish().unwrap();
        let previous = fs::read(&old).unwrap();
        let mut version = work.api().unwrap().version("Example1").unwrap();
        let cache = Cache::open(work.data).unwrap();
        cache.remember(&version.files[0].sha512, &version).unwrap();
        let sha = scan::digest(&old, &work.stop).unwrap();
        version.id = "Example0".into();
        version.version_number = "0.9".into();
        version.dependencies.clear();
        version.files[0].sha512 = sha.clone();
        version.files[0].size = previous.len() as u64;
        cache.remember(&sha, &version).unwrap();
        let mut pending = None;
        let plan = || Op::Plan { project: "Example".into(), version: "Example1".into() };
        assert_eq!(work.execute(plan(), &mut pending).unwrap_err(), CATALOG_INSTALLED);
        assert_eq!(fs::read(&disabled).unwrap(), latest);
        assert!(!mods.join("HelperLib.jar").exists());
        // A different version, even with the same name and project, does not block.
        fs::write(&disabled, &previous).unwrap();
        for n in 2..=3 {
            let request = if n == 2 {
                plan()
            } else {
                assert_eq!(work.execute(plan(), &mut pending).unwrap_err(), CATALOG_INSTALLED);
                let path = work.data.join("Example.jar");
                fs::write(&path, &latest).unwrap();
                Op::Local { path: Some(path) }
            };
            let view = work.execute(request, &mut pending).unwrap();
            assert_eq!(view["blocked"], false, "{view}");
            assert_eq!(view["changes"].as_array().unwrap().len(), if n == 2 { 2 } else { 1 });
            let installed = work.execute(Op::Confirm {
                token: view["token"].as_str().unwrap().into(),
            }, &mut pending).unwrap();
            assert_eq!(fs::read(&old).unwrap(), previous);
            assert_eq!(fs::read(&disabled).unwrap(), previous);
            assert_eq!(fs::read(mods.join(format!("Example ({n}).jar"))).unwrap(), latest);
            assert_eq!(fs::read(mods.join("HelperLib.jar")).unwrap(), library);
            let rows = installed["items"].as_array().unwrap();
            assert_eq!(rows.iter().filter(|item| item["versionId"] == "Example1").count(), n - 1);
            assert_eq!(rows.iter().filter(|item| item["project"] == "HelperLib").count(), 1);
            assert_eq!(rows.iter().filter(|item| item["project"] == "Example").count(), n + 1);
            let (_, entries) = Cache::open(work.data).unwrap()
                .scan(&work.root, work.p, &work.stop).unwrap();
            let issues = diagnose::analyze(&entries, work);
            let conflict = issues.iter().find(|f| f.detail.id == "duplicate").unwrap();
            assert!(conflict.hard());
            assert_eq!(conflict.detail.files.len(), n);
            let records = crate::diagnostics::history::list(work.data,work.p).unwrap();
            assert_eq!(records.len(),1);
            assert_eq!(records[0].stage, "install");
            assert_eq!(records[0].findings, vec![conflict.detail.clone()]);
            let db = profiles::open(work.data).unwrap();
            assert_eq!(crate::diagnostics::history::group_count(&db,&work.p.id),Some(1));
            assert!(conflict.detail.files.iter().all(|file| !file.ends_with(".disabled")));
        }
        let disable = work.execute(Op::Edit {
            files: vec!["Example (2).jar".into(), "Example (3).jar".into()],
            mode: Edit::Disable,
        }, &mut pending).unwrap();
        work.execute(Op::Confirm {
            token: disable["token"].as_str().unwrap().into(),
        }, &mut pending).unwrap();
        assert_eq!(work.execute(Op::Check {}, &mut pending).unwrap(), json!([]));
        assert!(crate::diagnostics::history::list(work.data,work.p).unwrap().is_empty());
        assert_eq!(fs::read(&old).unwrap(), previous);
        assert_eq!(fs::read(&disabled).unwrap(), previous);
    });
}

#[test]
fn d8_explicit_local_jar_and_zip_repeat_preserves_every_copy_and_undo_boundary() {
    let _offline = api::fixture::offline();
    fixture("fabric", "1.21.1", |work, tmp| {
        let mods = work.root.join("mods");
        let local = tmp.join("Мод.jar");
        jar(&local, "offline", json!({}));
        let body = fs::read(&local).unwrap();
        let original = mods.join("мод.JAR.disabled");
        fs::write(&original, &body).unwrap();
        let pack = tmp.join("copies.zip");
        let mut zip = zip::ZipWriter::new(fs::File::create(&pack).unwrap());
        for name in ["release/Мод.jar", "archive/Мод.jar"] {
            zip.start_file(name, zip::write::SimpleFileOptions::default()).unwrap();
            zip.write_all(&body).unwrap();
        }
        zip.finish().unwrap();
        let mut slot = None;
        for (source, count) in [(&local, 1), (&local, 1), (&pack, 2)] {
            let view = work.execute(Op::Local { path: Some(source.clone()) }, &mut slot).unwrap();
            assert_eq!(view["blocked"], false, "{view}");
            assert_eq!(view["changes"].as_array().unwrap().len(), count);
            work.execute(Op::Confirm {
                token: view["token"].as_str().unwrap().into(),
            }, &mut slot).unwrap();
            assert_eq!(fs::read(&original).unwrap(), body);
        }
        for n in 1..=4 {
            assert_eq!(fs::read(mods.join(format!("Мод ({n}).jar"))).unwrap(), body);
        }
        assert_eq!(scan::snapshot(&work.root).unwrap().len(), 5);
        work.execute(Op::Undo {}, &mut slot).unwrap();
        assert_eq!(scan::snapshot(&work.root).unwrap().len(), 3);
        assert!(!mods.join("Мод (3).jar").exists());
        assert!(!mods.join("Мод (4).jar").exists());
        assert_eq!(fs::read(&original).unwrap(), body);
        assert_eq!(fs::read(&local).unwrap(), body);
        jar(&local, "offline", json!({"minecraft": "1.18.2"}));
        let incompatible = work.execute(Op::Local { path: Some(local) }, &mut slot).unwrap();
        assert_eq!(incompatible["blocked"], true, "{incompatible}");
        assert_eq!(incompatible["token"], "");
        assert_eq!(scan::snapshot(&work.root).unwrap().len(), 3);
    });
}

#[test]
fn d8_duplicate_dependency_is_reused_without_touching_active_or_disabled_copies() {
    let _offline = api::fixture::offline();
    fixture("fabric", "1.21.1", |work, _| {
        let bytes = api::fixture::seed(work.data, "Library", "fabric", &[]);
        api::fixture::seed(work.data, "Unrelated", "fabric", &[]);
        api::fixture::seed(work.data, "Consumer", "fabric", &["Library"]);
        let mods = work.root.join("mods");
        let names = ["first.jar", "second.jar", "third.jar.disabled"];
        for name in names {
            fs::write(mods.join(name), &bytes).unwrap();
        }
        let mut slot = None;
        for project in ["Unrelated", "Consumer"] {
            let view = work.execute(Op::Plan {
                project: project.into(), version: format!("{project}1"),
            }, &mut slot).unwrap();
            assert_eq!(view["blocked"], false, "{view}");
            assert_eq!(view["changes"].as_array().unwrap().len(), 1);
            assert_eq!(view["changes"][0]["file"], format!("{project}.jar"));
            work.execute(Op::Confirm {
                token: view["token"].as_str().unwrap().into(),
            }, &mut slot).unwrap();
        }
        let snapshot = scan::snapshot(&work.root).unwrap();
        assert_eq!(snapshot.len(), 5);
        for name in names {
            assert_eq!(fs::read(mods.join(name)).unwrap(), bytes);
        }
        let (_, entries) = Cache::open(work.data).unwrap()
            .scan(&work.root, work.p, &work.stop).unwrap();
        let issues = diagnose::analyze(&entries, work);
        assert_eq!(issues.len(), 1);
        assert_eq!(issues.first().unwrap().detail.id, "duplicate");
    });
}
