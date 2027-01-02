//! Start the single-writer service while Tauri builds its event loop. There
//! must never be a WebView, Steam handshake or shortcut edit before the
//! updater and crash-recovery code grant ownership of the data directory.
mod arrival;
mod first_assets;
mod initial;
mod visible;
use bh_core::{
    manager::{hub::Op, Boot, Library, Manager},
    Result,
};
use std::sync::OnceLock;
use std::sync::{mpsc, Arc};
use std::thread::JoinHandle;
use std::time::Instant;

static FIRST: OnceLock<initial::Initial<Library, serde_json::Value>> = OnceLock::new();

/// Run only after the updater, crash recovery and desktop lock have all
/// succeeded. Game state is always read live, including after a JVM restore.
fn prepare(service: &Arc<Manager>) {
    // The setup callback joins this worker before creating the WebView.
    // If a restored job owns the lock, leave both reads to normal IPC.
    let Some(status) = service.try_progress() else {
        return;
    };
    if status.running || status.playing {
        return;
    }
    let (library, l) = mpsc::channel();
    let (preferences, p) = mpsc::channel();
    if FIRST.set(initial::Initial::new(l, p)).is_err() {
        return;
    }
    let worker = Arc::clone(service);
    // Speculative reads run in parallel with creating WebView2. A failed
    // spawn drops both senders and leaves the original IPC path intact.
    let _ = std::thread::Builder::new()
        .name("bh-first-render".into())
        .spawn(move || {
            let Ok(_guard) = worker.user_access() else {
                return;
            };
            let Some(first) = FIRST.get() else { return };
            if first.needs_preferences() {
                if let Ok(value) = worker.hub(Op::Preferences {}) {
                    let _ = preferences.send(value);
                }
            }
            drop(preferences);
            if first.needs_library() {
                if let Ok(value) = worker.library(None) {
                    let _ = library.send(value);
                }
            }
        });
}

pub fn pending() -> bool {
    FIRST.get().is_some_and(initial::Initial::open)
}

pub fn ready_library() -> Option<Library> {
    FIRST.get()?.ready_library()
}

pub fn ready_preferences() -> Option<serde_json::Value> {
    FIRST.get()?.ready_preferences()
}

pub fn library() -> Option<Library> {
    FIRST.get()?.library()
}

pub fn preferences() -> Option<serde_json::Value> {
    FIRST.get()?.preferences()
}

/// Check before dispatch, not from inside asynchronous command handlers.
/// Unrecognised requests, including future mutations, always fence the reads.
type Request = tauri::ipc::Invoke<tauri::Wry>;

pub fn fenced(
    dispatch: impl Fn(Request) -> bool + Send + Sync + 'static,
) -> impl Fn(Request) -> bool + Send + Sync + 'static {
    move |request| {
        guard(&request);
        dispatch(request)
    }
}

fn guard(invoke: &Request) {
    use tauri::ipc::InvokeBody;
    let Some(first) = FIRST.get() else { return };
    if first.closed() {
        return;
    }
    if !first.open() {
        first.close();
        return;
    }
    let allowed = match (invoke.message.command(), invoke.message.payload()) {
        ("progress" | "state", _) => true,
        ("hub", InvokeBody::Json(body)) => {
            body.pointer("/op/kind").and_then(serde_json::Value::as_str) == Some("preferences")
        }
        _ => false,
    };
    if !allowed {
        first.close();
    }
}

static START: OnceLock<Instant> = OnceLock::new();
static SPLASH: OnceLock<u64> = OnceLock::new();
static CORE: OnceLock<u64> = OnceLock::new();
static WEBVIEW_BEGIN: OnceLock<u64> = OnceLock::new();
static WEBVIEW: OnceLock<u64> = OnceLock::new();
static UI: OnceLock<u64> = OnceLock::new();
static VISIBLE: OnceLock<u64> = OnceLock::new();
static WINDOW: visible::Visibility = visible::Visibility::new();

fn update_event(window: &tauri::WebviewWindow, name: &str, version: &str) {
    let detail = serde_json::json!({ "version": version });
    let _ = window.eval(format!(
        "window.dispatchEvent(new CustomEvent('bh-update-{name}',{{detail:{detail}}}))"
    ));
}

