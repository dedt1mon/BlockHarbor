//! Extra cache discriminator for replacements and edits that preserve size and mtime.
use std::{fs, path::Path};

#[cfg(unix)]
pub(crate) fn file_identity(_: &Path, meta: &fs::Metadata) -> Option<String> {
    use std::os::unix::fs::MetadataExt;
    Some(format!(
        "{}:{}:{}:{}",
        meta.dev(),
        meta.ino(),
        meta.ctime(),
        meta.ctime_nsec()
    ))
}

#[cfg(windows)]
pub(crate) fn file_identity(path: &Path, _: &fs::Metadata) -> Option<String> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        FileBasicInfo, GetFileInformationByHandleEx, FILE_BASIC_INFO,
    };
    let file = fs::File::open(path).ok()?;
    let mut info = FILE_BASIC_INFO::default();
    // SAFETY: the live file handle and correctly sized output buffer
    // outlive this synchronous FileBasicInfo call.
    let ok = unsafe {
        GetFileInformationByHandleEx(
            file.as_raw_handle(),
            FileBasicInfo,
            (&mut info as *mut FILE_BASIC_INFO).cast(),
            std::mem::size_of::<FILE_BASIC_INFO>() as u32,
        )
    };
    (ok != 0 && info.ChangeTime != 0).then(|| format!("{}:{}", info.CreationTime, info.ChangeTime))
}

#[cfg(not(any(windows, unix)))]
pub(crate) fn file_identity(_: &Path, _: &fs::Metadata) -> Option<String> {
    None
}
