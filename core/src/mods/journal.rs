//! A single writer (Manager) owns each instance. Changes are same-volume
//! moves. Both an interrupted installation and an interrupted Undo have one
//! recovery direction: finish moving the pending batch back to its origins.
use crate::{atomic_write, disk, ensure_real, linked, profiles::one_link, safe_part, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha512};
use std::collections::{BTreeSet, HashMap, HashSet};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Component, Path, PathBuf};

mod sync;
pub(super) use sync::{apply_sync_checked, last_sync, sync_trash, undo_sync};
mod update;
pub(super) use update::{apply_update, last_update, rollback, Update};

const LIMIT: usize = 10;
const MAX_MOVES: usize = 4096;
const MAX_BYTES: u64 = 32 * 1024 * 1024;
const INVALID: &str = "Некорректный журнал модов. Файлы оставлены на месте.";
const UNSAFE: &str = "Для модов допустимы только обычные файлы без ссылок и перенаправлений.";
const CHANGED: &str = "Файлы модов изменились. Проверь папку mods и обнови список.";
const COLLISION: &str = "Одно имя файла мода используется несколько раз.";
const EMPTY: &str = "В этой сборке пока нечего отменять.";

pub(super) enum Action {
    Add {
        src: PathBuf,
        name: String,
        sha512: String,
    },
    Rename {
        from: String,
        to: String,
    },
    Remove {
        name: String,
    },
}

pub(super) fn valid(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    safe_part(name)
        && !lower.starts_with("clock$.")
        && lower
            .strip_suffix(".disabled")
            .unwrap_or(&lower)
            .strip_suffix(".jar")
            .is_some_and(|stem| !stem.trim_matches([' ', '.']).is_empty())
}

#[derive(Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Book {
    history: Vec<Batch>,
    pending: Option<Batch>,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Batch {
    id: String,
    moves: Vec<Move>,
}

// None always denotes the entry's own numbered slot, never a path from
// outside the instance. Ordinary and update operations use leaf names.
// Only synchronisation can reference a validated subfolder inside mods/.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Move {
    from: Option<String>,
    to: Option<String>,
    sha512: String,
}

fn regular(path: &Path) -> Result<bool> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(meta) if meta.is_file() && !linked(&meta) && one_link(path, &meta) => Ok(true),
        Ok(_) => Err(UNSAFE.into()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(disk(e)),
    }
}

fn hash(path: &Path) -> Result<String> {
    if !regular(path)? {
        return Err(CHANGED.into());
    }
    let mut digest = Sha512::new();
    io::copy(&mut File::open(path).map_err(disk)?, &mut digest).map_err(disk)?;
    Ok(hex::encode(digest.finalize()))
}

fn check(path: &Path, expected: &str) -> Result<()> {
    if hash(path)? != expected {
        return Err(CHANGED.into());
    }
    Ok(())
}

fn directory(path: &Path) -> Result<()> {
    ensure_real(path)?;
    fs::create_dir_all(path).map_err(disk)?;
    ensure_real(path)
}

fn ledger(root: &Path) -> PathBuf {
    root.join(".bh/mod-history-v1.json")
}

impl Book {
    fn load(root: &Path) -> Result<Self> {
        let path = ledger(root);
        if !regular(&path)? {
            return Ok(Self::default());
        }
        let mut bytes = Vec::new();
        File::open(path)
            .map_err(disk)?
            .take(MAX_BYTES + 1)
            .read_to_end(&mut bytes)
            .map_err(disk)?;
        if bytes.len() as u64 > MAX_BYTES {
            return Err(INVALID.into());
        }
        let book: Self = serde_json::from_slice(&bytes).map_err(|_| INVALID)?;
        if book.history.len() > LIMIT {
            return Err(INVALID.into());
        }
        let mut seen = HashSet::new();
        for batch in book.history.iter().chain(&book.pending) {
            if !seen.insert(&batch.id) {
                return Err(INVALID.into());
            }
            batch.validate()?;
        }
        Ok(book)
    }

    fn save(&self, root: &Path) -> Result<()> {
        let bytes = serde_json::to_vec(self).map_err(|_| INVALID)?;
        if bytes.len() as u64 > MAX_BYTES {
            return Err("Для журнала слишком много изменений. Раздели их на группы.".into());
        }
        atomic_write(&ledger(root), &bytes)
    }

