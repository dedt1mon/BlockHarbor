//! Restore a single world from a BlockHarborRecovery v1 ZIP. No profile,
//! launcher settings or mod records from the ZIP are ever applied.
mod archive;
mod history;
#[cfg(test)]
mod tests;

use super::{backup, scan, Work};
use crate::{
    archives::{self, key},
    disk, ensure_real, linked,
    profiles::one_link,
    safe_part, Result,
};
use serde::{Deserialize, Serialize};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};

const MIB: u64 = 1024 * 1024;
const MAX_FILES: usize = 60_000;
const INVALID: &str = "Копия мира повреждена или имеет неподдерживаемый формат.";
const UNSAFE: &str = "Небезопасный путь, ссылка или неоднозначное имя в файлах мира.";
const LIMIT: &str = "Превышен размер или количество файлов резервной копии мира.";
const MISMATCH: &str = "Резервная копия не соответствует выбранному миру или сборке.";
const CHANGED: &str = "Копия изменилась после проверки. Выбери её заново.";

#[derive(Clone, Debug)]
pub(super) struct External {
    pub world: String,
    pub version: String,
    pub created: u64,
    pub files: usize,
    pub bytes: u64,
    pub sha512: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(super) struct Previous {
    pub world: String,
    pub token: String,
    pub created: u64,
}

fn token_ok(s: &str) -> bool {
    s.len() == 32
        && s.bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

fn world_name(name: &str) -> bool {
    leaf(name) && !name.to_ascii_lowercase().starts_with(".bh-")
}

fn leaf(name: &str) -> bool {
    safe_part(name) && !archives::reserved(name)
}

/// The writer uses the very same portable path contract. Sorting by path
/// components exposes case/normalization aliases of implicit directories as
/// well as file/parent collisions independently of central-directory order.
pub(super) fn validate_files<'s>(names: impl IntoIterator<Item = &'s str>) -> Result<()> {
    let mut rows = Vec::new();
    for name in names {
        if rows.len() >= MAX_FILES {
            return Err(LIMIT.into());
        }
        let mut parts = name.split('/');
        if name.chars().count() > 700
            || parts.clone().count() > 32
            || parts.next() != Some("saves")
            || !parts.next().is_some_and(world_name)
            || parts.clone().next().is_none()
            || !parts.all(|p| leaf(p) && !p.eq_ignore_ascii_case("session.lock"))
        {
            return Err(UNSAFE.into());
        }
        rows.push((key(name), name, false));
    }
    if rows.is_empty() {
        return Err(INVALID.into());
    }
    archives::check_tree(&mut rows, 4 * MAX_FILES, UNSAFE, LIMIT)
}

fn file(path: &Path) -> Result<bool> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(st) if st.is_file() && !linked(&st) && one_link(path, &st) => Ok(true),
        Ok(_) => Err(UNSAFE.into()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(disk(e)),
    }
}

fn directory(path: &Path) -> Result<bool> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(st) if st.is_dir() && !linked(&st) => Ok(true),
        Ok(_) => Err(UNSAFE.into()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(disk(e)),
    }
}

fn make_dir(path: &Path) -> Result<()> {
    if !directory(path)? {
        fs::create_dir_all(path).map_err(disk)?;
        if !directory(path)? {
            return Err(UNSAFE.into());
        }
    }
    Ok(())
}

fn validate_world(path: &Path) -> Result<()> {
    if !directory(path)? || !(file(&path.join("level.dat"))? || file(&path.join("level.dat_old"))?)
    {
        return Err(
            "Одноимённая папка не похожа на мир Minecraft. Она оставлена без изменений.".into(),
        );
    }
    scan::check_idle(path)
}

fn destination(root: &Path, world: &str) -> Result<PathBuf> {
    if !world_name(world) {
        return Err(UNSAFE.into());
    }
    let saves = root.join("saves");
    let dest = saves.join(world);
    if directory(&saves)? {
        let wanted = key(world);
        let mut exact = false;
        for entry in fs::read_dir(&saves).map_err(disk)? {
            let name = entry.map_err(disk)?.file_name();
            if let Some(other) = name.to_str() {
                if other == world {
                    exact = true;
                } else if key(other) == wanted {
                    return Err("Уже есть папка мира, отличающаяся только регистром или написанием Unicode.".into());
                }
            }
        }
        if directory(&dest)? {
            // Windows can resolve an alternate 8.3 name or another spelling
            // beyond what a Unicode case comparison can detect.
            if !exact {
                return Err(UNSAFE.into());
            }
            validate_world(&dest)?;
        }
    }
    Ok(dest)
}

pub(super) fn preview(work: &Work<'_>, archive: &Path) -> Result<External> {
    let mut pack = archive::Pack::open(work, archive)?;
    destination(work.root, &pack.world)?;
    pack.preview(work)
}

pub(super) fn restore_file(work: &Work<'_>, archive: &Path, info: &External) -> Result<()> {
    let mut pack = archive::Pack::open(work, archive)?;
    if pack.world != info.world || pack.digest(work)? != info.sha512 {
        return Err(CHANGED.into());
    }
    history::apply(work, pack, false)
}

pub(super) fn matches_copy(
    work: &Work<'_>,
    path: &Path,
    snapshot: &backup::Snapshot,
    count: usize,
    matches: impl FnMut(usize, &str, u64, &str) -> Result<bool>,
) -> Result<bool> {
    let pack = archive::Pack::open(work, path)?;
    if pack.world != snapshot.world || pack.pid != work.p.id || pack.id != snapshot.id {
        return Ok(false);
    }
    pack.matches_files(work, count, matches)
}

pub(super) fn restore(work: &Work<'_>, archive: &Path, id: &str, world: &str) -> Result<()> {
    let pack = archive::Pack::open(work, archive)?;
    if pack.world != world || pack.pid != work.p.id || pack.id != id {
        return Err(MISMATCH.into());
    }
    history::apply(work, pack, false)
}

pub(super) fn restore_existing(
    work: &Work<'_>,
    archive: &Path,
    item: &backup::Snapshot,
) -> Result<()> {
    let pack = archive::Pack::open(work, archive)?;
    if pack.world != item.world || pack.pid != work.p.id || pack.id != item.id {
        return Err(MISMATCH.into());
    }
    history::apply(work, pack, true)
}

pub(super) fn recover(root: &Path) -> Result<()> {
    history::recover(root)
}

pub(super) fn previous(root: &Path) -> Result<Vec<Previous>> {
    history::previous(root)
}

pub(super) fn rollback(work: &Work<'_>, world: &str, token: &str) -> Result<()> {
    history::rollback(work, world, token)
}
