//! Native launch surface, available while WebView2 is still starting.
//! Uses the 3.0.1 geometry, alpha mask and non-activating tool window.
use std::{
    ptr::{null, null_mut},
    sync::atomic::{AtomicBool, AtomicUsize, Ordering},
    time::{Duration, Instant},
};
use windows_sys::{
    w,
    Win32::{Foundation::*, Graphics::Gdi::*, UI::WindowsAndMessaging::*},
};

// CreateIconFromResourceEx requires DWORD alignment; include_bytes! only
// guarantees alignment 1. Keep the native frames in aligned, static storage.
#[repr(C, align(4))]
struct Dib<const N: usize>([u8; N]);
macro_rules! frame {
    ($s:literal, $suffix:literal) => {{
        const DATA: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/", $s, $suffix));
        static ALIGNED: Dib<{ DATA.len() }> =
            Dib(*include_bytes!(concat!(env!("OUT_DIR"), "/", $s, $suffix)));
        &ALIGNED.0
    }};
}
macro_rules! frames {
    ($s:literal) => {
        [
            frame!($s, "-16.dib"),
            frame!($s, "-20.dib"),
            frame!($s, "-24.dib"),
            frame!($s, "-32.dib"),
            frame!($s, "-40.dib"),
            frame!($s, "-48.dib"),
            frame!($s, "-64.dib"),
            frame!($s, "-128.dib"),
        ]
    };
}
const EDGES: [i32; 8] = [16, 20, 24, 32, 40, 48, 64, 128];
const ART: [[&[u8]; EDGES.len()]; 4] = [
    frames!("winter"),
    frames!("spring"),
    frames!("summer"),
    frames!("autumn"),
];
static TRANSFER: AtomicBool = AtomicBool::new(false);
pub fn transferring(active: bool) {
    TRANSFER.store(active, Ordering::Release);
    wake();
}

static CURRENT: AtomicUsize = AtomicUsize::new(0);
static FINISHED: AtomicBool = AtomicBool::new(false);
static SHOWN: AtomicBool = AtomicBool::new(false);
static THREAD: std::sync::OnceLock<std::thread::Thread> = std::sync::OnceLock::new();
fn wake() {
    if let Some(thread) = THREAD.get() {
        thread.unpark();
    }
}
// Season and optional RGB are one atomic selection. The splash thread
// can never see a colour belonging to the previous selection.
pub fn chosen() -> usize {
    CURRENT.load(Ordering::Acquire) & 3
}
fn unpack(key: usize) -> Option<u32> {
    ((key >> 2) as u32).checked_sub(1)
}
pub(crate) fn logo() -> Option<u32> {
    unpack(CURRENT.load(Ordering::Acquire))
}
pub fn choose(name: &str, rgb: Option<u32>) -> usize {
    let index = bh_core::seasonal::current(name);
    let key = index | rgb.map_or(0, |c| ((c as usize) + 1) << 2);
    if CURRENT.swap(key, Ordering::AcqRel) != key {
        wake();
    }
    index
}

fn icon(key: usize, edge: i32) -> HICON {
    let rgb = unpack(key);
    let art = if rgb.is_some() { 0 } else { key & 3 };
    // Select the first frame large enough before resampling. The splash
    // also requests 100px, which uses the 128px frame.
    let slot = EDGES.partition_point(|&n| n < edge).min(EDGES.len() - 1);
    let blob = ART[art][slot];
    // As with the aligned static resources, provide DWORD alignment even
    // for a custom icon. The system copies this frame during creation.
    let mut storage;
    let frame = if let Some(color) = rgb {
        storage = vec![0u32; blob.len().div_ceil(4)];
        // SAFETY: exclusive, initialized storage of at least blob.len() bytes.
        let bytes = unsafe {
            std::slice::from_raw_parts_mut(storage.as_mut_ptr().cast::<u8>(), blob.len())
        };
        bytes.copy_from_slice(blob);
        bh_core::seasonal::color::tint_dib(bytes, color);
        &*bytes
    } else {
        blob
    };
    // SAFETY: a complete DIB frame from the packaged, validated ICO.
    unsafe {
        CreateIconFromResourceEx(
            frame.as_ptr(),
            frame.len() as u32,
            1,
            0x00030000,
            edge,
            edge,
            LR_DEFAULTCOLOR,
        )
    }
}

