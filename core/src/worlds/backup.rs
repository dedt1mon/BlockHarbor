//! BlockHarborRecovery v1. Never store session.lock in a snapshot.
//! Only idle saves are eligible for new manual backups.
mod index;
#[cfg(test)]
mod tests;

use super::{restore, scan, Work};
use crate::{disk, ensure_real, linked, profiles, Result};
use serde::Serialize;

use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

const MIB: u64 = 1024 * 1024;
const MAX_SIZE: u64 = 16 * 1024 * MIB;
const MAX_FILES: usize = 60_000;
const LIMIT: &str = "В одной резервной копии допускается до 60 000 файлов и 16 ГиБ данных.";
const CHANGED: &str =
    "Состав мира изменился во время копирования. Выйди из игры и повтори попытку.";
const UNSAFE: &str = "В папке мира или копий обнаружена ссылка или неподдерживаемый тип файла.";
const WRITE: &str = "Не удалось записать резервную копию. Проверь доступ и свободное место.";

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub(super) struct Snapshot {
    pub id: String,
    pub world: String,
    pub kind: String,
    pub created: u64,
    pub bytes: u64,
    pub files: usize,
}

pub(super) use index::{folder, for_world, list, path, remove, return_copy, trashed};

#[cfg(windows)]
struct Priority(bool);
#[cfg(windows)]
impl Priority {
    fn lower() -> Self {
        use windows_sys::Win32::System::Threading::{
            GetCurrentThread, SetThreadPriority, THREAD_MODE_BACKGROUND_BEGIN,
        };
        // SAFETY: this synchronous operation only changes the calling thread.
        Self(unsafe { SetThreadPriority(GetCurrentThread(), THREAD_MODE_BACKGROUND_BEGIN) } != 0)
    }
}
#[cfg(windows)]
impl Drop for Priority {
    fn drop(&mut self) {
        use windows_sys::Win32::System::Threading::{
            GetCurrentThread, SetThreadPriority, THREAD_MODE_BACKGROUND_END,
        };
        if self.0 {
            // SAFETY: only leave background mode if this invocation entered it.
            unsafe {
                SetThreadPriority(GetCurrentThread(), THREAD_MODE_BACKGROUND_END);
            }
        }
    }
}

#[cfg(any(windows, unix, test))]
fn budget(bytes: u64, available: u64) -> Result<()> {
    let required = bytes.saturating_add(32 * MIB);
    if required > available {
        return Err(format!(
            "Недостаточно места для операции с миром. Освободи ещё {} МиБ на этом диске.",
            (required - available).div_ceil(MIB)
        ));
    }
    Ok(())
}

pub(super) fn check_space(path: &Path, bytes: u64) -> Result<()> {
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
        let dir: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
        let mut available = 0;
        // SAFETY: the terminated directory buffer and output slot are valid
        // throughout the call. Use only the caller's quota-aware byte count.
        if unsafe {
            GetDiskFreeSpaceExW(
                dir.as_ptr(),
                &mut available,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
            )
        } == 0
        {
            return Err("Не удалось определить свободное место на диске с миром.".into());
        }
        budget(bytes, available)
    }
    #[cfg(unix)]
    {
        use std::{ffi::CString, os::unix::ffi::OsStrExt};
        let name = CString::new(path.as_os_str().as_bytes()).map_err(|_| UNSAFE)?;
        let mut stats = std::mem::MaybeUninit::<libc::statvfs>::uninit();
        // SAFETY: name is NUL terminated. statvfs only initializes the output
        // buffer on success and the value is only read in that case.
        let stats = unsafe {
            if libc::statvfs(name.as_ptr(), stats.as_mut_ptr()) != 0 {
                return Err(disk(std::io::Error::last_os_error()));
            }
            stats.assume_init()
        };
        let free = u128::from(stats.f_bavail) * u128::from(stats.f_frsize);
        budget(bytes, u64::try_from(free).unwrap_or(u64::MAX))
    }
    #[cfg(not(any(windows, unix)))]
    {
        let _ = (path, bytes);
        Ok(())
    }
}

#[derive(PartialEq, Eq)]
struct Source {
    rel: String,
    size: u64,
    modified: SystemTime,
}

