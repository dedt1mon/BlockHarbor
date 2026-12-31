//! Standalone Windows check. Shares the packed UI, CSP and core. It cannot launch
//! a game or Steam, open arbitrary files, or access the real launcher profile.
use bh_core::{manager::Manager, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    io::Write,
    path::Path,
    sync::{Arc, Mutex},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tauri::State;
use std::sync::atomic::{AtomicBool, Ordering};

#[path = "../src/startup/visible.rs"]
mod visible;

static WINDOW: visible::Visibility = visible::Visibility::new();
static CONFIRMED: AtomicBool = AtomicBool::new(false);

type Db<'a> = State<'a, Arc<Manager>>;
type Shared = Arc<Mutex<Option<Run>>>;
const STEPS: [&str; 20] = [
    "boot", "visible", "panorama", "map-pages", "library", "create", "trash-single", "trash-last",
    "trash-restore", "profile", "hd-skin", "hd-cape", "multiplayer-ui", "appearance",
    "notifications", "updates", "ranks", "storage", "return", "script-errors",
];

#[derive(Serialize, Deserialize)]
struct MapPages {
    turns_ms: Vec<f64>,
    median_ms: f64,
    p95_ms: f64,
    max_ms: f64,
    ge100: usize,
}

impl MapPages {
    fn valid(&self) -> bool {
        if self.turns_ms.len() != 50 || !self.turns_ms.iter().all(|v| v.is_finite() && *v >= 0.0) {
            return false;
        }
        let mut sorted = self.turns_ms.clone();
        sorted.sort_by(f64::total_cmp);
        ((sorted[24] + sorted[25]) / 2.0 - self.median_ms).abs() < 0.0001
            && sorted[47] == self.p95_ms
            && sorted[49] == self.max_ms
            && sorted.iter().filter(|v| **v >= 100.0).count() == self.ge100
    }
}

#[derive(Serialize, Deserialize)]
struct Run {
    completed: Vec<String>,
    failed: String,
    width: u32,
    height: u32,
    scale: f64,
    engine: String,
    navigation_to_scene_ms: Option<u32>,
    map_pages: Option<MapPages>,
}

impl Run {
    // Only accept a valid prefix, with the next step as the failure label.
    fn valid(&self) -> bool {
        let n = self.completed.len();
        n <= STEPS.len()
            && self.completed == STEPS[..n]
            && self.failed == STEPS.get(n).copied().unwrap_or("")
            && (n < 3 || self.navigation_to_scene_ms.is_some())
            && (if n < 4 { self.map_pages.is_none() } else {
                self.map_pages.as_ref().is_some_and(MapPages::valid)
            })
            && self.engine.len() <= 60
            && self.engine.bytes().all(|b| b.is_ascii_digit() || b == b'.')
    }
}

#[tauri::command]
fn desk(
    app: tauri::AppHandle,
    window: tauri::WebviewWindow,
    report: State<'_, Shared>,
    op: Value,
) -> Value {
    match op["kind"].as_str() {
        Some("ready") => {
            if window.is_visible().unwrap_or(false) {
                WINDOW.shown();
            }
        }
        Some("qaReady") => {
            return json!(CONFIRMED.load(Ordering::Acquire) && window.is_visible().unwrap_or(false));
        }
        Some("fonts") => return json!(["Arial", "Tahoma"]),
        Some("qaFinish") => {
            if let Ok(info) = serde_json::from_value::<Run>(op) {
                if info.valid() {
                    *report.lock().unwrap() = Some(info);
                }
            }
            app.exit(0);
        }
        _ => {}
    }
    Value::Null
}

#[tauri::command]
fn state(db: Db<'_>) -> Result<Value> {
    Ok(json!(db.library(None)?))
}

#[tauri::command]
fn progress(db: Db<'_>) -> Value {
    json!(db.progress())
}

#[tauri::command]
fn versions(db: Db<'_>, engine: Option<String>, editor: Option<bool>) -> Result<Value> {
    if engine.is_some() {
        return Err("offline".into());
    }
    if editor == Some(true) {
        return db.editor_catalog();
    }
    Ok(json!(bh_core::manager::versions()?))
}

fn checked<T: serde::de::DeserializeOwned>(op: Value, key: &str, allowed: &[&str]) -> Result<T> {
    if !op[key].as_str().is_some_and(|v| allowed.contains(&v)) {
        return Err("offline".into());
    }
    serde_json::from_value(op).map_err(|_| "operation".into())
}

#[tauri::command]
fn apply(db: Db<'_>, op: Value) -> Result<Value> {
    let action = checked(op, "action", &["create", "select", "season", "delete", "trashSelected", "restore"])?;
    Ok(json!(db.library(Some(action))?))
}

#[tauri::command]
fn hub(db: Db<'_>, op: Value) -> Result<Value> {
    db.hub(checked(op, "kind", &["preferences", "home", "save"])?)
}

#[tauri::command]
fn storage(db: Db<'_>, op: Value) -> Result<Value> {
    Ok(json!(db.storage(checked(op, "action", &["stats"])?)?))
}

#[tauri::command]
async fn skins(db: Db<'_>, op: Value) -> Result<Value> {
    let worker = db.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        worker.skins(checked(op, "action", &[
            "status", "dropWear", "keep", "setCape", "wardrobePreview", "capePreview"
        ])?)
    }).await.map_err(|_| "Check interrupted")?
}

