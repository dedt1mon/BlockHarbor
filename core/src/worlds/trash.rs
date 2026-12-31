//! The move itself is the record. Each private slot contains exactly one
//! original folder. No recursive deletion, even when a restore conflicts.
use super::{scan, Work};
use crate::{disk, ensure_real, safe_part, Result};
use serde::Serialize;
use std::fs;
use std::path::Path;

const BASE: &str = ".bh/world-trash";
const CHANGED: &str = "Состав корзины изменился. Обнови список миров.";
#[derive(Serialize)]
pub(super) struct Removed {
    world: String,
    token: String,
    created: u64,
}

pub(super) fn list(root: &Path) -> Result<Vec<Removed>> {
    let base = root.join(BASE);
    ensure_real(&base)?;
    let mut items = Vec::new();
    if !base.try_exists().map_err(disk)? {
        return Ok(items);
    }
    for slot in fs::read_dir(&base).map_err(disk)? {
        let slot = slot.map_err(disk)?;
        let Ok(token) = slot.file_name().into_string() else {
            continue;
        };
        if token.len() != 32
            || !token.bytes().all(|c| c.is_ascii_hexdigit())
            || ensure_real(&slot.path()).is_err()
            || !slot.path().is_dir()
        {
            continue;
        }
        let mut children = fs::read_dir(slot.path()).map_err(disk)?;
        let Some(Ok(child)) = children.next() else {
            continue;
        };
        let Ok(world) = child.file_name().into_string() else {
            continue;
        };
        if children.next().is_some()
            || !safe_part(&world)
            || world.to_ascii_lowercase().starts_with(".bh-")
            || ensure_real(&child.path()).is_err()
            || !child.path().is_dir()
        {
            continue;
        }
        if !["level.dat", "level.dat_old"].iter().any(|name| {
            let path = child.path().join(name);
            ensure_real(&path).is_ok() && path.is_file()
        }) {
            continue;
        }
        let created = slot
            .metadata()
            .and_then(|m| m.modified())
            .ok()
            .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
            .map_or(0, |t| t.as_millis() as u64);
        items.push(Removed {
            world,
            token,
            created,
        });
    }
    items.sort_by_key(|r| std::cmp::Reverse(r.created));
    Ok(items)
}
pub(super) fn put(work: &Work<'_>, world: &str) -> Result<String> {
    let source = scan::world(work.root, world)?;
    scan::check_idle(&source)?;
    let base = work.root.join(BASE);
    ensure_real(&base)?;
    fs::create_dir_all(&base).map_err(disk)?;
    let token = uuid::Uuid::new_v4().simple().to_string();
    let slot = base.join(&token);
    ensure_real(&slot)?;
    work.check()?;
    fs::create_dir(&slot).map_err(disk)?;
    if let Err(e) = fs::rename(source, slot.join(world)) {
        let _ = fs::remove_dir(slot);
        return Err(disk(e));
    }
    Ok(token)
}
pub(super) fn take(work: &Work<'_>, token: &str) -> Result<()> {
    let item = list(work.root)?
        .into_iter()
        .find(|r| r.token == token)
        .ok_or(CHANGED)?;
    let slot = work.root.join(BASE).join(item.token);
    let source = slot.join(&item.world);
    let saves = work.root.join("saves");
    let dest = saves.join(&item.world);
    ensure_real(&source)?;
    ensure_real(&dest)?;
    scan::check_idle(&source)?;
    fs::create_dir_all(&saves).map_err(disk)?;
    let key = crate::packs::archive::key(&item.world);
    for f in fs::read_dir(&saves).map_err(disk)? {
        let f = f.map_err(disk)?;
        if crate::packs::archive::key(&f.file_name().to_string_lossy()) == key {
            return Err("Исходная папка уже занята. Оба мира сохранены.".into());
        }
    }
    work.check()?;
    if dest.try_exists().map_err(disk)? {
        return Err(CHANGED.into());
    }
    fs::rename(source, dest).map_err(disk)?;
    let _ = fs::remove_dir(slot);
    Ok(())
}