/// Only the successful initialization path sends maintenance.ready. Its IPC
/// and desk.ready are asynchronous and can arrive in either order. Wait on
/// the blocking pool before taking the service lock. Allow for the 8 s fallback.
pub fn confirm(service: Arc<Manager>, window: tauri::WebviewWindow) -> Result<serde_json::Value> {
    WINDOW
        .confirm(
            std::time::Duration::from_secs(12),
            || {
                let _read = service.user_access()?;
                service.maintenance(bh_core::maintenance::Op::Ready {})
            },
            || {
                let service = Arc::clone(&service);
                tauri::async_runtime::spawn_blocking(move || {
                    let other = window.clone();
                    let sink=window.clone();
                    service.observe_updates(
                        move |version| update_event(&window, "start", version),
                        move |version| update_event(&other, "ready", version),
                        move |stage,done,total,text| {
                            let detail=serde_json::json!({"stage":stage,"done":done,"total":total,"text":text});
                            let _=sink.eval(format!(
                                "window.dispatchEvent(new CustomEvent('bh-update-progress',{{detail:{detail}}}))"
                            ));
                        },
                    );
                    crate::system::relocation::finish();
                });
            },
        )
        .ok_or("Окно лаунчера не появилось. Обновление не подтверждено.")?
}

pub fn start_clock() {
    START.get_or_init(Instant::now);
    MAIN_WALL.get_or_init(std::time::SystemTime::now);
}
static MAIN_WALL: OnceLock<std::time::SystemTime> = OnceLock::new();
static INTERACTIVE: OnceLock<u64> = OnceLock::new();

/// One post-render acknowledgement. No event history, names or user input.
/// Keep the old record comparable. Renderer timestamps start at navigation.
pub fn interactive(window: tauri::WebviewWindow, service: Arc<Manager>, times: [u32; 4]) {
    let Some(&visible) = VISIBLE.get() else { return };
    let ack = elapsed_ms();
    if UI.get().is_none() || !times.is_sorted() || INTERACTIVE.set(ack).is_err() { return; }
    tauri::async_runtime::spawn_blocking(move || {
        use tauri::Manager as _;
        let Ok(_read) = service.user_access() else { return };
        let Ok(dir) = window.path().local_data_dir() else { return };
        let start = process_start();
        let before = start.and_then(|filetime| {
            let wall = MAIN_WALL.get()?.duration_since(std::time::UNIX_EPOCH).ok()?;
            let stamp = (wall.as_nanos()/100) as u64 + 116444736000000000;
            stamp.checked_sub(filetime).map(|ticks| ticks as f64 / 10000.0)
        });
        let sample = serde_json::json!({
            "build":env!("CARGO_PKG_VERSION"), "processId":std::process::id(), "processStartFileTime":start,
            "processToMainMs":before, "coreReadyMs":CORE.get(),
            "webViewBeginMs":WEBVIEW_BEGIN.get(), "webViewCreatedMs":WEBVIEW.get(),
            "uiReadyMs":UI.get(), "mainWindowVisibleMs":visible, "interactiveAckMs":ack,
            "processToInteractiveMs":before.map(|ms| ms+ack as f64),
            "navigationMs":{"localState":times[0],"controls":times[1],
                "visibleFrameCallback":times[2],"nextTask":times[3]}
        });
        let path = dir.join("BlockHarbor-4/startup-interactive.json");
        let _ = bh_core::atomic_write(&path, sample.to_string().as_bytes());
    });
}

fn elapsed_ms() -> u64 {
    START.get_or_init(Instant::now).elapsed().as_millis() as u64
}

pub fn splash_visible() {
    SPLASH.get_or_init(elapsed_ms);
}

pub fn view_begin() {
    WEBVIEW_BEGIN.get_or_init(elapsed_ms);
}

pub fn view_created() {
    WEBVIEW.get_or_init(elapsed_ms);
}

pub fn ui_ready() {
    UI.get_or_init(elapsed_ms);
}

fn open() -> Result<Boot> {
    // Same Windows known folder used by Tauri's PathResolver::local_data_dir.
    let data = dirs::data_local_dir()
        .ok_or("Не удалось определить папку локальных данных Windows.")?
        .join("BlockHarbor-4");
    let boot = Manager::desktop_with_status(data, crate::splash::transferring)?;
    if let Boot::Open(service, _) = &boot {
        let (season, logo) = service.startup_icon().unwrap_or_default();
        crate::splash::choose(&season, logo);
        CORE.get_or_init(elapsed_ms);
        // Start the one-use reads as soon as the core is ours. No need to
        // wait for Tauri's setup callback or spawn another thread from it.
        prepare(service);
    }
    Ok(boot)
}

