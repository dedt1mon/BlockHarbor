//! Run with rustc --edition 2021 --test desktop/tests/r22_tray.rs.
//! Compile the production tray module against a small simulated Explorer.
//! This test never touches the real Windows notification area.
#![allow(non_snake_case, non_camel_case_types, dead_code, unused_imports)]
extern crate self as windows_sys;
use std::sync::Mutex;

#[macro_export]
macro_rules! w {
    ($msg:literal) => {
        $msg
    };
}
#[path = "../src/system/tray.rs"]
pub(crate) mod tray;
pub(crate) mod splash {
    pub fn seasonal_handles(_hwnd: usize, _dpi: isize) -> &'static [usize; 2] {
        &[4, 8]
    }
}
#[derive(Default)]
pub(crate) struct Shell {
    tray: bool,
    visible: bool,
    minimized: bool,
    focused: bool,
    topmost: bool,
    raises: usize,
    disabled: bool,
    occupied: bool,
    bound: bool,
    registrations: usize,
    releases: usize,
    fail: bool,
    adds: usize,
    changes: usize,
    deletes: usize,
}
pub(crate) static DESKTOP: Mutex<Shell> = Mutex::new(Shell {
    tray: false,
    visible: true,
    minimized: false,
    focused: false,
    topmost: false,
    raises: 0,
    disabled: false,
    occupied: false,
    bound: false,
    registrations: 0,
    releases: 0,
    fail: false,
    adds: 0,
    changes: 0,
    deletes: 0,
});
// Mirror the exact windows_sys names used in the native handler.
#[allow(clippy::upper_case_acronyms)]
pub mod Win32 {
    pub mod Foundation {
        pub type HWND = usize;
    }
    pub mod UI {
        pub mod Input {
            pub mod KeyboardAndMouse {
                use crate::DESKTOP;
                pub const MOD_NOREPEAT: u32 = 0x4000;
                pub const MOD_CONTROL: u32 = 2;
                pub const MOD_SHIFT: u32 = 4;
                pub const VK_B: u16 = 0x42;
                /// # Safety
                /// Call only with the simulated launcher handle.
                pub unsafe fn RegisterHotKey(
                    hwnd: usize,
                    id: i32,
                    modifiers: u32,
                    key: u32,
                ) -> i32 {
                    assert_eq!((hwnd, id, modifiers, key), (7, 0x424c, 0x4006, 0x42));
                    let mut s = DESKTOP.lock().unwrap();
                    assert!(!s.bound);
                    s.registrations += 1;
                    s.bound = !s.occupied;
                    i32::from(s.bound)
                }
                /// # Safety
                /// Call only with the simulated launcher handle.
                pub unsafe fn UnregisterHotKey(hwnd: usize, id: i32) -> i32 {
                    assert_eq!((hwnd, id), (7, 0x424c));
                    let mut s = DESKTOP.lock().unwrap();
                    assert!(s.bound);
                    s.bound = false;
                    s.releases += 1;
                    1
                }
                /// # Safety
                /// Call only with the simulated launcher handle.
                pub unsafe fn IsWindowEnabled(hwnd: usize) -> i32 {
                    assert_eq!(hwnd, 7);
                    i32::from(!DESKTOP.lock().unwrap().disabled)
                }
            }
        }
        pub mod WindowsAndMessaging {
            use crate::DESKTOP;
            pub type HICON = *mut u8;
            pub const SWP_NOMOVE: u32 = 2;
            pub const SWP_NOSIZE: u32 = 1;
            pub const SWP_NOOWNERZORDER: u32 = 0x200;
            pub const SWP_NOACTIVATE: u32 = 0x10;
            pub const HWND_TOPMOST: usize = usize::MAX;
            pub const HWND_NOTOPMOST: usize = usize::MAX - 1;
            /// # Safety
            /// The handle must be the simulated launcher.
            pub unsafe fn SetWindowPos(
                hwnd: usize,
                after: usize,
                x: i32,
                y: i32,
                w: i32,
                h: i32,
                flags: u32,
            ) -> i32 {
                assert_eq!((hwnd, x, y, w, h), (7, 0, 0, 0, 0));
                let mut s = DESKTOP.lock().unwrap();
                let raising = after == HWND_TOPMOST;
                assert!(raising || after == HWND_NOTOPMOST);
                assert_ne!(raising, s.topmost);
                assert_eq!(
                    flags,
                    SWP_NOMOVE
                        | SWP_NOSIZE
                        | SWP_NOOWNERZORDER
                        | if raising { 0 } else { SWP_NOACTIVATE }
                );
                s.topmost = raising;
                s.raises += usize::from(raising);
                1
            }
            pub const WM_DESTROY: u32 = 2;
            pub const WM_ACTIVATE: u32 = 6;
            pub const WM_HOTKEY: u32 = 0x312;
            /// # Safety
            /// Call only while holding the simulated shell lock.
            pub unsafe fn GetForegroundWindow() -> usize {
                if DESKTOP.lock().unwrap().focused {
                    7
                } else {
                    99
                }
            }
            pub const WM_SHOWWINDOW: u32 = 24;
            pub const WM_LBUTTONUP: u32 = 514;
            pub const WM_RBUTTONUP: u32 = 517;
            pub const WM_CONTEXTMENU: u32 = 123;
            pub const SW_HIDE: u32 = 0;
            pub const SW_MINIMIZE: u32 = 6;
            pub const SW_SHOW: u32 = 5;
            pub const SW_RESTORE: u32 = 9;
            /// # Safety
            /// Use only with the simulated shell while holding the fixture lock.
            pub unsafe fn RegisterWindowMessageW(name: &str) -> u32 {
                match name {
                    "TaskbarCreated" => 0xc001,
                    "BlockHarbor.V4.TrayClick" => 0xc002,
                    _ => panic!("unexpected message"),
                }
            }
            /// # Safety
            /// Use only with the simulated shell while holding the fixture lock.
            pub unsafe fn ShowWindow(hwnd: usize, mode: u32) {
                {
                    let mut s = DESKTOP.lock().unwrap();
                    s.visible = mode != SW_HIDE;
                    s.minimized = mode == SW_MINIMIZE;
                    s.focused = false;
                }
                crate::tray::event(hwnd, WM_SHOWWINDOW, usize::from(mode != SW_HIDE), 0);
            }
            /// # Safety
            /// Use only with the simulated shell while holding the fixture lock.
            pub unsafe fn SetForegroundWindow(_: usize) {
                DESKTOP.lock().unwrap().focused = true;
            }
            /// # Safety
            /// Use only with the simulated shell while holding the fixture lock.
            pub unsafe fn IsWindowVisible(_: usize) -> i32 {
                i32::from(DESKTOP.lock().unwrap().visible)
            }
            /// # Safety
            /// Use only with the simulated shell while holding the fixture lock.
            pub unsafe fn IsIconic(_: usize) -> i32 {
                i32::from(DESKTOP.lock().unwrap().minimized)
            }
        }
        pub mod Shell {
            use super::WindowsAndMessaging::HICON;
            use crate::DESKTOP;
            pub const NIF_MESSAGE: u32 = 1;
            pub const NIF_ICON: u32 = 2;
            pub const NIF_TIP: u32 = 4;
            pub const NIF_SHOWTIP: u32 = 128;
            pub const NIM_ADD: u32 = 0;
            pub const NIM_MODIFY: u32 = 1;
            pub const NIM_DELETE: u32 = 2;
            pub const NIM_SETVERSION: u32 = 4;
            pub const NOTIFYICON_VERSION_4: u32 = 4;
            pub const NIN_SELECT: u32 = 1024;
            #[derive(Default)]
            pub struct Extra {
                pub uVersion: u32,
            }
            #[derive(Default)]
            pub struct NOTIFYICONDATAW {
                pub cbSize: u32,
                pub hWnd: usize,
                pub uID: u32,
                pub uFlags: u32,
                pub uCallbackMessage: u32,
                pub hIcon: HICON,
                pub szTip: [u16; 32],
                pub Anonymous: Extra,
            }
            /// # Safety
            /// Use only with the simulated shell while holding the fixture lock.
            pub unsafe fn Shell_NotifyIconW(action: u32, data: &NOTIFYICONDATAW) -> i32 {
                assert_eq!(data.hWnd, 7);
                assert_eq!(data.uID, 0x42);
                assert_eq!(data.hIcon as usize, 4);
                assert_eq!(data.uCallbackMessage, 0xc002);
                let mut s = DESKTOP.lock().unwrap();
                if s.fail {
                    return 0;
                }
                match action {
                    NIM_ADD => {
                        assert!(!s.tray);
                        s.adds += 1;
                        s.tray = true;
                    }
                    NIM_MODIFY if !s.tray => return 0,
                    NIM_MODIFY => s.changes += 1,
                    NIM_SETVERSION => assert_eq!(data.Anonymous.uVersion, 4),
                    NIM_DELETE => {
                        s.tray = false;
                        s.deletes += 1;
                    }
                    _ => panic!("unexpected notify action"),
                }
                1
            }
        }
    }
}

