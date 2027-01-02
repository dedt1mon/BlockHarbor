//! Only the native Windows picker supplies local paths. The UI can request
//! the dialog, but cannot select a destination or cause an overwrite.
use crate::{disk, ensure_real, safe_part, Result};
use std::path::{Component, Path, PathBuf};

const PATH: &str = "Выбери обычный файл на локальном диске.";
const EXISTS: &str = "Файл с таким именем уже существует. Выбери другое имя.";

pub(crate) fn check_output<'a>(dest: &'a Path, data: &Path, ext: &str) -> Result<&'a str> {
    let outside = match ext {
        "png" => "Сохрани PNG вне папки данных лаунчера.",
        "zip" => "Сохрани ZIP вне папки данных лаунчера.",
        "json" => "Сохрани файл JSON вне папки данных лаунчера.",
        _ => return Err(PATH.into()),
    };
    if !dest.is_absolute() {
        return Err(PATH.into());
    }
    for c in dest.components() {
        match c {
            Component::Normal(n) => {
                let text = n.to_str().ok_or(PATH)?;
                if !safe_part(text) {
                    return Err(PATH.into());
                }
                if matches!(
                    text.to_ascii_lowercase().as_str(),
                    "blockharbor" | "blockharbor-dev" | "blockharbor-dev4" | "blockharbor-4" | "blockharbor development" | "blockharbor-development-d1" | "blockharbor-development-d1-backups"
                ) {
                    return Err(outside.into());
                }
            }
            #[cfg(windows)]
            Component::Prefix(p) if !matches!(p.kind(), std::path::Prefix::Disk(_)) => {
                return Err(PATH.into())
            }
            Component::Prefix(_) | Component::RootDir => {}
            _ => return Err(PATH.into()),
        }
    }
    let filename = dest.file_name().and_then(|s| s.to_str()).ok_or(PATH)?;
    if !dest
        .extension()
        .is_some_and(|s| s.eq_ignore_ascii_case(ext))
    {
        return Err(format!("Для экспорта выбери расширение .{ext}."));
    }
    ensure_real(dest)?;
    let parent = dest.parent().ok_or(PATH)?.canonicalize().map_err(disk)?;
    let data = data.canonicalize().map_err(disk)?;
    if parent.starts_with(&data)
        || parent
            .ancestors()
            .any(|a| a.as_os_str().eq_ignore_ascii_case(data.as_os_str()))
    {
        return Err(outside.into());
    }
    if dest.try_exists().map_err(disk)? {
        return Err(EXISTS.into());
    }
    Ok(filename)
}

#[cfg(windows)]
pub(super) fn choose(export: Option<&str>) -> Result<Option<PathBuf>> {
    picker(export.map_or(Dialog::Import, Dialog::Pack))
}

#[cfg(windows)]
pub(crate) fn report_path(stem: &str) -> Result<Option<PathBuf>> {
    picker(Dialog::Report(stem))
}

#[cfg(windows)]
pub(crate) fn sync_path(save: bool) -> Result<Option<PathBuf>> {
    picker(Dialog::Sync(save))
}

#[cfg(windows)]
pub(crate) fn theme_path(save: bool) -> Result<Option<PathBuf>> {
    picker(Dialog::Theme(save))
}

#[cfg(windows)]
pub(crate) fn cape_path() -> Result<Option<PathBuf>> {
    picker(Dialog::Cape)
}

#[cfg(windows)]
pub(crate) fn skin_path(save: bool) -> Result<Option<PathBuf>> {
    picker(Dialog::Skin(save))
}

#[cfg(windows)]
pub(crate) fn screenshot_path(stem: &str) -> Result<Option<PathBuf>> {
    picker(Dialog::Screenshot(stem))
}

#[cfg(windows)]
pub(crate) fn update_path() -> Result<Option<PathBuf>> {
    picker(Dialog::Update)
}

