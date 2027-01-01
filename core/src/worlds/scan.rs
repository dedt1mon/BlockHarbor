//! World identity is the exact registered directory name, never LevelName.
//! Reading a world does not create saves/, session.lock or any other file.
mod copy;
pub(super) mod maps;
mod nbt;

use super::Work;
use crate::{disk, ensure_real, linked, profiles::one_link, safe_part, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde::Serialize;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

const MIB: usize = 1024 * 1024;
const INVALID: &str = "Нет такого мира в выбранной сборке. Обнови список миров.";
const BLOCKED: &str = "В папке мира есть ссылка или недоступный файл. Проверь файлы на диске.";
const CHANGED: &str = "Мир изменился во время операции. Закрой игру и повтори попытку.";
const BUSY: &str = "Сейчас мир занят. Выйди из мира и закрой игру перед изменением.";
const LARGE: &str = "Слишком много папок или файлов в мире.";

#[derive(Serialize, Debug)]
#[serde(rename_all = "camelCase")]
pub(super) struct World {
    pub folder: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub save_id: Option<String>,
    #[serde(flatten)]
    origin: Option<maps::Origin>,
    pub name: String,
    pub version: Option<String>,
    pub last_played: u64,
    pub mode: Option<String>,
    pub hardcore: bool,
    pub bytes: u64,
    pub icon: Option<String>,
    pub warning: Option<String>,
    pub locked: bool,
}

fn display_char(c: char) -> bool {
    !(c.is_control() || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))
}

pub(super) fn title(raw: &str) -> Result<&str> {
    let s = raw.trim();
    if !(1..=64).contains(&s.chars().count()) || !raw.chars().all(display_char) {
        return Err(
            "Для названия мира используй от 1 до 64 символов без управляющих знаков.".into(),
        );
    }
    Ok(s)
}

fn valid_folder(s: &str) -> bool {
    safe_part(s) && !s.to_ascii_lowercase().starts_with(".bh-")
}

fn file_info(path: &Path) -> Result<fs::Metadata> {
    ensure_real(path)?;
    let info = fs::symlink_metadata(path).map_err(disk)?;
    if !info.is_file() || !one_link(path, &info) {
        return Err(BLOCKED.into());
    }
    Ok(info)
}

fn read_file(path: &Path, cap: usize) -> Result<Vec<u8>> {
    let info = file_info(path)?;
    if info.len() > cap as u64 {
        return Err("Файл мира слишком большой для просмотра.".into());
    }
    let mut buf = Vec::new();
    File::open(path)
        .map_err(disk)?
        .take(cap as u64 + 1)
        .read_to_end(&mut buf)
        .map_err(disk)?;
    if buf.len() as u64 != info.len() {
        return Err(CHANGED.into());
    }
    Ok(buf)
}

fn is_world(folder: &Path) -> bool {
    ["level.dat", "level.dat_old"]
        .iter()
        .any(|name| file_info(&folder.join(name)).is_ok())
}

pub(super) fn names(root: &Path) -> Result<Vec<String>> {
    enumerate(root, false)
}

// Browsing may omit an unreadable folder. An update cannot silently omit
// a world because its name or level.dat was changed into an unsafe path.
pub(super) fn protected_names(root: &Path) -> Result<Vec<String>> {
    enumerate(root, true)
}

