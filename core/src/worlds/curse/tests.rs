//! Managed API boundary tests, independent of any live credentials.
use super::*;

const PROJECT: u32 = 1205928;
const FILE: u32 = 7258325;
const ART: &str =
    "https://media.forgecdn.net/avatars/thumbnails/1534/78/256/256/638996054463218928.jpeg";

fn listing(rows: Vec<Value>) -> Value {
    json!({"items":rows,"offset":0,"pageSize":20,"total":100,"categories":[]})
}

#[test]
fn origins_are_https_or_explicit_loopback_only() {
    for good in [
        "https://maps.example.org",
        "https://maps.example.org:8443/",
        "http://127.0.0.1:37828",
    ] {
        assert!(http::origin(good).is_ok(), "{good}");
    }
    for bad in [
        "",
        "file:///tmp/maps",
        "http://127.1:37828",
        "http://127.0.0.1",
        "http://127.0.0.1:0",
        "http://localhost:37828",
        "http://example.org:37828",
        "http://127.0.0.1:37828@else.org",
        "http://127.0.0.1:37828/../../",
        "https://maps.example.org/assets",
        "https://@maps.example.org",
        "https://user:passwd@maps.example.org",
        "https://maps.example.org#debug",
        "https://maps.example.org?key=foo",
        "https://maps.example.org:0",
        "https://maps.example.org\r\nX-Test: header",
    ] {
        assert!(http::origin(bad).is_err(), "{bad}");
    }
}

#[test]
fn raw_api_urls_tokens_and_unknown_text_do_not_reach_the_renderer() {
    let mut raw = listing(vec![
        json!({"id":PROJECT,"project":"Block\u{202e}Test", "allowed":true,
        "thumbnailUrl":ART,"apiKey":"redacted","other":{"url":"https://else.org"},"slug":"./../"}),
    ]);
    raw["categories"] = json!([{"name":"Puzzle","id":3,"unknown":"redacted"}]);
    let local = MapPage::default();
    let result = projects(&raw, 0, &local).unwrap();
    assert_eq!(result["items"][0]["project"], "BlockTest");
    assert_eq!(result["items"][0]["hasIcon"], true);
    assert_eq!(result["items"][0]["slug"], "");
    assert!(!result.to_string().contains("https://"));
    assert!(!result.to_string().contains("redacted"));
    assert_eq!(local.art.lock().unwrap().len(), 1);
    let never = MapPage::default();
    never.stop.store(true, Ordering::Release);
    assert!(projects(&raw, 0, &never).is_err());
    assert!(never.art.lock().unwrap().is_empty());
    raw["items"][0]["thumbnailUrl"] = json!("https://else.org/path.png");
    let fresh = projects(&raw, 0, &local).unwrap();
    assert_eq!(fresh["items"][0]["hasIcon"], false);
    assert!(local.art.lock().unwrap().is_empty());
}

#[test]
fn bounded_pages_ignore_untrusted_navigation_flags() {
    let project = json!({"id":PROJECT,"project":"BlockTest"});
    let mut raw = listing(vec![project.clone()]);
    raw["total"] = json!(19000);
    raw["more"] = json!(true);
    raw["offset"] = json!(9980);
    let page = MapPage::default();
    let last = projects(&raw, 9980, &page).unwrap();
    assert_eq!(last["more"], false);
    assert_eq!(last["limited"], true);
    assert!(projects(&raw, 0, &page).is_err());
    assert!(!valid_offset(1) && !valid_offset(10_000));
    assert!(projects(&listing(vec![project.clone(); 21]), 0, &page).is_err());
    assert!(projects(&listing(vec![project; 2]), 0, &page).is_err());
}

#[test]
fn explicit_files_require_compatible_version_and_allowed_size() {
    let mut file = json!({"id":FILE,"name":"world.zip","compatible":true,"allowed":true,
        "versions":["1.12.2"],"size":2000,"reason":null});
    let ok = files(&listing(vec![file.clone()]), 0, "1.12.2").unwrap();
    assert_eq!(ok["items"][0]["allowed"], true);
    assert_eq!(ok["items"][0]["compatible"], true);
    file["size"] = json!(MAX_MAP + 1);
    file["reason"] = json!("private-server-details");
    let err = files(&listing(vec![file]), 0, "1.8").unwrap();
    assert_eq!(err["items"][0]["allowed"], false);
    assert_eq!(err["items"][0]["compatible"], false);
    assert_eq!(err["items"][0]["reason"], Value::Null);
    assert_eq!(
        issue(&json!("CURSE_SELECT_FILE")),
        Some("CURSE_SELECT_FILE")
    );
}

