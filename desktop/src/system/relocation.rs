//! Only a native picker can choose the destination. No CLI option or IPC
//! request takes a path. The child proves that its parent is the original
//! launcher before accepting a handoff and waiting for the single-writer lock.
use super::{install_files, registered, shortcuts, wizard, Registration};
use bh_core::{
    maintenance::relocate::{self, APP},
    Result,
};
use std::{
    ffi::{OsStr, OsString},
    os::windows::{
        ffi::{OsStrExt, OsStringExt},
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
    },
    path::{Path, PathBuf},
    ptr::{null, null_mut},
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
};
use tauri::Manager as _;
use windows_sys::{
    w,
    Win32::{
        Foundation::*,
        System::{Diagnostics::ToolHelp::*, Registry::*, Threading::*},
    },
};

static BUSY: AtomicBool = AtomicBool::new(false);
static CLEAN: Mutex<Option<(PathBuf, PathBuf)>> = Mutex::new(None);
const RESTART: &str = "Не удалось запустить новую копию. Старая установка сохранена.";
const LOCATION: &str = "Не удалось обновить папку установки в Windows.";
const OPTION: &str = "--bh-location-handoff";
const UPDATE: &str = "--bh-update-handoff";
const REG: &str =
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall\DedTimon.BlockHarbor.V4";

pub(crate) fn busy() -> bool {
    BUSY.load(Ordering::Acquire)
}
fn wide(s: impl AsRef<OsStr>) -> Vec<u16> {
    s.as_ref().encode_wide().chain(Some(0)).collect()
}
fn event(pid: u32, option: &str) -> Vec<u16> {
    let name = if option == UPDATE { "Update" } else { "Move" };
    wide(format!(r"Local\BlockHarbor.V4.{name}.{pid}"))
}
fn key_paths(dir: &Path) -> [Vec<u16>; 3] {
    [
        wide(format!(
            "\"{}\",0",
            dir.join(bh_core::seasonal::ICON_NAME).display()
        )),
        wide(format!("\"{}\"", dir.join("Uninstall.exe").display())),
        wide(dir),
    ]
}
fn switch(old: &Path, dest: &Path) -> Result<()> {
    if registered(Registration::Location).as_deref() != Some(old.as_os_str()) {
        return Err(LOCATION.into());
    }
    let mut key = null_mut();
    let names = [
        w!("DisplayIcon"),
        w!("UninstallString"),
        w!("InstallLocation"),
    ];
    // SAFETY: only open the launcher's existing per-user key. Each value
    // includes a terminal NUL and lives for the synchronous registry call.
    unsafe {
        if RegOpenKeyExW(
            HKEY_CURRENT_USER,
            wide(REG).as_ptr(),
            0,
            KEY_SET_VALUE | KEY_WOW64_64KEY,
            &mut key,
        ) != 0
        {
            return Err(LOCATION.into());
        }
        let write = |i: usize, v: &Vec<u16>| {
            RegSetValueExW(
                key,
                names[i],
                0,
                REG_SZ,
                v.as_ptr().cast(),
                (2 * v.len()) as u32,
            ) == 0
        };
        let mut success = true;
        let rollback = key_paths(old);
        for (i, value) in key_paths(dest).iter().enumerate() {
            if !write(i, value) {
                for j in 0..i {
                    write(j, &rollback[j]);
                }
                success = false;
                break;
            }
        }
        RegCloseKey(key);
        if !success {
            return Err(LOCATION.into());
        }
    }
    Ok(())
}

fn spawn(dest: &Path, option: &str) -> Result<()> {
    let pid = std::process::id();
    // SAFETY: a single use, non-inheritable event with a local name.
    let ready = unsafe {
        let h = CreateEventW(null(), 1, 0, event(pid, option).as_ptr());
        if h.is_null() {
            return Err(RESTART.into());
        }
        let existed = GetLastError() == ERROR_ALREADY_EXISTS;
        let h = OwnedHandle::from_raw_handle(h);
        if existed {
            return Err(RESTART.into());
        }
        h
    };
    let mut child = std::process::Command::new(dest.join(APP))
        .current_dir(dest)
        .arg(option)
        .arg(pid.to_string())
        .spawn()
        .map_err(|_| RESTART)?;
    // SAFETY: both handles remain open through this bounded wait.
    let wait = unsafe {
        WaitForMultipleObjects(
            2,
            [ready.as_raw_handle(), child.as_raw_handle()].as_ptr(),
            0,
            20000,
        )
    };
    if wait != WAIT_OBJECT_0 {
        if wait == WAIT_TIMEOUT {
            let _ = child.kill();
            let _ = child.wait();
        }
        return Err(RESTART.into());
    }
    Ok(())
}

/// The new process stays at the entry point until the old one releases
/// both the window and the data lock. An update never relocates the base.
pub(super) fn restart(
    window: &tauri::WebviewWindow,
    worker: &bh_core::manager::Manager,
) -> Result<bool> {
    if BUSY.swap(true, Ordering::AcqRel) {
        return Ok(false);
    }
    if let Err(error) = worker.restart_update(|dir| spawn(dir, UPDATE)) {
        BUSY.store(false, Ordering::Release);
        return Err(error);
    }
    let _ = worker.try_close_steam();
    window.app_handle().exit(0);
    Ok(true)
}

