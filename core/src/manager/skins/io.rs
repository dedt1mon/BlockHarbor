//! Only the native file chooser can grant a path. Browser drops carry bytes.
use super::{candidate, Result, Value};
use crate::{disk, ensure_real, packs::native, profiles::one_link, safe_part};
use std::fs;
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};
const FILE: &str = "Выбери PNG, BMP или TGA на локальном диске.";
const DAMAGED: &str = "Файл скина отсутствует или повреждён. Удали запись и добавь его заново.";

#[cfg(windows)]
fn choose(save: bool) -> Result<Option<PathBuf>> {
    native::skin_path(save)
}
#[cfg(all(not(windows), debug_assertions))]
fn choose(save: bool) -> Result<Option<PathBuf>> {
    Ok(std::env::var_os(if save {
        "BH_TEST_SKIN_SAVE"
    } else {
        "BH_TEST_SKIN_OPEN"
    })
    .filter(|p| !p.is_empty())
    .map(PathBuf::from))
}
#[cfg(all(not(windows), not(debug_assertions)))]
fn choose(_: bool) -> Result<Option<PathBuf>> {
    Err("Открой окно выбора файла в Windows.".into())
}

pub(super) fn read(path: &Path, max: usize) -> Result<Vec<u8>> {
    ensure_real(path)?;
    let meta = fs::symlink_metadata(path).map_err(disk)?;
    if !meta.is_file() || !one_link(path, &meta) || meta.len() == 0 || meta.len() > max as u64 {
        return Err(DAMAGED.into());
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    let file = fs::File::open(path).map_err(disk)?;
    let opened = file.metadata().map_err(disk)?;
    if !opened.is_file() || !one_link(path, &opened) {
        return Err(DAMAGED.into());
    }
    file.take(max as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(disk)?;
    if bytes.len() as u64 != meta.len() {
        return Err(DAMAGED.into());
    }
    Ok(bytes)
}
fn check_path(path: &Path) -> Result<()> {
    if !path.is_absolute()
        || !path.components().all(|c| match c {
            Component::Normal(n) => n.to_str().is_some_and(safe_part),
            Component::RootDir | Component::Prefix(_) => true,
            _ => false,
        })
        || !path
            .extension()
            .is_some_and(|e| ["png", "bmp", "tga"].iter().any(|ext| e.eq_ignore_ascii_case(ext)))
    {
        return Err(FILE.into());
    }
    ensure_real(path)
}
pub(super) fn pick_cape() -> Result<Option<bh_skin::Imported>> {
    #[cfg(windows)]
    let choice = native::cape_path()?;
    #[cfg(not(windows))]
    let choice = choose(false)?;
    let Some(path) = choice else { return Ok(None) };
    check_path(&path)?;
    let bytes = read(&path, bh_skin::MAX_IMPORT).map_err(|_| super::store::CAPE_FORMAT)?;
    bh_skin::local(bytes, true).map(Some).map_err(|_| super::store::CAPE_FORMAT.into())
}

pub(super) fn load(path: &Path) -> Result<(String, bh_skin::Imported)> {
    check_path(path)?;
    if fs::symlink_metadata(path).map_err(disk)?.len() > bh_skin::MAX_IMPORT as u64 {
        return Err(super::validation_error("SKIN_TOO_LARGE".into()));
    }
    let bytes = read(path, bh_skin::MAX_IMPORT)?;
    let normalized = bh_skin::local(bytes, false).map_err(super::validation_error)?;
    let name = path.file_stem().and_then(|v| v.to_str()).unwrap_or("Скин");
    Ok((super::store::suggestion(name), normalized))
}
pub(super) fn pick_wear() -> Result<Option<(String, bh_skin::Imported)>> {
    choose(false)?.as_deref().map(load).transpose()
}
pub(super) fn import(path: &Path) -> Result<Value> {
    let (name, normalized) = load(path)?;
    Ok(candidate(&name, &normalized))
}
pub(super) fn pick() -> Result<Value> {
    choose(false)?
        .as_deref()
        .map(import)
        .transpose()
        .map(|x| x.unwrap_or(Value::Null))
}
// Only remove auxiliary files which still have the launcher marker and
// refer to the exact bytes written. Ignore foreign files in this directory.
const MARKER: &[u8] = b"BH_PREVIEW_1\n";
const HEADER: usize = MARKER.len() + 64;

/// Look up a preview's cache identity without reading or decoding the sheet.
/// This header is only a hint. Every actual use verifies the body and its
/// relationship to the separately stored compatibility texture.
pub(super) fn detail_info(path: &Path) -> Result<Option<(String, usize)>> {
    ensure_real(path)?;
    if !path.try_exists().map_err(disk)? {
        return Ok(None);
    }
    let meta = fs::symlink_metadata(path).map_err(disk)?;
    if !meta.is_file() || !one_link(path, &meta) {
        return Err(DAMAGED.into());
    }
    let mut file = fs::File::open(path).map_err(disk)?;
    let meta = file.metadata().map_err(disk)?;
    if !meta.is_file() || !one_link(path, &meta)
        || meta.len() <= HEADER as u64
        || meta.len() > (bh_skin::MAX_IMPORT + HEADER) as u64 {
        return Err(DAMAGED.into());
    }
    let mut header = [0; HEADER];
    file.read_exact(&mut header).map_err(disk)?;
    let id = header.strip_prefix(MARKER)
        .filter(|id| id.iter().all(u8::is_ascii_hexdigit))
        .ok_or(DAMAGED)?;
    Ok(Some((String::from_utf8_lossy(id).into_owned(), meta.len() as usize - HEADER)))
}
pub(super) fn read_detail(path: &Path) -> Result<Vec<u8>> {
    let mut bytes = read(path, bh_skin::MAX_IMPORT + HEADER)?;
    let (sum, png) = bytes
        .strip_prefix(MARKER)
        .and_then(|n| n.split_at_checked(64))
        .ok_or(DAMAGED)?;
    if bh_skin::digest(png).as_bytes() != sum {
        return Err(DAMAGED.into());
    }
    bytes.drain(..HEADER);
    Ok(bytes)
}
pub(super) fn write_detail(path: &Path, png: &[u8]) -> Result<()> {
    let mut staged = tempfile::Builder::new()
        .suffix(".part")
        .tempfile_in(path.parent().ok_or(FILE)?)
        .map_err(disk)?;
    staged.write_all(MARKER).map_err(disk)?;
    staged
        .write_all(bh_skin::digest(png).as_bytes())
        .map_err(disk)?;
    staged.write_all(png).map_err(disk)?;
    staged.as_file().sync_all().map_err(disk)?;
    staged.persist_noclobber(path).map_err(|e| disk(e.error))?;
    Ok(())
}
pub(super) fn export(path: &Path, data: &Path, png: &[u8]) -> Result<()> {
    native::check_output(path, data, "png")?;
    let mut staged = tempfile::Builder::new()
        .suffix(".part")
        .tempfile_in(path.parent().ok_or(FILE)?)
        .map_err(disk)?;
    staged.write_all(png).map_err(disk)?;
    staged.as_file().sync_all().map_err(disk)?;
    staged.persist_noclobber(path).map_err(|e| disk(e.error))?;
    Ok(())
}
pub(super) fn save(data: &Path, png: &[u8]) -> Result<Value> {
    let Some(path) = choose(true)? else {
        return Ok(Value::Bool(false));
    };
    export(&path, data, png)?;
    Ok(Value::Bool(true))
}