// WM_SETICON and the private window class retain raw HICONs. Keep the
// current colour plus two recent colours during reentrant shell messages.
// All changes after startup run on the one window thread. Never release
// class or framework handles returned by WM_SETICON.
struct Pair([usize; 2]);
impl Drop for Pair {
    fn drop(&mut self) {
        for handle in self.0.into_iter().filter(|&h| h != 0) {
            // SAFETY: these are only non-shared handles that we created.
            unsafe {
                DestroyIcon(handle as HICON);
            }
        }
    }
}
// Never evict the active window handles when Explorer requests other
// resolutions of the same icon. Retain three whole colour sets.
struct ColorIcons {
    rgb: u32,
    pairs: [Option<Pair>; EDGES.len()],
}
static CUSTOM: std::sync::Mutex<std::collections::VecDeque<ColorIcons>> =
    std::sync::Mutex::new(std::collections::VecDeque::new());

pub(crate) fn seasonal_handles(hwnd: HWND, requested: isize) -> [usize; 2] {
    use windows_sys::Win32::UI::HiDpi::GetDpiForWindow;
    static ICONS: [std::sync::OnceLock<[usize; 2]>; 4 * EDGES.len()] =
        [const { std::sync::OnceLock::new() }; 4 * EDGES.len()];
    // WM_GETICON may ask for another monitor's DPI. When it supplies zero,
    // use the launcher window's current monitor, also for class and tray icons.
    let dpi = if (48..=960).contains(&requested) {
        requested as u32
    } else {
        // SAFETY: this is the live launcher window. Zero falls back to 96 DPI.
        unsafe { GetDpiForWindow(hwnd) }.max(96)
    };
    let target = dpi.div_ceil(6) as i32; // 16px at 96 DPI
    let tier = EDGES.partition_point(|&n| n < target).min(EDGES.len() - 1);
    let small = EDGES[tier];
    let big = (2 * small).min(128);
    let make = |index| [icon(index, small) as usize, icon(index, big) as usize];
    let key = CURRENT.load(Ordering::Acquire);
    if let Some(color) = unpack(key) {
        let mut cache = CUSTOM.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(i) = cache.iter().position(|set| set.rgb == color) {
            cache.swap(0, i);
        } else {
            cache.push_front(ColorIcons {
                rgb: color,
                pairs: [const { None }; EDGES.len()],
            });
            cache.truncate(3);
        }
        let slot = &mut cache[0].pairs[tier];
        if let Some(pair) = slot {
            return pair.0;
        }
        let pair = Pair(make(key));
        if !pair.0.contains(&0) {
            let raw = pair.0;
            *slot = Some(pair);
            return raw;
        }
    }
    let index = key & 3;
    *ICONS[index * EDGES.len() + tier].get_or_init(|| make(index))
}

pub fn set_icons(hwnd: isize) {
    for (size, value) in seasonal_handles(hwnd as HWND, 0).into_iter().enumerate() {
        if value != 0 {
            // SAFETY: hwnd belongs to the main WebView. No cache lock across messages.
            unsafe {
                SendMessageW(hwnd as HWND, WM_SETICON, size, value as isize);
            }
        }
    }
}

fn premultiply(pixels: &mut [u32], width: usize) {
    let mask: Vec<_> = pixels.iter().map(|&v| v & 255).collect();
    for (i, p) in pixels.iter_mut().enumerate() {
        let ink = mask[i];
        let mut a = ink;
        if i > width && i + width + 1 < mask.len() {
            let edge = [
                i - width - 1,
                i - width,
                i - width + 1,
                i - 1,
                i + 1,
                i + width,
            ]
            .into_iter()
            .map(|j| mask[j])
            .max()
            .unwrap_or_default();
            a += (255 - a) * edge * 3 / (255 * 4);
        }
        *p = (a << 24) | (ink * 0x10101);
    }
}
const W: i32 = 320;
const H: i32 = 166;

