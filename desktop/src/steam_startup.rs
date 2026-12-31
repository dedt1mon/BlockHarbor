//! Optional Windows client startup. Never focuses the existing client, sends
//! credentials or joins a lobby. All discovery runs outside the WebView thread.
use std::{
    ffi::OsString,
    fs::OpenOptions,
    os::windows::{
        ffi::{OsStrExt, OsStringExt},
        fs::OpenOptionsExt,
    },
    path::{Component, Path, PathBuf, Prefix},
    ptr::{null, null_mut},
};
use windows_sys::{
    w,
    Win32::{
        Foundation::*,
        Security::WinTrust::*,
        Storage::FileSystem::FILE_SHARE_READ,
        System::{
            Diagnostics::ToolHelp::*, Registry::*, RemoteDesktop::ProcessIdToSessionId,
            Threading::*,
        },
    },
};

mod policy;
use policy::{Action, Monitor, Observation, Stage};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    mpsc::{sync_channel, SyncSender, TrySendError},
    Arc, Mutex, OnceLock,
};
use std::time::{Duration, Instant};
use tauri::Manager as _;

static STAGE: Mutex<Stage> = Mutex::new(Stage::Initial);
static PROBES: OnceLock<SyncSender<SyncSender<Stage>>> = OnceLock::new();

pub(super) fn status(connected: bool, explicit: bool) -> &'static str {
    let current = *STAGE.lock().unwrap_or_else(|e| e.into_inner());
    if connected || !explicit || matches!(current, Stage::Initial | Stage::Starting) {
        return current.wire(connected);
    }
    // A real click can overtake a manual start or login between observations.
    // Ask the single monitor to refresh. Never wait here for the Steam SDK.
    let Some(queue) = PROBES.get() else {
        return Stage::Unavailable.wire(false);
    };
    let (reply, result) = sync_channel(1);
    let stage = match queue.try_send(reply) {
        Ok(()) => result.recv_timeout(Duration::from_millis(350)).unwrap_or(Stage::Starting),
        Err(TrySendError::Full(_)) => Stage::Starting,
        Err(TrySendError::Disconnected(_)) => Stage::Unavailable,
    };
    stage.wire(false)
}

fn publish(window: &tauri::WebviewWindow, stage: Stage) {
    {
        let mut current = STAGE.lock().unwrap_or_else(|e| e.into_inner());
        if *current == stage {
            return;
        }
        *current = stage;
    }
    // Invalidation only. No account data, no focus change.
    let _ = window.eval("window.dispatchEvent(new Event('bh-steam-state'))");
}

pub(super) fn background(window: tauri::WebviewWindow) {
    static STARTED: AtomicBool = AtomicBool::new(false);
    if STARTED.swap(true, Ordering::AcqRel) {
        return;
    }
    let backend = Arc::downgrade(window.state::<Arc<crate::Service>>().inner());
    let (queue, requests) = sync_channel(1);
    let _ = PROBES.set(queue);
    let fallback = window.clone();
    let thread = std::thread::Builder::new()
        .name("steam-start".into())
        .spawn(move || {
            let mut monitor = Monitor::default();
            let start = Instant::now();
            let mut probe: Option<SyncSender<Stage>> = None;
            while let Some(worker) = backend.upgrade() {
                let observation = if worker.steam_connected() {
                    Observation::Ready
                } else {
                    match process() {
                        Ok(Some(pid)) => Observation::Running(pid, login_hint(pid)),
                        Ok(None) => Observation::Absent,
                        Err(()) => Observation::Unknown,
                    }
                };
                let retry = probe.is_some() && monitor.retry_sdk(observation);
                let action = monitor.observe(start.elapsed(), observation);
                if action == Action::Launch {
                    let result = match candidate() {
                        Ok(path) => path.map(|exe| launch(&exe)),
                        Err(()) => Some(false),
                    };
                    monitor.launched(result);
                } else if probe.is_some() && observation == Observation::Absent
                    && monitor.stage != Stage::Starting
                {
                    monitor.recheck_installation(candidate().map(|p| p.is_some()));
                }
                if let Some(reply) = probe.take() {
                    // Report an exhausted session once on the user's attempt.
                    // Further requests can wait for the fresh probe series.
                    let _ = reply.try_send(if retry { Stage::Unavailable } else { monitor.stage });
                }
                publish(&window, monitor.stage);
                if action == Action::Connect && worker.connect_steam_background().is_ok()
                    && worker.steam_connected()
                {
                    monitor.observe(start.elapsed(), Observation::Ready);
                    publish(&window, monitor.stage);
                }
                drop(worker);
                probe = requests.recv_timeout(monitor.interval()).ok();
            }
        });
    if thread.is_err() {
        publish(&fallback, Stage::Unavailable);
    }
}