/// Embedded HICONs are synchronous. A cold disk or slow Explorer must not
/// hold the window hostage while verifying the optional relaunch resource.
pub struct Icons {
    key: crate::system::InitialIcon,
    handoff: Arc<arrival::Arrival<std::path::PathBuf, tauri::WebviewWindow>>,
}

impl Icons {
    pub fn begin(app: &tauri::AppHandle, service: &Arc<Manager>) -> Self {
        let key = crate::system::InitialIcon::current();
        let assets = app.asset_resolver();
        let season = crate::splash::chosen();
        let handoff = Arc::new(arrival::Arrival::<std::path::PathBuf, tauri::WebviewWindow>::new());
        let slot = Arc::clone(&handoff);
        let worker = Arc::clone(service);
        let _ = std::thread::Builder::new()
            .name("bh-start-icons".into())
            .spawn(move || {
                // Tauri dispatches even index.html on its lazy async runtime.
                // Start that same pool while the UI thread creates WebView2.
                let _ = tauri::async_runtime::handle();
                if UI.get().is_none() {
                    first_assets::warm(assets.iter(), season);
                }
                if let Some(path) = key.prepare(&worker) {
                    if let Some((window, path)) = slot.prepared(path) {
                        let target = window.clone();
                        let _ = window.run_on_main_thread(move || key.apply(&path, Some(&target)));
                    }
                }
            });
        Self { key, handoff }
    }

    pub fn attach(self, window: &tauri::WebviewWindow) {
        if let Some(path) = self.handoff.attach(window.clone()) {
            self.key.apply(&path, None);
        }
    }
}

pub struct Startup(Option<JoinHandle<Result<Boot>>>);
impl Startup {
    pub fn begin() -> Self {
        Self(
            std::thread::Builder::new()
                .name("bh-service".into())
                .spawn(open)
                .ok(),
        )
    }

    pub fn finish(self) -> Result<Boot> {
        match self.0 {
            Some(worker) => worker
                .join()
                .map_err(|_| "Ошибка запуска ядра BlockHarbor.")?,
            None => open(),
        }
    }
}

// Read the process identity off the UI thread. FILETIME in native units
// lets the external tester reject a stale record even if a PID was reused.
fn process_start() -> Option<u64> {
    use windows_sys::Win32::{
        Foundation::FILETIME,
        System::Threading::{GetCurrentProcess, GetProcessTimes},
    };
    let [mut start, mut exit, mut kernel, mut user] = [FILETIME::default(); 4];
    // SAFETY: the pseudo handle is valid for this process, and each out
    // parameter points to a different live FILETIME for the entire call.
    let ok = unsafe {
        GetProcessTimes(
            GetCurrentProcess(),
            &mut start,
            &mut exit,
            &mut kernel,
            &mut user,
        )
    };
    (ok != 0).then_some((u64::from(start.dwHighDateTime) << 32) | u64::from(start.dwLowDateTime))
}

/// One local diagnostic sample per process, no history, paths, input events,
/// account information, IPC arguments or network access. The visible point is
/// the OS window state, not a claim about a physical display refresh.
pub fn record(window: &tauri::WebviewWindow) {
    VISIBLE.get_or_init(elapsed_ms);
    WINDOW.shown();
    let _ = window.eval("window.__BH_DISPLAYED=true;window.dispatchEvent(new Event('bh-displayed'))");
    use tauri::Manager as _;
    let service = Arc::clone(window.state::<Arc<Manager>>().inner());
    let ui = UI.get().copied();
    let handle = window.clone();
    // The timestamp is taken synchronously above. Folder lookup and the
    // atomic write must never stall the owner of the newly visible HWND.
    tauri::async_runtime::spawn_blocking(move || {
        let Ok(_read) = service.user_access() else {
            return;
        };
        let Ok(dir) = handle.path().local_data_dir() else {
            return;
        };
        let file = dir.join("BlockHarbor-4").join("startup-ms.json");
        let sample = serde_json::json!({
            "from": "main",
            "processId": std::process::id(),
            "processStartFileTime": process_start(),
            "splashShownMs": SPLASH.get(),
            "coreReadyMs": CORE.get(),
            "webViewBeginMs": WEBVIEW_BEGIN.get(),
            "webViewCreatedMs": WEBVIEW.get(),
            "uiReadyMs": ui,
            "mainWindowVisibleMs": VISIBLE.get(),
        });
        let _ = bh_core::atomic_write(&file, sample.to_string().as_bytes());
    });
}
