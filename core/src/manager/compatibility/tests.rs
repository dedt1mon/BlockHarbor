use super::*;
use std::sync::Arc;
use tempfile::TempDir;

fn fixture() -> (TempDir, Arc<Manager>) {
    let dir = tempfile::tempdir().unwrap();
    let m = Manager::open(dir.path().join("BlockHarbor-4")).unwrap();
    (dir, m)
}
fn record(m: &Manager, id: &str, status: Status) -> Value {
    m.compatibility(Op::Record {
        id: id.into(),
        status,
    })
    .unwrap()
}
fn all_pending(v: &Value) -> bool {
    v["checks"]
        .as_array()
        .unwrap()
        .iter()
        .all(|c| c["status"] == "pending")
}

#[test]
fn overview_works_without_profiles_or_writes() {
    let (_dir, m) = fixture();
    let v = m.compatibility(Op::Overview {}).unwrap();
    assert_eq!(v["version"], VERSION);
    assert_eq!(v["scope"], "preparation");
    assert!(!v["rows"].as_array().unwrap().is_empty());
    assert_eq!(v["checks"].as_array().unwrap().len(), CHECKS.len());
    assert!(all_pending(&v));
    assert!(!local_path(&m.data).exists());
    assert!(!m.progress().running);
}

#[test]
fn persisted_manual_marks_are_separate_from_preparation() {
    let (_dir, m) = fixture();
    let data = m.data.clone();
    let baseline = m.compatibility(Op::Overview {}).unwrap();
    record(&m, "window", Status::Passed);
    record(&m, "local", Status::Failed);
    drop(m);
    let reopened = Manager::open(data).unwrap();
    let v = reopened.compatibility(Op::Overview {}).unwrap();
    assert_eq!(v["checks"][0]["status"], "passed");
    assert_eq!(v["checks"][1]["status"], "failed");
    assert_eq!(baseline["rows"], v["rows"]);
    record(&reopened, "window", Status::Pending);
    assert_eq!(record(&reopened, "local", Status::Pending), baseline);
}

#[test]
fn wrong_platform_or_revision_cannot_count_as_success() {
    let (_dir, m) = fixture();
    let path = local_path(&m.data);
    record(&m, "window", Status::Passed);
    assert!(read_local(&path, "different").unwrap().0.marks.is_empty());
    let mut changed: Results = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    changed.version = "0.0.0".into();
    fs::write(&path, serde_json::to_vec(&changed).unwrap()).unwrap();
    assert!(all_pending(&m.compatibility(Op::Overview {}).unwrap()));
}

#[test]
fn invalid_local_state_is_bounded_and_never_echoed() {
    let (_dir, m) = fixture();
    let path = local_path(&m.data);
    record(&m, "window", Status::Passed);
    for bytes in [b"private-user".to_vec(), vec![0; 8193]] {
        fs::write(&path, &bytes).unwrap();
        let v = m.compatibility(Op::Overview {}).unwrap();
        assert!(all_pending(&v));
        assert!(v["warning"].is_string());
        assert!(!v.to_string().contains("private-user"));
        assert_eq!(fs::read(&path).unwrap(), bytes);
        assert!(record(&m, "invite", Status::Failed)["warning"].is_null());
    }
}

#[test]
fn malformed_or_injected_request_is_rejected() {
    let (_dir, m) = fixture();
    for req in [
        json!({"kind":"export","path":"outside.json"}),
        json!({"kind":"record","id":"window","status":"green"}),
        json!({"kind":"record","id":"window","status":"passed","rows":[]}),
        json!({"kind":"overview","version":"0"}),
    ] {
        assert!(serde_json::from_value::<Op>(req).is_err());
    }
    assert!(m
        .compatibility(Op::Record {
            id: "../bad".into(),
            status: Status::Passed
        })
        .is_err());
    assert!(!local_path(&m.data).exists());
    let _guard = m.compatibility_lock.lock().unwrap();
    assert!(m.compatibility(Op::Overview {}).is_err());
}
#[test]
fn export_is_minimal_and_never_overwrites_or_writes_inside_data() {
    let (dir, m) = fixture();
    let report = record(&m, "network", Status::Failed);
    let file = dir.path().join("check.json");
    save(&m.data, &file, &report).unwrap();
    let bytes = fs::read(&file).unwrap();
    assert!(save(&m.data, &file, &json!({})).is_err());
    assert_eq!(bytes, fs::read(&file).unwrap());
    assert_eq!(serde_json::from_slice::<Value>(&bytes).unwrap(), report);
    let other = m.data.join("check.json");
    assert!(save(&m.data, &other, &report).is_err());
    assert!(!other.exists());
    assert!(save(&m.data, &dir.path().join("other.zip"), &report).is_err());
    for key in [
        "path", "logs", "name", "nickname", "token", "steamId", "address", "profiles",
    ] {
        assert!(!report.to_string().contains(&format!("\"{key}\":")));
    }
}

#[cfg(unix)]
#[test]
fn redirected_checklist_is_refused() {
    let (dir, m) = fixture();
    let external = dir.path().join("external");
    fs::create_dir(&external).unwrap();
    std::os::unix::fs::symlink(&external, m.data.join("testing")).unwrap();
    assert!(m
        .compatibility(Op::Record {
            id: "window".into(),
            status: Status::Passed
        })
        .is_err());
    assert_eq!(fs::read_dir(external).unwrap().count(), 0);
}

#[test]
fn matrix_requires_actual_evidence_for_this_build() {
    let mut v: Value = serde_json::from_str(MATRIX).unwrap();
    let r = v["rows"][0].clone();
    for bad in [
        json!({"version":"0.0.0","rows":[r]}),
        json!({"version":VERSION,"rows":[r,r]}),
        json!({"version":VERSION,"rows":[]}),
    ] {
        assert!(rows(&bad.to_string()).is_err());
    }
    for (field, val) in [
        ("loader", json!("Unknown")),
        ("minecraft", json!("")),
        ("java", json!(0)),
    ] {
        v["rows"][0] = r.clone();
        v["rows"][0]["prepared"] = json!(true);
        v["rows"][0][field] = val;
        assert!(rows(&v.to_string()).is_err());
    }
    v["rows"][0]["prepared"] = json!(false);
    v["rows"][0]["note"] = json!("");
    assert!(rows(&v.to_string()).is_err());
}