// Only a hint for scheduling. Never log or send a Steam account number.
// SDK validation remains authoritative if the keys are absent or stale.
fn login_hint(pid: u32) -> Option<bool> {
    fn value(name: *const u16) -> Option<u32> {
        let mut data = 0u32;
        let mut size = size_of::<u32>() as u32;
        // SAFETY: fixed value names and a size-checked DWORD output.
        let rc = unsafe {
            RegGetValueW(HKEY_CURRENT_USER, w!("Software\\Valve\\Steam\\ActiveProcess"),
                name, RRF_RT_REG_DWORD, null_mut(), (&raw mut data).cast(), &mut size)
        };
        (rc == 0 && size == 4).then_some(data)
    }
    if value(w!("pid"))? != pid { return None; }
    Some(value(w!("ActiveUser"))? != 0)
}

fn registered(key: HKEY, view: u32, name: *const u16) -> Result<Option<PathBuf>, ()> {
    let mut buffer = vec![0u16; 32768];
    let mut size = (buffer.len() * 2) as u32;
    // SAFETY: name points to a fixed registry value, output capacity is in bytes.
    let rc = unsafe {
        RegGetValueW(
            key,
            w!("Software\\Valve\\Steam"),
            name,
            RRF_RT_REG_SZ | view,
            null_mut(),
            buffer.as_mut_ptr().cast(),
            &mut size,
        )
    };
    match rc {
        ERROR_FILE_NOT_FOUND | ERROR_PATH_NOT_FOUND => return Ok(None),
        ERROR_SUCCESS => {}
        _ => return Err(()),
    }
    let raw = buffer.get(..size as usize / 2)
        .and_then(|v| v.strip_suffix(&[0])).ok_or(())?;
    if raw.is_empty() || raw.contains(&0) {
        return Err(());
    }
    Ok(Some(PathBuf::from(OsString::from_wide(raw))))
}

fn candidate() -> Result<Option<PathBuf>, ()> {
    let machine = |view| {
        registered(HKEY_LOCAL_MACHINE, view, w!("InstallPath"))
            .map(|dir| dir.map(|d| d.join("steam.exe")))
    };
    let default = |name| {
        Ok(std::env::var_os(name).map(|d| PathBuf::from(d).join("Steam\\steam.exe")))
    };
    let mut result = Ok(None);
    for entry in [
        registered(HKEY_CURRENT_USER, 0, w!("SteamExe")),
        machine(RRF_SUBKEY_WOW6432KEY),
        machine(RRF_SUBKEY_WOW6464KEY),
        default("ProgramFiles(x86)"),
        default("ProgramFiles"),
    ] {
        let path = match entry {
            Ok(Some(p)) => p,
            Ok(None) => continue,
            Err(()) => {
                result = Err(());
                continue;
            }
        };
        // Failure to inspect or validate an installation cannot justify
        // asking the player to install Steam. Still try other known paths.
        if !path.is_absolute()
            || !matches!(path.components().next(), Some(Component::Prefix(c)) if matches!(c.kind(), Prefix::Disk(_)))
            || path.components().any(|c| matches!(c, Component::ParentDir | Component::CurDir))
            || !path.file_name().is_some_and(|s| s.eq_ignore_ascii_case("steam.exe"))
            || bh_core::ensure_real(&path).is_err()
        {
            result = Err(());
            continue;
        }
        match std::fs::symlink_metadata(&path) {
            Ok(info) if info.is_file() => return Ok(Some(path)),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            _ => result = Err(()),
        }
    }
    result
}

struct Owned(HANDLE);
impl Drop for Owned {
    fn drop(&mut self) {
        // SAFETY: only valid, uniquely owned handles are stored here.
        unsafe {
            CloseHandle(self.0);
        }
    }
}