#[cfg(windows)]
enum Dialog<'a> {
    Update,
    Screenshot(&'a str),
    Import,
    Pack(&'a str),
    Report(&'a str),
    Sync(bool),
    Theme(bool),
    Skin(bool),
    Cape,
}

#[cfg(windows)]
fn picker(mode: Dialog<'_>) -> Result<Option<PathBuf>> {
    use std::{ffi::OsString, os::windows::ffi::OsStringExt, path::Prefix};
    use windows_sys::Win32::UI::Controls::Dialogs::*;
    let pack = matches!(mode, Dialog::Import);
    let (title, filter, default_ext, export) = match mode {
        Dialog::Screenshot(stem) => (
            windows_sys::w!("Сохранить копию скриншота"),
            "Скриншот PNG (*.png)\0*.png\0\0",
            windows_sys::w!("png"),
            Some((stem, "png")),
        ),
        Dialog::Update => (
            windows_sys::w!("Открыть обновление BlockHarbor"),
            "Обновление лаунчера (*.bhupdate)\0*.bhupdate\0\0",
            windows_sys::w!("bhupdate"),
            None,
        ),
        Dialog::Import => (
            windows_sys::w!("Импортировать сборку"),
            "Сборки Minecraft (*.mrpack, *.zip)\0*.mrpack;*.zip\0Modrinth (*.mrpack)\0*.mrpack\0BlockHarbor (*.zip)\0*.zip\0\0",
            std::ptr::null(),
            None,
        ),
        Dialog::Pack(stem) => (
            windows_sys::w!("Сохранить сборку в новый ZIP"),
            "Сборка BlockHarbor (*.zip)\0*.zip\0\0",
            windows_sys::w!("zip"),
            Some((stem, "zip")),
        ),
        Dialog::Report(stem) => (
            windows_sys::w!("Сохранить отчёт"),
            "Отчёт BlockHarbor (*.json)\0*.json\0\0",
            windows_sys::w!("json"),
            Some((stem, "json")),
        ),
        Dialog::Cape => (
            windows_sys::w!("Выбрать плащ Minecraft"),
            "Плащ Minecraft (PNG, BMP, TGA)\0*.png;*.bmp;*.tga\0\0",
            windows_sys::w!("png"),
            None,
        ),
        Dialog::Skin(write) => (
            if write {windows_sys::w!("Сохранить скин в новый файл")}else{windows_sys::w!("Выбрать скин Minecraft")},
            if write { "Скин Minecraft (*.png)\0*.png\0\0" } else { "Скин Minecraft (PNG, BMP, TGA)\0*.png;*.bmp;*.tga\0\0" },
            windows_sys::w!("png"),
            write.then_some(("BlockHarbor-Skin", "png")),
        ),
        Dialog::Theme(write) => (
            if write {
                windows_sys::w!("Выгрузить оформление")
            } else {
                windows_sys::w!("Загрузить оформление")
            },
            "Оформление BlockHarbor (*.bhtheme.json)\0*.bhtheme.json\0JSON (*.json)\0*.json\0\0",
            windows_sys::w!("json"),
            write.then_some(("BlockHarbor.bhtheme", "json")),
        ),
        Dialog::Sync(write) => (
            if write {
                windows_sys::w!("Сохранить манифест модов")
            } else {
                windows_sys::w!("Выбрать манифест модов")
            },
            "Манифест BlockHarbor (*.bhsync.json)\0*.bhsync.json\0\0",
            windows_sys::w!("json"),
            write.then_some(("BlockHarbor.bhsync", "json")),
        ),
    };
    let save = export.is_some();
    let filter: Vec<_> = filter.encode_utf16().collect();
    let mut buffer = vec![0u16; 32768];
    if let Some((stem, ext)) = export {
        let stem = stem.trim_matches([' ', '.']);
        let name = if safe_part(stem) && stem.len() + 1 + ext.len() <= 255 {
            format!("{stem}.{ext}")
        } else {
            format!("BlockHarbor.{ext}")
        };
        for (slot, ch) in buffer.iter_mut().zip(name.encode_utf16()) {
            *slot = ch;
        }
    }
    let flags = OFN_EXPLORER
        | OFN_PATHMUSTEXIST
        | OFN_HIDEREADONLY
        | OFN_NOCHANGEDIR
        | OFN_NODEREFERENCELINKS
        | OFN_DONTADDTORECENT;
    let mut dialog = OPENFILENAMEW {
        lStructSize: std::mem::size_of::<OPENFILENAMEW>() as u32,
        lpstrFile: buffer.as_mut_ptr(),
        nMaxFile: buffer.len() as u32,
        lpstrFilter: filter.as_ptr(),
        nFilterIndex: 1,
        lpstrTitle: title,
        lpstrDefExt: default_ext,
        Flags: if save {
            flags | OFN_NOTESTFILECREATE
        } else {
            flags | OFN_FILEMUSTEXIST
        },
        ..Default::default()
    };
    // SAFETY: all input and output buffers are live on this thread until the
    // synchronous common dialog returns. No hook or user callbacks.
    let result = unsafe {
        if save {
            GetSaveFileNameW(&mut dialog)
        } else {
            GetOpenFileNameW(&mut dialog)
        }
    };
    if result == 0 {
        // SAFETY: read the extended dialog status on its calling thread.
        if unsafe { CommDlgExtendedError() } == 0 {
            return Ok(None);
        }
        return Err("Windows не удалось открыть окно выбора файла.".into());
    }
    let end = buffer.iter().position(|v| *v == 0).ok_or(PATH)?;
    let path = PathBuf::from(OsString::from_wide(&buffer[..end]));
    if !path.is_absolute()
        || !matches!(path.components().next(),Some(Component::Prefix(p)) if matches!(p.kind(),Prefix::Disk(_)))
    {
        return Err(PATH.into());
    }
    if !save
        && pack
        && !path
            .extension()
            .is_some_and(|x| x.eq_ignore_ascii_case("zip") || x.eq_ignore_ascii_case("mrpack"))
    {
        return Err("Выбери файл .mrpack или .zip.".into());
    }
    Ok(Some(path))
}

#[cfg(not(windows))]
pub(super) fn choose(_: Option<&str>) -> Result<Option<PathBuf>> {
    Err("Для выбора архива открой лаунчер в Windows.".into())
}

#[cfg(not(windows))]
pub(crate) fn report_path(_: &str) -> Result<Option<PathBuf>> {
    Err("Для сохранения отчёта открой лаунчер в Windows.".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn save_dialog_formats_cannot_be_substituted_or_overwritten() {
        let dir = tempfile::tempdir().unwrap();
        let data = dir.path().join("Данные");
        fs::create_dir(&data).unwrap();
        let json = dir.path().join("Отчёт.JSON");
        let zip = dir.path().join("Сборка.zip");
        assert_eq!(check_output(&json, &data, "json").unwrap(), "Отчёт.JSON");
        assert_eq!(check_output(&zip, &data, "zip").unwrap(), "Сборка.zip");
        assert!(check_output(&json, &data, "zip").is_err());
        assert!(check_output(&zip, &data, "json").is_err());
        assert!(check_output(&data.join("отчёт.json"), &data, "json").is_err());
        assert!(check_output(Path::new("other.json"), &data, "json").is_err());
        assert!(!json.exists());
        fs::write(&json, "private").unwrap();
        assert!(check_output(&json, &data, "json").is_err());
        assert_eq!(fs::read_to_string(&json).unwrap(), "private");
    }

    #[cfg(not(windows))]
    #[test]
    fn saving_never_uses_an_implicit_default_destination() {
        assert!(report_path("diagnostics").is_err());
    }
}
