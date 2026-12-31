//! Crash recovery under the development tree lock. All payload moves are
//! same-volume, no-replace renames. A durable intent precedes the first move.
//! Until the intent is renamed to "committed", replay *backwards* from the
//! observed prefix of moves. This also handles a crash during that replay.
use super::{DB, ROOTS};
use crate::{disk, ensure_real, linked, mods::journal::move_new, profiles::one_link, Result};
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, File},
    io::{self, Read},
    path::{Path, PathBuf},
};

const AREA: &str = ".bh-migration";
const NEXT: &str = "BlockHarbor-4"; // profiles::open requires this basename
const OLD: &str = "previous";
const DRAFT: &str = "writing";
const INTENT: &str = "pending";
const DONE: &str = "committed";
const CLEANUP: &str = "discarding";
const SIDECARS: [&str; 3] = [
    "settings.sqlite3-journal",
    "settings.sqlite3-wal",
    "settings.sqlite3-shm",
];
const INVALID: &str = "Не удалось безопасно завершить перенос данных. Сохрани папку .bh-migration и проверь доступ к файлам.";
const BUSY: &str =
    "База данных занята. Закрой другие программы, использующие её, и повтори операцию.";

// A path alone is insufficient to identify a moved tree after a crash.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
struct Id(u64, u64);

// Retain the length and timestamp for SQLite too. Reusing the same inode
// or modifying an installed DB after a crash must not discard that edit.
#[derive(Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
struct Entry {
    id: Id,
    file: Option<(u64, std::time::SystemTime)>,
}

fn entry(path: &Path, name: &str) -> Result<Option<Entry>> {
    let Some(m) = info(path, name != DB)? else {
        return Ok(None);
    };
    Ok(Some(Entry {
        id: identity(path, &m)?,
        file: if m.is_file() {
            Some((m.len(), m.modified().map_err(disk)?))
        } else {
            None
        },
    }))
}

#[cfg(unix)]
fn identity(_: &Path, meta: &fs::Metadata) -> Result<Id> {
    use std::os::unix::fs::MetadataExt;
    Ok(Id(meta.dev(), meta.ino()))
}

#[cfg(windows)]
fn identity(path: &Path, _: &fs::Metadata) -> Result<Id> {
    use std::os::windows::{fs::OpenOptionsExt, io::AsRawHandle};
    use windows_sys::Win32::Storage::FileSystem::{
        GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION, FILE_ATTRIBUTE_REPARSE_POINT,
        FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_ATTRIBUTES,
    };
    let f = File::options()
        .access_mode(FILE_READ_ATTRIBUTES)
        .custom_flags(FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)
        .map_err(disk)?;
    let mut info = BY_HANDLE_FILE_INFORMATION::default();
    // SAFETY: the handle and writable output live throughout the call.
    if unsafe { GetFileInformationByHandle(f.as_raw_handle(), &mut info) } == 0 {
        return Err(disk(io::Error::last_os_error()));
    }
    if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
        return Err(INVALID.into());
    }
    Ok(Id(
        u64::from(info.dwVolumeSerialNumber),
        u64::from(info.nFileIndexHigh) << 32 | u64::from(info.nFileIndexLow),
    ))
}

#[cfg(not(any(windows, unix)))]
fn identity(_: &Path, _: &fs::Metadata) -> Result<Id> {
    Err(INVALID.into())
}

fn info(path: &Path, dir: bool) -> Result<Option<fs::Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(m)
            if !linked(&m)
                && if dir {
                    m.is_dir()
                } else {
                    m.is_file() && one_link(path, &m)
                } =>
        {
            Ok(Some(m))
        }
        Ok(_) => Err(INVALID.into()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(disk(e)),
    }
}

fn directory(path: &Path) -> Result<Id> {
    identity(path, &info(path, true)?.ok_or(INVALID)?)
}

fn sync(dir: &Path) -> Result<()> {
    #[cfg(unix)]
    File::open(dir).and_then(|f| f.sync_all()).map_err(disk)?;
    // move_new already uses MoveFileExW with MOVEFILE_WRITE_THROUGH.
    #[cfg(not(unix))]
    let _ = dir;
    Ok(())
}