unsafe fn paint(win: HWND, index: usize) -> bool {
    // SAFETY: the top-down 32-bit bitmap is selected into only this
    // thread's memory DC. Restore its previous objects before deleting it.
    unsafe {
        let dc = CreateCompatibleDC(null_mut());
        if dc.is_null() {
            return false;
        }
        let mut info = BITMAPINFO::default();
        info.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
        info.bmiHeader.biWidth = W;
        info.bmiHeader.biHeight = -H;
        info.bmiHeader.biPlanes = 1;
        info.bmiHeader.biBitCount = 32;
        let mut bits = null_mut();
        let image = CreateDIBSection(dc, &info, DIB_RGB_COLORS, &mut bits, null_mut(), 0);
        if image.is_null() || bits.is_null() {
            DeleteDC(dc);
            return false;
        }
        let original = SelectObject(dc, image);
        if original.is_null() {
            DeleteObject(image);
            DeleteDC(dc);
            return false;
        }
        let pixels = std::slice::from_raw_parts_mut(bits.cast::<u32>(), (W * H) as usize);
        pixels.fill(0);
        let importing = TRANSFER.load(Ordering::Acquire);
        let font = CreateFontW(if importing { 23 } else { 38 }, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 4, 0, w!("Segoe UI"));
        if !font.is_null() {
            let prev = SelectObject(dc, font);
            SetBkMode(dc, TRANSPARENT as i32);
            SetTextColor(dc, 0xffffff);
            let mut area = RECT {
                left: 0,
                top: 105,
                right: W,
                bottom: H,
            };
            DrawTextW(
                dc,
                if importing { w!("Перенос данных 3.x…") } else { w!("BlockHarbor") },
                -1,
                &mut area,
                DT_SINGLELINE | DT_CENTER | DT_VCENTER,
            );
            GdiFlush();
            SelectObject(dc, prev);
            DeleteObject(font);
        }
        premultiply(pixels, W as usize);
        let cube = icon(index, 100);
        if !cube.is_null() {
            DrawIconEx(dc, 110, 4, cube, 100, 100, 0, null_mut(), DI_NORMAL);
            DestroyIcon(cube);
        }
        let blend = BLENDFUNCTION {
            BlendOp: 0,
            BlendFlags: 0,
            SourceConstantAlpha: 255,
            AlphaFormat: 1,
        };
        let extent = SIZE { cx: W, cy: H };
        let ok = UpdateLayeredWindow(
            win,
            null_mut(),
            null(),
            &extent,
            dc,
            &POINT::default(),
            0,
            &blend,
            ULW_ALPHA,
        );
        SelectObject(dc, original);
        DeleteObject(image);
        DeleteDC(dc);
        ok != 0
    }
}
fn run() {
    THREAD.get_or_init(std::thread::current);
    // SAFETY: all window and GDI resources on this thread are private.
    unsafe {
        let mut pt = POINT::default();
        GetCursorPos(&mut pt);
        let mut mon = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        if GetMonitorInfoW(MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST), &mut mon) == 0 {
            return;
        }
        let r = mon.rcWork;
        let win = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW,
            w!("STATIC"),
            null(),
            WS_POPUP,
            (r.left + r.right - W) / 2,
            (r.top + r.bottom - H) / 2,
            W,
            H,
            null_mut(),
            null_mut(),
            null_mut(),
            null(),
        );
        if win.is_null() {
            return;
        }
        let mut season = CURRENT.load(Ordering::Acquire);
        if paint(win, season) && !FINISHED.load(Ordering::Acquire) {
            ShowWindow(win, SW_SHOWNOACTIVATE);
            crate::startup::splash_visible();
            let mut end = Instant::now() + Duration::from_secs(20);
            let mut transfer = false;
            while !FINISHED.load(Ordering::Acquire) {
                let importing = TRANSFER.load(Ordering::Acquire);
                if importing {
                    end = Instant::now() + Duration::from_secs(20);
                } else if Instant::now() >= end {
                    break;
                }
                let next = CURRENT.load(Ordering::Acquire);
                if next != season || transfer != importing {
                    transfer = importing;
                    paint(win, next);
                    season = next;
                }
                let mut msg = MSG::default();
                for _ in 0..32 {
                    if PeekMessageW(&mut msg, null_mut(), 0, 0, PM_REMOVE) == 0 {
                        break;
                    }
                    DispatchMessageW(&msg);
                }
                std::thread::park_timeout(Duration::from_millis(32));
            }
        }
        DestroyWindow(win);
    }
}

pub fn start() {
    let _ = std::thread::Builder::new()
        .name("bh-splash".into())
        .spawn(run);
}
pub fn dismiss() {
    FINISHED.store(true, Ordering::Release);
    wake();
}
pub fn reveal(window: tauri::WebviewWindow) {
    if SHOWN.swap(true, Ordering::AcqRel) {
        return;
    }
    if let Ok(hwnd) = window.hwnd() {
        set_icons(hwnd.0 as isize)
    }
    // A successfully dispatched show request alone does not establish
    // visibility. If Windows has not shown the HWND, allow a later retry.
    if window.show().is_ok() && window.is_visible().unwrap_or(false) {
        dismiss();
        let _ = window.set_focus();
        crate::startup::record(&window);
        crate::system::resume_shortcuts();
        // Process enumeration and signature validation are optional and
        // should not compete for I/O with the first visible frame.
        crate::steam_startup::background(window);
    } else {
        SHOWN.store(false, Ordering::Release);
    }
}
pub fn fallback(window: tauri::WebviewWindow) {
    let spare = window.clone();
    if std::thread::Builder::new()
        .name("bh-start-timeout".into())
        .spawn(move || {
            std::thread::sleep(Duration::from_secs(8));
            if !SHOWN.load(Ordering::Acquire) {
                reveal(window)
            }
        })
        .is_err()
    {
        reveal(spare);
        dismiss();
    }
}
