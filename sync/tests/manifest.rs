use bh_sync::{
    parse, valid_path, validate, validate_source, Forbidden, Manifest, Source, MAX_BYTES, MAX_FILES,
};
use serde_json::json;

fn host() -> Manifest {
    parse(include_bytes!("vectors/host.json")).unwrap()
}

#[test]
fn round_trip_and_ignore_unknown_fields_and_utf8_bom() {
    let m = host();
    let mut value = serde_json::to_value(&m).unwrap();
    value["configs"] = json!([{"path":"../private"}]);
    value["unusedExtension"] = json!("future");
    value["files"][0]["futureField"] = json!(true);
    value["forbidden"][1]["sha512"] = json!("F".repeat(128));
    let bytes = serde_json::to_vec(&value).unwrap();
    let mut input = b"\xef\xbb\xbf".to_vec();
    input.extend_from_slice(&bytes);
    assert_eq!(parse(&input).unwrap(), m);
    assert_eq!(parse(&serde_json::to_vec(&m).unwrap()).unwrap(), m);
}

#[test]
fn exact_format_unknown_version_invalid_policy_and_duplicate_field() {
    let mut value = serde_json::to_value(host()).unwrap();
    for (field, invalid) in [
        ("format", json!("other.sync")),
        ("formatVersion", json!(2)),
        ("formatVersion", json!("1")),
        ("policy", json!({"extraMods":"strcit"})),
        ("files", json!(null)),
    ] {
        let saved = std::mem::replace(&mut value[field], invalid);
        assert!(parse(&serde_json::to_vec(&value).unwrap()).is_err());
        value[field] = saved;
    }
    let text = serde_json::to_string(&host()).unwrap().replacen(
        "\"formatVersion\":1",
        "\"formatVersion\":1,\"formatVersion\":1",
        1,
    );
    assert!(parse(text.as_bytes()).is_err());
}

#[test]
fn limit_raw_bytes_and_number_of_files() {
    let mut m = host();
    let mut bytes = serde_json::to_vec(&m).unwrap();
    bytes.resize(MAX_BYTES, b' ');
    assert!(parse(&bytes).is_ok());
    bytes.push(b' ');
    assert!(parse(&bytes).is_err());
    let template = m.files.remove(0);
    m.files.clear();
    for n in 0..MAX_FILES {
        let mut file = template.clone();
        file.path = format!("mods/{n}.jar");
        file.mod_id = format!("mod{n}");
        file.hashes.sha512 = format!("{n:0128x}");
        m.files.push(file);
    }
    validate(&m).unwrap();
    m.files.push(template);
    assert!(validate(&m).unwrap_err().contains("2000"));
}

#[test]
fn only_safe_relative_enabled_mod_paths() {
    for name in [
        "mods/ужасный мод 🐱.jar",
        "mods/dir/sub/a.ZIP",
        "mods/1.12.2/Файл.JAR",
    ] {
        assert!(valid_path(name), "{name}");
    }
    for name in [
        "",
        "mod.jar",
        "shaderpacks/mod.zip",
        "mods/",
        "mods.exe/a.jar",
        "/mods/x.jar",
        "mods/.jar",
        "mods/ .zip",
        "mods/./x.jar",
        "mods/../x.jar",
        "mods//x.jar",
        "mods/dir./x.jar",
        "mods/dir /x.jar",
        "mods/dir\\x.jar",
        "mods/x.jar.disabled",
        "mods/a.jar.exe",
        "mods/x:stream.jar",
        "mods/PRN.zip",
        "mods/COM¹.jar",
        "mods/LPT0.jar",
        "mods/NUL /.jar",
        "mods/CONOUT$/x.jar",
        "mods/clock$.a.jar",
        "mods/CLOCK$/a.jar",
        "mods/ABCDEF~1/x.jar",
        "mods/hidden\u{202e}.jar",
        "mods/\0.jar",
        "mods/x.jar ",
        "mods/x.jar.",
        "mods/x.jar\n",
        "mods/🚫.exe",
    ] {
        assert!(!valid_path(name), "{name:?}");
    }
}

#[test]
fn no_duplicate_hash_id_path_or_ambiguous_directory() {
    let mut m = host();
    let good = m.files[1].clone();
    m.files[1].mod_id = m.files[0].mod_id.to_ascii_uppercase();
    assert!(validate(&m).is_err());
    m.files[1] = good.clone();
    m.files[1].hashes = m.files[0].hashes.clone();
    assert!(validate(&m).is_err());
    m.files[1] = good;
    for (a, b) in [
        ("mods/a.jar", "mods/A.JAR"),
        ("mods/mod/A.jar", "mods/MOD/B.jar"),
        ("mods/b.zip", "mods/b.zip/name.jar"),
        ("mods/e\u{301}.zip", "mods/é.zip"),
    ] {
        m.files[0].path = a.into();
        m.files[1].path = b.into();
        assert!(validate(&m).is_err(), "{a}, {b}");
    }
}