fn guard(area: &Path) -> Result<String> {
    let Id(volume, number) = directory(area)?;
    Ok(format!("blockharbor-v1-{volume:x}-{number:x}"))
}

fn names(dir: &Path) -> Result<Vec<String>> {
    fs::read_dir(dir)
        .map_err(disk)?
        .map(|item| {
            item.map_err(disk)?
                .file_name()
                .into_string()
                .map_err(|_| INVALID.to_owned())
        })
        .collect()
}

// Require our marker and reject foreign material even on cancellation.
// DRAFT may be truncated: the first live rename requires an intact INTENT.
fn check_area(area: &Path) -> Result<Option<&'static str>> {
    let owner = guard(area)?;
    directory(&area.join(&owner))?;
    let mut state = None;
    for name in names(area)? {
        match name.as_str() {
            NEXT | OLD => {
                directory(&area.join(name))?;
            }
            n if n == owner => {}
            n => {
                let key = [DRAFT, INTENT, DONE, CLEANUP]
                    .into_iter()
                    .find(|&v| v == n)
                    .ok_or(INVALID)?;
                if state.replace(key).is_some() || info(&area.join(key), false)?.is_none() {
                    return Err(INVALID.into());
                }
            }
        }
    }
    Ok(state)
}

fn payload(dir: &Path, allow_sidecars: bool) -> Result<Vec<String>> {
    let items = names(dir)?;
    if items.iter().any(|name| {
        !(ROOTS.contains(&name.as_str()) || allow_sidecars && SIDECARS.contains(&name.as_str()))
    }) {
        return Err(INVALID.into());
    }
    Ok(items)
}

fn quiescent(data: &Path) -> Result<()> {
    for name in SIDECARS {
        if info(&data.join(name), false)?.is_some() {
            return Err(BUSY.into());
        }
    }
    Ok(())
}

