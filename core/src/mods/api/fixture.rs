//! Test-only scoped transport. Metadata comes from the same SQLite cache as
//! production. Missing network responses fail locally; no external requests.
use super::*;
use std::cell::RefCell;
use std::io::Cursor;
thread_local! {
    static CDN:RefCell<Option<HashMap<String,Vec<u8>>>>=const {RefCell::new(None)};
}
pub(crate) struct Guard;
impl Drop for Guard {
    fn drop(&mut self) {
        CDN.with(|map| map.borrow_mut().take());
    }
}
pub(crate) fn offline() -> Guard {
    CDN.with(|map| assert!(map.borrow_mut().replace(HashMap::new()).is_none()));
    Guard
}
pub(in crate::mods) fn active() -> bool {
    CDN.with(|map| map.borrow().is_some())
}
pub(super) fn bytes(url: &Url) -> Result<Vec<u8>> {
    CDN.with(|map| map.borrow().as_ref()?.get(url.as_str()).cloned())
        .ok_or_else(|| format!("unexpected URL {url}"))
}
pub(crate) fn seed(data: &Path, p: &str, loader: &str, req: &[&str]) -> Vec<u8> {
    seed_game(data, p, loader, req, "1.21.1")
}
pub(crate) fn seed_game(data: &Path, p: &str, loader: &str, req: &[&str], game: &str) -> Vec<u8> {
    use crate::mods::starter::*;
    let fallback = p.to_lowercase();
    let id = match p {
        SODIUM => "sodium",
        EMBEDDIUM => "embeddium",
        IRIS => "iris",
        OCULUS => "oculus",
        LITHIUM => "lithium",
        RUBIDIUM => "rubidium",
        FABRIC_API => "fabric-api",
        FERRITECORE => "ferritecore",
        MOD_MENU => "modmenu",
        MODERNFIX => "modernfix",
        _ => &fallback,
    };
    let mut out = zip::ZipWriter::new(Cursor::new(vec![]));
    let entries = match loader {
        "iris" => vec![("shaders/final.fsh", format!("// {p}\nvoid main(){{}}"))],
        "fabric" => vec![(
            "fabric.mod.json",
            json!({"schemaVersion":1,"id":id,"version":"1.0","depends":{}}).to_string(),
        )],
        "forge" | "neoforge" => vec![(
            if loader == "forge" {
                "META-INF/mods.toml"
            } else {
                "META-INF/neoforge.mods.toml"
            },
            format!("[[mods]]\nmodId=\"{id}\"\nversion=\"1.0\"\n"),
        )],
        "minecraft" => vec![
            (
                "pack.mcmeta",
                json!({"pack":{"description":p,"pack_format":34}}).to_string(),
            ),
            ("assets/test/lang/en_us.json", "{}".to_owned()),
        ],
        _ => vec![
            (
                "pack.mcmeta",
                json!({"pack":{"description":p,"pack_format":48}}).to_string(),
            ),
            ("data/sea/functions/main.mcfunction", p.to_string()),
        ],
    };
    for (file, contents) in entries {
        out.start_file(file, zip::write::SimpleFileOptions::default())
            .unwrap();
        out.write_all(contents.as_bytes()).unwrap();
    }
    let bytes = out.finish().unwrap().into_inner();
    let hash = hex::encode(Sha512::digest(&bytes));
    let size = bytes.len() as u64;
    let cache = Cache::open(data).unwrap();
    let dependencies = req
        .iter()
        .map(|name| Dependency {
            dependency_type: "required".into(),
            project_id: Some(name.to_string()),
            version_id: None,
        })
        .collect::<Vec<_>>();
    let ext = if matches!(loader, "fabric" | "forge" | "neoforge") {
        "jar"
    } else {
        "zip"
    };
    let kind = match loader {
        "minecraft" => "resourcepack",
        "iris" => "shader",
        _ => "mod",
    };
    let v = Version {
        id: format!("{p}1"),
        project_id: p.to_owned(),
        name: p.to_owned(),
        version_number: "1.0".into(),
        version_type: "release".into(),
        date_published: "2025-11-15T16:30:00Z".into(),
        game_versions: vec![game.into()],
        loaders: vec![loader.into()],
        dependencies,
        files: vec![ModFile {
            filename: format!("{p}.{ext}"),
            url: format!("https://cdn.modrinth.com/data/{p}/versions/{p}1/{p}.{ext}"),
            sha512: hash.clone(),
            primary: true,
            size,
        }],
        ..Default::default()
    };
    CDN.with(|map| {
        map.borrow_mut()
            .as_mut()
            .unwrap()
            .insert(v.files[0].url.clone(), bytes.clone())
    });
    cache.store(&hash, &Some(&v));
    cache.store(endpoint(&format!("version/{p}1")).as_str(), &v);
    cache.store(
        endpoint(&format!("project/{p}")).as_str(),
        &Project {
            id: p.to_owned(),
            title: p.to_owned(),
            description: p.to_owned(),
            server_side: String::new(),
            client_side: if loader == "datapack" {
                "unsupported".into()
            } else {
                "required".into()
            },
            project_type: kind.into(),
        },
    );
    let mut vurl = endpoint(&format!("project/{p}/version"));
    vurl.query_pairs_mut()
        .append_pair("game_versions", &json!([game]).to_string())
        .append_pair("loaders", r#"["datapack"]"#);
    let mods = versions_url(p, game, &["fabric"]).unwrap();
    if loader != "datapack" {
        cache.store(vurl.as_str(), &Vec::<Version>::new());
    }
    if loader != "fabric" {
        cache.store(mods.as_str(), &Vec::<Version>::new());
    }
    let mut url = endpoint(&format!("project/{p}/version"));
    url.query_pairs_mut()
        .append_pair("game_versions", &json!([game]).to_string())
        .append_pair("limit", "64")
        .append_pair("offset", "0");
    let target = match loader {
        "minecraft" | "iris" => url,
        "forge" | "neoforge" => versions_url(p, game, &[loader]).unwrap(),
        "datapack" => vurl,
        _ => mods,
    };
    cache.store(target.as_str(), &vec![v]);
    bytes
}

pub(in crate::mods) fn asset(url: &str, data: Vec<u8>) {
    CDN.with(|map| map.borrow_mut().as_mut().unwrap().insert(url.into(), data));
}

// The first required parent accepts the latest Shared version. The other
// pins Shared1. Shared2 has no transport fixture: even an unnecessary
// speculative download must fail this test.
#[test]
fn descriptor_roots_resolve_shared_transitive_pin_before_any_download() {
    use crate::mods::{starter::{LITHIUM, SODIUM}, tests, Op};
    let _offline = offline();
    tests::fixture("fabric", "1.21.1", |work, tmp| {
        seed(work.data, LITHIUM, "fabric", &["Shared"]);
        seed(work.data, SODIUM, "fabric", &["Shared"]);
        let shared = seed(work.data, "Shared", "fabric", &[]);
        let cache = Cache::open(work.data).unwrap();
        let url = versions_url(SODIUM, "1.21.1", &["fabric"]).unwrap();
        let (mut rows, _) = cache.read::<Vec<Version>>(url.as_str(), META_TTL).unwrap();
        rows[0].dependencies[0].version_id = Some("Shared1".into());
        cache.store(url.as_str(), &rows);
        let url = versions_url("Shared", "1.21.1", &["fabric"]).unwrap();
        let (mut rows, _) = cache.read::<Vec<Version>>(url.as_str(), META_TTL).unwrap();
        let mut other = rows[0].clone();
        other.id = "Shared2".into();
        other.version_number = "2.0".into();
        other.date_published = "2026-02-15T16:30:00Z".into();
        other.files[0].url = "https://cdn.modrinth.com/data/Shared/versions/Shared2/Shared.jar".into();
        other.files[0].sha512 = "d".repeat(128);
        rows.push(other);
        cache.store(url.as_str(), &rows);

        let local = tmp.join("local.jar");
        tests::jar(&local, "my_local", json!({"lithium":"*", "sodium":"*"}));
        let mut pending = None;
        let v = work.execute(Op::Local { path: Some(local) }, &mut pending).unwrap();
        assert_eq!(v["changes"].as_array().unwrap().len(), 4, "{v}");
        assert_eq!(v["blocked"], false, "{v}");
        work.execute(Op::Confirm { token: v["token"].as_str().unwrap().into() }, &mut pending).unwrap();
        assert_eq!(std::fs::read(work.root.join("mods/Shared.jar")).unwrap(), shared);
        assert_eq!(work.execute(Op::Check {}, &mut pending).unwrap(), json!([]));
    });
}
