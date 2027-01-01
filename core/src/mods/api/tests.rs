use super::*;
use std::sync::atomic::Ordering;
use tempfile::tempdir;

// Reduced v2 responses for Sodium 0.5.13 on Minecraft 1.20.1. No binaries.
fn sample() -> Version {
    serde_json::from_value(json!({
        "id":"OihdIimA","project_id":"AANobbMI","name":"Sodium 0.5.13 for Fabric",
        "version_number":"mc1.20.1-0.5.13-fabric","version_type":"release","date_published":"2025-03-03T17:45:49.132919Z",
        "game_versions":["1.20.1"],"loaders":["fabric","quilt"],"dependencies":[],
        "files":[{"url":"https://cdn.modrinth.com/data/AANobbMI/versions/OihdIimA/sodium-fabric-0.5.13%2Bmc1.20.1.jar",
            "filename":"sodium-fabric-0.5.13+mc1.20.1.jar","primary":true,"size":971552,
            "hashes":{"sha512":"81c64f9c2d3402dfa43ee54d8f5a054f5243bfb08984e3addcab9fe885073c79c43c1c8c41e8f30b625d26a656f82a8e5f370bbbbf222ff1c08f4b324edb7ea4"}}]
    })).unwrap()
}

#[test]
fn filters_are_encoded_as_data_and_loader_and_game_are_mandatory() {
    let query = "моды + # &limit=100";
    let url = search_url("1.20.1", "fabric", query, "updated", "optimization", 20).unwrap();
    let pairs = url.query_pairs().collect::<HashMap<_, _>>();
    assert_eq!(pairs["limit"], "20");
    assert_eq!(pairs["offset"], "20");
    assert_eq!(pairs["query"], query);
    assert_eq!(pairs["index"], "updated");
    let facets: Vec<Vec<String>> = serde_json::from_str(&pairs["facets"]).unwrap();
    assert_eq!(facets[0], ["project_type:mod"]);
    assert_eq!(facets[1], ["versions:1.20.1"]);
    assert_eq!(facets[2], ["categories:fabric"]);
    assert_eq!(facets[4], ["categories:optimization"]);
    assert!(search_url("1.20.1", "vanilla", "", "updated", "", 0).is_err());
    assert!(search_url("1.20.1", "fabric", "", "updated", "foo:bar", 0).is_err());
    assert!(key("../project").is_err());
    assert!(key("url?").is_err());
}

#[test]
fn rejects_wrong_domains_files_and_digests_without_io() {
    let mut f = sample().files.remove(0);
    assert!(cdn(&f).is_ok());
    let original = f.url.clone();
    for bad in [
        "http://cdn.modrinth.com/data/a.jar",
        "https://cdn.modrinth.com@localhost/data/a.jar",
        "https://cdn.modrinth.com.example.org/data/a.jar",
        "https://u@cdn.modrinth.com/data/a.jar",
        "https://cdn.modrinth.com:8443/data/a.jar",
        "https://cdn.modrinth.com/other/a.jar",
        "https://cdn.modrinth.com/data/a.jar?foo",
        "https://cdn.modrinth.com/data/a.zip",
    ] {
        f.url = bad.into();
        assert!(cdn(&f).is_err(), "{bad}");
    }
    f.url = original;
    f.size = MAX_FILE + 1;
    assert!(cdn(&f).is_err());
    f.size = 1;
    f.sha512 = "0".repeat(40);
    assert!(cdn(&f).is_err());
}