fn enumerate(root: &Path, protecting: bool) -> Result<Vec<String>> {
    let dir = root.join("saves");
    ensure_real(&dir)?;
    let rows = match fs::read_dir(dir) {
        Ok(rows) => rows,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(disk(e)),
    };
    let mut out = Vec::new();
    for row in rows {
        let row = row.map_err(disk)?;
        if protecting {
            let path = row.path();
            let meta = fs::symlink_metadata(&path).map_err(disk)?;
            if linked(&meta) {
                return Err(BLOCKED.into());
            }
            if !meta.is_dir() {
                continue;
            }
            let name = row.file_name().into_string().map_err(|_| BLOCKED)?;
            if name.to_ascii_lowercase().starts_with(".bh-") {
                continue;
            }
            let mut found = false;
            for leaf in ["level.dat", "level.dat_old"] {
                let file = path.join(leaf);
                match fs::symlink_metadata(&file) {
                    Ok(_) => {
                        file_info(&file)?;
                        found = true;
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                    Err(e) => return Err(disk(e)),
                }
            }
            if !found {
                continue;
            }
            if !valid_folder(&name) {
                return Err(BLOCKED.into());
            }
            out.push(name);
        } else if let Ok(name) = row.file_name().into_string() {
            if valid_folder(&name)
                && row.file_type().is_ok_and(|t| t.is_dir())
                && is_world(&row.path())
            {
                out.push(name);
            }
        }
        if out.len() > 10_000 {
            return Err("Слишком много миров в одной сборке.".into());
        }
    }
    out.sort_unstable();
    Ok(out)
}

pub(super) fn world(root: &Path, world: &str) -> Result<PathBuf> {
    if !valid_folder(world) {
        return Err(INVALID.into());
    }
    let dir = root.join("saves");
    ensure_real(&dir)?;
    // Reject a guessed 8.3 alias or alternate spelling even on Windows.
    for entry in fs::read_dir(&dir).map_err(disk)? {
        let entry = entry.map_err(disk)?;
        if entry.file_name() != world {
            continue;
        }
        let path = entry.path();
        ensure_real(&path)?;
        if entry.file_type().map_err(disk)?.is_dir() && is_world(&path) {
            return Ok(path);
        }
        break;
    }
    Err(INVALID.into())
}

// The exact folder alone cannot distinguish a different save restored under
// the same name. Use the directory identity, not its mutable mtime or title.
#[cfg(unix)]
pub(super) fn save_id(path: &Path) -> Result<String> {
    use std::os::unix::fs::MetadataExt;
    let m = fs::symlink_metadata(path).map_err(disk)?;
    if !m.is_dir() || linked(&m) {
        return Err(INVALID.into());
    }
    let birth = m.created().ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map_or(0, |t| t.as_nanos());
    Ok(format!("{}-{}-{birth}", m.dev(), m.ino()))
}

#[cfg(windows)]
pub(super) fn save_id(path: &Path) -> Result<String> {
    use std::os::windows::{fs::OpenOptionsExt, io::AsRawHandle};
    use windows_sys::Win32::Storage::FileSystem::{
        GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION, FILE_ATTRIBUTE_DIRECTORY,
        FILE_ATTRIBUTE_REPARSE_POINT, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT,
        FILE_READ_ATTRIBUTES,
    };
    let file = File::options()
        .access_mode(FILE_READ_ATTRIBUTES)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)
        .map_err(disk)?;
    let mut m = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: file and writable output live for the whole call.
    if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut m) } == 0 {
        return Err(disk(std::io::Error::last_os_error()));
    }
    if m.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)
        != FILE_ATTRIBUTE_DIRECTORY
    {
        return Err(INVALID.into());
    }
    Ok(format!("{}-{}-{}-{}-{}", m.dwVolumeSerialNumber, m.nFileIndexHigh,
        m.nFileIndexLow, m.ftCreationTime.dwHighDateTime, m.ftCreationTime.dwLowDateTime))
}

#[cfg(not(any(unix, windows)))]
pub(super) fn save_id(_: &Path) -> Result<String> {
    Err(INVALID.into())
}

// Java FileChannel uses POSIX record locks on Unix. flock(2) alone cannot
// see those locks. F_GETLK queries the file without modifying it.
#[cfg(unix)]
fn java_busy(file: &File) -> bool {
    use std::os::fd::AsRawFd;
    // SAFETY: libc::flock contains only integer fields. A zero-length range
    // starting at offset zero covers the complete file through its EOF.
    let mut lock: libc::flock = unsafe { std::mem::zeroed() };
    lock.l_type = libc::F_WRLCK as _;
    lock.l_whence = libc::SEEK_SET as _;
    // SAFETY: the live fd and the mutable flock outlast this synchronous call.
    let status = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_GETLK, &mut lock) };
    status != 0 || i32::from(lock.l_type) != libc::F_UNLCK
}

