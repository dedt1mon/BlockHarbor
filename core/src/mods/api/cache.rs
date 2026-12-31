//! Optional response data only. Keep this DB separate from account/profile
//! settings so clearing the catalog cannot affect sign-in or installed mods.
use super::{disk, ensure_real, Result, MAX_JSON};
use crate::profiles::one_link;
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use serde::{de::DeserializeOwned, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock, Weak};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const BAD_CACHE: &str = "Нет доступа к кэшу Modrinth. Проверь доступ к папке BlockHarbor 4.";
const READ: &str = "SELECT created,body FROM responses_v1 WHERE key=?1 AND length(body)<=?2";
const ROWS: u64 = 8192;
const BYTES: u64 = 48 * 1024 * 1024;
struct Shared {
    db: Option<Mutex<Connection>>,
    requests: super::range::Requests,
}
pub(super) struct Cache {
    shared: Arc<Shared>,
}
fn epoch() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}
fn key(address: &str) -> String {
    // Do not store raw search text or URLs as lookup keys.
    hex::encode(Sha256::digest(address.as_bytes()))
}
impl Cache {
    fn validate(data: &Path) -> Result<bool> {
        ensure_real(data)?;
        fs::create_dir_all(data).map_err(disk)?;
        let mut present = false;
        for suffix in ["", "-journal", "-wal", "-shm"] {
            let path = data.join(format!("modrinth.sqlite3{suffix}"));
            ensure_real(&path)?;
            match fs::symlink_metadata(&path) {
                Ok(m) if m.is_file() && one_link(&path, &m) => present |= suffix.is_empty(),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
                _ => return Err(BAD_CACHE.into()),
            }
        }
        Ok(present)
    }

    /// Keep a display-only request off the connection used for eviction
    /// and HTTP responses. The private read transaction never waits for a
    /// writer, never changes the schema and cannot create an on-disk file.
    /// SQLITE_BUSY or an absent cache acts as a miss for the bundled index.
    pub(super) fn snapshot(data: &Path) -> Result<Self> {
        // A first launch has no cache yet. Return an explicit empty
        // snapshot without allocating an in-memory SQLite database for
        // each hover. The next request always rechecks the actual file.
        let db = if Self::validate(data)? {
            Connection::open_with_flags(
                data.join("modrinth.sqlite3"),
                OpenFlags::SQLITE_OPEN_READ_ONLY
                    | OpenFlags::SQLITE_OPEN_NOFOLLOW
                    | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE,
            )
            .ok()
        } else {
            None
        };
        if let Some(db) = &db {
            db.busy_timeout(Duration::ZERO).map_err(|_| BAD_CACHE)?;
            db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON;")
                .map_err(|_| BAD_CACHE)?;
        }
        Ok(Self {
            shared: Arc::new(Shared {
                db: db.map(Mutex::new),
                requests: Default::default(),
            }),
        })
    }