#[test]
fn search_cache_persists_and_expired_results_work_offline() {
    let dir = tempdir().unwrap();
    let data = dir.path();
    let url = search_url("1.20.1", "fabric", "sodium", "relevance", "", 0).unwrap();
    let page:Search=serde_json::from_value(json!({"total_hits":1,"hits":[{"title":"Sodium","description":"Example","author":"jellysquid3","downloads":266987492,"project_type":"mod","project_id":"AANobbMI","client_side":"required"}]})).unwrap();
    Cache::open(data).unwrap().store(url.as_str(), &page);
    let mut api = Api::new(data, NetworkMode::Auto, Arc::new(AtomicBool::new(false))).unwrap();
    api.http.offline = true;
    let search = || {
        api.search("1.20.1", "fabric", "sodium", "relevance", "", 0)
            .unwrap()
    };
    let fresh = search();
    assert_eq!(fresh.total, 1);
    assert_eq!(fresh.hits[0].id, "AANobbMI");
    assert!(!fresh.offline);
    rusqlite::Connection::open(data.join("modrinth.sqlite3"))
        .unwrap()
        .execute("UPDATE responses_v1 SET created=0", [])
        .unwrap();
    assert!(search().offline);
    assert!(api
        .search("1.20.1", "fabric", "other", "relevance", "", 0)
        .is_err());
}

#[test]
fn cached_hashes_are_bound_to_actual_file_and_queries_obey_cancellation() {
    let dir = tempdir().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let mut api = Api::new(dir.path(), NetworkMode::Direct, stop.clone()).unwrap();
    api.http.offline = true;
    let v = sample();
    let sha = v.files[0].sha512.clone();
    let unrelated = "f".repeat(128);
    api.cache
        .store_batch([(sha.as_str(), &v), (unrelated.as_str(), &v)]);
    let found = api
        .hashes(&[sha.clone(), sha.to_uppercase(), unrelated])
        .unwrap();
    assert_eq!(found.len(), 1);
    assert_eq!(found[&sha].id, "OihdIimA");
    stop.store(true, Ordering::Release);
    assert!(api.hashes(&[sha]).is_err());
    assert!(api
        .download(&v.files[0], &dir.path().join("test.jar"))
        .is_err());
}

#[cfg(unix)]
#[test]
fn refuses_cache_links() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("modrinth.sqlite3");
    let target = dir.path().join("real");
    std::fs::write(&target, b"keep").unwrap();
    std::os::unix::fs::symlink(&target, &path).unwrap();
    assert!(Cache::open(dir.path()).is_err());
    std::fs::remove_file(&path).unwrap();
    std::fs::hard_link(&target, &path).unwrap();
    assert!(Cache::open(dir.path()).is_err());
    assert_eq!(std::fs::read(&target).unwrap(), b"keep");
}

#[test]
#[ignore = "uses the public Modrinth API and downloads a verified JAR to a temporary directory"]
fn live_modrinth_v2() {
    let dir = tempdir().unwrap();
    let api = Api::new(
        dir.path(),
        NetworkMode::Auto,
        Arc::new(AtomicBool::new(false)),
    )
    .unwrap();
    let result = api
        .search("1.20.1", "fabric", "sodium", "relevance", "optimization", 0)
        .unwrap();
    assert!(!result.offline);
    assert!(result.hits.iter().any(|h| h.id == "AANobbMI"));
    let p = api.project("AANobbMI").unwrap();
    assert_eq!(p.project_type, "mod");
    let list = api.versions(&p.id, "1.20.1", "fabric").unwrap();
    let v = api.version("OihdIimA").unwrap();
    assert!(list.iter().any(|entry| entry.id == v.id));
    let file = v.files.into_iter().find(|f| f.primary).unwrap();
    assert_eq!(file.sha512, sample().files[0].sha512);
    let dest = dir.path().join("verified.jar");
    api.download(&file, &dest).unwrap();
    let view = serde_json::json!(api.history.snapshot());
    assert_eq!(view[0]["title"], file.filename);
    assert_eq!(view[0]["state"], "done");
    assert_eq!(view[0]["bytes"], file.size);
    assert_eq!(view[0]["total"], file.size);
    let hash = hex::encode(Sha512::digest(std::fs::read(&dest).unwrap()));
    assert_eq!(hash, file.sha512);
    let found = api.hashes(&[hash.clone(), "0".repeat(128)]).unwrap();
    assert_eq!(found[&hash].id, v.id);
    assert_eq!(found.len(), 1);
    let mut wrong = file;
    wrong.sha512 = "0".repeat(128);
    let other = dir.path().join("reject.jar");
    assert_eq!(api.download(&wrong, &other).unwrap_err(), FILE_ERROR);
    let view = serde_json::json!(api.history.snapshot());
    assert_eq!(view[0]["state"], "failed");
    assert_eq!(view[1]["state"], "done");
    assert!(!other.exists());
    assert!(std::fs::read_dir(dir.path()).unwrap().all(|e| !e
        .unwrap()
        .path()
        .to_string_lossy()
        .ends_with(".part")));
    println!(
        "{} v{} • {} bytes • verified SHA-512 • {} results • corrupted hash rejected",
        p.title, v.version_number, wrong.size, result.total
    );
}