    fn restore(&mut self, root: &Path) -> Result<()> {
        if let Some(batch) = self.pending.take() {
            batch.restore(root)?;
            self.save(root)?;
            batch.discard(root, true);
        }
        Ok(())
    }
}

impl Batch {
    fn trash(&self, root: &Path) -> PathBuf {
        root.join(".bh/trash").join(&self.id)
    }

    fn paths(&self, root: &Path, i: usize) -> (PathBuf, PathBuf) {
        let path = |name: &Option<String>| match name {
            Some(name) => root.join("mods").join(name),
            None => self.trash(root).join(format!("{i}.bin")),
        };
        (path(&self.moves[i].from), path(&self.moves[i].to))
    }

    fn validate(&self) -> Result<()> {
        if self.id.len() != 32
            || !self
                .id
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            || self.moves.is_empty()
            || self.moves.len() > MAX_MOVES
        {
            return Err(INVALID.into());
        }
        // A removed mod may be replaced by an add of exactly the same name.
        // Sync also supports replacing it from an existing disabled copy.
        // Independent source slots disambiguate crashes in either direction.
        let valid_name = if self.is_sync() { sync::valid } else { valid };
        let mut sources = HashMap::new();
        let mut targets = HashSet::new();
        for step in &self.moves {
            if (step.from.is_none() && step.to.is_none())
                || step.sha512.len() != 128
                || !step.sha512.bytes().all(|b| b.is_ascii_hexdigit())
                || !step.from.iter().chain(&step.to).all(|s| valid_name(s))
            {
                return Err(INVALID.into());
            }
            if let Some(name) = &step.from {
                let key = name.to_lowercase();
                if targets.contains(&key) || sources.insert(key, step).is_some() {
                    return Err(COLLISION.into());
                }
            }
            if let Some(name) = &step.to {
                let key = name.to_lowercase();
                if sources.get(&key).is_some_and(|prev| {
                    prev.to.is_some()
                        || (step.from.is_some() && !self.is_sync())
                        || prev.from != step.to
                }) || !targets.insert(key)
                {
                    return Err(COLLISION.into());
                }
            }
        }
        if self.is_update() {
            self.validate_update()?;
        } else if self.is_sync() {
            self.validate_sync()?;
        }
        Ok(())
    }

    // Before starting Undo check *all* files, including deleted originals
    // kept in the trash. A manual edit must not cause a partial Undo.
    fn preflight(&self, root: &Path, reverse: bool) -> Result<()> {
        // Require an exact directory entry for every live source (including
        // on Windows, where an 8.3 alias could otherwise identify a different
        // leaf), and apply the same case-collision policy on every platform.
        let mut required = HashSet::new();
        let mut destinations = HashSet::new();
        let mut directories = BTreeSet::from([""]);
        for step in &self.moves {
            let (source, target) = if reverse {
                (&step.to, &step.from)
            } else {
                (&step.from, &step.to)
            };
            if let Some(name) = source {
                required.insert(name.as_str());
            }
            if let Some(name) = target {
                destinations.insert(name.to_lowercase());
            }
            for name in source.iter().chain(target) {
                let mut path = name.as_str();
                while let Some((parent, _)) = path.rsplit_once('/') {
                    if !directories.insert(parent) {
                        break;
                    }
                    required.insert(parent);
                    path = parent;
                }
            }
        }
        let mods = root.join("mods");
        // Each referenced parent must be an existing named subfolder. Check
        // it in its own parent first to reject case and short-name aliases.
        for parent in directories {
            if required.contains(parent) {
                return Err(CHANGED.into());
            }
            let dir = mods.join(parent);
            ensure_real(&dir)?;
            for entry in fs::read_dir(&dir).map_err(disk)? {
                let Ok(leaf) = entry.map_err(disk)?.file_name().into_string() else {
                    continue;
                };
                let name = if parent.is_empty() {
                    leaf
                } else {
                    format!("{parent}/{leaf}")
                };
                if !required.remove(name.as_str()) && destinations.contains(&name.to_lowercase()) {
                    return Err(COLLISION.into());
                }
            }
        }
        if !required.is_empty() {
            return Err(CHANGED.into());
        }
        let mut vacated = HashSet::new();
        for j in 0..self.moves.len() {
            let i = if reverse { self.moves.len() - 1 - j } else { j };
            let (mut from, mut to) = self.paths(root, i);
            if reverse {
                std::mem::swap(&mut from, &mut to);
            }
            if reverse {
                check(&from, &self.moves[i].sha512)?;
            }
            // A running process may admit readers but deny renames. Detect
            // existing locks before moving the first member of the batch.
            #[cfg(windows)]
            {
                use std::os::windows::fs::OpenOptionsExt;
                use windows_sys::Win32::Storage::FileSystem::DELETE;
                File::options()
                    .access_mode(DELETE)
                    .open(&from)
                    .map_err(disk)?;
            }
            if !vacated.contains(&to) && regular(&to)? {
                return Err(CHANGED.into());
            }
            vacated.insert(from);
        }
        Ok(())
    }

