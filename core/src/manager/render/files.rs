use super::*;
use std::io::{Read, Write};

pub(in crate::manager) fn read(path: &Path, limit: u64) -> Result<Option<Vec<u8>>> {
    ensure_real(path)?;
    let meta = match fs::symlink_metadata(path) {
        Ok(m) => m,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(disk(e)),
    };
    if !meta.is_file() || meta.len() > limit || !one_link(path, &meta) {
        return Err(CHANGED.into());
    }
    let mut out = Vec::with_capacity(meta.len() as usize);
    fs::File::open(path)
        .map_err(disk)?
        .take(limit + 1)
        .read_to_end(&mut out)
        .map_err(disk)?;
    if out.len() as u64 != meta.len() {
        return Err(CHANGED.into());
    }
    Ok(Some(out))
}

pub(in crate::manager) fn create(path: &Path, raw: &[u8]) -> Result<()> {
    let dir = path.parent().ok_or(CHANGED)?;
    ensure_real(path)?;
    fs::create_dir_all(dir).map_err(disk)?;
    ensure_real(path)?;
    let mut f = tempfile::Builder::new()
        .suffix(".part")
        .tempfile_in(dir)
        .map_err(disk)?;
    f.write_all(raw).map_err(disk)?;
    f.as_file().sync_all().map_err(disk)?;
    ensure_real(path)?;
    f.persist_noclobber(path).map_err(|e| disk(e.error))?;
    Ok(())
}

pub(super) fn empty(path: &Path) -> Result<()> {
    ensure_real(path)?;
    if path.try_exists().map_err(disk)? && fs::read_dir(path).map_err(disk)?.next().is_some() {
        return Err(CONFIG.into());
    }
    Ok(())
}

pub(super) fn check_config(root: &Path) -> Result<()> {
    let bytes = read(&root.join(CONF), 8192)?.ok_or(CONFIG)?;
    let config = serde_json::from_slice::<Value>(&bytes).map_err(|_| CONFIG)?;
    let mut expected = local_config();
    if config["enableCape"] == true {
        expected["enableCape"] = json!(true);
    }
    if config != expected {
        return Err(CONFIG.into());
    }
    for extra in ["Plugins", "ExtraList"] {
        empty(&root.join("CustomSkinLoader").join(extra))?;
    }
    Ok(())
}

pub(super) fn cape_config(root: &Path, enabled: bool) -> Result<()> {
    let path = root.join(CONF);
    let raw = read(&path, 8192)?.ok_or(CONFIG)?;
    let value = serde_json::from_slice::<Value>(&raw).map_err(|_| CONFIG)?;
    let mut expected = local_config();
    if value["enableCape"] == true {
        expected["enableCape"] = json!(true);
    }
    if value != expected {
        return Err(CONFIG.into());
    }
    if value["enableCape"] == enabled {
        return Ok(());
    }
    expected["enableCape"] = json!(enabled);
    crate::atomic_write(&path, expected.to_string().as_bytes())
}

pub(super) fn provider(root: &Path) -> Result<()> {
    // Modrinth idMHQ4n2, MIqTJrm5, CustomSkinLoader Universal 15.2, build 42.
    let dir = root.join("mods");
    ensure_real(&dir)?;
    if dir.is_dir() {
        for entry in fs::read_dir(dir).map_err(disk)? {
            let item = entry.map_err(disk)?;
            let path = item.path();
            if !path
                .extension()
                .is_some_and(|s| s.eq_ignore_ascii_case("jar"))
                || item.metadata().map_err(disk)?.len() != 224975
            {
                continue;
            }
            if let Some(bytes) = read(&path, 224975)? {
                if digest(&bytes) == HASH {
                    return Ok(());
                }
            }
        }
    }
    Err(PROVIDER.into())
}

fn site_limit(path: &Path) -> u64 {
    if path.extension().is_some_and(|ext| ext=="png") {
        bh_skin::MAX_IMPORT as u64
    } else {
        bh_skin::MAX_BYTES as u64
    }
}

/// A peer cache always has a bounded, known file set. Do not mix it with
/// externally placed profile JSONs, alternate textures or directory links.
pub(super) fn verify_site(root: &Path, state: &State) -> Result<()> {
    let known = state.files();
    let site = root.join(SITE);
    for (dir, prefix) in [(site.clone(), ""), (site.join("textures"), "textures/")] {
        ensure_real(&dir)?;
        if !dir.try_exists().map_err(disk)? {
            continue;
        }
        for item in fs::read_dir(&dir).map_err(disk)? {
            let entry = item.map_err(disk)?;
            let name = entry.file_name().into_string().map_err(|_| CHANGED)?;
            if prefix.is_empty() && name == "textures" && entry.file_type().map_err(disk)?.is_dir()
            {
                continue;
            }
            let key = format!("{prefix}{name}");
            let expected = known.get(&key).ok_or(CHANGED)?;
            let raw = read(&entry.path(), site_limit(&entry.path()))?.ok_or(CHANGED)?;
            if digest(&raw) != *expected {
                return Err(CHANGED.into());
            }
        }
    }
    Ok(())
}

pub(super) fn clear(root: &Path, old: &State) -> Result<()> {
    let mut failure = None;
    for (name, hash) in old.files() {
        let path = root.join(SITE).join(name);
        // An external edit or a Windows share lock on one file should
        // never prevent us from removing other verified player data.
        let result = match read(&path, site_limit(&path)) {
            Ok(None) => Ok(()),
            Ok(Some(bytes)) if digest(&bytes) == hash => {
                ensure_real(&path).and_then(|_| fs::remove_file(path).map_err(disk))
            }
            Ok(Some(_)) => Err(CHANGED.to_string()),
            Err(error) => Err(error),
        };
        if let Err(error) = result {
            failure.get_or_insert(error);
        }
    }
    failure.map_or(Ok(()), Err)
}

pub(super) fn publish(
    root: &Path,
    old: &State,
    next: &State,
    players: &[Texture<'_>],
) -> Result<()> {
    let first = old.files();
    let last = next.files();
    let site = root.join(SITE);
    let mut retained = BTreeSet::new();
    for (name, hash) in &first {
        let path = site.join(name);
        if let Some(bytes) = read(&path, site_limit(&path))? {
            if &digest(&bytes) != hash {
                return Err(CHANGED.into());
            }
            if last.get(name) == Some(hash) {
                retained.insert(name.as_str());
            } else {
                ensure_real(&path)?;
                fs::remove_file(path).map_err(disk)?;
            }
        }
    }
    if retained.len() == last.len() && next.players == old.players {
        return Ok(());
    }
    for name in last.keys() {
        if !retained.contains(name.as_str())
            && read(&site.join(name), site_limit(&site.join(name)))?.is_some()
        {
            return Err(CHANGED.into());
        }
    }
    // Durable allowlist before first file so a later startup can clean even a
    // partially published batch. Publish profiles after all PNGs are available.
    next.save(root)?;
    let mut seen = BTreeSet::new();
    for (item, texture) in next.players.iter().zip(players) {
        if let (Some(hash), Some(png)) = (&item.cape, texture.cape) {
            let path = format!("textures/{hash}.png");
            if !retained.contains(path.as_str()) && seen.insert(path.clone()) {
                create(&site.join(path), png)?;
            }
        }
        let key = item.texture();
        if !retained.contains(key.as_str()) && seen.insert(key.clone()) {
            create(&site.join(key), texture.png)?;
        }
    }
    for item in &next.players {
        let key = item.profile();
        if !retained.contains(key.as_str()) {
            create(&site.join(key), &item.json())?;
        }
    }
    Ok(())
}
