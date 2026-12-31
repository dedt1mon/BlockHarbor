//! Park the live launcher in the notification area. Steam, the tunnel and Rust's game
//! registry stay alive even when WebView2 suspends JavaScript timers.
use bh_core::manager::Manager as Service;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc,
};
use std::time::Duration;
use tauri::{AppHandle, Manager};
use windows_sys::{
    w,
    Win32::{
        Foundation::WAIT_OBJECT_0,
        System::Threading::{
            CreateEventW, OpenEventW, SetEvent, WaitForSingleObject, EVENT_MODIFY_STATE, INFINITE,
        },
    },
};

const REOPEN: *const u16 = w!("Local\\BlockHarbor.V4.400.ReopenWhilePlaying");

/// Another shortcut click should reveal the running client, even while the
/// data-directory lock is held. The signal has no payload or other commands.
pub(super) fn reveal_existing() -> bool {
    // SAFETY: REOPEN is a static, terminated string. The OS grants the
    // opening process only signal access to the named event in this session.
    unsafe {
        let handle = OpenEventW(EVENT_MODIFY_STATE, 0, REOPEN);
        if handle.is_null() {
            return false;
        }
        let event = OwnedHandle::from_raw_handle(handle);
        SetEvent(event.as_raw_handle()) != 0
    }
}

fn reopen_event() -> Option<OwnedHandle> {
    // SAFETY: default event ACL, non-inheritable. Transfer a non-null
    // handle to OwnedHandle exactly once and keep it while the session is active.
    unsafe {
        let event = CreateEventW(std::ptr::null(), 0, 0, REOPEN);
        (!event.is_null()).then(|| OwnedHandle::from_raw_handle(event))
    }
}

// A new launch invalidates pending UI work from a previous process. No timer
// in WebView2 is required to notice normal termination or a JVM crash.
static SESSION: AtomicU64 = AtomicU64::new(0);

pub(super) fn hide(window: &tauri::WebviewWindow) {
    if let Ok(hwnd) = window.hwnd() {
        crate::system::tray::hide(hwnd.0, crate::system::taskbar_attached(hwnd));
    } else {
        let _ = window.minimize();
    }
}

pub(super) fn restore(window: &tauri::WebviewWindow) {
    let ui = window.clone();
    let _ = window.run_on_main_thread(move || {
        if let Ok(hwnd) = ui.hwnd() {
            crate::system::tray::show(hwnd.0);
        }
    });
}

// A Steam lobby ID is a u64. Pass a decimal string to the WebView so even
// IDs above Number.MAX_SAFE_INTEGER keep their exact identity.
pub(super) fn present_invite(window: &tauri::WebviewWindow, lobby: u64) {
    let ui = window.clone();
    let _ = window.run_on_main_thread(move || {
        if let Ok(hwnd) = ui.hwnd() {
            crate::system::tray::present(hwnd.0);
            let _ = ui.eval(format!(
                "window.dispatchEvent(new CustomEvent('bh-invite-friends',{{detail:'{lobby}'}}))"
            ));
        }
    });
}

// The same shortcut must also work while parked in a lobby before launching
// Minecraft. The kernel event contains no command line or caller-supplied PID.
pub(super) fn listen(window: tauri::WebviewWindow) {
    if let Some(shortcut) = reopen_event() {
        let _ = std::thread::Builder::new()
            .name("launcher-reopen".into())
            .spawn(move || {
                // SAFETY: the worker owns the auto-reset event for its lifetime.
                while unsafe { WaitForSingleObject(shortcut.as_raw_handle(), INFINITE) }
                    == WAIT_OBJECT_0
                {
                    restore(&window);
                }
            });
    }
}

pub(super) fn watch(app: AppHandle, worker: Arc<Service>, id: String, auto_hide: bool) {
    let generation = SESSION.fetch_add(1, Ordering::AcqRel).wrapping_add(1);
    let _ = std::thread::Builder::new()
        .name("launcher-window".into())
        .spawn(move || {
            let Some(window) = app.get_webview_window("main") else {
                return;
            };
            let current = move || SESSION.load(Ordering::Acquire) == generation;
            let mut first = loop {
                if !current() {
                    return;
                }
                match worker.follow_game(&id, true) {
                    None => break None,
                    Some(false) => std::thread::sleep(Duration::from_millis(160)),
                    Some(true) => {
                        // Pin a verified live handle before hiding the window.
                        let Some(game) = worker.game_exit_handle(&id) else {
                            break None;
                        };
                        if auto_hide {
                            let ui = window.clone();
                            let _ = window.run_on_main_thread(move || {
                                if current() {
                                    hide(&ui);
                                }
                            });
                        }
                        break Some(game);
                    }
                }
            };
            // A newer launch owns restoration for *all* active builds, even
            // if its own game ended before opening a window. Never auto-hide
            // on behalf of an older game while draining surviving processes.
            while current() {
                let Some(game) = first.take().or_else(|| worker.remaining_game_exit_handle(&id))
                else {
                    break;
                };
                // SAFETY: this worker retains the handle for the entire wait.
                if unsafe { WaitForSingleObject(game.as_raw_handle(), INFINITE) } != WAIT_OBJECT_0 {
                    break;
                }
            }
            let ui = window.clone();
            let _ = window.run_on_main_thread(move || {
                if current()
                    && (crate::system::tray::is_parked() || ui.is_minimized().unwrap_or(false))
                {
                    if let Ok(hwnd) = ui.hwnd() {
                        crate::system::tray::show(hwnd.0);
                    }
                }
            });
        });
}

// If a Steam request owned the bridge when X was pressed, park immediately.
// Once it finishes, keep a real lobby alive. Only retry an ordinary idle
// close if the user has not reopened the launcher or started a new session.
pub(super) fn retry_close(window: tauri::WebviewWindow, worker: Arc<Service>) {
    let generation = SESSION.load(Ordering::Acquire);
    let ticket = crate::system::tray::ticket();
    let _ = std::thread::Builder::new()
        .name("launcher-close".into())
        .spawn(move || {
            if worker.wait_for_steam_room() {
                return;
            }
            let ui = window.clone();
            let _ = window.run_on_main_thread(move || {
                if crate::system::tray::is_parked()
                    && crate::system::tray::ticket() == ticket
                    && generation == SESSION.load(Ordering::Acquire)
                    && worker.tray_profile().is_none()
                    && !worker.data_write_busy()
                    && !worker.progress().running
                {
                    let _ = ui.close();
                }
            });
        });
}
