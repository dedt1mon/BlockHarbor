//! Profile-scoped, offline inventory. Configuration is read-only. Only a
//! regular ZIP with a known digest can be the target of an edit.
mod cache;
mod provider;
mod selection;
#[cfg(test)]
mod tests;

use super::{inspect, journal, Kind, Work};
use crate::{disk, ensure_real, linked, profiles, safe_part, Result};
use cache::Cache;
pub(super) use provider::shader_mod;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha512};
use std::fs::{self, File};
use std::io::Read;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};

const MAX_BYTES: u64 = 512 * 1024 * 1024;
const MANY: &str = "Слишком много объектов в папке графики.";
const CHANGED: &str = "Файл изменился во время проверки. Обнови список.";

#[derive(Serialize, Clone, Debug, Default)]
pub(super) struct Item {
    pub file: String,
    pub name: String,
    pub description: String,
    pub format: String,
    pub icon: Option<String>,
    pub warnings: Vec<String>,
    pub size: u64,
    pub sha512: String,
    pub enabled: bool,
    pub folder: bool,
    pub selected: bool,
    pub github: bool,
    pub project: Option<String>,
    pub version: Option<String>,
    #[serde(rename = "versionId")]
    pub version_id: Option<String>,
}

#[derive(Serialize, Deserialize)]
struct Zip {
    sha512: String,
    info: inspect::Info,
}

pub(super) fn digest(path: &Path, stop: &AtomicBool) -> Result<String> {
    let len = cache::regular(path)?.len();
    let mut file = File::open(path).map_err(disk)?.take(len + 1);
    let mut sum = Sha512::new();
    let mut buf = vec![0u8; 128 * 1024];
    loop {
        if stop.load(Ordering::Acquire) {
            return Err("Проверка файла отменена.".into());
        }
        let n = file.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        sum.update(&buf[..n]);
    }
    if file.limit() != 1 {
        return Err(CHANGED.into());
    }
    Ok(hex::encode(sum.finalize()))
}

fn check_zip(work: &Work<'_>, kind: Kind, path: &Path) -> Result<Zip> {
    let sha512 = digest(path, &work.stop)?;
    let info =
        inspect::zip(path, kind, &work.p.version, &work.stop).unwrap_or_else(|e| inspect::Info {
            warnings: vec![e],
            ..Default::default()
        });
    work.check()?;
    Ok(Zip { sha512, info })
}

fn describe(
    path: &Path,
    item: &mut Item,
    work: &Work<'_>,
    kind: Kind,
    cache: &mut Cache<'_>,
) -> Result<()> {
    let meta = fs::symlink_metadata(path).map_err(disk)?;
    if linked(&meta) {
        return Err("Ссылка. Изменения недоступны.".into());
    }
    let mut info = if item.folder {
        item.warnings
            .push("Распакованная папка. Управление доступно только для ZIP.".into());
        let (info, size) = inspect::folder(path, kind, &work.p.version, &work.stop)?;
        item.size = size;
        info
    } else {
        item.size = meta.len();
        if !journal::valid(&item.file) {
            return Err("Проверь имя ZIP в Проводнике.".into());
        }
        let zip: Zip = cache.get(path, &item.file, || check_zip(work, kind, path))?;
        if zip.sha512.len() != 128 || !zip.sha512.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(CHANGED.into());
        }
        item.sha512 = zip.sha512;
        zip.info
    };
    item.description = info.description;
    item.format = info.format;
    item.icon = info.icon;
    item.warnings.append(&mut info.warnings);
    Ok(())
}

pub(super) fn list(work: &Work<'_>, kind: Kind) -> Result<Vec<Item>> {
    inventory(work, kind).map(|(items, _)| items)
}

pub(super) fn inventory(work: &Work<'_>, kind: Kind) -> Result<(Vec<Item>, Option<String>)> {
    let provider = match kind {
        Kind::Shader => shader_mod(work)?,
        Kind::Resource => None,
    };
    let items = read(work, kind, provider.as_deref())?;
    Ok((items, provider))
}

fn read(work: &Work<'_>, kind: Kind, provider: Option<&str>) -> Result<Vec<Item>> {
    work.check()?;
    let dir = work.root.join(kind.dir());
    ensure_real(&dir)?;
    if !dir.try_exists().map_err(disk)? {
        return Ok(vec![]);
    }
    let mut files = vec![];
    for (i, entry) in fs::read_dir(&dir).map_err(disk)?.enumerate() {
        work.check()?;
        if i >= 8192 {
            return Err(MANY.into());
        }
        let entry = entry.map_err(disk)?;
        let Ok(file) = entry.file_name().into_string() else {
            continue;
        };
        if !safe_part(&file)
            || kind == Kind::Resource && crate::manager::render::private_pack(&file)
        {
            continue;
        }
        let lower = file.to_ascii_lowercase();
        let folder = entry.file_type().map_err(disk)?.is_dir();
        if !(folder || lower.ends_with(".zip") || lower.ends_with(".zip.disabled")) {
            continue;
        }
        if files.len() >= 1024 {
            return Err(MANY.into());
        }
        files.push((file, folder));
    }
    files.sort_by_cached_key(|(name, _)| name.to_lowercase());
    let selected = match kind {
        Kind::Resource => selection::resources(work.root),
        Kind::Shader => selection::shaders(work.root, provider),
    };
    let mut cache = Cache::open(work.data, work.p, kind.key())?;
    let mut rows = Vec::with_capacity(files.len());
    let mut icons = 8 * 1024 * 1024;
    let total = files.len() as u64;
    for (file, folder) in files {
        work.check()?;
        (work.stage)("Проверяем файлы графики", rows.len() as u64, total);
        let enabled = folder || file.to_ascii_lowercase().ends_with(".zip");
        let suffix = if folder {
            0
        } else if enabled {
            ".zip".len()
        } else {
            ".zip.disabled".len()
        };
        let name = if file.len() > suffix {
            file[..file.len() - suffix].to_owned()
        } else {
            file.clone()
        };
        let mut item = Item {
            name,
            folder,
            enabled,
            selected: enabled && selected.contains(&file),
            file,
            ..Default::default()
        };
        if let Err(e) = describe(&dir.join(&item.file), &mut item, work, kind, &mut cache) {
            work.check()?;
            item.warnings.push(e);
        }
        item.icon = item.icon.filter(|url| {
            if !url.starts_with("data:image/png;base64,") || url.len() > icons {
                return false;
            }
            icons -= url.len();
            true
        });
        rows.push(item);
    }
    work.check()?;
    cache.flush()?;
    Ok(rows)
}
