use super::{Process, Running};
use crate::Result;
use std::os::windows::io::{AsRawHandle, FromRawHandle};
use std::path::Path;
use std::ptr;
use windows_sys::Win32::{
    Foundation::{ERROR_INVALID_PARAMETER, FILETIME, WAIT_OBJECT_0, WAIT_TIMEOUT},
    Globalization::{GetACP, MultiByteToWideChar, WideCharToMultiByte, CP_UTF8},
    System::Threading::{
        GetExitCodeProcess, GetProcessTimes, OpenProcess, QueryFullProcessImageNameW,
        WaitForSingleObject, PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
    },
};

const QUERY: &str = "Не удалось проверить состояние процесса Minecraft.";
const ENCODING: &str = "Путь к файлам игры не представим в системной кодировке Java для Windows.";

pub(super) fn is_javaw(path: &Path) -> bool {
    path.file_name()
        .is_some_and(|s| s.eq_ignore_ascii_case("javaw.exe"))
}

pub(super) fn creation(process: &Process) -> Result<u64> {
    let mut created = FILETIME::default();
    let mut exit = FILETIME::default();
    let mut kernel = FILETIME::default();
    let mut user = FILETIME::default();
    // SAFETY: the owned process handle is live and all four outputs are distinct.
    if unsafe {
        GetProcessTimes(
            process.as_raw_handle(),
            &mut created,
            &mut exit,
            &mut kernel,
            &mut user,
        )
    } == 0
    {
        return Err(QUERY.into());
    }
    Ok((u64::from(created.dwHighDateTime) << 32) | u64::from(created.dwLowDateTime))
}

pub(super) fn poll(process: &Process) -> Result<Option<i32>> {
    wait(process, 0)
}

pub(super) fn wait(process: &Process, timeout_ms: u32) -> Result<Option<i32>> {
    // SAFETY: the owned handle has SYNCHRONIZE access and remains alive
    // through this call. A zero timeout is a nonblocking query.
    match unsafe { WaitForSingleObject(process.as_raw_handle(), timeout_ms) } {
        WAIT_TIMEOUT => Ok(None),
        WAIT_OBJECT_0 => {
            let mut code = 0;
            // SAFETY: the process has terminated and code references a writable DWORD.
            // Exit code 259 is a valid final result, not a running indicator here.
            if unsafe { GetExitCodeProcess(process.as_raw_handle(), &mut code) } == 0 {
                return Err(QUERY.into());
            }
            Ok(Some(code as i32))
        }
        _ => Err(QUERY.into()),
    }
}

fn same_image(process: &Process, expected: &Path) -> Result<bool> {
    let mut path = vec![0u16; 32768];
    let mut len = path.len() as u32;
    // SAFETY: path contains len writable UTF-16 code units for the duration of this call.
    if unsafe {
        QueryFullProcessImageNameW(process.as_raw_handle(), 0, path.as_mut_ptr(), &mut len)
    } == 0
    {
        return Err(QUERY.into());
    }
    let found = String::from_utf16(&path[..len as usize]).map_err(|_| QUERY)?;
    let expected = expected.to_str().ok_or(QUERY)?.replace('/', "\\");
    let plain = |s: &str| s.strip_prefix(r"\\?\").unwrap_or(s).to_owned();
    Ok(plain(&found).eq_ignore_ascii_case(&plain(&expected)))
}

/// Only acquire read and wait rights. Reused PIDs and unexpected executables
/// must never be treated as an existing game.
pub fn recover(pid: u32, started: u64, java: &Path) -> Result<Option<Running>> {
    if pid == 0 || started == 0 || !java.is_absolute() || !is_javaw(java) {
        return Ok(None);
    }
    // SAFETY: no borrowed handles are passed in. On success we own this new handle.
    let handle = unsafe {
        OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
            0,
            pid,
        )
    };
    if handle.is_null() {
        let err = std::io::Error::last_os_error();
        if err.raw_os_error() == Some(ERROR_INVALID_PARAMETER as i32) {
            return Ok(None);
        }
        return Err(QUERY.into());
    }
    // SAFETY: OpenProcess returned an owned non-null handle. This is its only owner.
    let process = unsafe { Process::from_raw_handle(handle) };
    if poll(&process)?.is_some() || creation(&process)? != started || !same_image(&process, java)? {
        return Ok(None);
    }
    if poll(&process)?.is_some() {
        return Ok(None);
    }
    Ok(Some(Running {
        process,
        pid,
        started,
        log: String::new(),
        arg_file: None,
    }))
}

