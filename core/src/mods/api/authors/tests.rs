use super::*;
use crate::{
    mods::{
        api::{cdn, visual::archive, Hit},
        resolve,
    },
    visual::Kind,
    NetworkMode,
};
use std::sync::{atomic::AtomicBool, Arc};

fn query<'a>(kind: &'a str, game: &'a str, loader: Option<&'a str>) -> Query<'a> {
    Query {
        kind,
        game,
        loader,
        source: Source::Github,
        query: "",
        sort: "relevance",
        category: "",
        offset: 0,
    }
}
fn offline(q: Query<'_>) -> Value {
    q.run(|| panic!("author-only search opened the network"))
        .unwrap()
}
#[test]
fn signed_inventory_is_complete_and_has_no_unapproved_downloads() {
    assert_eq!(index().unwrap().len(), 21);
    assert_eq!(releases().count(), 63);
    for (p, r) in releases() {
        let v = r.version(p);
        let f = &v.files[0];
        assert!(asset(&Url::parse(&f.url).unwrap()));
        assert!(trusted(f, Some(&v)));
        assert_eq!(by_hash(&f.sha512, &p.project_type).unwrap().id, v.id);
        let mut changed = f.clone();
        changed.size += 1;
        assert!(!trusted(&changed, None));
        let mut wrong = v.clone();
        wrong.id = "other".into();
        assert!(!trusted(f, Some(&wrong)));
        let mut reason = String::new();
        assert!(annotate(&wrong, f, &mut reason).is_err());
        annotate(&v, f, &mut reason).unwrap();
        assert!(reason.contains(&p.repo));
        match p.project_type.as_str() {
            "modpack" => {
                let ModFile {
                    url,
                    sha512: sha,
                    size,
                    filename,
                    ..
                } = pack_file(&p.id, &r.id).unwrap();
                assert_eq!(filename, f.filename);
                assert_eq!((url, sha, size), (f.url.clone(), f.sha512.clone(), f.size));
                assert!(pack_file("other", &r.id).is_err());
                assert!(cdn(f).is_err());
            }
            "mod" => {
                assert!(cdn(f).is_ok());
                assert!(cdn(&changed).is_err());
                assert!(resolve::eligible(&v, &v.game_versions[0], &v.loaders[0]));
            }
            k => {
                let kind = if k == "shader" {
                    Kind::Shader
                } else {
                    Kind::Resource
                };
                assert!(archive(kind, &v.game_versions[0], &p.id, &v).is_some());
                assert!(archive(kind, &v.game_versions[0], &p.id, &wrong).is_none());
                assert!(cdn(f).is_err());
            }
        }
    }
    for raw in [
        INDEX.replacen("https://github.com/", "http://github.com/", 1),
        INDEX.replacen("https://github.com/", "https://other.invalid/", 1),
        INDEX.replacen(
            "https://github.com/CaffeineMC",
            "https://github.com/Other",
            1,
        ),
        INDEX.replacen("033f8581", "wrong", 1),
        INDEX.replacen("download/", "download/../", 1),
    ] {
        assert!(checked(&raw).is_err());
    }
}
#[test]
fn redirect_restricted_to_single_release_asset_host_and_path() {
    let path = "/github-production-release-asset-2e65be/123/file?sig=temporary";
    for host in [
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
    ] {
        assert!(handoff(&format!("https://{host}{path}")).is_some());
        assert!(handoff(&format!(
            "https://{host}/github-production-release-asset/123/file"
        ))
        .is_some());
        assert!(handoff(&format!(
            "https://{host}/github-production-release-asset-other/123/file"
        ))
        .is_none());
    }
    for host in [
        "http://objects.githubusercontent.com",
        "https://github.com",
        "https://objects.githubusercontent.com.evil.test",
        "https://127.0.0.1",
        "https://release-assets.githubusercontent.com:8443",
        "https://user@objects.githubusercontent.com",
    ] {
        assert!(handoff(&format!("{host}{path}")).is_none());
    }
    assert!(handoff("https://release-assets.githubusercontent.com/not-a-release").is_none());
}
#[test]
fn search_filters_kind_loader_game_categories_and_words_without_network() {
    let mut q = query("mod", "1.20.1", Some("fabric"));
    q.category = "optimization";
    q.query = "caffeineMC Lithium";
    let p = offline(q);
    assert_eq!(p["total"], 1);
    assert_eq!(
        p["hits"][0]["publisher"]["versions"][0]["id"],
        "BHghV321527129"
    );
    assert!(!p.to_string().contains("https://"));
    let forge = offline(query("mod", "1.20.1", Some("forge")));
    assert!(!forge.to_string().contains("Lithium"));
    let legacy = offline(query("mod", "1.7.10", Some("forge")));
    assert_eq!(legacy["total"], 5);
    assert_eq!(legacy["hits"][0]["id"], "BHghPMouseTweaksGTNH");
    assert_eq!(
        offline(query("shader", "1.20.1", None))["hits"][0]["publisher"]["versions"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(offline(query("resourcepack", "1.20.1", None))["total"], 2);
    assert_eq!(offline(query("shader", "1.7.10", None))["total"], 0);
}
#[test]
fn merge_by_project_id_not_title_and_mark_partial_results() {
    let base = || Query {
        source: Source::All,
        ..query("shader", "1.20.1", None)
    };
    let p = base()
        .run(|| {
            Ok(Search {
                total: 2,
                offline: false,
                hits: ["ZvMtQlho", "sameTitle"]
                    .map(|id| Hit {
                        title: "Bliss Shaders".into(),
                        id: id.into(),
                        ..Default::default()
                    })
                    .to_vec(),
            })
        })
        .unwrap();
    assert_eq!(p["hits"].as_array().unwrap().len(), 2);
    assert!(p["hits"][0]["publisher"].is_object());
    assert!(p["hits"][1].get("publisher").is_none());
    let p = base().run(|| Err("offline".into())).unwrap();
    assert_eq!(p["partial"], true);
    assert_eq!(p["hits"][0]["githubOnly"], true);
    assert!(Query {
        source: Source::Modrinth,
        ..base()
    }
    .run(|| Err("offline".into()))
    .is_err());
}
#[test]
fn publisher_binding_rejects_mismatched_target_and_uses_physical_dependencies() {
    let dir = tempfile::tempdir().unwrap();
    let api = || {
        Api::new(
            dir.path(),
            NetworkMode::Auto,
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap()
    };
    let pin = "BHghV580228057";
    for (id, minecraft, loader) in [
        ("rxIIYO6c", "1.7.10", "forge"),
        ("rxIIYO6c", "1.20.1", "fabric"),
        ("other", "1.20.1", "forge"),
    ] {
        assert!(api()
            .with_author(id, pin, "mod", minecraft, Some(loader))
            .is_err());
    }
    let mut author = api()
        .with_author("rxIIYO6c", pin, "mod", "1.20.1", Some("forge"))
        .unwrap();
    author.http.offline = true;
    let v = author.version(pin).unwrap();
    assert!(v
        .dependencies
        .iter()
        .any(|d| d.project_id.as_deref() == Some("Cg6Uc79H") && d.dependency_type == "required"));
    assert_eq!(
        author.versions("Cg6Uc79H", "1.20.1", "forge").unwrap()[0].id,
        "BHghV711515440"
    );
    let mut vis = api()
        .with_author("ZvMtQlho", "BHghV319804835", "shader", "1.20.1", None)
        .unwrap();
    vis.http.offline = true;
    assert!(vis
        .visual_file(Kind::Shader, "1.20.1", "ZvMtQlho", "BHghV319804835")
        .is_ok());
}

#[test]
fn combined_modpack_search_merges_project_ids_filters_pins_and_preserves_remote_pages() {
    let all = offline(query("modpack", "", None));
    assert_eq!(all["total"], 3);
    assert!(!all.to_string().contains("https://"));
    let find = || Query {
        source: Source::All,
        query: "Adrenaline",
        ..query("modpack", "1.20.1", Some("fabric"))
    };
    let mixed = find()
        .run(|| {
            Ok(Search {
                hits: vec![Hit {
                    id: "BYN9yKrV".into(),
                    ..Default::default()
                }],
                total: 23,
                offline: false,
            })
        })
        .unwrap();
    assert_eq!(mixed["hits"].as_array().unwrap().len(), 1);
    let versions = &mixed["hits"][0]["publisher"]["versions"];
    assert_eq!(versions.as_array().unwrap().len(), 1);
    assert_eq!(versions[0]["id"], "BHghV914119889");
    assert_eq!(versions[0]["games"], json!(["1.20.1"]));
    assert_eq!(mixed["more"], true);
    let pinned = find().run(|| Err("offline".into())).unwrap();
    assert_eq!(pinned["partial"], true);
    assert_eq!(pinned["hits"][0]["githubOnly"], true);
    assert_eq!(pinned["more"], false);
    assert_eq!(offline(query("modpack", "", Some("forge")))["total"], 0);
    assert_eq!(offline(query("modpack", "1.7.10", None))["total"], 0);
    assert!(pack_file("gvQqBUqZ", "BHghV321527129").is_err());
    let src = Url::parse(&pack_file("BYN9yKrV", "BHghV914119889").unwrap().url).unwrap();
    let dst = Url::parse(
        "https://release-assets.githubusercontent.com/github-production-release-asset/1/file?s=abc",
    )
    .unwrap();
    assert!(pack_redirect(&src, &dst));
    assert!(!pack_redirect(&dst, &dst));
    assert!(!pack_redirect(
        &src,
        &Url::parse("https://gitlab.com/wrong").unwrap()
    ));
}

#[test]
fn reviewed_dependency_paths_are_closed_and_version_specific() {
    for (p, r) in releases().filter(|(p, _)| p.project_type == "mod") {
        for g in &r.game_versions {
            for l in r.loaders.iter().filter(|l| *l != "quilt") {
                assert!(r.available(p, Some(g), Some(l)), "{} {g} {l}", r.id);
            }
        }
    }
    let mut data = checked(INDEX).unwrap();
    let lib = "BHghPLunatriusCoreGTNH";
    let available = |rows: &[Author]| rows.iter().filter(|p| p.releases.iter().any(|r| {
        !r.targets.is_empty() && r.dependencies.iter().any(|d| d.project_id.as_deref() == Some(lib))
    })).count();
    assert_eq!(available(&data), 2);
    let i = data.iter().position(|p| p.id == lib).unwrap();
    data[i].releases[0].loaders = vec!["fabric".into()];
    check_dependencies(&mut data);
    assert_eq!(available(&data), 0);
    data[i].releases[0].loaders = vec!["forge".into()];
    data[i].releases[0].id.push('0');
    check_dependencies(&mut data);
    assert_eq!(available(&data), 0);
    data.remove(i);
    check_dependencies(&mut data);
    assert_eq!(available(&data), 0);
    data.retain(|p| p.id != "P7dR8mSH");
    check_dependencies(&mut data);
    let first = data.iter().find(|p| p.id == "H5XMjpHi").unwrap();
    assert!(!first.releases.iter().any(|r| r.available(first, Some("1.20.1"), Some("fabric"))));
    assert!(first.releases.iter().any(|r| r.available(first, Some("1.20.1"), Some("forge"))));
}

#[test]
fn mirrors_do_not_duplicate_hits_or_expose_artifacts() {
    let mixed = Query {
        source: Source::All, query: "lithium",
        ..query("mod", "1.20.1", Some("fabric"))
    }.run(|| Ok(Search {
        total: 2, offline: false,
        hits: (0..2).map(|_| Hit { id:"gvQqBUqZ".into(), ..Default::default() }).collect(),
    })).unwrap();
    assert_eq!(mixed["total"], 1);
    assert_eq!(mixed["hits"].as_array().unwrap().len(), 1);
    assert_eq!(mixed["hits"][0]["publisher"]["versions"][0]["communityVersion"], "iEcXOkz4");
    assert_eq!(mixed["hits"][0]["publisher"]["versions"][0]["sha512"].as_str().unwrap().len(), 128);
    assert!(!mixed.to_string().contains("https://"));
    assert!(checked(&INDEX.replacen("Lal8mJGR","iEcXOkz4",1)).is_err());
}

#[test]
fn failed_publisher_fetch_is_atomic() {
    use crate::mods::{api::fixture, tests, Op};
    let _offline = fixture::offline();
    let (p, r) = releases().find(|(_, r)| r.id == "BHghV714412252").unwrap();
    tests::fixture("forge", "1.7.10", |work, _| {
        let mut pending = None;
        for corrupt in [false, true] {
            if corrupt {
                fixture::asset(&r.file.url, vec![0; r.file.size as usize]);
            }
            let result = work.execute(Op::Plan {
                project: p.id.clone(), version: r.id.clone(),
            }, &mut pending).unwrap_err();
            assert!(result.contains(if corrupt { "SHA-512" } else { "unexpected URL" }), "{result}");
            assert!(pending.is_none());
            assert_eq!(work.root.join("mods").read_dir().unwrap().count(), 0);
        }
    });
}

// Opt in with BH_AUTHOR_JARS pointing to unmodified downloads. No Java
// process or class is executed. The test transport only replaces HTTP.
#[test]
#[ignore = "requires the original publisher JARs"]
fn install_verified_author_files_in_empty_instances() {
    use crate::mods::{api::fixture, tests, Op};
    use std::fs;
    let dir = std::path::PathBuf::from(std::env::var_os("BH_AUTHOR_JARS").unwrap());
    let _offline = fixture::offline();
    let mut failures = vec![];
    for (_, r) in releases().filter(|(p, _)| p.project_type == "mod") {
        let bytes = fs::read(dir.join(&r.file.filename)).unwrap();
        assert_eq!(bytes.len() as u64, r.file.size);
        fixture::asset(&r.file.url, bytes);
    }
    for (p, r) in releases().filter(|(p, _)| p.project_type == "mod") {
        for (game, loader) in &r.targets {
            tests::fixture(loader, game, |work, _| {
                let check = || -> Result<usize> {
                    let mut pending = None;
                    let plan = || Op::Plan { project: p.id.clone(), version: r.id.clone() };
                    let view = work.execute(plan(), &mut pending)?;
                    if view["blocked"] != false || !view["token"].is_string() {
                        return Err(view.to_string());
                    }
                    let folder = work.root.join("mods");
                    assert_eq!(folder.read_dir().unwrap().count(), 0);
                    let token = view["token"].as_str().unwrap().to_owned();
                    work.execute(Op::Confirm { token }, &mut pending)?;
                    assert_eq!(fs::read(folder.join(&r.file.filename)).unwrap(),
                        fs::read(dir.join(&r.file.filename)).unwrap());
                    let count = folder.read_dir().unwrap().count();
                    let again = work.execute(plan(), &mut pending)?;
                    if again["changes"].as_array().unwrap().len() != 1 || pending.is_none() {
                        return Err(format!("reinstall {again}"));
                    }
                    assert_eq!(folder.read_dir().unwrap().count(), count);
                    Ok(count)
                };
                match check() {
                    Ok(n) => println!("OK {} {game} {loader} {n} JAR", r.id),
                    Err(e) => failures.push(format!("{} {game} {loader} {e}", r.id)),
                }
            });
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}

#[test]
fn local_project_uses_its_own_update_channel_without_modrinth() {
    use crate::mods::{api::fixture, updates::Channel};
    let _offline = fixture::offline();
    let dir = tempfile::tempdir().unwrap();
    let api = Api::new(dir.path(), NetworkMode::Auto, Arc::new(AtomicBool::new(false))).unwrap();
    let id = "BHghPLunatriusCoreGTNH";
    let row = api.versions(id, "1.7.10", "forge").unwrap().remove(0);
    let sha = row.files[0].sha512.clone();
    let current = std::collections::HashMap::from([(sha.clone(), row.clone())]);
    let updates = api.updates(&current, "1.7.10", "forge", Channel::Release).unwrap();
    assert_eq!(updates[&sha].id, row.id);
    assert!(api.updates(&current, "1.7.10", "fabric", Channel::Release).unwrap().is_empty());
    assert!(api.project("BHghPInvalid").is_err());
    let mut previous = row.clone();
    previous.id = "BHghV111111".into();
    previous.version_number = "1.1.0".into();
    previous.date_published = "2020-03-01T00:00:00Z".into();
    previous.files[0].sha512 = "b".repeat(128);
    let old = std::collections::HashMap::from([("b".repeat(128), previous)]);
    let updates = api.updates(&old, "1.7.10", "forge", Channel::Release).unwrap();
    assert_eq!(updates[&"b".repeat(128)].id, row.id);
}

#[test]
#[ignore = "requires the original publisher JARs"]
fn publisher_mirror_of_installed_modrinth_jar_is_rejected() {
    use crate::mods::{api::fixture, scan::Cache, tests, Op};
    use std::fs;
    let dir = std::path::PathBuf::from(std::env::var_os("BH_AUTHOR_JARS").unwrap());
    let _offline = fixture::offline();
    let (p, r) = releases().find(|(_, r)| r.id == "BHghV321527129").unwrap();
    tests::fixture("fabric", "1.20.1", |work, _| {
        let mut mirror = r.version(p);
        mirror.id = r.community_version.clone().unwrap();
        let f = &mut mirror.files[0];
        f.url = format!("https://cdn.modrinth.com/data/{}/versions/{}/{}", p.id, mirror.id, f.filename);
        let path = work.root.join("mods/renamed.jar");
        fs::copy(dir.join(&r.file.filename), &path).unwrap();
        fixture::asset(&r.file.url, fs::read(&path).unwrap());
        Cache::open(work.data).unwrap().remember(&r.file.sha512, &mirror).unwrap();
        let mut pending = None;
        let error = work.execute(Op::Plan {
            project: p.id.clone(), version: r.id.clone(),
        }, &mut pending).unwrap_err();
        assert_eq!(error, crate::mods::CATALOG_INSTALLED);
        assert!(pending.is_none());
        assert!(path.exists());
        assert_eq!(work.root.join("mods").read_dir().unwrap().count(), 1);
    });
}

#[test]
fn shared_automatic_choice_uses_channel_and_date_not_source_order() {
    let id = "TQTTVgYE";
    let reviewed = versions(id, "1.18", "fabric").remove(0);
    let mut other = reviewed.clone();
    other.id = "Remote01".into();
    let choose = |row: &Version| automatic_pin(id, "1.18", "fabric", || Ok(vec![row.clone()]));
    assert_eq!(choose(&other), None, "don't override a tie");
    other.date_published = "2021-12-01T12:00:00Z".into();
    assert_eq!(choose(&other), None, "community release is newer");
    other.version_type = "beta".into();
    assert_eq!(choose(&other), Some(reviewed.id.clone()));
    other.version_type = "release".into();
    other.date_published = "2021-11-28T12:00:00Z".into();
    assert_eq!(choose(&other), Some(reviewed.id.clone()));
    other.date_published = "2023-02-01T12:00:00Z".into();
    other.loaders = vec!["forge".into()];
    assert_eq!(choose(&other), Some(reviewed.id.clone()));
    assert_eq!(automatic_pin(id, "1.17", "fabric", || Err("offline".into())),
               Some("BHghV38275801".into()));
    for (project, game, loader) in [
        (id, "1.18", "forge"),
        ("gvQqBUqZ", "1.20.1", "fabric"),
        ("BHghPLunatriusCoreGTNH", "1.7.10", "forge"),
        ("OtherMod", "1.7.10", "forge"),
    ] {
        assert!(automatic_pin(project, game, loader, || panic!("unnecessary lookup")).is_none());
    }
}
