use super::*;
use serde_json::{json, Value};
use std::fs;

fn profile(loader: &str, version: &str) -> Profile {
    Profile {
        id: "9".repeat(32),
        name: "Проверка".into(),
        version: version.into(),
        loader: loader.into(),
        loader_version: None,
        favorite: false,
    }
}

fn item<'a>(file: &'a str, id: &'a str, version: &'a str) -> Active<'a> {
    Active { file, id, version }
}

fn pair<'a>(version: &'a str) -> [Active<'a>; 2] {
    [
        item("A.jar", "indium", "1.0.35+mc1.21"),
        item("B.JAR", "sodium", version),
    ]
}

fn config() -> Value {
    json!({"schema":1,"rules":[{"left":"indium","right":"sodium",
        "loaders":["fabric"],"minecraft":"1.21.1","leftVersion":"<=1.0.35",
        "rightVersion":"<0.6","reason":"other"}]})
}

#[test]
fn indium_support_boundary_and_build_suffix() {
    let data = tempfile::tempdir().unwrap();
    {
        let loader = "fabric";
        let p = profile(loader, "1.21.1");
        let scan = |version| check(data.path(), &p, &pair(version));
        assert!(scan("0.5.13+mc1.20.1").is_empty());
        assert!(scan("0.6.0-beta.1").is_empty());
        let results = scan("0.6.0+mc1.21.1");
        let [f] = results.as_slice() else {
            panic!("{results:?}");
        };
        assert_eq!(f.id, "known_conflict");
        assert_eq!(f.severity, Severity::Warning);
        assert_eq!(f.files, ["A.jar", "B.JAR"]);
        assert_eq!(f.params["modId"], "indium");
        assert_eq!(f.params["dependency"], "sodium");
        assert_eq!(f.params["reason"], "renderer");
        assert!(f.advice.contains("отключи Indium"));
        assert_eq!(f.actions, ["mods"]);
        assert_eq!(scan("${version}")[0].severity, Severity::Unknown);
    }
    for p in [profile("neoforge", "1.21.1"), profile("fabric", "1.19.4")] {
        assert!(check(data.path(), &p, &pair("0.8.15")).is_empty());
        assert!(check(data.path(), &p, &pair("?")).is_empty());
    }
}

#[test]
fn each_example_has_a_supported_context_and_loader_boundary() {
    let data = tempfile::tempdir().unwrap();
    let examples = [
        (
            "fabric",
            "1.21.1",
            "indium",
            "1.0.35+mc1.21",
            "sodium",
            "0.8.15",
        ),
        (
            "fabric",
            "1.18.2",
            "starlight",
            "1.0.2+fabric.89b8d9f",
            "phosphor",
            "0.8.1",
        ),
        (
            "forge",
            "1.20.1",
            "embeddium",
            "0.3.31+mc1.20.1",
            "rubidium",
            "0.7.1",
        ),
        (
            "neoforge",
            "1.21.1",
            "sodium",
            "0.8.15",
            "embeddium",
            "1.0.15+mc1.21.1",
        ),
        (
            "fabric",
            "1.20.1",
            "sodium",
            "0.5.13+mc1.20.1",
            "optifabric",
            "1.14.3",
        ),
        (
            "fabric",
            "1.20.1",
            "iris",
            "1.7.6+mc1.20.1",
            "optifabric",
            "1.14.3",
        ),
    ];
    assert_eq!(rules::BUILTIN.rules.len(), examples.len());
    for (loader, mc, a, av, b, bv) in examples {
        let apps = [item("b.jar", b, bv), item("a.jar", a, av)];
        let scan = |l, v| check(data.path(), &profile(l, v), &apps);
        let findings = scan(loader, mc);
        assert_eq!(findings.len(), 1, "{a} / {b}");
        assert_eq!(findings[0].files, ["a.jar", "b.jar"]);
        assert!(scan("vanilla", mc).is_empty());
        assert!(scan(loader, "1.12.2").is_empty());
    }
}

#[test]
fn never_guess_from_filenames_disabled_mods_or_duplicate_ids() {
    let data = tempfile::tempdir().unwrap();
    let p = profile("fabric", "1.21.1");
    for b in [
        item("sodium.jar", "sodium-extra", "0.7.0"),
        item("sodium.jar.disabled", "sodium", "0.7.0"),
        item("../sodium.jar", "sodium", "0.7.0"),
        item("INDIUM.jar", "sodium", "0.7.0"),
    ] {
        assert!(check(data.path(), &p, &[item("indium.jar", "indium", "1.0"), b]).is_empty());
    }
    let [a, b] = pair("0.8.15");
    assert!(check(data.path(), &p, &[a, b, item("C.jar", "sodium", "0.5.13")]).is_empty());
}

