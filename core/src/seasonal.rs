//! The shared .ico remains the resource for legacy links and Add/Remove
//! Programs. Give each season its own additional shell cache key for .lnk.
pub mod cache;
pub mod color;

use crate::{atomic_write, disk, ensure_real, Result};
use std::{fs, path::Path};

pub const ICON_NAME: &str = "BlockHarbor-4.ico";
pub const LINK_ICONS: [&str; 4] = [
    "BlockHarbor-4.winter.ico",
    "BlockHarbor-4.spring.ico",
    "BlockHarbor-4.summer.ico",
    "BlockHarbor-4.autumn.ico",
];
const NAMES: [&str; 4] = ["winter", "spring", "summer", "autumn"];
const ICONS: [&[u8]; 4] = [
    include_bytes!("../../tools/build_setup/icons/winter.ico"),
    include_bytes!("../../tools/build_setup/icons/spring.ico"),
    include_bytes!("../../tools/build_setup/icons/summer.ico"),
    include_bytes!("../../tools/build_setup/icons/autumn.ico"),
];

pub fn fixed(name: &str) -> Option<usize> {
    NAMES.iter().position(|&s| s == name)
}

fn month_index(month: u16) -> usize {
    if (1..=12).contains(&month) {
        usize::from((month % 12) / 3)
    } else {
        0
    }
}

fn effective(name: &str, month: impl FnOnce() -> u16) -> usize {
    fixed(name).unwrap_or_else(|| month_index(month()))
}

pub fn current(name: &str) -> usize {
    effective(name, || {
        #[cfg(windows)]
        let month = {
            let mut now = windows_sys::Win32::Foundation::SYSTEMTIME::default();
            // SAFETY: local time is written to a valid SYSTEMTIME.
            unsafe { windows_sys::Win32::System::SystemInformation::GetLocalTime(&mut now) };
            now.wMonth
        };
        #[cfg(not(windows))]
        let month = time::OffsetDateTime::now_utc().month() as u16;
        month
    })
}

/// A legacy installation has no icon file. Recognise only the four shipped
/// resources, never silently replace a user's own file of the same name.
pub fn installed_icon(dir: &Path) -> Result<Option<usize>> {
    let path = dir.join(ICON_NAME);
    ensure_real(&path)?;
    if !path.try_exists().map_err(disk)? {
        return Ok(None);
    }
    let metadata = path.metadata().map_err(disk)?;
    if metadata.is_file() && ICONS.iter().any(|b| b.len() as u64 == metadata.len()) {
        let bytes = fs::read(&path).map_err(disk)?;
        if let Some(i) = ICONS.iter().position(|&b| b == bytes) {
            return Ok(Some(i));
        }
    }
    Err("Файл значка не принадлежит BlockHarbor.".into())
}

/// Use only exact copies of the packaged artwork. In particular, repairs and
/// uninstall must not remove user artwork under a reserved name.
pub fn check_link_icon(dir: &Path, index: usize) -> Result<bool> {
    let name = LINK_ICONS.get(index).ok_or("Недопустимый сезон.")?;
    let path = dir.join(name);
    ensure_real(&path)?;
    if !path.try_exists().map_err(disk)? {
        return Ok(false);
    }
    let metadata = path.metadata().map_err(disk)?;
    let expected = ICONS[index];
    if metadata.is_file()
        && metadata.len() == expected.len() as u64
        && fs::read(&path).map_err(disk)? == expected
    {
        return Ok(true);
    }
    Err("Файл значка не принадлежит BlockHarbor.".into())
}

pub fn install_link_icons(staged: &Path) -> Result<()> {
    for (i, name) in LINK_ICONS.iter().enumerate() {
        if !check_link_icon(staged, i)? {
            atomic_write(&staged.join(name), ICONS[i])?;
        }
    }
    Ok(())
}

/// A link with an explicit custom resource is user-owned. Only migrate
/// links referencing this executable or a resource from its installation.
pub fn launcher_icon(icon: &Path, installed: &Path, dir: &Path, allow_shared: bool) -> bool {
    let old = icon.as_os_str();
    if old.is_empty() || old.eq_ignore_ascii_case(installed.as_os_str()) {
        return true;
    }
    let matches = |name: &str| old.eq_ignore_ascii_case(dir.join(name).as_os_str());
    if allow_shared && installed.parent() == Some(dir) && matches(ICON_NAME) {
        return installed_icon(dir).is_ok();
    }
    // A manually replaced seasonal ICO is user artwork. Missing managed
    // files can still be migrated to an existing verified resource.
    LINK_ICONS
        .iter()
        .position(|name| matches(name))
        .is_some_and(|i| check_link_icon(dir, i).is_ok())
}

