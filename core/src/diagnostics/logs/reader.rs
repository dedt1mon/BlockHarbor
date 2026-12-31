//! Only regular, single-link files. Do not follow redirects, parse a
//! launcher argument file, or allocate based on the size of a game log.
use crate::{ensure_real, linked, profiles::one_link};
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

const HEAD: u64 = 96 * 1024;
const TAIL: u64 = 192 * 1024;
pub(super) const MAX_ENTRIES: usize = 4096;

pub(super) struct Candidate {
    pub path: PathBuf,
    pub created: SystemTime,
    pub modified: SystemTime,
    size: u64,
}

impl Candidate {
    pub fn file(path: PathBuf) -> Option<Self> {
        ensure_real(&path).ok()?;
        let info = fs::symlink_metadata(&path).ok()?;
        if linked(&info) || !info.is_file() || !one_link(&path, &info) {
            return None;
        }
        let modified = info.modified().ok()?;
        if modified > SystemTime::now().checked_add(Duration::from_secs(30))? {
            return None;
        }
        let created = info.created().unwrap_or(modified).min(modified);
        Some(Self {
            path,
            created,
            modified,
            size: info.len(),
        })
    }

    fn consistent(&self, file: &File) -> Option<()> {
        let info = file.metadata().ok()?;
        ensure_real(&self.path).ok()?;
        if !info.is_file()
            || linked(&info)
            || !one_link(&self.path, &info)
            || info.len() != self.size
            || info.modified().ok()? != self.modified
        {
            return None;
        }
        #[cfg(unix)]
        {
            use std::os::unix::fs::MetadataExt;
            let name = fs::symlink_metadata(&self.path).ok()?;
            if (info.dev(), info.ino()) != (name.dev(), name.ino()) {
                return None;
            }
        }
        Some(())
    }

    pub fn read(&self) -> Option<String> {
        ensure_real(&self.path).ok()?;
        let mut options = File::options();
        options.read(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
        }
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            use windows_sys::Win32::Storage::FileSystem::{
                FILE_FLAG_OPEN_REPARSE_POINT, FILE_SHARE_READ,
            };
            options
                .share_mode(FILE_SHARE_READ)
                .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
        }
        let mut input = options.open(&self.path).ok()?;
        self.consistent(&input)?;
        let mut bytes = Vec::new();
        if self.size <= HEAD + TAIL {
            (&mut input).take(self.size).read_to_end(&mut bytes).ok()?;
        } else {
            (&mut input).take(HEAD).read_to_end(&mut bytes).ok()?;
            bytes.extend_from_slice(b"\n\n");
            input.seek(SeekFrom::Start(self.size - TAIL)).ok()?;
            (&mut input).take(TAIL).read_to_end(&mut bytes).ok()?;
        }
        self.consistent(&input)?;
        Some(String::from_utf8_lossy(&bytes).into_owned())
    }
}

pub(super) fn candidates(
    dir: &Path,
    accept: impl Fn(&str) -> bool,
) -> impl Iterator<Item = Candidate> {
    ensure_real(dir)
        .ok()
        .and_then(|_| fs::read_dir(dir).ok())
        .into_iter()
        .flatten()
        .take(MAX_ENTRIES)
        .filter_map(move |entry| {
            let item = entry.ok()?;
            let os_name = item.file_name();
            let name = os_name.to_str()?;
            if !crate::safe_part(name) || !accept(name) {
                return None;
            }
            Candidate::file(item.path())
        })
}
