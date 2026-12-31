//! Inspect logical file sizes, with explicit exclusions for things such as
//! recovery snapshots, pinned shell icons, personal downloads and user worlds.
//! Never follow reparse points. Reason about full path segments, not prefixes.
use super::changes::{Assets, Branch, Snapshot, Totals, Watch};
use super::{catalog, runtimes, Category, Stats, FAILED, STALE};
use crate::{
    ensure_real, linked,
    profiles::{self, Profile, State},
    Result,
};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    fs, io,
    path::{Path, PathBuf},
};

#[derive(PartialEq, Eq)]
pub(super) struct BuildStamp {
    pub profile: Profile,
    pub deleted: bool,
    pub digest: [u8; 32],
    pub safe: bool,
}

const MAX_ENTRIES: usize = 500_000;

// A bounded probe can reuse a completed small walk. If it exceeds the
// budget, discard every partial result before arming the directory watch.
// Full reviews and deletion always run with no budget.
fn walk_limited(
    dir: &Path,
    depth: u8,
    watching: &mut Option<Watch>,
    remaining: &mut Option<usize>,
    visit: &mut impl FnMut(&Path, &fs::Metadata) -> bool,
) -> Option<u64> {
    if depth > 64 || ensure_real(dir).is_err() {
        return Some(1);
    }
    if watching.as_mut().is_some_and(|w| !w.enter(dir)) {
        *watching = None;
    }
    let Ok(list) = fs::read_dir(dir) else {
        return Some(1);
    };
    let mut items = Vec::new();
    let mut skipped = 0;
    for result in list {
        let Ok(item) = result else {
            skipped += 1;
            continue;
        };
        if items.len() >= MAX_ENTRIES {
            skipped += 1;
            break;
        }
        if let Some(left) = remaining {
            *left = left.checked_sub(1)?;
        }
        items.push(item);
    }
    // Deterministic order is only needed for the review token.
    items.sort_by_cached_key(|e| e.file_name());
    for item in items {
        let path = item.path();
        let Ok(m) = item.metadata() else {
            skipped += 1;
            continue;
        };
        if linked(&m) || !(m.is_file() || m.is_dir()) {
            skipped += 1;
            continue;
        }
        if visit(&path, &m) && m.is_dir() {
            skipped += walk_limited(&path, depth + 1, watching, remaining, visit)?;
        }
    }
    Some(skipped)
}

fn walk_build(
    dir: &Path,
    depth: u8,
    watching: &mut Option<Watch>,
    visit: &mut impl FnMut(&Path, &fs::Metadata) -> bool,
) -> u64 {
    walk_limited(dir, depth, watching, &mut None, visit).expect("unbounded walk")
}

fn dirs(data: &Path, id: &str, deleted: bool) -> [PathBuf; 2] {
    [
        data.join(if deleted {
            "deleted-instances"
        } else {
            "instances"
        })
        .join(id),
        data.join("game-runs").join(id),
    ]
}

fn hex(s: &str, n: usize) -> bool {
    s.len() == n && s.bytes().all(|c| c.is_ascii_hexdigit())
}
fn temp(s: &str, prefix: &str) -> bool {
    s.strip_prefix(prefix)
        .and_then(|s| s.strip_suffix(".part"))
        .is_some_and(|s| {
            (6..=32).contains(&s.len()) && s.bytes().all(|x| x.is_ascii_alphanumeric())
        })
}
#[derive(Clone, Copy)]
enum CacheDir {
    Packs,
    Temp,
    Icons,
    Downloads,
    Http,
    Other,
}
impl CacheDir {
    fn classify(dir: &Path) -> Self {
        if dir == Path::new("pack-cache-v1") {
            Self::Packs
        } else if [
            "game/libraries",
            "game/assets",
            "game/versions",
            "game/runtime",
        ]
        .iter()
        .any(|prefix| dir.starts_with(prefix))
        {
            Self::Temp
        } else if dir == Path::new("cache/icons") {
            Self::Icons
        } else if dir == Path::new("cache/downloads") {
            Self::Downloads
        } else if dir == Path::new("cache/http") {
            Self::Http
        } else {
            Self::Other
        }
    }
    fn accepts(self, name: &str) -> bool {
        match self {
            Self::Packs => hex(name, 128) || temp(name, "pack-"),
            Self::Temp => temp(name, ".tmp"),
            Self::Other => false,
            _ => {
                let (stem, ext) = name.rsplit_once('.').unwrap_or((name, ""));
                (hex(stem, 64) || hex(stem, 128))
                    && match self {
                        Self::Icons => matches!(ext, "png" | "jpg" | "webp" | "gif" | "jpeg"),
                        Self::Downloads => matches!(ext, "zip" | "part" | "jar" | "tmp" | ""),
                        Self::Http => matches!(ext, "json" | "bin" | ""),
                        _ => false,
                    }
            }
        }
    }
}