fn headers() -> HeaderMap {
    let mut h = HeaderMap::new();
    for (k, v) in [
        ("content-length", "4096".into()),
        ("content-type", "application/zip".into()),
        ("x-bh-name", STANDARD.encode("Северный порт")),
        ("x-bh-file", FILE.to_string()),
        ("x-bh-project", PROJECT.to_string()),
        ("x-bh-sha1", "a1".repeat(20)),
    ] {
        h.insert(k, v.parse().unwrap());
    }
    h
}

#[test]
fn only_accept_an_identity_bound_zip_with_unique_required_headers() {
    let h = headers();
    let auto = metadata(&h, PROJECT, 0).unwrap();
    assert_eq!(auto.file, FILE);
    assert_eq!(auto.name, "Северный порт");
    assert_eq!(auto.size, 4096);
    assert_eq!(auto.sha1, [0xa1; 20]);
    assert!(metadata(&h, PROJECT, FILE).is_ok());
    assert!(metadata(&h, PROJECT + 1, FILE).is_err());
    assert!(metadata(&h, PROJECT, FILE + 1).is_err());
    for k in h.keys() {
        let mut missing = h.clone();
        missing.remove(k);
        assert!(metadata(&missing, PROJECT, FILE).is_err());
        let mut twice = h.clone();
        twice.append(k, h[k].clone());
        assert!(metadata(&twice, PROJECT, FILE).is_err());
    }
    for (k, v) in [
        ("content-length", "2147483649"),
        ("content-length", "0"),
        ("x-bh-sha1", "aabb"),
        ("x-bh-name", "+++"),
        ("x-bh-file", "0"),
        ("content-type", "text/html"),
        ("content-encoding", "gzip"),
        ("transfer-encoding", "chunked"),
    ] {
        let mut bad = h.clone();
        bad.insert(k, v.parse().unwrap());
        assert!(metadata(&bad, PROJECT, 0).is_err());
    }
}

#[test]
fn renderer_cannot_supply_keys_origins_or_headers() {
    for wire in [
        json!({"action":"curseKey","key":"old"}),
        json!({"action":"curseIcon","project":PROJECT,"url":ART}),
        json!({"action":"installCurse","project":PROJECT,"file":FILE,"url":ART}),
        json!({"action":"curseFiles","project":PROJECT,"offset":0,"compatible":true,"key":"x"}),
        json!({"action":"curseSearch","query":"a","category":0,"sort":1,"offset":0,"compatible":true,"classId":6}),
        json!({"action":"curseAccess","origin":"http://127.0.0.1:1234"}),
    ] {
        assert!(serde_json::from_value::<Op>(wire).is_err());
    }
    let op = serde_json::from_value::<Op>(
        json!({"action":"installCurse","project":PROJECT,"file":FILE}),
    )
    .unwrap();
    assert!(op.permitted(true).is_ok());
    assert!(!op.read_only());
}

#[test]
fn bundled_project_and_file_are_checked_as_a_pair() {
    for (p, f) in [
        (1205928, 7258325),
        (1123725, 6145793),
        (1606883, 9320642),
        (307740, 7881097),
    ] {
        assert!(crate::worlds::pinned_map(p, f));
        assert!(!crate::worlds::pinned_map(p, f + 1));
    }
    assert!(!crate::worlds::pinned_map(1205928, 6145793));
    let cdn = crate::packs::download::map_location;
    let source = "https://edge.forgecdn.net/files/7258/325/World%20one.zip";
    assert!(cdn(source, FILE).is_ok());
    assert!(cdn(source, FILE + 1).is_err());
    assert!(cdn(
        "https://mediafilez.forgecdn.net/files/7881/097/One.zip",
        7881097
    )
    .is_ok());
    assert!(cdn(
        "https://mediafilez.forgecdn.net/files/7881/97/One%2FMore.zip",
        7881097
    )
    .is_err());
}
