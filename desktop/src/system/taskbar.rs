//! WM_SETICON alone does not control the icon for a pinned taskbar group.
//! Publish a verified relaunch icon and a matching identity on our own
//! window and links. A change of season must never create a second group.
use std::{
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        OnceLock, RwLock,
    },
};
use windows::Win32::{
    Foundation::{HWND, PROPERTYKEY},
    Storage::EnhancedStorage::{
        PKEY_AppUserModel_ID as ID, PKEY_AppUserModel_RelaunchCommand as COMMAND,
        PKEY_AppUserModel_RelaunchDisplayNameResource as NAME,
        PKEY_AppUserModel_RelaunchIconResource as ICON,
    },
    System::{
        Com::StructuredStorage::{PropVariantChangeType, PROPVARIANT, PVCHF_DEFAULT},
        Variant::VT_LPWSTR,
    },
    UI::Shell::PropertiesSystem::{IPropertyStore, SHGetPropertyStoreForWindow},
};
use windows_sys::Win32::UI::{
    Shell::{DefSubclassProc, GetWindowSubclass, RemoveWindowSubclass, SetWindowSubclass},
    WindowsAndMessaging::{
        GetClassNameW, RegisterWindowMessageW, SetClassLongPtrW, GCLP_HICON, GCLP_HICONSM,
        ICON_BIG, ICON_SMALL, ICON_SMALL2, WM_DESTROY, WM_DPICHANGED, WM_GETICON, WM_SETICON,
    },
};

pub(super) const INSTALLED: &str = "dev.dedtimon.blockharbor.v4";
pub(super) const PORTABLE: &str = "dev.dedtimon.blockharbor.v4.portable";

// Resource group IDs come from the build that produced this very PE.
// A negative resource index references the ID, not the order in the PE.
const GROUPS: [i32; 4] = include!(concat!(env!("OUT_DIR"), "/season-groups.rs"));
static LIVE: OnceLock<Live> = OnceLock::new();
static BUTTON: OnceLock<u32> = OnceLock::new();
static RETRY_PIN: AtomicBool = AtomicBool::new(false);
static REDRAW: OnceLock<u32> = OnceLock::new();

struct Live {
    target: PathBuf,
    id: &'static str,
    icons: [String; 4],
    links: RwLock<[Option<String>; 4]>,
    custom: RwLock<Option<(u32, String)>>,
}

pub(super) fn configure(installed: Option<PathBuf>) -> &'static str {
    let id = if installed.is_some() {
        INSTALLED
    } else {
        PORTABLE
    };
    if let Ok(exe) = std::env::current_exe() {
        if let Some(path) = exe.to_str() {
            let icons = GROUPS.map(|group| format!("{path},-{group}"));
            let _ = LIVE.set(Live {
                target: installed.unwrap_or(exe),
                id,
                icons,
                links: RwLock::new(Default::default()),
                custom: RwLock::new(None),
            });
        }
    }
    id
}

pub(super) fn installed_directory() -> Option<&'static Path> {
    LIVE.get()
        .filter(|live| live.id == INSTALLED)?
        .target
        .parent()
}

impl Live {
    fn resource(&self, index: usize) -> String {
        self.links.read().unwrap_or_else(|e| e.into_inner())[index]
            .clone()
            .unwrap_or_else(|| self.icons[index].clone())
    }
}

// No IO under these locks. The worker provides an already verified
// standalone resource, matching the corresponding .lnk file.
pub(super) fn selected_link(index: usize, color: Option<u32>, resource: &Path) {
    if let Some(live) = LIVE.get() {
        if let Some(rgb) = color {
            *live.custom.write().unwrap_or_else(|e| e.into_inner()) =
                resource.to_str().map(|p| (rgb, format!("{p},0")));
            return;
        }
        let verified = resource
            .file_name()
            .filter(|name| *name == bh_core::seasonal::LINK_ICONS[index])
            .and_then(|_| resource.to_str())
            .map(|path| format!("{path},0"));
        live.links.write().unwrap_or_else(|e| e.into_inner())[index] = verified;
    }
}

