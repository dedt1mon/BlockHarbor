//! The single launcher HWND owns one temporary notification icon. All calls
//! are serialized on its UI thread, including Explorer restart notifications.
use std::sync::{
    atomic::{AtomicBool, AtomicU64, Ordering},
    OnceLock,
};
use windows_sys::{
    w,
    Win32::{
        Foundation::HWND,
        UI::{
            Input::KeyboardAndMouse::{
                IsWindowEnabled, RegisterHotKey, UnregisterHotKey, MOD_CONTROL, MOD_NOREPEAT,
                MOD_SHIFT, VK_B,
            },
            Shell::*,
            WindowsAndMessaging::*,
        },
    },
};
/// X must not even try to close the Steam pipe when a JVM is alive.
/// Defer a busy Steam bridge without blocking the window thread.
#[derive(PartialEq, Eq, Debug)]
pub(crate) enum Close {
    Exit,
    Park,
    Defer,
    Migration,
    Busy,
}

pub(crate) fn close_request(
    playing: bool,
    migrating: impl FnOnce() -> bool,
    running: impl FnOnce() -> bool,
    try_close_steam: impl FnOnce() -> Option<bool>,
) -> Close {
    if playing {
        Close::Park
    } else if migrating() {
        Close::Migration
    } else if running() {
        Close::Busy
    } else {
        match try_close_steam() {
            Some(true) => Close::Exit,
            Some(false) => Close::Park,
            None => Close::Defer,
        }
    }
}

// Native state, not keyboard focus, is authoritative. Use the window's STA
// so the controller, memory hint and renderer event see the same transitions.
thread_local! {
    static OBSERVER:std::cell::OnceCell<Box<dyn Fn(bool)>>=const{std::cell::OnceCell::new()};
}
pub(crate) fn observe(f: impl Fn(bool) + 'static) {
    OBSERVER.with(|observer| {
        let _ = observer.set(Box::new(f));
    });
}
fn report(parked: bool) {
    OBSERVER.with(|observer| {
        if let Some(f) = observer.get() {
            f(parked);
        }
    });
}

const ID: u32 = 0x42;
static VISIBLE: AtomicBool = AtomicBool::new(false);
static TICKET: AtomicU64 = AtomicU64::new(0);
pub(crate) fn ticket() -> u64 {
    TICKET.load(Ordering::Acquire)
}
static CLICK: OnceLock<u32> = OnceLock::new();
static RESTART: OnceLock<u32> = OnceLock::new();

// Ctrl+Shift+B belongs to this HWND. Keep Steam's Shift+Tab overlay and
// the separate Ctrl+Shift+I invitation shortcut available to the game.
const HOTKEY: i32 = 0x424c;
const MODS: u32 = MOD_CONTROL | MOD_SHIFT;
static BOUND: AtomicBool = AtomicBool::new(false);

pub(crate) fn bind_hotkey(hwnd: HWND) {
    if !BOUND.load(Ordering::Acquire) {
        // SAFETY: the sole launcher window and this call share the UI thread.
        // If another app owns the combination, leave its registration alone.
        let ok = unsafe { RegisterHotKey(hwnd, HOTKEY, MODS | MOD_NOREPEAT, VK_B.into()) };
        BOUND.store(ok != 0, Ordering::Release);
    }
}

fn toggle(hwnd: HWND) {
    // SAFETY: called from the owner's live window procedure. Only compare
    // the foreground handle, never manipulate another app's window.
    unsafe {
        if IsWindowEnabled(hwnd) == 0 {
            return; // A native file picker or another modal window owns input.
        }
        if is_parked() || IsIconic(hwnd) != 0 {
            show(hwnd);
        } else if IsWindowVisible(hwnd) != 0 {
            // A still-hidden startup window must wait for the WebView.
            if GetForegroundWindow() == hwnd {
                hide(hwnd, true);
            } else {
                show(hwnd);
            }
        }
    }
}

fn publish(hwnd: HWND, operation: u32) -> bool {
    // SAFETY: two constant, terminated message names. Only handle the
    // callback on the launcher subclass; neither message carries pointers.
    let message = *CLICK
        .get_or_init(|| unsafe { RegisterWindowMessageW(w!("BlockHarbor.V4.TrayClick")) });
    RESTART.get_or_init(|| unsafe { RegisterWindowMessageW(w!("TaskbarCreated")) });
    let icon = crate::splash::seasonal_handles(hwnd, 0)[0] as HICON;
    if message == 0 || icon.is_null() {
        return false;
    }
    let mut data = NOTIFYICONDATAW {
        cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
        hWnd: hwnd,
        uID: ID,
        uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP,
        uCallbackMessage: message,
        hIcon: icon,
        ..Default::default()
    };
    for (dst, ch) in data
        .szTip
        .iter_mut()
        .zip("BlockHarbor 4".encode_utf16())
    {
        *dst = ch;
    }
    // SAFETY: the active pair of icons is retained for the notification.
    // The shell copies the icon and never takes ownership of its handle.
    unsafe {
        if Shell_NotifyIconW(operation, &data) == 0 {
            return false;
        }
        if operation == NIM_ADD {
            data.Anonymous.uVersion = NOTIFYICON_VERSION_4;
            Shell_NotifyIconW(NIM_SETVERSION, &data);
        }
    }
    true
}

