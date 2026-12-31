use super::*;
use std::io::Write;
use zip::{write::SimpleFileOptions, ZipWriter};

fn bundle(files: &[(&str, &[u8])]) -> Vec<u8> {
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    for &(name, content) in files {
        if name.ends_with('/') && content.is_empty() {
            zip.add_directory(name, SimpleFileOptions::default())
                .unwrap();
            continue;
        }
        zip.start_file(name, SimpleFileOptions::default()).unwrap();
        zip.write_all(content).unwrap();
    }
    zip.finish().unwrap().into_inner()
}

fn scan(bytes: &[u8], loader: &str) -> Result<Vec<Meta>> {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("Мой мод.jar.disabled");
    std::fs::write(&path, bytes).unwrap();
    inspect(&path, loader)
}

const BASE: &[u8] = br#"{"schemaVersion":1,"id":"simple","version":"2.2.0"}"#;

#[test]
fn reads_fabric_with_aliases_and_side() {
    let data = br#"{
        "id":"graphics","version":"0.5.13+mc1.20.1","environment":"client","provides":["renderer"],
        "depends":{"minecraft":["1.20.1","1.20.2"],"java":">=17"},
        "recommends":{"menu":"*"},"breaks":{"other":"<1.6.1"}
    }"#;
    let mods = scan(&bundle(&[(FABRIC, data)]), "forge").unwrap();
    assert_eq!(mods.len(), 2);
    let primary = &mods[0];
    assert_eq!(primary.loader, "fabric");
    assert_eq!(primary.side, "client");
    assert_eq!(primary.name, "graphics");
    assert!(!primary.embedded);
    assert_eq!(mods[1].id, "renderer");
    assert!(mods[1].embedded);
    assert_eq!(mods[1].version, primary.version);
    let deps = &primary.deps;
    assert!(deps.iter().any(|d| d.id == "menu" && d.kind == "optional"));
    assert!(deps
        .iter()
        .any(|d| d.id == "other" && d.kind == "incompatible"));
    let mc = deps.iter().find(|d| d.id == "minecraft").unwrap();
    assert_eq!(matches("1.20.1", &mc.range), Some(true));
    assert_eq!(matches("1.21", &mc.range), Some(false));
}

#[test]
fn prefers_native_quilt_and_preserves_groups() {
    let quilt=br#"{
       "quilt_loader":{"id":"q","version":"1.0","metadata":{"name":"Quilt test"},
       "depends":["org.mod:base",{"id":"minecraft","versions":{"all":[">=1.20-","<1.20.2-"]}},
           {"id":"choice","optional":true}, ["variant1","variant2"],{"id":"conditional","unless":"base"}],
       "provides":[{"id":"org.mod:alias","version":"0.13"}],
       "breaks":[{"id":"broken","versions":{"any":["<1","2.x"]}}],
       "jars":["nested.jar"]},"minecraft":{"environment":"client"}
    }"#;
    let child = bundle(&[(FABRIC, BASE)]);
    let zip = bundle(&[(FABRIC, BASE), (QUILT, quilt), ("nested.jar", &child)]);
    let mods = scan(&zip, "quilt").unwrap();
    assert_eq!(mods.len(), 3);
    assert_eq!(mods[0].name, "Quilt test");
    assert_eq!(mods[0].side, "client");
    let deps = &mods[0].deps;
    assert_eq!(deps.len(), 4);
    assert_eq!(deps[0].id, "base");
    assert_eq!(matches("1.20.1", &deps[1].range), Some(true));
    assert_eq!(matches("1.20.2-rc.1", &deps[1].range), Some(false));
    assert_eq!(deps[2].kind, "optional");
    assert_eq!(matches("2.7", &deps[3].range), Some(true));
    assert_eq!(mods[1].id, "alias");
    assert_eq!(mods[1].version, "0.13");
    assert!(mods[2].embedded);
    assert_eq!(mods[2].loader, "fabric");
    assert_eq!(scan(&zip, "fabric").unwrap()[0].id, "simple");
}

