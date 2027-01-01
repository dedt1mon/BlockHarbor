use super::{export, history, Op};
use crate::{
    manager::Manager,
    profiles::{self, Profile},
};
use serde_json::{json, Value};
use std::fs;
use std::sync::Arc;
use tempfile::TempDir;

fn fixture() -> (TempDir, Arc<Manager>, Profile) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let p = profiles::get(&data, &m.library(None).unwrap().active).unwrap();
    (temp, m, p)
}
fn second(m: &Manager) -> Profile {
    let s = m
        .library(Some(profiles::Op::Create {
            optimize: true,
            name: "SecretPlayer".into(),
            version: "1.21.1".into(),
            loader: "fabric".into(),
            loader_version: None,
        }))
        .unwrap();
    s.profiles
        .into_iter()
        .find(|p| p.profile.name == "SecretPlayer")
        .unwrap()
        .profile
}

#[test]
fn cap_and_retry_are_isolated_by_profile_and_survive_reopening() {
    let (temp, m, p) = fixture();
    let q = second(&m);
    let data = temp.path().join("BlockHarbor-4");
    for i in 0..55 {
        let text = if i < 5 {
            "TLS"
        } else {
            "Не удалось подготовить Java"
        };
        history::failure(&data, &p, "launch", text).unwrap();
    }
    history::failure(
        &data,
        &q,
        "install",
        "Прокси SecretPlayer token=never-persist",
    )
    .unwrap();
    drop(m);
    let m = Manager::open(data.clone()).unwrap();
    let all = history::list(&data, &p).unwrap();
    assert_eq!(all.len(), 50);
    assert!(all
        .windows(2)
        .all(|pair| pair[0].created >= pair[1].created));
    assert!(all
        .iter()
        .all(|e| e.findings[0].id == "build.java" && e.findings[0].actions == ["verify"]));
    history::save(&data, &p, &all[0]).unwrap();
    let events = m.diagnostics(&p.id, Op::History {}).unwrap();
    assert_eq!(events.as_array().unwrap().len(), 50);
    assert_eq!(events[0]["id"], all[0].id);
    let events = m.diagnostics(&q.id, Op::History {}).unwrap();
    assert_eq!(events.as_array().unwrap().len(), 1);
    assert_eq!(events[0]["findings"][0]["id"], "build.proxy");
    assert!(!events.to_string().contains("never-persist"));
    assert!(!events.to_string().contains("SecretPlayer"));
    let count: i64 = profiles::open(&data)
        .unwrap()
        .query_row("SELECT count(*) FROM build_errors", [], |row| row.get(0))
        .unwrap();
    assert_eq!(count, 51);
}
#[test]
fn manual_analysis_deduplicates_crashes_and_exports_only_derived_data() {
    let (temp, m, original) = fixture();
    let p = second(&m);
    let data = temp.path().join("BlockHarbor-4");
    let logs = m.logs(&p.id).unwrap();
    assert!(m.diagnostics(&p.id, Op::Analyze {}).unwrap().is_null());
    fs::write(logs.join("blockharbor-run.log"), "Вход Microsoft.").unwrap();
    fs::write(logs.join("latest.log"),r#"Game arguments: --accessToken fake-private-value
Exception in thread "main" java.lang.OutOfMemoryError: Java heap space C:\Users\SecretPlayer\desktop"#).unwrap();
    let a = m.diagnostics(&p.id, Op::Analyze {}).unwrap();
    assert_eq!(a["findings"][0]["id"], "memory");
    assert_eq!(a["findings"][0]["params"]["source"], "latest.log");
    assert_eq!(a, m.diagnostics(&p.id, Op::Analyze {}).unwrap());
    assert_eq!(
        m.diagnostics(&original.id, Op::History {}).unwrap(),
        json!([])
    );
    let events = history::list(&data, &p).unwrap();
    assert_eq!(events.len(), 1);
    let mut finding = super::Finding::new(
        "damaged_jar",
        super::Severity::Error,
        "Ошибка",
        "SecretPlayer",
        "Подсказка",
    );
    finding.files.push("SecretPlayer.jar".into());
    finding.params.insert("modId".into(), "example".into());
    finding
        .params
        .insert("actual".into(), "fake-private-value".into());
    let scan = super::Scan {
        findings: vec![finding],
        active: 1,
        disabled: 2,
        checked: 42,
    };
    let report = temp.path().join("result.json");
    export::save(&report, &data, &p, &scan, &events).unwrap();
    let contents = fs::read_to_string(&report).unwrap();
    for marker in [
        "SecretPlayer",
        "fake-private-value",
        "Users",
        "OutOfMemoryError",
        "accessToken",
        &p.id,
    ] {
        assert!(!contents.contains(marker));
        assert!(!a.to_string().contains(marker));
    }
    let body: Value = serde_json::from_str(&contents).unwrap();
    assert_eq!(body["count"], 1);
    assert_eq!(body["format"], "BlockHarbor.BuildErrors/1");
    assert_eq!(body["errors"][0]["category"], "memory");
    assert_eq!(
        body["scan"]["findings"][0]["params"],
        json!({"modId":"example"})
    );
    assert_eq!(body["scan"]["checked"], 42);
    assert!(export::save(&report, &data, &p, &scan, &[]).is_err());
    assert!(export::save(&data.join("report.json"), &data, &p, &scan, &[]).is_err());
    assert_eq!(fs::read_to_string(&report).unwrap(), contents);
}
#[test]
fn no_paths_or_profile_traversal_in_ipc() {
    let (_temp, m, p) = fixture();
    for action in ["history", "analyze", "scan", "preflight", "export"] {
        assert!(
            serde_json::from_value::<Op>(json!({"action":action,"path":"external.json"})).is_err()
        );
        assert!(m
            .diagnostics(
                "../",
                serde_json::from_value(json!({"action":action})).unwrap()
            )
            .is_err());
    }
    assert!(m.diagnostics(&p.id, Op::Preflight {}).unwrap()["approval"].is_null());
    assert_eq!(m.diagnostics(&p.id, Op::History {}).unwrap(), json!([]));
}
#[test]
fn upgrade_preserves_pre_dev09_evidence_and_respects_user_version() {
    let (temp, m, p) = fixture();
    let data = temp.path().join("BlockHarbor-4");
    let db = profiles::open(&data).unwrap();
    db.execute("INSERT INTO build_errors(pid,created,category,title,advice,stage,evidence) VALUES(?1,10,'other','old','','game','private legacy evidence')",[&p.id]).unwrap();
    assert_eq!(m.diagnostics(&p.id, Op::History {}).unwrap(), json!([]));
    history::failure(&data, &p, "launch", "unknown").unwrap();
    assert_eq!(
        history::list(&data, &p).unwrap()[0].findings[0].id,
        "build.unknown"
    );
    let old: String = db
        .query_row(
            "SELECT evidence FROM build_errors WHERE run_key IS NULL",
            [],
            |row| row.get(0),
        )
        .unwrap();
    assert_eq!(old, "private legacy evidence");
    let version: i64 = db
        .query_row("PRAGMA user_version", [], |row| row.get(0))
        .unwrap();
    assert_eq!(version, 0);
}
#[test]
fn missing_instance_keeps_history_and_reports_unavailable_files_without_recreating_them() {
    let (temp, m, p) = fixture();
    let data = temp.path().join("BlockHarbor-4");
    history::failure(&data, &p, "launch", "java").unwrap();
    let root = data.join("instances").join(&p.id);
    fs::rename(&root, temp.path().join("moved")).unwrap();
    assert_eq!(
        m.diagnostics(&p.id, Op::History {}).unwrap()[0]["stage"],
        "launch"
    );
    assert_eq!(
        m.diagnostics(&p.id, Op::Scan {}).unwrap()["findings"][0]["id"],
        "install.instance"
    );
    assert!(m.diagnostics(&p.id, Op::Analyze {}).is_err());
    assert!(m.diagnostics(&p.id, Op::Preflight {}).is_err());
    assert!(!root.exists());
}

#[test]
fn launcher_warnings_and_instance_failures_have_separate_destinations() {
    assert!(!history::build_issue("Ошибка прокси"));
    assert!(!history::build_issue("TLS"));
    assert!(!history::build_issue("Проверь вход в Microsoft"));
    assert!(history::build_issue(
        "Не удалось подготовить загрузчик Forge"
    ));
    assert!(history::build_issue("Повреждён файл мода"));
}

#[test]
fn progress_and_http_status_survive_redaction_without_worker_text() {
    let (temp, m, p) = fixture();
    let root = temp.path().join("BlockHarbor-4");
    history::failure_at(
        &root,
        &p,
        "install",
        "SecretPlayer • meta.quiltmc.org вернул HTTP 429. token=SecretToken",
        "Проверяем совместимость загрузчика",
    )
    .unwrap();
    history::failure_at(
        &root,
        &p,
        "install",
        "SecretUserName",
        "Устанавливаем Java Secret",
    )
    .unwrap();
    let logs = m.logs(&p.id).unwrap();
    fs::write(logs.join("latest.log"),
        "[18:02:01] [Client thread/INFO]: Connecting to SecretServer, 1234\nException in thread \"main\" java.lang.IllegalStateException: Secret").unwrap();
    m.diagnostics(&p.id, Op::Analyze {}).unwrap();
    let events = history::list(&root, &p).unwrap();
    assert_eq!(events.len(), 3);
    let report = temp.path().join("result.json");
    let scan = super::Scan {
        findings: vec![],
        active: 0,
        disabled: 0,
        checked: 0,
    };
    export::save(&report, &root, &p, &scan, &events).unwrap();
    let serialized = fs::read_to_string(&report).unwrap();
    let report: Value = serde_json::from_str(&serialized).unwrap();
    assert_eq!(report["count"], 3);
    assert!(serialized.contains("подключение к серверу"));
    assert!(serialized.contains("IllegalStateException"));
    assert!(serialized.contains("выбор версии загрузчика"));
    assert!(serialized.contains("meta.quiltmc.org"));
    assert!(serialized.contains("HTTP 429"));
    assert!(serialized.contains("среда Java"));
    assert!(!serialized.contains("Secret"));
}

#[test]
fn missing_catalog_tags_do_not_increment_badge_or_destroy_mixed_evidence() {
    use super::{Finding, Severity};
    let (tmp, _manager, p) = fixture();
    let root = tmp.path().join("BlockHarbor-4");
    let catalog = Finding::new("catalog_game", Severity::Warning,
        "Версия игры не заявлена", "В карточке Modrinth нет Minecraft 26.1.2.", "");
    let failure = Finding::new("missing_dependency", Severity::Error, "Нужен мод", "Balm", "");
    let mut event = history::Event {
        id: "mods:catalog-only".into(),
        created: history::now(),
        exit_code: None,
        game: "26.1.2".into(),
        loader: "neoforge".into(),
        stage: "launch".into(),
        sources: vec!["mods".into()],
        findings: vec![catalog],
    };
    history::save(&root, &p, &event).unwrap();
    let db = profiles::open(&root).unwrap();
    assert_eq!(history::group_count(&db, &p.id), Some(0));
    event.id = "mods:mixed".into();
    event.findings.push(failure.clone());
    history::save(&root, &p, &event).unwrap();
    assert_eq!(history::group_count(&db, &p.id), Some(1));
    let rows = history::list(&root, &p).unwrap();
    assert_eq!(rows.len(), 1);
    assert_eq!(rows[0].findings, [failure]);
    assert_eq!(history::find(&root, &p, &event.id).unwrap().unwrap().findings.len(), 2);
}
