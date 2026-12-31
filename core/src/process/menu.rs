//! An automatic LAN lobby needs a one-time handoff from the game to the
//! launcher. A shared world keeps ticking while its own pause menu is open.
//! Never switch the foreground window to dispatch input. Only the already
//! focused game may receive the request.
#[cfg(windows)]
use windows_sys::Win32::{
    Foundation::HWND,
    Graphics::Gdi::{DeleteObject, GetBitmapBits, GetObjectW, BITMAP, HBITMAP},
    UI::{
        Input::KeyboardAndMouse::VK_ESCAPE,
        WindowsAndMessaging::{
            GetCursorInfo, GetForegroundWindow, GetGUIThreadInfo, GetIconInfo, IsIconic,
            SendMessageTimeoutW, CURSORINFO, CURSOR_SHOWING, GUITHREADINFO, HCURSOR, ICONINFO,
            SMTO_ABORTIFHUNG, SMTO_BLOCK, SMTO_ERRORONEXIT, WM_KEYDOWN, WM_KEYUP,
        },
    },
};

// Compare only actual pixels. DDB scan lines can include alignment padding.
// Refuse malformed dimensions and nonstandard formats instead of guessing.
fn solid(bits: &[u8], stride: usize, width: usize, value: u8) -> bool {
    width > 0
        && stride >= width
        && !bits.is_empty()
        && bits.len().is_multiple_of(stride)
        && bits
            .chunks_exact(stride)
            .all(|row| row[..width].iter().all(|&b| b == value))
}

#[cfg(windows)]
fn plane(bitmap: HBITMAP, mask: bool) -> bool {
    if bitmap.is_null() {
        return false;
    }
    let mut info = BITMAP::default();
    let size = size_of::<BITMAP>() as i32;
    // SAFETY: GetIconInfo produced the live bitmap; the out-buffer fits a BITMAP.
    if unsafe { GetObjectW(bitmap, size, (&raw mut info).cast()) } != size
        || info.bmPlanes != 1
        || !(1..=256).contains(&info.bmWidth)
        || !(1..=256).contains(&info.bmHeight)
        || !(1..=1024).contains(&info.bmWidthBytes)
        || !matches!((mask, info.bmBitsPixel), (true, 1) | (false, 24 | 32))
    {
        return false;
    }
    let stride = info.bmWidthBytes as usize;
    let width = (info.bmWidth as usize * usize::from(info.bmBitsPixel)).div_ceil(8);
    let len = info.bmHeight * info.bmWidthBytes;
    let mut bits = vec![0u8; len as usize];
    // SAFETY: len is in 1..=262144 and the output has precisely that capacity.
    (unsafe { GetBitmapBits(bitmap, len, bits.as_mut_ptr().cast()) == len })
        && solid(&bits, stride, width, if mask { 255 } else { 0 })
}

// LWJGL 2 uses a transparent colour cursor even while grabbing the mouse.
// Windows reports this cursor as showing. A fully transparent AND mask and
// black XOR plane distinguish it from the arrow used in existing menus.
#[cfg(windows)]
fn transparent(cursor: HCURSOR) -> bool {
    let mut icon = ICONINFO::default();
    // SAFETY: temporary copy of the cursor planes. Never read screen pixels.
    if cursor.is_null() || unsafe { GetIconInfo(cursor, &mut icon) } == 0 {
        return false;
    }
    let blank = icon.fIcon == 0 && plane(icon.hbmMask, true) && plane(icon.hbmColor, false);
    // SAFETY: both optional bitmap copies are owned by this call. The cursor
    // itself is borrowed from Windows and must never be destroyed.
    for bitmap in [icon.hbmMask, icon.hbmColor] {
        if !bitmap.is_null() {
            unsafe {
                DeleteObject(bitmap);
            }
        }
    }
    blank
}