fn digits(value: &str, count: usize) -> bool {
    value.len() == count && value.bytes().all(|b| b.is_ascii_digit())
}

fn date(s: &str) -> bool {
    let mut parts = s.split('-');
    digits(parts.next().unwrap_or(""), 4)
        && digits(parts.next().unwrap_or(""), 2)
        && digits(parts.next().unwrap_or(""), 2)
        && parts.next().is_none()
}

fn slot(folder: &str) -> bool {
    folder
        .strip_prefix("slot-")
        .and_then(|s| s.parse::<u8>().ok())
        .is_some_and(|n| (1..=127).contains(&n) && folder == format!("slot-{n}"))
}

fn log_file(relative: &Path, runs: bool) -> bool {
    let rel = if runs {
        let mut parts = relative.iter();
        let Some(folder) = parts.next().and_then(|s| s.to_str()) else {
            return false;
        };
        if !slot(folder) {
            return false;
        }
        parts.as_path()
    } else {
        relative
    };
    let Some(name) = rel.file_name().and_then(|s| s.to_str()) else {
        return false;
    };
    let Some(parent) = rel.parent() else {
        return false;
    };
    if parent == Path::new("crash-reports") {
        return name
            .strip_prefix("crash-")
            .and_then(|n| n.strip_suffix(".txt"))
            .and_then(|n| {
                n.strip_suffix("-client")
                    .or_else(|| n.strip_suffix("-server"))
            })
            .and_then(|s| s.split_once('_'))
            .is_some_and(|(d, t)| {
                let mut parts = t.split('.');
                date(d)
                    && (0..3).all(|_| digits(parts.next().unwrap_or(""), 2))
                    && parts.next().is_none()
            });
    }
    if parent == Path::new("logs") {
        return name
            .strip_prefix("blockharbor-")
            .and_then(|v| v.strip_suffix(".log"))
            .is_some_and(|s| hex(s, 32))
            || name.strip_suffix(".log.gz").is_some_and(|s| {
                s.rsplit_once('-').is_some_and(|(d, n)| {
                    date(d) && !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit())
                })
            });
    }
    parent.as_os_str().is_empty()
        && name
            .strip_prefix("hs_err_pid")
            .and_then(|v| v.strip_suffix(".log"))
            .is_some_and(|s| !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit()))
}

fn candidate(path: &Path, m: &fs::Metadata) -> bool {
    m.is_file() && !linked(m) && !m.permissions().readonly() && profiles::one_link(path, m)
}

fn remove(path: &Path, expected: &fs::Metadata, report: &mut Stats) {
    let remove = || -> Option<()> {
        ensure_real(path).ok()?;
        let m = fs::symlink_metadata(path).ok()?;
        if !candidate(path, &m)
            || expected.len() != m.len()
            || expected.modified().ok()? != m.modified().ok()?
        {
            return None;
        }
        #[cfg(unix)]
        if crate::file_identity(path, expected) != crate::file_identity(path, &m) {
            return None;
        }
        fs::remove_file(path).ok()
    };
    if remove().is_some() {
        report.removed = report.removed.saturating_add(expected.len());
        report.removed_files += 1;
    } else {
        report.skipped += 1;
    }
}

fn hash_item(hash: &mut Sha256, relative: &Path, m: &fs::Metadata, safe: &mut bool, path: &Path) {
    #[cfg(not(unix))]
    let _ = (safe, path);
    let name = relative.as_os_str().as_encoded_bytes();
    hash.update(name.len().to_le_bytes());
    hash.update(name);
    hash.update([m.is_file() as u8]);
    if m.is_dir() {
        return;
    }
    #[cfg(unix)]
    if !profiles::one_link(path, m) {
        *safe = false;
    }
    hash.update(m.len().to_le_bytes());
    if let Some(t) = m
        .modified()
        .ok()
        .and_then(|v| v.duration_since(std::time::UNIX_EPOCH).ok())
    {
        hash.update(t.as_nanos().to_le_bytes());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        // Same identity fields as file_identity, fixed-width and no allocation.
        hash.update(m.dev().to_le_bytes());
        hash.update(m.ino().to_le_bytes());
        hash.update(m.ctime().to_le_bytes());
        hash.update(m.ctime_nsec().to_le_bytes());
    }
}

