use super::operation::{self, Result, INVALID, IO, PATH};
use sha2::{Digest, Sha256};
use std::ffi::OsString;
use std::os::windows::{
    ffi::{OsStrExt, OsStringExt},
    fs::OpenOptionsExt,
};
use std::path::{Path, PathBuf};
use std::ptr::null_mut;
use windows_sys::Win32::{
    Security::WinTrust::*,
    Storage::FileSystem::FILE_SHARE_READ,
    System::Com::CoTaskMemFree,
    UI::Shell::{FOLDERID_LocalAppData, SHGetKnownFolderPath},
};

const WEBVIEW_HASH: &str = "8d44f412d5e751fa5b8c894c4454897f575a9be2872d6a50a50df41bf9639309";

fn local() -> Result<PathBuf> {
    let mut name = null_mut();
    // SAFETY: Known Folder API writes one CoTaskMem-allocated NUL-terminated
    // path. Use the current user's local folder, never a path from the CLI.
    unsafe {
        if SHGetKnownFolderPath(&FOLDERID_LocalAppData, 0, null_mut(), &mut name) != 0
            || name.is_null()
        {
            return Err(PATH);
        }
        let mut len = 0;
        while *name.add(len) != 0 {
            len += 1;
        }
        let path = PathBuf::from(OsString::from_wide(std::slice::from_raw_parts(name, len)));
        CoTaskMemFree(name.cast());
        if !path.is_absolute() {
            return Err(PATH);
        }
        bh_core::ensure_real(&path).map_err(|_| PATH)?;
        Ok(path)
    }
}

fn bootstrap(folder: &Path) -> Result<()> {
    let path = folder.join("MicrosoftEdgeWebview2Setup.exe");
    bh_core::ensure_real(&path).map_err(|_| INVALID)?;
    // Deny writes/removal until Windows has verified and started the precise
    // pinned Microsoft redistributable. Downloads happen only after consent.
    let mut file = std::fs::OpenOptions::new()
        .read(true)
        .share_mode(FILE_SHARE_READ)
        .open(&path)
        .map_err(|_| IO)?;
    if file.metadata().map_err(|_| IO)?.len() != 2_001_120 {
        return Err(INVALID);
    }
    let mut digest = Sha256::new();
    std::io::copy(&mut file, &mut digest).map_err(|_| IO)?;
    if hex::encode(digest.finalize()) != WEBVIEW_HASH {
        return Err(INVALID);
    }
    let path_w: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    let mut descriptor = WINTRUST_FILE_INFO {
        cbStruct: std::mem::size_of::<WINTRUST_FILE_INFO>() as u32,
        pcwszFilePath: path_w.as_ptr(),
        ..Default::default()
    };
    let mut data = WINTRUST_DATA {
        cbStruct: std::mem::size_of::<WINTRUST_DATA>() as u32,
        dwUIChoice: WTD_UI_NONE,
        dwUnionChoice: WTD_CHOICE_FILE,
        Anonymous: WINTRUST_DATA_0 {
            pFile: &mut descriptor,
        },
        dwStateAction: WTD_STATEACTION_VERIFY,
        ..Default::default()
    };
    let mut action = WINTRUST_ACTION_GENERIC_VERIFY_V2;
    // SAFETY: the tagged union points to a live FILE_INFO and path. Close
    // the provider state on both successful and failed verification.
    let status = unsafe {
        let rc = WinVerifyTrust(null_mut(), &mut action, (&raw mut data).cast());
        data.dwStateAction = WTD_STATEACTION_CLOSE;
        WinVerifyTrust(null_mut(), &mut action, (&raw mut data).cast());
        rc
    };
    if status != 0 {
        return Err(INVALID);
    }
    let code = std::process::Command::new(path)
        .args(["/silent", "/install"])
        .current_dir(folder)
        .status()
        .map_err(|_| IO)?;
    drop(file);
    if !code.success() {
        return Err(IO);
    }
    Ok(())
}

// Only the per-user v4 registration is followed. Never interpret 3.x's
// --data argument as either a program directory or the 4.x data folder.
fn installed_folder() -> Result<PathBuf> {
    use windows_sys::core::w;
    use windows_sys::Win32::System::Registry::{
        RegGetValueW, HKEY_CURRENT_USER, RRF_RT_REG_SZ, RRF_SUBKEY_WOW6464KEY,
    };
    let mut buf = [0u16; 1024];
    let mut size = (buf.len() * 2) as u32;
    // SAFETY: RegGetValueW writes a bounded UTF-16 string into buf, and
    // neither the key nor the value name is supplied by the caller.
    let status = unsafe {
        RegGetValueW(
            HKEY_CURRENT_USER,
            w!("Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\DedTimon.BlockHarbor.V4"),
            w!("InstallLocation"),
            RRF_RT_REG_SZ | RRF_SUBKEY_WOW6464KEY,
            null_mut(),
            buf.as_mut_ptr().cast(),
            &mut size,
        )
    };
    if status != 0 || size < 4 || size % 2 != 0 || size as usize > buf.len() * 2 {
        return Err(PATH);
    }
    let text = &buf[..(size / 2) as usize - 1];
    if text.contains(&0) || buf[text.len()] != 0 {
        return Err(PATH);
    }
    Ok(PathBuf::from(OsString::from_wide(text)))
}

pub fn run() -> Result<()> {
    use operation::legacy;
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let own = std::env::current_exe().map_err(|_| IO)?;
    let dir = own.parent().ok_or(PATH)?;
    if own.file_name().is_some_and(|s| s.eq_ignore_ascii_case(legacy::APP)) {
        if !args.is_empty() && !matches!(args.as_slice(), [name, _] if name == "--data") {
            return Err(PATH);
        }
        let installed = installed_folder()?;
        let exe = legacy::target(&installed)?;
        // A second forwarder cannot interpret this as a startup request.
        std::process::Command::new(exe)
            .arg("--bh-from-301")
            .current_dir(installed)
            .spawn().map_err(|_| IO)?;
        return Ok(());
    }
    match args.as_slice() {
        [cmd, old, dest] if cmd == "check-301" => {
            legacy::prepare(Path::new(old), Path::new(dest), &local()?, legacy::V301)
        }
        [cmd, old, dest] if cmd == "activate-301" => {
            let installed = installed_folder()?;
            if installed != Path::new(dest) {
                return Err(PATH);
            }
            bh_core::maintenance::verify_distribution(&installed, &dir.join("development.bhupdate")).map_err(|_| INVALID)?;
            legacy::activate(Path::new(old), &installed, &local()?, &own, legacy::V301)
        }
        [cmd] if cmd == "webview" => bootstrap(dir),
        [cmd, to] if cmd == "install" => {
            operation::install(dir, Path::new(to), &local()?.join("BlockHarbor-4"))
        }
        [cmd, to] if cmd == "remove" => operation::remove(Path::new(to), &local()?, false),
        // The uninstaller collects this explicit choice on its only removal
        // page. Don't reinterpret an old worker's "purge <path> <lang>" call.
        [cmd, to] if cmd == "purge-selected" => operation::remove(Path::new(to), &local()?, true),
        _ => Err(PATH),
    }
}
