use super::*;
use crate::NetworkMode;
use std::collections::HashMap;
use std::sync::{atomic::AtomicBool, Arc};
use tempfile::{tempdir, TempDir};

const PROJECT: &str = "Hum8md2q";
const VERSION: &str = "K62cHzvN";
fn sample() -> Version {
    serde_json::from_value(json!({
        "id": VERSION, "project_id": PROJECT, "name":"Aluminium 2.0.1",
        "version_number":"2.0.1", "version_type":"release","date_published":"2024-08-21T00:00:00Z",
        "game_versions":["1.21.1"],"loaders":["neoforge"],
        "files":[{"url":"https://cdn.modrinth.com/data/Hum8md2q/versions/K62cHzvN/Aluminium%202.0.1.mrpack",
            "filename":"Aluminium 2.0.1.mrpack","primary":true,"size":2155,
            "hashes":{"sha512":"a".repeat(128)}}]
    })).unwrap()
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
    store_project(&api, PROJECT, KIND, "required");
    (dir, api)
}
fn store_project(api: &Api, id: &str, kind: &str, client: &str) {
    api.cache.store(
        endpoint(&format!("project/{PROJECT}")).as_str(),
        &Project {
            id: id.into(),
            project_type: kind.into(),
            client_side: client.into(),
            ..Project::default()
        },
    );
}

#[test]
fn filters_only_include_selected_axes_and_resist_query_injection() {
    let q = "Космос &offset=33";
    for (game, loader) in [
        ("", ""),
        ("1.21.1", ""),
        ("", "neoforge"),
        ("1.21.1", "neoforge"),
    ] {
        let url = search_url(game, loader, q, "downloads", 20).unwrap();
        let p = url.query_pairs().collect::<HashMap<_, _>>();
        assert_eq!(p["query"], q);
        assert_eq!(p["limit"], "20");
        assert_eq!(p["offset"], "20");
        assert_eq!(p["index"], "downloads");
        let facets: Vec<Vec<String>> = serde_json::from_str(&p["facets"]).unwrap();
        assert_eq!(facets[0], ["project_type:modpack"]);
        assert_eq!(
            facets.iter().any(|f| f[0] == "versions:1.21.1"),
            !game.is_empty()
        );
        assert_eq!(
            facets.iter().any(|f| f[0] == "categories:neoforge"),
            !loader.is_empty()
        );
        let list = list_url(PROJECT, game, loader, PAGE).unwrap();
        let p = list.query_pairs().collect::<HashMap<_, _>>();
        assert_eq!(p.contains_key("loaders"), !loader.is_empty());
        assert_eq!(p.contains_key("game_versions"), !game.is_empty());
        assert_eq!(p["offset"], PAGE.to_string());
    }
    assert!(search_url("1.21:1", "", "", "updated", 0).is_err());
    assert!(search_url("", "forge OR mod", "", "updated", 0).is_err());
    assert!(search_url("", "", "", "invalid", 0).is_err());
    assert!(search_url("", "", "", "updated", 100_001).is_err());
    assert!(list_url("../project", "", "", 0).is_err());
}

#[test]
fn rejects_cross_project_version_mod_or_server_only_project_even_if_cached() {
    let (_dir, api) = offline();
    let url = endpoint(&format!("version/{VERSION}"));
    let v = sample();
    api.cache.store(url.as_str(), &v);
    assert_eq!(api.pack_file(PROJECT, VERSION).unwrap().size, 2155);
    for (id, kind, side) in [
        (PROJECT, "mod", "required"),
        (PROJECT, KIND, "unsupported"),
        ("alien", KIND, "required"),
    ] {
        store_project(&api, id, kind, side);
        assert_eq!(api.pack_file(PROJECT, VERSION).unwrap_err(), NOT_PACK);
        assert_eq!(api.pack_versions(PROJECT, "", "").unwrap_err(), NOT_PACK);
    }
    store_project(&api, PROJECT, KIND, "required");
    let mut alien = sample();
    alien.project_id = "alien".into();
    api.cache.store(url.as_str(), &alien);
    assert_eq!(api.pack_file(PROJECT, VERSION).unwrap_err(), NO_FILE);
    let mut wrong = sample();
    wrong.id = "alien".into();
    api.cache.store(url.as_str(), &wrong);
    assert_eq!(api.pack_file(PROJECT, VERSION).unwrap_err(), BAD);
}

