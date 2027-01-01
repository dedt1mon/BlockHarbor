//! 3.0.1's helper always restarts the previous absolute executable after a
//! successful silent setup. Leave its directory and shortcuts untouched apart
//! from that one verified executable. A renamed worker only forwards startup.
use super::{inspect, Result, INVALID, IO, PATH};
use bh_core::ensure_real;
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};

pub const APP: &str = "BlockHarbor.exe";
// Official release v3.0.1. The installer and standalone download contain the
// very same binary (.github/workflows/release.yml, build_installer.py).
pub const V301: (u64, &str) = (
    119_996_855,
    "09ef471857b4dbb5faed29e0af995900e6600c381808d4c275568284820381a7",
);

fn checked(path: &Path, expected: (u64, &str)) -> Result<()> {
    ensure_real(path).map_err(|_| PATH)?;
    let mut input = fs::File::open(path).map_err(|_| PATH)?;
    let meta = input.metadata().map_err(|_| IO)?;
    if !meta.is_file() || meta.len() != expected.0 {
        return Err(INVALID);
    }
    let mut h = Sha256::new();
    if std::io::copy(&mut input, &mut h).map_err(|_| IO)? != expected.0
        || hex::encode(h.finalize()) != expected.1
    {
        return Err(INVALID);
    }
    Ok(())
}

fn staged_copy(src: &Path, dest: &Path) -> Result<tempfile::NamedTempFile> {
    ensure_real(src).map_err(|_| PATH)?;
    ensure_real(dest).map_err(|_| PATH)?;
    let mut file = tempfile::NamedTempFile::new_in(dest.parent().ok_or(PATH)?).map_err(|_| IO)?;
    let mut input = fs::File::open(src).map_err(|_| IO)?;
    if !input.metadata().map_err(|_| IO)?.is_file() {
        return Err(PATH);
    }
    std::io::copy(&mut input, &mut file).map_err(|_| IO)?;
    file.as_file().sync_all().map_err(|_| IO)?;
    Ok(file)
}

// The stock 3.0.1 installer owned the directory later used by v4. NSIS
// redirects v4 to the separate publisher directory in exactly this case.
// This path check never grants permission to replace a file by itself.
pub(super) fn default_301_handoff(old: &Path, dest: &Path, local: &Path) -> Result<()> {
    if old != local.join("Programs/BlockHarbor")
        || dest != local.join("Programs/DedTimon/BlockHarbor")
    {
        return Err(PATH);
    }
    for marker in [super::ID, "release.json", "release.json.sig"] {
        let path = old.join(marker);
        ensure_real(&path).map_err(|_| PATH)?;
        if path.try_exists().map_err(|_| PATH)? {
            return Err(PATH);
        }
    }
    Ok(())
}

pub fn prepare(old: &Path, dest: &Path, local: &Path, expected: (u64, &str)) -> Result<()> {
    if !old.is_absolute() || old.parent().is_none() || !local.is_absolute() {
        return Err(PATH);
    }
    #[cfg(windows)]
    if !matches!(
        old.components().next(),
        Some(std::path::Component::Prefix(p)) if matches!(p.kind(), std::path::Prefix::Disk(_))
    ) {
        return Err(PATH);
    }
    let exe = old.join(APP);
    checked(&exe, expected)?;
    let resolved = fs::canonicalize(old).map_err(|_| PATH)?;
    let standard = local.join("Programs/BlockHarbor");
    for folder in [
        dest, &local.join("BlockHarbor-4"), &local.join("BlockHarbor"),
        &local.join("BlockHarbor-4-Backups"), &local.join("BlockHarbor-Development-D1"),
        &local.join("BlockHarbor-Development-D1-Backups"), &standard,
        &local.join("Programs/BlockHarbor 4"), &local.join("Programs/BlockHarbor Development"),
    ] {
        ensure_real(folder).map_err(|_| PATH)?;
        if folder.try_exists().map_err(|_| PATH)? {
            let protected = fs::canonicalize(folder).map_err(|_| PATH)?;
            if resolved.starts_with(&protected) {
                // Both the preflight and the final handoff already verified
                // the executable above. Never exempt children or aliases.
                if folder != standard || resolved != protected || expected != V301 {
                    return Err(PATH);
                }
                default_301_handoff(old, dest, local)?;
            }
        }
    }
    // release 3.0.1 normally made this backup itself. Never replace a
    // conflicting backup. Multi-window updates can use a separate namespace.
    let backup = local.join("BlockHarbor/updates/rollback/BlockHarbor-3.0.1.exe");
    ensure_real(&backup).map_err(|_| PATH)?;
    if !backup.try_exists().map_err(|_| IO)? {
        fs::create_dir_all(backup.parent().ok_or(PATH)?).map_err(|_| IO)?;
        let saved = staged_copy(&exe, &backup)?;
        checked(saved.path(), expected)?;
        saved.persist_noclobber(&backup).map_err(|_| IO)?;
    }
    checked(&backup, expected)
}

pub fn target(dest: &Path) -> Result<PathBuf> {
    inspect(dest, false)?;
    let path = dest.join(APP);
    if !path.is_file() || !dest.join("release.json").is_file() || !dest.join("release.json.sig").is_file() {
        return Err(INVALID);
    }
    Ok(path)
}

pub fn activate(old: &Path, dest: &Path, local: &Path, worker: &Path, expected: (u64, &str)) -> Result<()> {
    target(dest)?;
    let exe = old.join(APP);
    let next = staged_copy(worker, &exe)?;
    prepare(old, dest, local, expected)?;
    // Same-directory replacement. A locked target, changed executable or
    // failed backup leaves the original installation usable.
    next.persist(&exe).map_err(|_| IO)?;
    Ok(())
}
