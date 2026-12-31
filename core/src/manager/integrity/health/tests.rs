use super::*;

struct Fixture {
    _tmp: tempfile::TempDir,
    data: PathBuf,
    p: Profile,
    index: Index,
}

impl Fixture {
    fn new() -> Self {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("BlockHarbor-4");
        let p = Profile {
            id: "bc3456789abcdef0123456789abcdef0".into(),
            name: "private-name".into(),
            version: "1.20.1".into(),
            loader: "vanilla".into(),
            loader_version: None,
            favorite: false,
        };
        fs::create_dir_all(data.join("instances").join(&p.id)).unwrap();
        let index = Index {
            receipt: Receipt {
                id: p.id.clone(),
                game: p.version.clone(),
                loader: p.loader.clone(),
                pin: None,
                target: p.version.clone(),
                complete: true,
                java_major: 17,
                java: "runtime/java-runtime-gamma/windows-x64/java-runtime-gamma/bin/java.exe"
                    .into(),
            },
            files: BTreeMap::new(),
        };
        Self {
            _tmp: tmp,
            data,
            p,
            index,
        }
    }
    fn marker(&self) -> PathBuf {
        marker(&self.data, &self.p, false)
    }
    fn save(&self) {
        save(&self.marker(), &self.index.receipt).unwrap();
    }
    fn index(&self) {
        profiles::state(&self.data).unwrap();
        profiles::save_key(
            &self.data,
            &key(&self.p.id),
            &serde_json::to_string(&self.index).unwrap(),
        )
        .unwrap();
    }
    fn put(&mut self, rel: &str, data: &[u8]) {
        let full = self.data.join("game").join(rel);
        fs::create_dir_all(full.parent().unwrap()).unwrap();
        fs::write(full, data).unwrap();
        self.index
            .files
            .insert(rel.to_owned(), hex::encode(Sha256::digest(data)));
    }
    fn installed() -> Self {
        let mut f = Self::new();
        f.save();
        f.put("versions/1.20.1/1.20.1.json", br#"{"id":"1.20.1","javaVersion":{"majorVersion":17,"component":"java-runtime-gamma"}}"#);
        f.put("versions/1.20.1/1.20.1.jar", b"fixture");
        f.put("libraries/private-name.jar", &vec![13; 128 * 1024 + 1]);
        f.index();
        f
    }
    fn check(&self) -> (Vec<Finding>, usize) {
        let result = check(&self.data, &self.p, &AtomicBool::new(false), &|_, _, _| {}).unwrap();
        assert!(result.0.iter().all(|finding| finding.actions == ["verify"]));
        let output = serde_json::to_string(&result.0).unwrap();
        for secret in [
            "private-name",
            "private-token",
            &self.p.id,
            self.data.to_str().unwrap(),
        ] {
            assert!(!output.contains(secret));
        }
        result
    }
    fn ids(&self) -> Vec<String> {
        self.check().0.into_iter().map(|f| f.id).collect()
    }
}

#[test]
fn not_installed_is_informational_and_does_not_initialize_storage() {
    let f = Fixture::new();
    let (issues, checked) = f.check();
    assert_eq!(issues.len(), 1);
    assert_eq!(issues[0].id, "install.pending");
    assert_eq!(issues[0].severity, Severity::Info);
    assert_eq!(checked, 0);
    assert!(!f.data.join("game").exists());
    assert!(!f.data.join("settings.sqlite3").exists());
    assert!(!f.marker().exists());
}

#[test]
fn incomplete_and_stale_installs_are_distinct_from_first_use() {
    let mut f = Fixture::new();
    f.save();
    assert_eq!(f.ids(), ["install.index_missing"]);
    f.index.receipt.complete = false;
    f.save();
    assert_eq!(f.ids(), ["install.marker_invalid"]);
    f.index.receipt.complete = true;
    f.save();
    f.index.receipt.game = "1.19".into();
    f.index();
    assert_eq!(f.ids(), ["install.index_invalid"]);
    fs::remove_file(f.marker()).unwrap();
    assert_eq!(f.ids(), ["install.marker_missing"]);
    fs::write(f.marker(), b"private-token").unwrap();
    assert_eq!(f.ids(), ["install.marker_invalid"]);
    f.index.receipt.game = f.p.version.clone();
    f.save();
    profiles::save_key(&f.data, &key(&f.p.id), "{private-token").unwrap();
    assert_eq!(f.ids(), ["install.index_invalid"]);
    fs::write(f.data.join("settings.sqlite3"), b"private-token").unwrap();
    assert_eq!(f.ids(), ["install.index_access"]);
}

#[test]
fn invalid_index_never_authorizes_unrelated_or_escaping_paths() {
    let mut f = Fixture::installed();
    for path in [
        "versions/../../private-token",
        "assets/objects/private-token",
        "runtime/private-token",
    ] {
        f.index.files.insert(path.into(), "0".repeat(64));
        f.index();
        assert_eq!(f.ids(), ["install.index_invalid"]);
        assert_eq!(f.check().1, 0);
        f.index.files.remove(path);
    }
    f.index.files.remove("versions/1.20.1/1.20.1.jar");
    f.index();
    assert_eq!(f.ids(), ["install.index_invalid"]);
}

#[test]
fn checks_full_sha256_and_missing_java_without_repairing_or_leaking() {
    let f = Fixture::installed();
    let game = f.data.join("game");
    // All indexed files are verified. No Java files were supplied by this fixture.
    let (issues, checked) = f.check();
    assert_eq!(checked, 3);
    assert_eq!(issues.len(), 1);
    assert_eq!(issues[0].id, "install.java_files");
    let jar = game.join("libraries/private-name.jar");
    let mut bytes = fs::read(&jar).unwrap();
    *bytes.last_mut().unwrap() ^= 1;
    fs::write(&jar, &bytes).unwrap();
    let client = game.join("versions/1.20.1/1.20.1.jar");
    fs::remove_file(&client).unwrap();
    let db = f.data.join("settings.sqlite3");
    let snapshot = fs::read(&db).unwrap();
    let (issues, _) = f.check();
    assert_eq!(issues[0].id, "install.launch_files");
    assert_eq!(issues[0].message.matches('1').count(), 2);
    assert_eq!(issues[0].actions, ["verify"]);
    assert_eq!(fs::read(jar).unwrap(), bytes);
    assert_eq!(fs::read(db).unwrap(), snapshot);
    assert!(!client.exists());
    assert!(!game.join("runtime").exists());
    assert!(!f.marker().parent().unwrap().join("logs").exists());
}

#[test]
fn rejects_partial_metadata_and_inconsistent_java() {
    let mut f = Fixture::installed();
    f.p.loader = "fabric".into();
    f.index.receipt.loader = "fabric".into();
    f.index.receipt.target = "fabric-test".into();
    f.index.receipt.pin = Some("0.18.6".into());
    f.index.receipt.java_major = 21;
    f.put(
        "versions/fabric-test/fabric-test.json",
        br#"{"inheritsFrom":"1.18","id":"fabric-test"}"#,
    );
    f.save();
    f.index();
    assert_eq!(f.ids(), ["install.metadata", "install.java_mismatch"]);
}

#[test]
fn catches_same_size_java_changes_using_only_the_pinned_manifest() {
    let f = Fixture::installed();
    let meta = serde_json::json!({"javaVersion": {"majorVersion":17}});
    let runtime = java::offline_runtime(&meta).unwrap();
    let exe = f.data.join("game").join(&f.index.receipt.java);
    fs::create_dir_all(exe.parent().unwrap()).unwrap();
    let size = runtime.files["bin/java.exe"].0;
    fs::write(&exe, vec![0; size as usize]).unwrap();
    let (issues, checked) = f.check();
    assert_eq!(checked, 4);
    assert_eq!(issues.len(), 1);
    assert_eq!(issues[0].id, "install.java_files");
    assert!(issues[0].message.ends_with("— 1."));
    assert_eq!(fs::read(exe).unwrap(), vec![0; size as usize]);
}

#[test]
fn current_index_only_and_memory_bounds() {
    let f = Fixture::installed();
    let game = f.data.join("game");
    // An unrelated game file is deliberately unreadable as a regular file.
    fs::create_dir_all(game.join("libraries/unrelated.jar")).unwrap();
    assert_eq!(f.ids(), ["install.java_files"]);
    let mut audit = Audit {
        stop: &AtomicBool::new(false),
        stage: &|_, _, _| {},
        issues: Vec::new(),
        checked: 0,
        buffer: vec![0; 128],
        remaining: 1024,
    };
    audit.inspect(&f.data, &f.p).unwrap();
    assert_eq!(audit.checked, 2);
    assert_eq!(audit.issues[0].id, "install.launch_limit");
    assert_eq!(audit.issues[0].severity, Severity::Unknown);
}

#[test]
fn checks_native_and_runtime_directories_but_ignores_staging_files() {
    let f = Fixture::installed();
    let game = f.data.join("game");
    let native = game.join("versions/1.20.1/natives");
    let java = game
        .join(&f.index.receipt.java)
        .parent()
        .unwrap()
        .to_path_buf();
    for dir in [&native, &java] {
        fs::create_dir_all(dir).unwrap();
        fs::write(dir.join("private-token.part"), b"x").unwrap();
    }
    assert_eq!(f.ids(), ["install.java_files"]);
    for dir in [&native, &java] {
        fs::write(dir.join("private-token.dll"), b"x").unwrap();
    }
    assert_eq!(
        f.ids(),
        [
            "install.natives",
            "install.java_files",
            "install.java_directory"
        ]
    );
}

#[cfg(unix)]
#[test]
fn links_are_never_followed() {
    let f = Fixture::installed();
    let path = f.data.join("game/libraries/private-name.jar");
    fs::remove_file(&path).unwrap();
    std::os::unix::fs::symlink(f.marker(), &path).unwrap();
    std::os::unix::fs::symlink(&f.data, f.marker().parent().unwrap().join("logs")).unwrap();
    assert_eq!(
        f.ids(),
        [
            "install.folders",
            "install.launch_access",
            "install.java_files"
        ]
    );
}

#[test]
fn honors_cancellation_during_both_stages() {
    let f = Fixture::installed();
    for stage in ["Проверяем файлы запуска", "Проверяем встроенную Java"]
    {
        let stop = AtomicBool::new(false);
        let result = check(&f.data, &f.p, &stop, &|name, done, total| {
            assert!(done <= total);
            if name == stage && done == 1 {
                stop.store(true, Ordering::Release)
            }
        });
        assert!(result.unwrap_err().contains("отменена"));
    }
}

#[test]
#[ignore = "read-only check of an existing vanilla fixture in BH_HEALTH_FIXTURE"]
fn existing_install() {
    let data = PathBuf::from(std::env::var_os("BH_HEALTH_FIXTURE").unwrap());
    let mut checked = 0;
    for dir in fs::read_dir(data.join("instances")).unwrap() {
        let path = dir.unwrap().path().join("bh-install.json");
        if !path.is_file() {
            continue;
        }
        let r: Receipt = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
        let p = Profile {
            id: r.id,
            name: "test".into(),
            version: r.game,
            loader: r.loader,
            loader_version: r.pin,
            favorite: false,
        };
        let (issues, n) = check(&data, &p, &AtomicBool::new(false), &|_, _, _| {}).unwrap();
        assert!(issues.is_empty(), "{issues:?}");
        checked += n;
    }
    assert!(checked > 100);
    eprintln!("Verified {checked} launch and runtime files.");
}