    fn forward(&self, root: &Path) -> std::result::Result<(), (usize, String)> {
        for (i, step) in self.moves.iter().enumerate() {
            let (from, to) = self.paths(root, i);
            move_checked(&from, &to, &step.sha512).map_err(|e| (i, e))?;
        }
        Ok(())
    }

    fn restore(&self, root: &Path) -> Result<()> {
        self.restore_prefix(root, self.moves.len())
    }

    fn restore_prefix(&self, root: &Path, completed: usize) -> Result<()> {
        for (i, step) in self.moves[..completed].iter().enumerate().rev() {
            let (origin, destination) = self.paths(root, i);
            if regular(&origin)? {
                // Already reversed, or the forward move never took place.
                // A failed destination may itself be locked or occupied.
                check(&origin, &step.sha512)?;
            } else {
                move_checked(&destination, &origin, &step.sha512)?;
            }
        }
        Ok(())
    }

    // Remove only our own, now obsolete, byte-for-byte identical slots.
    // Unknown files or edits inside trash never trigger recursive deletion.
    fn discard(&self, root: &Path, reverted: bool) {
        if self.is_update() {
            self.discard_update_receipt(root);
        }
        for (i, step) in self.moves.iter().enumerate() {
            if (reverted && step.from.is_none()) || (!reverted && step.to.is_none()) {
                let slot = self.trash(root).join(format!("{i}.bin"));
                if check(&slot, &step.sha512).is_ok() {
                    let _ = fs::remove_file(slot);
                }
            }
        }
        let dir = self.trash(root);
        if ensure_real(&dir).is_ok() {
            let _ = fs::remove_dir(dir);
        }
    }
}

fn move_checked(from: &Path, to: &Path, expected: &str) -> Result<()> {
    check(from, expected)?;
    if regular(to)? {
        return Err(CHANGED.into());
    }
    move_new(from, to).map_err(disk)
}

#[cfg(windows)]
pub(crate) fn move_new(from: &Path, to: &Path) -> io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::{MoveFileExW, MOVEFILE_WRITE_THROUGH};
    // Normalize only the existing parent to preserve long Windows paths.
    let wide = |path: &Path| -> io::Result<Vec<u16>> {
        let dir = path.parent().ok_or(io::ErrorKind::InvalidInput)?;
        let name = path.file_name().ok_or(io::ErrorKind::InvalidInput)?;
        let full = dir.canonicalize()?.join(name);
        Ok(full.as_os_str().encode_wide().chain([0]).collect())
    };
    let src = wide(from)?;
    let dst = wide(to)?;
    // SAFETY: both UTF-16 buffers are alive and terminated. Deliberately
    // omit REPLACE_EXISTING and COPY_ALLOWED so moves stay atomic.
    if unsafe { MoveFileExW(src.as_ptr(), dst.as_ptr(), MOVEFILE_WRITE_THROUGH) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(target_os = "linux")]
