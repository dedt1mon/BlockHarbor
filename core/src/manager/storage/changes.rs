//! Short-lived, process-local byte totals for a bounded set of game folders.
//! Neither a deletion manifest nor a source of paths for cleanup. Watch before
//! enumerating, check again after the walk. Any event/error forfeits the hit.
use std::{
    path::Path,
    time::{Duration, Instant},
};

const MAX_AGE: Duration = Duration::from_secs(60);

#[derive(Default)]
pub(crate) struct Totals(
    pub(super) [Option<Snapshot>; 2],
    pub(super) std::collections::HashMap<std::path::PathBuf, Branch>,
    pub(super) Assets,
);

// Asset object folders are independent. A single updated resource must not
// require reading the metadata of every object in the other folders.
#[derive(Default)]
pub(super) struct Assets {
    pub entries: std::collections::HashMap<std::path::PathBuf, Snapshot>,
    #[cfg(target_os = "linux")]
    lanes: platform::Lanes,
}

impl Assets {
    pub fn arm(&mut self, dir: &Path) -> Option<Watch> {
        self.entries.remove(dir);
        if self.entries.len() >= 256 {
            return None;
        }
        #[cfg(target_os = "linux")]
        let mut watch = Watch::grouped(dir, &mut self.lanes)?;
        #[cfg(not(target_os = "linux"))]
        let mut watch = Watch::begin(dir)?;
        watch.enter(dir).then_some(watch)
    }
}

pub(super) struct Branch {
    pub snapshot: Snapshot,
    pub digest: [u8; 32],
}

impl Totals {
    pub(super) fn expire(&mut self) {
        self.1.retain(|_, b| b.snapshot.taken.elapsed() < MAX_AGE);
        self.2.entries.retain(|_, s| s.taken.elapsed() < MAX_AGE);
    }
}

pub(super) struct Snapshot {
    pub bytes: u64,
    pub watch: Watch,
    pub taken: Instant,
}

impl Snapshot {
    pub fn valid(&self, dir: &Path) -> bool {
        self.taken.elapsed() < MAX_AGE && self.watch.unchanged(dir)
    }
}

pub(super) use platform::Watch;

#[cfg(target_os = "linux")]
mod platform {
    use std::{
        ffi::CString,
        os::unix::{
            ffi::OsStrExt,
            fs::MetadataExt,
            io::{AsRawFd, FromRawFd, OwnedFd},
        },
        path::Path,
        sync::{Arc, Weak},
    };
    pub(super) type Lanes = [Weak<OwnedFd>; 16];
    pub struct Watch {
        fd: Arc<OwnedFd>,
        root: (u64, u64),
        count: usize,
    }
    fn identity(path: &Path) -> Option<(u64, u64)> {
        let m = path.symlink_metadata().ok()?;
        m.is_dir().then(|| (m.dev(), m.ino()))
    }
    impl Watch {
        pub fn begin(dir: &Path) -> Option<Self> {
            let root = identity(dir)?;
            let fd = unsafe { libc::inotify_init1(libc::IN_NONBLOCK | libc::IN_CLOEXEC) };
            if fd < 0 {
                return None;
            }
            // SAFETY: a nonnegative result from inotify_init1 is a new owned fd.
            Some(Self {
                fd: Arc::new(unsafe { OwnedFd::from_raw_fd(fd) }),
                root,
                count: 0,
            })
        }
        // Share a small fixed number of inotify queues across the object
        // folders. Any event (including queue overflow) invalidates its
        // entire group. No event parsing, draining, or worker is necessary.
        pub(super) fn grouped(dir: &Path, lanes: &mut Lanes) -> Option<Self> {
            let key = dir
                .file_name()?
                .as_bytes()
                .iter()
                .fold(0usize, |n, b| n.wrapping_mul(31).wrapping_add(*b as usize));
            let lane = &mut lanes[key % 16];
            if let Some(fd) = lane.upgrade() {
                let sub = Self {
                    fd,
                    root: identity(dir)?,
                    count: 0,
                };
                if sub.quiet() {
                    return Some(sub);
                }
            }
            let sub = Self::begin(dir)?;
            *lane = Arc::downgrade(&sub.fd);
            Some(sub)
        }
        pub fn enter(&mut self, dir: &Path) -> bool {
            // Bound native watches even if someone added an enormous directory tree.
            if self.count >= 2048 {
                return false;
            }
            let Ok(path) = CString::new(dir.as_os_str().as_bytes()) else {
                return false;
            };
            let mask = libc::IN_MODIFY
                | libc::IN_CLOSE_WRITE
                | libc::IN_ATTRIB
                | libc::IN_CREATE
                | libc::IN_DELETE
                | libc::IN_MOVED_FROM
                | libc::IN_MOVED_TO
                | libc::IN_DELETE_SELF
                | libc::IN_MOVE_SELF
                | libc::IN_ONLYDIR
                | libc::IN_DONT_FOLLOW;
            self.count += 1;
            unsafe { libc::inotify_add_watch(self.fd.as_raw_fd(), path.as_ptr(), mask) >= 0 }
        }
        pub fn unchanged(&self, dir: &Path) -> bool {
            identity(dir) == Some(self.root) && self.quiet()
        }
        fn quiet(&self) -> bool {
            let mut state = libc::pollfd {
                fd: self.fd.as_raw_fd(),
                events: libc::POLLIN,
                revents: 0,
            };
            // Includes queue overflows and invalidated descriptors. No worker or wait.
            unsafe { libc::poll(&mut state, 1, 0) == 0 }
        }
    }
}