    pub(super) fn open(data: &Path) -> Result<Self> {
        Self::validate(data)?;
        // A burst of image requests shares one connection. Weak references
        // close the file as soon as the last API user leaves (migration, reset).
        // Validate the path and its journal even when reusing the handle.
        static POOL: OnceLock<Mutex<HashMap<PathBuf, Weak<Shared>>>> = OnceLock::new();
        let mut pool = POOL
            .get_or_init(Mutex::default)
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        if let Some(shared) = pool.get(data).and_then(Weak::upgrade) {
            return Ok(Self { shared });
        }
        pool.retain(|_, entry| entry.strong_count() > 0);
        let db = Connection::open_with_flags(
            data.join("modrinth.sqlite3"),
            OpenFlags::SQLITE_OPEN_READ_WRITE
                | OpenFlags::SQLITE_OPEN_CREATE
                | OpenFlags::SQLITE_OPEN_NOFOLLOW
                | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE,
        )
        .map_err(|_| BAD_CACHE)?;
        db.busy_timeout(Duration::from_millis(500))
            .map_err(|_| BAD_CACHE)?;
        db.execute_batch(
            "PRAGMA trusted_schema=OFF; PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS responses_v1 (
                key TEXT PRIMARY KEY NOT NULL, created INTEGER NOT NULL, body BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS response_budget (
                id INTEGER PRIMARY KEY CHECK(id=1), newest INTEGER NOT NULL,
                entries INTEGER NOT NULL, bytes INTEGER NOT NULL
            );",
        )
        .map_err(|_| BAD_CACHE)?;
        let shared = Arc::new(Shared {
            db: Some(Mutex::new(db)),
            requests: Default::default(),
        });
        pool.insert(data.to_owned(), Arc::downgrade(&shared));
        Ok(Self { shared })
    }
    pub(super) fn requests(&self) -> &super::range::Requests {
        &self.shared.requests
    }
    pub(super) fn read<T: DeserializeOwned>(&self, address: &str, ttl: u64) -> Option<(T, bool)> {
        let (created, raw): (u64, Vec<u8>) = self
            .shared
            .db
            .as_ref()?
            .lock()
            .ok()?
            .prepare_cached(READ)
            .ok()?
            .query_row(params![key(address), MAX_JSON], |r| {
                Ok((r.get(0)?, r.get(1)?))
            })
            .ok()?;
        let fresh = epoch().checked_sub(created).is_some_and(|age| age < ttl);
        serde_json::from_slice(&raw)
            .ok()
            .map(|value| (value, fresh))
    }
    /// One SQLite snapshot and one prepared statement for all missing
    /// thumbnails. Bound both individual blobs and the total read before
    /// decoding untrusted DB contents, then release the DB for other callers.
    pub(super) fn read_many<'a, T: DeserializeOwned>(
        &self,
        addresses: impl Iterator<Item = &'a str>,
        ttl: u64,
        max_row: usize,
        mut budget: usize,
    ) -> HashMap<&'a str, (T, bool)> {
        let mut raw = HashMap::new();
        {
            let Some(mut db) = self.shared.db.as_ref().and_then(|db| db.lock().ok()) else {
                return HashMap::new();
            };
            let Ok(tx) = db.transaction() else {
                return HashMap::new();
            };
            let Ok(mut read) = tx.prepare_cached(READ) else {
                return HashMap::new();
            };
            for address in addresses {
                if budget == 0 {
                    break;
                }
                if raw.contains_key(address) {
                    continue;
                }
                let limit = max_row.min(budget).min(MAX_JSON);
                if let Ok((created, bytes)) = read.query_row(params![key(address), limit], |row| {
                    Ok((row.get::<_, u64>(0)?, row.get::<_, Vec<u8>>(1)?))
                }) {
                    budget = budget.saturating_sub(bytes.len());
                    raw.insert(address, (created, bytes));
                }
            }
        }
        let now = epoch();
        raw.into_iter()
            .filter_map(|(id, (created, bytes))| {
                let fresh = now.checked_sub(created).is_some_and(|age| age < ttl);
                Some((id, (serde_json::from_slice(&bytes).ok()?, fresh)))
            })
            .collect()
    }
    pub(super) fn store<T: Serialize>(&self, address: &str, value: &T) {
        self.store_batch([(address, value)])
    }
    pub(super) fn store_batch<'a, T: Serialize + 'a>(
        &self,
        rows: impl IntoIterator<Item = (&'a str, &'a T)>,
    ) {
        // Large version lists or covers may arrive while another worker
        // is opening a local shelf. Serialize before taking the SQLite lock.
        let mut prepared = Vec::new();
        let mut remaining = BYTES as usize;
        for (address, value) in rows {
            let Ok(bytes) = serde_json::to_vec(value) else {
                return;
            };
            if bytes.len() > remaining.min(MAX_JSON) {
                return;
            }
            remaining -= bytes.len();
            prepared.push((key(address), bytes));
        }
        if prepared.is_empty() {
            return;
        }
        let Some(mut db) = self.shared.db.as_ref().and_then(|db| db.lock().ok()) else {
            return;
        };
        let Ok(tx) = db.transaction_with_behavior(TransactionBehavior::Immediate) else {
            return;
        };
        // Failure drops this optional write, never a partial icon/reference.
        if save(&tx, prepared).is_ok() {
            let _ = tx.commit();
        }
    }
}

