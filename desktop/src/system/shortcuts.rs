//! Use distinct resource paths for four seasons and custom colours. Explorer caches the icon
//! by path and index and may ignore changed bytes in a shared .ico. Preserve
//! the shared file for legacy links and Add/Remove Programs. Never resolve a
//! target, run it, or replace a user's own choice of icon.
use super::{
    icon_schedule::{Queue, Step, Wake},
    install_files,
    taskbar,
};
use bh_core::seasonal::{
    check_link_icon, install_link_icons, launcher_icon, sync_icon, ICON_NAME, LINK_ICONS,
};
use std::ffi::{OsStr, OsString};
use std::os::windows::{
    ffi::{OsStrExt, OsStringExt},
    io::AsRawHandle,
};
use std::path::{Component, Path, PathBuf, Prefix};
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use windows::{
    core::{Interface, PCWSTR},
    Win32::{
        Foundation::{HWND, RPC_E_CHANGED_MODE, STG_E_LOCKVIOLATION, STG_E_SHAREVIOLATION},
        System::Com::{
            CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, IPersistFile,
            CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED, STGM_READ,
        },
        UI::Shell::{
            FOLDERID_Desktop, FOLDERID_ImplicitAppShortcuts, FOLDERID_Programs,
            FOLDERID_RoamingAppData, FOLDERID_UserPinned, IExtractIconW, IShellLinkW,
            SHGetKnownFolderPath, ShellLink, KF_FLAG_DEFAULT, SLGP_RAWPATH,
        },
    },
};
use windows_sys::Win32::{
    Foundation::{ERROR_LOCK_VIOLATION, ERROR_SHARING_VIOLATION},
    Storage::FileSystem::{
        GetFileInformationByHandle, GetShortPathNameW, BY_HANDLE_FILE_INFORMATION,
    },
    System::Threading::{GetStartupInfoW, STARTF_TITLEISLINKNAME, STARTUPINFOW},
    UI::Shell::{
        SHChangeNotify, SHGetFileInfoW, SHUpdateImageW, GIL_FORSHELL, GIL_NOTFILENAME,
        GIL_SIMULATEDOC, SHCNE_UPDATEDIR, SHCNE_UPDATEITEM, SHCNF_FLUSHNOWAIT, SHCNF_IDLIST,
        SHCNF_PATHW, SHFILEINFOW, SHGFI_SYSICONINDEX,
    },
};

fn wide(p: &Path) -> Vec<u16> {
    p.as_os_str().encode_wide().chain([0]).collect()
}

fn path_from_buf(raw: &[u16]) -> Option<PathBuf> {
    let n = raw.iter().position(|&n| n == 0)?;
    Some(PathBuf::from(OsString::from_wide(&raw[..n])))
}

fn known(id: &windows::core::GUID) -> Option<PathBuf> {
    // SAFETY: the OS supplies a NUL-terminated string which we copy, then
    // release using its required allocator even if decoding is unsuccessful.
    unsafe {
        let p = SHGetKnownFolderPath(id, KF_FLAG_DEFAULT, None).ok()?;
        let out = OsString::from_wide(p.as_wide());
        CoTaskMemFree(Some(p.0.cast()));
        Some(out.into())
    }
}

fn started_from() -> Option<PathBuf> {
    let mut info = STARTUPINFOW::default();
    // SAFETY: when the launcher was opened using a link, Windows returns its
    // NUL-terminated path in process-owned storage. Copy it synchronously.
    unsafe {
        GetStartupInfoW(&mut info);
        if info.dwFlags & STARTF_TITLEISLINKNAME == 0 || info.lpTitle.is_null() {
            return None;
        }
        Some(OsString::from_wide(PCWSTR(info.lpTitle).as_wide()).into())
    }
}

// Explorer can store %LOCALAPPDATA% in both the target and icon.
// Expand only known, local profile roots. Never call IShellLink::Resolve.
pub(super) fn expanded_local(path: &Path) -> Option<PathBuf> {
    let original = path.to_str()?;
    if original.is_empty() {
        return Some(PathBuf::new());
    }
    let unquoted = match original.strip_prefix('"') {
        Some(rest) => rest.strip_suffix('"')?,
        None => original,
    };
    if unquoted.is_empty() || unquoted.contains(['"', '\0']) {
        return None;
    }
    // Verbatim drive paths from current_exe and Explorer's quoted variants.
    // Do not turn a UNC or a device path into a local executable.
    let path = Path::new(unquoted.strip_prefix(r"\\?\").unwrap_or(unquoted));
    let normalized = if path.is_absolute() {
        path.to_path_buf()
    } else {
        let mut parts = path.components();
        let Component::Normal(first) = parts.next()? else {
            return None;
        };
        let root = [
            "LOCALAPPDATA",
            "USERPROFILE",
            "APPDATA",
            "ProgramFiles",
            "ProgramFiles(x86)",
            "ProgramW6432",
        ]
        .iter()
        .find(|k| first.eq_ignore_ascii_case(OsStr::new(&format!("%{k}%"))))?;
        let mut dir = PathBuf::from(std::env::var_os(root)?);
        for part in parts {
            let Component::Normal(piece) = part else {
                return None;
            };
            dir.push(piece);
        }
        dir
    };
    if !normalized.is_absolute()
        || !matches!(normalized.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_)))
        || normalized
            .components()
            .any(|c| matches!(c, Component::ParentDir))
    {
        return None;
    }
    Some(normalized.components().collect())
}

fn matches_path(path: &Path, expected: &Path) -> bool {
    if path.as_os_str().eq_ignore_ascii_case(expected.as_os_str()) {
        return true;
    }
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn CompareStringOrdinal(
            a: *const u16,
            n: i32,
            b: *const u16,
            m: i32,
            ignore_case: i32,
        ) -> i32;
    }
    let a = wide(path);
    let b = wide(expected);
    // SAFETY: both UTF-16 buffers are terminated. CSTR_EQUAL is 2.
    unsafe { CompareStringOrdinal(a.as_ptr(), -1, b.as_ptr(), -1, 1) == 2 }
}