type Branches = HashMap<PathBuf, Branch>;
type Trees = [Option<Snapshot>; 2];

// These four subtrees never contain a log eligible for cleanup. Keep their
// byte totals and review digests separate from the volatile files in logs/.
// Erase always reconstructs the entire digest without using this cache.
fn branch(
    path: &Path,
    totals: Option<&mut Branches>,
    stats: &mut Stats,
    safe: &mut bool,
) -> [u8; 32] {
    if let Some(hit) = totals.as_ref().and_then(|t| t.get(path)) {
        if hit.snapshot.valid(path) && ensure_real(path).is_ok() {
            stats.instances = stats.instances.saturating_add(hit.snapshot.bytes);
            return hit.digest;
        }
    }
    let eligible = totals
        .as_ref()
        .is_some_and(|t| t.len() < 32 || t.contains_key(path));
    let scan = |watching: &mut Option<Watch>, mut budget: Option<usize>| {
        let mut hash = Sha256::new();
        let mut count = 0usize;
        let mut bytes = 0u64;
        let mut clean = true;
        let skipped = walk_limited(path, 1, watching, &mut budget, &mut |entry, m| {
            hash_item(
                &mut hash,
                entry.strip_prefix(path).expect("descendant"),
                m,
                &mut clean,
                entry,
            );
            if m.is_file() {
                bytes = bytes.saturating_add(m.len());
                count += 1;
            }
            true
        })?;
        let digest: [u8; 32] = hash.finalize().into();
        Some((digest, bytes, count, clean && skipped == 0, skipped))
    };
    let taken = std::time::Instant::now();
    let mut watching = None;
    // Most newly created profiles contain just a few files. Reusing this
    // scan avoids a second traversal and a second set of path checks.
    let (digest, bytes, count, clean, skipped) = if eligible {
        scan(&mut None, Some(63)).unwrap_or_else(|| {
            watching = Watch::begin(path);
            scan(&mut watching, None).expect("unbounded branch")
        })
    } else {
        scan(&mut None, None).expect("unbounded branch")
    };
    stats.instances = stats.instances.saturating_add(bytes);
    stats.skipped += skipped;
    *safe &= clean;
    if let Some(cache) = totals {
        cache.remove(path);
        if let Some(watch) = watching.filter(|_| clean && count >= 64) {
            let snapshot = Snapshot {
                watch,
                taken,
                bytes,
            };
            if snapshot.valid(path) {
                cache.insert(path.to_owned(), Branch { snapshot, digest });
            }
        }
    }
    digest
}

pub(super) fn stamp(data: &Path, p: &Profile, deleted: bool, stats: &mut Stats) -> BuildStamp {
    stamp_with(data, p, deleted, stats, None)
}

fn stamp_with(
    data: &Path,
    p: &Profile,
    deleted: bool,
    stats: &mut Stats,
    mut cache: Option<&mut Branches>,
) -> BuildStamp {
    let mut hash = Sha256::new();
    let mut safe = true;
    for (i, dir) in dirs(data, &p.id, deleted).into_iter().enumerate() {
        hash.update([i as u8]);
        match fs::symlink_metadata(&dir) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Ok(m) if m.is_dir() && !linked(&m) => hash.update([1]),
            _ => {
                safe = false;
                stats.skipped += 1;
                continue;
            }
        }
        let skipped = walk_build(&dir, 0, &mut None, &mut |path, m| {
            let relative = path.strip_prefix(&dir).expect("descendant");
            hash_item(&mut hash, relative, m, &mut safe, path);
            if m.is_dir() {
                if i == 0
                    && relative.components().count() == 1
                    && matches!(
                        relative.to_str(),
                        Some("saves" | "mods" | "resourcepacks" | "shaderpacks")
                    )
                {
                    hash.update(branch(path, cache.as_deref_mut(), stats, &mut safe));
                    return false;
                }
                return true;
            }
            stats.instances = stats.instances.saturating_add(m.len());
            if log_file(relative, i == 1) {
                if candidate(path, m) {
                    stats.logs = stats.logs.saturating_add(m.len());
                } else {
                    stats.skipped += 1;
                }
            }
            true
        });
        safe &= skipped == 0;
        stats.skipped += skipped;
    }
    BuildStamp {
        profile: p.clone(),
        deleted,
        digest: hash.finalize().into(),
        safe,
    }
}