#[test]
fn forge_replacement_uses_distinct_archives_only() {
    let data = tempfile::tempdir().unwrap();
    let p = profile("forge", "1.20.1");
    let all = [
        item("E.jar", "embeddium", "0.3.31+mc1.20.1"),
        item("E.jar", "rubidium", "0.7.1"),
        item("R.jar", "rubidium", "0.7.1"),
        item("R.jar", "sodium", "0.5.2"),
    ];
    assert!(check(data.path(), &p, &all[..2]).is_empty());
    let findings = check(data.path(), &p, &all);
    assert_eq!(findings.len(), 1);
    assert_eq!(findings[0].files, ["E.jar", "R.jar"]);
}

#[test]
fn valid_local_replacement_applies_on_next_scan_and_never_mutates_data() {
    let data = tempfile::tempdir().unwrap();
    let p = profile("fabric", "1.21.1");
    let dir = data.path().join("diagnostics");
    let path = dir.join("conflicts.json");
    let scan = |v| check(data.path(), &p, &pair(v));
    assert!(scan("0.5.13").is_empty());
    assert!(!dir.exists());
    fs::create_dir(dir).unwrap();
    let body = format!("\u{feff}{}", config());
    fs::write(&path, &body).unwrap();
    let findings = scan("0.5.13");
    assert_eq!(findings[0].params["reason"], "other");
    assert!(!findings[0].advice.contains("отключи Indium"));
    assert!(scan("0.6.0").is_empty());
    assert_eq!(fs::read_to_string(&path).unwrap(), body);
    let [_, b] = pair("0.5.13");
    assert!(check(data.path(), &p, &[item("A.jar", "indium", "1.0.36"), b]).is_empty());
    fs::remove_file(path).unwrap();
    assert_eq!(scan("0.6.0")[0].params["reason"], "renderer");
}

#[test]
fn rejects_unknown_fields_invalid_ranges_and_duplicate_pairs() {
    for (key, value) in [
        ("message", json!("run")),
        ("link", json!("https://example.invalid")),
        ("actions", json!(["delete"])),
        ("left", json!("sodium")),
        ("right", json!("../bad")),
        ("loaders", json!([])),
        ("loaders", json!(["fabric", "fabric"])),
        ("loaders", json!(["fabric", "vanilla"])),
        ("minecraft", json!(">1.20 <=1.20.0")),
        ("minecraft", json!(">=1.20 <=1.19")),
        ("leftVersion", json!("1e7")),
        ("rightVersion", json!(">=1.0 || *")),
        ("reason", json!("warn")),
        ("reason", json!({"other":null})),
    ] {
        let mut input = config();
        input["rules"][0][key] = value;
        assert!(
            rules::parse(input.to_string().as_bytes()).is_none(),
            "{input}"
        );
    }
    let mut reversed = config()["rules"][0].take();
    reversed["left"] = json!("sodium");
    reversed["right"] = json!("indium");
    let mut input = config();
    input["rules"].as_array_mut().unwrap().push(reversed);
    assert!(rules::parse(input.to_string().as_bytes()).is_none());
    let rules: Vec<_> = (0..129)
        .map(|i| {
            let mut rule = config()["rules"][0].take();
            rule["left"] = json!(format!("mod{i}"));
            rule
        })
        .collect();
    assert!(rules::parse(json!({"schema":1,"rules":rules}).to_string().as_bytes()).is_none());
}

#[test]
fn invalid_or_oversized_file_is_ignored_in_full_without_leaking_contents() {
    let data = tempfile::tempdir().unwrap();
    let dir = data.path().join("diagnostics");
    fs::create_dir(&dir).unwrap();
    let path = dir.join("conflicts.json");
    let mut bad = config();
    bad["rules"]
        .as_array_mut()
        .unwrap()
        .push(json!({"message":"SECRET"}));
    let mut oversized = config().to_string().into_bytes();
    oversized.resize(65537, b' ');
    for content in [
        bad.to_string().into_bytes(),
        oversized,
        b"{}".to_vec(),
        b"SECRET".to_vec(),
    ] {
        fs::write(&path, content).unwrap();
        let findings = check(data.path(), &profile("fabric", "1.21.1"), &pair("0.6.0"));
        assert_eq!(findings.len(), 2);
        assert_eq!(findings[0].id, "known_rules_invalid");
        assert_eq!(findings[1].id, "known_conflict");
        assert!(!format!("{findings:?}").contains("SECRET"));
    }
}

#[test]
fn links_are_never_loaded() {
    let data = tempfile::tempdir().unwrap();
    let dir = data.path().join("diagnostics");
    fs::create_dir(&dir).unwrap();
    let original = data.path().join("other.json");
    fs::write(&original, config().to_string()).unwrap();
    let path = dir.join("conflicts.json");
    fs::hard_link(&original, &path).unwrap();
    assert!(rules::load(data.path()).is_err());
    #[cfg(unix)]
    {
        fs::remove_file(&path).unwrap();
        std::os::unix::fs::symlink(original, path).unwrap();
        assert!(rules::load(data.path()).is_err());
    }
}