fn same_file_name(path: &Path, expected: &Path) -> bool {
    if matches_path(path, expected) {
        return true;
    }
    if !path.as_os_str().as_encoded_bytes().contains(&b'~') {
        return false;
    }
    // Compare the legacy 8.3 spelling of our known file. Never open a
    // shortcut's alleged destination to probe for aliases.
    let mut short = vec![0; 32767];
    let original = wide(expected);
    // SAFETY: both buffers remain live and the length is in UTF-16 units.
    let n = unsafe { GetShortPathNameW(original.as_ptr(), short.as_mut_ptr(), short.len() as u32) };
    n > 0
        && (n as usize) < short.len()
        && path_from_buf(&short).is_some_and(|p| matches_path(path, &p))
}

// The shell can redirect Desktop to a synced directory. Allow fully
// resident Cloud Files only, not junctions, symlinks or offline recalls.
// All other launcher storage continues to require ensure_real().
fn resident_link_path(path: &Path) -> bool {
    use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
    use windows_sys::Win32::Storage::FileSystem::{
        FileAttributeTagInfo, GetFileInformationByHandleEx, FILE_ATTRIBUTE_OFFLINE,
        FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS, FILE_ATTRIBUTE_RECALL_ON_OPEN,
        FILE_ATTRIBUTE_REPARSE_POINT, FILE_ATTRIBUTE_TAG_INFO, FILE_FLAG_BACKUP_SEMANTICS,
        FILE_FLAG_OPEN_REPARSE_POINT,
    };
    if !matches!(path.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_)))
        || !path.is_absolute()
        || path.components().any(|c| matches!(c, Component::ParentDir))
    {
        return false;
    }
    let mut chain = path.ancestors().collect::<Vec<_>>();
    while let Some(part) = chain.pop() {
        let Ok(meta) = std::fs::symlink_metadata(part) else {
            return false;
        };
        let attrs = meta.file_attributes();
        if attrs
            & (FILE_ATTRIBUTE_OFFLINE
                | FILE_ATTRIBUTE_RECALL_ON_OPEN
                | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)
            != 0
        {
            return false;
        }
        if attrs & FILE_ATTRIBUTE_REPARSE_POINT == 0 {
            continue;
        }
        let Ok(handle) = std::fs::OpenOptions::new()
            .access_mode(0)
            .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS)
            .open(part)
        else {
            return false;
        };
        let mut tag = FILE_ATTRIBUTE_TAG_INFO::default();
        // SAFETY: a live metadata handle and the requested output type.
        let ok = unsafe {
            GetFileInformationByHandleEx(
                handle.as_raw_handle(),
                FileAttributeTagInfo,
                (&mut tag as *mut FILE_ATTRIBUTE_TAG_INFO).cast(),
                std::mem::size_of_val(&tag) as u32,
            )
        };
        // IO_REPARSE_TAG_CLOUD through IO_REPARSE_TAG_CLOUD_F.
        if ok == 0 || tag.ReparseTag & 0xffff_0fff != 0x9000_001a {
            return false;
        }
    }
    true
}

// None rejects an unsafe file. Some(false) is a transient Explorer lock.
fn local_link(file: &Path) -> Option<bool> {
    if !file.is_absolute()
        || !matches!(file.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_)))
        || file.components().any(|c| matches!(c, Component::ParentDir))
        || !file
            .extension()
            .is_some_and(|s| s.eq_ignore_ascii_case(OsStr::new("lnk")))
        || !resident_link_path(file)
    {
        return None;
    }
    let handle = match std::fs::File::open(file) {
        Ok(handle) => handle,
        Err(e) => {
            return matches!(
                e.raw_os_error()? as u32,
                ERROR_LOCK_VIOLATION | ERROR_SHARING_VIOLATION
            )
            .then_some(false)
        }
    };
    if !handle
        .metadata()
        .is_ok_and(|m| m.is_file() && m.len() <= 1024 * 1024)
    {
        return None;
    }
    let mut meta = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: the borrowed handle is live and metadata is correctly sized.
    unsafe {
        GetFileInformationByHandle(handle.as_raw_handle(), &mut meta) != 0
            && meta.nNumberOfLinks == 1
    }
    .then_some(true)
}

fn notify(file: &Path) {
    let name = wide(file);
    // A hung shell extension must not hold the only writer behind an
    // Explorer-wide synchronous flush during rapid changes of season.
    // SAFETY: SHCNF_PATHW makes the first parameter a NUL-terminated path.
    unsafe {
        SHChangeNotify(
            SHCNE_UPDATEITEM as i32,
            SHCNF_PATHW | SHCNF_FLUSHNOWAIT,
            name.as_ptr().cast(),
            null(),
        )
    }
}

// The taskbar may use the grouped app's virtual AppsFolder item rather
// than an individual .lnk. Resolve only our fixed AppID and notify that
// item after saving the matching shortcuts. This narrow PIDL binding is
// the only Shell_Common function needed here. PIDLs are opaque to us.
fn notify_group(id: &str) {
    use std::ffi::c_void;
    #[link(name = "shell32")]
    unsafe extern "system" {
        fn SHParseDisplayName(
            name: *const u16,
            context: *mut c_void,
            result: *mut *mut c_void,
            attributes: u32,
            actual: *mut u32,
        ) -> i32;
    }
    if !matches!(id, taskbar::INSTALLED | taskbar::PORTABLE) {
        return;
    }
    let name = wide(Path::new(&format!(r"shell:AppsFolder\{id}")));
    let mut item = null_mut();
    // SAFETY: name is a terminated UTF-16 string. The absolute PIDL stays
    // alive through the notification then returns to its COM allocator.
    unsafe {
        if SHParseDisplayName(name.as_ptr(), null_mut(), &mut item, 0, null_mut()) >= 0
            && !item.is_null()
        {
            SHChangeNotify(
                SHCNE_UPDATEITEM as i32,
                SHCNF_IDLIST | SHCNF_FLUSHNOWAIT,
                item,
                null(),
            );
            CoTaskMemFree(Some(item));
        }
    }
}

// File-system work may outlive several UI changes. Each pass checks whether
// it is still the last one, including after a COM call or retry delay.
static GENERATION: AtomicUsize = AtomicUsize::new(0);
static RETRY: Wake = Wake::new();
fn next_generation() -> usize {
    GENERATION.fetch_add(1, Ordering::AcqRel).wrapping_add(1)
}

fn latest(generation: usize) -> bool {
    GENERATION.load(Ordering::Acquire) == generation
}