pub(super) fn builds(data: &Path, state: &State, stats: &mut Stats) -> Vec<BuildStamp> {
    state
        .profiles
        .iter()
        .map(|p| (p, false))
        .chain(state.deleted.iter().map(|p| (p, true)))
        .map(|(p, d)| stamp(data, p, d, stats))
        .collect()
}

// Scan one directory at a time. Only materialise full paths for subdirectories,
// matched cache files, or roots that must be excluded from the byte total.
struct Shared<'a> {
    data: &'a Path,
    skip: HashSet<PathBuf>,
    stats: &'a mut Stats,
    clean: Option<&'a mut Stats>,
    totals: &'a mut Trees,
    observing: Option<Watch>,
    objects: &'a mut Assets,
    started: std::time::Instant,
    candidates: u64,
}
impl Shared<'_> {
    fn scan(&mut self, dir: &Path, depth: u8) {
        if depth > 64 || ensure_real(dir).is_err() {
            self.stats.skipped += 1;
            return;
        }
        // Only two well-known shared roots may reuse a byte count. In particular
        // cleanup and the reviewed instance manifest never use a saved list.
        if depth == 2 && self.clean.is_none() {
            let relative = dir.strip_prefix(self.data).expect("descendant");
            if relative == Path::new("game/assets") {
                return self.tree(dir, 0);
            }
            if relative == Path::new("game/libraries") {
                return self.tree(dir, 1);
            }
        }
        self.enumerate(dir, depth)
    }

    fn tree(&mut self, dir: &Path, slot: usize) {
        if let Some(saved) = &self.totals[slot] {
            if saved.valid(dir) {
                self.stats.total = self.stats.total.saturating_add(saved.bytes);
                return;
            }
        }
        self.totals[slot] = None;
        let before = (self.stats.total, self.stats.skipped, self.candidates);
        self.started = std::time::Instant::now();
        self.observing = Watch::begin(dir);
        self.enumerate(dir, 2);
        if let Some(watch) = self.observing.take() {
            // Unknown files, errors and cleanup candidates require a fresh visit.
            let bytes = self.stats.total - before.0;
            if self.stats.skipped == before.1 && self.candidates == before.2 && bytes > 0 {
                let snapshot = Snapshot {
                    bytes,
                    watch,
                    taken: self.started,
                };
                if snapshot.valid(dir) {
                    self.totals[slot] = Some(snapshot);
                }
            }
        }
    }

    fn enumerate(&mut self, dir: &Path, depth: u8) {
        if self.observing.as_mut().is_some_and(|w| !w.enter(dir)) {
            self.observing = None;
        }
        // Register the enclosing tree's watch above even when reusing a
        // folder. Only flat object folders qualify: inotify is not recursive.
        // Cleanups never arm a watch and always inspect the current files.
        let mut part = None;
        let mut flat = true;
        let initial = (self.stats.total, self.stats.skipped, self.candidates);
        if depth == 4
            && self.observing.is_some()
            && dir.strip_prefix(self.data).ok().and_then(Path::parent)
                == Some(Path::new("game/assets/objects"))
        {
            if let Some(hit) = self.objects.entries.get(dir) {
                if hit.valid(dir) {
                    self.stats.total = self.stats.total.saturating_add(hit.bytes);
                    // A reused partial total must not extend the trust period.
                    self.started = self.started.min(hit.taken);
                    return;
                }
            }
            part = self.objects.arm(dir);
        }
        let Ok(list) = fs::read_dir(dir) else {
            self.stats.skipped += 1;
            return;
        };
        let kind = CacheDir::classify(dir.strip_prefix(self.data).expect("descendant"));
        for (i, result) in list.enumerate() {
            if i >= MAX_ENTRIES {
                self.stats.skipped += 1;
                break;
            }
            let Ok(item) = result else {
                self.stats.skipped += 1;
                continue;
            };
            if depth == 0
                && self.clean.is_some()
                && !matches!(
                    item.file_name().to_str(),
                    Some("game" | "cache" | "pack-cache-v1" | "modrinth.sqlite3")
                )
            {
                continue;
            }
            if depth == 1 && !self.skip.is_empty() && self.skip.contains(&item.path()) {
                continue;
            }
            let Ok(m) = item.metadata() else {
                self.stats.skipped += 1;
                continue;
            };
            if linked(&m) || !(m.is_file() || m.is_dir()) {
                self.stats.skipped += 1;
                continue;
            }
            if m.is_dir() {
                flat = false;
                self.scan(&item.path(), depth + 1);
                continue;
            }
            self.stats.total = self.stats.total.saturating_add(m.len());
            if depth == 0 && item.file_name() == "modrinth.sqlite3" {
                match catalog::size(self.data) {
                    Some(0) => (),
                    Some(size) if candidate(&item.path(), &m) => {
                        self.stats.cache = self.stats.cache.saturating_add(size);
                        if let Some(r) = self.clean.as_deref_mut() {
                            match catalog::clear(self.data) {
                                Some(n) => r.removed = r.removed.saturating_add(n),
                                None => r.skipped += 1,
                            }
                        }
                    }
                    _ => self.stats.skipped += 1,
                }
            } else if !matches!(kind, CacheDir::Other)
                && item.file_name().to_str().is_some_and(|n| kind.accepts(n))
            {
                self.candidates += 1;
                let path = item.path();
                if !candidate(&path, &m) {
                    self.stats.skipped += 1;
                    continue;
                }
                self.stats.cache = self.stats.cache.saturating_add(m.len());
                if let Some(r) = self.clean.as_deref_mut() {
                    remove(&path, &m, r);
                }
            }
        }
        if let Some(watch) = part {
            let bytes = self.stats.total.saturating_sub(initial.0);
            if flat
                && bytes > 0
                && self.stats.skipped == initial.1
                && self.candidates == initial.2
                && watch.unchanged(dir)
            {
                self.objects.entries.insert(
                    dir.to_owned(),
                    Snapshot {
                        bytes,
                        watch,
                        taken: std::time::Instant::now(),
                    },
                );
            }
        }
    }
}

