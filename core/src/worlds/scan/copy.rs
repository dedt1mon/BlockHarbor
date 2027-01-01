//! Clone a stable world into a private sibling tree. The original is never
//! modified. The new name is visible to Minecraft only after the final rename.
use super::{
    check_idle, disk, ensure_real, file_info, linked, nbt, safe_part, valid_folder, File, Path,
    PathBuf, Result, Work, BLOCKED, CHANGED, LARGE,
};
use crate::worlds::backup;
use std::collections::BTreeSet;
use std::fs;
use std::io::{Read, Write};
use std::time::SystemTime;

fn walk(
    work: &Work<'_>,
    root: &Path,
    mut visit: impl FnMut(&Path, &fs::Metadata) -> Result<()>,
) -> Result<u64> {
    let mut count = 0;
    let mut total = 0u64;
    let mut dirs = vec![PathBuf::new()];
    while let Some(dir) = dirs.pop() {
        work.check()?;
        let source = root.join(&dir);
        ensure_real(&source)?;
        for entry in fs::read_dir(source).map_err(disk)? {
            work.check()?;
            let entry = entry.map_err(disk)?;
            let name = entry.file_name();
            if dir.as_os_str().is_empty() && name.eq_ignore_ascii_case("session.lock") {
                continue;
            }
            let rel = dir.join(name);
            let info = fs::symlink_metadata(entry.path()).map_err(disk)?;
            if linked(&info) || (!info.is_file() && !info.is_dir()) {
                return Err(BLOCKED.into());
            }
            count += 1;
            if count > 500_000 || rel.components().count() > 64 {
                return Err(LARGE.into());
            }
            visit(&rel, &info)?;
            if info.is_dir() {
                dirs.push(rel);
            } else {
                total = total.checked_add(info.len()).ok_or(LARGE)?;
            }
        }
    }
    Ok(total)
}

pub(super) fn size(work: &Work<'_>, root: &Path) -> Result<u64> {
    walk(work, root, |_, _| Ok(()))
}

#[derive(PartialEq, Eq, PartialOrd, Ord)]
struct Entry {
    rel: PathBuf,
    dir: bool,
    size: u64,
    modified: SystemTime,
}

fn snapshot(work: &Work<'_>, from: &Path) -> Result<(u64, Vec<Entry>)> {
    let mut rows = Vec::new();
    let mut budget: usize = 64 * 1024 * 1024;
    let total = walk(work, from, |rel, info| {
        budget = budget.checked_sub(rel.as_os_str().len()).ok_or(LARGE)?;
        if !rel
            .file_name()
            .and_then(|n| n.to_str())
            .is_some_and(safe_part)
        {
            return Err(BLOCKED.into());
        }
        rows.push(Entry {
            rel: rel.into(),
            dir: info.is_dir(),
            size: info.len(),
            modified: info.modified().map_err(disk)?,
        });
        Ok(())
    })?;
    rows.sort_unstable();
    Ok((total, rows))
}

pub(super) fn destination(saves: &Path, name: &str) -> Result<String> {
    let clean = name.replace(['<', '>', ':', '"', '/', '\\', '|', '?', '*'], "_");
    let clean = clean.trim_matches([' ', '.']);
    let mut stem = clean.to_owned();
    while stem.len() > 220 {
        stem.pop();
    }
    if !valid_folder(&stem) {
        stem = "Мир".into();
    }
    let key = |s: &str| {
        icu_normalizer::ComposingNormalizer::new_nfc()
            .normalize(s)
            .to_uppercase()
    };
    let mut taken = BTreeSet::new();
    for row in fs::read_dir(saves).map_err(disk)? {
        taken.insert(key(&row.map_err(disk)?.file_name().to_string_lossy()));
    }
    for i in 0..=taken.len() {
        let folder = if i == 0 {
            stem.clone()
        } else {
            format!("{stem} ({i})")
        };
        if !taken.contains(&key(&folder)) && !saves.join(&folder).try_exists().map_err(disk)? {
            return Ok(folder);
        }
    }
    Err("Не удалось подобрать свободное имя папки мира.".into())
}

pub(super) fn duplicate(work: &Work<'_>, from: &Path, name: &str) -> Result<String> {
    let saves = work.root.join("saves");
    ensure_real(&saves)?;
    let folder = destination(&saves, name)?;
    let to = saves.join(&folder);
    (work.stage)("Проверяем файлы мира", 0, 0);
    nbt::read(&from.join("level.dat"))?;
    let (total, rows) = snapshot(work, from)?;
    backup::check_space(work.root, total)?;
    let stage = tempfile::Builder::new()
        .prefix(".bh-world-copy-")
        .tempdir_in(work.root)
        .map_err(disk)?;
    let mut buf = vec![0; 256 * 1024];
    let mut done = 0;
    for row in &rows {
        work.check()?;
        let src = from.join(&row.rel);
        let dst = stage.path().join(&row.rel);
        ensure_real(&dst)?;
        if row.dir {
            fs::create_dir(&dst).map_err(disk)?;
            continue;
        }
        let info = file_info(&src)?;
        if info.len() != row.size || info.modified().map_err(disk)? != row.modified {
            return Err(CHANGED.into());
        }
        let mut input = File::open(src).map_err(disk)?;
        let mut output = File::create_new(dst).map_err(disk)?;
        let mut left = row.size;
        loop {
            work.check()?;
            let count = input.read(&mut buf).map_err(disk)?;
            if count == 0 {
                break;
            }
            left = left.checked_sub(count as u64).ok_or(CHANGED)?;
            output.write_all(&buf[..count]).map_err(disk)?;
            done += count as u64;
            (work.stage)("Создаём копию мира", done, total);
        }
        if left != 0 {
            return Err(CHANGED.into());
        }
        output.flush().map_err(disk)?;
    }
    check_idle(from)?;
    if snapshot(work, from)?.1 != rows {
        return Err(CHANGED.into());
    }
    nbt::rename(&stage.path().join("level.dat"), name)?;
    work.check()?;
    ensure_real(&to)?;
    if to.try_exists().map_err(disk)? {
        return Err("Папка для копии уже занята. Повтори попытку.".into());
    }
    fs::rename(stage.path(), to).map_err(disk)?;
    let _ = stage.keep();
    Ok(folder)
}