#[cfg(windows)]
fn captured(hwnd: HWND) -> bool {
    let mut thread = GUITHREADINFO {
        cbSize: size_of::<GUITHREADINFO>() as u32,
        ..Default::default()
    };
    let mut cursor = CURSORINFO {
        cbSize: size_of::<CURSORINFO>() as u32,
        ..Default::default()
    };
    // SAFETY: the HWND belongs to the previously verified JVM. A missing
    // foreground queue, focus transition, touch suppression or unknown
    // cursor must never be interpreted as a request to close an open menu.
    unsafe {
        GetForegroundWindow() == hwnd
            && IsIconic(hwnd) == 0
            && GetGUIThreadInfo(0, &mut thread) != 0
            && thread.hwndActive == hwnd
            && thread.hwndFocus == hwnd
            && GetCursorInfo(&mut cursor) != 0
            && (cursor.flags == 0
                || (cursor.flags == CURSOR_SHOWING && transparent(cursor.hCursor)))
    }
}

fn handoff(captured: impl Fn() -> bool, escape: impl FnOnce() -> bool, wait: impl Fn()) {
    if !captured() {
        return;
    }
    // Catch an already pending user action or Alt+Tab before dispatch.
    wait();
    if !captured() || !escape() {
        return;
    }
    // A game often consumes window messages on the following tick. Wait
    // on the observer only, never on the launcher UI or under a Steam lock.
    // A slow mod must not trigger a second Escape that would close the menu.
    for _ in 0..15 {
        if !captured() {
            break;
        }
        wait();
    }
}

#[cfg(windows)]
pub(super) fn open(hwnd: HWND, same_game: impl Fn() -> bool) {
    // One Escape scan code, repeat count 1. On release, set the previous
    // state and transition bits. GLFW and LWJGL inspect the scan code.
    const DOWN: isize = 0x0001_0001;
    const UP: isize = 0xc001_0001u32 as isize;
    let send = |message, code| {
        // SAFETY: fixed, scalar, window-local messages only. Use a timeout
        // instead of queuing an action for a hung game to process much later.
        unsafe {
            SendMessageTimeoutW(
                hwnd,
                message,
                usize::from(VK_ESCAPE),
                code,
                SMTO_ABORTIFHUNG | SMTO_BLOCK | SMTO_ERRORONEXIT,
                75,
                std::ptr::null_mut(),
            ) != 0
        }
    };
    handoff(
        || same_game() && captured(hwnd),
        || {
            // SAFETY: read-only foreground check following the cursor probe.
            if !same_game() || unsafe { GetForegroundWindow() } != hwnd {
                return false;
            }
            let delivered = send(WM_KEYDOWN, DOWN);
            // If focus changed, still release only on the original game HWND.
            if same_game() {
                send(WM_KEYUP, UP);
            }
            delivered
        },
        || std::thread::sleep(std::time::Duration::from_millis(8)),
    );
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;

    #[test]
    fn transparent_legacy_cursor_planes_are_not_an_open_menu() {
        assert!(solid(&[255, 255, 0, 0, 255, 255, 1, 2], 4, 2, 255));
        assert!(solid(&[0; 16], 8, 8, 0));
        assert!(!solid(&[255, 254, 0, 0], 4, 2, 255));
        assert!(!solid(&[0, 1, 0, 0], 4, 4, 0));
        assert!(!solid(&[], 0, 0, 0));
        assert!(!solid(&[0; 7], 4, 3, 0));
        assert!(!solid(&[255; 8], 2, 3, 255));
    }

    fn simulate(until: usize, delivered: bool) -> (usize, usize) {
        let ticks = Cell::new(0);
        let presses = Cell::new(0);
        handoff(
            || ticks.get() < until,
            || {
                presses.set(presses.get() + 1);
                delivered
            },
            || ticks.set(ticks.get() + 1),
        );
        (presses.get(), ticks.get())
    }

    #[test]
    fn skip_an_existing_menu_and_focus_change_before_dispatch() {
        assert_eq!(simulate(0, true), (0, 0));
        assert_eq!(simulate(1, true), (0, 1));
    }

    #[test]
    fn release_before_raising_invites_without_retries_or_unbounded_waits() {
        assert_eq!(simulate(4, true), (1, 4));
        assert_eq!(simulate(usize::MAX, true), (1, 16));
        assert_eq!(simulate(usize::MAX, false), (1, 1));
    }
}