// Walk one directory at a time without first collecting an unbounded
// list of its contents. Validate the complete tree against the restore
// rules, including Windows aliases, before emitting the first ZIP entry.
fn collect(work: &Work<'_>, world: &str) -> Result<(Vec<Source>, u64)> {
    let base = scan::world(work.root, world)?;
    ensure_real(&base)?;
    let mut pending = vec![base];
    let mut entries = Vec::new();
    let mut total = 0u64;
    let mut visited = 0;
    let level_name = format!("saves/{world}/level.dat");
    let mut level = false;
    let mut minimum_manifest = 0usize;
    while let Some(dir) = pending.pop() {
        work.check()?;
        ensure_real(&dir)?;
        for child in fs::read_dir(dir).map_err(disk)? {
            work.check()?;
            let child = child.map_err(disk)?;
            visited += 1;
            if visited > MAX_FILES * 2 {
                return Err(LIMIT.into());
            }
            if child.file_name().eq_ignore_ascii_case("session.lock") {
                continue;
            }
            let path = child.path();
            let rel = path
                .strip_prefix(work.root)
                .ok()
                .and_then(Path::to_str)
                .ok_or(UNSAFE)?;
            #[cfg(windows)]
            let rel = rel.replace('\\', "/");
            #[cfg(windows)]
            let rel = rel.as_str();
            if rel.chars().count() > 700 || rel.split('/').count() > 32 {
                return Err(LIMIT.into());
            }
            let info = fs::symlink_metadata(&path).map_err(disk)?;
            if linked(&info) {
                return Err(UNSAFE.into());
            }
            if info.is_dir() {
                pending.push(path);
                continue;
            }
            if !info.is_file() || !profiles::one_link(&path, &info) {
                return Err(UNSAFE.into());
            }
            total = total.checked_add(info.len()).ok_or(LIMIT)?;
            if total > MAX_SIZE || entries.len() >= MAX_FILES {
                return Err(LIMIT.into());
            }
            minimum_manifest += rel.len() + 96;
            if minimum_manifest > 16 * MIB as usize {
                return Err("Список файлов мира превышает 16 МиБ.".into());
            }
            if rel == level_name.as_str() && info.len() > 0 {
                level = true;
            }
            entries.push(Source {
                rel: rel.to_string(),
                size: info.len(),
                modified: info.modified().map_err(disk)?,
            });
        }
    }
    if !level {
        return Err("В мире отсутствует непустой level.dat. Копия не создана.".into());
    }
    restore::validate_files(entries.iter().map(|f| f.rel.as_str()))?;
    entries.sort_unstable_by(|a, b| a.rel.cmp(&b.rel));
    Ok((entries, total))
}

fn source(path: &Path, entry: &Source) -> Result<File> {
    ensure_real(path)?;
    let mut options = File::options();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_FLAG_OPEN_REPARSE_POINT, FILE_FLAG_SEQUENTIAL_SCAN, FILE_SHARE_DELETE,
            FILE_SHARE_READ, FILE_SHARE_WRITE,
        };
        options
            .share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE)
            .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_SEQUENTIAL_SCAN);
    }
    let file = options.open(path).map_err(disk)?;
    let meta = file.metadata().map_err(disk)?;
    if linked(&meta) || !meta.is_file() || !profiles::one_link(path, &meta) {
        return Err(UNSAFE.into());
    }
    if meta.len() != entry.size || meta.modified().map_err(disk)? != entry.modified {
        return Err(CHANGED.into());
    }
    Ok(file)
}

#[derive(Serialize)]
struct Record<'a> {
    path: &'a str,
    size: u64,
    sha256: String,
}

#[derive(Serialize)]
struct Manifest<'a> {
    format: &'static str,
    version: u8,
    id: &'a str,
    profile: &'a profiles::Profile,
    scope: &'static str,
    world: &'a str,
    sections: [String; 1],
    pins: [(); 0],
    settings: serde_json::Map<String, serde_json::Value>,
    content: [(); 0],
    files: Vec<Record<'a>>,
    created: f64,
}