#[cfg(windows)]
mod platform {
    use std::{
        fs::OpenOptions,
        os::windows::{ffi::OsStrExt, fs::OpenOptionsExt, io::AsRawHandle},
        path::Path,
    };
    use windows_sys::Win32::{
        Foundation::{INVALID_HANDLE_VALUE, WAIT_TIMEOUT},
        Storage::FileSystem::*,
        System::Threading::WaitForSingleObject,
    };

    fn identity(dir: &Path) -> Option<(u32, u32, u32)> {
        let file = OpenOptions::new()
            .access_mode(FILE_READ_ATTRIBUTES)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
            .open(dir)
            .ok()?;
        let mut info: BY_HANDLE_FILE_INFORMATION = unsafe { std::mem::zeroed() };
        if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0
            || info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)
                != FILE_ATTRIBUTE_DIRECTORY
            || (info.nFileIndexHigh == 0 && info.nFileIndexLow == 0)
        {
            return None;
        }
        Some((
            info.dwVolumeSerialNumber,
            info.nFileIndexHigh,
            info.nFileIndexLow,
        ))
    }
    pub struct Watch {
        // Change notifications use FindCloseChangeNotification, not CloseHandle.
        handle: isize,
        root: (u32, u32, u32),
    }
    impl Drop for Watch {
        fn drop(&mut self) {
            unsafe {
                FindCloseChangeNotification(self.handle as _);
            }
        }
    }
    impl Watch {
        pub fn begin(dir: &Path) -> Option<Self> {
            let root = identity(dir)?;
            let wide: Vec<_> = dir.as_os_str().encode_wide().chain(Some(0)).collect();
            let filter = FILE_NOTIFY_CHANGE_FILE_NAME
                | FILE_NOTIFY_CHANGE_DIR_NAME
                | FILE_NOTIFY_CHANGE_SIZE
                | FILE_NOTIFY_CHANGE_LAST_WRITE
                | FILE_NOTIFY_CHANGE_ATTRIBUTES
                | FILE_NOTIFY_CHANGE_CREATION
                | FILE_NOTIFY_CHANGE_SECURITY;
            let handle = unsafe { FindFirstChangeNotificationW(wide.as_ptr(), 1, filter) };
            if handle == INVALID_HANDLE_VALUE || handle.is_null() {
                return None;
            }
            Some(Self {
                handle: handle as isize,
                root,
            })
        }
        // One recursive change notification per root.
        pub fn enter(&mut self, _: &Path) -> bool {
            true
        }
        pub fn unchanged(&self, dir: &Path) -> bool {
            identity(dir) == Some(self.root)
                && unsafe { WaitForSingleObject(self.handle as _, 0) == WAIT_TIMEOUT }
        }
    }
}
#[cfg(not(any(target_os = "linux", windows)))]
mod platform {
    use std::path::Path;
    pub struct Watch;
    impl Watch {
        pub fn begin(_: &Path) -> Option<Self> {
            None
        }
        pub fn enter(&mut self, _: &Path) -> bool {
            false
        }
        pub fn unchanged(&self, _: &Path) -> bool {
            false
        }
    }
}
