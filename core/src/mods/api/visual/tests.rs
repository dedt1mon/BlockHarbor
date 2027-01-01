use super::*;
use crate::NetworkMode;
use std::collections::HashMap;
use std::fs;
use std::sync::{atomic::AtomicBool, Arc};
use tempfile::{tempdir, TempDir};

const GAME: &str = "1.21.1";
const PROJECT: &str = "izsIPI7a";
const VERSION: &str = "lmC9ppNR";

#[test]
#[ignore = "Checks both live Modrinth catalogs and streams two small ZIP files into a temporary directory"]
fn live_visual_catalog_and_download() {
    let dir = tempdir().unwrap();
    let api = Api::new(
        dir.path(),
        NetworkMode::Auto,
        Arc::new(AtomicBool::new(false)),
    )
    .unwrap();
    for (kind, query, filter, project, version, base) in [
        (Kind::Shader, "MakeUp", "iris", PROJECT, VERSION, "shaders/"),
        (
            Kind::Resource,
            "Default Dark Mode",
            "16x",
            "6SLU7tS5",
            "KW0bu9nm",
            "pack.mcmeta",
        ),
    ] {
        let page = api
            .visual_search(kind, GAME, query, "downloads", filter, 0)
            .unwrap();
        assert!(!page.offline && !page.hits.is_empty());
        assert!(page
            .hits
            .iter()
            .all(|hit| hit.project_type == kind.project_type()));
        assert!(page.hits.iter().any(|hit| hit.id == project));
        let (versions, stale) = api
            .visual_versions_with_status(kind, GAME, project)
            .unwrap();
        assert!(!stale);
        assert!(versions.iter().any(|v| v.id == version));
        assert!(versions
            .iter()
            .all(|v| archive(kind, GAME, project, v).is_some()));
        let (release, file) = api.visual_file(kind, GAME, project, version).unwrap();
        let target = dir.path().join(&file.filename);
        api.visual_download(&file, &target).unwrap();
        assert_eq!(fs::metadata(&target).unwrap().len(), file.size);
        let mut zip = zip::ZipArchive::new(fs::File::open(target).unwrap()).unwrap();
        assert!(zip.file_names().any(|n| n.unwrap().starts_with(base)));
        if kind == Kind::Resource {
            let metadata: serde_json::Value =
                serde_json::from_reader(zip.by_name(base).unwrap()).unwrap();
            eprintln!("Resource format {}", metadata["pack"]["pack_format"]);
        }
        eprintln!(
            "Modrinth {} {} • {} versions • {} bytes • verified SHA-512",
            query,
            release.version_number,
            versions.len(),
            file.size
        );
        if kind == Kind::Shader {
            let mut wrong = file;
            wrong.sha512 = "a".repeat(128);
            let rejected = dir.path().join("wrong.zip");
            assert_eq!(
                api.visual_download(&wrong, &rejected).unwrap_err(),
                INTEGRITY
            );
            assert!(!rejected.exists());
            assert!(fs::read_dir(dir.path()).unwrap().all(|f| !f
                .unwrap()
                .file_name()
                .to_string_lossy()
                .ends_with(".part")));
        }
    }
}

fn sample() -> Version {
    serde_json::from_value(json!({
        "id": VERSION, "project_id": PROJECT, "name":"Test shader", "version_number":"v1.0+test", "version_type":"release","date_published":"2026-03-20T00:00:00Z",
        "game_versions":[GAME],"loaders":["iris","optifine"],
        "files":[{"url":"https://cdn.modrinth.com/data/izsIPI7a/versions/lmC9ppNR/Test%20%2B%20Pack.zip",
            "filename":"Test + Pack.zip","primary":true,"size":65536,
            "hashes":{"sha512":"a".repeat(128)}}]
    })).unwrap()
}

fn project(api: &Api, id: &str, kind: &str, client_side: &str) {
    api.cache.store(
        endpoint(&format!("project/{PROJECT}")).as_str(),
        &Project {
            id: id.into(),
            project_type: kind.into(),
            client_side: client_side.into(),
            ..Default::default()
        },
    );
}
fn offline() -> (TempDir, Api) {
    let dir = tempdir().unwrap();
    let mut api = Api::new(
        dir.path(),
        NetworkMode::Auto,
        Arc::new(AtomicBool::new(false)),
    )
    .unwrap();
    api.http.offline = true;
    project(&api, PROJECT, "shader", "required");
    (dir, api)
}

