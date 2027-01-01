//! The installer and the launcher use the same signed payload. A change of
//! location is intentionally restricted to known files, never a tree move.
use super::{package, CURRENT};
use crate::{disk, ensure_real, safe_part, seasonal, Result};
use std::{
    fs,
    io::Write,
    path::{Component, Path, PathBuf},
};

pub const NAME: &str = "BlockHarbor";
pub const OLD_NAME: &str = "BlockHarbor 4";

// The unversioned application name also names the legacy user data
// directory. Never use that directory as an installation, even when empty.
pub fn overlaps_legacy_data(dest: &Path, data: &Path) -> bool {
    let (Some(parent), Some(local)) = (dest.parent(), data.parent()) else {
        return true;
    };
    if !dest.file_name().is_some_and(|s| s.eq_ignore_ascii_case(NAME)) {
        return false;
    }
    parent.as_os_str().eq_ignore_ascii_case(local.as_os_str())
        || fs::canonicalize(parent).ok().zip(fs::canonicalize(local).ok())
            .is_some_and(|(a, b)| a.as_os_str().eq_ignore_ascii_case(b.as_os_str()))
}
pub const APP: &str = package::EXE;
const MARKER: &str = "install-v4.id";
const OWNED: &[u8] = b"dev.dedtimon.blockharbor.v4/install/1\n";
const INVALID: &str = "Выбери обычную локальную папку вне каталога лаунчера и его данных.";
const OCCUPIED: &str = "В выбранной папке уже есть файлы. Выбери другую директорию.";
const DAMAGED: &str =
    "Файлы установки изменены или неполны. Восстанови BlockHarbor через установщик.";

pub fn destination(source: &Path, chosen: &Path, data: &Path) -> Result<PathBuf> {
    ensure_real(chosen)?;
    if !chosen.is_absolute() || !chosen.is_dir() {
        return Err(INVALID.into());
    }
    #[cfg(windows)]
    if !matches!(chosen.components().next(),Some(Component::Prefix(p)) if matches!(p.kind(),std::path::Prefix::Disk(_)))
    {
        return Err(INVALID.into());
    }
    let dest = if chosen.file_name().is_some_and(|s| s == NAME) {
        chosen.to_owned()
    } else {
        chosen.join(NAME)
    };
    if overlaps_legacy_data(&dest, data) {
        return Err(INVALID.into());
    }
    for part in dest.parent().ok_or(INVALID)?.components() {
        match part {
            Component::Normal(s) => {
                let name = s.to_str().ok_or(INVALID)?;
                if !safe_part(name)
                    || ["blockharbor", "blockharbor-dev", "blockharbor-dev4", "blockharbor-4", "blockharbor-4-backups", "blockharbor 4", "blockharbor-development-d1", "blockharbor-development-d1-backups", "blockharbor development"]
                        .iter()
                        .any(|x| name.eq_ignore_ascii_case(x))
                    || name
                        .to_ascii_lowercase()
                        .starts_with("dev.dedtimon.blockharbor.")
                {
                    return Err(INVALID.into());
                }
            }
            Component::RootDir | Component::Prefix(_) => {}
            _ => return Err(INVALID.into()),
        }
    }
    ensure_real(&dest)?;
    let parent = fs::canonicalize(&dest.parent().ok_or(INVALID)?).map_err(disk)?;
    let actual = parent.join(NAME);
    let source = fs::canonicalize(source).map_err(disk)?;
    if actual.starts_with(&source)
        || source.starts_with(&actual)
        || fs::canonicalize(data).is_ok_and(|d| actual.starts_with(&d) || d.starts_with(&actual))
        || dest.join(APP).to_string_lossy().encode_utf16().count() >= 248
    {
        return Err(INVALID.into());
    }
    if dest.try_exists().map_err(disk)?
        && (!dest.is_dir() || fs::read_dir(&dest).map_err(disk)?.next().is_some())
    {
        return Err(OCCUPIED.into());
    }
    Ok(dest)
}

fn names(src: &Path, installed: bool) -> Result<Vec<&'static str>> {
    if package::verify(src, CURRENT)?["ok"] != true {
        return Err(DAMAGED.into());
    }
    let mut names = package::FILES.to_vec();
    names.extend(["release.json", "release.json.sig"]);
    if installed {
        if package::read(&src.join(MARKER), 64)? != OWNED {
            return Err(DAMAGED.into());
        }
        names.extend([MARKER, "Uninstall.exe", "LICENSE", "THIRD_PARTY.txt"]);
        if seasonal::installed_icon(src)?.is_some() {
            names.push(seasonal::ICON_NAME)
        }
        for (i, n) in seasonal::LINK_ICONS.iter().enumerate() {
            if seasonal::check_link_icon(src, i)? {
                names.push(n)
            }
        }
    }
    Ok(names)
}