#[test]
fn forge_placeholder_multiple_mods_and_client_dependencies() {
    let fml = br#"
        modLoader="javafml"
        [[mods]]
        modId="demo"
        version="${file.jarVersion}"
        displayName="Demo Mod"
        [[mods]]
        modId="demo_alt"
        version="2.0"
        [[dependencies.demo]]
        modId="forge"
        mandatory=true
        versionRange="[47.1.1,)"
        [[dependencies.demo]]
        modId="server_rules"
        mandatory=true
        side="SERVER"
        [[dependencies.demo]]
        modId="ui"
        mandatory=false
        side="CLIENT"
    "#;
    let bytes = bundle(&[
        (FORGE, fml),
        (
            MANIFEST,
            b"Manifest-Version: 1.0\r\nImplementation-Version: 1.2.3.4\r\n\r\n",
        ),
    ]);
    let mods = scan(&bytes, "neoforge").unwrap();
    assert_eq!(mods.len(), 2);
    assert_eq!(mods[0].loader, "forge");
    assert_eq!(mods[0].version, "1.2.3.4");
    assert_eq!(mods[0].deps.len(), 2);
    assert_eq!(mods[0].deps[0].range, "[47.1.1,)");
    assert_eq!(mods[0].deps[1].kind, "optional");
    assert_eq!(mods[1].version, "2.0");
}

#[test]
fn neoforge_jarjar_and_dependency_types() {
    let fml = br#"
        [[mods]]
        modId="one"
        version="1.2.3"
        [[dependencies.one]]
        modId="neoforge"
        type="required"
        versionRange="[21.0.100-beta,)"
        [[dependencies.one]]
        modId="foo"
        type="incompatible"
        [[dependencies.one]]
        modId="bar"
        type="optional"
    "#;
    let child = bundle(&[(NEO, b"[[mods]]\nmodId='child'\nversion='1'\n")]);
    let library = bundle(&[("Thing.class", b"data")]);
    let def = br#"{"jars":[{"path":"child.jar"},{"path":"library.jar"}]}"#;
    for key in [NEO, FORGE] {
        let zip = bundle(&[
            (key, fml),
            (JARJAR, def),
            ("child.jar", &child),
            ("library.jar", &library),
        ]);
        let mods = scan(&zip, "forge").unwrap();
        assert_eq!(mods[0].loader, "neoforge");
        assert_eq!(mods[0].deps[1].kind, "incompatible");
        assert_eq!(mods[0].deps[2].kind, "optional");
        assert_eq!(mods[1].id, "child");
        assert!(mods[1].embedded);
        assert_eq!(mods.len(), 2);
    }
}

#[test]
fn old_forge_required_mods() {
    let legacy =
        br#"{"modList":[{"modid":"old","name":"Old mod","version":"1.0","mcversion":"1.12.2",
        "requiredMods":["base@[0.1,0.2)"],"dependencies":["required-after:lib@[2,)"]}]}"#;
    let mods = scan(&bundle(&[(LEGACY, legacy)]), "forge").unwrap();
    let m = &mods[0];
    assert_eq!(m.name, "Old mod");
    assert_eq!(m.deps[0].id, "minecraft");
    assert_eq!(m.deps[1].range, "[0.1,0.2)");
    assert_eq!(m.deps[2].kind, "required");
}

#[test]
fn depth_budget_skips_third_nested_level() {
    let mut bytes = Vec::new(); // invalid if accidentally read
    for i in 0..3 {
        let info = serde_json::json!({"id":format!("child{i}"),"version":"1","jars":[{"file":"next.jar"}]});
        bytes = bundle(&[(FABRIC, info.to_string().as_bytes()), ("next.jar", &bytes)]);
    }
    let mods = scan(&bytes, "fabric").unwrap();
    assert_eq!(mods.len(), 3);
    assert!(mods[1..].iter().all(|m| m.embedded));
}

