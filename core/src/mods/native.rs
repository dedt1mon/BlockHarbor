//! Paths enter the launcher only through the OS chooser, never through IPC.
use crate::Result;
use std::path::{Path, PathBuf};

pub(crate) enum Picker {
    Mod,
    WorldBackup,
    WorldMap,
    Datapack,
    Resource,
    Shader,
}

#[cfg(windows)]
pub(crate) fn pick(kind: Picker) -> Result<Option<PathBuf>> {
    use std::{
        ffi::OsString,
        os::windows::ffi::OsStringExt,
        path::{Component, Prefix},
    };
    use windows_sys::Win32::UI::Controls::Dialogs::*;
    let filter: Vec<_> = if !matches!(kind, Picker::Mod) {
        "ZIP (*.zip)\0*.zip\0\0"
    } else {
        "Моды Minecraft (*.jar)\0*.jar\0\0"
    }
    .encode_utf16()
    .collect();
    let mut buffer = vec![0u16; 32768];
    let mut dialog = OPENFILENAMEW {
        lStructSize: std::mem::size_of::<OPENFILENAMEW>() as u32,
        lpstrFile: buffer.as_mut_ptr(),
        nMaxFile: buffer.len() as u32,
        lpstrFilter: filter.as_ptr(),
        nFilterIndex: 1,
        lpstrTitle: match kind {
            Picker::Mod => windows_sys::w!("Добавить локальный мод в сборку"),
            Picker::WorldMap => windows_sys::w!("Добавить карту Minecraft Java"),
            Picker::WorldBackup => windows_sys::w!("Выбрать резервную копию мира BlockHarbor"),
            Picker::Datapack => windows_sys::w!("Выбрать датапак Minecraft"),
            Picker::Resource => windows_sys::w!("Выбрать ресурс-пак Minecraft"),
            Picker::Shader => windows_sys::w!("Выбрать шейдеры Minecraft"),
        },
        Flags: OFN_EXPLORER
            | OFN_FILEMUSTEXIST
            | OFN_PATHMUSTEXIST
            | OFN_HIDEREADONLY
            | OFN_NOCHANGEDIR
            | OFN_NODEREFERENCELINKS
            | OFN_DONTADDTORECENT,
        ..Default::default()
    };
    // SAFETY: Live, sized UTF-16 buffers outlive this blocking Windows call.
    if unsafe { GetOpenFileNameW(&mut dialog) } == 0 {
        // SAFETY: Read the dialog status on this same thread.
        if unsafe { CommDlgExtendedError() } == 0 {
            return Ok(None);
        }
        return Err("Не удалось открыть окно выбора файла.".into());
    }
    let n = buffer
        .iter()
        .position(|v| *v == 0)
        .ok_or("Недопустимый путь к файлу.")?;
    let path = PathBuf::from(OsString::from_wide(&buffer[..n]));
    if !path.is_absolute()
        || !matches!(path.components().next(),Some(Component::Prefix(p)) if matches!(p.kind(),Prefix::Disk(_)))
    {
        return Err("Выбери файл на локальном диске.".into());
    }
    if !matches!(kind, Picker::Mod)
        && !path
            .extension()
            .is_some_and(|x| x.eq_ignore_ascii_case("zip"))
    {
        return Err("Выбери ZIP-архив.".into());
    }
    Ok(Some(path))
}

#[cfg(windows)]
pub(crate) fn folder(path: &Path) -> Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::UI::{Shell::ShellExecuteW, WindowsAndMessaging::SW_SHOWNORMAL};
    let text: Vec<_> = path.as_os_str().encode_wide().chain([0]).collect();
    // SAFETY: an existing instance directory. No executable, arguments, or URL from IPC.
    let result = unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            windows_sys::w!("open"),
            text.as_ptr(),
            std::ptr::null(),
            std::ptr::null(),
            SW_SHOWNORMAL,
        )
    };
    if result as isize <= 32 {
        return Err("Не удалось открыть папку в Проводнике.".into());
    }
    Ok(())
}

#[cfg(not(windows))]
pub(crate) fn pick(_: Picker) -> Result<Option<PathBuf>> {
    Err("Выбор файла доступен в Windows.".into())
}
#[cfg(not(windows))]
pub(crate) fn folder(_: &Path) -> Result<()> {
    Err("Проводник доступен в Windows.".into())
}

pub(super) fn choose() -> Result<Option<PathBuf>> {
    pick(Picker::Mod)
}