// Only the old single-file cache and repairs can write the shared icon.
// Desktop and pinned shortcuts use immutable files keyed by season or RGB.
static SHARED: Mutex<()> = Mutex::new(());

struct Artwork {
    target: PathBuf,
    resource: PathBuf,
    id: &'static str,
}

fn portable_icons() -> Option<PathBuf> {
    Some(
        dirs::data_local_dir()?
            .join("BlockHarbor-4")
            .join("shell-icons"),
    )
}

impl Artwork {
    fn get(index: usize, color: Option<u32>, worker: &bh_core::manager::Manager) -> Option<Self> {
        let name = LINK_ICONS.get(index)?;
        if let Some(target) = super::installed_launcher(super::wizard().as_ref()) {
            if let Some(rgb) = color {
                let _read = worker.user_access().ok()?;
                let resource = bh_core::seasonal::cache::prepare(&portable_icons()?, rgb).ok()?;
                return Some(Self {
                    target,
                    resource,
                    id: taskbar::INSTALLED,
                });
            }
            let dir = target.parent()?;
            let ready = match check_link_icon(dir, index) {
                Ok(true) => true,
                Ok(false) => {
                    let _ = install_link_icons(dir);
                    check_link_icon(dir, index).unwrap_or(false)
                }
                Err(_) => false,
            };
            let resource = if ready {
                dir.join(name)
            } else {
                // Managed updates on older installations may have only the
                // shared icon. Never replace an unrecognised user resource.
                let _guard = SHARED.lock().unwrap_or_else(|e| e.into_inner());
                sync_icon(dir, index).ok()?;
                dir.join(ICON_NAME)
            };
            Some(Self {
                target,
                resource,
                id: taskbar::INSTALLED,
            })
        } else {
            // A portable executable may be on a read-only disk. Only use
            // our own local data directory; do not alter the portable ZIP.
            let target = expanded_local(&std::env::current_exe().ok()?)?;
            if !target
                .file_name()?
                .eq_ignore_ascii_case(OsStr::new("BlockHarbor.exe"))
                || !matches!(target.components().next(), Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_)))
            {
                return None;
            }
            let _read = worker.user_access().ok()?;
            let dir = portable_icons()?;
            if let Some(rgb) = color {
                let resource = bh_core::seasonal::cache::prepare(&dir, rgb).ok()?;
                return Some(Self {
                    target,
                    resource,
                    id: taskbar::PORTABLE,
                });
            }
            bh_core::ensure_real(&dir).ok()?;
            std::fs::create_dir_all(&dir).ok()?;
            if !check_link_icon(&dir, index).ok()? {
                install_link_icons(&dir).ok()?;
            }
            Some(Self {
                target,
                resource: dir.join(name),
                id: taskbar::PORTABLE,
            })
        }
    }

    fn accepts(&self, previous: &Path, index: i32) -> bool {
        if same_file_name(previous, &self.target) {
            return index == 0 || taskbar::embedded(index);
        }
        if index != 0 {
            return false;
        }
        let owned = |dir: &Path, installed: bool| {
            if launcher_icon(previous, &self.target, dir, installed) {
                return true;
            }
            LINK_ICONS.iter().chain([&ICON_NAME]).any(|name| {
                let known = dir.join(name);
                same_file_name(previous, &known)
                    && launcher_icon(&known, &self.target, dir, installed)
            })
        };
        // The previous shortcut may refer to either root, regardless of the
        // new resource. Never infer ownership from just the .ico extension.
        (self.id == taskbar::INSTALLED && self.target.parent().is_some_and(|dir| owned(dir, true)))
            || portable_icons().is_some_and(|dir| {
                owned(&dir, false) || bh_core::seasonal::cache::owned(&dir, previous)
            })
    }
}

/// Captured on the UI thread before starting the worker. A fast edit or
/// a newer full publication owns the HWND even if the user toggles back.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct InitialIcon {
    generation: usize,
    index: usize,
    rgb: Option<u32>,
}

impl InitialIcon {
    pub(crate) fn current() -> Self {
        Self {
            generation: GENERATION.load(Ordering::Acquire),
            index: crate::splash::chosen(),
            rgb: crate::splash::logo(),
        }
    }

    pub(crate) fn prepare(self, worker: &bh_core::manager::Manager) -> Option<PathBuf> {
        // Only read a verified season file or prepare an immutable RGB
        // path here. Repairs to shared resources belong exclusively to
        // the serial writer triggered by the first real UI publication.
        if let Some(color) = self.rgb {
            let _read = worker.user_access().ok()?;
            return bh_core::seasonal::cache::prepare(&portable_icons()?, color).ok();
        }
        let dir = taskbar::installed_directory()
            .map(Path::to_owned)
            .or_else(portable_icons)?;
        check_link_icon(&dir, self.index)
            .ok()?
            .then(|| dir.join(LINK_ICONS[self.index]))
    }

    pub(crate) fn apply(self, file: &Path, window: Option<&tauri::WebviewWindow>) {
        // All changes to selection/generation occur on this thread. In
        // particular a preview may change RGB without advancing generation.
        if self != Self::current() {
            return;
        }
        taskbar::selected_link(self.index, self.rgb, file);
        if let Some(hwnd) = window.and_then(|w| w.hwnd().ok()) {
            taskbar::paint(hwnd);
        }
    }
}

// SHUpdateImage takes the PREVIOUS cache key, including its image-list
// slot. Capture it on this worker while the verified link is unchanged.
// No resolution or extraction from foreign paths or non-file cache keys.
struct OldImage {
    path: Vec<u16>,
    index: i32,
    flags: u32,
    slot: i32,
}

impl OldImage {
    fn capture(link: &IShellLinkW, filename: &[u16], previous: &Path, index: i32) -> Option<Self> {
        if previous.as_os_str().is_empty() {
            return None;
        }
        let extract: IExtractIconW = link.cast().ok()?;
        let mut buf = vec![0u16; 32767];
        let (mut key, mut flags) = (0, 0);
        let mut info = SHFILEINFOW::default();
        // SAFETY: COM and file-name buffers are live and correctly sized.
        // The link was just checked for an exact local launcher target.
        unsafe {
            extract
                .GetIconLocation(GIL_FORSHELL, &mut buf, &mut key, &mut flags)
                .ok()?;
            if key != index
                || flags & GIL_NOTFILENAME != 0
                || !expanded_local(&path_from_buf(&buf)?)?
                    .as_os_str()
                    .eq_ignore_ascii_case(previous.as_os_str())
            {
                return None;
            }
            if SHGetFileInfoW(
                filename.as_ptr(),
                0,
                &mut info,
                std::mem::size_of::<SHFILEINFOW>() as u32,
                SHGFI_SYSICONINDEX,
            ) == 0
            {
                return None;
            }
        }
        Some(Self {
            path: wide(previous),
            index,
            flags: flags & GIL_SIMULATEDOC,
            slot: info.iIcon,
        })
    }

