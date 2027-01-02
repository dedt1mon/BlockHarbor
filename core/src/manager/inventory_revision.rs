//! Cheap change detector for the visible profile. These opaque revisions
//! invalidate display caches only. The normal scans still check file contents,
//! compatibility, world ownership and locks before any operation.
use crate::{disk, ensure_real, linked, Result};
use serde_json::{json, Value};
use std::{
    fs,
    hash::{DefaultHasher, Hash, Hasher},
    io::ErrorKind,
    path::Path,
};

fn stamp(path: &Path, state: &mut DefaultHasher) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(meta) => {
            path.file_name().hash(state);
            let dir = meta.is_dir() && !linked(&meta);
            (dir, meta.len(), meta.modified().ok(), meta.created().ok()).hash(state);
            Ok(dir)
        }
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(false),
        Err(e) => Err(disk(e)),
    }
}

// Read only immediate children in known directories, never follow a link,
// traverse world regions, open an archive or enumerate arbitrary subtrees.
fn children(path: &Path, budget: &mut usize) -> Result<Vec<fs::DirEntry>> {
    ensure_real(path)?;
    let dir = match fs::read_dir(path) {
        Ok(dir) => dir,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(Vec::new()),
        Err(e) => return Err(disk(e)),
    };
    let mut list = Vec::new();
    for child in dir {
        *budget = budget.checked_sub(1).ok_or("Слишком много файлов для быстрой проверки.")?;
        list.push(child.map_err(disk)?);
    }
    list.sort_unstable_by_key(fs::DirEntry::file_name);
    Ok(list)
}

fn files(path: &Path, state: &mut DefaultHasher, budget: &mut usize) -> Result<()> {
    for entry in children(path, budget)? {
        let item = entry.path();
        if stamp(&item, state)? {
            ensure_real(&item)?;
            for file in ["pack.mcmeta", "pack.png"] {
                stamp(&item.join(file), state)?;
            }
        }
    }
    Ok(())
}

pub(super) fn read(root: &Path) -> Result<Value> {
    let mut budget = 32_768;
    let mut revisions = json!({});
    for (kind, folder) in [("mods", "mods"), ("shader", "shaderpacks"), ("resource", "resourcepacks")] {
        let mut state = DefaultHasher::new();
        files(&root.join(folder), &mut state, &mut budget)?;
        if kind == "resource" {
            stamp(&root.join("options.txt"), &mut state)?;
        }
        if kind == "shader" {
            stamp(&root.join("optionsshaders.txt"), &mut state)?;
            let config = root.join("config");
            if stamp(&config, &mut state)? {
                ensure_real(&config)?;
                for file in ["iris.properties", "oculus.properties"] {
                    stamp(&config.join(file), &mut state)?;
                }
            }
        }
        revisions[kind] = json!(state.finish().to_string());
    }
    let mut saves = DefaultHasher::new();
    let mut packs = DefaultHasher::new();
    for entry in children(&root.join("saves"), &mut budget)? {
        let path = entry.path();
        if stamp(&path, &mut saves)? {
            ensure_real(&path)?;
            for file in ["level.dat", "level.dat_old", "icon.png", "session.lock"] {
                stamp(&path.join(file), &mut saves)?;
            }
            entry.file_name().hash(&mut packs);
            files(&path.join("datapacks"), &mut packs, &mut budget)?;
        }
    }
    revisions["worlds"] = json!(saves.finish().to_string());
    revisions["data"] = json!(packs.finish().to_string());
    Ok(revisions)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn changes_stay_in_the_right_profile_and_inventory() {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        let other = root.join("other");
        fs::create_dir_all(root.join("saves/world/datapacks")).unwrap();
        fs::create_dir(root.join("mods")).unwrap();
        let start = read(root).unwrap();
        let blank = read(&other).unwrap();
        fs::write(root.join("mods/a.jar"), b"fixture").unwrap();
        let one = read(root).unwrap();
        assert_ne!(one["mods"], start["mods"]);
        assert_eq!(one["shader"], start["shader"]);
        fs::rename(root.join("mods/a.jar"), root.join("mods/a.jar.disabled")).unwrap();
        assert_ne!(read(root).unwrap()["mods"], one["mods"]);
        fs::write(root.join("saves/world/datapacks/a.zip"), b"data").unwrap();
        assert_ne!(read(root).unwrap()["data"], one["data"]);
        fs::write(root.join("saves/world/level.dat"), b"save").unwrap();
        assert_ne!(read(root).unwrap()["worlds"], one["worlds"]);
        assert_eq!(read(&other).unwrap(), blank);
    }
}