// The production tray has one Explorer instance per process.
static SIMULATION: Mutex<()> = Mutex::new(());
pub(crate) fn start() -> std::sync::MutexGuard<'static, ()> {
    let guard = SIMULATION.lock().unwrap();
    *DESKTOP.lock().unwrap() = Shell {
        visible: true,
        ..Default::default()
    };
    guard
}

#[test]
fn tray_lifecycle() {
    let _guard = start();
    use Win32::UI::{Shell::NIN_SELECT, WindowsAndMessaging::*};
    fn check(visible: bool, minimized: bool, icon: bool) {
        let s = DESKTOP.lock().unwrap();
        assert_eq!((s.visible, s.minimized, s.tray), (visible, minimized, icon));
        assert_eq!(tray::is_parked(), icon);
    }
    tray::hide(7, true);
    let session = tray::ticket();
    tray::hide(7, true);
    check(false, false, true);
    assert_eq!(DESKTOP.lock().unwrap().adds, 1);
    tray::refresh(7);
    assert_eq!(DESKTOP.lock().unwrap().changes, 1);
    // Recreate after Explorer restart. A click for another icon has no effect.
    DESKTOP.lock().unwrap().tray = false;
    tray::event(7, 0xc001, 0, 0);
    assert_eq!(DESKTOP.lock().unwrap().adds, 2);
    tray::event(7, 0xc002, 0, ((0x43 << 16) | WM_LBUTTONUP) as isize);
    check(false, false, true);
    tray::event(7, 0xc002, 0, ((0x42 << 16) | WM_LBUTTONUP) as isize);
    check(true, false, false);
    assert!(DESKTOP.lock().unwrap().focused);
    tray::hide(7, true);
    assert_ne!(session, tray::ticket());
    tray::event(7, 0xc002, 0, ((0x42 << 16) | (NIN_SELECT + 1)) as isize);
    check(true, false, false);
    tray::hide(7, true);
    tray::event(7, 0xc002, 0x42, WM_LBUTTONUP as isize);
    check(true, false, false);
    // Automatic game exit and shortcut reuse the same native reveal.
    tray::hide(7, true);
    tray::show(7);
    check(true, false, false);
    tray::hide(7, false);
    check(true, true, false);
    tray::show(7);
    check(true, false, false);
    DESKTOP.lock().unwrap().fail = true;
    tray::hide(7, true);
    check(true, true, false);
    tray::show(7);
    check(true, false, false);
    DESKTOP.lock().unwrap().fail = false;
    tray::hide(7, true);
    tray::event(7, WM_DESTROY, 0, 0);
    check(false, false, false);
}

