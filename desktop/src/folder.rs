//! The WebView never selects a filesystem path by string.
use std::path::PathBuf;
use windows::{
    core::{w, HRESULT},
    Win32::{Foundation::ERROR_CANCELLED, System::Com::*, UI::Shell::*},
};

fn dialog(moving: bool) -> windows::core::Result<Option<PathBuf>> {
    // SAFETY: this is a dedicated STA. The shell objects drop before CoUninitialize.
    unsafe {
        let picker: IFileOpenDialog =
            CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER)?;
        picker.SetOptions(
            picker.GetOptions()?
                | FOS_PICKFOLDERS
                | FOS_FORCEFILESYSTEM
                | FOS_PATHMUSTEXIST
                | FOS_NOCHANGEDIR
                | FOS_DONTADDTORECENT
                | FOS_NODEREFERENCELINKS,
        )?;
        if moving {
            picker.SetTitle(w!(
                "Выбери папку для BlockHarbor 4. Лаунчер перезапустится."
            ))?;
            picker.SetOkButtonLabel(w!("Перенести"))?;
        } else {
            picker.SetTitle(w!("Выбери папку BlockHarbor 3.x с файлом settings.sqlite3"))?;
        }
        if let Err(e) = picker.Show(None) {
            if e.code() == HRESULT::from_win32(ERROR_CANCELLED.0) {
                return Ok(None);
            }
            return Err(e);
        }
        let name = picker.GetResult()?.GetDisplayName(SIGDN_FILESYSPATH)?;
        let result = name.to_string();
        CoTaskMemFree(Some(name.0.cast()));
        Ok(Some(PathBuf::from(result?)))
    }
}
pub fn choose() -> bh_core::Result<Option<PathBuf>> {
    choose_folder(false)
}
pub(super) fn choose_folder(moving: bool) -> bh_core::Result<Option<PathBuf>> {
    const ERROR: &str = "Не удалось открыть окно выбора папки.";
    std::thread::Builder::new()
        .name("bh-folder".into())
        .spawn(move || {
            // SAFETY: balance each successful COM initialization on this same thread.
            unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED).ok()? };
            let result = dialog(moving);
            unsafe { CoUninitialize() };
            result
        })
        .map_err(|_| ERROR)?
        .join()
        .map_err(|_| ERROR)?
        .map_err(|_| ERROR.into())
}