pub fn sync_icon(dir: &Path, index: usize) -> Result<bool> {
    let bytes = ICONS.get(index).ok_or("Недопустимый сезон.")?;
    if installed_icon(dir)? == Some(index) {
        return Ok(false);
    }
    atomic_write(&dir.join(ICON_NAME), bytes)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn seasons_use_local_calendar_unless_fixed() {
        assert_eq!(
            (1..=12).map(month_index).collect::<Vec<_>>(),
            [0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 0]
        );
        for (i, s) in NAMES.iter().enumerate() {
            assert_eq!(current(s), i);
        }
        assert!(fixed("auto").is_none());
        assert!(fixed("../icon").is_none());
    }
    #[test]
    fn rotate_one_shared_icon_without_replacing_custom_art() {
        let t = tempfile::tempdir().unwrap();
        let dir = t.path();
        for i in [3, 0, 1, 2, 3] {
            assert!(sync_icon(dir, i).unwrap());
            assert_eq!(installed_icon(dir).unwrap(), Some(i));
            assert!(!sync_icon(dir, i).unwrap());
        }
        assert_eq!(fs::read_dir(dir).unwrap().count(), 1);
        let path = dir.join(ICON_NAME);
        fs::write(&path, b"custom").unwrap();
        assert!(sync_icon(dir, 1).is_err());
        assert_eq!(fs::read(path).unwrap(), b"custom");
    }
    #[test]
    fn shell_cache_keys_use_verified_seasonal_copies() {
        let t = tempfile::tempdir().unwrap();
        let dir = t.path();
        install_link_icons(dir).unwrap();
        install_link_icons(dir).unwrap();
        assert_eq!(fs::read_dir(dir).unwrap().count(), 4);
        for (i, name) in NAMES.iter().enumerate() {
            assert_eq!(LINK_ICONS[i], format!("BlockHarbor-4.{name}.ico"));
            assert!(check_link_icon(dir, i).unwrap());
        }
        let path = dir.join(LINK_ICONS[1]);
        fs::write(&path, ICONS[3]).unwrap();
        assert!(check_link_icon(dir, 1).is_err());
        assert!(install_link_icons(dir).is_err());
        assert_eq!(fs::read(path).unwrap(), ICONS[3]);
        assert!(check_link_icon(dir, 4).is_err());
    }
    #[test]
    fn only_migrate_owned_link_resources_from_same_installation() {
        let t = tempfile::tempdir().unwrap();
        let dir = t.path();
        let target = dir.join("BlockHarbor.exe");
        let owned = |icon: &Path| launcher_icon(icon, &target, dir, true);
        install_link_icons(dir).unwrap();
        sync_icon(dir, 0).unwrap();
        assert!(owned(&target));
        assert!(owned(Path::new("")));
        assert!(owned(&dir.join(ICON_NAME)));
        assert!(!launcher_icon(&dir.join(ICON_NAME), &target, dir, false));
        assert!(!owned(&dir.join("custom.ico")));
        for name in LINK_ICONS {
            assert!(owned(&dir.join(name)));
            assert!(!owned(&Path::new("other").join(name)));
        }
        let changed = dir.join(LINK_ICONS[1]);
        fs::write(&changed, b"custom").unwrap();
        assert!(!owned(&changed));
        fs::write(dir.join(ICON_NAME), b"custom").unwrap();
        assert!(!owned(&dir.join(ICON_NAME)));
    }

    #[test]
    fn rapid_choices_end_on_the_calendar_including_when_the_resource_repeats() {
        let t = tempfile::tempdir().unwrap();
        let dir = t.path();
        install_link_icons(dir).unwrap();
        let target = dir.join("BlockHarbor.exe");
        let mut previous = target.clone();
        for month in 1..=12 {
            for choice in [
                "winter", "spring", "summer", "autumn", "spring", "auto", "auto",
            ] {
                let index = effective(choice, || month);
                assert!(launcher_icon(&previous, &target, dir, true));
                sync_icon(dir, index).unwrap();
                previous = dir.join(LINK_ICONS[index]);
                assert_eq!(
                    fs::read(&previous).unwrap(),
                    fs::read(dir.join(ICON_NAME)).unwrap()
                );
            }
            assert_eq!(installed_icon(dir).unwrap(), Some(month_index(month)));
        }
    }

    #[test]
    fn portable_links_use_only_their_verified_resource_directory() {
        let t = tempfile::tempdir().unwrap();
        let exe = t.path().join("BlockHarbor.exe");
        let cache = t.path().join("shell-icons");
        install_link_icons(&cache).unwrap();
        let owned = |icon: &Path| launcher_icon(icon, &exe, &cache, false);
        assert!(owned(&exe));
        assert!(owned(&cache.join(LINK_ICONS[2])));
        assert!(!owned(&cache.join(ICON_NAME)));
        assert!(!owned(&t.path().join(LINK_ICONS[2])));
    }

    #[cfg(unix)]
    #[test]
    fn reparse_point_never_redirects_icon_update() {
        let t = tempfile::tempdir().unwrap();
        let p = t.path().join("stable.ico");
        fs::write(&p, ICONS[0]).unwrap();
        std::os::unix::fs::symlink(&p, t.path().join(ICON_NAME)).unwrap();
        assert!(sync_icon(t.path(), 1).is_err());
        assert_eq!(fs::read(p).unwrap(), ICONS[0]);
    }
}