pub(super) fn check_idle(world_path: &Path) -> Result<()> {
    hold_idle(world_path).map(drop)
}

// Keep the session lock through a handoff, never truncate a stale lock.
pub(super) fn hold_idle(world_path: &Path) -> Result<Option<File>> {
    let path = world_path.join("session.lock");
    ensure_real(&path)?;
    match fs::symlink_metadata(&path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Ok(m) if m.is_file() && one_link(&path, &m) => {}
        _ => return Err(BUSY.into()),
    }
    let file = File::open(path).map_err(|_| BUSY)?;
    #[cfg(unix)]
    if java_busy(&file) {
        return Err(BUSY.into());
    }
    file.try_lock_shared().map_err(|_| BUSY.to_owned())?;
    Ok(Some(file))
}

fn icon(dir: &Path) -> Option<String> {
    let bytes = read_file(&dir.join("icon.png"), MIB).ok()?;
    let pixels = crate::mods::thumbnail_png(&bytes)?;
    Some(format!("data:image/png;base64,{}", STANDARD.encode(pixels)))
}

// Only visible save rows request thumbnails. Never accept an arbitrary
// pathname, guessed 8.3 alias or wrong-case folder, even on Windows. Scan
// names once per bounded batch and read only exact matching world folders.
pub(super) fn map_icons(
    work: &Work<'_>,
    worlds: Vec<String>,
    edge:usize,
) -> Result<std::collections::BTreeMap<String, String>> {
    if !matches!(edge,64|96|128|160|192|256) || (edge>96 && worlds.len()>6) {return Err(INVALID.into());}
    if worlds.is_empty() || worlds.len() > 20 || worlds.iter().any(|s| !valid_folder(s)) {
        return Err(INVALID.into());
    }
    let mut wanted: std::collections::HashSet<String> = worlds.into_iter().collect();
    let mut icons = std::collections::BTreeMap::new();
    let dir = work.root.join("saves");
    ensure_real(&dir)?;
    let rows = match fs::read_dir(dir) {
        Ok(rows) => rows,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(icons),
        Err(e) => return Err(disk(e)),
    };
    for entry in rows {
        work.check()?;
        let entry = entry.map_err(disk)?;
        let Ok(name) = entry.file_name().into_string() else {
            continue;
        };
        if !wanted.remove(&name) {
            continue;
        }
        let root = entry.path();
        if entry.file_type().is_ok_and(|t| t.is_dir()) && is_world(&root) {
            if let Some(src) = cached_icon(&root, edge) {
                icons.insert(name, src);
            }
        }
        if wanted.is_empty() {
            break;
        }
    }
    Ok(icons)
}

// Key by the validated bytes instead of timestamps. An external edit can
// replace an icon with one of the same size and modification time. Keep
// at most 64 re-encoded thumbnails, limited to 8 MiB. Neither reads nor decoding hold
// the cache lock, and a removed or redirected icon cannot cause a hit.
fn cached_icon(root: &Path,edge:usize) -> Option<String> {
    use sha2::{Digest, Sha256};
    use std::{collections::VecDeque, sync::Mutex};
    type Thumbnails = VecDeque<(([u8; 32],usize), String)>;
    static CACHE: Mutex<Thumbnails> = Mutex::new(VecDeque::new());
    let bytes = read_file(&root.join("icon.png"), MIB).ok()?;
    let key: ([u8;32],usize) = (Sha256::digest(&bytes).into(),edge);
    {
        let mut cache = CACHE.lock().ok()?;
        if let Some(index) = cache.iter().position(|(k, _)| *k == key) {
            let entry = cache.remove(index)?;
            let value = entry.1.clone();
            cache.push_front(entry);
            return Some(value);
        }
    }
    let pixels = crate::mods::thumbnail_at(&bytes,edge)?;
    let value = format!("data:image/png;base64,{}", STANDARD.encode(pixels));
    let mut cache = CACHE.lock().ok()?;
    if !cache.iter().any(|(k, _)| *k == key) {
        cache.push_front((key, value.clone()));
        cache.truncate(64);
        while cache.iter().map(|(_,v)|v.len()).sum::<usize>()>8*1024*1024 {cache.pop_back();}
    }
    Some(value)
}