    fn invalidate(&self) {
        // SAFETY: only the verified old location and its original cache slot.
        unsafe { SHUpdateImageW(self.path.as_ptr(), self.index, self.flags, self.slot) };
    }
}

#[derive(Debug, PartialEq)]
enum LinkState {
    Busy,
    Unchanged,
    Saved,
}

fn migrate(file: &Path, art: &Artwork, generation: usize) -> Option<LinkState> {
    let result = write_link(file, art, generation, true);
    if result == Some(LinkState::Busy) && latest(generation) {
        // Some shell providers reject additional properties. Start again
        // from disk and write only IconLocation in that case.
        return write_link(file, art, generation, false);
    }
    result
}

fn saved_icon(filename: &[u16], resource: &Path) -> Option<bool> {
    let mut buf = vec![0u16; 32767];
    let mut index = -1;
    // SAFETY: freshly opened, independent COM object in the same STA.
    unsafe {
        let verify: IShellLinkW = CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER).ok()?;
        verify
            .cast::<IPersistFile>()
            .ok()?
            .Load(PCWSTR(filename.as_ptr()), STGM_READ)
            .ok()?;
        verify.GetIconLocation(&mut buf, &mut index).ok()?;
    }
    Some(index == 0 && same_file_name(&expanded_local(&path_from_buf(&buf)?)?, resource))
}

fn write_link(file: &Path, art: &Artwork, generation: usize, metadata: bool) -> Option<LinkState> {
    let installed = &art.target;
    let resource = &art.resource;
    if !local_link(file)? {
        return Some(LinkState::Busy);
    }
    let filename = wide(file);
    let mut buf = vec![0u16; 32767];
    // SAFETY: valid COM apartment, all buffers remain alive throughout each
    // method. SLGP_RAWPATH keeps this read local without target resolution.
    unsafe {
        let link: IShellLinkW = CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER).ok()?;
        let persisted: IPersistFile = link.cast().ok()?;
        if let Err(error) = persisted.Load(PCWSTR(filename.as_ptr()), STGM_READ) {
            let hr = error.code();
            return (hr == STG_E_LOCKVIOLATION
                || hr == STG_E_SHAREVIOLATION
                || hr == windows::core::HRESULT::from_win32(ERROR_LOCK_VIOLATION)
                || hr == windows::core::HRESULT::from_win32(ERROR_SHARING_VIOLATION))
            .then_some(LinkState::Busy);
        }
        let raw = link.GetPath(&mut buf, null_mut(), SLGP_RAWPATH.0 as u32);
        if raw.is_err() || buf[0] == 0 {
            // Some links only contain an ID list. GetPath does not
            // follow a moved target, unlike Resolve.
            buf.fill(0);
            link.GetPath(&mut buf, null_mut(), 0).ok()?;
        }
        if !same_file_name(&expanded_local(&path_from_buf(&buf)?)?, installed) {
            return None;
        }
        buf.fill(0);
        link.GetArguments(&mut buf).ok()?;
        if buf[0] != 0 {
            return None;
        }
        buf.fill(0);
        let mut index = 0;
        link.GetIconLocation(&mut buf, &mut index).ok()?;
        let previous = expanded_local(&path_from_buf(&buf)?)?;
        if !art.accepts(&previous, index) {
            return None;
        }
        let mut changed = index != 0 || !same_file_name(&previous, resource);
        let old = changed
            .then(|| OldImage::capture(&link, &filename, &previous, index))
            .flatten();
        if metadata {
            if let Ok(store) = link.cast() {
                if let Some(added) = taskbar::link_id(&store, art.id) {
                    let pin = taskbar::pin_icon(&store, resource, |path, slot| {
                        expanded_local(path).is_some_and(|p| art.accepts(&p, slot))
                    });
                    changed |= added || pin == Some(true);
                }
            }
        }
        if !changed {
            return Some(LinkState::Unchanged);
        }
        if !latest(generation) {
            return None;
        }
        if !local_link(file)? {
            return Some(LinkState::Busy);
        }
        // Explorer may have opened the link for an earlier change. Retry
        // after releasing the COM object, rechecking ownership each time.
        let icon = wide(resource);
        if link.SetIconLocation(PCWSTR(icon.as_ptr()), 0).is_err()
            || !latest(generation)
            || persisted.Save(PCWSTR(filename.as_ptr()), true).is_err()
        {
            return Some(LinkState::Busy);
        }
        drop(persisted);
        drop(link);
        if saved_icon(&filename, resource) != Some(true) {
            return Some(LinkState::Busy);
        }
        if let Some(image) = old {
            image.invalidate();
        }
    }
    Some(LinkState::Saved)
}

struct Job {
    started: Instant,
    index: usize,
    color: Option<u32>,
    generation: usize,
    window: tauri::WebviewWindow,
    raw: isize,
    worker: Arc<bh_core::manager::Manager>,
}

// Separate ownership of shortcut writes and slow legacy/cache maintenance.
// Each has just one replaceable successor. A locked shared .ico or blocked
// AppsFolder lookup cannot hold a newer desktop or pin change behind it.
struct Maintenance {
    started: Instant,
    index: usize,
    color: Option<u32>,
    generation: usize,
    worker: Arc<bh_core::manager::Manager>,
    art: Option<Artwork>,
    report: Option<LinkReport>,
    readback: std::sync::mpsc::Receiver<(bool, bool)>,
}
static QUEUE: Mutex<Queue<Job, Maintenance>> = Mutex::new(Queue::new());

fn queue() -> std::sync::MutexGuard<'static, Queue<Job, Maintenance>> {
    QUEUE.lock().unwrap_or_else(|e| e.into_inner())
}

