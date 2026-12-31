//! Public IPC contract. All files and profiles belong to an isolated test root.
use bh_core::{manager::Manager, profiles::Op};
use serde_json::{json, Value};

fn profile(m: &Manager, loader: &str, game: &str) -> String {
    m.library(Some(Op::Create {
        optimize: true,
        name: format!("Проверка {loader}"),
        version: game.into(),
        loader: loader.into(),
        loader_version: None,
    }))
    .unwrap()
    .active
}
fn query(kind: Option<&str>) -> Value {
    let mut op = json!({"action":"search","source":"github","query":"","sort":"relevance","category":"","offset":0});
    if let Some(k) = kind {
        op["kind"] = json!(k);
    }
    op
}
#[test]
fn three_sections_accept_only_reviewed_catalog_ids() {
    let dir = tempfile::tempdir().unwrap();
    let m = Manager::open(dir.path().join("BlockHarbor-Dev4")).unwrap();
    let id = profile(&m, "forge", "1.20.1");
    let page = m
        .mods(&id, serde_json::from_value(query(None)).unwrap())
        .unwrap();
    // Forge 1.20.1 includes Not Enough Animations in the reviewed feed.
    let mut projects: Vec<_> = page["hits"]
        .as_array()
        .unwrap()
        .iter()
        .map(|hit| hit["id"].as_str().unwrap())
        .collect();
    projects.sort_unstable();
    assert_eq!(projects, ["Cg6Uc79H", "H5XMjpHi", "MPCX6s5C", "rxIIYO6c"]);
    assert_eq!(page["total"], projects.len());
    assert!(!page.to_string().contains("https://"));
    let hit = &page["hits"][0];
    assert!(hit["githubOnly"].as_bool().unwrap());
    assert!(hit["publisher"]["versions"][0]["id"]
        .as_str()
        .unwrap()
        .starts_with("BHghV"));
    for (k, total) in [("resource", 2), ("shader", 1)] {
        let result = m
            .visual(&id, serde_json::from_value(query(Some(k))).unwrap())
            .unwrap();
        assert_eq!(result["total"], total);
        assert!(result["hits"][0]["publisher"]["repo"]
            .as_str()
            .unwrap()
            .contains('/'));
        let op = json!({"action":"plan","kind":k,"project":"6SLU7tS5","version":"BHghV580228057"});
        assert!(m.visual(&id, serde_json::from_value(op).unwrap()).is_err());
    }
    let mut invalid = query(None);
    invalid["source"] = json!("https://example.invalid");
    assert!(serde_json::from_value::<bh_core::mods::Op>(invalid).is_err());
}

#[test]
#[ignore = "fetches three reviewed GitHub release assets, requires network"]
fn live_author_downloads_validate_stage_and_confirm() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("BlockHarbor-Dev4");
    let m = Manager::open(root.clone()).unwrap();
    let id = profile(&m, "fabric", "1.20.1");
    let instance = root.join("instances").join(&id);
    for (kind, project, version, folder) in [
        ("mod", "gvQqBUqZ", "BHghV321527129", "mods"),
        ("resource", "6SLU7tS5", "BHghV116252466", "resourcepacks"),
        ("shader", "ZvMtQlho", "BHghV319804835", "shaderpacks"),
    ] {
        let call = |mut op: Value| {
            if kind == "mod" {
                m.mods(&id, serde_json::from_value(op).unwrap())
            } else {
                op["kind"] = json!(kind);
                m.visual(&id, serde_json::from_value(op).unwrap())
            }
        };
        let p = call(json!({"action":"plan","project":project,"version":version})).unwrap();
        assert_ne!(p["blocked"], true, "{p}");
        assert!(p.to_string().contains("GitHub"), "{p}");
        assert!(
            !instance.join(folder).exists()
                || std::fs::read_dir(instance.join(folder))
                    .unwrap()
                    .next()
                    .is_none()
        );
        let response = call(json!({"action":"confirm","token":p["token"]})).unwrap();
        let installed = if kind == "mod" {
            response
        } else {
            assert_eq!(response, true);
            call(json!({"action":"list"})).unwrap()
        };
        let item = &installed["items"][0];
        assert_eq!(item["project"], project, "{item}");
        if kind == "mod" {
            assert_eq!(item["source"], "GitHub");
        } else {
            assert_eq!(item["github"], true);
        }
        assert!(instance
            .join(folder)
            .join(item["file"].as_str().unwrap())
            .is_file());
        assert!(call(json!({"action":"confirm","token":p["token"]})).is_err());
        eprintln!("Verified {kind} {project} {version}");
    }
}
