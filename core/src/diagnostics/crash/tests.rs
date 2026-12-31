use super::*;

macro_rules! fixture {
    ($name:literal) => {
        include_str!(concat!("../../../tests/fixtures/crashes/", $name, ".txt"))
    };
}

fn evidence(source: Source, text: &str) -> Evidence {
    Evidence {
        source,
        text: text.into(),
    }
}

fn one(line: &str, exit: Option<i32>) -> Vec<Finding> {
    analyze(&[evidence(Source::Latest, line)], exit, &[])
}

#[test]
fn embedded_rules_are_well_formed_and_have_examples() {
    let rules = &book().rules;
    let mut ids = HashSet::new();
    let mut codes = HashSet::new();
    for rule in rules {
        assert!(ids.insert(rule.id.as_str()), "duplicate {}", rule.id);
        assert!(matches!(
            rule.confidence.as_str(),
            "high" | "medium" | "low"
        ));
        assert!(!rule.title.is_empty() && !rule.message.is_empty() && !rule.advice.is_empty());
        assert!(!rule.actions.is_empty());
        assert!(rule.actions.iter().all(|a| matches!(
            a.as_str(),
            "mods" | "repair" | "verify" | "logs" | "settings" | "folder" | "graphics" | "worlds"
        )));
        assert!(!rule.any.is_empty() && rule.all.iter().all(|g| !g.is_empty()));
        for code in &rule.codes {
            assert_eq!(code.len(), 8);
            assert!(u32::from_str_radix(code, 16).is_ok() && codes.insert(code));
        }
    }
    assert!(book()
        .keys
        .iter()
        .all(|s| !s.trim().is_empty() && s == &s.to_lowercase()));

    for (expected, input) in [
        ("memory", fixture!("heap")),
        (
            "native-memory",
            "java.lang.OutOfMemoryError: unable to create new native thread",
        ),
        ("stack", "java.lang.StackOverflowError"),
        ("java", fixture!("java")),
        ("java-args", "Unrecognized VM option 'Example'"),
        ("disk", "java.io.IOException: Недостаточно места на диске"),
        ("world-lock", "session.lock: The file is already locked"),
        ("file-access", "java.nio.file.AccessDeniedException"),
        ("file", fixture!("zip")),
        (
            "duplicate",
            "net.minecraftforge.fml.loading.EarlyLoadingException: Duplicate mods found",
        ),
        ("dependencies", fixture!("forge-missing")),
        ("mod-init", fixture!("entrypoint")),
        ("incompatible", fixture!("fabric-conflict")),
        ("graphics", fixture!("graphics")),
        ("shader", "Shader compilation failed"),
        ("mixin", fixture!("mixin")),
        ("classpath", "Caused by: java.lang.ClassNotFoundException"),
        ("native-library", "java.lang.UnsatisfiedLinkError"),
        ("world-data", "Failed to load world data"),
        ("jvm-fatal", fixture!("hs_error")),
        ("network-reset", fixture!("reset")),
        ("network", "java.net.UnknownHostException: example.invalid"),
    ] {
        let found = one(input, Some(1));
        assert_eq!(found.len(), 1, "{expected} got {found:?}");
        assert_eq!(found[0].id, expected);
        assert!(ids.remove(expected));
    }
    assert!(ids.is_empty(), "add a fixture for {ids:?}");
}

#[test]
fn legacy_graphics_and_java_exceptions_keep_only_fixed_diagnostic_strings() {
    let graphics = one(
        "Caused by: org.lwjgl.LWJGLException: Could not open X display connection",
        Some(1),
    );
    assert_eq!(graphics[0].id, "graphics");
    let output = analyze(&[
        evidence(Source::Latest, "[Client thread/INFO]: Reloading ResourceManager: Default"),
        evidence(Source::Launcher, "Exception in thread \"main\" java.lang.RuntimeException: Secret\nCaused by: java.lang.NullPointerException: C:/Users/Secret\nat Secret.foo(Secret.java:1)"),
    ], Some(1), &[]);
    assert_eq!(output[0].id, "process-exit");
    assert_eq!(output[0].params["source"], "launcher");
    assert!(output[0].message.contains("NullPointerException"));
    assert!(!serde_json::to_string(&output).unwrap().contains("Secret"));
    assert!(!one("Caused by: Secret.Exception: nobody", Some(1))[0]
        .message
        .contains("Secret"));
}