pub(super) fn when_idle(done: std::sync::mpsc::Sender<()>) {
    resume_shortcuts();
    queue().when_idle(done);
}

pub(crate) fn resume_shortcuts() {
    let start = queue().reveal();
    if start {
        start_writer();
    }
}

pub(super) fn request(
    index: usize,
    color: Option<u32>,
    unchanged: bool,
    window: tauri::WebviewWindow,
    hwnd: HWND,
    worker: Arc<bh_core::manager::Manager>,
) {
    let started = Instant::now();
    let generation = next_generation();
    RETRY.signal();
    let mut job = Job {
        started,
        index,
        color,
        generation,
        window,
        raw: hwnd.0 as isize,
        worker,
    };
    // Hidden HWND already painted by attach_taskbar. Avoid repeating COM
    // property writes and walking Explorer's folders before the first show.
    if generation == 1 && unchanged && taskbar::window_matches(hwnd) {
        job = match queue().stage_initial(job) {
            Ok(()) => return,
            Err(job) => job,
        };
    }
    taskbar::attach(hwnd);
    if latest(generation) && queue().submit(job) {
        start_writer();
    }
}

fn start_writer() {
    if std::thread::Builder::new()
        .name("season-links".into())
        .spawn(drain)
        .is_err()
    {
        tauri::async_runtime::spawn_blocking(drain);
    }
}

fn drain() {
    loop {
        // Do not keep a temporary MutexGuard through a match or while let.
        let step = queue().step();
        match step {
            Step::Publish(job) => publish(job),
            Step::Stop => return,
            Step::Maintain => break,
        }
    }
    loop {
        let task = queue().take_deferred();
        let Some(task) = task else { return };
        if latest(task.generation) {
            maintain(task);
        }
    }
}

fn publish(job: Job) {
    let Job {
        started,
        index,
        color,
        generation,
        window,
        raw,
        worker,
    } = job;
    if !latest(generation) {
        return;
    }
    let art = Artwork::get(index, color, &worker);
    if !latest(generation) {
        return;
    }
    let report = art.as_ref().map(|art| {
        // Reuse the exact file just verified by Artwork::get instead of
        // rereading all four 376 KiB files on every change.
        taskbar::selected_link(index, color, &art.resource);
        if color.is_some() {
            // A custom path becomes available after disk preparation. Publish
            // it on the HWND before any slow shell provider can delay a pin.
            let _ = window.run_on_main_thread(move || {
                if latest(generation) {
                    taskbar::paint(HWND(raw as _));
                }
            });
        }
        refresh_links(art, generation, started, || {
            // Ask Explorer to pick up the *verified* pin before checking
            // other shell folders or retrying unrelated locked shortcuts.
            let _ = window.run_on_main_thread(move || {
                if latest(generation) {
                    let hwnd = HWND(raw as _);
                    taskbar::paint(hwnd);
                    if latest(generation) {
                        taskbar::refresh_pin(hwnd);
                    }
                }
            });
        })
    });
    if !latest(generation) {
        return;
    }
    // The active window switches immediately. Publish again even if the
    // link was already right, or a temporary lock prevented disk access.
    let (tx, rx) = std::sync::mpsc::channel();
    let _ = window.run_on_main_thread(move || {
        if latest(generation) {
            let hwnd = HWND(raw as _);
            let properties = taskbar::paint(hwnd);
            let _ = tx.send((properties, taskbar::window_matches(hwnd)));
        }
    });
    if report
        .as_ref()
        .is_some_and(|r| r.shell_ready && r.busy == 0)
        && latest(generation)
    {
        if let (Some(dir), Ok(_read)) = (portable_icons(), worker.user_access()) {
            bh_core::seasonal::cache::trim(&dir, color, || latest(generation));
        }
    }
    if latest(generation) {
        queue().deferred(Maintenance {
            started,
            index,
            color,
            generation,
            worker,
            art,
            report,
            readback: rx,
        });
    }
}

fn maintain(task: Maintenance) {
    let Maintenance {
        started,
        index,
        color,
        generation,
        worker,
        art,
        report,
        readback: rx,
    } = task;
    if let Some(ref art) = art {
        refresh_resources(art, index, generation);
    }
    // Local, last attempt only. No link names, user IDs or directory paths.
    // A successful readback is not an observation of Explorer's pixels.
    let until = Instant::now() + Duration::from_millis(250);
    let ui = loop {
        match rx.recv_timeout(Duration::from_millis(8)) {
            Ok(ui) => break Some(ui),
            Err(std::sync::mpsc::RecvTimeoutError::Timeout)
                if latest(generation) && Instant::now() < until =>
            {
                continue
            }
            Err(_) => break None,
        }
    };
    if !latest(generation) {
        return;
    }
    let (Some(dir), Ok(_read)) = (dirs::data_local_dir(), worker.user_access()) else {
        return;
    };
    let file = dir.join("BlockHarbor-4").join("season-icons.json");
    let sample = serde_json::json!({
        "revision":"R31",
        "customLogo":color.map(|v|format!("#{v:06x}")) ,
        "elapsedMs":started.elapsed().as_millis(),
        "season":(["winter","spring","summer","autumn"][index]),
        "installed":art.as_ref().map(|a|a.id==taskbar::INSTALLED),
        "links":report,
        "windowIcons":ui.map(|(_,h)|h),
        "relaunchProperties":ui.map(|(p,_)|p),
    });
    if latest(generation) && bh_core::ensure_real(&file).is_ok() {
        let _ = bh_core::atomic_write(&file, sample.to_string().as_bytes());
    }
}

#[derive(Default, serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct LinkReport {
    shell_ready: bool,
    desktop_candidate: bool,
    desktop_ready_ms: Option<u128>,
    pin_ready_ms: Option<u128>,
    desktop: usize,
    taskbar: usize,
    programs: usize,
    implicit: usize,
    saved: usize,
    busy: usize,
}