#[test]
fn archive_must_be_unambiguous_on_project_cdn_with_size_and_full_hash() {
    let mut v = sample();
    let direct = v.files[0].url.clone();
    v.files[0].url = direct.replace(VERSION, "2.0.1");
    assert!(archive(PROJECT, &v).is_some());
    for bad in [
        direct.replace("https:", "http:"),
        direct.replace("cdn.modrinth.com", "user@cdn.modrinth.com"),
        direct.replace("cdn.modrinth.com", "cdn.modrinth.com.example.org"),
        direct.replace("cdn.modrinth.com", "cdn.modrinth.com:8080"),
        direct.replace(PROJECT, "other"),
        direct.replace(VERSION, "other"),
        direct.replace("Aluminium", "other"),
        direct.replace(".mrpack", ".jar"),
        format!("{direct}#other"),
        format!("{direct}?key=secret"),
    ] {
        v.files[0].url = bad;
        assert!(archive(PROJECT, &v).is_none());
    }
    let mut v = sample();
    v.files[0].size = 0;
    assert!(archive(PROJECT, &v).is_none());
    v.files[0].size = 1;
    v.files[0].filename = "../x.mrpack".into();
    assert!(archive(PROJECT, &v).is_none());
    v.files[0].filename = "x.mrpack".into();
    v.files[0].sha512 = "b".repeat(40);
    assert!(archive(PROJECT, &v).is_none());
    let mut v = sample();
    v.files[0].primary = false;
    assert!(archive(PROJECT, &v).is_some());
    v.files.push(v.files[0].clone());
    assert!(archive(PROJECT, &v).is_none());
    v.files[1].primary = true;
    assert!(archive(PROJECT, &v).is_some());
    v.files[0].primary = true;
    assert!(archive(PROJECT, &v).is_none());
}

#[test]
fn paged_v2_cache_filters_each_version_and_marks_stale_results() {
    let (dir, api) = offline();
    let query = search_url("", "", "Aluminium", "relevance", 0).unwrap();
    let page: Search = serde_json::from_value(json!({"total_hits":3,"hits":[
        {"title":"Example","description":"pack","author":"A","downloads":12,"project_type":"modpack","project_id":PROJECT,"client_side":"required"},
        {"title":"Not a pack","description":"mod","author":"B","downloads":2,"project_type":"mod","project_id":"Other","client_side":"required"},
        {"title":"Server","description":"server","author":"C","downloads":1,"project_type":"modpack","project_id":"Server","client_side":"unsupported"}
    ]})).unwrap();
    api.cache.store(query.as_str(), &page);
    api.cache.store(
        &format!("display-packs-v2/{PROJECT}"),
        &PackIndex::new(PROJECT, vec![sample()]).unwrap(),
    );
    let results = api
        .search_packs("", "", "Aluminium", "relevance", 0)
        .unwrap();
    assert_eq!(results.hits.len(), 1);
    assert_eq!(results.hits[0].id, PROJECT);
    assert!(!results.offline);
    let mut first = vec![sample(); PAGE];
    first[0].loaders = vec!["fabric".into()];
    first[0].id = "otherLoader".into();
    first[1].game_versions = vec!["1.20.1".into()];
    first[1].id = "otherGame".into();
    first[2].files[0].sha512.clear();
    first[2].id = "badDigest".into();
    first[3].project_id = "other".into();
    first[3].id = "foreign".into();
    let mut newest = sample();
    newest.id = "New".into();
    newest.files[0].url = newest.files[0].url.replace(VERSION, "New");
    newest.date_published = "2025-07-01T22:00:01Z".into();
    let list = |offset| list_url(PROJECT, "1.21.1", "neoforge", offset).unwrap();
    api.cache.store(list(0).as_str(), &first);
    api.cache.store(list(PAGE).as_str(), &vec![newest]);
    let read = || api.pack_versions(PROJECT, "1.21.1", "neoforge").unwrap();
    let (releases, stale) = read();
    assert!(!stale);
    assert_eq!(releases.len(), 2);
    assert_eq!(releases[0].id, "New");
    assert_eq!(releases[1].id, VERSION);
    let wire = json!(releases);
    assert_eq!(wire[1]["size"], 2155);
    assert_eq!(wire[1]["games"], json!(["1.21.1"]));
    assert!(!wire.to_string().contains("https://"));
    rusqlite::Connection::open(dir.path().join("modrinth.sqlite3"))
        .unwrap()
        .execute("UPDATE responses_v1 SET created=0", [])
        .unwrap();
    assert!(read().1);
    assert!(
        api.search_packs("", "", "Aluminium", "relevance", 0)
            .unwrap()
            .offline
    );
}