#[test]
fn shelf_binds_position_and_every_public_filter() {
    let dir = tempdir().unwrap();
    let data = dir.path();
    let url = search_url(
        "1.20.1",
        "fabric",
        "Sodium",
        "downloads",
        "optimization",
        40,
    )
    .unwrap();
    let page = Search {
        total: 102,
        offline: false,
        hits: vec![Hit {
            id: "AANobbMI".into(),
            project_type: "mod".into(),
            ..Hit::default()
        }],
    };
    Cache::open(data).unwrap().store(url.as_str(), &page);
    let read = |loader, game, query, sort, category, offset| {
        let api = Api::new(data, NetworkMode::Auto, Arc::new(AtomicBool::new(false))).unwrap();
        api.addon_catalog(
            authors::Query {
                kind: "mod",
                game,
                loader: Some(loader),
                source: authors::Source::All,
                query,
                sort,
                category,
                offset,
            },
            Some(&[]),
        )
    };
    let result = read(
        "fabric",
        "1.20.1",
        "Sodium",
        "downloads",
        "optimization",
        40,
    )
    .unwrap();
    assert_eq!(result["hits"][0]["id"], "AANobbMI");
    assert_eq!(result["more"], true);
    for (loader, game, query, sort, category, offset) in [
        ("forge", "1.20.1", "Sodium", "downloads", "optimization", 40),
        (
            "fabric",
            "1.21.1",
            "Sodium",
            "downloads",
            "optimization",
            40,
        ),
        ("fabric", "1.20.1", "Sodium", "updated", "optimization", 40),
        ("fabric", "1.20.1", "Sodium", "downloads", "", 40),
        (
            "fabric",
            "1.20.1",
            "Sodium",
            "downloads",
            "optimization",
            20,
        ),
        ("fabric", "1.20.1", "Other", "downloads", "optimization", 40),
        ("fabric", "1.20.1", "", "relevance", "", 100_000),
        ("fabric", "1.20.1", "", "relevance", "", 100_020),
    ] {
        assert!(read(loader, game, query, sort, category, offset).is_err());
    }
    let preview = read("fabric", "1.20.1", "", "relevance", "", 20).unwrap();
    assert_eq!(preview["preview"], true);
    assert_eq!(preview["offline"], true);
    let count = preview["hits"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|h| h["githubOnly"] != true)
        .count();
    assert!(count > 0 && count <= 20);
    assert_eq!(preview["remoteCount"], count);
    assert!(preview["hits"]
        .as_array()
        .unwrap()
        .iter()
        .any(|h| h["cachedIcon"].is_string()));
}