#[test]
fn rejects_bad_descriptors_archives_and_excessive_sizes() {
    for bytes in [
        bundle(&[(FABRIC, b"{}")]),
        bundle(&[(FABRIC, b"{")]),
        bundle(&[(FABRIC, br#"{"id":"bad/../../x","version":"0"}"#)]),
        bundle(&[(
            FABRIC,
            br#"{"id":"mod","version":"0","jars":[{"file":"../evil.jar"}]}"#,
        )]),
        bundle(&[(FORGE, b"[[bad")]),
        bundle(&[(FABRIC, BASE), ("Fabric.Mod.Json", BASE)]),
        bundle(&[(FABRIC, BASE), ("../path", b"")]),
        bundle(&[(FABRIC, &vec![b'a'; MIB + 1])]),
        bundle(&[("library.class", b"")]),
        b"PK".to_vec(),
    ] {
        assert!(scan(&bytes, "fabric").is_err());
    }
    let mut bytes = bundle(&[(FABRIC, BASE)]);
    let pos = bytes.len() - 22;
    bytes[pos + 8..pos + 12].fill(0xff);
    assert_eq!(scan(&bytes, "fabric").unwrap_err(), LIMIT);
}

#[test]
fn minecraft_ranges_semver_comparators_wildcards_and_prereleases() {
    for (v, r, expected) in [
        ("1.20.1", ">=1.20 <1.20.2-", true),
        ("1.20.2-pre.1", ">=1.20 <1.20.2-", false),
        ("1.20.1-rc.3", ">=1.20.1-", true),
        ("1.20.1-rc.3", ">=1.20.1", false),
        ("0.5.13+mc1.20.1", "0.5.x", true),
        ("0.6", "0.5.*", false),
        ("0.9.4", "^0.1.2", true),
        ("1.20.6", "~1.20", true),
        ("1.21", "~1.20", false),
        ("1.19", "=1.19.0", true),
        ("1.20.1", "1.18.x || >= 1.20 < 1.21", true),
        ("1.21.2", "1.18.x || >= 1.20 < 1.21", false),
        ("23w13a", "23w13a", true),
        ("?", "*", true),
    ] {
        assert_eq!(matches(v, r), Some(expected), "{v} vs {r}");
    }
}

#[test]
fn maven_ranges_boundaries_union_and_long_versions() {
    for (v, r, expected) in [
        ("47.1.0", "[47.1,)", true),
        ("47.1.0", "(47.1,)", false),
        ("1.21.1", "[1.21.1]", true),
        ("1.21.2", "[1.21.1]", false),
        ("1.20.1", "[1.20.1, 1.20.2)", true),
        ("1.20.2", "[1.20.1, 1.20.2)", false),
        ("15.8.0.10", "[15.8.0.11,)", false),
        ("15.8.0.12", "[15.8.0.11,)", true),
        ("21.1", "[21.0.110-beta,)", true),
        ("1.2", "(,1.1],[1.3,)", false),
        ("1.3", "(,1.1],[1.3,)", true),
    ] {
        assert_eq!(matches(v, r), Some(expected), "{v} vs {r}");
    }
}

#[test]
fn unknown_syntax_is_not_a_conflict() {
    for (v, r) in [
        ("1.20.1", "[1.20,2"),
        ("1.0", "[x]"),
        ("23w13a", ">=1.17"),
        ("1.2", "1..2"),
        ("1.20", "~bad"),
        ("1.20", "1.x.2"),
        ("1.2", ">1.x"),
        ("1.2", "<0 || ???"),
        ("1.2", "1.2 - 1.3"),
        ("1.0", "☃"),
        ("?", "[1,)"),
    ] {
        assert_eq!(matches(v, r), None, "{v} vs {r}");
    }
}

#[test]
fn generated_numeric_intervals_agree_for_both_loaders() {
    for lower in 0..12 {
        for upper in lower + 1..14 {
            for i in 0..16 {
                let v = format!("1.21.{i}");
                let expected = Some((lower..upper).contains(&i));
                assert_eq!(
                    matches(&v, &format!("[1.21.{lower},1.21.{upper})")),
                    expected
                );
                assert_eq!(
                    matches(&v, &format!(">=1.21.{lower} <1.21.{upper}")),
                    expected
                );
            }
        }
    }
}

#[test]
fn rejects_local_directory_disagreement_and_duplicate_mod_ids() {
    let mut bytes = bundle(&[(FABRIC, BASE)]);
    let pos = bytes
        .windows(FABRIC.len())
        .position(|s| s == FABRIC.as_bytes())
        .unwrap();
    // Local file name and central directory disagree.
    bytes[pos] = b'X';
    assert!(scan(&bytes, "fabric").is_err());
    let duplicate = b"[[mods]]\nmodId='a'\n[[mods]]\nmodId='a'\n";
    assert!(scan(&bundle(&[(FORGE, duplicate)]), "forge").is_err());
}

#[test]
fn invalid_version_does_not_turn_into_unconditional_exclusion() {
    let neo=format!("[[mods]]\nmodId='host'\n[[dependencies.host]]\nmodId='other'\ntype='incompatible'\nversionRange='{}'","1".repeat(513));
    let m = scan(&bundle(&[(NEO, neo.as_bytes())]), "neoforge").unwrap();
    assert_eq!(matches("1.0", &m[0].deps[0].range), None);
}

#[test]
fn enforces_dependency_and_child_limits() {
    let deps: serde_json::Map<String, serde_json::Value> =
        (0..1025).map(|i| (format!("mod{i}"), "*".into())).collect();
    let excess = serde_json::json!({"id":"mod","version":"1","depends":deps});
    let jars = vec![serde_json::json!({"file":"x.jar"}); 257];
    let child = serde_json::json!({"id":"mod","version":"1","jars":jars});
    for doc in [excess, child] {
        assert_eq!(
            scan(&bundle(&[(FABRIC, doc.to_string().as_bytes())]), "fabric").unwrap_err(),
            LIMIT
        );
    }
}

#[test]
fn language_provider_can_be_a_jarjar_library_without_root_mods_toml() {
    let provider = bundle(&[(
        NEO,
        b"modLoader='kotlinforforge'\n[[mods]]\nmodId='kotlinforforge'\nversion='5.13.0'\n",
    )]);
    let index = br#"{"jars":[{"path":"provider.jar"}]}"#;
    let library = bundle(&[
        (
            MANIFEST,
            b"Manifest-Version: 1.0\r\nFMLModType: LIBRARY\r\n",
        ),
        (JARJAR, index),
        ("provider.jar", &provider),
    ]);
    let m = scan(&library, "neoforge").unwrap();
    assert_eq!(m[0].id, "kotlinforforge");
    assert!(!m[0].embedded);
    assert!(m[0].deps.is_empty());
    let consumer = bundle(&[(
        NEO,
        b"modLoader='kotlinforforge'\nloaderVersion='[5,)'\n[[mods]]\nmodId='demo'\nversion='1'\n",
    )]);
    let dep = &scan(&consumer, "neoforge").unwrap()[0].deps[0];
    assert_eq!(dep.id, m[0].id);
    assert_eq!(matches(&m[0].version, &dep.range), Some(true));
    assert!(scan(
        &bundle(&[(JARJAR, index), ("provider.jar", &provider)]),
        "neoforge"
    )
    .is_err());
}

#[test]
fn legacy_display_metadata_does_not_override_modern_library_descriptor() {
    let inner = bundle(&[(NEO, b"[[mods]]\nmodId='sampleconfig'\nversion='1.0'\n")]);
    let bytes = bundle(&[
        (
            MANIFEST,
            b"Manifest-Version: 1.0\r\nFMLModType: GAMELIBRARY\r\n",
        ),
        (LEGACY, br#"[{"modid":"sampleconfig","version":"1.0"}]"#),
        (JARJAR, br#"{"jars":[{"path":"inner.jar"}]}"#),
        ("inner.jar", &inner),
    ]);
    for loader in ["forge", "neoforge"] {
        let v = scan(&bytes, loader).unwrap();
        assert_eq!(v.len(), 1);
        assert_eq!(v[0].loader, "neoforge");
        assert!(!v[0].embedded);
    }
}

#[test]
fn jar_paths_stay_case_sensitive_but_reject_ambiguous_components_and_links() {
    let bytes = bundle(&[(FABRIC, BASE), ("A.class", b"x"), ("a.class", b"y")]);
    assert_eq!(scan(&bytes, "fabric").unwrap()[0].id, "simple");
    for name in [
        "assets//x.bin",
        "assets/\nname",
        "a/../file",
        "/root",
        "dir//",
    ] {
        assert!(!valid_member(name.as_bytes()), "{name:?}");
    }
    assert!(valid_member(b"assets/images/"));
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    zip.start_file(FABRIC, SimpleFileOptions::default())
        .unwrap();
    zip.write_all(BASE).unwrap();
    zip.add_symlink("assets/image", "../outside", SimpleFileOptions::default())
        .unwrap();
    assert_eq!(
        scan(&zip.finish().unwrap().into_inner(), "fabric").unwrap_err(),
        CORRUPT
    );
}

#[test]
fn ignored_jar_members_cannot_overlap_or_claim_impossible_sizes() {
    let bytes = bundle(&[(FABRIC, BASE), ("assets/x", b"data")]);
    let central = bytes.windows(4).rposition(|w| w == b"PK\x01\x02").unwrap();
    for (field, value) in [(24, 4_000_000u32), (42, 0)] {
        let mut altered = bytes.clone();
        let start = central + field;
        altered[start..start + 4].copy_from_slice(&value.to_le_bytes());
        assert_eq!(scan(&altered, "fabric").unwrap_err(), CORRUPT);
    }
}

#[test]
fn nested_jar_is_subject_to_the_same_path_checks() {
    let descriptor = br#"{"id":"outer","version":"1","jars":[{"file":"libs/inner.jar"}]}"#;
    let inner = bundle(&[(FABRIC, BASE), ("assets//x", b"data")]);
    let outer = bundle(&[(FABRIC, descriptor), ("libs/inner.jar", &inner)]);
    assert_eq!(scan(&outer, "fabric").unwrap_err(), CORRUPT);
}

#[test]
fn multiline_description_only_preserves_client_metadata() {
    let raw = br#"{"id":"leaf","version":"1.0","description" : "First
Second \"quoted\"
Third","environment":"client","depends":{"fabricloader":">=0.12"}}"#;
    let meta = scan(&bundle(&[(FABRIC, raw)]), "fabric").unwrap();
    assert_eq!(meta[0].side, "client");
    assert_eq!(meta[0].deps[0].id, "fabricloader");
    for key in ["id", "version", "environment", "contact"] {
        let invalid = String::from_utf8(raw.to_vec())
            .unwrap()
            .replace("description", key);
        assert!(scan(&bundle(&[(FABRIC, invalid.as_bytes())]), "fabric").is_err());
    }
}

#[test]
fn empty_maven_directory_with_unset_unix_mode_is_metadata_only() {
    fn fixture(name: &str, bytes: &[u8]) -> Vec<u8> {
        let mut data = bundle(&[(name, bytes), (FABRIC, BASE)]);
        let start = data.windows(4).position(|s| s == b"PK\x01\x02").unwrap();
        data[start + 5] = 3;
        data[start + 38..start + 42].copy_from_slice(&0xffff0000u32.to_le_bytes());
        data
    }
    assert!(scan(&fixture("META-INF/maven/sample/", b""), "fabric").is_ok());
    assert!(scan(&fixture("META-INF/maven/sample/x", b"abc"), "fabric").is_err());
    assert!(scan(&fixture("META-INF/maven/../", b""), "fabric").is_err());
}