fn remove(hwnd: HWND) {
    if VISIBLE.swap(false, Ordering::AcqRel) {
        publish(hwnd, NIM_DELETE);
        report(false);
    }
}

pub(crate) fn refresh(hwnd: HWND) {
    if VISIBLE.load(Ordering::Acquire) && !publish(hwnd, NIM_MODIFY) && !publish(hwnd, NIM_ADD) {
        // Do not leave a hidden client without a way back when Explorer fails.
        show(hwnd);
    }
}

pub(crate) fn is_parked() -> bool {
    VISIBLE.load(Ordering::Acquire)
}

pub(crate) fn hide(hwnd: HWND, attached: bool) {
    if VISIBLE.load(Ordering::Acquire) {
        return;
    }
    let ready = attached && publish(hwnd, NIM_ADD);
    TICKET.fetch_add(1, Ordering::AcqRel);
    VISIBLE.store(ready, Ordering::Release);
    // SAFETY: this runs on the main window's thread. Fall back to the
    // ordinary taskbar if there is no shell or if subclass setup failed.
    unsafe {
        ShowWindow(hwnd, if ready { SW_HIDE } else { SW_MINIMIZE });
        if ready && IsWindowVisible(hwnd) != 0 {
            remove(hwnd);
        } else if ready && is_parked() {
            report(true);
        }
    }
}

pub(crate) fn show(hwnd: HWND) {
    // SAFETY: input is always the launcher's own live HWND. SW_SHOW
    // preserves a maximized window; restore a minimized window separately.
    unsafe {
        ShowWindow(
            hwnd,
            if IsIconic(hwnd) != 0 {
                SW_RESTORE
            } else {
                SW_SHOW
            },
        );
        if IsWindowVisible(hwnd) != 0 {
            remove(hwnd);
            SetForegroundWindow(hwnd);
        }
    }
}

pub(crate) fn present(hwnd: HWND) {
    show(hwnd);
    // SAFETY: live launcher HWND on its UI thread. Raise it above a borderless
    // game just for this transition, without changing its size or position.
    unsafe {
        let flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOOWNERZORDER;
        if IsWindowVisible(hwnd) != 0 && SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags) != 0 {
            SetForegroundWindow(hwnd);
            SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags | SWP_NOACTIVATE);
        }
    }
}

pub(crate) fn event(hwnd: HWND, msg: u32, w: usize, l: isize) -> bool {
    // Handle hotkeys and lifetime messages even when the tray icon is absent.
    if msg == WM_HOTKEY && w == HOTKEY as usize && BOUND.load(Ordering::Acquire) {
        let key = (u32::from(VK_B) << 16) | MODS;
        if (l as u32 & !MOD_NOREPEAT) == key {
            toggle(hwnd);
            return true;
        }
    } else if msg == WM_DESTROY && BOUND.swap(false, Ordering::AcqRel) {
        // SAFETY: this HWND successfully registered the binding on this thread.
        unsafe {
            UnregisterHotKey(hwnd, HOTKEY);
        }
    } else if msg == WM_ACTIVATE && w & 0xffff != 0 {
        // Retry a previously occupied key only when the launcher is activated.
        bind_hotkey(hwnd);
    }
    if !VISIBLE.load(Ordering::Acquire) {
        return false;
    }
    if msg == WM_DESTROY {
        if VISIBLE.swap(false, Ordering::AcqRel) {
            publish(hwnd, NIM_DELETE);
        }
    } else if msg == WM_SHOWWINDOW && w != 0 {
        remove(hwnd);
    } else if msg != 0 && RESTART.get() == Some(&msg) {
        refresh(hwnd);
    } else if msg != 0 && CLICK.get() == Some(&msg) {
        // Version 4 puts the icon id in HIWORD(lParam), older Explorer
        // uses wParam. Support keyboard activation as well as a single click.
        let id = (l as u32) >> 16;
        let code = (l as u32) & 0xffff;
        if (id == ID || (id == 0 && w == ID as usize))
            && (matches!(
                code,
                WM_LBUTTONUP | WM_RBUTTONUP | WM_CONTEXTMENU | NIN_SELECT
            ) || code == NIN_SELECT + 1)
        {
            show(hwnd);
        }
        return true;
    }
    false
}