#[test]
fn pack_page_inherits_the_visible_filter_and_only_real_page_offsets() {
    let dir = tempdir().unwrap();
    let data = dir.path();
    let url = query_url(
        "Adventure",
        "updated",
        20,
        vec![
            vec!["project_type:modpack".to_owned()],
            vec!["versions:1.21.1".to_owned()],
            vec!["categories:fabric".to_owned()],
            client_sides(),
        ],
    )
    .unwrap();
    let page = Search {
        total: 21,
        offline: false,
        hits: vec![Hit {
            id: "Harbor20".into(),
            latest_version: Some("Example1".into()),
            versions: Some(vec!["1.21.1".into()]),
            categories: Some(vec!["fabric".into()]),
            project_type: "modpack".into(),
            ..Hit::default()
        }],
    };
    Cache::open(data).unwrap().store(url.as_str(), &page);
    let api = Api::new(data, NetworkMode::Auto, Arc::new(AtomicBool::new(false))).unwrap();
    let release = Version {
        id: "Example1".into(),
        project_id: "Harbor20".into(),
        version_type: "release".into(),
        game_versions: vec!["1.21.1".into()],
        loaders: vec!["fabric".into()],
        files: vec![ModFile {
            url: "https://cdn.modrinth.com/data/Harbor20/versions/Example1/pack.mrpack".into(),
            filename: "pack.mrpack".into(),
            size: 626,
            sha512: "e".repeat(128),
            primary: true,
        }],
        ..Default::default()
    };
    api.cache
        .store(endpoint("version/Example1").as_str(), &release);
    let saved = api
        .addon_catalog(
            authors::Query {
                kind: "modpack",
                game: "1.21.1",
                loader: Some("fabric"),
                source: authors::Source::All,
                query: "Adventure",
                sort: "updated",
                category: "",
                offset: 20,
            },
            Some(&[]),
        )
        .unwrap();
    assert_eq!(saved["hits"][0]["id"], "Harbor20");
    assert_eq!(saved["more"], false);
}

#[test]
fn neo_search_choices_and_install_use_the_same_complete_release() {
    let dir = tempdir().unwrap();
    let data = dir.path();
    let cache = Cache::open(data).unwrap();
    let api = || Api::snapshot(data, Default::default()).unwrap();
    let (game, loader, project) = ("1.21.10", "neoforge", "ExactJar");
    let search = search_url(game, loader, "test", "relevance", "", 0).unwrap();
    let list = versions_url(project, game, &[loader]).unwrap();
    let hit = Hit {
        id: project.into(),
        project_type: "mod".into(),
        categories: Some(vec![loader.into()]),
        versions: Some(vec![game.into()]),
        latest_version: Some("New1010a".into()),
        ..Default::default()
    };
    cache.store(
        search.as_str(),
        &Search {
            hits: vec![hit],
            total: 1,
            offline: false,
        },
    );
    let find = || {
        api()
            .search(game, loader, "test", "relevance", "", 0)
            .unwrap()
            .hits
    };
    // Even exact, single-value project labels do not establish a downloadable JAR.
    assert!(find().is_empty());
    let mut good = sample();
    good.project_id = project.into();
    good.id = "New1010a".into();
    good.loaders = vec![loader.into()];
    good.game_versions = vec![game.into()];
    good.files[0].url = "https://cdn.modrinth.com/data/ExactJar/versions/New1010a/mod.jar".into();
    good.files[0].filename = "mod.jar".into();
    cache.store(endpoint("version/New1010a").as_str(), &good);
    let results = find();
    assert_eq!(results.len(), 1);
    assert_eq!(results[0].latest_version, None);
    let mut old = good.clone();
    old.game_versions = vec!["1.21.4".into()];
    let mut fabric = good.clone();
    fabric.loaders = vec!["fabric".into()];
    let mut unrelated = good.clone();
    unrelated.project_id = "OtherJar".into();
    let mut foreign = good.clone();
    foreign.files[0].url = foreign.files[0].url.replace(project, "OtherJar");
    let mut ambiguous = good.clone();
    ambiguous.files.push(good.files[0].clone());
    let mut malformed = good.clone();
    malformed.files[0].sha512 = "00".into();
    let mut rows = vec![old, fabric, unrelated, foreign, ambiguous, malformed];
    // An explicit project list overrides the older single-version hint.
    cache.store(list.as_str(), &rows);
    assert!(find().is_empty());
    assert!(api().versions(project, game, loader).unwrap().is_empty());
    assert_eq!(
        api().mod_choices(project, game, loader, true).unwrap()["versions"],
        json!([])
    );
    let mut alpha = good.clone();
    alpha.version_type = "alpha".into();
    cache.store(list.as_str(), &vec![alpha]);
    assert!(find().is_empty());
    rows.push(good);
    cache.store(list.as_str(), &rows);
    assert_eq!(find().len(), 1);
    let versions = api().versions(project, game, loader).unwrap();
    let choices = api().mod_choices(project, game, loader, true).unwrap();
    assert_eq!(choices["versions"].as_array().unwrap().len(), 1);
    assert_eq!(versions.len(), 1);
    assert_eq!(choices["versions"][0]["id"], versions[0].id);
}