pub(super) fn stage(data: &Path) -> Result<PathBuf> {
    recover(data)?;
    let area = data.join(AREA);
    if info(&area, true)?.is_none() {
        fs::create_dir(&area).map_err(disk)?;
    }
    fs::create_dir(area.join(guard(&area)?)).map_err(disk)?;
    sync(&area)?;
    let next = area.join(NEXT);
    fs::create_dir(&next).map_err(disk)?;
    fs::create_dir(area.join(OLD)).map_err(disk)?;
    sync(&area)?;
    sync(data)?;
    Ok(next)
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Intent {
    area: Id,
    directories: [Id; 3],
    // Names checked against the compiled allowlist. No stored path is used
    // for a move, even if a different launcher version wrote the journal.
    roots: Vec<String>,
    before: Vec<Option<Entry>>,
    after: Vec<Option<Entry>>,
}

struct Move {
    root: usize,
    from: usize,
    to: usize,
    id: Entry,
}

fn paths(data: &Path) -> [PathBuf; 3] {
    [
        data.to_owned(),
        data.join(AREA).join(NEXT),
        data.join(AREA).join(OLD),
    ]
}

fn directories(data: &Path) -> Result<[Id; 3]> {
    let [live, next, old] = paths(data);
    Ok([directory(&live)?, directory(&next)?, directory(&old)?])
}

fn contents(dir: &Path) -> Result<Vec<Option<Entry>>> {
    ROOTS
        .iter()
        .map(|&name| entry(&dir.join(name), name))
        .collect()
}

impl Intent {
    fn prepare(data: &Path) -> Result<Self> {
        ensure_real(data)?;
        let area = data.join(AREA);
        if check_area(&area)?.is_some() {
            return Err(INVALID.into());
        }
        let dirs = directories(data)?;
        let [_, next, old] = paths(data);
        quiescent(data)?;
        payload(&next, false)?;
        if !names(&old)?.is_empty() {
            return Err(INVALID.into());
        }
        let plan = Self {
            area: directory(&area)?,
            directories: dirs,
            roots: ROOTS.iter().map(|&name| name.to_owned()).collect(),
            before: contents(data)?,
            after: contents(&next)?,
        };
        plan.validate(data)?;
        // Flush the staged SQLite DB as well as the copied files.
        File::options()
            .write(true)
            .open(next.join(DB))
            .and_then(|f| f.sync_all())
            .map_err(disk)?;
        sync(&next)?;
        let draft = area.join(DRAFT);
        let mut f = File::create_new(&draft).map_err(disk)?;
        serde_json::to_writer(&mut f, &plan).map_err(|_| INVALID)?;
        f.sync_all().map_err(disk)?;
        drop(f);
        move_new(&draft, &area.join(INTENT)).map_err(disk)?;
        sync(&area)?;
        Ok(plan)
    }

    fn validate(&self, data: &Path) -> Result<()> {
        let db = ROOTS.iter().position(|&s| s == DB).ok_or(INVALID)?;
        let mut seen = Vec::new();
        if self.area != directory(&data.join(AREA))?
            || self.directories != directories(data)?
            || self.roots != ROOTS
            || self.before.len() != ROOTS.len()
            || self.after.len() != ROOTS.len()
            || self.before[db].is_none()
            || self.after[db].is_none()
        {
            return Err(INVALID.into());
        }
        for item in self.before.iter().chain(&self.after).flatten() {
            if seen.contains(&item.id) {
                return Err(INVALID.into());
            }
            seen.push(item.id);
        }
        Ok(())
    }

    fn load(data: &Path, state: &str) -> Result<Self> {
        let (file, meta) = crate::archives::open_local(&data.join(AREA).join(state), INVALID)?;
        if meta.len() > 16384 {
            return Err(INVALID.into());
        }
        let plan: Self = serde_json::from_reader(file.take(16385)).map_err(|_| INVALID)?;
        plan.validate(data)?;
        Ok(plan)
    }

    fn steps(&self) -> Vec<Move> {
        let mut steps = Vec::new();
        for root in 0..ROOTS.len() {
            if let Some(id) = self.before[root] {
                steps.push(Move {
                    root,
                    from: 0,
                    to: 2,
                    id,
                });
            }
            if let Some(id) = self.after[root] {
                steps.push(Move {
                    root,
                    from: 1,
                    to: 0,
                    id,
                });
            }
        }
        steps
    }

    // Only the exact state at a step boundary is safe to reverse.
    fn prefix(&self, data: &Path, steps: &[Move]) -> Result<usize> {
        self.validate(data)?;
        let [live, next, old] = paths(data);
        quiescent(&live)?;
        payload(&next, false)?;
        payload(&old, false)?;
        let actual = [contents(&live)?, contents(&next)?, contents(&old)?];
        let mut expected = [
            self.before.clone(),
            self.after.clone(),
            vec![None; ROOTS.len()],
        ];
        if actual == expected {
            return Ok(0);
        }
        for (i, step) in steps.iter().enumerate() {
            expected[step.from][step.root] = None;
            expected[step.to][step.root] = Some(step.id);
            if actual == expected {
                return Ok(i + 1);
            }
        }
        Err(INVALID.into())
    }

    fn publish(&self, data: &Path) -> Result<()> {
        let steps = self.steps();
        for step in &steps {
            step.run(data, false)?;
        }
        if self.prefix(data, &steps)? != steps.len() {
            return Err(INVALID.into());
        }
        let area = data.join(AREA);
        // Commit point. Failure to clean up afterwards cannot undo success.
        move_new(&area.join(INTENT), &area.join(DONE)).map_err(disk)
    }
}

impl Move {
    fn run(&self, data: &Path, reverse: bool) -> Result<()> {
        let dirs = paths(data);
        let (from, to) = if reverse {
            (self.to, self.from)
        } else {
            (self.from, self.to)
        };
        let name = ROOTS[self.root];
        let src = dirs[from].join(name);
        let dst = dirs[to].join(name);
        ensure_real(&dirs[from])?;
        ensure_real(&dirs[to])?;
        if entry(&src, name)? != Some(self.id) || info(&dst, name != DB)?.is_some() {
            return Err(INVALID.into());
        }
        move_new(&src, &dst).map_err(disk)?;
        sync(&dirs[to])?;
        sync(&dirs[from])
    }
}

#[cfg(windows)]
fn clear_readonly(path: &Path) -> Result<()> {
    use std::os::windows::fs::OpenOptionsExt;
    use windows_sys::Win32::Storage::FileSystem::{
        FILE_FLAG_OPEN_REPARSE_POINT, FILE_READ_ATTRIBUTES, FILE_SHARE_READ, FILE_WRITE_ATTRIBUTES,
    };
    let file = File::options()
        .access_mode(FILE_READ_ATTRIBUTES | FILE_WRITE_ATTRIBUTES)
        .share_mode(FILE_SHARE_READ)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT)
        .open(path)
        .map_err(disk)?;
    let m = file.metadata().map_err(disk)?;
    if linked(&m) || !m.is_file() || !one_link(path, &m) {
        return Err(INVALID.into());
    }
    let mut permissions = m.permissions();
    #[allow(clippy::permissions_set_readonly_false)] // Windows-only file attribute
    permissions.set_readonly(false);
    file.set_permissions(permissions).map_err(disk)
}