fn process() -> Result<Option<u32>, ()> {
    // SAFETY: ToolHelp writes into a size-tagged PROCESSENTRY32W. We only
    // inspect executable names and, for Steam, the session identifier.
    unsafe {
        let mut current = 0;
        if ProcessIdToSessionId(GetCurrentProcessId(), &mut current) == 0 {
            return Err(());
        }
        let h = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if h == INVALID_HANDLE_VALUE {
            return Err(());
        }
        let snapshot = Owned(h);
        let mut entry = PROCESSENTRY32W {
            dwSize: size_of::<PROCESSENTRY32W>() as u32,
            ..Default::default()
        };
        if Process32FirstW(snapshot.0, &mut entry) == 0 {
            return Err(());
        }
        loop {
            let end = entry
                .szExeFile
                .iter()
                .position(|u| *u == 0)
                .unwrap_or(entry.szExeFile.len());
            if OsString::from_wide(&entry.szExeFile[..end]).eq_ignore_ascii_case("steam.exe") {
                let mut other = 0;
                if ProcessIdToSessionId(entry.th32ProcessID, &mut other) == 0 {
                    return Err(());
                }
                if current == other {
                    return Ok(Some(entry.th32ProcessID));
                }
            }
            if Process32NextW(snapshot.0, &mut entry) == 0 {
                return if GetLastError() == ERROR_NO_MORE_FILES { Ok(None) } else { Err(()) };
            }
        }
    }
}

fn signed(path: &[u16]) -> bool {
    let mut file = WINTRUST_FILE_INFO {
        cbStruct: size_of::<WINTRUST_FILE_INFO>() as u32,
        pcwszFilePath: path.as_ptr(),
        ..Default::default()
    };
    let mut data = WINTRUST_DATA {
        cbStruct: size_of::<WINTRUST_DATA>() as u32,
        dwUIChoice: WTD_UI_NONE,
        dwUnionChoice: WTD_CHOICE_FILE,
        Anonymous: WINTRUST_DATA_0 { pFile: &mut file },
        dwStateAction: WTD_STATEACTION_VERIFY,
        dwProvFlags: WTD_CACHE_ONLY_URL_RETRIEVAL,
        ..Default::default()
    };
    let mut action = WINTRUST_ACTION_GENERIC_VERIFY_V2;
    // SAFETY: the tagged FILE_INFO and path remain alive until state cleanup.
    unsafe {
        let rc = WinVerifyTrust(null_mut(), &mut action, (&raw mut data).cast());
        data.dwStateAction = WTD_STATEACTION_CLOSE;
        WinVerifyTrust(null_mut(), &mut action, (&raw mut data).cast());
        rc == 0
    }
}

fn wide(path: &Path) -> Vec<u16> {
    path.as_os_str().encode_wide().chain([0]).collect()
}

fn launch(exe: &Path) -> bool {
    let Some(cwd) = exe.parent().map(wide) else {
        return false;
    };
    let Ok(_pinned) = OpenOptions::new()
        .read(true)
        .share_mode(FILE_SHARE_READ)
        .open(exe)
    else {
        return false;
    };
    let path = wide(exe);
    if !signed(&path) {
        return false;
    }
    // SAFETY: the non-inheritable kernel object serializes discovery plus
    // CreateProcess. A concurrent launcher already holding it has priority.
    let mutex = unsafe { CreateMutexW(null(), 0, w!("Local\\BlockHarbor.SteamStartup")) };
    if mutex.is_null() {
        return false;
    }
    let _guard = Owned(mutex);
    if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS || !matches!(process(), Ok(None)) {
        return false;
    }
    let mut args: Vec<u16> = "\""
        .encode_utf16()
        .chain(exe.as_os_str().encode_wide())
        .chain("\" -silent".encode_utf16())
        .chain([0])
        .collect();
    let info = STARTUPINFOW {
        cb: size_of::<STARTUPINFOW>() as u32,
        dwFlags: STARTF_USESHOWWINDOW,
        wShowWindow: 0, // SW_HIDE
        ..Default::default()
    };
    let mut child = PROCESS_INFORMATION::default();
    // SAFETY: exact executable and working directory, writable NUL-terminated
    // command buffer, no inherited handles and no shell or URI activation.
    unsafe {
        if CreateProcessW(
            path.as_ptr(),
            args.as_mut_ptr(),
            null(),
            null(),
            0,
            CREATE_NO_WINDOW,
            null(),
            cwd.as_ptr(),
            &info,
            &mut child,
        ) != 0
        {
            CloseHandle(child.hThread);
            CloseHandle(child.hProcess);
            return true;
        }
    }
    false
}
