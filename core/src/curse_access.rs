//! R27 could save a personal credential. Never open or move it. Only the
//! explicit removal of all Development data also retires the old vault entry.
#[cfg(windows)]
pub(crate) fn forget_legacy() -> crate::Result<()> {
    use windows_sys::{
        w,
        Win32::{
            Foundation::{GetLastError, ERROR_NOT_FOUND},
            Security::Credentials::{CredDeleteW, CRED_TYPE_GENERIC},
        },
    };
    // SAFETY: the constant target is NUL terminated and specific to R27.
    unsafe {
        if CredDeleteW(
            w!("BlockHarbor.V4/CurseForge/v1"),
            CRED_TYPE_GENERIC,
            0,
        ) == 0
            && GetLastError() != ERROR_NOT_FOUND
        {
            return Err("CURSE_KEY_STORAGE".into());
        }
    }
    Ok(())
}