/// A short-lived, read-only handle keeps the validated process identity
/// pinned. The existing monitor remains responsible for exit and backups.
pub(crate) fn request_close(pid: u32, started: u64, java: &Path) -> Result<()> {
    game_window(pid, started, java, WindowAction::Close)
}

/// A read-only probe. The game must own its own visible GLFW or LWJGL
/// window before the desktop may minimize the launcher.
pub(crate) fn window_ready(pid: u32, started: u64, java: &Path) -> bool {
    game_window(pid, started, java, WindowAction::Inspect).is_ok()
}

/// Only an automatically published LAN world can request this action.
/// The same identity and unique top-level window checks apply as for close.
pub(crate) fn request_menu(pid: u32, started: u64, java: &Path) {
    let _ = game_window(pid, started, java, WindowAction::Menu);
}

enum WindowAction {
    Inspect,
    Close,
    Menu,
}

fn game_window(pid: u32, started: u64, java: &Path, action: WindowAction) -> Result<()> {
    use windows_sys::Win32::{
        Foundation::{HWND, LPARAM},
        UI::WindowsAndMessaging::{
            EnumWindows, GetClassNameW, GetWindow, GetWindowThreadProcessId, IsWindowVisible,
            PostMessageW, GW_OWNER, WM_CLOSE,
        },
    };
    const MANUAL: &str = "Не удалось однозначно определить окно Minecraft. Закрой игру вручную.";
    struct Search {
        pid: u32,
        found: Option<(HWND, u32)>,
        ambiguous: bool,
    }

    fn game_thread(hwnd: HWND, pid: u32) -> Option<u32> {
        let mut owner = 0;
        // SAFETY: hwnd comes from EnumWindows and owner is writable. All
        // predicates may fail if the window closes during the enumeration.
        let thread = unsafe { GetWindowThreadProcessId(hwnd, &mut owner) };
        if thread == 0
            || owner != pid
            || unsafe { IsWindowVisible(hwnd) } == 0
            || !unsafe { GetWindow(hwnd, GW_OWNER) }.is_null()
        {
            return None;
        }
        // Exclude file choosers, launcher splash windows and other UI that
        // may share the same JVM. Unsupported renderers need manual exit.
        let mut class = [0u16; 64];
        // SAFETY: class is a writable buffer of the supplied length.
        let len = unsafe { GetClassNameW(hwnd, class.as_mut_ptr(), class.len() as i32) };
        let name = class.get(..usize::try_from(len).ok()?)?;
        ["GLFW30", "LWJGL"]
            .iter()
            .any(|key| name.iter().copied().eq(key.encode_utf16()))
            .then_some(thread)
    }

    unsafe extern "system" fn visit(hwnd: HWND, data: LPARAM) -> i32 {
        // SAFETY: EnumWindows runs the callback synchronously and data points
        // to the live, exclusively borrowed Search below.
        let search = unsafe { &mut *(data as *mut Search) };
        if let Some(thread) = game_thread(hwnd, search.pid) {
            if search.found.replace((hwnd, thread)).is_some() {
                search.ambiguous = true;
            }
        }
        1
    }
    let running = recover(pid, started, java)?.ok_or(MANUAL)?;
    let mut search = Search {
        pid,
        found: None,
        ambiguous: false,
    };
    // SAFETY: visit does not store a reference to the stack-local search.
    if unsafe { EnumWindows(Some(visit), std::ptr::addr_of_mut!(search) as LPARAM) } == 0
        || search.ambiguous
    {
        return Err(MANUAL.into());
    }
    let (hwnd, thread) = search.found.ok_or(MANUAL)?;
    if poll(&running.process)?.is_some() || game_thread(hwnd, pid) != Some(thread) {
        return Err(MANUAL.into());
    }
    match action {
        WindowAction::Inspect => {}
        WindowAction::Menu => {
            // Keep the process handle pinned until the entire handoff finishes.
            super::menu::open(hwnd, || {
                matches!(poll(&running.process), Ok(None)) && game_thread(hwnd, pid) == Some(thread)
            });
        }
        WindowAction::Close => {
            // SAFETY: only post a parameterless request to one validated window.
            if unsafe { PostMessageW(hwnd, WM_CLOSE, 0, 0) } == 0 {
                return Err(MANUAL.into());
            }
        }
    }
    Ok(())
}

