//! All three installed files are direct children of a single directory.
//! Validate its ancestry once per lookup. Nothing here is cached across
//! calls, in particular when an uninstall is requested later.
use std::{
    ffi::OsStr,
    fs,
    io::Read,
    path::{Path, PathBuf},
};

const MARKER: &[u8] = b"dev.dedtimon.blockharbor.v4/install/1\n";

// A name is only a candidate. Check the v4 marker for installations and
// the actual destination of every shortcut before making any changes.
pub(super) const NAMES: [&str; 2] = ["BlockHarbor", "BlockHarbor 4"];

pub(super) fn launcher_name(stem: &OsStr) -> bool {
    NAMES.iter().any(|name| stem.eq_ignore_ascii_case(OsStr::new(name)))
}

fn regular_file(path: &Path) -> Option<fs::Metadata> {
    let meta = fs::symlink_metadata(path).ok()?;
    (meta.is_file() && !bh_core::linked(&meta)).then_some(meta)
}

pub(super) fn check_marker(dir: &Path) -> Option<()> {
    bh_core::ensure_real(dir).ok()?;
    let marker = dir.join("install-v4.id");
    if regular_file(&marker)?.len() != MARKER.len() as u64 {
        return None;
    }
    // Bound even a concurrent replacement. Reject a short read and any
    // trailing bytes without allocating based on a file-controlled size.
    let mut bytes = [0; MARKER.len()];
    let mut options = fs::OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_FLAG_OPEN_REPARSE_POINT;
        options.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    let mut file = options.open(marker).ok()?;
    file.read_exact(&mut bytes).ok()?;
    (bytes == MARKER && file.read(&mut [0]).ok()? == 0).then_some(())
}

pub(super) fn wizard_exe(dir: &Path) -> Option<PathBuf> {
    check_marker(dir)?;
    let exe = dir.join("Uninstall.exe");
    regular_file(&exe)?;
    regular_file(&dir.join("BlockHarbor.exe"))?;
    Some(exe)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn current_and_legacy_install_names_are_exact() {
        for name in ["BlockHarbor", "BLOCKHARBOR 4"] {
            assert!(launcher_name(OsStr::new(name)));
        }
        for name in ["BlockHarbor 3", "BlockHarbor-4", "BlockHarbor 4 copy", "BlockHarbor."] {
            assert!(!launcher_name(OsStr::new(name)));
        }
    }

    #[test]
    fn installed_files_are_checked_again_before_uninstall() {
        let root = std::env::temp_dir().join(format!("bh-install-test-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let marker = root.join("install-v4.id");
        let uninstaller = root.join("Uninstall.exe");
        let launcher = root.join("BlockHarbor.exe");
        fs::write(&marker, MARKER).unwrap();
        assert!(check_marker(&root).is_some());
        assert!(wizard_exe(&root).is_none());
        fs::write(&launcher, []).unwrap();
        fs::write(&uninstaller, []).unwrap();
        assert_eq!(wizard_exe(&root).as_ref(), Some(&uninstaller));
        for invalid in [vec![1; MARKER.len()], [MARKER, b"x"].concat(), vec![]] {
            fs::write(&marker, invalid).unwrap();
            assert!(wizard_exe(&root).is_none());
        }
        fs::write(&marker, MARKER).unwrap();
        fs::remove_file(&uninstaller).unwrap();
        fs::create_dir(&uninstaller).unwrap();
        assert!(wizard_exe(&root).is_none());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn linked_marker_or_executable_is_never_an_installed_file() {
        #[cfg(unix)]
        use std::os::unix::fs::symlink as link;
        #[cfg(windows)]
        use std::os::windows::fs::symlink_file as link;

        let root = std::env::temp_dir().join(format!("bh-linked-test-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        let target = root.join("other");
        fs::write(&target, MARKER).unwrap();
        let files = [
            "install-v4.id",
            "Uninstall.exe",
            "BlockHarbor.exe",
        ];
        for name in files {
            fs::write(root.join(name), MARKER).unwrap();
        }
        assert!(wizard_exe(&root).is_some());
        for name in files {
            let path = root.join(name);
            fs::remove_file(&path).unwrap();
            if let Err(error) = link(&target, &path) {
                // Windows may disallow creating symlinks outside Developer Mode.
                #[cfg(windows)]
                if error.raw_os_error() == Some(1314) {
                    break;
                }
                panic!("{error}");
            }
            assert!(wizard_exe(&root).is_none());
            fs::remove_file(&path).unwrap();
            fs::write(&path, MARKER).unwrap();
        }
        fs::remove_dir_all(root).unwrap();
    }
}
