//! Permanent deletion is only reachable through a short-lived preview of
//! one trashed profile. A failed operation is never replayed on startup.
use super::*;
use rusqlite::{Connection, TransactionBehavior};
use sha2::{Digest, Sha256};

const DB: &str = "Не удалось обновить корзину. Проверь доступ к базе сборок.";
const PARTIAL:&str="Удаление не завершено. Закрой программы, использующие файлы сборки, и повтори удаление из корзины.";
const CONFLICT: &str = "Идентификатор сборки отсутствует в корзине или используется другой папкой.";

#[derive(Default, PartialEq)]
pub(in crate::manager) struct Summary {
    pub files: u64,
    pub bytes: u64,
    pub backups: u64,
    pub retry: bool,
    fingerprint: [u8; 32],
}

#[derive(Default)]
struct Set {
    summary: Summary,
    entries: Vec<(PathBuf, Option<[u8; 32]>)>,
    hash: Sha256,
}

fn stamp(path: &Path, info: &fs::Metadata) -> [u8; 32] {
    let mut sha = Sha256::new();
    sha.update(info.len().to_le_bytes());
    if let Some(modified) = info
        .modified()
        .ok()
        .and_then(|v| v.duration_since(std::time::UNIX_EPOCH).ok())
    {
        sha.update(modified.as_nanos().to_le_bytes());
    }
    sha.update(crate::file_identity(path, info).unwrap_or_default());
    sha.finalize().into()
}
impl Set {
    fn push(&mut self, path: &Path, info: Option<fs::Metadata>) -> Result<()> {
        if self.entries.len() >= 500_000 {
            return Err("Слишком много объектов. Проверь содержимое папки сборки.".into());
        }
        let mut marker = None;
        if let Some(m) = info {
            self.summary.files += 1;
            self.summary.bytes = self.summary.bytes.checked_add(m.len()).ok_or(INVALID)?;
            marker = Some(stamp(path, &m));
        }
        let name = path.as_os_str().as_encoded_bytes();
        self.hash.update(name.len().to_le_bytes());
        self.hash.update(name);
        self.hash.update([marker.is_some() as u8]);
        if let Some(sum) = marker {
            self.hash.update(sum);
        }
        self.entries.push((path.to_owned(), marker));
        Ok(())
    }
    fn scan(&mut self, path: &Path, depth: u8, runs: bool) -> Result<()> {
        if depth > 64 {
            return Err(INVALID.into());
        }
        if !directory(path)? {
            return Ok(());
        }
        let mut entries = fs::read_dir(path)
            .map_err(disk)?
            .take(500_001)
            .collect::<std::io::Result<Vec<_>>>()
            .map_err(disk)?;
        if entries.len() > 500_000 {
            return Err(INVALID.into());
        }
        entries.sort_by_key(|e| e.file_name());
        for entry in entries {
            let item = entry.path();
            let m = fs::symlink_metadata(&item).map_err(disk)?;
            if linked(&m) {
                return Err(INVALID.into());
            }
            if runs {
                let name = entry.file_name();
                let n = name
                    .to_str()
                    .and_then(|s| s.strip_prefix("slot-"))
                    .and_then(|s| s.parse::<u8>().ok())
                    .ok_or(INVALID)?;
                if !m.is_dir()
                    || !(1..=127).contains(&n)
                    || name.to_str() != Some(&format!("slot-{n}"))
                {
                    return Err(INVALID.into());
                }
            }
            if m.is_dir() {
                self.scan(&item, depth + 1, false)?;
            } else {
                self.push(&item, Some(leaf(&item)?))?;
            }
        }
        self.push(path, None)
    }
}

fn table(db: &Connection, name: &str) -> Result<bool> {
    db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name=?1)",
        [name],
        |r| r.get(0),
    )
    .map_err(|_| DB.into())
}