#[test]
fn incomplete_hash_malformed_metadata_and_contradiction() {
    let m = host();
    let mut value = serde_json::to_value(&m).unwrap();
    for (key, bad) in [
        ("modId", json!("../x")),
        ("version", json!("x\u{202e}")),
        ("version", json!("C:\\personal\\x")),
        ("size", json!(0)),
        ("size", json!(256 * 1024 * 1024 + 1)),
        ("hashes", json!({"sha512":"a".repeat(127)})),
        ("hashes", json!({"sha512":"x".repeat(128)})),
        ("hashes", json!({"sha512":"a".repeat(128),"sha1":"?"})),
        ("side", json!("other")),
        ("role", json!("mandatroy")),
    ] {
        let saved = std::mem::replace(&mut value["files"][0][key], bad);
        assert!(
            parse(&serde_json::to_vec(&value).unwrap()).is_err(),
            "{key}"
        );
        value["files"][0][key] = saved;
    }
    for rule in [
        Forbidden {
            mod_id: "testbase".into(),
            ..Default::default()
        },
        Forbidden {
            sha512: "1".repeat(128),
            ..Default::default()
        },
        Forbidden {
            mod_id: "testother".into(),
            sha512: "4".repeat(128),
        },
        Forbidden::default(),
    ] {
        let mut bad = m.clone();
        bad.forbidden.push(rule);
        assert!(validate(&bad).is_err());
    }
}

fn src(kind: &str, url: &str) -> Source {
    Source {
        kind: kind.into(),
        version_id: String::new(),
        url: url.into(),
    }
}

#[test]
fn validate_only_canonical_release_and_modrinth_sources() {
    let mut good = src(
        "modrinth",
        "https://cdn.modrinth.com/data/p/versions/v/mod%20abc%2B1.1.jar",
    );
    good.version_id = "v".into();
    validate_source(&good).unwrap();
    good.version_id = "q".into();
    assert!(validate_source(&good).is_err());
    validate_source(&src(
        "github",
        "https://github.com/user/repo/releases/download/v1.0.0/mod-1.0.jar",
    ))
    .unwrap();
    for url in [
        "http://cdn.modrinth.com/data/p/versions/v/mod.jar",
        "https://cdn.modrinth.com.evil.example/data/p/versions/v/mod.jar",
        "https://cdn.modrinth.com:8080/data/p/versions/v/mod.jar",
        "https://@cdn.modrinth.com/data/p/versions/v/mod.jar",
        "https://user:secret@cdn.modrinth.com/data/p/versions/v/mod.jar",
        "https://cdn.modrinth.com/data/p/versions/v/a.jar#x",
        "https://cdn.modrinth.com/data/p/versions/v/a.jar?t=token",
        "https://cdn.modrinth.com/data/p/versions/v/a%2fb.jar",
        "https://cdn.modrinth.com/data/p/versions/v/a%5cb.jar",
        "https://cdn.modrinth.com/data/p/versions/v/a%00b.jar",
        "https://cdn.modrinth.com/data/p/versions/v/a%252fb.jar",
        "https://cdn.modrinth.com/data/p/versions/v/a\\b.jar",
        "https://cdn.modrinth.com/data/p/versions/v/a.jar.exe",
        "https://cdn.modrinth.com/../data/p/versions/v/a.jar",
        "https://cdn.modrinth.com/%2e%2e/data/p/versions/v/a.jar",
        " https://cdn.modrinth.com/data/p/versions/v/a.jar",
        "https://cdn.modrinth.com/data/p/versions/v/a.jar\n",
        "https://github.com/user/repo/releases/download/v1.0.0/mod-1.0.jar",
    ] {
        assert!(validate_source(&src("modrinth", url)).is_err(), "{url:?}");
    }
    for url in [
        "https://github.com/user/repo/raw/main/file.jar",
        "https://github.com/user/repo/releases/download/%2e%2e/file.jar",
        "https://github.com/user/repo/releases/download/v/file.jar?key=abc",
        "https://github.com/user/repo/releases/download/v/file.jar#x",
        "https://githubusercontent.com/user/repo/releases/download/v/file.jar",
        "https://github.com/user/repo/releases/latest/download/file.jar",
        "https://cdn.modrinth.com/data/p/versions/v/a.jar",
    ] {
        assert!(validate_source(&src("github", url)).is_err(), "{url:?}");
    }
}