pub(super) fn embedded(index: i32) -> bool {
    // A pin created by Explorer may use a zero-based resource ordinal
    // or a negative numeric ID. The caller also checks the exact EXE.
    index == -32512
        || (1..=GROUPS.len() as i32).contains(&index)
        || index.checked_neg().is_some_and(|n| GROUPS.contains(&n))
}

fn set(store: &IPropertyStore, key: &PROPERTYKEY, text: &str) -> windows::core::Result<()> {
    // The shell expects VT_LPWSTR. PROPVARIANT::from(&str) builds VT_BSTR.
    // SAFETY: both variants live across the calls. The Rust wrappers release
    // their allocations after SetValue has copied the property.
    unsafe {
        let mut value = PROPVARIANT::default();
        PropVariantChangeType(
            &mut value,
            &PROPVARIANT::from(text),
            PVCHF_DEFAULT,
            VT_LPWSTR,
        )?;
        store.SetValue(key, &value)
    }
}

/// Repair missing or stale launcher identities. Explorer can make an existing AppID
/// read-only. Never invalidate a successful IShellLink icon change on that
/// account, and never overwrite another application's grouping.
pub(super) fn link_id(store: &IPropertyStore, id: &str) -> Option<bool> {
    // SAFETY: store was obtained from our loaded, validated IShellLink.
    let previous = unsafe { store.GetValue(&ID) }.ok()?;
    if !previous.is_empty() {
        let old = previous.to_string();
        if old == id {
            return Some(false);
        }
        // An earlier build may have run from this path before setup
        // completed. Only repair the other identity owned by this app.
        if !matches!(old.as_str(), INSTALLED | PORTABLE) || !matches!(id, INSTALLED | PORTABLE) {
            return None;
        }
    }
    set(store, &ID, id).ok()?;
    Some(true)
}

/// Pins copied from the running window may also carry its old relaunch
/// resource in the property store. Never add one to a plain shortcut, or
/// replace a user-selected/custom resource.
pub(super) fn pin_icon(
    store: &IPropertyStore,
    resource: &Path,
    owned: impl FnOnce(&Path, i32) -> bool,
) -> Option<bool> {
    // SAFETY: store belongs to the validated shell link.
    let previous = unsafe { store.GetValue(&ICON) }.ok()?;
    if previous.is_empty() {
        return Some(false);
    }
    let old = previous.to_string();
    let (path, index) = link_resource(&old)?;
    if (path == resource && index == 0) || !owned(path, index) {
        return Some(false);
    }
    set(store, &ICON, &format!("{},0", resource.to_str()?)).ok()?;
    Some(true)
}

fn link_resource(value: &str) -> Option<(&Path, i32)> {
    let (file, index) = value.rsplit_once(',')?;
    let raw = index.trim();
    let index = raw.parse::<i32>().ok()?;
    if index.to_string() != raw || (index != 0 && !embedded(index)) {
        return None;
    }
    let file = file.trim();
    let file = match file.strip_prefix('"') {
        Some(quoted) => quoted.strip_suffix('"')?,
        None => file,
    };
    (!file.is_empty() && !file.contains('"')).then(|| (Path::new(file), index))
}

pub(crate) fn attach(hwnd: HWND) {
    if !attached(hwnd) {
        // SAFETY: only the live window supplied by Tauri on its UI thread.
        unsafe {
            BUTTON.get_or_init(|| RegisterWindowMessageW(windows_sys::w!("TaskbarButtonCreated")));
            REDRAW.get_or_init(|| {
                RegisterWindowMessageW(windows_sys::w!("BlockHarbor.V4.IconReady"))
            });
            if SetWindowSubclass(hwnd.0, Some(cleanup), 1, 0) == 0 {
                // Don't make both icon slots depend on subclass support.
                handles(hwnd);
                return;
            }
        }
    }
    super::caption::exclude_buttons(hwnd.0);
    // WM_HOTKEY and registration teardown require the live subclass.
    super::tray::bind_hotkey(hwnd.0);
    // Install the real handles while still hidden. The first taskbar button
    // may be created before the renderer has acknowledged the initial state.
    paint(hwnd);
}

