use super::*;

#[test]
fn utf16_limit_escapes_quotes_and_trailing_slashes() {
    let java = Path::new("x");
    assert!(fits(java, &["a".repeat(LIMIT - 5)]));
    for tail in ["z", "\"", "🌲", " \\"] {
        assert!(!fits(java, &["a".repeat(LIMIT - 5) + tail]))
    }
    assert!(!fits(java, &["🌲".repeat(16500)]));
    assert_eq!(quoted_prefix(&["a b\"c\\d".into()]), "\"a b\\\"c\\\\d\"\n");
}

#[test]
fn protects_game_arguments_and_refuses_untrusted_argfiles() {
    let temp = tempfile::tempdir().unwrap();
    let dir = temp.path();
    fs::create_dir(dir.join("logs")).unwrap();
    let java = dir.join("javaw.exe");
    let mut cmd = Command::new(&java);
    let args = vec![
        "-p".into(),
        "m.jar".into(),
        "--add-opens".into(),
        "m/a=ALL-UNNAMED".into(),
        "-cp".into(),
        "a.jar;".repeat(7000),
        "example.Main".into(),
        "--accessToken".into(),
        "test-value-never-stored".into(),
    ];
    let path = prepare(&mut cmd, &java, &args, dir, 21, "test")
        .unwrap()
        .unwrap();
    let file = fs::read_to_string(path).unwrap();
    assert!(file.contains("ALL-UNNAMED") && file.contains("a.jar"));
    assert!(!file.contains("example.Main") && !file.contains("test-value-never-stored"));
    assert_eq!(
        cmd.get_args().next().unwrap(),
        "@logs/blockharbor-test.args"
    );
    assert!(prepare(&mut cmd, &java, &args, dir, 8, "other").is_err());
    assert!(prepare(&mut cmd, &java, &["@untrusted".into()], dir, 21, "other").is_err());
}

#[test]
fn never_truncates_hardlinked_logs_or_follows_redirects() {
    let temp = tempfile::tempdir().unwrap();
    let target = temp.path().join("untouched");
    fs::write(&target, b"keep").unwrap();
    let link = temp.path().join("old.log");
    fs::hard_link(&target, &link).unwrap();
    assert!(create_fresh(&link).is_err());
    #[cfg(unix)]
    {
        let logs = temp.path().join("logs");
        std::os::unix::fs::symlink(temp.path(), &logs).unwrap();
        assert!(spawn(&target, &[], temp.path(), 17).is_err());
        assert!(create_fresh(&logs.join("new.log")).is_err());
        assert!(!temp.path().join("new.log").exists());
    }
    assert_eq!(fs::read(target).unwrap(), b"keep");
    assert!(validate_path(Path::new("java")).is_err());
    assert!(validate_path(&temp.path().join("../runtime")).is_err());
}

#[test]
fn strips_inherited_jvm_control_variables() {
    let mut cmd = Command::new("unused");
    for key in [
        "_JAVA_OPTIONS",
        "JAVA_TOOL_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "CLASSPATH",
        "JAVA_HOME",
        "_JAVA_LAUNCHER_DEBUG",
    ] {
        cmd.env(key, "unwanted");
    }
    clean_environment(&mut cmd);
    assert!(cmd.get_envs().all(|(_, value)| value.is_none()));
}

#[cfg(unix)]
#[test]
fn retains_exit_code_and_distinct_log_names() {
    let temp = tempfile::tempdir().unwrap();
    let exe = fs::canonicalize("/usr/bin/false").unwrap();
    let mut a = spawn(&exe, &[], temp.path(), 17).unwrap();
    let b = spawn(&exe, &[], temp.path(), 17).unwrap();
    assert!(a.pid() > 0 && a.started() > 0);
    assert_ne!(a.log_name(), b.log_name());
    assert!(a.log_name().starts_with("blockharbor-") && a.log_name().ends_with(".log"));
    assert!(temp.path().join("logs").join(a.log_name()).is_file());
    assert!(!a.process.wait().unwrap().success());
    assert_eq!(a.poll().unwrap(), Some(1));
    assert_eq!(a.poll().unwrap(), Some(1));
    let mut other = b;
    other.process.wait().unwrap();
}

#[cfg(unix)]
#[test]
#[ignore = "uses the system Java 9+ runtime for an actual launch"]
fn real_java_argfile_in_cyrillic_folder() {
    let java = fs::canonicalize("/usr/bin/java").unwrap();
    let temp = tempfile::tempdir().unwrap();
    let dir = temp.path().join("Папка с пробелами");
    fs::create_dir(&dir).unwrap();
    let marker = r#"Привет # "путь" C:\тестовая папка\"#;
    let args = vec![
        "-cp".into(),
        "библиотеки/abc.jar:".repeat(2400),
        format!("-Dblockharbor.marker={marker}"),
        "-XshowSettings:properties".into(),
        "--version".into(),
    ];
    assert!(!fits(&java, &args));
    let mut running = spawn(&java, &args, &dir, 21).unwrap();
    let temp_file = running.arg_file.clone().unwrap();
    let logged = dir.join("logs").join(running.log_name());
    assert!(temp_file.exists());
    let now = std::time::Instant::now();
    loop {
        if let Some(code) = running.poll().unwrap() {
            assert_eq!(code, 0);
            break;
        }
        assert!(now.elapsed().as_secs() < 30);
        std::thread::sleep(std::time::Duration::from_millis(20));
    }
    let log = fs::read_to_string(logged).unwrap();
    assert!(log.contains(&format!("blockharbor.marker = {marker}")));
    assert!(log.contains("user.dir = ") && log.contains("Папка с пробелами"));
    assert!(log.contains("Runtime Environment"));
    assert!(!temp_file.exists());
}