/// Java's native @file parser precedes JVM charset settings. Use the Windows
/// launcher's code page with a lossless round-trip test, never a lossy '?'.
pub(super) fn launcher_bytes(text: &str) -> Result<Vec<u8>> {
    // SAFETY: GetACP has no parameters.
    let cp = unsafe { GetACP() };
    if cp == CP_UTF8 || text.is_ascii() {
        return Ok(text.as_bytes().to_vec());
    }
    let wide: Vec<_> = text.encode_utf16().collect();
    let n = i32::try_from(wide.len()).map_err(|_| ENCODING)?;
    // SAFETY: the UTF-16 slice has n units. A null output with zero capacity
    // queries the size of the encoded byte buffer.
    let required = unsafe {
        WideCharToMultiByte(
            cp,
            0,
            wide.as_ptr(),
            n,
            ptr::null_mut(),
            0,
            ptr::null(),
            ptr::null_mut(),
        )
    };
    if required <= 0 {
        return Err(ENCODING.into());
    }
    let mut bytes = vec![0; required as usize];
    // SAFETY: the input is unchanged and the output has the requested capacity.
    if unsafe {
        WideCharToMultiByte(
            cp,
            0,
            wide.as_ptr(),
            n,
            bytes.as_mut_ptr(),
            required,
            ptr::null(),
            ptr::null_mut(),
        )
    } != required
    {
        return Err(ENCODING.into());
    }
    let mut check = vec![0; wide.len()];
    // SAFETY: the buffers have lengths required and n respectively.
    if unsafe { MultiByteToWideChar(cp, 0, bytes.as_ptr(), required, check.as_mut_ptr(), n) } != n
        || check != wide
    {
        return Err(ENCODING.into());
    }
    Ok(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn current_process_can_be_queried_but_never_adopted_as_java() {
        let pid = std::process::id();
        // SAFETY: this test requests only a waitable, query-only handle to itself.
        let raw = unsafe {
            OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
                0,
                pid,
            )
        };
        assert!(!raw.is_null());
        // SAFETY: OpenProcess returned an owned handle; transfer ownership once.
        let process = unsafe { Process::from_raw_handle(raw) };
        let started = creation(&process).unwrap();
        assert_ne!(started, 0);
        assert!(poll(&process).unwrap().is_none());
        let this = std::env::current_exe().unwrap();
        assert!(same_image(&process, &this).unwrap());
        let java = this.with_file_name("javaw.exe");
        assert!(!same_image(&process, &java).unwrap());
        assert!(recover(pid, started, &java).unwrap().is_none());
        assert!(recover(pid, started + 1, &java).unwrap().is_none());
        assert!(recover(pid, started, &this).unwrap().is_none());
        assert!(!window_ready(pid, started, &java));
        assert!(!window_ready(pid, started + 1, &java));
        assert!(!window_ready(pid, started, &this));
        assert!(request_close(pid, started, &java).is_err());
        assert!(request_close(pid, started + 1, &java).is_err());
        assert!(request_close(pid, started, &this).is_err());
    }
}
