use super::*;

const NEO: &str = "META-INF/neoforge.mods.toml";
const FORGE: &str = "META-INF/mods.toml";

#[test]
fn optional_fml_dependency_is_checked_only_when_installed_on_the_client() {
    for (loader, descriptor, declaration) in [
        ("neoforge", NEO, "type='optional'"),
        ("forge", FORGE, "mandatory=false"),
    ] {
        fixture(loader, "1.21.10", |work, mods| {
            let addon = format!(
                "[[mods]]\nmodId='addon'\nversion='1'\n\
                 [[dependencies.addon]]\nmodId='lib'\n{declaration}\nversionRange='[2,3)'\n\
                 [[dependencies.addon]]\nmodId='lib'\n{declaration}\nversionRange='[4,)'\nside='SERVER'"
            );
            archive(&mods.join("addon.jar"), &[(descriptor, &addon)]);
            assert!(report(work).unwrap().findings.is_empty());
            let path = mods.join("lib.jar");
            for (version, ok) in [("1.9", false), ("2.0", true), ("3", false)] {
                let lib = format!("[[mods]]\nmodId='lib'\nversion='{version}'");
                archive(&path, &[(descriptor, &lib)]);
                let findings = report(work).unwrap().findings;
                if ok {
                    assert!(findings.is_empty());
                } else {
                    assert_eq!(findings.len(), 1);
                    assert_eq!(findings[0].id, "dependency_version");
                    assert_eq!(findings[0].files, ["addon.jar", "lib.jar"]);
                    assert_eq!(findings[0].severity, Severity::Error);
                    assert_eq!(findings[0].actions, ["mods"]);
                }
            }
            fs::rename(path, mods.join("lib.jar.disabled")).unwrap();
            assert!(report(work).unwrap().findings.is_empty());
        });
    }
    fixture("fabric", "1.21.10", |work, mods| {
        fabric(
            &mods.join("addon.jar"),
            json!({"id":"addon","version":"1","recommends":{"lib":">=2"}}),
        );
        fabric(&mods.join("lib.jar"), json!({"id":"lib","version":"1"}));
        assert!(report(work).unwrap().findings.is_empty());
    });
}

#[test]
fn java_features_use_only_matching_receipt_and_preserve_patch_uncertainty() {
    for (loader, descriptor) in [("neoforge", NEO), ("forge", FORGE)] {
        fixture(loader, "1.21.10", |work, mods| {
            let check = |range: &str| {
                let body = format!(
                    "[[mods]]\nmodId='addon'\nversion='1'\n[features.addon]\njavaVersion='{range}'"
                );
                archive(&mods.join("addon.jar"), &[(descriptor, &body)]);
                report(work).unwrap().findings
            };
            assert!(check("[25,)").is_empty());
            fs::write(
                work.root.join("bh-install.json"),
                json!({"id":work.p.id,"game":work.p.version,"loader":loader,"pin":"21.10.64",
                       "target":"game","java":"runtime/21/bin/java.exe","javaMajor":21,"complete":true})
                    .to_string(),
            ).unwrap();
            assert!(check("[21,22)").is_empty());
            assert!(check("(,)").is_empty());
            for range in ["[22,)", "(,21)", "[17.0.1,17.0.3)"] {
                let findings = check(range);
                assert_eq!(findings.len(), 1);
                assert_eq!(findings[0].id, "java_version");
                assert_eq!(findings[0].params["actual"], "21");
            }
            for range in ["[21.0.1,21.0.5)", "[21.0.4,)"] {
                let findings = check(range);
                assert_eq!(findings.len(), 1);
                assert_eq!(findings[0].severity, Severity::Unknown);
            }
        });
    }
}

#[test]
fn neoforge_does_not_guess_a_modern_loader_from_a_forge_descriptor() {
    let body = "[[mods]]\nmodId='example'\nversion='1'";
    for game in ["1.20.4", "1.20.6", "1.21.10"] {
        fixture("neoforge", game, |work, mods| {
            let path = mods.join("mod.jar");
            archive(&path, &[(FORGE, body)]);
            let findings = report(work).unwrap().findings;
            if game == "1.20.4" {
                assert!(findings.is_empty());
            } else {
                assert_eq!(findings.len(), 1);
                assert_eq!(findings[0].id, "wrong_loader");
            }
            archive(&path, &[(FORGE, body), (NEO, body)]);
            assert!(report(work).unwrap().findings.is_empty());
        })
    }
}