fn shared(
    data: &Path,
    skip: HashSet<PathBuf>,
    stats: &mut Stats,
    clean: Option<&mut Stats>,
    totals: &mut Trees,
    objects: &mut Assets,
) {
    Shared {
        data,
        skip,
        stats,
        clean,
        totals,
        observing: None,
        objects,
        started: std::time::Instant::now(),
        candidates: 0,
    }
    .scan(data, 0);
}

// During cleanup visit only the known log locations. A complete reviewed
// inventory is built once, *after* cleanup, by the regular stats request.
fn clean_logs(root: &Path, dir: &Path, runs: bool, report: &mut Stats) {
    if !dir.try_exists().unwrap_or(true) {
        return;
    }
    if ensure_real(dir).is_err() {
        report.skipped += 1;
        return;
    }
    let Ok(list) = fs::read_dir(dir) else {
        report.skipped += 1;
        return;
    };
    for (i, entry) in list.enumerate() {
        if i >= MAX_ENTRIES {
            report.skipped += 1;
            break;
        }
        let Ok(item) = entry else {
            report.skipped += 1;
            continue;
        };
        let path = item.path();
        let relative = path.strip_prefix(root).expect("descendant");
        let descend = if runs && dir == root {
            item.file_name().to_str().is_some_and(slot)
        } else {
            relative.components().count() == 1 + usize::from(runs)
                && matches!(item.file_name().to_str(), Some("logs" | "crash-reports"))
        };
        if !descend && !log_file(relative, runs) {
            continue;
        }
        let Ok(m) = item.metadata() else {
            report.skipped += 1;
            continue;
        };
        if descend && m.is_dir() && !linked(&m) {
            clean_logs(root, &path, runs, report);
        } else if !descend && candidate(&path, &m) {
            remove(&path, &m, report);
        } else {
            report.skipped += 1;
        }
    }
}