#[test]
fn compact_pack_preview_shares_filters_without_supplying_install_metadata() {
    let (dir, api) = offline();
    let read = |game: &str, loader: &str, preview| {
        let mut reader = Api::new(
            dir.path(),
            NetworkMode::Auto,
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap()
        .browse();
        reader.http.offline = true;
        reader.pack_choices(PROJECT, game, loader, preview)
    };
    let mut forge = sample();
    forge.id = "Forge202".into();
    forge.files[0].url = forge.files[0].url.replace(VERSION, "Forge202");
    forge.loaders = vec!["forge".into()];
    forge.game_versions = vec!["1.20.1".into()];
    let mut moved = sample();
    moved.project_id = "foreign".into();
    let mut bad = sample();
    bad.files[0].sha512.clear();
    let index = PackIndex::new(PROJECT, vec![bad, moved, forge.clone(), sample()]).unwrap();
    assert_eq!(index.rows.len(), 2);
    assert!(!json!(index).to_string().contains("https:"));
    api.cache
        .store(&format!("display-packs-v2/{PROJECT}"), &index);
    assert_eq!(
        read("1.20.1", "forge", true).unwrap()["versions"][0]["id"],
        forge.id
    );
    assert_eq!(
        read("", "neoforge", true).unwrap()["versions"][0]["id"],
        VERSION
    );
    let none = read("1.20.1", "neoforge", true).unwrap();
    assert_eq!(none, json!({"preview":false,"offline":false,"versions":[]}));
    assert_eq!(
        read("", "", false).unwrap()["versions"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert!(api.pack_file(PROJECT, VERSION).is_err());
    rusqlite::Connection::open(dir.path().join("modrinth.sqlite3"))
        .unwrap()
        .execute("UPDATE responses_v1 SET created=0", [])
        .unwrap();
    let stale = read("", "", true).unwrap();
    assert_eq!(stale["preview"], true);
    assert_eq!(stale["offline"], true);
    assert_eq!(read("", "", false).unwrap()["offline"], true);
    store_project(&api, PROJECT, KIND, "unsupported");
    assert_eq!(read("", "", true).unwrap_err(), NOT_PACK);
}

#[test]
fn pack_previews_use_complete_legacy_pages_and_reject_invalid_filters() {
    let (_dir, api) = offline();
    let old = list_url(PROJECT, "1.21.1", "neoforge", 0).unwrap();
    api.cache.store(old.as_str(), &vec![sample()]);
    let page = api
        .pack_choices(PROJECT, "1.21.1", "neoforge", true)
        .unwrap();
    assert_eq!(page["preview"], false);
    assert_eq!(page["versions"][0]["id"], VERSION);
    let (_dir, api) = offline();
    let miss = api.pack_choices("Other9", "", "", true).unwrap();
    assert_eq!(miss, json!({"preview":true,"versions":[],"offline":true}));
    let (_dir, api) = offline();
    assert!(api.pack_choices(PROJECT, "1:/", "neoforge", true).is_err());
    assert!(PackIndex::new(PROJECT, vec![Version::default(); PAGE * MAX_PAGES]).is_err());
}