#[test]
fn mod_previews_preserve_staleness_and_reject_removed_loader() {
    let dir = tempdir().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let api = || {
        let mut reader = Api::new(dir.path(), NetworkMode::Auto, stop.clone())
            .unwrap()
            .browse();
        reader.http.offline = true;
        reader
    };
    let project = "Example9";
    let game = "1.20.1";
    let choose = |loader| api().mod_choices(project, game, loader, true).unwrap();
    let miss = choose("fabric");
    assert_eq!(miss, json!({"versions":[], "preview":true, "offline":true}));
    let store = |loader, rows: Vec<Version>| {
        api().cache.store(
            versions_url(project, game, &[loader]).unwrap().as_str(),
            &rows,
        );
    };
    let mut good = sample();
    good.project_id = project.into();
    good.files[0].url = good.files[0].url.replace("AANobbMI", project);
    good.loaders = vec!["fabric".into()];
    let mut bad = good.clone();
    bad.id = "bad".into();
    bad.files.clear();
    store("fabric", vec![good.clone(), bad, sample()]);
    assert!(api().mod_choices(project, game, "quilt", true).is_err());
    let page = choose("fabric");
    assert_eq!(page["preview"], false);
    assert_eq!(page["offline"], false);
    assert_eq!(page["versions"].as_array().unwrap().len(), 1);
    assert_eq!(page["versions"][0]["id"], good.id);
    assert_eq!(page["versions"][0]["sha512"], good.files[0].sha512);
    assert_eq!(page["versions"][0]["size"], good.files[0].size);
    assert!(!page.to_string().contains("https:"));
    assert_eq!(
        api().mod_choices(project, game, "fabric", false).unwrap(),
        page["versions"]
    );
    rusqlite::Connection::open(dir.path().join("modrinth.sqlite3"))
        .unwrap()
        .execute("UPDATE responses_v1 SET created=0", [])
        .unwrap();
    assert_eq!(choose("fabric")["preview"], true);
    store("fabric", vec![good.clone()]);
    assert_eq!(choose("fabric")["preview"], false);
    let mut foreign = good.clone();
    foreign.loaders = vec!["quilt".into()];
    store("fabric", vec![foreign]);
    assert_eq!(choose("fabric")["versions"], json!([]));
    assert!(api().mod_choices("../", "1.20.1", "fabric", true).is_err());
    stop.store(true, Ordering::Release);
    assert!(api().mod_choices(project, game, "fabric", true).is_err());
}

fn dep(kind: &str, id: Option<&str>, pin: Option<&str>) -> Dependency {
    Dependency {
        project_id: id.map(str::to_owned),
        version_id: pin.map(str::to_owned),
        dependency_type: kind.into(),
    }
}

