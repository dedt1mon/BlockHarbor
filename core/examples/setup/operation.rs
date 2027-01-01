use bh_core::{ensure_real, maintenance, manager::Manager, safe_part};
use std::fs;
use std::path::{Component, Path};

pub const DIR: &str = maintenance::relocate::NAME;
const ID: &str = "install-v4.id";
const OWNED: &[u8] = b"dev.dedtimon.blockharbor.v4/install/1\n";
const EXTRAS: &[&str] = &["Uninstall.exe", "LICENSE", "THIRD_PARTY.txt"];
const FILES: &[&str] = &[
    "BlockHarbor.exe",
    "BlockHarbor-Steam.exe",
    "steam_api64.dll",
    "steam_appid.txt",
    "WebView2Loader.dll",
    "release.json",
    "release.json.sig",
    bh_core::seasonal::ICON_NAME,
    ID,
];
pub const PATH: u8 = 10;
pub const BUSY: u8 = 11;
pub const INVALID: u8 = 12;
pub const IO: u8 = 13;
pub type Result<T> = std::result::Result<T, u8>;

fn valid_destination(dest: &Path) -> bool {
    if !dest.is_absolute()
        || !dest.file_name().is_some_and(|name| name == DIR || name == maintenance::relocate::OLD_NAME)
    {
        return false;
    }
    #[cfg(windows)]
    if !matches!(
        dest.components().next(),
        Some(Component::Prefix(p)) if matches!(p.kind(), std::path::Prefix::Disk(_))
    ) {
        return false;
    }
    let Some(parent) = dest.parent() else { return false };
    for c in parent.components() {
        match c {
            Component::Normal(name) => {
                let Some(text) = name.to_str() else {
                    return false;
                };
                let folded = text.to_ascii_lowercase();
                if !safe_part(text)
                    || matches!(
                        folded.as_str(),
                        "blockharbor" | "blockharbor-dev" | "blockharbor-dev4" | "blockharbor-4"
                            | "blockharbor 4" | "blockharbor-4-backups"
                            | "blockharbor-development-d1" | "blockharbor-development-d1-backups"
                            | "blockharbor development"
                    )
                    || folded.starts_with("dev.dedtimon.blockharbor.")
                {
                    return false;
                }
            }
            Component::Prefix(_) | Component::RootDir => {}
            _ => return false,
        }
    }
    ensure_real(dest).is_ok()
}

// Refuse to take over a foreign directory, even if a single similarly named
// program exists. Repairs never silently discard third-party files.
fn inspect(dest: &Path, installing: bool) -> Result<bool> {
    if !valid_destination(dest) {
        return Err(PATH);
    }
    if !dest.try_exists().map_err(|_| PATH)? {
        return if installing { Ok(false) } else { Err(PATH) };
    }
    let mut count = 0;
    for entry in fs::read_dir(dest).map_err(|_| PATH)? {
        let e = entry.map_err(|_| PATH)?;
        let name = e.file_name();
        let name = name.to_str().ok_or(PATH)?;
        let link_icon = bh_core::seasonal::LINK_ICONS
            .iter()
            .position(|&n| n == name);
        if (!FILES.contains(&name) && !EXTRAS.contains(&name) && link_icon.is_none())
            || !e.file_type().map_err(|_| PATH)?.is_file()
            || ensure_real(&e.path()).is_err()
        {
            return Err(PATH);
        }
        if name == bh_core::seasonal::ICON_NAME && bh_core::seasonal::installed_icon(dest).is_err()
        {
            return Err(PATH);
        }
        if let Some(i) = link_icon {
            if !bh_core::seasonal::check_link_icon(dest, i).map_err(|_| PATH)? {
                return Err(PATH);
            }
        }
        count += 1;
    }
    if installing && count == 0 {
        return Ok(true);
    }
    let marker = dest.join(ID);
    if fs::metadata(&marker).map_err(|_| PATH)?.len() != OWNED.len() as u64
        || fs::read(marker).map_err(|_| PATH)? != OWNED
    {
        return Err(PATH);
    }
    Ok(true)
}

fn publish(staged: &Path, dest: &Path, previous: &Path) -> Result<()> {
    let had = inspect(dest, true)?;
    if had {
        fs::rename(dest, previous).map_err(|_| IO)?;
    }
    if fs::rename(staged, dest).is_err() {
        if had {
            fs::rename(previous, dest).map_err(|_| IO)?;
        }
        return Err(IO);
    }
    Ok(())
}

/// Re-read just the theme when staging the launcher and its icons. The
/// presentation DLL reads the same setting before the first page. Neither
/// reader should initialise, migrate or create a missing profile.
pub fn preferred_season(data: &Path) -> Option<String> {
    use rusqlite::{Connection, OpenFlags};
    if data.file_name()? != "BlockHarbor-4" || !data.is_absolute() {
        return None;
    }
    for suffix in ["", "-journal", "-wal", "-shm"] {
        let path = data.join(format!("settings.sqlite3{suffix}"));
        ensure_real(&path).ok()?;
        if path.try_exists().ok()? && !path.is_file() {
            return None;
        }
    }
    let db = Connection::open_with_flags(
        data.join("settings.sqlite3"),
        OpenFlags::SQLITE_OPEN_READ_ONLY
            | OpenFlags::SQLITE_OPEN_NOFOLLOW
            | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE,
    )
    .ok()?;
    db.busy_timeout(std::time::Duration::from_millis(100))
        .ok()?;
    db.execute_batch("PRAGMA trusted_schema = OFF; PRAGMA query_only = ON;")
        .ok()?;
    let name: String = db.query_row(
        "SELECT value FROM settings WHERE key='uiSeason' AND value IN ('winter','spring','summer','autumn') LIMIT 1",
        [], |row| row.get(0),
    ).ok()?;
    bh_core::seasonal::fixed(&name).map(|_| name)
}