fn write_zip(
    work: &Work<'_>,
    file: &mut File,
    snapshot: &Snapshot,
    entries: &[Source],
    total: u64,
) -> Result<()> {
    let mut archive = ZipWriter::new(file);
    let options = SimpleFileOptions::default()
        .compression_method(CompressionMethod::Deflated)
        .compression_level(Some(1));
    let mut records = Vec::with_capacity(entries.len());
    let mut written = 0u64;
    let title = format!("Создаём копию мира «{}»", snapshot.world);
    let mut buf = vec![0u8; MIB as usize];
    for entry in entries {
        work.check()?;
        let path = work.root.join(&entry.rel);
        let mut input = source(&path, entry)?;
        archive
            .start_file(
                format!("payload/{}", entry.rel),
                options.large_file(entry.size >= 1 << 31),
            )
            .map_err(|_| WRITE)?;
        let mut hash = Sha256::new();
        let mut size = 0;
        loop {
            work.check()?;
            let n = input.read(&mut buf).map_err(disk)?;
            if n == 0 {
                break;
            }
            size += n as u64;
            if size > entry.size {
                return Err(CHANGED.into());
            }
            hash.update(&buf[..n]);
            archive.write_all(&buf[..n]).map_err(disk)?;
            written += n as u64;
            (work.stage)(&title, written, total);
        }
        if size != entry.size
            || input.metadata().and_then(|v| v.modified()).map_err(disk)? != entry.modified
        {
            return Err(CHANGED.into());
        }
        records.push(Record {
            path: &entry.rel,
            size,
            sha256: hex::encode(hash.finalize()),
        });
    }
    work.check()?;
    // The old reader expects an instance-relative list and SHA-256 per
    // payload. Account data, launcher preferences and mods never enter it.
    let manifest = Manifest {
        format: "BlockHarborRecovery",
        version: 1,
        id: &snapshot.id,
        profile: work.p,
        scope: "world",
        world: &snapshot.world,
        sections: [format!("saves/{}", snapshot.world)],
        pins: [],
        settings: Default::default(),
        content: [],
        files: records,
        created: snapshot.created as f64 / 1000.0,
    };
    let raw = serde_json::to_vec(&manifest).map_err(|_| WRITE)?;
    if raw.len() > 16 * MIB as usize {
        return Err("Список файлов мира превышает 16 МиБ.".into());
    }
    archive
        .start_file("recovery.json", options)
        .map_err(|_| WRITE)?;
    archive.write_all(&raw).map_err(disk)?;
    archive
        .finish()
        .map_err(|_| WRITE)?
        .sync_all()
        .map_err(disk)
}

// A second update without playing should not write another multi-GB ZIP.
// Compare both the actual archive payload and the live files by content.
// A missing, unreadable or corrupt archive is never reused.
fn unchanged(work: &Work<'_>, world: &str, entries: &[Source]) -> Option<Snapshot> {
    let (old, path) = index::latest_mod(work, world)?;
    if old.files != entries.len() {
        return None;
    }
    let mut buffer = vec![0; 128 * 1024];
    let prefix = format!("saves/{world}/");
    let same = restore::matches_copy(
        work,
        &path,
        &old,
        entries.len(),
        |i, rel, size, expected| {
            let entry = &entries[i];
            if entry.size != size || entry.rel.strip_prefix(&prefix) != Some(rel) {
                return Ok(false);
            }
            let mut input = source(&work.root.join(&entry.rel), entry)?.take(size + 1);
            let mut hash = Sha256::new();
            loop {
                work.check()?;
                let len = input.read(&mut buffer).map_err(disk)?;
                if len == 0 {
                    break;
                }
                hash.update(&buffer[..len]);
            }
            Ok(input.limit() == 1 && hex::encode(hash.finalize()) == expected)
        },
    )
    .ok()?;
    same.then_some(old)
}

pub(super) fn create(work: &Work<'_>, world: &str, kind: &str, keep: u32) -> Result<Snapshot> {
    #[cfg(windows)]
    let _priority = Priority::lower();
    work.check()?;
    let label = match kind {
        "manual" => "Ручная копия мира",
        "restore" => "Перед восстановлением",
        "live" => "Ручная копия во время игры",
        "before" => "Перед запуском игры",
        "after" => "После выхода из игры",
        "datapack" => "Перед изменением датапаков",
        "mods" => "Перед обновлением модов",
        _ => return Err("Неизвестный тип резервной копии.".into()),
    };
    (work.stage)("Проверяем файлы мира", 0, 0);
    let (entries, total) = collect(work, world)?;
    if kind == "mods" {
        if let Some(existing) = unchanged(work, world, &entries) {
            if entries != collect(work, world)?.0 {
                return Err(CHANGED.into());
            }
            return Ok(existing);
        }
        work.check()?;
    }
    let directory = folder(work)?;
    check_space(&directory, total)?;
    let mut snapshot = Snapshot {
        id: uuid::Uuid::new_v4().simple().to_string(),
        world: world.into(),
        kind: kind.into(),
        created: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(|_| WRITE)?
            .as_millis() as u64,
        bytes: 0,
        files: entries.len(),
    };
    let mut file = tempfile::Builder::new()
        .prefix(".bh-world-")
        .suffix(".part")
        .tempfile_in(&directory)
        .map_err(disk)?;
    write_zip(work, file.as_file_mut(), &snapshot, &entries, total)?;
    work.check()?;
    // A changed file or a changed set of chunks means this attempt cannot
    // replace a previously verified snapshot, even during live capture.
    (work.stage)("Сверяем состав мира", 0, 0);
    if entries != collect(work, world)?.0 {
        return Err(CHANGED.into());
    }
    snapshot.bytes = file.as_file().metadata().map_err(disk)?.len();
    work.check()?;
    index::publish(work, &snapshot, label, file, keep.clamp(1, 100))?;
    Ok(snapshot)
}