fn timestamp(root: &Path) -> u64 {
    ["level.dat", "level.dat_old"]
        .iter()
        .find_map(|file| {
            file_info(&root.join(file))
                .ok()?
                .modified()
                .ok()?
                .duration_since(UNIX_EPOCH)
                .ok()
                .map(|n| n.as_millis() as u64)
        })
        .unwrap_or_default()
}

pub(super) fn list(work: &Work<'_>) -> Result<Vec<World>> {
    inventory(work, true, true)
}

/// The datapack selector needs only level metadata and lock state. Do not
/// walk region trees or decode unused thumbnails on every tab switch.
pub(super) fn targets(work: &Work<'_>) -> Result<Vec<World>> {
    inventory(work, false, false)
}

fn inventory(work: &Work<'_>, details: bool, thumbnails: bool) -> Result<Vec<World>> {
    let mut rows = Vec::new();
    let origins = maps::origins(work.root).unwrap_or_default();
    let mut icons = 4 * MIB;
    for folder in names(work.root)? {
        work.check()?;
        let root = work.root.join("saves").join(&folder);
        ensure_real(&root)?;
        let mut warnings = Vec::new();
        let data = match nbt::read(&root.join("level.dat")) {
            Ok(info) => info,
            Err(_) => match nbt::read(&root.join("level.dat_old")) {
                Ok(info) => {
                    warnings.push(
                        "Не удалось прочитать level.dat. Показаны сведения из level.dat_old.",
                    );
                    info
                }
                Err(_) => {
                    warnings.push("Не удалось прочитать данные мира. Проверь резервные копии.");
                    nbt::Metadata::default()
                }
            },
        };
        let bytes = if details {
            match copy::size(work, &root) {
                Ok(n) => n,
                Err(_) => {
                    work.check()?;
                    warnings.push("Не удалось определить размер всех файлов мира.");
                    0
                }
            }
        } else {
            0
        };
        let icon = if thumbnails && icons > 0 {
            icon(&root).filter(|s| {
                if s.len() > icons {
                    return false;
                }
                icons -= s.len();
                true
            })
        } else {
            None
        };
        let id = save_id(&root).unwrap_or_default();
        rows.push(World {
            origin: origins.get(&id).cloned(),
            save_id: (!details).then_some(id),
            name: data.name.unwrap_or_else(|| folder.clone()),
            folder,
            version: data.version,
            last_played: data.last_played.unwrap_or_else(|| timestamp(&root)),
            mode: data.mode,
            hardcore: data.hardcore,
            bytes,
            icon,
            warning: (!warnings.is_empty()).then(|| warnings.join(" ")),
            locked: check_idle(&root).is_err(),
        });
    }
    work.check()?;
    rows.sort_unstable_by(|a, b| {
        b.last_played
            .cmp(&a.last_played)
            .then_with(|| a.folder.cmp(&b.folder))
    });
    Ok(rows)
}

pub(super) fn rename(work: &Work<'_>, world_id: &str, name: &str) -> Result<()> {
    let name = title(name)?;
    let dir = world(work.root, world_id)?;
    check_idle(&dir)?;
    work.check()?;
    nbt::rename(&dir.join("level.dat"), name)
}

pub(super) fn duplicate(work: &Work<'_>, world_id: &str, name: &str) -> Result<String> {
    let name = title(name)?;
    let from = world(work.root, world_id)?;
    check_idle(&from)?;
    work.check()?;
    copy::duplicate(work, &from, name)
}

#[cfg(test)]
mod tests;