fn runtime_files(
    data: &Path,
    state: &State,
    stats: &mut Stats,
    mut clean: Option<&mut Stats>,
) -> Option<u64> {
    // No version descriptors or runtimes means no files can be nominated.
    // Only skip the reachability walk on a read with both trees absent.
    // A cleanup, inaccessible directory or link still takes the full path.
    let game = data.join("game");
    if clean.is_none()
        && ensure_real(&game).is_ok()
        && ["versions", "runtime"].into_iter().all(|name| {
            fs::symlink_metadata(game.join(name))
                .is_err_and(|e| e.kind() == io::ErrorKind::NotFound)
        })
    {
        return Some(0);
    }
    let mut size = 0u64;
    for file in runtimes::candidates(data, state)? {
        let path = &file.path;
        if !path.starts_with(data.join("game")) || ensure_real(path).is_err() {
            return None;
        }
        let Ok(m) = fs::symlink_metadata(path) else {
            stats.skipped += 1;
            continue;
        };
        if !file.valid(&m) || !candidate(path, &m) {
            stats.skipped += 1;
            continue;
        }
        size = size.saturating_add(m.len());
        if let Some(report) = clean.as_deref_mut() {
            remove(path, &m, report);
        }
    }
    Some(size)
}

pub(super) fn measure(
    data: &Path,
    state: &State,
    stats: &mut Stats,
    totals: &mut Totals,
) -> Result<Vec<BuildStamp>> {
    ensure_real(data).map_err(|_| FAILED)?;
    stats.deleted_count = state.deleted.len();
    stats.count = stats.deleted_count + state.profiles.len();
    totals.expire();
    let profiles = || {
        state
            .profiles
            .iter()
            .map(|p| (p, false))
            .chain(state.deleted.iter().map(|p| (p, true)))
    };
    let roots = || {
        profiles()
            .flat_map(|(p, deleted)| dirs(data, &p.id, deleted))
            .collect()
    };
    // Disjoint roots have separate counters and watches. Overlap a cold
    // assets/libraries scan with the profile review on at most one extra
    // thread. Always revalidate the watch during the walk, even on a hit.
    let Totals(trees, branches, objects) = totals;
    let cold = stats.count > 0
        && ["game/assets", "game/libraries"]
            .iter()
            .enumerate()
            .any(|(i, folder)| {
                let dir = data.join(folder);
                ensure_real(&dir).is_ok()
                    && dir.is_dir()
                    && !trees[i].as_ref().is_some_and(|v| v.valid(&dir))
            });
    let scan_profiles = |cache: &mut Branches| {
        let mut review = Stats::default();
        let stamps = profiles()
            .map(|(p, deleted)| stamp_with(data, p, deleted, &mut review, Some(cache)))
            .collect::<Vec<_>>();
        (review, stamps)
    };
    let computed = if cold {
        std::thread::scope(|scope| {
            let worker = std::thread::Builder::new()
                .name("bh-storage".into())
                .spawn_scoped(scope, || scan_profiles(branches));
            shared(data, roots(), stats, None, trees, objects);
            worker
                .ok()
                .map(|thread| thread.join().map_err(|_| FAILED))
                .transpose()
        })?
    } else {
        shared(data, roots(), stats, None, trees, objects);
        None
    };
    let (review, stamps) = computed.unwrap_or_else(|| scan_profiles(branches));
    stats.instances = review.instances;
    stats.logs = review.logs;
    stats.skipped += review.skipped;
    stats.total = stats.total.saturating_add(review.instances);
    stats.runtimes = runtime_files(data, state, stats, None);
    #[cfg(windows)]
    if let Some((free, capacity)) = crate::space::volume(data) {
        stats.free = Some(free);
        stats.capacity = Some(capacity);
    }
    Ok(stamps)
}

pub(super) fn clean(
    data: &Path,
    state: &State,
    category: Category,
    report: &mut Stats,
) -> Result<()> {
    ensure_real(data).map_err(|_| FAILED)?;
    let mut scratch = Stats::default();
    match category {
        Category::Cache => shared(
            data,
            HashSet::new(),
            &mut scratch,
            Some(report),
            &mut Trees::default(),
            &mut Assets::default(),
        ),
        Category::Runtimes => {
            runtime_files(data, state, &mut scratch, Some(report)).ok_or(STALE)?;
        }
        Category::Logs => {
            for (p, deleted) in state
                .profiles
                .iter()
                .map(|p| (p, false))
                .chain(state.deleted.iter().map(|p| (p, true)))
            {
                let [main, runs] = dirs(data, &p.id, deleted);
                clean_logs(&main, &main, false, report);
                clean_logs(&runs, &runs, true, report);
            }
        }
    }
    Ok(())
}
