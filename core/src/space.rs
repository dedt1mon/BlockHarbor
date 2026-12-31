//! A preflight for one deduplicated batch. Extraction, receipts and unknown
//! content lengths are left to the normal write-time disk error handling.
use crate::{Artifact, Ctx, Result};

#[cfg(any(windows, test))]
fn check_budget(
    files: &[Artifact],
    available: u64,
    mut cached: impl FnMut(&Artifact) -> Result<bool>,
) -> Result<()> {
    // When the entire batch fits, avoid reading and hashing the cache twice.
    let total = files
        .iter()
        .filter_map(|file| file.size)
        .fold(0u64, u64::saturating_add);
    if total <= available {
        return Ok(());
    }

    let mut needed = 0u64;
    for file in files {
        if let Some(size) = file.size {
            if size > 0 && !cached(file)? {
                // Downloads use a temporary file before replacing stale data.
                needed = needed.saturating_add(size);
            }
        }
    }
    if needed > available {
        let missing_mib = (needed - available).div_ceil(1024 * 1024);
        return Err(format!("Недостаточно места для загрузки. Освободи ещё {missing_mib} МиБ на диске с папкой игры и повтори установку."));
    }
    Ok(())
}

#[cfg(windows)]
pub(crate) fn available_on(root: &std::path::Path) -> Option<u64> {
    volume(root).map(|v| v.0)
}

#[cfg(windows)]
pub(crate) fn volume(root: &std::path::Path) -> Option<(u64, u64)> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;

    let path: Vec<u16> = root.as_os_str().encode_wide().chain([0]).collect();
    let mut available = 0u64;
    let mut capacity = 0u64;
    // SAFETY: path is a live NUL-terminated UTF-16 buffer for the duration
    // of the call. Both counters are for the calling user, taking quotas into account.
    let ok = unsafe {
        GetDiskFreeSpaceExW(
            path.as_ptr(),
            &mut available,
            &mut capacity,
            std::ptr::null_mut(),
        )
    };
    (ok != 0).then_some((available, capacity))
}

#[cfg(windows)]
pub fn check(ctx: &Ctx, files: &[Artifact]) -> Result<()> {
    ctx.check()?;
    let Some(available) = available_on(&ctx.root) else {
        // This is advisory. Some volumes cannot report available space.
        return Ok(());
    };
    check_budget(files, available, |file| {
        ctx.check()?;
        ctx.verified(file, &ctx.resolve(&file.path)?)
    })
}

#[cfg(not(windows))]
pub fn check(ctx: &Ctx, _files: &[Artifact]) -> Result<()> {
    ctx.check()
}

// The previous JARs remain on the same volume. Only downloads and
// the transaction journal need additional space. Check before staging
// each batch and once more before the first move.
pub(crate) fn mod_updates(root: &std::path::Path, bytes: u64) -> Result<()> {
    #[cfg(windows)]
    let available = available_on(root);
    #[cfg(not(windows))]
    let available = {
        let _ = root;
        None
    };
    update_budget(bytes, available)
}
fn update_budget(bytes: u64, available: Option<u64>) -> Result<()> {
    const MIB: u64 = 1024 * 1024;
    if let Some(available) = available {
        let needed = bytes.saturating_add(32 * MIB);
        if needed > available {
            return Err(format!(
                "Для обновления модов и журнала отката освободи ещё {} МиБ на диске сборки.",
                (needed - available).div_ceil(MIB)
            ));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn update_reserves_room_for_the_journal_and_handles_unknown_quota() {
        const MIB: u64 = 1024 * 1024;
        assert!(update_budget(2 * MIB, Some(34 * MIB)).is_ok());
        assert!(update_budget(2 * MIB, Some(34 * MIB - 1))
            .unwrap_err()
            .contains("1 МиБ"));
        assert!(update_budget(0, Some(0)).is_err());
        assert!(update_budget(u64::MAX, Some(MIB)).is_err());
        assert!(update_budget(10, None).is_ok());
    }
    fn item(size: Option<u64>) -> Artifact {
        Artifact {
            url: String::new(),
            path: Default::default(),
            sha1: None,
            size,
        }
    }

    #[test]
    fn only_uncached_known_downloads_use_space() {
        let files = [item(Some(9)), item(None), item(Some(0)), item(Some(5))];
        let cached = |file: &Artifact| {
            assert!(file.size.is_some_and(|s| s > 0));
            Ok(file.size == Some(9))
        };
        assert!(check_budget(&files, 5, cached).is_ok());
        assert!(check_budget(&files, 4, cached).is_err());
        assert!(check_budget(&files, 0, |_| Ok(true)).is_ok());
        assert!(check_budget(&files, 14, |_| panic!("unexpected cache scan")).is_ok());
    }

    #[test]
    fn overflow_cannot_hide_a_shortfall() {
        let files = [item(Some(u64::MAX)), item(Some(1))];
        assert!(check_budget(&files, 10, |_| Ok(false)).is_err());
    }
}