pub(super) fn change(
    window: &tauri::WebviewWindow,
    worker: &bh_core::manager::Manager,
) -> Result<bool> {
    if !worker.can_uninstall() || worker.tray_profile().is_some() {
        return Err("Закрой Minecraft, выйди из лобби и дождись завершения загрузок.".into());
    }
    let Some(chosen) = crate::folder::choose_folder(true)? else {
        return Ok(false);
    };
    let exe = std::env::current_exe()
        .ok()
        .and_then(|p| shortcuts::expanded_local(&p))
        .ok_or(RESTART)?;
    let source = exe.parent().ok_or(RESTART)?;
    let installed = match wizard() {
        Some(w) if w.direct => true,
        Some(_) => return Err("Для переноса запусти установленную версию лаунчера.".into()),
        None if source.join("install-v4.id").exists() => return Err(LOCATION.into()),
        None => false,
    };
    let data =
        PathBuf::from(std::env::var_os("LOCALAPPDATA").ok_or(RESTART)?).join("BlockHarbor-4");
    let dest = relocate::destination(source, &chosen, &data)?;
    if BUSY.swap(true, Ordering::AcqRel) {
        return Err("Перенос уже выполняется.".into());
    }
    let result = worker.move_installation(|| {
        let copy = relocate::copy(source, &dest, installed)?;
        if installed {
            switch(source, &dest)?
        }
        if let Err(error) = spawn(&dest, OPTION) {
            if installed && switch(&dest, source).is_err() {
                copy.commit();
                return Err("Не удалось восстановить запись Windows. Обе копии сохранены.".into());
            }
            return Err(error);
        }
        copy.commit();
        Ok(true)
    });
    if result.is_ok() {
        let _ = worker.try_close_steam();
        window.app_handle().exit(0);
    } else {
        BUSY.store(false, Ordering::Release)
    }
    result
}

fn parent_is(pid: u32) -> bool {
    // SAFETY: process snapshot is owned locally, entry has the required size.
    unsafe {
        let h = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if h == INVALID_HANDLE_VALUE {
            return false;
        }
        let _snapshot = OwnedHandle::from_raw_handle(h);
        let mut entry = PROCESSENTRY32W {
            dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32,
            ..Default::default()
        };
        let mut more = Process32FirstW(h, &mut entry);
        while more != 0 {
            if entry.th32ProcessID == std::process::id() {
                return entry.th32ParentProcessID == pid;
            }
            more = Process32NextW(h, &mut entry);
        }
        false
    }
}

pub(crate) fn continue_launch() -> bool {
    let mut args = std::env::args_os().skip(1);
    let option = match args.next().as_deref().and_then(OsStr::to_str) {
        Some(OPTION) => OPTION,
        Some(UPDATE) => UPDATE,
        _ => return true,
    };
    let Some(pid) = args.next().and_then(|v| v.to_str()?.parse::<u32>().ok()) else {
        return false;
    };
    if args.next().is_some() || !parent_is(pid) {
        return false;
    }
    // SAFETY: inspect just our verified parent. No path from an argument,
    // registry value or receipt is used to select the old folder for cleanup.
    unsafe {
        let h = OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
            0,
            pid,
        );
        if h.is_null() {
            return false;
        }
        let _parent = OwnedHandle::from_raw_handle(h);
        let mut name = vec![0u16; 32768];
        let mut len = name.len() as u32;
        if QueryFullProcessImageNameW(h, 0, name.as_mut_ptr(), &mut len) == 0 {
            return false;
        }
        let old = PathBuf::from(OsString::from_wide(&name[..len as usize]));
        if option == OPTION && old.file_name() != Some(OsStr::new(APP)) {
            return false;
        }
        let Some(old) = old.parent() else {
            return false;
        };
        let Some(new) = std::env::current_exe()
            .ok()
            .and_then(|p| shortcuts::expanded_local(&p))
        else {
            return false;
        };
        let Some(new) = new.parent() else {
            return false;
        };
        let installed = option == OPTION && install_files::wizard_exe(new).is_some();
        if installed
            && (install_files::wizard_exe(old).is_none() || !wizard().is_some_and(|w| w.direct))
        {
            return false;
        }
        let signal = OpenEventW(EVENT_MODIFY_STATE, 0, event(pid, option).as_ptr());
        if signal.is_null() {
            return false;
        }
        let _event = OwnedHandle::from_raw_handle(signal);
        if SetEvent(signal) == 0 || WaitForSingleObject(h, 30000) != WAIT_OBJECT_0 {
            return false;
        }
        if installed {
            *CLEAN.lock().unwrap() = Some((old.to_owned(), new.to_owned()));
        }
    }
    true
}

pub(crate) fn finish() {
    let Some((old, new)) = CLEAN.lock().unwrap().take() else {
        return;
    };
    if wizard().is_some_and(|w| w.direct) && shortcuts::move_links(&old, &new) {
        let _ = relocate::retire(&old, &new);
    }
}