pub(crate) fn move_new(from: &Path, to: &Path) -> io::Result<()> {
    use std::ffi::{c_char, c_int, c_uint, CString};
    use std::os::unix::ffi::OsStrExt;
    unsafe extern "C" {
        fn renameat2(
            oldfd: c_int,
            old: *const c_char,
            newfd: c_int,
            new: *const c_char,
            flags: c_uint,
        ) -> c_int;
    }
    const AT_FDCWD: c_int = -100;
    const RENAME_NOREPLACE: c_uint = 1;
    let src = CString::new(from.as_os_str().as_bytes())?;
    let dst = CString::new(to.as_os_str().as_bytes())?;
    // SAFETY: both NUL-terminated strings stay live for the full call.
    if unsafe {
        renameat2(
            AT_FDCWD,
            src.as_ptr(),
            AT_FDCWD,
            dst.as_ptr(),
            RENAME_NOREPLACE,
        )
    } != 0
    {
        return Err(io::Error::last_os_error());
    }
    Ok(())
}

#[cfg(not(any(windows, target_os = "linux")))]
pub(crate) fn move_new(_: &Path, _: &Path) -> io::Result<()> {
    Err(io::ErrorKind::Unsupported.into())
}

fn prepare(root: &Path, actions: Vec<Action>) -> Result<Batch> {
    prepare_named(root, actions, uuid::Uuid::new_v4().simple().to_string())
}

fn prepare_named(root: &Path, actions: Vec<Action>, id: String) -> Result<Batch> {
    if actions.is_empty() || actions.len() > MAX_MOVES {
        return Err("Выбери от 1 до 4096 файлов модов.".into());
    }
    let mut batch = Batch { id, moves: vec![] };
    let valid_name = if batch.is_sync() { sync::valid } else { valid };
    let mut staging = Vec::new();
    let digest = |name: &str| {
        if !valid_name(name) {
            return Err(UNSAFE.into());
        }
        hash(&root.join("mods").join(name))
    };
    for action in actions {
        let (sha512, from, to) = match action {
            Action::Add { src, name, sha512 } => {
                let relative = src.strip_prefix(root.join(".bh")).map_err(|_| UNSAFE)?;
                if !relative
                    .components()
                    .all(|c| matches!(c, Component::Normal(n) if n.to_str().is_some_and(safe_part)))
                    || !regular(&src)?
                {
                    return Err(UNSAFE.into());
                }
                staging.push((batch.moves.len(), src));
                (sha512, None, Some(name))
            }
            Action::Rename { from, to } => (digest(&from)?, Some(from), Some(to)),
            Action::Remove { name } => (digest(&name)?, Some(name), None),
        };
        batch.moves.push(Move { from, to, sha512 });
    }
    batch.validate()?;
    directory(&root.join("mods"))?;
    directory(&root.join(".bh/trash"))?;
    let directory = batch.trash(root);
    fs::create_dir(&directory).map_err(disk)?;
    let stage = || -> Result<()> {
        for (i, src) in staging {
            let slot = batch.paths(root, i).0;
            let mut file = tempfile::NamedTempFile::new_in(&directory).map_err(disk)?;
            // Staging may take long enough for an external editor to swap
            // a selected quarantine slot. Recheck before copying it.
            if !regular(&src)? {
                return Err(CHANGED.into());
            }
            let mut source = File::open(src).map_err(disk)?;
            if batch.is_sync() {
                let mut bounded = source.take(super::scan::MAX_BYTES + 1);
                io::copy(&mut bounded, &mut file).map_err(disk)?;
                if bounded.limit() == 0 {
                    return Err(CHANGED.into());
                }
            } else {
                io::copy(&mut source, &mut file).map_err(disk)?;
            }
            file.as_file().sync_all().map_err(disk)?;
            check(file.path(), &batch.moves[i].sha512)?;
            file.persist_noclobber(slot).map_err(|e| disk(e.error))?;
        }
        batch.preflight(root, false)
    };
    if let Err(e) = stage() {
        batch.discard(root, true);
        return Err(e);
    }
    Ok(batch)
}

pub(super) fn recover(root: &Path) -> Result<()> {
    Book::load(root)?.restore(root)
}

pub(super) fn can_undo(root: &Path) -> bool {
    Book::load(root).is_ok_and(|b| {
        b.pending.is_none() && b.history.last().is_some_and(|batch| !batch.is_sync())
    })
}

