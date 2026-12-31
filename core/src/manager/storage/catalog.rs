//! Covers and API responses share a disposable database. Never unlink an
//! open SQLite file or delete a journal. Work only on the two known tables.
use crate::{ensure_real, linked, profiles};
use rusqlite::{Connection, OpenFlags, TransactionBehavior};
use std::{fs, path::Path, time::Duration};

fn open(data: &Path, write: bool) -> Option<(Connection, u64)> {
    let path = data.join("modrinth.sqlite3");
    ensure_real(&path).ok()?;
    for suffix in ["-wal", "-shm", "-journal"] {
        let side = data.join(format!("modrinth.sqlite3{suffix}"));
        if !matches!(fs::symlink_metadata(side),Err(ref e) if e.kind()==std::io::ErrorKind::NotFound)
        {
            return None;
        }
    }
    let m = fs::symlink_metadata(&path).ok()?;
    if linked(&m) || !m.is_file() || !profiles::one_link(&path, &m) {
        return None;
    }
    let mode = if write {
        OpenFlags::SQLITE_OPEN_READ_WRITE
    } else {
        OpenFlags::SQLITE_OPEN_READ_ONLY
    };
    let db = Connection::open_with_flags(
        &path,
        mode | OpenFlags::SQLITE_OPEN_NOFOLLOW | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE,
    )
    .ok()?;
    db.busy_timeout(Duration::ZERO).ok()?;
    db.execute_batch("PRAGMA trusted_schema=OFF;").ok()?;
    Some((db, m.len()))
}

fn known(db: &Connection) -> Option<bool> {
    db.query_row("SELECT COUNT(*)=2 AND SUM(type='table' AND name IN ('responses_v1','response_budget'))=2 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'",[],|r|r.get(0)).ok()
}

pub(super) fn size(data: &Path) -> Option<u64> {
    let (db, len) = open(data, false)?;
    if !known(&db)? {
        return None;
    }
    let populated: bool = db
        .query_row("SELECT EXISTS(SELECT 1 FROM responses_v1)", [], |r| {
            r.get(0)
        })
        .ok()?;
    let pages: u64 = db
        .query_row("PRAGMA freelist_count", [], |r| r.get(0))
        .ok()?;
    Some(if populated || pages > 0 { len } else { 0 })
}

pub(super) fn clear(data: &Path) -> Option<u64> {
    let (mut db, len) = open(data, true)?;
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .ok()?;
    if !known(&tx)? {
        return None;
    }
    tx.execute("DELETE FROM responses_v1", []).ok()?;
    tx.execute("DELETE FROM response_budget", []).ok()?;
    tx.commit().ok()?;
    // On a full volume vacuum may fail. Free pages can be reused even then,
    // but must not be counted as space returned to the operating system.
    db.execute_batch("VACUUM").ok()?;
    let after = fs::symlink_metadata(data.join("modrinth.sqlite3"))
        .ok()?
        .len();
    Some(len.saturating_sub(after))
}