#[test]
fn impossible_direct_requirements_and_server_builds_never_reach_automatic_selection() {
    use compatible::jar_release;
    let mut v = sample();
    for loader in ["forge", "fabric", "neoforge"] {
        v.loaders = vec![loader.into()];
        let shown = |row: &Version| jar_release(row, &row.project_id, "1.20.1", loader);
        assert!(shown(&v));
        for status in ["draft", "scheduled", "private", "deleted"] {
            v.status = Some(status.into());
            assert!(!shown(&v), "{loader}/{status}");
        }
        v.status = Some("listed".into());
        v.environment = Some("server_only".into());
        assert!(!shown(&v));
        for env in [
            "client_only",
            "client_and_server",
            "client_optional_server_required",
        ] {
            v.environment = Some(env.into());
            assert!(shown(&v));
        }
        for edges in [
            vec![dep("required", None, None)],
            vec![
                dep("required", Some("P"), Some("A")),
                dep("required", Some("P"), Some("B")),
            ],
            vec![
                dep("required", Some("P"), Some("A")),
                dep("required", Some("Q"), Some("A")),
            ],
            vec![
                dep("required", Some("P"), Some("A")),
                dep("incompatible", Some("P"), None),
            ],
            vec![
                dep("incompatible", Some("P"), Some("A")),
                dep("required", Some("P"), Some("A")),
            ],
            vec![
                dep("required", None, Some("A")),
                dep("incompatible", None, Some("A")),
            ],
            vec![dep("required", Some(&v.project_id), Some("other"))],
            vec![dep("incompatible", None, Some(&v.id))],
        ] {
            v.dependencies = edges;
            assert!(!shown(&v), "{loader} {:?}", v.dependencies);
        }
        v.dependencies = vec![
            dep("required", Some("P"), None),
            dep("incompatible", Some("P"), Some("Old")),
            dep("optional", None, None),
            dep("embedded", None, None),
        ];
        assert!(shown(&v));
        v.dependencies.clear();
    }
}

#[test]
fn exact_dependency_binds_owner_game_loader_and_earlier_release_remains_available() {
    let dir = tempdir().unwrap();
    let cache = Cache::open(dir.path()).unwrap();
    let api = || Api::snapshot(dir.path(), Default::default()).unwrap();
    let (game, project, pin) = ("1.21.10", "YL57xq9U", "PdQpfqPZ");
    let mut library = sample();
    library.id = pin.into();
    library.game_versions = vec![game.into()];
    library.files[0].url = library.files[0].url.replace("OihdIimA", pin);
    let mut root = library.clone();
    root.project_id = project.into();
    root.id = "aBn2niiX".into();
    root.files[0].url = format!(
        "https://cdn.modrinth.com/data/{project}/versions/{}/iris.jar",
        root.id
    );
    root.files[0].filename = "iris.jar".into();
    root.dependencies = vec![dep("required", Some(&library.project_id), Some(pin))];
    let addr = endpoint(&format!("version/{pin}"));
    for loader in ["forge", "neoforge", "fabric"] {
        library.loaders = vec![loader.into()];
        root.loaders = vec![loader.into()];
        let mut other = root.clone();
        other.id = "OtherIris".into();
        other.files[0].url = other.files[0].url.replace(&root.id, &other.id);
        other.dependencies.clear();
        let list = versions_url(project, game, &[loader]).unwrap();
        let choices =
            || api().mod_choices(project, game, loader, true).unwrap()["versions"].clone();
        let accepted = || {
            api()
                .compatible(
                    Search {
                        hits: vec![Hit {
                            id: project.into(),
                            project_type: "mod".into(),
                            ..Default::default()
                        }],
                        total: 1,
                        offline: true,
                    },
                    "mod",
                    game,
                    loader,
                    true,
                )
                .unwrap()
                .hits
                .len()
        };
        cache.store(list.as_str(), &[root.clone()]);
        cache.store(addr.as_str(), &library);
        assert_eq!(accepted(), 1);
        assert_eq!(choices()[0]["id"], root.id);
        let mut wrong = library.clone();
        wrong.game_versions = vec!["1.21.4".into()];
        cache.store(addr.as_str(), &wrong);
        assert_eq!(accepted(), 0);
        assert!(api().versions(project, game, loader).unwrap().is_empty());
        assert_eq!(choices(), json!([]));
        cache.store(list.as_str(), &[root.clone(), other.clone()]);
        assert_eq!(accepted(), 1);
        assert_eq!(choices().as_array().unwrap().len(), 1);
        assert_eq!(choices()[0]["id"], other.id);
        for edit in 0..4 {
            let mut changed = library.clone();
            match edit {
                0 => {
                    changed.loaders = vec![if loader == "forge" {
                        "neoforge"
                    } else {
                        "forge"
                    }
                    .into()]
                }
                1 => changed.project_id = "Foreign".into(),
                2 => changed.files.clear(),
                _ => changed.files[0].url = changed.files[0].url.replace(pin, "OtherPin"),
            }
            cache.store(addr.as_str(), &changed);
            assert_eq!(choices().as_array().unwrap().len(), 1);
            assert_eq!(choices()[0]["id"], other.id);
        }
        cache.store(addr.as_str(), &wrong);
        rusqlite::Connection::open(dir.path().join("modrinth.sqlite3"))
            .unwrap()
            .execute("UPDATE responses_v1 SET created=0", [])
            .unwrap();
        // Stale data about a pin never vetoes a candidate. The install
        // solver will request the exact dependency before committing.
        assert_eq!(choices().as_array().unwrap().len(), 2);
    }
}

