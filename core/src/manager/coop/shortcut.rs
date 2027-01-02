//! One optional Ctrl+Shift+I registration scoped to a tracked game JVM.
//! Windows delivers just WM_HOTKEY. No global hooks or input polling.
//! Each Steam room owns a different mailbox. Dropping it disarms the worker.
use super::*;
use std::sync::{Mutex, Weak};
type Mailbox = Mutex<Option<Instant>>;

#[derive(Default)]
pub(super) struct Shortcut(Option<Arc<Mailbox>>);

impl Shortcut {
    pub(super) fn for_host(endpoint: Option<Endpoint>) -> Self {
        let Some(pid) = endpoint
            .filter(|e| e.tracked)
            .and_then(|e| e.pid)
            .filter(|&n| n != 0)
        else {
            return Self::default();
        };
        Self::for_game(pid)
    }

    pub(super) fn for_game(pid: u32) -> Self {
        if pid == 0 { return Self::default(); }
        let mailbox = Arc::new(Mailbox::default());
        let weak = Arc::downgrade(&mailbox);
        let _ = std::thread::Builder::new()
            .name("steam-invite".into())
            .spawn(move || run(pid, weak));
        Self(Some(mailbox))
    }

    pub(super) fn take(&self) -> bool {
        self.0
            .as_ref()
            .and_then(|events| events.lock().ok()?.take())
            .is_some_and(|stamp| stamp.elapsed() < Duration::from_secs(3))
    }
}

#[cfg(windows)]
fn run(pid: u32, weak: Weak<Mailbox>) {
    use std::ptr::null_mut;
    use windows_sys::Win32::UI::{
        Input::KeyboardAndMouse::{
            RegisterHotKey, UnregisterHotKey, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT,
        },
        WindowsAndMessaging::{
            GetForegroundWindow, GetWindowThreadProcessId, PeekMessageW, MSG, PM_REMOVE, WM_HOTKEY,
        },
    };
    const ID: i32 = 0x4248;
    let foreground = || {
        let mut owner = 0;
        // SAFETY: Window is borrowed from User32, owner is a valid out parameter.
        unsafe {
            let window = GetForegroundWindow();
            !window.is_null() && GetWindowThreadProcessId(window, &mut owner) != 0 && owner == pid
        }
    };
    let mut registered = false;
    while weak.strong_count() != 0 {
        let focused = foreground();
        // SAFETY: NULL associates the registration and queue with this thread.
        // No window is subclassed. The only removed message is our own hotkey.
        unsafe {
            if focused && !registered {
                registered = RegisterHotKey(
                    null_mut(),
                    ID,
                    MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT,
                    u32::from(b'I'),
                ) != 0;
            } else if !focused && registered {
                UnregisterHotKey(null_mut(), ID);
                registered = false;
            }
            let mut message = MSG::default();
            while PeekMessageW(&mut message, null_mut(), WM_HOTKEY, WM_HOTKEY, PM_REMOVE) != 0 {
                if message.message == WM_HOTKEY
                    && message.wParam == ID as usize
                    && registered
                    && foreground()
                {
                    if let Some(mailbox) = weak.upgrade() {
                        if let Ok(mut events) = mailbox.lock() {
                            *events = Some(Instant::now());
                        }
                    }
                }
            }
        }
        std::thread::sleep(Duration::from_millis(if registered { 45 } else { 120 }));
    }
    if registered {
        // SAFETY: Release on the same thread, including on Steam disconnection.
        unsafe {
            UnregisterHotKey(null_mut(), ID);
        }
    }
}

#[cfg(not(windows))]
fn run(_: u32, _: Weak<Mailbox>) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_registration_for_dedicated_server_or_untracked_jvm() {
        assert!(Shortcut::for_game(0).0.is_none());
        assert!(Shortcut::for_host(None).0.is_none());
        let ep = Endpoint {
            pid: Some(123),
            port: 24000,
            tracked: false,
        };
        assert!(Shortcut::for_host(Some(ep)).0.is_none());
        assert!(Shortcut::for_host(Some(Endpoint {
            pid: None,
            tracked: true,
            ..ep
        }))
        .0
        .is_none());
    }

    #[test]
    fn one_fresh_request_per_room() {
        let mailbox = Arc::new(Mailbox::default());
        let worker = Arc::downgrade(&mailbox);
        let room = Shortcut(Some(mailbox.clone()));
        *mailbox.lock().unwrap() = Instant::now().checked_sub(Duration::from_secs(4));
        assert!(!room.take());
        *mailbox.lock().unwrap() = Some(Instant::now());
        assert!(room.take());
        assert!(!room.take());
        *mailbox.lock().unwrap() = Some(Instant::now());
        drop(mailbox);
        drop(room);
        assert!(worker.upgrade().is_none());
        assert!(!Shortcut::default().take());
    }
}
