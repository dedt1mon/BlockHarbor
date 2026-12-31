use super::*;

fn copy_files(src: &Path, dest: &Path) {
    fs::create_dir_all(dest).unwrap();
    for entry in fs::read_dir(src).unwrap() {
        let entry = entry.unwrap();
        let kind = entry.file_type().unwrap();
        let to = dest.join(entry.file_name());
        if kind.is_dir() {
            copy_files(&entry.path(), &to);
        } else if kind.is_file() && !to.exists() {
            fs::copy(entry.path(), to).unwrap();
        }
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Row {
    minecraft: &'static str,
    loader: &'static str,
    loader_version: String,
    java: u64,
    prepared: bool,
    mods: bool,
    note: &'static str,
}

// A test's expected major is checked against the installed runtime. Leave the
// loader unpinned for cases that exercise the automatic recommendation path.
const CASES: &[(&str, &str, Option<&str>, u64)] = &[
    ("1.20.1", "Vanilla", None, 17),
    ("1.20.1", "Forge", Some("47.4.32"), 17),
    ("1.21.1", "NeoForge", Some("21.1.268"), 21),
    ("1.20.1", "Fabric", None, 17),
    ("26.1.2", "NeoForge", Some("26.1.2.130"), 25),
    ("1.12.2", "Forge", Some("14.23.5.2859"), 8),
    ("1.16.5", "Fabric", None, 8),
    ("1.7.10", "Forge", Some("10.13.4.1614"), 8),
    ("1.16.5", "Forge", Some("36.2.34"), 8),
    ("1.18.2", "Fabric", None, 17),
    ("1.21.1", "Fabric", None, 21),
    ("26.4.1", "Vanilla", None, 25),
    ("26.4.1-rc-4", "Vanilla", None, 25),
    ("26.4-snapshot-10", "Vanilla", None, 25),
    ("b1.7.3", "Vanilla", None, 8),
    ("1.5.2", "Vanilla", None, 8),
    ("1.6.4", "Vanilla", None, 8),
];

#[test]
fn unsupported_neoforge_1201_never_commits_a_receipt() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let state = profiles::apply(
        &data,
        Op::Create {
            optimize: true,
            name: "Проверка ограничений".into(),
            version: "1.20.1".into(),
            loader: "neoforge".into(),
            loader_version: None,
        },
    )
    .unwrap();
    let p = profiles::get(&data, &state.active).unwrap();
    let ctx = Ctx::new(data.join("game")).unwrap();
    let err = run(&data, &ctx, &p).unwrap_err();
    assert!(
        err.contains("1.20.1") && err.contains("не поддерживается"),
        "{err}"
    );
    assert!(!marker(&data, &p, false).exists());
    assert!(profiles::load_key(&data, &key(&p.id)).unwrap().is_none());
}

fn select_cases(filter: Option<&str>) -> Result<Vec<usize>> {
    let Some(filter) = filter else {
        return Ok((0..CASES.len()).collect());
    };
    let mut ids = BTreeSet::new();
    for selected in filter.split(',') {
        let Some(id) = CASES
            .iter()
            .position(|(version, loader, _, _)| selected == format!("{version}/{loader}"))
        else {
            return Err(format!("Неизвестный сценарий проверки: {selected}"));
        };
        if !ids.insert(id) {
            return Err(format!("Сценарий указан дважды: {selected}"));
        }
    }
    Ok(ids.into_iter().collect())
}

#[test]
fn selected_cases_are_exact_distinct_and_in_canonical_order() {
    let mut all = BTreeSet::new();
    for &(version, loader, _, _) in CASES {
        known(version).unwrap();
        assert!(all.insert((version, loader)));
    }
    assert_eq!(select_cases(None).unwrap().len(), CASES.len());
    assert_eq!(
        select_cases(Some("1.20.1/Forge,1.20.1/Vanilla")).unwrap(),
        [0, 1]
    );
    for invalid in [
        "",
        "1.20.1/Forge,1.20.1/NeoForge",
        "1.20.1/Forge,1.20.1/Forge",
    ] {
        assert!(select_cases(Some(invalid)).is_err());
    }
}

#[test]
#[ignore = "uses the official downloads or trusted fixture caches, several GB and a JVM for Forge processors"]
fn launch_matrix() {
    let filter = std::env::var_os("BH_MATRIX_CASES");
    let selected = select_cases(filter.as_ref().map(|s| s.to_str().unwrap())).unwrap();
    let folder = tempfile::tempdir().unwrap();
    let data = folder
        .path()
        .join("Тест с пробелами")
        .join("BlockHarbor-4");
    // The parent normally exists on Windows. Do not rely on copying an
    // optional fixture to create it when doing a true cold installation.
    fs::create_dir_all(data.parent().unwrap()).unwrap();
    let game = data.join("game");
    for key in ["BH_FIXTURE_GAME", "BH_FIXTURE_FORGE"] {
        if let Some(cache) = std::env::var_os(key) {
            copy_files(Path::new(&cache), &game);
        }
    }
    let player = Player {
        nickname: "Test_Player".into(),
        memory_mb: 2048,
    };

    let mut rows = Vec::new();
    for index in selected {
        let (version, loader, pin, java) = CASES[index];
        let mut row = Row {
            minecraft: version,
            loader,
            loader_version: pin.unwrap_or_default().into(),
            java,
            prepared: false,
            mods: false,
            note: "Не удалось создать сборку.",
        };
        // Continue to collect failures after an assertion, but ultimately fail
        // the test and never serialize the raw error (local paths or URLs).
        let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            check_cell(&data, &player, &mut row, pin);
            row.note = "Не совпала версия Java.";
            assert_eq!(row.java, java);
        }));
        if outcome.is_ok() {
            row.prepared = true;
            row.note = if matches!(version, "b1.7.3" | "1.5.2") {
                "Только локальный профиль."
            } else {
                ""
            };
        }
        eprintln!("MATRIX_ROW {}", serde_json::to_string(&row).unwrap());
        rows.push(row);
    }
    assert!(!rows.is_empty());
    if let Some(path) = std::env::var_os("BH_MATRIX_REPORT") {
        let report = serde_json::json!({"version":env!("CARGO_PKG_VERSION"),"rows":rows});
        let mut out = serde_json::to_vec_pretty(&report).unwrap();
        out.push(b'\n');
        fs::write(path, out).unwrap();
    }
    assert!(
        rows.iter().all(|r| r.prepared),
        "One or more cells failed, see MATRIX_ROW"
    );
}