pub struct CopyGuard {
    dest: PathBuf,
    written: Vec<(&'static str, String)>,
    new_folder: bool,
    committed: bool,
}

impl CopyGuard {
    pub fn commit(mut self) {
        self.committed = true
    }
    fn write(&mut self, source: &Path, name: &'static str) -> Result<()> {
        let bytes = package::read(&source.join(name), 80 * 1024 * 1024)?;
        let hash = package::digest(&bytes);
        let path = self.dest.join(name);
        ensure_real(&self.dest)?;
        let mut stream = fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(&path)
            .map_err(disk)?;
        if let Err(e) = stream.write_all(&bytes).and_then(|_| stream.sync_all()) {
            drop(stream);
            let _ = fs::remove_file(path);
            return Err(disk(e));
        }
        self.written.push((name, hash));
        Ok(())
    }
}
impl Drop for CopyGuard {
    fn drop(&mut self) {
        if self.committed || ensure_real(&self.dest).is_err() {
            return;
        }
        for (name, hash) in self.written.iter().rev() {
            let path = self.dest.join(name);
            if package::read(&path, 80 * 1024 * 1024)
                .is_ok_and(|data| package::digest(&data) == *hash)
            {
                let _ = fs::remove_file(path);
            }
        }
        if self.new_folder {
            let _ = fs::remove_dir(&self.dest);
        }
    }
}

pub fn copy(src: &Path, dest: &Path, installed: bool) -> Result<CopyGuard> {
    let files = names(src, installed)?;
    ensure_real(dest)?;
    let new_folder = !dest.try_exists().map_err(disk)?;
    if new_folder {
        fs::create_dir(dest).map_err(disk)?
    }
    let mut guard = CopyGuard {
        dest: dest.to_owned(),
        new_folder,
        written: Vec::new(),
        committed: false,
    };
    if fs::read_dir(dest).map_err(disk)?.next().is_some() {
        return Err(OCCUPIED.into());
    }
    for name in files {
        guard.write(src, name)?
    }
    let checked = names(dest, installed)?;
    if fs::read_dir(dest).map_err(disk)?.count() != checked.len() {
        return Err(OCCUPIED.into());
    }
    Ok(guard)
}

/// Called only after the new installed window is visible and the previous
/// process has exited. Unknown and changed files always stay in place.
pub fn retire(old: &Path, new: &Path) -> Result<()> {
    if !old.file_name().is_some_and(|s| s == NAME || s == OLD_NAME)
        || new.file_name() != Some(NAME.as_ref())
        || fs::canonicalize(old).map_err(disk)? == fs::canonicalize(new).map_err(disk)?
    {
        return Err(INVALID.into());
    }
    let old_names = names(old, true)?;
    let current = names(new, true)?;
    if package::read(&old.join("release.json"), 16384)?
        != package::read(&new.join("release.json"), 16384)?
    {
        return Err(DAMAGED.into());
    }
    for name in old_names {
        if !current.contains(&name) {
            continue;
        }
        let original = old.join(name);
        let read_hash = |p: &Path| package::read(p, 80 * 1024 * 1024).map(|v| package::digest(&v));
        if read_hash(&original)? == read_hash(&new.join(name))? {
            fs::remove_file(original).map_err(disk)?
        }
    }
    let _ = fs::remove_dir(old);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn choose_parent_or_empty_install_dir_only() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let source = root.join("old");
        let data = root.join("data");
        let selected = root.join("Новая папка");
        for d in [&source, &data, &selected] {
            fs::create_dir(d).unwrap()
        }
        let dest = destination(&source, &selected, &data).unwrap();
        assert!(destination(&source, root, &data).is_err());
        assert!(destination(&source, &root.join(NAME), &data).is_err());
        assert_eq!(dest, selected.join(NAME));
        fs::create_dir(&dest).unwrap();
        assert_eq!(destination(&source, &dest, &data).unwrap(), dest);
        fs::write(dest.join("other"), b"keep").unwrap();
        assert!(destination(&source, &selected, &data).is_err());
        for invalid in [&source, &data, &root.join("missing")] {
            assert!(destination(&source, invalid, &data).is_err())
        }
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(&selected, root.join("alias")).unwrap();
            assert!(destination(&source, &root.join("alias"), &data).is_err());
        }
    }

    #[test]
    fn interrupted_copy_preserves_unrelated_and_replaced_files() {
        let t = tempfile::tempdir().unwrap();
        let d = t.path().join("new");
        fs::create_dir(&d).unwrap();
        for name in ["LICENSE", "Uninstall.exe"] {
            fs::write(t.path().join(name), b"old").unwrap()
        }
        let mut guard = CopyGuard {
            dest: d.clone(),
            written: vec![],
            new_folder: false,
            committed: false,
        };
        guard.write(t.path(), "LICENSE").unwrap();
        guard.write(t.path(), "Uninstall.exe").unwrap();
        fs::write(d.join("LICENSE"), b"user").unwrap();
        fs::write(d.join("world"), b"keep").unwrap();
        drop(guard);
        assert!(!d.join("Uninstall.exe").exists());
        assert_eq!(fs::read(d.join("LICENSE")).unwrap(), b"user");
        assert!(d.join("world").exists());
    }

    #[test]
    #[ignore = "R66 signed setup fixture"]
    fn signed_move_and_retire() {
        let t = tempfile::tempdir().unwrap();
        let old = t.path().join(OLD_NAME);
        let staged = super::super::stage_setup(
            t.path(),
            &PathBuf::from(std::env::var_os("BH_SETUP_FIXTURE").unwrap()),
        )
        .unwrap();
        fs::rename(staged, &old).unwrap();
        fs::write(old.join(MARKER), OWNED).unwrap();
        for n in ["Uninstall.exe", "LICENSE", "THIRD_PARTY.txt", "user.txt"] {
            fs::write(old.join(n), b"abc").unwrap()
        }
        let new = t.path().join("test").join(NAME);
        fs::create_dir(new.parent().unwrap()).unwrap();
        copy(&old, &new, true).unwrap().commit();
        assert!(!new.join("user.txt").exists());
        assert!(copy(&old, &new, true).is_err());
        retire(&old, &new).unwrap();
        assert!(!old.join(APP).exists());
        assert_eq!(fs::read(old.join("user.txt")).unwrap(), b"abc");
        fs::write(new.join(APP), b"corrupt").unwrap();
        assert!(copy(&new, &t.path().join("tampered"), true).is_err());
    }
}