#[test]
fn ordinary_output_is_not_a_crash() {
    let noise = format!(
        "{}\n[main/WARN]: java.lang.OutOfMemoryError\n\
         [DEBUG] Failed to create window\n\
         [INFO] crash report saved to ...\n\
         [CHAT] Exception in thread \"main\" java.lang.StackOverflowError\n\
         JVM Flags: -XX:+HeapDumpOnOutOfMemoryError\n\
         [main/ERROR] java.net.ConnectException: Connection refused",
        fixture!("noise")
    );
    for code in [None, Some(0)] {
        assert!(one(&noise, code).is_empty());
        assert!(one(fixture!("reset"), code).is_empty());
        assert!(analyze(&[], code, &[]).is_empty());
    }
    assert!(one("java.lang.OutOfMemoryError", Some(0)).is_empty());
    assert_eq!(one("java.lang.OutOfMemoryError", None)[0].id, "memory");
    let unknown = one(fixture!("noise"), Some(1));
    assert_eq!(unknown[0].id, "process-exit");
    assert_eq!(unknown[0].severity, Severity::Unknown);
}

#[test]
fn trace_of_handled_warning_is_ignored_and_manual_checks_respect_shutdown() {
    let trace = "[Worker/WARN] Optional texture pack ignored\njava.util.zip.ZipException: invalid LOC header\n\tat test.example(Foo.java:42)";
    assert!(one(trace, None).is_empty());
    assert_eq!(one(trace, Some(1))[0].id, "process-exit");
    let fatal_after = format!("{trace}\n{}", fixture!("java"));
    let diagnosed = one(&fatal_after, None);
    assert_eq!(diagnosed.len(), 1);
    assert_eq!(diagnosed[0].id, "java");
    let clean_close = "java.util.zip.ZipException\n[main/INFO]: Stopping!";
    assert!(one(clean_close, None).is_empty());
    assert_eq!(one(clean_close, Some(1))[0].id, "file");
    let crash_close = format!("{}\n[main/INFO]: Stopping!", fixture!("heap"));
    assert_eq!(one(&crash_close, None)[0].id, "memory");
    assert_eq!(one(fixture!("fabric-conflict"), None)[0].id, "incompatible");
}

#[test]
fn attribute_loader_entrypoints_to_local_mods_only() {
    let logs = [evidence(Source::Latest, fixture!("entrypoint"))];
    let unknown = analyze(&logs, Some(-1), &["demo".into()]);
    assert!(!unknown[0].message.contains("demo"));
    let installed = analyze(&logs, Some(-1), &["demo_tool".into()]);
    assert_eq!(installed[0].params["modId"], "demo_tool");
    let forge = [evidence(Source::Latest, "[modloading-worker-0/ERROR] Failed to create mod instance. ModID: demo_tool, class demo.Mod")];
    assert_eq!(
        analyze(&forge, Some(1), &["demo_tool".into()])[0].params["modId"],
        "demo_tool"
    );
}

#[test]
fn explicit_crash_indicators_override_success() {
    assert_eq!(one(fixture!("heap"), Some(0))[0].id, "memory");
    assert_eq!(one(fixture!("java"), Some(0))[0].id, "java");
    assert_eq!(
        one("[main/FATAL] Missing mandatory dependencies", Some(0))[0].id,
        "dependencies"
    );
    let unexpected = analyze(
        &[evidence(Source::Report, "Unrecognized exception")],
        Some(0),
        &[],
    );
    assert_eq!(unexpected[0].id, "process-exit");
    assert_eq!(unexpected[0].params["source"], "crash-reports");
    let jvm = analyze(&[evidence(Source::Jvm, fixture!("hs_error"))], Some(0), &[]);
    assert_eq!(jvm[0].id, "jvm-fatal");
    assert_eq!(jvm[0].params["source"], "hs_err_pid");
    let oom = analyze(&[evidence(Source::Jvm,
        "# There is insufficient memory for the Java Runtime Environment to continue.\n# Native memory allocation (malloc) failed")], Some(0), &[]);
    assert_eq!(oom[0].id, "native-memory");
}