fn refresh_resources(art: &Artwork, index: usize, generation: usize) {
    // The uninstall icon is a setup-owned seasonal file in the installation
    // directory. Custom files live in the user cache, never in that directory.
    let Some(dir) = art.target.parent() else {
        return;
    };
    let shared = dir.join(ICON_NAME);
    let changed = art.id == taskbar::INSTALLED && {
        let _guard = SHARED.lock().unwrap_or_else(|e| e.into_inner());
        latest(generation) && (art.resource == shared || sync_icon(dir, index).unwrap_or(false))
    };
    if !latest(generation) {
        return;
    }
    // SAFETY: exclusive thread with no COM interfaces retained between jobs.
    let apartment = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
    if apartment.is_err() && apartment != RPC_E_CHANGED_MODE {
        if changed {
            notify(&shared);
        }
        return;
    }
    for file in
        std::iter::once(&art.resource).chain((changed && art.resource != shared).then_some(&shared))
    {
        if !latest(generation) {
            break;
        }
        let path = wide(file);
        let mut info = SHFILEINFOW::default();
        // SAFETY: the icon resource is local. Update only its cached image
        // index, not global file associations and not the Explorer process.
        unsafe {
            if SHGetFileInfoW(
                path.as_ptr(),
                0,
                &mut info,
                std::mem::size_of::<SHFILEINFOW>() as u32,
                SHGFI_SYSICONINDEX,
            ) != 0
            {
                SHUpdateImageW(path.as_ptr(), 0, 0, info.iIcon);
            }
        }
        notify(file);
    }
    if latest(generation) && art.id == taskbar::INSTALLED {
        notify_group(art.id);
    }
    if apartment.is_ok() {
        // SAFETY: balance the successful COM initialization above.
        unsafe { CoUninitialize() };
    }
}

// Remember renamed pins only as hints. We reload and validate every link
// before touching it, and never persist these paths in diagnostics.
static PINS: Mutex<Vec<PathBuf>> = Mutex::new(Vec::new());

fn default_links(folder: &Option<PathBuf>) -> impl Iterator<Item = PathBuf> + '_ {
    folder.iter().flat_map(|dir| {
        install_files::NAMES.into_iter().map(move |stem| dir.join(stem).with_extension("lnk"))
    })
}

