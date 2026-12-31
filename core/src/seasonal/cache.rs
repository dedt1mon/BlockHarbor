//! Each custom cube gets an immutable path. Explorer may cache even a replaced
//! ICO by path and resource index. Only our own verified cache is managed.
use super::color;
use crate::{disk, ensure_real, Result};
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
};

const KEEP: usize = 12;
fn file(rgb: u32) -> String {
    format!("BlockHarbor-4.rgb-{rgb:06x}.ico")
}

fn from_path(path: &Path) -> Option<u32> {
    let name = path.file_name()?.to_str()?;
    let lower = name.to_ascii_lowercase();
    let hex = lower
        .strip_prefix("blockharbor-4.rgb-")?
        .strip_suffix(".ico")?;
    color::parse(&format!("#{hex}"))
}

fn exact(path: &Path, rgb: u32) -> Result<bool> {
    ensure_real(path)?;
    if !path.try_exists().map_err(disk)? {
        return Ok(false);
    }
    let meta = path.metadata().map_err(disk)?;
    if meta.is_file()
        && meta.len() == super::ICONS[0].len() as u64
        && fs::read(path).map_err(disk)? == color::ico(rgb)
    {
        return Ok(true);
    }
    Err("Файл значка заменён вручную.".into())
}

/// Also allow repair of dangling links following removal of a cache entry.
/// The caller supplies the known local app cache, never a shell-provided root.
pub fn owned(root: &Path, icon: &Path) -> bool {
    let Some(rgb) = from_path(icon) else {
        return false;
    };
    let expected = root.join(file(rgb));
    icon.as_os_str().eq_ignore_ascii_case(expected.as_os_str()) && exact(&expected, rgb).is_ok()
}

pub fn prepare(dir: &Path, rgb: u32) -> Result<PathBuf> {
    if rgb > 0xffffff {
        return Err("Проверь цвет логотипа.".into());
    }
    let path = dir.join(file(rgb));
    if !exact(&path, rgb)? {
        fs::create_dir_all(dir).map_err(disk)?;
        ensure_real(dir)?;
        let mut tmp = tempfile::NamedTempFile::new_in(dir).map_err(disk)?;
        tmp.write_all(&color::ico(rgb)).map_err(disk)?;
        // Never replace an icon someone may have put there between checks.
        if let Err(e) = tmp.persist_noclobber(&path) {
            if !exact(&path, rgb)? {
                return Err(disk(e.error));
            }
        }
    }
    Ok(path)
}

/// Called only from the serial publication worker, following successful link
/// updates. Leave locked, unrelated and user-edited files alone.
pub fn trim(dir: &Path, keep: Option<u32>, current: impl Fn() -> bool) {
    if ensure_real(dir).is_err() {
        return;
    }
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut older = Vec::new();
    for e in entries.flatten() {
        if !current() {
            return;
        }
        let p = e.path();
        if let Some(rgb) = from_path(&p) {
            if Some(rgb) != keep && e.file_type().is_ok_and(|t| t.is_file()) {
                if let Ok(time) = e.metadata().and_then(|m| m.modified()) {
                    older.push((time, p, rgb));
                }
            }
        }
    }
    older.sort_unstable_by_key(|v| std::cmp::Reverse(v.0));
    for (_, path, rgb) in older.into_iter().skip(KEEP - usize::from(keep.is_some())) {
        if !current() {
            break;
        }
        if exact(&path, rgb) == Ok(true) && current() {
            let _ = fs::remove_file(path);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn immutable_rgb_files_restore_without_mutating_user_artwork() {
        let t = tempfile::tempdir().unwrap();
        let dir = t.path().join("shell-icons");
        let first = prepare(&dir, 0xc01045).unwrap();
        assert_eq!(first, prepare(&dir, 0xc01045).unwrap());
        assert!(owned(&dir, &first));
        assert!(!owned(t.path(), &first));
        let two = prepare(&dir, 0x1100ee).unwrap();
        assert_ne!(two, first);
        assert_ne!(fs::read(&two).unwrap(), fs::read(&first).unwrap());
        fs::write(&two, b"manual").unwrap();
        assert!(!owned(&dir, &two));
        assert!(prepare(&dir, 0x1100ee).is_err());
        for rgb in 0..16 {
            prepare(&dir, rgb).unwrap();
        }
        trim(&dir, None, || false);
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 18);
        trim(&dir, Some(0xc01045), || true);
        assert!(fs::read_dir(&dir).unwrap().count() <= KEEP + 1);
        assert_eq!(fs::read(&two).unwrap(), b"manual");
        assert_eq!(fs::read(&first).unwrap(), color::ico(0xc01045));
        fs::remove_file(&first).unwrap();
        assert!(owned(&dir, &first));
        assert!(!owned(&dir, &dir.join("other.ico")));
        assert!(prepare(&dir, 0x1000000).is_err());
    }
    #[test]
    #[cfg(unix)]
    fn reject_redirected_cache_and_icon() {
        let t = tempfile::tempdir().unwrap();
        let dir = t.path().join("shell-icons");
        std::os::unix::fs::symlink(t.path(), &dir).unwrap();
        assert!(prepare(&dir, 1).is_err());
        let path = t.path().join(file(1));
        std::os::unix::fs::symlink(t.path().join("missing.ico"), &path).unwrap();
        assert!(prepare(t.path(), 1).is_err());
        assert!(!owned(t.path(), &path));
    }
}