#[test]
fn incomplete_hash_rejects_only_the_affected_release() {
    let good = sample();
    let mut bad = json!(good);
    bad["files"][0].as_object_mut().unwrap().remove("sha512");
    bad["files"][0]["hashes"] = json!({"sha1":"1".repeat(40)});
    let rows: Vec<Version> = serde_json::from_value(json!([bad, good])).unwrap();
    assert!(!compatible::jar_release(
        &rows[0],
        &good.project_id,
        "1.20.1",
        "fabric"
    ));
    assert!(compatible::jar_release(
        &rows[1],
        &good.project_id,
        "1.20.1",
        "fabric"
    ));
}

#[test]
#[ignore = "real Modrinth v2 metadata for the NeoForge 1.21.10 starter stack"]
fn live_iris_pin_matches_neoforge_sodium_and_lithium_target() {
    let dir = tempdir().unwrap();
    let api = Api::new(dir.path(), NetworkMode::Auto, Default::default()).unwrap();
    let (game, loader) = ("1.21.10", "neoforge");
    let selected = |project, id| {
        api.versions(project, game, loader)
            .unwrap()
            .into_iter()
            .find(|v| v.id == id)
            .unwrap()
    };
    let iris = selected("YL57xq9U", "aBn2niiX");
    let pin = iris
        .dependencies
        .iter()
        .find(|d| d.dependency_type == "required" && d.project_id.as_deref() == Some("AANobbMI"))
        .unwrap()
        .version_id
        .as_deref()
        .unwrap();
    let sodium = selected("AANobbMI", pin);
    assert_eq!(
        api.version(pin).unwrap().files[0].sha512,
        sodium.files[0].sha512
    );
    assert!(api.pins_fit(&iris, game, loader));
    assert!(!api.pins_fit(&iris, "1.21.4", loader));
    assert!(!api.pins_fit(&iris, game, "fabric"));
    let lithium = api
        .versions("gvQqBUqZ", game, loader)
        .unwrap()
        .into_iter()
        .find(|v| v.version_type == "release")
        .unwrap();
    for v in [iris, sodium, lithium] {
        println!(
            "{} {} {}",
            v.id,
            v.files[0].filename,
            v.status.as_deref().unwrap_or("legacy")
        );
        assert!(compatible::jar_release(&v, &v.project_id, game, loader));
    }
}