fn refresh_links(
    art: &Artwork,
    generation: usize,
    started: Instant,
    on_pin: impl Fn(),
) -> LinkReport {
    let mut report = LinkReport::default();
    if !latest(generation) {
        return report;
    }
    // SAFETY: this method runs on a blocking thread. Only successful COM
    // initialisations are balanced, after all interface references are gone.
    let apartment = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
    // A runtime worker may already have joined the multithreaded apartment.
    // Use that apartment, but leave its reference count untouched.
    if apartment.is_err() && apartment != RPC_E_CHANGED_MODE {
        return report;
    }
    report.shell_ready = true;
    let mut links = std::collections::BTreeSet::new();
    let start = started_from().and_then(|p| expanded_local(&p));
    let desktop = known(&FOLDERID_Desktop).or_else(|| dirs::home_dir().map(|p| p.join("Desktop")));
    let programs = known(&FOLDERID_Programs)
        .or_else(|| dirs::config_dir().map(|p| p.join(r"Microsoft\Windows\Start Menu\Programs")));
    let pinned = known(&FOLDERID_UserPinned).or_else(|| {
        known(&FOLDERID_RoamingAppData)
            .map(|p| p.join(r"Microsoft\Internet Explorer\Quick Launch\User Pinned"))
    });
    // Explorer can create a per-application shortcut under User Pinned
    // even if the user has not pinned the running window manually. A
    // cached copy there can survive changes to the desktop shortcut.
    let implicit = known(&FOLDERID_ImplicitAppShortcuts)
        .or_else(|| pinned.as_ref().map(|p| p.join("ImplicitAppShortcuts")));
    let taskbar = pinned.as_ref().map(|p| p.join("TaskBar"));
    let under = |file: &Path, base: &Option<PathBuf>| {
        file.parent()
            .zip(base.as_deref())
            .is_some_and(|(parent, dir)| matches_path(parent, dir))
    };
    let mut changed_folders = std::collections::BTreeSet::new();
    let mut pins = Vec::new();
    let mut attempt = |file: &Path| {
        if !latest(generation) {
            return false;
        }
        if under(file, &desktop) && !report.desktop_candidate && resident_link_path(file) {
            report.desktop_candidate = true;
        }
        let result = migrate(file, art, generation);
        if matches!(result, Some(LinkState::Saved | LinkState::Unchanged)) {
            // Only verified taskbar pins qualify. Start menu, desktop
            // and implicit links must not move an unpinned window.
            if under(file, &taskbar) {
                pins.push(file.to_owned());
                report.taskbar += 1;
            } else if under(file, &desktop) {
                report.desktop += 1;
            } else if under(file, &programs) {
                report.programs += 1;
            } else {
                report.implicit += 1;
            }
            report.saved += usize::from(result == Some(LinkState::Saved));
            if let Some(parent) = file.parent() {
                changed_folders.insert(parent.to_owned());
            }
            if latest(generation) {
                notify(file);
                if under(file, &taskbar) && report.pin_ready_ms.is_none() {
                    report.pin_ready_ms = Some(started.elapsed().as_millis());
                    on_pin();
                } else if under(file, &desktop) && report.desktop_ready_ms.is_none() {
                    report.desktop_ready_ms = Some(started.elapsed().as_millis());
                }
            }
        }
        result == Some(LinkState::Busy)
    };

    // Publish the desktop link and pin first. Directory enumeration,
    // the legacy shared .ico sync and slow shell providers come later.
    let mut direct = std::collections::BTreeSet::new();
    let mut locked = Vec::new();
    let known_pins = PINS.lock().unwrap_or_else(|e| e.into_inner()).clone();
    for file in default_links(&desktop)
        .chain(start)
        .chain(default_links(&taskbar))
        .chain(known_pins.into_iter().filter(|p| under(p, &taskbar)))
    {
        if direct.insert(file.clone()) && attempt(&file) {
            locked.push(file);
        }
    }
    let mut folders = vec![
        (taskbar.clone(), true),
        (pinned.as_ref().map(|p| p.join("StartMenu")), true),
        (desktop.clone(), false),
        (programs.clone(), false),
    ];
    if let Some(root) = implicit {
        if latest(generation) && bh_core::ensure_real(&root).is_ok() {
            if let Ok(entries) = std::fs::read_dir(&root) {
                for entry in entries.flatten() {
                    if !latest(generation) {
                        break;
                    }
                    // One level only. Never follow a junction, nor look
                    // outside the system's implicit-shortcut root.
                    if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                        folders.push((Some(entry.path()), true));
                    }
                }
            }
            folders.push((Some(root), true));
        }
    }
    for (folder, all_pins) in folders {
        let Some(base) = folder else {
            continue;
        };
        if !latest(generation) {
            break;
        }
        if !resident_link_path(&base) {
            continue;
        }
        let Ok(entries) = std::fs::read_dir(base) else {
            continue;
        };
        for entry in entries.flatten() {
            if !latest(generation) {
                break;
            }
            // Windows may rename a pin. Verify the exact executable, lack of
            // arguments and our own icon before editing any .lnk.
            if all_pins
                || entry
                    .file_name()
                    .to_string_lossy()
                    .to_ascii_lowercase()
                    .starts_with("blockharbor")
            {
                links.insert(entry.path());
            }
        }
    }
    // Only retry actual locks. A new click interrupts any pending wait.
    let mut pending: Vec<_> = links.into_iter().filter(|p| !direct.contains(p)).collect();
    pending.sort_by_key(|file| {
        if under(file, &taskbar) {
            0
        } else if under(file, &desktop) || under(file, &programs) {
            1
        } else {
            2
        }
    });
    pending.retain(|file| attempt(file));
    pending.extend(locked);
    for delay in [60, 180, 400] {
        if pending.is_empty() || !RETRY.wait(Duration::from_millis(delay), || latest(generation)) {
            break;
        }
        pending.retain(|file| attempt(file));
    }
    if latest(generation) {
        *PINS.lock().unwrap_or_else(|e| e.into_inner()) = pins;
    }
    report.busy = pending.len();
    for folder in changed_folders {
        if !latest(generation) {
            break;
        }
        let name = wide(&folder);
        // SAFETY: a terminated directory path for a verified shortcut.
        unsafe {
            SHChangeNotify(
                SHCNE_UPDATEDIR as i32,
                SHCNF_PATHW | SHCNF_FLUSHNOWAIT,
                name.as_ptr().cast(),
                null(),
            );
        }
    }
    if apartment.is_ok() {
        // SAFETY: balance only the successful COM initialisation above.
        unsafe { CoUninitialize() };
    }
    report
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expands_profile_roots_without_link_resolution() {
        let expected = PathBuf::from(std::env::var_os("LOCALAPPDATA").unwrap())
            .join("Programs")
            .join("BH.exe");
        assert_eq!(
            expanded_local(Path::new(r"%LocalAppData%\Programs\BH.exe")),
            Some(expected)
        );
        assert_eq!(
            expanded_local(Path::new(
                r"C:\Users\Guest\BlockHarbor-4/shell-icons/old.ico"
            ))
            .unwrap()
            .as_os_str(),
            OsStr::new(r"C:\Users\Guest\BlockHarbor-4\shell-icons\old.ico")
        );
        assert!(expanded_local(Path::new(r"C:\Apps\..\other.exe")).is_none());
        assert!(expanded_local(Path::new(r"\\files\icons\other.ico")).is_none());
        assert!(expanded_local(Path::new(r"%TEMP%\other.exe")).is_none());
        assert!(expanded_local(Path::new(r"%LOCALAPPDATA%\..\other.exe")).is_none());
    }

    #[test]
    fn quoted_verbatim_and_unicode_paths_retain_identity() {
        let expected = Path::new(r"C:\Игры\Лаунчер.exe");
        for path in [
            r#""C:\Игры\Лаунчер.exe""#,
            r"\\?\C:\Игры\лаунчер.exe",
            r"c:/игры/лаунчер.exe",
        ] {
            assert!(same_file_name(
                &expanded_local(Path::new(path)).unwrap(),
                expected
            ));
        }
        for path in [
            r#""C:\Apps\x.exe"#,
            r"\\?\UNC\server\x",
            r"\\.\C:\Apps",
            r#""C:\x.exe" --args"#,
        ] {
            assert!(expanded_local(Path::new(path)).is_none());
        }
    }

    #[test]
    fn change_icon_and_identity_on_real_shell_link_and_reject_stale_update() {
        let dir = std::env::temp_dir().join(format!("bh-icon-test-{}", std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        install_link_icons(&dir).unwrap();
        let file = dir.join("BlockHarbor — проверка.lnk");
        let filename = wide(&file);
        // Use a private test target and the actual installed directory layout.
        let target = dir.join("BlockHarbor.exe");
        std::fs::copy(std::env::current_exe().unwrap(), &target).unwrap();
        let mut art = Artwork {
            target,
            resource: dir.join(LINK_ICONS[0]),
            id: taskbar::INSTALLED,
        };
        assert!(art.accepts(&art.target, -32521));
        assert!(art.accepts(&art.target, -32512));
        assert!(art.accepts(&art.target, 1));
        assert!(!art.accepts(&art.target, 5));
        assert!(!art.accepts(&art.target, -12));
        assert!(!art.accepts(&art.resource, -32521));
        assert!(!art.accepts(&dir.join("Other.exe"), -32521));
        // SAFETY: all shell links and buffers live inside this STA. No
        // shortcut is executed or pinned; the only file is in a new test dir.
        unsafe {
            CoInitializeEx(None, COINIT_APARTMENTTHREADED).ok().unwrap();
            {
                let link: IShellLinkW =
                    CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER).unwrap();
                link.SetPath(PCWSTR(wide(&art.target).as_ptr())).unwrap();
                link.SetIconLocation(PCWSTR(wide(&art.target).as_ptr()), -32521)
                    .unwrap();
                link.cast::<IPersistFile>()
                    .unwrap()
                    .Save(PCWSTR(filename.as_ptr()), true)
                    .unwrap();
            }
            for i in [0, 2, 2, 1, 2, 3, 1, bh_core::seasonal::current("auto")] {
                art.resource = dir.join(LINK_ICONS[i]);
                let old = std::fs::read(&file).unwrap();
                let stale = next_generation();
                let current = next_generation();
                migrate(&file, &art, stale);
                assert_eq!(old, std::fs::read(&file).unwrap());
                assert!(matches!(
                    migrate(&file, &art, current),
                    Some(LinkState::Saved | LinkState::Unchanged)
                ));
                assert_eq!(migrate(&file, &art, current), Some(LinkState::Unchanged));
                assert_eq!(saved_icon(&filename, &art.resource), Some(true));
                let link: IShellLinkW =
                    CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER).unwrap();
                link.cast::<IPersistFile>()
                    .unwrap()
                    .Load(PCWSTR(filename.as_ptr()), STGM_READ)
                    .unwrap();
                let mut buf = vec![0u16; 32767];
                let mut index = 1;
                link.GetIconLocation(&mut buf, &mut index).unwrap();
                assert_eq!(index, 0);
                assert_eq!(path_from_buf(&buf).as_ref(), Some(&art.resource));
                assert_eq!(taskbar::link_id(&link.cast().unwrap(), art.id), Some(false));
            }
            // R16 regression: a different AppID made the old code return
            // before Save. Retain that ID and rotate only IconLocation.
            {
                let link: IShellLinkW =
                    CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER).unwrap();
                link.SetPath(PCWSTR(wide(&art.target).as_ptr())).unwrap();
                link.SetIconLocation(PCWSTR(wide(&art.target).as_ptr()), 0)
                    .unwrap();
                assert_eq!(
                    taskbar::link_id(&link.cast().unwrap(), "User.App"),
                    Some(true)
                );
                link.cast::<IPersistFile>()
                    .unwrap()
                    .Save(PCWSTR(filename.as_ptr()), true)
                    .unwrap();
            }
            assert_eq!(
                migrate(&file, &art, next_generation()),
                Some(LinkState::Saved)
            );
            {
                let link: IShellLinkW =
                    CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER).unwrap();
                link.cast::<IPersistFile>()
                    .unwrap()
                    .Load(PCWSTR(filename.as_ptr()), STGM_READ)
                    .unwrap();
                let mut buf = vec![0u16; 32767];
                let mut index = 1;
                link.GetIconLocation(&mut buf, &mut index).unwrap();
                assert_eq!(path_from_buf(&buf).as_ref(), Some(&art.resource));
                assert_eq!(
                    taskbar::link_id(&link.cast().unwrap(), "User.App"),
                    Some(false)
                );
            }
            // An executable in another installation or a user-authored
            // icon must never be edited.
            art.target = dir.join("Other.exe");
            let old = std::fs::read(&file).unwrap();
            assert_eq!(migrate(&file, &art, next_generation()), None);
            assert_eq!(old, std::fs::read(&file).unwrap());
            CoUninitialize();
        }
        std::fs::remove_dir_all(&dir).unwrap();
    }
}