pub fn install(src: &Path, dest: &Path, data: &Path) -> Result<()> {
    if maintenance::relocate::overlaps_legacy_data(dest, data) {
        return Err(PATH);
    }
    inspect(dest, true)?;
    let parent = dest.parent().ok_or(PATH)?;
    ensure_real(src).map_err(|_| PATH)?;
    let _guard = Manager::setup_lock(data, false).map_err(|_| BUSY)?;
    fs::create_dir_all(parent).map_err(|_| IO)?;
    let tmp = tempfile::Builder::new()
        .prefix("bh4-stage-")
        .tempdir_in(parent)
        .map_err(|_| IO)?;
    let bundle = src.join("BlockHarbor.bhupdate");
    let staged = maintenance::stage_setup(tmp.path(), &bundle).map_err(|_| INVALID)?;
    for item in EXTRAS {
        let input = src.join(item);
        ensure_real(&input).map_err(|_| INVALID)?;
        if !fs::metadata(&input)
            .is_ok_and(|m| m.is_file() && m.len() > 0 && m.len() < 64 * 1024 * 1024)
        {
            return Err(INVALID);
        }
        fs::copy(input, staged.join(item)).map_err(|_| IO)?;
    }
    let preference = preferred_season(data).unwrap_or_default();
    bh_core::seasonal::sync_icon(&staged, bh_core::seasonal::current(&preference))
        .map_err(|_| IO)?;
    bh_core::seasonal::install_link_icons(&staged).map_err(|_| IO)?;
    fs::write(staged.join(ID), OWNED).map_err(|_| IO)?;
    let previous = tmp.path().join("previous");
    if let Err(code) = publish(&staged, dest, &previous) {
        // If a concurrent filesystem error also blocked rollback, preserve
        // the previous installation for recovery instead of deleting it.
        if previous.exists() {
            let _ = tmp.keep();
        }
        return Err(code);
    }
    Ok(())
}

fn inspect_tree(root: &Path) -> Result<()> {
    ensure_real(root).map_err(|_| PATH)?;
    if !root.try_exists().map_err(|_| PATH)? {
        return Ok(());
    }
    let mut pending = vec![root.to_path_buf()];
    while let Some(dir) = pending.pop() {
        for e in fs::read_dir(dir).map_err(|_| IO)? {
            let e = e.map_err(|_| IO)?;
            let t = e.file_type().map_err(|_| IO)?;
            if t.is_symlink() || (!t.is_file() && !t.is_dir()) {
                return Err(PATH);
            }
            #[cfg(windows)]
            {
                use std::os::windows::fs::MetadataExt;
                use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;
                if e.metadata().map_err(|_| IO)?.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT
                    != 0
                {
                    return Err(PATH);
                }
            }
            if t.is_dir() {
                pending.push(e.path());
            }
        }
    }
    Ok(())
}

pub fn remove(dest: &Path, local: &Path, purge: bool) -> Result<()> {
    let data = local.join("BlockHarbor-4");
    if maintenance::relocate::overlaps_legacy_data(dest, &data) {
        return Err(PATH);
    }
    inspect(dest, false)?;
    let cache = local
        .join("dev.dedtimon.blockharbor.v4")
        .join("WebView2");
    if purge {
        inspect_tree(&data)?;
        inspect_tree(&cache)?;
    }
    let guard = Manager::setup_lock(&data, purge).map_err(|_| BUSY)?;
    if purge {
        // The global single-writer lock stays held through deletion. Avoid
        // recursively removing the root after the lock has been released.
        for entry in fs::read_dir(&data).map_err(|_| IO)? {
            let e = entry.map_err(|_| IO)?;
            if e.file_name() == "development.lock" {
                continue;
            }
            if e.file_type().map_err(|_| IO)?.is_dir() {
                fs::remove_dir_all(e.path()).map_err(|_| IO)?;
            } else {
                fs::remove_file(e.path()).map_err(|_| IO)?;
            }
        }
        if cache.try_exists().map_err(|_| IO)? {
            fs::remove_dir_all(&cache).map_err(|_| IO)?;
            let _ = fs::remove_dir(cache.parent().ok_or(PATH)?);
        }
    }
    inspect(dest, false)?;
    for name in FILES
        .iter()
        .chain(EXTRAS)
        .chain(&bh_core::seasonal::LINK_ICONS)
        .copied()
        .filter(|n| *n != ID && *n != "Uninstall.exe")
    {
        let f = dest.join(name);
        if f.try_exists().map_err(|_| IO)? {
            fs::remove_file(f).map_err(|_| IO)?;
        }
    }
    let uninstaller = dest.join("Uninstall.exe");
    if uninstaller.try_exists().map_err(|_| IO)? {
        fs::remove_file(uninstaller).map_err(|_| IO)?;
    }
    fs::remove_file(dest.join(ID)).map_err(|_| IO)?;
    fs::remove_dir(dest).map_err(|_| IO)?;
    drop(guard);
    if purge {
        fs::remove_file(data.join("development.lock")).map_err(|_| IO)?;
        fs::remove_dir(data).map_err(|_| IO)?;
    }
    Ok(())
}

#[cfg(test)]
#[path = "tests.rs"]
mod tests;

#[path = "legacy.rs"]
pub mod legacy;