// Delete only descendants of our disposable staging area. Do not recurse
// through links/reparse points, or clear read-only flags on hardlinks.
fn discard(path: &Path, depth: usize) -> Result<()> {
    let m = fs::symlink_metadata(path).map_err(disk)?;
    if linked(&m) || depth > 128 {
        return Err(INVALID.into());
    }
    if m.is_dir() {
        for entry in fs::read_dir(path).map_err(disk)? {
            discard(&entry.map_err(disk)?.path(), depth + 1)?;
        }
        fs::remove_dir(path).map_err(disk)
    } else if m.is_file() && one_link(path, &m) {
        #[cfg(windows)]
        if m.permissions().readonly() {
            // An archived mod may have had a read-only attribute on Windows.
            // The held file is private, unlinked from every other location.
            clear_readonly(path)?;
        }
        fs::remove_file(path).map_err(disk)
    } else {
        Err(INVALID.into())
    }
}

pub(super) fn recover(data: &Path) -> Result<()> {
    ensure_real(data)?;
    let area = data.join(AREA);
    if info(&area, true)?.is_none() || names(&area)?.is_empty() {
        return Ok(());
    }
    let mut state = check_area(&area)?;
    let [_, next, old] = paths(data);
    if matches!(state, Some(DONE | CLEANUP)) {
        let plan = Intent::load(data, state.ok_or(INVALID)?)?;
        if state == Some(DONE) {
            // Certify a complete publish before permitting the first deletion.
            // Later launches may see a partial cleanup after a crash.
            let steps = plan.steps();
            if plan.prefix(data, &steps)? != steps.len() {
                return Err(INVALID.into());
            }
            move_new(&area.join(DONE), &area.join(CLEANUP)).map_err(disk)?;
            state = Some(CLEANUP);
        }
        sync(&area)?;
        if !names(&next)?.is_empty() {
            return Err(INVALID.into());
        }
        // A crash during cleanup may have removed some or all old roots.
        for item in payload(&old, false)? {
            let at = ROOTS.iter().position(|&s| s == item).ok_or(INVALID)?;
            let path = old.join(&item);
            if plan.before[at].is_none() || plan.before[at] != entry(&path, &item)? {
                return Err(INVALID.into());
            }
            discard(&path, 0)?;
        }
        sync(&old)?;
    } else if state == Some(INTENT) {
        let plan = Intent::load(data, INTENT)?;
        let steps = plan.steps();
        let prefix = plan.prefix(data, &steps)?;
        for step in steps[..prefix].iter().rev() {
            step.run(data, true)?;
        }
        if plan.prefix(data, &steps)? != 0 {
            return Err(INVALID.into());
        }
    }
    if let Some(state) = state {
        fs::remove_file(area.join(state)).map_err(disk)?;
        sync(&area)?;
    }
    if info(&old, true)?.is_some() {
        fs::remove_dir(old).map_err(disk)?; // refuses a nonempty hold without an intent
    }
    if info(&next, true)?.is_some() {
        for item in payload(&next, true)? {
            discard(&next.join(item), 0)?;
        }
        fs::remove_dir(next).map_err(disk)?;
    }
    sync(&area)?;
    fs::remove_dir(area.join(guard(&area)?)).map_err(disk)?;
    fs::remove_dir(area).map_err(disk)?;
    sync(data)
}