#[test]
fn never_confuse_native_reservations_with_heap_exhaustion() {
    for s in [
        "Could not reserve enough space for 4194304KB object heap",
        "java.lang.OutOfMemoryError: Cannot reserve 100 bytes of direct buffer memory",
        "java.lang.OutOfMemoryError: unable to create native thread",
        "Native memory allocation (malloc) failed to allocate 100 bytes",
        "os::commit_memory failed. The paging file is too small",
    ] {
        let found = one(s, Some(1));
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].id, "native-memory");
    }
    for s in [
        "java.lang.OutOfMemoryError: Java heap space",
        "GC overhead limit exceeded",
    ] {
        assert_eq!(one(s, Some(1))[0].id, "memory");
    }
    let mixed = analyze(
        &[
            evidence(Source::Latest, "java.lang.OutOfMemoryError"),
            evidence(Source::Jvm, "# Native memory allocation (malloc) failed"),
        ],
        Some(1),
        &[],
    );
    assert_eq!(mixed.len(), 1);
    assert_eq!(mixed[0].id, "native-memory");
}

#[test]
fn numeric_exit_alone_is_never_treated_as_named_mod_or_driver_evidence() {
    for (code, expected) in [
        (0xc0000005u32, "jvm-fatal"),
        (0xc00000fd, "stack"),
        (0xc0000017, "native-memory"),
    ] {
        let result = analyze(&[], Some(code as i32), &[]);
        assert_eq!(result[0].id, expected);
        assert_eq!(result[0].params["confidence"], "medium");
        assert_eq!(result[0].params["source"], "launcher");
        assert!(result[0].files.is_empty());
    }
    for code in [-1, 1, 2, 255] {
        let result = analyze(&[], Some(code), &[]);
        assert_eq!(result[0].severity, Severity::Unknown);
        assert_eq!(result[0].params["confidence"], "unknown");
    }
}

#[test]
fn deduplicate_wrappers_and_keep_independent_causes() {
    let logs = [
        evidence(Source::Launcher, fixture!("mixin")),
        evidence(Source::Latest, fixture!("reset")),
        evidence(Source::Latest, fixture!("forge-missing")),
        evidence(Source::Report, fixture!("mixin")),
    ];
    let findings = analyze(
        &logs,
        Some(-1),
        &["demo_render".into(), "examplemod".into()],
    );
    assert_eq!(findings.len(), 2);
    assert_eq!(findings[0].id, "mixin");
    assert_eq!(findings[0].params["modId"], "demo_render");
    assert_eq!(findings[0].params["source"], "crash-reports");
    assert_eq!(findings[1].id, "dependencies");
    assert_eq!(findings[1].params["modId"], "examplemod");
    assert_eq!(findings[1].params["source"], "latest.log");
    let many = one(
        "GLFW error\nZipException\nStackOverflowError\nUnrecognized VM option",
        Some(-1),
    );
    assert_eq!(many.len(), 3);
}

#[test]
fn logs_paths_arguments_and_untrusted_ids_are_not_returned() {
    let marker = "demo_render";
    let logs = [
        evidence(Source::Launcher, fixture!("heap")),
        evidence(Source::Report, fixture!("mixin")),
        evidence(Source::Jvm, fixture!("hs_error")),
    ];
    let findings = analyze(&logs, Some(1), &[]);
    let encoded = serde_json::to_string(&findings).unwrap();
    for token in [
        marker,
        "PrivateExample",
        "synthetic-value",
        "SamplePlayer",
        "accessToken",
        "placeholder-secrets",
        "192.0.2.1",
        "demo.mixins.json",
        "nvoglv64",
        "MainMixin",
        "example-placeholder",
    ] {
        assert!(!encoded.contains(token));
    }
    for id in [
        "demo",
        "demo_render?",
        "../test",
        "<script>",
        "δemo",
        "do.not.echo",
    ] {
        let input = format!("Mixin apply failed from mod {id}");
        let findings = analyze(
            &[evidence(Source::Latest, &input)],
            Some(1),
            &["demo_render".into()],
        );
        assert!(!findings[0].params.contains_key("modId"));
    }
    let html = analyze(
        &[evidence(
            Source::Latest,
            "Mixin apply failed from mod <img>",
        )],
        Some(1),
        &["<img>".into()],
    );
    assert!(!html[0].params.contains_key("modId"));
}

#[test]
fn network_and_missing_dependency_have_different_confidence() {
    let reset = one(fixture!("reset"), Some(1));
    assert_eq!(reset[0].severity, Severity::Warning);
    assert_eq!(reset[0].params["confidence"], "low");
    let fabric = one(
        "Mod 'Test' requires version 1.0 or later of demo, which is missing!",
        Some(1),
    );
    assert_eq!(fabric[0].id, "dependencies");
    let java = one(
        "Mod 'Test' requires version 21 or later of 'Java' (java)",
        Some(1),
    );
    assert_eq!(java.len(), 1);
    assert_eq!(java[0].id, "java");
}