// Retarget only local shortcuts pointing at the installed executable. Keep
// arguments and any user-chosen artwork outside the old installation intact.
pub(super) fn move_links(old: &Path, new: &Path) -> bool {
    fn update(file: &Path, old: &Path, new: &Path) -> windows::core::Result<()> {
        use bh_core::maintenance::relocate::APP;
        if local_link(file) != Some(true) {
            return Ok(());
        }
        let filename = wide(file);
        let mut buf = vec![0u16; 32768];
        // SAFETY: ShellLink is used only in this initialized COM apartment.
        // All strings are live for the call and no target resolution is run.
        unsafe {
            let link: IShellLinkW = CoCreateInstance(&ShellLink, None, CLSCTX_INPROC_SERVER)?;
            let persisted: IPersistFile = link.cast()?;
            persisted.Load(PCWSTR(filename.as_ptr()), STGM_READ)?;
            link.GetPath(&mut buf, null_mut(), SLGP_RAWPATH.0 as u32)?;
            if !path_from_buf(&buf)
                .and_then(|p| expanded_local(&p))
                .is_some_and(|p| same_file_name(&p, &old.join(APP)))
            {
                return Ok(());
            }
            buf.fill(0);
            let mut index = 0;
            link.GetIconLocation(&mut buf, &mut index)?;
            let previous = path_from_buf(&buf).and_then(|p| expanded_local(&p));
            if let Some(path) = previous {
                for name in LINK_ICONS.into_iter().chain([APP, ICON_NAME]) {
                    if same_file_name(&path, &old.join(name)) {
                        link.SetIconLocation(PCWSTR(wide(&new.join(name)).as_ptr()), index)?;
                    }
                }
            }
            buf.fill(0);
            link.GetWorkingDirectory(&mut buf)?;
            if path_from_buf(&buf)
                .and_then(|p| expanded_local(&p))
                .is_some_and(|p| matches_path(&p, old))
            {
                link.SetWorkingDirectory(PCWSTR(wide(new).as_ptr()))?;
            }
            link.SetPath(PCWSTR(wide(&new.join(APP)).as_ptr()))?;
            if local_link(file) != Some(true) {
                return Err(windows::core::Error::from_thread());
            }
            persisted.Save(PCWSTR(filename.as_ptr()), true)?;
        }
        notify(file);
        Ok(())
    }
    // SAFETY: balance our own initialization, including S_FALSE.
    let apartment = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED) };
    if apartment.is_err() && apartment != RPC_E_CHANGED_MODE {
        return false;
    }
    let mut ok = true;
    let mut roots = vec![
        known(&FOLDERID_Desktop),
        known(&FOLDERID_Programs),
        known(&FOLDERID_UserPinned).map(|p| p.join("TaskBar")),
    ];
    if let Some(implicit) = known(&FOLDERID_ImplicitAppShortcuts).filter(|p| resident_link_path(p))
    {
        if let Ok(dirs) = std::fs::read_dir(implicit) {
            for d in dirs.flatten().take(128) {
                if d.file_type().is_ok_and(|t| t.is_dir()) {
                    roots.push(Some(d.path()))
                }
            }
        }
    }
    for folder in roots.into_iter().flatten() {
        if !resident_link_path(&folder) {
            continue;
        }
        if let Ok(entries) = std::fs::read_dir(&folder) {
            for e in entries.flatten().take(1024) {
                let file = e.path();
                if !file
                    .extension()
                    .is_some_and(|s| s.eq_ignore_ascii_case(OsStr::new("lnk")))
                {
                    continue;
                }
                let expected_name = file.file_stem().is_some_and(install_files::launcher_name);
                if expected_name && local_link(&file) != Some(true) {
                    ok = false;
                    continue;
                }
                if update(&file, old, new).is_err() && expected_name {
                    ok = false
                }
            }
        }
    }
    if apartment.is_ok() {
        unsafe { CoUninitialize() }
    }
    ok
}