pub(crate) fn attached(hwnd: HWND) -> bool {
    let mut data = 0;
    // SAFETY: called on the owner thread; only our own live window qualifies.
    unsafe { GetWindowSubclass(hwnd.0, Some(cleanup), 1, &mut data) != 0 }
}

pub(super) fn handles(hwnd: HWND) {
    // Some shell views read the class fallback directly. Only write the
    // private class of this launcher, never a shared WebView2/system class.
    let mut name = [0u16; 64];
    // SAFETY: called synchronously by this HWND's owner, with a fixed buffer.
    // The active pair remains retained while the window is using it.
    unsafe {
        let n = GetClassNameW(hwnd.0, name.as_mut_ptr(), name.len() as i32);
        if n > 0
            && name[..n as usize]
                .iter()
                .copied()
                .eq(super::LAUNCHER_CLASS.encode_utf16())
        {
            let [small, big] = crate::splash::seasonal_handles(hwnd.0, 0);
            if small != 0 && big != 0 {
                SetClassLongPtrW(hwnd.0, GCLP_HICON, big as isize);
                SetClassLongPtrW(hwnd.0, GCLP_HICONSM, small as isize);
            }
        }
    }
    crate::splash::set_icons(hwnd.0 as isize);
}

pub(super) fn paint(hwnd: HWND) -> bool {
    if !attached(hwnd) {
        return false;
    }
    handles(hwnd);
    let Some(live) = LIVE.get() else {
        return false;
    };
    let selected = crate::splash::chosen();
    let location = if let Some(rgb) = crate::splash::logo() {
        // Do not republish the old season between applying new HICONs and
        // the worker publishing the immutable file for this exact colour.
        let verified = live.custom.read().unwrap_or_else(|e| e.into_inner());
        let Some((_, location)) = verified.as_ref().filter(|(color, _)| *color == rgb) else {
            return false;
        };
        location.clone()
    } else {
        live.resource(selected)
    };
    // Release the RwLock before entering COM, which may pump messages.
    update(hwnd, &live.target, &location, live.id).is_some()
        || (crate::splash::logo().is_none()
            && location != live.icons[selected]
            && update(hwnd, &live.target, &live.icons[selected], live.id).is_some())
}

pub(super) fn window_matches(hwnd: HWND) -> bool {
    use windows_sys::Win32::UI::WindowsAndMessaging::SendMessageW;
    if !attached(hwnd) {
        return false;
    }
    // SAFETY: the subclass belongs to this live UI-thread HWND.
    crate::splash::seasonal_handles(hwnd.0, 0)
        .iter()
        .enumerate()
        .all(|(slot, &icon)| {
            icon != 0 && unsafe { SendMessageW(hwnd.0, WM_GETICON, slot, 0) } as usize == icon
        })
}

/// A pinned group's image can survive WM_SETICON. After saving the real
/// pin, have Explorer re-read the running window once. DeleteTab applies to
/// this temporary HWND registration only, never to the pin or shortcut.
/// Unpinned windows keep their position. No activation or show/hide cycle.
pub(super) fn refresh_pin(hwnd: HWND) {
    RETRY_PIN.store(true, Ordering::Release);
    flush_pin(hwnd);
}