pub(super) fn commit(data: &Path) -> Result<()> {
    match Intent::prepare(data).and_then(|plan| plan.publish(data)) {
        Err(error) => {
            recover(data)?;
            Err(error)
        }
        Ok(()) => {
            // Locked residual files are retried by recover() on next startup.
            let _ = recover(data);
            Ok(())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::{tempdir, TempDir};

    fn tree(path: &Path, name: &str, data: &str) {
        fs::create_dir(path.join(name)).unwrap();
        fs::write(path.join(name).join("test"), data).unwrap();
    }

    fn fixture() -> TempDir {
        let temp = tempdir().unwrap();
        let data = temp.path();
        fs::write(data.join(DB), "old-db").unwrap();
        tree(data, "instances", "old");
        tree(data, "deleted-instances", "trash");
        tree(data, "game", "cached");
        let next = stage(data).unwrap();
        assert_eq!(names(&next).unwrap().len(), 0);
        fs::write(next.join(DB), "new-db").unwrap();
        tree(&next, "instances", "new");
        tree(&next, "skins", "skin");
        temp
    }

    fn assert_state(data: &Path, committed: bool) {
        let read = |file: &str| fs::read_to_string(data.join(file)).unwrap();
        assert_eq!(read(DB), if committed { "new-db" } else { "old-db" });
        assert_eq!(
            read("instances/test"),
            if committed { "new" } else { "old" }
        );
        if committed {
            assert_eq!(read("skins/test"), "skin");
            assert!(!data.join("deleted-instances").exists());
        } else {
            assert_eq!(read("deleted-instances/test"), "trash");
            assert!(!data.join("skins").exists());
        }
        assert_eq!(read("game/test"), "cached");
        assert!(!data.join(AREA).exists());
    }

    #[test]
    fn replay_every_move_and_each_interruption_during_reverse_replay() {
        for forward in 0..=6 {
            for backward in 0..=forward {
                let temp = fixture();
                let data = temp.path();
                let steps = Intent::prepare(data).unwrap().steps();
                assert_eq!(steps.len(), 6);
                for step in &steps[..forward] {
                    step.run(data, false).unwrap();
                }
                for step in steps[..forward].iter().rev().take(backward) {
                    step.run(data, true).unwrap();
                }
                recover(data).unwrap();
                recover(data).unwrap();
                assert_state(data, false);
            }
        }
    }

    #[test]
    fn committed_state_survives_partial_cleanup_and_restart() {
        for case in ["durable", "partial", "normal"] {
            let temp = fixture();
            let data = temp.path();
            if case != "normal" {
                let plan = Intent::prepare(data).unwrap();
                plan.publish(data).unwrap();
                if case == "partial" {
                    let area = data.join(AREA);
                    fs::rename(area.join(DONE), area.join(CLEANUP)).unwrap();
                    fs::remove_file(area.join(OLD).join(DB)).unwrap();
                }
            } else {
                commit(data).unwrap();
            }
            recover(data).unwrap();
            assert_state(data, true);
        }
    }

    #[test]
    fn cancel_draft_and_reject_open_database_or_missing_staged_database() {
        for case in ["draft", "busy", "missing"] {
            let temp = fixture();
            let data = temp.path();
            match case {
                "draft" => {
                    fs::write(data.join(AREA).join(DRAFT), b"{").unwrap();
                    fs::write(data.join(AREA).join(NEXT).join(SIDECARS[0]), b"").unwrap();
                }
                "busy" => {
                    fs::write(data.join(SIDECARS[1]), b"live").unwrap();
                    assert!(commit(data).is_err());
                    assert!(data.join(SIDECARS[1]).exists());
                }
                _ => {
                    fs::remove_file(data.join(AREA).join(NEXT).join(DB)).unwrap();
                    assert!(commit(data).is_err());
                }
            }
            recover(data).unwrap();
            assert_state(data, false);
        }
    }

    #[test]
    fn preserve_foreign_files_and_refuse_redirected_or_forged_journal() {
        let temp = tempdir().unwrap();
        let data = temp.path();
        let area = data.join(AREA);
        fs::create_dir(&area).unwrap();
        tree(&area, NEXT, "foreign");
        assert!(stage(data).is_err());
        assert_eq!(fs::read(area.join(NEXT).join("test")).unwrap(), b"foreign");

        let temp = fixture();
        let data = temp.path();
        let plan = Intent::prepare(data).unwrap();
        let path = data.join(AREA).join(INTENT);
        let mut bad = serde_json::to_value(&plan).unwrap();
        bad["roots"][0] = serde_json::json!("../unrelated");
        fs::write(&path, bad.to_string()).unwrap();
        assert!(recover(data).is_err());
        assert_eq!(fs::read(data.join(DB)).unwrap(), b"old-db");
        fs::write(&path, serde_json::to_vec(&plan).unwrap()).unwrap();
        fs::hard_link(&path, data.join("other")).unwrap();
        assert!(recover(data).is_err());
        fs::remove_file(data.join("other")).unwrap();
        recover(data).unwrap();
        assert_state(data, false);
    }

    #[test]
    fn interrupted_publication_preserves_unexpected_replacement_until_user_resolves_it() {
        let temp = fixture();
        let data = temp.path();
        let plan = Intent::prepare(data).unwrap();
        for step in plan.steps() {
            step.run(data, false).unwrap();
        }
        fs::rename(data.join(DB), data.join("saved")).unwrap();
        fs::write(data.join(DB), "unrelated").unwrap();
        assert!(recover(data).is_err());
        assert_eq!(fs::read(data.join(DB)).unwrap(), b"unrelated");
        assert_eq!(
            fs::read(data.join(AREA).join(OLD).join(DB)).unwrap(),
            b"old-db"
        );
        fs::remove_file(data.join(DB)).unwrap();
        fs::rename(data.join("saved"), data.join(DB)).unwrap();
        recover(data).unwrap();
        assert_state(data, false);
    }

    #[test]
    fn stop_before_cleanup_when_a_moved_database_was_edited_in_place() {
        let temp = fixture();
        let data = temp.path();
        let plan = Intent::prepare(data).unwrap();
        plan.publish(data).unwrap();
        let prev = data.join(AREA).join(OLD).join(DB);
        fs::write(&prev, "after crash").unwrap();
        assert!(recover(data).is_err());
        assert_eq!(fs::read(prev).unwrap(), b"after crash");
        assert_eq!(fs::read(data.join(DB)).unwrap(), b"new-db");
    }

    #[cfg(windows)]
    #[test]
    fn read_only_mod_in_previous_state_can_be_discarded() {
        let temp = fixture();
        let data = temp.path();
        let path = data.join("instances/test");
        let mut permissions = fs::metadata(&path).unwrap().permissions();
        permissions.set_readonly(true);
        fs::set_permissions(path, permissions).unwrap();
        commit(data).unwrap();
        assert_state(data, true);
    }

    #[cfg(unix)]
    #[test]
    fn never_follow_link_at_area_or_nested_in_discarded_stage() {
        use std::os::unix::fs::symlink;
        let temp = fixture();
        let data = temp.path();
        let target = data.join("game");
        let link = data.join(AREA).join(NEXT).join("instances/link");
        symlink(&target, &link).unwrap();
        assert!(recover(data).is_err());
        fs::remove_file(link).unwrap();
        recover(data).unwrap();
        assert_state(data, false);
        symlink(&target, data.join(AREA)).unwrap();
        assert!(stage(data).is_err());
        assert_eq!(fs::read(target.join("test")).unwrap(), b"cached");
    }
}