fn check_cell(data: &Path, player: &Player, row: &mut Row, pin: Option<&str>) {
    let game = data.join("game");
    let version = row.minecraft;
    let lowercase = row.loader.to_ascii_lowercase();
    let loader = lowercase.as_str();
    let state = profiles::apply(
        data,
        Op::Create {
            optimize: true,
            name: format!("{version} {loader}"),
            version: version.into(),
            loader: loader.into(),
            loader_version: pin.map(String::from),
        },
    )
    .unwrap();
    let p = profiles::get(data, &state.active).unwrap();
    eprintln!("Installing {version} {loader}");
    row.note = "Не удалось завершить установку игры или загрузчика.";
    run(data, &Ctx::new(game.clone()).unwrap(), &p).unwrap();
    row.note = "Не пройдена проверка файлов.";
    let receipt = previous(&marker(data, &p, false), &p).unwrap();
    row.loader_version = receipt.pin.unwrap_or_default();
    row.java = receipt.java_major;
    let (issues, checked) =
        health::check(data, &p, &AtomicBool::new(false), &|_, _, _| {}).unwrap();
    assert!(issues.is_empty(), "{version} {loader} {issues:?}");
    assert!(checked > 3);
    if std::env::var_os("BH_TEST_WITH_MODS").is_some()
        && matches!(
            (version, loader),
            ("1.20.1", "forge" | "fabric") | ("1.21.1", "neoforge")
        )
    {
        row.note = "Не пройдена установка и проверка модов.";
        use serde_json::json;
        let (project, release) = match loader {
            "forge" => ("LOpKHB2A", "Y0IgdaoP"),
            "neoforge" => ("LOpKHB2A", "EpHwPiaA"),
            "fabric" => ("PtjYWJkn", "mDbF0LZT"),
            _ => unreachable!(),
        };
        let service = Manager::open(data.to_owned()).unwrap();
        let plan = service
            .mods(
                &p.id,
                crate::mods::Op::Plan {
                    project: project.into(),
                    version: release.into(),
                },
            )
            .unwrap();
        assert_eq!(plan["blocked"], false, "{plan}");
        let list = service
            .mods(
                &p.id,
                crate::mods::Op::Confirm {
                    token: plan["token"].as_str().unwrap().into(),
                },
            )
            .unwrap();
        let files = list["items"].as_array().unwrap();
        assert!(files.len() >= 2);
        for f in files {
            assert!(data
                .join("instances")
                .join(&p.id)
                .join("mods")
                .join(f["file"].as_str().unwrap())
                .is_file());
        }
        let issues = service.mods(&p.id, crate::mods::Op::Check {}).unwrap();
        assert_eq!(issues, json!([]));
        row.mods = true;
        eprintln!(
            "Verified {} active JAR files in {version} {loader}",
            files.len()
        );
    }
    row.note = "Не удалось подготовить запуск.";
    let prepare = || prepare_game(data, &Ctx::new(game.clone()).unwrap(), &p, player);
    if (loader, version) == ("vanilla", "1.20.1") {
        // Dev 02 wrote the receipt but had no launch index.
        let db = rusqlite::Connection::open(data.join("settings.sqlite3")).unwrap();
        assert_eq!(
            db.execute("DELETE FROM settings WHERE key = ?1", [key(&p.id)])
                .unwrap(),
            1
        );
        drop(db);
        prepare().unwrap();
        let path = game.join(version_json(version));
        let good = fs::read(&path).unwrap();
        atomic_write(&path, br#"{"id":"1.20.1","mainClass":"changed"}"#).unwrap();
        assert!(prepare().err().unwrap().contains(REPAIR));
        atomic_write(&path, &good).unwrap();
    }
    let prepared = prepare().unwrap();
    assert!(prepared.java.is_file());
    assert!(prepared.dir.ends_with(Path::new("instances").join(&p.id)));
    if version == "1.20.1" && loader == "vanilla" {
        let slot = data.join("game-runs").join(&p.id).join("slot-1");
        fs::create_dir_all(&slot).unwrap();
        let second = prepare_in(
            data,
            &Ctx::new(game.clone()).unwrap(),
            &p,
            player,
            slot.clone(),
        )
        .unwrap();
        assert_eq!(second.java, prepared.java);
        assert_eq!(second.dir, slot);
        assert!(second
            .plan
            .args
            .windows(2)
            .any(|arg| arg == ["--gameDir", slot.to_str().unwrap()]));
        assert!(!second
            .plan
            .args
            .iter()
            .any(|arg| arg.contains(prepared.dir.to_str().unwrap())));
        eprintln!("Verified isolated slot-1 working directory and --gameDir");
    }
    assert!(!prepared.plan.args.is_empty());
    assert!(!prepared
        .plan
        .args
        .iter()
        .any(|a| a.contains("synthetic-session-test")));
    if version == "1.18.2" {
        let xml = game.join("assets/log_configs/client-1.12.xml");
        assert!(prepared.plan.files.contains(&xml));
        assert!(prepared
            .plan
            .args
            .contains(&format!("-Dlog4j.configurationFile={}", xml.display())));
    }
    if matches!(version, "1.5.2" | "b1.7.3") {
        assert!(prepared
            .plan
            .args
            .windows(2)
            .any(|p| p == ["Test_Player", "0"]));
        assert!(prepared.dir.join("resources").is_dir());
        eprintln!(
            "Ready {version} {loader}, local only, {} launch files, Java {}",
            prepared.plan.files.len(),
            prepared.major
        );
        return;
    }
    assert!(prepared
        .plan
        .args
        .windows(2)
        .any(|p| p == ["--username", "Test_Player"]));
    if version == "1.6.4" {
        let folder = game.join("assets/virtual/legacy");
        assert!(folder.is_dir());
        assert!(prepared
            .plan
            .args
            .windows(2)
            .any(|p| p == ["--assetsDir", folder.to_str().unwrap()]));
        assert!(prepared
            .plan
            .args
            .windows(2)
            .any(|p| p == ["--session", "0"]));
    } else {
        assert!(prepared
            .plan
            .args
            .windows(2)
            .any(|p| p == ["--accessToken", "0"]));
        assert!(prepared
            .plan
            .args
            .windows(2)
            .any(|p| p == ["--uuid", player.uuid().as_str()]));
    }
    eprintln!(
        "Ready {version} {loader}, {} launch files, Java {}",
        prepared.plan.files.len(),
        prepared.major
    );
}