// R7 and earlier used a full windowed scan of the cache on *every* write.
// Track the size and row count with the insert, evict only when over budget.
// Older clients still write responses_v1, so a changed high-water mark
// forces a one-time recount. No saved query or account data enters the ledger.
fn save(db: &Connection, rows: Vec<(String, Vec<u8>)>) -> rusqlite::Result<()> {
    let budget = db
        .query_row(
            "SELECT entries,bytes FROM response_budget WHERE id=1 AND newest=(
           SELECT COALESCE(max(rowid),0) FROM responses_v1)",
            [],
            |r| Ok((r.get::<_, u64>(0)?, r.get::<_, u64>(1)?)),
        )
        .optional()?;
    let (mut count, mut size) = match budget.filter(|&(n, b)| n <= ROWS && b <= BYTES) {
        Some(pair) => pair,
        None => db.query_row(
            "SELECT count(*),coalesce(sum(length(body)),0) FROM responses_v1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )?,
    };
    let mut previous = db.prepare_cached("SELECT length(body) FROM responses_v1 WHERE key=?1")?;
    let mut insert = db
        .prepare_cached("INSERT OR REPLACE INTO responses_v1(key,created,body) VALUES(?1,?2,?3)")?;
    let now = epoch();
    for (id, bytes) in rows {
        let old = previous
            .query_row([&id], |r| r.get::<_, u64>(0))
            .optional()?;
        if let Some(old) = old {
            size = size.saturating_sub(old);
        } else {
            count += 1;
        }
        size += bytes.len() as u64;
        insert.execute(params![id, now, bytes])?;
    }
    if count > ROWS || size > BYTES {
        let mut oldest =
            db.prepare_cached("SELECT rowid,length(body) FROM responses_v1 ORDER BY rowid")?;
        let mut rows = oldest.query([])?;
        let mut through = None;
        while count > ROWS || size > BYTES {
            let Some(row) = rows.next()? else { break };
            through = Some(row.get::<_, i64>(0)?);
            count = count.saturating_sub(1);
            size = size.saturating_sub(row.get::<_, u64>(1)?);
        }
        drop(rows);
        if let Some(id) = through {
            db.execute("DELETE FROM responses_v1 WHERE rowid <= ?1", [id])?;
        }
    }
    db.execute(
        "INSERT OR REPLACE INTO response_budget(id,newest,entries,bytes)
        SELECT 1,coalesce(max(rowid),0),?1,?2 FROM responses_v1",
        params![count, size],
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn budget(c: &Cache) -> (u64, u64) {
        let db = c.shared.db.as_ref().unwrap().lock().unwrap();
        let read = |sql| {
            db.query_row(sql, [], |r| Ok((r.get::<_, u64>(0)?, r.get::<_, u64>(1)?)))
                .unwrap()
        };
        let stored = read("SELECT entries,bytes FROM response_budget");
        assert_eq!(
            stored,
            read("SELECT count(*),sum(length(body)) FROM responses_v1")
        );
        stored
    }
    #[test]
    fn concurrent_handles_share_a_connection_and_release_on_last_drop() {
        let root = tempfile::tempdir().unwrap();
        let first = Cache::open(root.path()).unwrap();
        let second = Cache::open(root.path()).unwrap();
        assert!(Arc::ptr_eq(&first.shared, &second.shared));
        let weak = Arc::downgrade(&first.shared);
        first.store("one", &1);
        assert_eq!(second.read::<usize>("one", 60), Some((1, true)));
        drop(first);
        drop(second);
        assert!(weak.upgrade().is_none());
    }
    #[test]
    fn batch_reads_deduplicate_and_bound_blobs_without_hiding_small_images() {
        let root = tempfile::tempdir().unwrap();
        let db = Cache::open(root.path()).unwrap();
        db.store_batch([
            ("ok", &"ab"),
            ("big", &"too large"),
            ("tail", &"cd"),
            ("overflow", &"ef"),
        ]);
        let addresses = ["missing", "big", "ok", "ok", "tail", "overflow"];
        // Each two-character JSON string takes four bytes.
        let values = db.read_many::<String>(addresses.into_iter(), 60, 4, 8);
        assert_eq!(values.len(), 2);
        assert_eq!(values["ok"], ("ab".to_owned(), true));
        assert_eq!(values["tail"], ("cd".to_owned(), true));
        let expired = db.read_many::<String>(["tail"].into_iter(), 0, 4, 4);
        assert_eq!(expired["tail"], ("cd".to_owned(), false));
    }
    #[test]
    fn budget_counts_replacements_old_clients_and_evicts_oldest() {
        let root = tempfile::tempdir().unwrap();
        let c = Cache::open(root.path()).unwrap();
        let ids: Vec<_> = (0..ROWS + 2).map(|id| id.to_string()).collect();
        c.store_batch(ids.iter().map(|k| (k.as_str(), &1)));
        assert_eq!(budget(&c), (ROWS, ROWS));
        assert!(c.read::<u64>("1", 60).is_none());
        c.store("2", &123);
        assert_eq!(budget(&c), (ROWS, ROWS + 2));
        c.shared
            .db
            .as_ref()
            .unwrap()
            .lock()
            .unwrap()
            .execute(
                "INSERT INTO responses_v1(key,created,body) VALUES('old-client',1,?1)",
                [b"1234".as_slice()],
            )
            .unwrap();
        c.store("last", &1);
        assert_eq!(budget(&c), (ROWS, ROWS + 5));
        assert_eq!(c.read::<u64>("2", 60), Some((123, true)));
        assert!(c.read::<u64>("3", 60).is_none());
    }
}

#[cfg(test)]
mod snapshot_tests {
    use super::*;
    #[test]
    fn exclusive_catalog_writer_cannot_hold_up_the_preview() {
        let root = tempfile::tempdir().unwrap();
        let db_path = root.path().join("modrinth.sqlite3");
        let blank = Cache::snapshot(root.path()).unwrap();
        assert!(blank.shared.db.is_none());
        assert!(blank.read::<u32>("missing", 60).is_none());
        assert!(!db_path.exists());
        let writer = Cache::open(root.path()).unwrap();
        writer.store("local", &71u32);
        assert_eq!(
            Cache::snapshot(root.path())
                .unwrap()
                .read::<u32>("local", 60),
            Some((71, true))
        );
        let lock = writer.shared.db.as_ref().unwrap().lock().unwrap();
        lock.execute_batch("BEGIN EXCLUSIVE").unwrap();
        let reader = Cache::snapshot(root.path()).unwrap();
        let now = std::time::Instant::now();
        assert!(reader.read::<u32>("local", 60).is_none());
        assert!(now.elapsed() < Duration::from_millis(100));
        lock.execute_batch("ROLLBACK").unwrap();
        assert_eq!(reader.read::<u32>("local", 60), Some((71, true)));
        reader.store("local", &42u32);
        assert_eq!(reader.read::<u32>("local", 60), Some((71, true)));
    }
}