fn flush_pin(hwnd: HWND) {
    use windows::Win32::{
        System::Com::{CoCreateInstance, CLSCTX_INPROC_SERVER},
        UI::Shell::{ITaskbarList, TaskbarList},
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::IsWindowVisible;
    // SAFETY: all calls stay in the owning STA. Recheck after COM calls
    // which can pump messages, and keep a matching AddTab after DeleteTab.
    unsafe {
        if !attached(hwnd) || IsWindowVisible(hwnd.0) == 0 {
            return;
        }
        let Ok(list): windows::core::Result<ITaskbarList> =
            CoCreateInstance(&TaskbarList, None, CLSCTX_INPROC_SERVER)
        else {
            return;
        };
        if list.HrInit().is_err() || !attached(hwnd) || IsWindowVisible(hwnd.0) == 0 {
            return;
        }
        // A hidden window keeps the request until its next show. Clear
        // before DeleteTab so nested TaskbarButtonCreated cannot recurse.
        if !RETRY_PIN.swap(false, Ordering::AcqRel) {
            return;
        }
        if list.DeleteTab(hwnd).is_err() {
            RETRY_PIN.store(true, Ordering::Release);
            return;
        }
        if attached(hwnd) {
            if list.AddTab(hwnd).is_err() && attached(hwnd) {
                // Explorer may have restarted between the two calls.
                if let Ok(next) =
                    CoCreateInstance::<_, ITaskbarList>(&TaskbarList, None, CLSCTX_INPROC_SERVER)
                {
                    if next.HrInit().is_ok() && attached(hwnd) {
                        let _ = next.AddTab(hwnd);
                    }
                }
            }
            if attached(hwnd) {
                handles(hwnd);
            }
        }
    }
}

// The app draws all three buttons in WebView2. On a frameless HWND the
// default frame can still report a caption button just above the client.
// Reject only the duplicate native button codes. In particular HTTOP,
// HTTOPRIGHT, HTCAPTION and native system menu actions remain untouched.
fn single_caption_hit(raw: isize, maximized: bool) -> isize {
    use windows_sys::Win32::UI::WindowsAndMessaging::*;
    if raw == HTCLOSE as isize || raw == HTMINBUTTON as isize || raw == HTMAXBUTTON as isize {
        if maximized { HTCLIENT as isize } else { HTTOP as isize }
    } else {
        raw
    }
}

#[cfg(test)]
#[test]
fn preserve_native_resizing_drag_and_system_menu() {
    use windows_sys::Win32::UI::WindowsAndMessaging::*;
    for zoom in [false, true] {
        for code in [HTMINBUTTON, HTMAXBUTTON, HTCLOSE] {
            assert_eq!(single_caption_hit(code as isize, zoom),
                (if zoom { HTCLIENT } else { HTTOP }) as isize);
        }
        for code in [HTCAPTION, HTSYSMENU, HTTOPRIGHT, HTBOTTOM, HTRIGHT, HTTOP, HTCLIENT] {
            assert_eq!(single_caption_hit(code as isize, zoom), code as isize);
        }
        assert_eq!(single_caption_hit(-1, zoom), -1);
    }
}

unsafe extern "system" fn cleanup(
    hwnd: windows_sys::Win32::Foundation::HWND,
    msg: u32,
    w: usize,
    l: isize,
    tag: usize,
    _: usize,
) -> isize {
    use windows_sys::Win32::UI::WindowsAndMessaging::{HTCLIENT, WM_NCHITTEST, WM_SIZE, WM_SHOWWINDOW};
    if msg == WM_NCHITTEST {
        // Do not ask DefWindowProc to track an invisible system button
        // behind the WebView. The HTML click listener is the only sender.
        if super::caption::owns_point(hwnd, l) { return HTCLIENT as isize; }
        // SAFETY: the callback is synchronous on the subclassed window thread.
        let hit = unsafe { DefSubclassProc(hwnd, msg, w, l) };
        return single_caption_hit(hit, unsafe {
            windows_sys::Win32::UI::WindowsAndMessaging::IsZoomed(hwnd) != 0
        });
    }
    // Also discard already queued native caption hover/button messages.
    // Leave WM_SYSCOMMAND, drag, real resize hits and system keys alone.
    if super::caption::duplicate_message(msg, w) { return 0; }
    if super::tray::event(hwnd, msg, w, l) {
        return 0;
    }
    // The window toolkit can set its compiled-in icon again on a DPI
    // change, minimize or restore. Answer all shell icon queries directly,
    // including ICON_SMALL2, which has no corresponding WM_SETICON slot.
    if msg == WM_GETICON && matches!(w as u32, ICON_SMALL | ICON_SMALL2 | ICON_BIG) {
        let h = crate::splash::seasonal_handles(hwnd, l)[usize::from(w as u32 == ICON_BIG)];
        if h != 0 {
            return h as isize;
        }
    }
    // Explorer can use the actual handles installed by DefWindowProc even
    // when WM_GETICON is serviced by a subclass. A delayed toolkit write
    // must not put the build-time icon back in either slot.
    if msg == WM_SETICON && matches!(w as u32, ICON_SMALL | ICON_BIG) {
        let h = crate::splash::seasonal_handles(hwnd, 0)[usize::from(w as u32 == ICON_BIG)];
        if h != 0 {
            // SAFETY: the selected HICON remains retained during this call. Preserve
            // WM_SETICON's result and the remaining subclass chain.
            return unsafe { DefSubclassProc(hwnd, msg, w, h as isize) };
        }
    }
    if msg != 0 && REDRAW.get() == Some(&msg) {
        if RETRY_PIN.load(Ordering::Acquire) && attached(HWND(hwnd)) {
            flush_pin(HWND(hwnd));
        }
        return 0;
    }
    let showing = (msg == windows_sys::Win32::UI::WindowsAndMessaging::WM_SHOWWINDOW && w != 0)
        || (msg != 0 && BUTTON.get() == Some(&msg));
    if showing && RETRY_PIN.load(Ordering::Acquire) {
        if let Some(&code) = REDRAW.get().filter(|&&n| n != 0) {
            // SAFETY: defer until the window actually becomes visible.
            unsafe {
                windows_sys::Win32::UI::WindowsAndMessaging::PostMessageW(hwnd, code, 0, 0);
            }
        }
    }
    if msg == WM_SIZE || (msg == WM_SHOWWINDOW && w != 0) {
        // Tauri recomputes the transparent resize HWND inside its handler.
        let result = unsafe { DefSubclassProc(hwnd, msg, w, l) };
        if attached(HWND(hwnd)) { super::caption::exclude_buttons(hwnd); }
        return result;
    }
    if msg == WM_DPICHANGED || (msg != 0 && BUTTON.get() == Some(&msg)) {
        // Let Tao finish handling a monitor or Explorer restart first.
        // Replaying AppUserModelID here may itself recreate the button.
        // SAFETY: forward the exact callback arguments before revalidating.
        let result = unsafe { DefSubclassProc(hwnd, msg, w, l) };
        if attached(HWND(hwnd)) {
            if msg == WM_DPICHANGED { super::caption::exclude_buttons(hwnd); }
            handles(HWND(hwnd));
        }
        return result;
    }
    if msg == WM_DESTROY {
        // SAFETY: remove the subclass before clearing properties. No delayed
        // completion may write to a dying window or a subsequently reused HWND.
        unsafe {
            RemoveWindowSubclass(hwnd, Some(cleanup), tag);
            if let Ok(store) = SHGetPropertyStoreForWindow::<IPropertyStore>(HWND(hwnd)) {
                for key in [ID, ICON, COMMAND, NAME] {
                    let _ = store.SetValue(&key, &PROPVARIANT::default());
                }
            }
        }
    }
    // SAFETY: pass the original arguments to the remaining subclass chain.
    unsafe { DefSubclassProc(hwnd, msg, w, l) }
}

fn update(hwnd: HWND, target: &Path, resource: &str, id: &str) -> Option<()> {
    let target = target.to_str()?;
    if !attached(hwnd) {
        return None;
    }
    // SAFETY: on the creating STA. Our installed subclass establishes that
    // the window still exists and will release the properties before closing.
    let store: IPropertyStore = unsafe { SHGetPropertyStoreForWindow(hwnd).ok()? };
    // The worker checks the window again after writing the matching .lnk.
    // Avoid clearing and recreating a live group twice per click. Reapply
    // all fields if Explorer has lost any of them or the resource changed.
    let command = format!("\"{target}\"");
    const TITLE: &str = "BlockHarbor";
    // SAFETY: the property store belongs to this attached window and STA.
    unsafe {
        if store
            .GetValue(&ICON)
            .is_ok_and(|v| v.to_string() == resource)
            && store.GetValue(&ID).is_ok_and(|v| v.to_string() == id)
            && store
                .GetValue(&COMMAND)
                .is_ok_and(|v| v.to_string() == command)
            && store.GetValue(&NAME).is_ok_and(|v| v.to_string() == TITLE)
        {
            return Some(());
        }
    }
    // Relaunch fields must be present *when* ID is assigned. Clear the
    // old window override first so no field is changed while the old
    // window registration is active. The process retains the same ID.
    // SAFETY: the HWND is owned by this thread and the property store
    // applies writes immediately. Reapply the ID even if a field fails.
    unsafe {
        if store.GetValue(&ID).is_ok_and(|old| old.to_string() == id) {
            let _ = store.SetValue(&ID, &PROPVARIANT::default());
        }
    }
    let _ = set(&store, &COMMAND, &command);
    let _ = set(&store, &NAME, TITLE);
    let icon_set = set(&store, &ICON, resource);
    set(&store, &ID, id).ok()?;
    icon_set.ok()?;
    // SAFETY: read back both properties after publishing the group.
    let confirmed = unsafe {
        store.GetValue(&ICON).ok()?.to_string() == resource
            && store.GetValue(&ID).ok()?.to_string() == id
    };
    confirmed.then_some(())
}

#[cfg(test)]
mod tests {
    fn assert_icon_size(handle: usize, expected: i32) {
        use windows_sys::Win32::{
            Graphics::Gdi::{DeleteObject, GetObjectW, BITMAP},
            UI::WindowsAndMessaging::{GetIconInfo, HICON, ICONINFO},
        };
        // SAFETY: GetIconInfo creates private colour/mask bitmap copies.
        unsafe {
            let mut info = ICONINFO::default();
            assert_ne!(GetIconInfo(handle as HICON, &mut info), 0);
            let mut bitmap = BITMAP::default();
            let bytes = std::mem::size_of::<BITMAP>() as i32;
            let read = GetObjectW(info.hbmColor, bytes, (&mut bitmap as *mut BITMAP).cast());
            DeleteObject(info.hbmColor);
            DeleteObject(info.hbmMask);
            assert_eq!(read, bytes);
            assert_eq!((bitmap.bmWidth, bitmap.bmHeight), (expected, expected));
        }
    }

    use super::*;
    use std::ptr::{null, null_mut};
    use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_APARTMENTTHREADED};
    use windows_sys::Win32::{
        System::LibraryLoader::GetModuleHandleW,
        UI::WindowsAndMessaging::{
            CreateWindowExW, DefWindowProcW, DestroyWindow, GetClassLongPtrW, RegisterClassW,
            SendMessageW, UnregisterClassW, WNDCLASSW, WS_EX_TOOLWINDOW, WS_POPUP,
        },
    };

    #[test]
    fn parse_only_direct_or_blockharbor_icon_resources() {
        let expected = Some((Path::new(r"C:\Apps\BlockHarbor, Dev\spring.ico"), 0));
        assert_eq!(
            link_resource(r#""C:\Apps\BlockHarbor, Dev\spring.ico", 0"#),
            expected
        );
        assert_eq!(
            link_resource(r"C:\Apps\BlockHarbor, Dev\spring.ico,0"),
            expected
        );
        for id in GROUPS {
            let reference = format!("Launcher.exe,-{id}");
            assert_eq!(
                link_resource(&reference),
                Some((Path::new("Launcher.exe"), -id))
            );
        }
        for invalid in [
            "a,-32513",
            "a,5",
            "a,-2147483648",
            "a,-032520",
            "a,+0",
            "",
            ",0",
            "\"a,0",
            "a\",0",
            "a,-3",
            "a,00",
            "a,",
        ] {
            assert_eq!(link_resource(invalid), None);
        }
    }

    #[test]
    fn pinned_shell_metadata_rotates_with_the_installed_icons() {
        use bh_core::seasonal::LINK_ICONS;
        use windows::Win32::{
            System::Com::{CoCreateInstance, CLSCTX_INPROC_SERVER},
            UI::Shell::ShellLink,
        };
        let exe = std::env::current_exe().unwrap();
        let dir = exe.parent().unwrap();
        // SAFETY: private, unsaved in-memory shortcut on this test's STA.
        unsafe {
            CoInitializeEx(None, COINIT_APARTMENTTHREADED).ok().unwrap();
            {
                let store: IPropertyStore =
                    CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER).unwrap();
                set(&store, &ICON, &format!("{},-{}", exe.display(), GROUPS[0])).unwrap();
                for (i, name) in LINK_ICONS.into_iter().enumerate() {
                    let file = dir.join(name);
                    assert_eq!(
                        pin_icon(&store, &file, |path, slot| {
                            (path == exe && embedded(slot))
                                || (slot == 0 && LINK_ICONS.iter().any(|n| path == dir.join(n)))
                        }),
                        Some(true)
                    );
                    assert_eq!(link_id(&store, INSTALLED), Some(i == 0));
                    assert_eq!(
                        store.GetValue(&ICON).unwrap().to_string(),
                        format!("{},0", file.display())
                    );
                    assert_eq!(link_id(&store, INSTALLED), Some(false));
                    assert_eq!(pin_icon(&store, &file, |_, _| true), Some(false));
                }
                assert_eq!(link_id(&store, PORTABLE), Some(true));
                assert_eq!(link_id(&store, INSTALLED), Some(true));
                set(&store, &ID, "Different.Identity").unwrap();
                assert_eq!(link_id(&store, INSTALLED), None);
                assert_eq!(
                    store.GetValue(&ID).unwrap().to_string(),
                    "Different.Identity"
                );
            }
            CoUninitialize();
        }
    }

    #[test]
    fn actual_window_slots_and_shell_metadata_survive_late_icon_writes() {
        let target = std::env::current_exe().unwrap();
        assert_eq!(configure(None), PORTABLE);
        let live = LIVE.get().unwrap();
        for (i, group) in GROUPS.iter().enumerate() {
            assert_eq!(live.resource(i), format!("{},-{group}", target.display()));
        }
        let icons = std::env::temp_dir().join(format!("bh-window-test-{}", std::process::id()));
        std::fs::create_dir(&icons).unwrap();
        bh_core::seasonal::install_link_icons(&icons).unwrap();
        for (i, name) in bh_core::seasonal::LINK_ICONS.into_iter().enumerate() {
            selected_link(i, None, &icons.join(name));
        }
        let mut last = [0; 2];
        // SAFETY: one private, invisible top-level window in this test STA.
        // It is never pinned or shown and has no external links or resources.
        unsafe {
            CoInitializeEx(None, COINIT_APARTMENTTHREADED).ok().unwrap();
            let module = GetModuleHandleW(null());
            let class: Vec<_> = super::super::LAUNCHER_CLASS
                .encode_utf16()
                .chain([0])
                .collect();
            let registration = WNDCLASSW {
                hInstance: module,
                lpfnWndProc: Some(DefWindowProcW),
                lpszClassName: class.as_ptr(),
                ..Default::default()
            };
            assert_ne!(RegisterClassW(&registration), 0);
            let raw = CreateWindowExW(
                WS_EX_TOOLWINDOW,
                class.as_ptr(),
                null(),
                WS_POPUP,
                0,
                0,
                1,
                1,
                null_mut(),
                null_mut(),
                module,
                null(),
            );
            assert!(!raw.is_null());
            let hwnd = HWND(raw);
            attach(hwnd);
            assert!(attached(hwnd));
            for name in [
                "summer", "spring", "winter", "autumn", "auto", "spring", "auto",
            ] {
                let index = crate::splash::choose(name, None);
                let expected = crate::splash::seasonal_handles(hwnd.0, 0);
                assert!(!expected.contains(&0));
                paint(hwnd);
                assert_eq!(GetClassLongPtrW(raw, GCLP_HICONSM), expected[0]);
                assert_eq!(GetClassLongPtrW(raw, GCLP_HICON), expected[1]);
                // Simulate Explorer recreating the launcher button after a
                // stale fallback was installed in the class by another view.
                if last[1] != 0 {
                    SetClassLongPtrW(raw, GCLP_HICON, last[1] as isize);
                    SendMessageW(raw, *BUTTON.get().unwrap(), 0, 0);
                    assert_eq!(GetClassLongPtrW(raw, GCLP_HICON), expected[1]);
                }
                for (slot, &handle) in expected.iter().enumerate() {
                    // Simulate a late toolkit restore of its previous icon,
                    // then check both our subclass and Windows' own storage.
                    SendMessageW(raw, WM_SETICON, slot, last[slot] as isize);
                    assert_eq!(SendMessageW(raw, WM_GETICON, slot, 0) as usize, handle);
                    assert_eq!(DefWindowProcW(raw, WM_GETICON, slot, 0) as usize, handle);
                }
                for dpi in [96, 120, 144, 192] {
                    let pair = crate::splash::seasonal_handles(raw, dpi);
                    assert_eq!(SendMessageW(raw, WM_GETICON, ICON_SMALL2 as _, dpi) as usize, pair[0]);
                    for (slot, handle) in pair.into_iter().enumerate() {
                        assert_eq!(SendMessageW(raw, WM_GETICON, slot, dpi) as usize, handle);
                        assert_icon_size(handle, ((dpi / 6) << slot) as i32);
                    }
                }
                let store: IPropertyStore = SHGetPropertyStoreForWindow(hwnd).unwrap();
                assert_eq!(store.GetValue(&ID).unwrap().to_string(), PORTABLE);
                assert_eq!(
                    store.GetValue(&ICON).unwrap().to_string(),
                    format!(
                        "{},0",
                        icons.join(bh_core::seasonal::LINK_ICONS[index]).display()
                    )
                );
                last = expected;
            }
            for rgb in [
                0, 0x54fee2, 0xffffff, 0xcc1388, 0, 0x021722, 0x41c3af, 0x8870aa,
            ] {
                let path = bh_core::seasonal::cache::prepare(&icons, rgb).unwrap();
                let i = crate::splash::choose("summer", Some(rgb));
                handles(hwnd);
                assert!(window_matches(hwnd));
                let expected = crate::splash::seasonal_handles(hwnd.0, 0);
                assert_ne!(last, expected);
                for dpi in [96, 120, 144, 192] {
                    let icon = SendMessageW(raw, WM_GETICON, ICON_SMALL2 as _, dpi);
                    assert_icon_size(icon as usize, (dpi / 6) as i32);
                }
                assert_eq!(GetClassLongPtrW(raw, GCLP_HICONSM), expected[0]);
                assert_eq!(GetClassLongPtrW(raw, GCLP_HICON), expected[1]);
                selected_link(i, Some(rgb), &path);
                assert!(paint(hwnd));
                let store: IPropertyStore = SHGetPropertyStoreForWindow(hwnd).unwrap();
                assert_eq!(
                    store.GetValue(&ICON).unwrap().to_string(),
                    format!("{},0", path.display())
                );
                last = expected;
            }
            let i = crate::splash::choose("auto", None);
            assert!(paint(hwnd));
            let store: IPropertyStore = SHGetPropertyStoreForWindow(hwnd).unwrap();
            assert_eq!(store.GetValue(&ICON).unwrap().to_string(), live.resource(i));
            drop(store);
            assert_ne!(DestroyWindow(raw), 0);
            assert!(!attached(hwnd));
            assert_ne!(UnregisterClassW(class.as_ptr(), module), 0);
            CoUninitialize();
        }
        std::fs::remove_dir_all(icons).unwrap();
    }
}