#[test]
fn launcher_hotkey_toggles_tray_without_close_or_focus_theft() {
    let _guard = start();
    use Win32::UI::WindowsAndMessaging::*;
    let hotkey = || tray::event(7, WM_HOTKEY, 0x424c, 0x420006);
    let state = || {
        let s = DESKTOP.lock().unwrap();
        (s.visible, s.minimized, s.focused, s.tray)
    };
    DESKTOP.lock().unwrap().visible = false;
    tray::bind_hotkey(7);
    assert!(hotkey());
    assert_eq!(state(), (false, false, false, false));
    DESKTOP.lock().unwrap().visible = true;
    assert!(!tray::event(7, WM_HOTKEY, 0x4248, 0x490006));
    assert!(!tray::event(7, WM_HOTKEY, 0x424c, 0x090004));
    assert_eq!(state(), (true, false, false, false));
    // Visible behind a game: bring it to front first.
    assert!(hotkey());
    assert_eq!(state(), (true, false, true, false));
    DESKTOP.lock().unwrap().disabled = true;
    assert!(hotkey());
    assert_eq!(state(), (true, false, true, false));
    DESKTOP.lock().unwrap().disabled = false;
    let before = tray::ticket();
    for _ in 0..24 {
        assert!(hotkey());
        assert_eq!(state(), (false, false, false, true));
        assert!(tray::event(7, WM_HOTKEY, 0x424c, 0x424006));
        assert_eq!(state(), (true, false, true, false));
    }
    assert_eq!(tray::ticket(), before.wrapping_add(24));
    // When Explorer is unavailable, minimize and restore the same window.
    DESKTOP.lock().unwrap().fail = true;
    assert!(hotkey());
    assert_eq!(state(), (true, true, false, false));
    assert!(hotkey());
    assert_eq!(state(), (true, false, true, false));
    DESKTOP.lock().unwrap().fail = false;
    tray::bind_hotkey(7);
    tray::event(7, WM_ACTIVATE, 1, 0);
    assert_eq!(DESKTOP.lock().unwrap().registrations, 1);
    tray::event(7, WM_DESTROY, 0, 0);
    assert_eq!(DESKTOP.lock().unwrap().releases, 1);
    assert!(!hotkey());
}