#[tauri::command]
async fn maintenance(db: Db<'_>, op: Value) -> Result<Value> {
    let worker = db.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let action = checked(op, "action", &["ready", "status"])?;
        if matches!(&action, bh_core::maintenance::Op::Ready {}) {
            return WINDOW.confirm(
                Duration::from_secs(12),
                || worker.maintenance(action),
                || CONFIRMED.store(true, Ordering::Release),
            ).ok_or("Window was not shown")?;
        }
        worker.maintenance(action)
    }).await.map_err(|_| "Check interrupted")?
}

#[tauri::command]
fn worlds(db: Db<'_>, id: String, op: Value, reference: Option<bool>) -> Result<Value> {
    let is_catalog = op["action"] == "mapCatalog";
    let action = checked(op, "action", &["list", "installedWorlds", "mapCatalog"])?;
    let mut shelf = db.worlds(&id, action)?;
    if is_catalog && reference != Some(true) {
        // This is a read-only test. No refresh, installation, downloads or
        // changes to the local catalogue are available to the diagnostic UI.
        let art: Vec<_> = shelf["catalog"].as_array().ok_or("catalog")?.iter()
            .filter(|item| item["icon"].as_str().is_some_and(|s| s.starts_with("data:image/png;base64,")))
            .collect();
        if art.is_empty() {
            return Err("Missing embedded map covers".into());
        }
        let rows: Vec<Value> = (0..512).map(|pos| {
            let item = art[pos % art.len()];
            let mut row = item.clone();
            row["project"] = json!(format!("Map {pos} {}", item["project"].as_str().unwrap_or_default()));
            row
        }).collect();
        shelf["catalog"] = Value::Array(rows);
        shelf["managed"] = json!(false);
    }
    Ok(shelf)
}

fn run(result: Shared) -> std::result::Result<i32, Box<dyn std::error::Error>> {
    let dir = tempfile::Builder::new().prefix("BlockHarbor-v4.0.4-").tempdir()?;
    bh_core::catalog_data::EMBEDDED.install();
    let db = Manager::open(dir.path().join("BlockHarbor-4"))?;
    db.preferences("HarborQA".into(), 4096)?;
    let web = dir.path().join("WebView2");
    let app = tauri::Builder::default()
        .manage(db)
        .manage(result)
        .invoke_handler(tauri::generate_handler![
            desk, state, progress, apply, hub, storage, skins, maintenance, worlds, versions
        ])
        .setup(move |app| {
            let window = tauri::WebviewWindowBuilder::new(
                app, "main", tauri::WebviewUrl::App("index.html".into()),
            )
            .title("BlockHarbor v4.0.4 WebView2 - automatic test")
            .inner_size(1190., 730.)
            .center()
            .data_directory(web)
            .devtools(false)
            .general_autofill_enabled(false)
            .zoom_hotkeys_enabled(false)
            .disable_drag_drop_handler()
            .initialization_script(concat!(
                "window.__BH_ACK=true;window.__BH_DESK=true;window.__BH_ART=0;\n",
                include_str!("../tests/r745_webview.js"),
                "\n",
                include_str!("../src/preload.js")
            ))
            .on_navigation(|url| {
                matches!(
                    url.as_str(),
                    "http://tauri.localhost/" | "http://tauri.localhost/index.html"
                )
            })
            .on_new_window(|_, _| tauri::webview::NewWindowResponse::Deny)
            .on_download(|_, _| false)
            .build();
            let handle = app.handle().clone();
            if window.is_err() {
                handle.exit(3);
            } else {
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_secs(90));
                    handle.exit(2);
                });
            }
            Ok(())
        })
        .build(tauri::generate_context!())?;
    let code = app.run_return(|_, _| {});
    // Give the WebView2 child process time to release its cache files.
    for _ in 0..20 {
        if std::fs::remove_dir_all(dir.path()).is_ok() {
            break;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    Ok(code)
}

fn write_report(base: &Path, name: &str, body: &[u8]) -> std::io::Result<()> {
    let path = base.join(name);
    let mut file = std::fs::File::create_new(&path)?;
    file.write_all(body)?;
    file.sync_all()?;
    println!("Report: {}", path.display());
    Ok(())
}

fn main() {
    println!("BlockHarbor v4.0.4 - keep the WebView2 test visible until it closes.");
    let result = Shared::default();
    let code = run(result.clone());
    let check = result.lock().unwrap().take();
    let status = match (code, check.as_ref()) {
        (Ok(0), Some(info)) if info.failed.is_empty() => "PASS",
        (_, Some(_)) => "FAIL",
        (Ok(2), None) => "TIMEOUT",
        (Ok(3) | Err(_), None) => "STARTUP_ERROR",
        (Ok(_), None) => "CLOSED",
    };
    println!("{status}");
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis();
    let body = serde_json::to_vec_pretty(&json!({
        "build": "4.0.4", "test": "WebView2", "status": status, "result": check
    })).unwrap();
    let name = format!("BlockHarbor-v4.0.4-WebView2-{stamp}.json");
    let saved = std::env::current_exe()
        .and_then(|exe| write_report(exe.parent().unwrap(), &name, &body))
        .or_else(|_| write_report(&std::env::temp_dir(), &name, &body));
    if saved.is_err() {
        eprintln!("Could not save report.");
    }
    let success = saved.is_ok() && status == "PASS";
    if !success {
        std::thread::sleep(Duration::from_secs(4));
    }
    std::process::exit(if success { 0 } else { 1 })
}