pub(super) fn undo(root: &Path) -> Result<()> {
    undo_checked(root, Undo::Ordinary)
}

enum Undo<'a> {
    Ordinary,
    Update(&'a str),
    Sync(&'a str),
}

fn undo_checked(root: &Path, request: Undo<'_>) -> Result<()> {
    let mut book = Book::load(root)?;
    if book.pending.is_some() {
        if !matches!(request, Undo::Ordinary) {
            return Err(update::EXPIRED.into());
        }
        return book.restore(root);
    }
    let batch = book.history.pop().ok_or(EMPTY)?;
    match request {
        Undo::Ordinary if !batch.is_update() && !batch.is_sync() => {}
        Undo::Update(token)
            if batch.is_update() && batch.rollback_preview(root)?.token == token => {}
        Undo::Sync(token) if batch.is_sync() && batch.sync_token(root)? == token => {}
        _ => return Err(update::EXPIRED.into()),
    }
    batch.preflight(root, true)?;
    book.pending = Some(batch);
    book.save(root)?;
    book.restore(root)
}

// R42 did not persist a starter receipt. A folder name or an optimizer
// filename is not evidence that the user left the original set untouched.
pub(super) fn sole_install(root: &Path, entries: &[super::Entry]) -> Result<bool> {
    let book = Book::load(root)?;
    let [batch] = book.history.as_slice() else {
        return Ok(false);
    };
    Ok(book.pending.is_none()
        && !batch.is_update()
        && !batch.is_sync()
        && batch.moves.len() == entries.len()
        && entries.iter().all(|entry| {
            batch.moves.iter().any(|m| {
                m.from.is_none()
                    && m.to.as_deref() == Some(entry.file.as_str())
                    && m.sha512 == entry.sha
            })
        }))
}

pub(super) fn apply(root: &Path, actions: Vec<Action>) -> Result<()> {
    commit_batch(root, || prepare(root, actions))
}

fn commit_batch(root: &Path, prepare: impl FnOnce() -> Result<Batch>) -> Result<()> {
    commit_verified(root, prepare, || Ok(()))
}

fn commit_verified(
    root: &Path,
    prepare: impl FnOnce() -> Result<Batch>,
    verify: impl FnOnce() -> Result<()>,
) -> Result<()> {
    let mut book = Book::load(root)?;
    book.restore(root)?;
    book.pending = Some(prepare()?);
    if let Err(e) = book.save(root) {
        if let Some(batch) = &book.pending {
            batch.discard(root, true);
        }
        return Err(e);
    }
    let batch = book.pending.take().ok_or(INVALID)?;
    let result = batch.forward(root).and_then(|()| {
        // Re-open the exact installed JARs and their parked originals while
        // the pending record still protects the entire update. A successful
        // commit must be eligible for a complete reverse move, not just a
        // sequence of successful forward renames.
        if batch.is_update() {
            batch
                .preflight(root, true)
                .map_err(|e| (batch.moves.len(), e))?;
        }
        // Keep the durable pending record through final reconciliation.
        // A failed check is treated like a failed final move.
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(verify))
            .unwrap_or_else(|_| Err("Не удалось проверить результат исправления модов.".into()))
            .map_err(|error| (batch.moves.len(), error))
    });
    if let Err((completed, error)) = result {
        // While this process is alive we know exactly which moves succeeded.
        // A locked or changed source in the untouched suffix must not prevent
        // the earlier moves from being reversed. Leave the persisted pending
        // record in place until the entire rollback has succeeded.
        batch
            .restore_prefix(root, completed)
            .and_then(|()| book.save(root))
            .map_err(|e| format!("Не удалось завершить откат модов. {e}"))?;
        batch.discard(root, true);
        return Err(error);
    }
    book.history.push(batch);
    let expired = (book.history.len() > LIMIT).then(|| book.history.remove(0));
    if let Err(error) = book.save(root) {
        recover(root).map_err(|e| format!("Не удалось завершить откат модов. {e}"))?;
        return Err(error);
    }
    if let Some(expired) = expired {
        expired.discard(root, false);
    }
    Ok(())
}

#[cfg(test)]
mod tests;