#[test]
fn filters_use_game_type_and_one_optional_category_without_mod_loader() {
    for (kind, category) in [
        (Kind::Shader, "iris"),
        (Kind::Shader, "optifine"),
        (Kind::Resource, "512x+"),
        (Kind::Resource, ""),
    ] {
        let url = search_url(kind, GAME, " тест & ", "downloads", category, 40).unwrap();
        let pairs = url.query_pairs().collect::<HashMap<_, _>>();
        assert_eq!(pairs["offset"], "40");
        assert_eq!(pairs["limit"], "20");
        assert_eq!(pairs["index"], "downloads");
        assert_eq!(pairs["query"], "тест &");
        let facets: Vec<Vec<String>> = serde_json::from_str(&pairs["facets"]).unwrap();
        assert_eq!(facets[0], [format!("project_type:{}", kind.project_type())]);
        assert_eq!(facets[1], ["versions:1.21.1"]);
        assert_eq!(facets[2], client_sides());
        if !category.is_empty() {
            assert_eq!(facets[3], [format!("categories:{category}")]);
        } else {
            assert_eq!(facets.len(), 3);
        }
    }
    for (game, filter, sort) in [
        ("", "iris", "downloads"),
        ("1.21:1", "iris", "downloads"),
        (GAME, "iris OR mod", "relevance"),
        (GAME, "", "invalid"),
    ] {
        assert!(search_url(Kind::Shader, game, "", sort, filter, 0).is_err());
    }
    assert!(search_url(Kind::Shader, GAME, "\n", "updated", "", 0).is_err());
    assert!(list_url("../project", GAME, 0).is_err());
    let url = list_url(PROJECT, GAME, PAGE).unwrap();
    let pairs = url.query_pairs().collect::<HashMap<_, _>>();
    assert_eq!(pairs["game_versions"], r#"["1.21.1"]"#);
    assert!(!pairs.contains_key("loaders"));
}

#[test]
fn exact_file_binds_cdn_extension_identity_and_integrity() {
    let mut version = sample();
    let allowed = |v: &Version| archive(Kind::Shader, GAME, PROJECT, v).is_some();
    let source = version.files[0].url.clone();
    assert!(allowed(&version));
    assert!(super::super::cdn(&version.files[0]).is_err()); // JAR policy stays separate.
    for url in [
        source.replace(VERSION, "v1.0%2Btest"),
        source.replace("%2B", "+"),
    ] {
        version.files[0].url = url;
        assert!(allowed(&version));
    }
    for url in [
        source.replace("https:", "http:"),
        source.replace("cdn.modrinth.com", "user@cdn.modrinth.com"),
        source.replace("cdn.modrinth.com", "cdn.modrinth.com.example.org"),
        source.replace("cdn.modrinth.com", "cdn.modrinth.com:8080"),
        source.replace(PROJECT, "unrelated"),
        source.replace(VERSION, "unrelated"),
        source.replace(VERSION, "%2E%2E"),
        source.replace(VERSION, "foo/../lmC9ppNR"),
        source.replace("Test", "Different"),
        source.replace("%20", "%2f"),
        source.replace("%20", "%ZZ"),
        source.replace(".zip", ".jar"),
        format!("{source}#info"),
        format!("{source}?x=1"),
    ] {
        version.files[0].url = url;
        assert!(!allowed(&version));
    }
    let mut version = sample();
    let base = version.files[0].clone();
    for file in [
        ModFile {
            size: 0,
            ..base.clone()
        },
        ModFile {
            size: MAX_ZIP + 1,
            ..base.clone()
        },
        ModFile {
            sha512: "a".repeat(40),
            ..base.clone()
        },
        ModFile {
            sha512: "g".repeat(128),
            ..base.clone()
        },
        ModFile {
            filename: "../path.zip".into(),
            ..base.clone()
        },
        ModFile {
            filename: "bad.jar".into(),
            url: source.replace("Test%20%2B%20Pack.zip", "bad.jar"),
            ..base.clone()
        },
    ] {
        version.files[0] = file;
        assert!(!allowed(&version));
    }
    version.files = vec![base.clone(), base];
    assert!(!allowed(&version));
    version.files[0].primary = false;
    assert!(allowed(&version));
    version.files[1].primary = false;
    assert!(!allowed(&version));
}

#[test]
fn selected_version_is_revalidated_even_when_metadata_is_cached() {
    let (_dir, api) = offline();
    let ver = endpoint(&format!("version/{VERSION}"));
    let file = || api.visual_file(Kind::Shader, GAME, PROJECT, VERSION);
    let ok = sample();
    api.cache.store(ver.as_str(), &ok);
    assert_eq!(file().unwrap().1.filename, "Test + Pack.zip");
    for (id, kind, client_side) in [
        ("other", "shader", "required"),
        (PROJECT, "mod", "required"),
        (PROJECT, "shader", "unsupported"),
        (PROJECT, "resourcepack", "required"),
    ] {
        project(&api, id, kind, client_side);
        assert_eq!(file().unwrap_err(), TYPE);
    }
    project(&api, PROJECT, "shader", "required");
    for bad in [
        Version {
            id: "x".into(),
            ..ok.clone()
        },
        Version {
            project_id: "x".into(),
            ..ok.clone()
        },
        Version {
            game_versions: vec!["1.21".into()],
            ..ok.clone()
        },
        Version {
            loaders: vec!["minecraft".into()],
            ..ok.clone()
        },
        Version {
            version_type: "preview".into(),
            ..ok.clone()
        },
        Version {
            files: vec![],
            ..ok.clone()
        },
    ] {
        api.cache.store(ver.as_str(), &bad);
        assert!(file().is_err());
    }
}

fn release(id: &str, channel: &str, day: u8) -> Version {
    let mut v = sample();
    v.id = id.into();
    v.files[0].url = v.files[0].url.replace(VERSION, id);
    v.version_type = channel.into();
    v.date_published = format!("2026-03-{day:02}T00:00:00Z");
    v
}

#[test]
fn pages_deduplicate_recheck_game_and_sort_by_channel_then_date() {
    let (dir, api) = offline();
    let query = search_url(Kind::Shader, GAME, "a", "newest", "iris", 0).unwrap();
    let page:Search=serde_json::from_value(json!({"total_hits":3,"hits":[
        {"title":"Example","description":"pack","author":"A","downloads":12,"project_type":"shader","project_id":PROJECT,"client_side":"required","versions":[GAME],"categories":["iris"]},
        {"title":"Resource","description":"pack","author":"B","downloads":11,"project_type":"resourcepack","project_id":"Other","client_side":"required"},
        {"title":"Server","description":"pack","author":"C","downloads":3,"project_type":"shader","project_id":"Server","client_side":"unsupported"}
    ]})).unwrap();
    api.cache.store(query.as_str(), &page);
    api.cache.store(
        list_url(PROJECT, GAME, 0).unwrap().as_str(),
        &vec![sample()],
    );
    let search = || {
        api.visual_search(Kind::Shader, GAME, "a", "newest", "iris", 0)
            .unwrap()
    };
    assert_eq!(search().hits.len(), 1);
    assert_eq!(search().hits[0].id, PROJECT);
    let list = |offset| list_url(PROJECT, GAME, offset).unwrap();
    let mut first = vec![release("Beta", "beta", 25); PAGE];
    first[0] = release("Alpha", "alpha", 28);
    first[1] = release("Old", "release", 10);
    first[2] = release("OtherGame", "release", 17);
    first[2].game_versions.clear();
    api.cache.store(list(0).as_str(), &first);
    api.cache.store(
        list(PAGE).as_str(),
        &vec![release("Current", "release", 15)],
    );
    let versions = || {
        api.visual_versions_with_status(Kind::Shader, GAME, PROJECT)
            .unwrap()
    };
    let (rows, stale) = versions();
    assert!(!stale);
    assert_eq!(
        rows.iter().map(|v| v.id.as_str()).collect::<Vec<_>>(),
        ["Current", "Old", "Beta", "Alpha"]
    );
    let automatic = || api.visual_file(Kind::Shader, GAME, PROJECT, "");
    assert_eq!(automatic().unwrap().0.id, "Current");
    rusqlite::Connection::open(dir.path().join("modrinth.sqlite3"))
        .unwrap()
        .execute("UPDATE responses_v1 SET created=0", [])
        .unwrap();
    assert!(search().offline && versions().1);
    let alpha = release("Alpha", "alpha", 28);
    api.cache.store(
        list(0).as_str(),
        &vec![alpha.clone(), release("Beta", "beta", 25)],
    );
    assert_eq!(automatic().unwrap().0.id, "Beta");
    api.cache.store(list(0).as_str(), &vec![alpha.clone()]);
    assert_eq!(automatic().unwrap_err(), MISSING);
    api.cache.store(endpoint("version/Alpha").as_str(), &alpha);
    assert!(api
        .visual_file(Kind::Shader, GAME, PROJECT, "Alpha")
        .is_ok());
}

#[test]
fn cancellation_stops_cached_queries_and_never_touches_existing_files() {
    let dir = tempdir().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let mut api = Api::new(dir.path(), NetworkMode::Auto, stop.clone()).unwrap();
    api.http.offline = true;
    project(&api, PROJECT, "shader", "required");
    api.cache.store(
        list_url(PROJECT, GAME, 0).unwrap().as_str(),
        &vec![sample()],
    );
    let rows = api.visual_versions(Kind::Shader, GAME, PROJECT).unwrap();
    let file = archive(Kind::Shader, GAME, PROJECT, &rows[0]).unwrap();
    let target = dir.path().join(&file.filename);
    fs::write(&target, b"keep").unwrap();
    stop.store(true, std::sync::atomic::Ordering::Release);
    assert!(api.visual_versions(Kind::Shader, GAME, PROJECT).is_err());
    assert!(api.visual_file(Kind::Shader, GAME, PROJECT, "").is_err());
    assert!(api.visual_download(file, &target).is_err());
    assert_eq!(fs::read(target).unwrap(), b"keep");
}

#[test]
fn project_facets_cannot_publish_hidden_or_server_only_zip_files() {
    let mut v = sample();
    assert!(archive(Kind::Shader, GAME, PROJECT, &v).is_some());
    for state in ["draft", "scheduled", "private", "deleted"] {
        v.status = Some(state.into());
        assert!(archive(Kind::Shader, GAME, PROJECT, &v).is_none());
    }
    v.status = None;
    v.environment = Some("server_only".into());
    assert!(archive(Kind::Shader, GAME, PROJECT, &v).is_none());
}