#[test]
fn shortcut_conflict_never_displaces_another_application() {
    let _guard = start();
    use Win32::UI::WindowsAndMessaging::*;
    DESKTOP.lock().unwrap().occupied = true;
    tray::bind_hotkey(7);
    assert!(!tray::event(7, WM_HOTKEY, 0x424c, 0x420006));
    tray::event(7, WM_DESTROY, 0, 0);
    assert_eq!(DESKTOP.lock().unwrap().releases, 0);
    tray::bind_hotkey(7);
    DESKTOP.lock().unwrap().occupied = false;
    tray::event(7, WM_ACTIVATE, 0, 0);
    assert!(!DESKTOP.lock().unwrap().bound);
    tray::event(7, WM_ACTIVATE, 1, 0);
    assert!(DESKTOP.lock().unwrap().bound);
    tray::hide(7, true);
    tray::event(7, WM_DESTROY, 0, 0);
    assert!(!DESKTOP.lock().unwrap().tray);
    assert_eq!(DESKTOP.lock().unwrap().releases, 1);
}

#[test]
fn opening_a_world_presents_the_picker_without_pinning_the_launcher() {
    let _guard = start();
    tray::hide(7, true);
    tray::present(7);
    let s = DESKTOP.lock().unwrap();
    assert!(s.visible && s.focused && !s.minimized && !s.topmost && !s.tray);
    assert_eq!(s.raises, 1);
}

#[test]
fn background_notifications_follow_real_tray_transitions() {
    let _guard = start();
    let calls = std::rc::Rc::new(std::cell::RefCell::new(Vec::new()));
    let events = calls.clone();
    tray::observe(move |hidden| events.borrow_mut().push(hidden));
    tray::hide(7, false);
    tray::show(7);
    assert!(calls.borrow().is_empty());
    for _ in 0..32 {
        tray::hide(7, true);
        tray::hide(7, true);
        tray::refresh(7);
        tray::show(7);
        tray::show(7);
    }
    assert_eq!(*calls.borrow(), [true, false].repeat(32));
}
