//! File dialogs and network boundaries for synchronization. The interface
//! supplies neither an output path nor a directory to traverse.
mod artifacts;
mod link;
#[cfg(test)]
mod tests;

use super::super::{scan::check, Work};
use crate::{disk, ensure_real, packs::native, profiles::one_link, safe_part, Result};
use bh_sync::{ModFile, MAX_BYTES};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};

const SIZE: &str = "Манифест пуст или больше 4 МиБ.";
const NAME: &str = "Выбери обычный файл с расширением .bhsync.json на локальном диске.";

#[cfg(windows)]
fn choose(write: bool) -> Result<Option<PathBuf>> {
    Ok(native::sync_path(write)?.map(|path| if write { export_name(path) } else { path }))
}

// Windows appends only the final extension if a custom base name replaces
// the suggested one. Preserve the two-part extension the Open dialog filters.
#[cfg(any(windows, test))]
fn export_name(mut path: PathBuf) -> PathBuf {
    if path
        .extension()
        .is_none_or(|s| s.eq_ignore_ascii_case("bhsync") || s.eq_ignore_ascii_case("json"))
        && !path
            .file_name()
            .and_then(|s| s.to_str())
            .is_some_and(|name| name.to_ascii_lowercase().ends_with(".bhsync.json"))
    {
        path.set_extension("bhsync.json");
    }
    path
}

// Provide the Linux UI harness with the same constraints as the Windows
// dialog. No environment override is compiled into the Windows application.
#[cfg(all(not(windows), debug_assertions))]
fn choose(write: bool) -> Result<Option<PathBuf>> {
    Ok(std::env::var_os(if write {
        "BH_TEST_SYNC_SAVE"
    } else {
        "BH_TEST_SYNC_OPEN"
    })
    .filter(|s| !s.is_empty())
    .map(PathBuf::from))
}

#[cfg(all(not(windows), not(debug_assertions)))]
fn choose(_: bool) -> Result<Option<PathBuf>> {
    Err("Выбор манифеста доступен в Windows.".into())
}

fn check_name(path: &Path) -> Result<()> {
    if !path.is_absolute()
        || !path.components().all(|c| match c {
            Component::Normal(name) => name.to_str().is_some_and(safe_part),
            Component::RootDir | Component::Prefix(_) => true,
            _ => false,
        })
        || !path.file_name().and_then(|s| s.to_str()).is_some_and(|s| {
            s.len() > ".bhsync.json".len() && s.to_ascii_lowercase().ends_with(".bhsync.json")
        })
    {
        return Err(NAME.into());
    }
    ensure_real(path)
}

fn read_file(path: &Path) -> Result<Vec<u8>> {
    check_name(path)?;
    let meta = fs::symlink_metadata(path).map_err(disk)?;
    if !meta.is_file() || !one_link(path, &meta) {
        return Err(NAME.into());
    }
    if !(1..=MAX_BYTES as u64).contains(&meta.len()) {
        return Err(SIZE.into());
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    File::open(path)
        .map_err(disk)?
        .take(MAX_BYTES as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(disk)?;
    if bytes.len() as u64 != meta.len() {
        return Err("Манифест изменился во время чтения. Открой его заново.".into());
    }
    Ok(bytes)
}

pub(super) fn open() -> Result<Option<Vec<u8>>> {
    choose(false)?.as_deref().map(read_file).transpose()
}

fn write_file(bytes: &[u8], data: &Path, path: &Path) -> Result<()> {
    if !(1..=MAX_BYTES).contains(&bytes.len()) {
        return Err(SIZE.into());
    }
    check_name(path)?;
    native::check_output(path, data, "json")?;
    let mut file = tempfile::Builder::new()
        .suffix(".part")
        .tempfile_in(path.parent().ok_or(NAME)?)
        .map_err(disk)?;
    file.write_all(bytes).map_err(disk)?;
    file.as_file().sync_all().map_err(disk)?;
    file.persist_noclobber(path).map_err(|e| disk(e.error))?;
    Ok(())
}

pub(super) fn save(bytes: &[u8], data: &Path) -> Result<bool> {
    let Some(path) = choose(true)? else {
        return Ok(false);
    };
    write_file(bytes, data, &path)?;
    Ok(true)
}

pub(super) fn remote(work: &Work, url: &str) -> Result<Vec<u8>> {
    check(&work.stop)?;
    link::get(work, url)
}

pub(super) fn downloads(work: &Work, jobs: &[(&ModFile, PathBuf)]) -> Result<()> {
    check(&work.stop)?;
    if jobs.is_empty() {
        return Ok(());
    }
    artifacts::fetch(work, jobs)
}
