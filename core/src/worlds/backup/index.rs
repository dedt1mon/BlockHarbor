//! Use the same care_snapshots table as BlockHarbor 3.x. Only snapshots
//! marked by this writer can be pruned. Unknown records, old manual copies
//! and unrelated files in recovery/ are never implicitly removed.
use super::*;
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};

const DB: &str =
    "Не удалось обновить историю резервных копий. Проверь место на диске и права доступа.";
const MISSING: &str = "Резервная копия не найдена в этой сборке. Обнови список миров.";
const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS care_snapshots(
 id TEXT PRIMARY KEY, pid TEXT NOT NULL, scope TEXT NOT NULL, world TEXT NOT NULL,
 label TEXT NOT NULL, created REAL NOT NULL, size INTEGER NOT NULL, count INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS care_worlds_by_pid ON care_snapshots(pid,scope,created DESC);
CREATE TABLE IF NOT EXISTS bh4_world_backups(
 id TEXT PRIMARY KEY, pid TEXT NOT NULL, world TEXT NOT NULL, kind TEXT NOT NULL
);";
const SELECT: &str = "
SELECT s.id,s.world,COALESCE(b.kind,'manual'),s.created,s.size,s.count
FROM care_snapshots s
LEFT JOIN bh4_world_backups b ON s.id=b.id AND b.pid=s.pid AND s.world=b.world
WHERE s.pid=?1 AND s.scope='world'";

fn db(work: &Work<'_>) -> Result<Connection> {
    let db = profiles::open(work.data)?;
    db.execute_batch(SCHEMA).map_err(|_| DB)?;
    Ok(db)
}

fn valid(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

fn directory(path: &Path) -> Result<()> {
    ensure_real(path)?;
    if let Err(e) = fs::create_dir(path) {
        if e.kind() != std::io::ErrorKind::AlreadyExists {
            return Err(disk(e));
        }
    }
    let st = fs::symlink_metadata(path).map_err(disk)?;
    if linked(&st) || !st.is_dir() {
        return Err(UNSAFE.into());
    }
    Ok(())
}

pub(in crate::worlds) fn folder(work: &Work<'_>) -> Result<PathBuf> {
    if !valid(&work.p.id) {
        return Err(MISSING.into());
    }
    let root = work.data.join("recovery");
    directory(&root)?;
    let dir = root.join(&work.p.id);
    directory(&dir)?;
    Ok(dir)
}

fn row(record: &rusqlite::Row<'_>) -> rusqlite::Result<Snapshot> {
    Ok(Snapshot {
        id: record.get(0)?,
        world: record.get(1)?,
        kind: record.get(2)?,
        created: (record.get::<_, f64>(3)? * 1000.0).round() as u64,
        bytes: record.get(4)?,
        files: record.get(5)?,
    })
}

fn archive(dir: &Path, s: &Snapshot) -> Result<PathBuf> {
    if !valid(&s.id) || !crate::safe_part(&s.world) {
        return Err(MISSING.into());
    }
    let path = dir.join(format!("{}.zip", s.id));
    ensure_real(&path)?;
    let m = fs::symlink_metadata(&path).map_err(|_| MISSING)?;
    if linked(&m) || !m.is_file() || !profiles::one_link(&path, &m) {
        return Err(UNSAFE.into());
    }
    Ok(path)
}

pub(in crate::worlds) fn path(work: &Work<'_>, id: &str) -> Result<(Snapshot, PathBuf)> {
    if !valid(id) {
        return Err(MISSING.into());
    }
    let dir = folder(work)?;
    let snapshot = db(work)?
        .query_row(
            &format!("{SELECT} AND s.id=?2"),
            params![work.p.id, id],
            row,
        )
        .optional()
        .map_err(|_| DB)?
        .ok_or(MISSING)?;
    let file = archive(&dir, &snapshot)?;
    Ok((snapshot, file))
}

pub(super) fn latest_mod(work: &Work<'_>, world: &str) -> Option<(Snapshot, PathBuf)> {
    let item = db(work)
        .ok()?
        .query_row(
            &format!("{SELECT} AND s.world=?2 AND b.kind='mods' ORDER BY s.rowid DESC LIMIT 1"),
            params![work.p.id, world],
            row,
        )
        .ok()?;
    let file = archive(&folder(work).ok()?, &item).ok()?;
    Some((item, file))
}

pub(in crate::worlds) fn list(work: &Work<'_>) -> Result<Vec<Snapshot>> {
    snapshots(work, None, false)
}

pub(in crate::worlds) fn for_world(work: &Work<'_>, world: &str) -> Result<Vec<Snapshot>> {
    snapshots(work, Some(world), false)
}

pub(in crate::worlds) fn trashed(work: &Work<'_>, world: &str) -> Result<Vec<Snapshot>> {
    snapshots(work, Some(world), true)
}

fn snapshots(work: &Work<'_>, world: Option<&str>, deleted: bool) -> Result<Vec<Snapshot>> {
    let mut dir = folder(work)?;
    if deleted {
        dir.push(".trash");
        ensure_real(&dir)?;
        if !dir.try_exists().map_err(disk)? {
            return Ok(Vec::new());
        }
    }
    let db = db(work)?;
    let mut query = db
        .prepare(&format!(
            "{SELECT} AND (?2 IS NULL OR s.world=?2) ORDER BY s.created DESC,s.rowid DESC"
        ))
        .map_err(|_| DB)?;
    let mut out = Vec::new();
    let rows = query.query_map(params![work.p.id, world], row).map_err(|_| DB)?;
    for item in rows {
        work.check()?;
        let item = item.map_err(|_| DB)?;
        if archive(&dir, &item).is_ok() {
            out.push(item);
        }
    }
    Ok(out)
}

fn forget(db: &Connection, pid: &str, id: &str) -> Result<()> {
    let n = db
        .execute(
            "DELETE FROM care_snapshots WHERE pid=?1 AND id=?2 AND scope='world'",
            params![pid, id],
        )
        .map_err(|_| DB)?;
    if n != 1 {
        return Err(MISSING.into());
    }
    db.execute(
        "DELETE FROM bh4_world_backups WHERE pid=?1 AND id=?2",
        params![pid, id],
    )
    .map_err(|_| DB)?;
    Ok(())
}

// Explicit removal preserves the scoped metadata. Only the ZIP changes
// location, atomically, so a crash cannot split an index transaction from
// a file rename. Automated retention still uses its own transaction below.
pub(in crate::worlds) fn remove(work: &Work<'_>, id: &str) -> Result<()> {
    let (_, source) = path(work, id)?;
    let trash = folder(work)?.join(".trash");
    directory(&trash)?;
    let dest = trash.join(format!("{id}.zip"));
    ensure_real(&dest)?;
    work.check()?;
    crate::mods::journal::move_new(&source, &dest).map_err(disk)
}

pub(in crate::worlds) fn return_copy(work: &Work<'_>, world: &str, id: &str) -> Result<()> {
    if !valid(id) { return Err(MISSING.into()); }
    let dir = folder(work)?;
    let snapshot = db(work)?
        .query_row(&format!("{SELECT} AND s.id=?2 AND s.world=?3"),
                   params![work.p.id, id, world], row)
        .optional().map_err(|_| DB)?.ok_or(MISSING)?;
    let src = archive(&dir.join(".trash"), &snapshot)?;
    let dest = dir.join(format!("{id}.zip"));
    ensure_real(&dest)?;
    if !restore::matches_copy(work, &src, &snapshot, snapshot.files, |_, _, _, _| Ok(true))? {
        return Err("Не удалось проверить копию в корзине.".into());
    }
    let _idle = scan::hold_idle(&scan::world(work.root, world)?)?;
    work.check()?;
    crate::mods::journal::move_new(&src, &dest).map_err(disk)
}

// Keep a recoverable ZIP until the deletion is durably committed. If a
// commit fails, put the original back in place. A failed rollback still
// leaves the data in .trash, never an irreversible filesystem deletion.
fn move_to_trash(work: &Work<'_>, db: &mut Connection, source: &Path, id: &str) -> Result<PathBuf> {
    let trash = folder(work)?.join(".trash");
    directory(&trash)?;
    let dest = trash.join(format!("{id}.zip"));
    ensure_real(&dest)?;
    if dest.try_exists().map_err(disk)? {
        return Err("Такая копия уже лежит в корзине.".into());
    }
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(|_| DB)?;
    forget(&tx, &work.p.id, id)?;
    work.check()?;
    fs::rename(source, &dest).map_err(disk)?;
    if tx.commit().is_err() {
        if matches!(source.try_exists(), Ok(false)) {
            let _ = fs::rename(dest, source);
        }
        return Err(DB.into());
    }
    Ok(dest)
}

fn prune(
    work: &Work<'_>,
    db: &mut Connection,
    dir: &Path,
    current: &Snapshot,
    keep: u32,
) -> Result<()> {
    // Always retain the archive just committed, even if the user's system
    // clock was moved backwards. Missing or damaged files do not consume N.
    let mut spare = keep.saturating_sub(1);
    let expired = {
        // Starting/stopping Minecraft must never rotate out the copy
        // just made for a mod update, and vice versa.
        let group = if current.kind == "mods" {
            "b.kind='mods'"
        } else {
            "b.kind IN ('before','after','datapack')"
        };
        let sql = format!("{SELECT} AND s.world=?2 AND s.id!=?3 AND {group} ORDER BY s.rowid DESC");
        let mut query = db.prepare(&sql).map_err(|_| DB)?;
        let rows = query
            .query_map(params![work.p.id, current.world, current.id], row)
            .map_err(|_| DB)?;
        let mut expired = Vec::new();
        for r in rows {
            work.check()?;
            let old = r.map_err(|_| DB)?;
            let Ok(path) = archive(dir, &old) else {
                continue;
            };
            if !fs::metadata(&path).is_ok_and(|m| m.len() == old.bytes) {
                continue;
            }
            if spare > 0 {
                spare -= 1;
            } else {
                expired.push(old);
            }
        }
        expired
    };
    for old in expired {
        work.check()?;
        let Ok(path) = archive(dir, &old) else {
            continue;
        };
        let parked = move_to_trash(work, db, &path, &old.id)?;
        let _ = fs::remove_file(parked);
    }
    Ok(())
}

pub(super) fn publish(
    work: &Work<'_>,
    s: &Snapshot,
    label: &str,
    temp: tempfile::NamedTempFile,
    keep: u32,
) -> Result<()> {
    let dir = folder(work)?;
    let target = dir.join(format!("{}.zip", s.id));
    ensure_real(&target)?;
    let mut db = db(work)?;
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(|_| DB)?;
    tx.execute(
        "INSERT INTO care_snapshots(id,pid,scope,world,label,created,size,count)
        VALUES(?1,?2,'world',?3,?4,?5,?6,?7)",
        params![
            s.id,
            work.p.id,
            s.world,
            label,
            s.created as f64 / 1000.0,
            s.bytes,
            s.files
        ],
    )
    .map_err(|_| DB)?;
    tx.execute(
        "INSERT INTO bh4_world_backups(id,pid,world,kind) VALUES(?1,?2,?3,?4)",
        params![s.id, work.p.id, s.world, s.kind],
    )
    .map_err(|_| DB)?;
    work.check()?;
    temp.persist_noclobber(&target).map_err(|e| disk(e.error))?;
    if tx.commit().is_err() {
        return Err("Копия сохранена в папке recovery, но не попала в историю. Проверь доступ к базе данных.".into());
    }
    if matches!(s.kind.as_str(), "before" | "after" | "datapack" | "mods") {
        // A locked old ZIP cannot turn an already committed backup into
        // a failure. The following automatic snapshot retries retention.
        let _ = prune(work, &mut db, &dir, s, keep);
    }
    Ok(())
}