fn bundled_fabric(path: &Path, root: Value, key: &str, body: &str) {
    let mut inner = zip::ZipWriter::new(std::io::Cursor::new(Vec::new()));
    inner
        .start_file(key, zip::write::SimpleFileOptions::default())
        .unwrap();
    inner.write_all(body.as_bytes()).unwrap();
    let mut outer = zip::ZipWriter::new(fs::File::create(path).unwrap());
    let mut spec = root;
    spec["jars"] = json!([{"file":"library.jar"}]);
    outer
        .start_file("fabric.mod.json", zip::write::SimpleFileOptions::default())
        .unwrap();
    outer.write_all(spec.to_string().as_bytes()).unwrap();
    outer
        .start_file("library.jar", zip::write::SimpleFileOptions::default())
        .unwrap();
    outer
        .write_all(&inner.finish().unwrap().into_inner())
        .unwrap();
    outer.finish().unwrap();
}

#[test]
fn server_only_or_foreign_nested_jar_does_not_provide_a_client_library() {
    fixture("fabric", "1.21.10", |work, mods| {
        for (key, body) in [
            (
                "fabric.mod.json",
                r#"{"id":"lib","version":"1","environment":"server"}"#,
            ),
            (FORGE, "[[mods]]\nmodId='lib'\nversion='1'"),
        ] {
            bundled_fabric(
                &mods.join("outer.jar"),
                json!({"id":"outer","version":"1","depends":{"lib":"*"}}),
                key,
                body,
            );
            let findings = report(work).unwrap().findings;
            assert_eq!(findings.len(), 1);
            assert_eq!(findings[0].id, "missing_dependency");
            assert_eq!(findings[0].params["dependency"], "lib");
        }
    });
}

#[test]
fn follow_required_nested_edges_once_and_prefer_installed_fabric_root() {
    fixture("fabric", "1.21.10", |work, mods| {
        let outer = mods.join("outer.jar");
        let make = |dep: &str| {
            bundled_fabric(
                &outer,
                json!({"id":"outer","version":"1",(dep):{"lib":">=2"}}),
                "fabric.mod.json",
                r#"{"id":"lib","version":"2","depends":{"outer":"1","lib":"2","child":"*"}} "#,
            );
            report(work).unwrap().findings
        };
        assert!(make("suggests").is_empty());
        let missing = make("depends");
        assert_eq!(missing.len(), 1);
        assert_eq!(missing[0].id, "missing_dependency");
        assert_eq!(missing[0].params["dependency"], "child");
        assert_eq!(missing[0].files, ["outer.jar"]);
        fabric(&mods.join("child.jar"), json!({"id":"child","version":"1"}));
        assert!(report(work).unwrap().findings.is_empty());
        fabric(&mods.join("lib.jar"), json!({"id":"lib","version":"1"}));
        let wrong = report(work).unwrap().findings;
        assert_eq!(wrong.len(), 1);
        assert_eq!(wrong[0].id, "dependency_version");
        assert_eq!(wrong[0].files, ["outer.jar", "lib.jar"]);
    });
}

#[test]
fn a_component_does_not_provide_the_entire_library_distribution() {
    assert_eq!(library("fabric-vehicle"), None);
    for id in [
        "fabric-rendering-v1",
        "fabric-api-base",
        "cardinal-components-base",
    ] {
        assert!(library(id).is_some());
        assert_eq!(provided_project(id), None);
    }
    for id in [
        "fabric",
        "fabric-api",
        "sodium",
        "iris",
        "lithium",
        "embeddium",
        "oculus",
        "rubidium",
        "balm",
    ] {
        assert!(provided_project(id).is_some());
        assert_eq!(provided_project(id), library(id));
    }
}