fn collect(data: &Path, id: &str, backups: bool) -> Result<(profiles::Profile, Set)> {
    let state = profiles::state(data)?;
    let p = state
        .deleted
        .into_iter()
        .find(|p| p.id == id)
        .ok_or(CONFLICT)?;
    let other = data.join("instances").join(id);
    if state.profiles.iter().any(|a| a.id == id) || directory(&other)? {
        return Err(CONFLICT.into());
    }
    let db = profiles::open(data)?;
    let mut set = Set::default();
    set.summary.retry = db
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM build_purges WHERE id=?1)",
            [id],
            |r| r.get(0),
        )
        .map_err(|_| DB)?;
    set.scan(&data.join("deleted-instances").join(id), 0, false)?;
    set.scan(&data.join("game-runs").join(id), 0, true)?;
    // Recovery archives outside the instance are always kept by default.
    // Even with explicit opt-in only files indexed by this writer qualify.
    if table(&db, "bh4_world_backups")? {
        let path = data.join("recovery").join(id);
        if directory(&path)? {
            let mut query = db
                .prepare("SELECT id FROM bh4_world_backups WHERE pid=?1 ORDER BY id")
                .map_err(|_| DB)?;
            let records = query
                .query_map([id], |r| r.get::<_, String>(0))
                .map_err(|_| DB)?;
            for row in records {
                let snapshot = row.map_err(|_| DB)?;
                if snapshot.len() != 32 || !snapshot.bytes().all(|b| b.is_ascii_hexdigit()) {
                    return Err(INVALID.into());
                }
                let file = path.join(format!("{snapshot}.zip"));
                ensure_real(&file)?;
                if !file.try_exists().map_err(disk)? {
                    continue;
                }
                let meta = leaf(&file)?;
                set.summary.backups += 1;
                if backups {
                    set.push(&file, Some(meta))?;
                }
            }
        }
    }
    set.summary.fingerprint = set.hash.finalize_reset().into();
    Ok((p, set))
}

pub(in crate::manager) fn plan(
    data: &Path,
    id: &str,
    backups: bool,
) -> Result<(profiles::Profile, Summary)> {
    let (p, set) = collect(data, id, backups)?;
    Ok((p, set.summary))
}

pub(in crate::manager) fn confirm(
    data: &Path,
    id: &str,
    name: &str,
    backups: bool,
    expected: &Summary,
) -> Result<()> {
    let (p, set) = collect(data, id, backups)?;
    if p.name != name || set.summary != *expected {
        return Err(CHANGED.into());
    }
    let mut db = profiles::open(data)?;
    // Block restoration of a partially removed build, including after a crash.
    db.execute(
        "INSERT OR IGNORE INTO build_purges(id,completed) VALUES(?1,0)",
        [id],
    )
    .map_err(|_| DB)?;
    for (path, identity) in set.entries {
        if let Some(identity) = identity {
            if stamp(&path, &leaf(&path)?) != identity {
                return Err(PARTIAL.into());
            }
            fs::remove_file(path).map_err(|_| PARTIAL)?;
        } else {
            if !directory(&path)? {
                return Err(PARTIAL.into());
            }
            fs::remove_dir(path).map_err(|_| PARTIAL)?;
        }
    }
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(|_| DB)?;
    for (t, col) in [
        ("build_details", "profile"),
        ("build_errors", "pid"),
        ("bh5_mod_index", "profile"),
        ("bh8_visual_index", "profile"),
        ("bh11_sync_index", "profile"),
    ] {
        if table(&tx, t)? {
            tx.execute(&format!("DELETE FROM {t} WHERE {col}=?1"), [id])
                .map_err(|_| DB)?;
        }
    }
    if backups && table(&tx, "bh4_world_backups")? {
        if table(&tx, "care_snapshots")? {
            tx.execute("DELETE FROM care_snapshots WHERE pid=?1 AND id IN (SELECT id FROM bh4_world_backups WHERE pid=?1)",[id]).map_err(|_|DB)?;
        }
        tx.execute("DELETE FROM bh4_world_backups WHERE pid=?1", [id])
            .map_err(|_| DB)?;
    }
    for key in [
        "bh4:starter:",
        "bh4:loaderVersion:",
        "bh4:launch-index:1:",
        "bh4:legacyMemory:",
        "bh4:worlds:manual_settings_v2:",
        "bh4:worlds:settings:",
        "bh4:worlds:notice:",
    ] {
        tx.execute("DELETE FROM settings WHERE key=?1", [format!("{key}{id}")])
            .map_err(|_| DB)?;
    }
    if tx
        .execute(
            "DELETE FROM deleted_profiles WHERE id=?1 AND name=?2",
            [id, name],
        )
        .map_err(|_| DB)?
        != 1
    {
        return Err(CONFLICT.into());
    }
    tx.execute("UPDATE build_purges SET completed=1 WHERE id=?1", [id])
        .map_err(|_| DB)?;
    tx.commit().map_err(|_| DB.into())
}
