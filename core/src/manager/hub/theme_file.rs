//! Native theme file boundary. Only the common dialog supplies a path.
use crate::{archives::open_local, packs::native, profiles::one_link, safe_part, Result};
use std::io::{ErrorKind, Read, Write};
use std::path::{Component, Path, PathBuf};

pub(super) const MAX_BYTES: usize = 16 * 1024;
const READ: &str = "themeRead";
const WRITE: &str = "themeWrite";
const EXISTS: &str = "themeExists";

#[cfg(windows)]
fn choose(save: bool) -> Result<Option<PathBuf>> {
    native::theme_path(save).map_err(|_| "themeDialog".into())
}

#[cfg(not(windows))]
fn choose(_: bool) -> Result<Option<PathBuf>> {
    Err("themeDialog".into())
}

fn check_size(size: u64) -> Result<()> {
    if size == 0 {
        Err("themeJson".into())
    } else if size > MAX_BYTES as u64 {
        Err("themeSize".into())
    } else {
        Ok(())
    }
}

pub(super) fn read_file(path: &Path) -> Result<Vec<u8>> {
    if !path.is_absolute()
        || !path.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("json"))
        || !path.components().all(|part| match part {
            Component::Normal(name) => name.to_str().is_some_and(safe_part),
            Component::RootDir => true,
            #[cfg(windows)]
            Component::Prefix(p) => matches!(p.kind(), std::path::Prefix::Disk(_)),
            _ => false,
        })
    {
        return Err(READ.into());
    }
    let (file, meta) = open_local(path, READ).map_err(|_| READ)?;
    if !one_link(path, &meta) {
        return Err(READ.into());
    }
    check_size(meta.len())?;
    // A file can grow or be truncated after the initial length check.
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    file.take(MAX_BYTES as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| READ)?;
    check_size(bytes.len() as u64)?;
    if bytes.len() as u64 != meta.len() {
        return Err(READ.into());
    }
    Ok(bytes)
}

pub(super) fn open() -> Result<Option<Vec<u8>>> {
    choose(false)?.as_deref().map(read_file).transpose()
}

pub(super) fn write_file(data: &Path, path: &Path, bytes: &[u8]) -> Result<()> {
    check_size(bytes.len() as u64)?;
    native::check_output(path, data, "json").map_err(|_| {
        if path.is_file() { EXISTS } else { WRITE }
    })?;
    // Stage on the destination volume. No partial file or overwrite if
    // another process claims the filename while the bytes are being saved.
    let mut temp = tempfile::Builder::new()
        .suffix(".part")
        .tempfile_in(path.parent().ok_or(WRITE)?)
        .map_err(|_| WRITE)?;
    temp.write_all(bytes).map_err(|_| WRITE)?;
    temp.as_file().sync_all().map_err(|_| WRITE)?;
    temp.persist_noclobber(path).map_err(|error| {
        if error.error.kind() == ErrorKind::AlreadyExists {
            EXISTS
        } else {
            WRITE
        }
    })?;
    Ok(())
}

pub(super) fn save(data: &Path, bytes: &[u8]) -> Result<bool> {
    check_size(bytes.len() as u64)?;
    let Some(mut path) = choose(true)? else {
        return Ok(false);
    };
    // The Windows dialog supplies the final .json for ordinary names.
    // Complete the compound extension if a name ends at ".bhtheme".
    if path.extension().is_some_and(|e| e.eq_ignore_ascii_case("bhtheme")) {
        path.set_extension("bhtheme.json");
    }
    write_file(data, &path, bytes)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn theme_json_is_bounded_and_never_overwritten() {
        let dir = tempfile::tempdir().unwrap();
        let data = dir.path().join("Данные");
        fs::create_dir(&data).unwrap();
        let path = dir.path().join("Сумерки.bhtheme.json");
        let bytes = vec![b' '; MAX_BYTES];
        write_file(&data, &path, &bytes).unwrap();
        assert_eq!(read_file(&path).unwrap(), bytes);
        assert_eq!(write_file(&data, &path, b"{}").unwrap_err(), EXISTS);
        assert_eq!(fs::read(&path).unwrap(), bytes);
        let custom = dir.path().join("Sky.JSON");
        write_file(&data, &custom, b"{}").unwrap();
        assert_eq!(read_file(&custom).unwrap(), b"{}");
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 3);
    }

    #[test]
    fn invalid_theme_files_leave_no_partial_output() {
        let dir = tempfile::tempdir().unwrap();
        let data = dir.path().join("Profile");
        fs::create_dir(&data).unwrap();
        let path = dir.path().join("BlockHarbor.bhtheme.json");
        for (bytes, expected) in [(vec![], "themeJson"), (vec![0; MAX_BYTES + 1], "themeSize")] {
            assert_eq!(write_file(&data, &path, &bytes).unwrap_err(), expected);
            assert!(!path.exists());
            fs::write(&path, bytes).unwrap();
            assert_eq!(read_file(&path).unwrap_err(), expected);
            fs::remove_file(&path).unwrap();
        }
        for bad in [
            dir.path().join("theme.zip"),
            data.join("private.json"),
            dir.path().join("missing/theme.json"),
        ] {
            assert_eq!(write_file(&data, &bad, b"{}").unwrap_err(), WRITE);
            assert!(!bad.exists());
        }
        fs::write(dir.path().join("theme.txt"), b"{}").unwrap();
        assert_eq!(read_file(&dir.path().join("theme.txt")).unwrap_err(), READ);
        assert_eq!(read_file(Path::new("relative.json")).unwrap_err(), READ);
        assert_eq!(read_file(&path).unwrap_err(), READ);
    }

    #[cfg(unix)]
    #[test]
    fn theme_io_ignores_redirected_paths_and_hard_links() {
        let dir = tempfile::tempdir().unwrap();
        let data = dir.path().join("Data");
        fs::create_dir(&data).unwrap();
        let original = data.join("settings.json");
        fs::write(&original, b"private").unwrap();
        let alias = dir.path().join("alias");
        std::os::unix::fs::symlink(&data, &alias).unwrap();
        assert_eq!(read_file(&alias.join("settings.json")).unwrap_err(), READ);
        assert_eq!(write_file(&data, &alias.join("new.json"), b"{}").unwrap_err(), WRITE);
        let linked = dir.path().join("hard.json");
        fs::hard_link(&original, &linked).unwrap();
        assert_eq!(read_file(&linked).unwrap_err(), READ);
        assert_eq!(fs::read(&original).unwrap(), b"private");
        assert!(!data.join("new.json").exists());
    }

    #[cfg(not(windows))]
    #[test]
    fn unavailable_theme_dialog_has_no_default_location() {
        let dir = tempfile::tempdir().unwrap();
        assert_eq!(open().unwrap_err(), "themeDialog");
        assert_eq!(save(dir.path(), b"{}").unwrap_err(), "themeDialog");
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 0);
    }
}
