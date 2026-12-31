//! An id commits to a small header which in turn commits to the full inventory.
//! Only private, locally created backups are trusted. Hashes detect damage,
//! they are not signatures and this is not a format for third-party packs.
use super::*;
use rusqlite::{Connection, OpenFlags};
use sha2::{Digest, Sha256};
use std::io::{Read, Write};

const VAULT: &str = "BlockHarbor-4-Backups";
const BAD: &str = "Резервная копия повреждена или недоступна. Данные не заменены.";
const DB_ERR: &str = "База BlockHarbor 4 повреждена или занята. Закрой игру и проверь файлы.";
const MAX: u64 = 64 * 1024 * 1024;
const FOLDER: &str = "BlockHarbor-4";

#[derive(Serialize, Deserialize, Clone, Copy)]
#[serde(rename_all = "camelCase")]
pub(super) enum Reason {
    Manual,
    Migration,
    Restore,
    Rollback,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Header {
    format: u8,
    created_ns: i64,
    nonce: String,
    reason: Reason,
    bytes: u64,
    files: usize,
    profiles: usize,
    deleted: usize,
    inventory: String,
}

#[derive(Serialize, Clone)]
pub(super) struct Summary {
    pub id: String,
    pub created: i64,
    pub reason: Reason,
    pub bytes: u64,
    pub files: usize,
    pub profiles: usize,
    pub deleted: usize,
}

pub(super) struct Backup {
    pub root: PathBuf,
    pub summary: Summary,
    pub inventory: Inventory,
}

fn sha(v: &[u8]) -> String {
    hex::encode(Sha256::digest(v))
}
pub(super) fn valid_id(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
}
pub(super) fn vault(data: &Path, create: bool) -> Result<PathBuf> {
    let p = data.with_file_name(VAULT);
    ensure_real(&p)?;
    if !p.try_exists().map_err(disk)? {
        if create {
            fs::create_dir(&p).map_err(disk)?
        } else {
            return Ok(p);
        }
    }
    ensure_real(&p)?;
    if !p.is_dir() {
        return Err("Папка резервных копий недоступна.".into());
    }
    Ok(p)
}
fn read(path: &Path, limit: u64) -> Result<Vec<u8>> {
    let (f, meta) = crate::archives::open_local(path, BAD)?;
    if meta.len() > limit || !profiles::one_link(path, &meta) {
        return Err(BAD.into());
    }
    let mut bytes = Vec::new();
    f.take(limit + 1).read_to_end(&mut bytes).map_err(disk)?;
    if bytes.len() as u64 != meta.len() {
        return Err(BAD.into());
    }
    Ok(bytes)
}
fn header(vault: &Path, id: &str) -> Result<Header> {
    if !valid_id(id) {
        return Err(BAD.into());
    }
    let raw = read(&vault.join(id).join("backup.json"), 4096)?;
    if sha(&raw) != id {
        return Err(BAD.into());
    }
    let h: Header = serde_json::from_slice(&raw).map_err(|_| BAD)?;
    if h.format != 1 || !valid_id(&h.inventory) || h.created_ns <= 0 {
        return Err(BAD.into());
    }
    Ok(h)
}
impl Header {
    fn summary(&self, id: String) -> Summary {
        Summary {
            id,
            created: self.created_ns / 1_000_000_000,
            reason: self.reason,
            profiles: self.profiles,
            deleted: self.deleted,
            bytes: self.bytes,
            files: self.files,
        }
    }
}
pub(super) fn list(data: &Path) -> Result<(Vec<Summary>, usize)> {
    let base = vault(data, false)?;
    if !base.try_exists().map_err(disk)? {
        return Ok((Vec::new(), 0));
    }
    let mut items = Vec::new();
    let mut bad = 0;
    for entry in fs::read_dir(&base).map_err(disk)? {
        let id = entry
            .map_err(disk)?
            .file_name()
            .to_string_lossy()
            .to_string();
        if !valid_id(&id) {
            continue;
        }
        match header(&base, &id) {
            Ok(h) => items.push((std::cmp::Reverse(h.created_ns), h.summary(id))),
            Err(_) => bad += 1,
        }
    }
    items.sort_unstable_by_key(|t| t.0);
    Ok((items.into_iter().map(|(_, s)| s).collect(), bad))
}

pub(super) fn quiet(root: &Path) -> Result<()> {
    for suffix in ["-wal", "-shm", "-journal"] {
        let p = root.join(format!("{DB}{suffix}"));
        ensure_real(&p)?;
        if p.try_exists().map_err(disk)? {
            return Err("У базы остался открытый журнал. Открой и закрой исходный лаунчер, затем повтори проверку.".into());
        }
    }
    Ok(())
}
pub(super) fn counts(root: &Path, clean: bool) -> Result<(usize, usize)> {
    quiet(root)?;
    let path = root.join(DB);
    ensure_real(&path)?;
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY
        | OpenFlags::SQLITE_OPEN_NOFOLLOW
        | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE;
    let conn = Connection::open_with_flags(path, flags).map_err(|_| DB_ERR)?;
    conn.execute_batch("PRAGMA query_only=ON;PRAGMA trusted_schema=OFF;")
        .map_err(|_| DB_ERR)?;
    let one = |sql: &str| {
        conn.query_row(sql, [], |r| r.get::<_, usize>(0))
            .map_err(|_| DB_ERR)
    };
    if one("PRAGMA user_version")?!=0 ||
        one("SELECT count(*) FROM sqlite_schema WHERE type IN ('trigger','view') OR upper(sql) LIKE 'CREATE VIRTUAL%'")?!=0 ||
        conn.query_row("PRAGMA quick_check(1)",[],|r|r.get::<_,String>(0)).map_err(|_|DB_ERR)?!="ok" ||
        (clean && conn.query_row("SELECT count(*) FROM settings WHERE key=?1",[auth::STORE],|r|r.get::<_,usize>(0)).map_err(|_|DB_ERR)?!=0){
        return Err(DB_ERR.into())
    }
    Ok((
        one("SELECT count(*) FROM profiles")?,
        one("SELECT count(*) FROM deleted_profiles")?,
    ))
}

fn scrub(root: &Path) -> Result<()> {
    // Drop the link to Credential Manager as well as any pre-Dev14 DPAPI
    // value, including free pages. The live account is carried over separately.
    let db = profiles::open(root)?;
    db.execute_batch("PRAGMA secure_delete=ON;")
        .map_err(|_| DB_ERR)?;
    db.execute(
        "DELETE FROM settings WHERE key IN (?1,?2)",
        [auth::STORE, UNDO],
    )
    .map_err(|_| DB_ERR)?;
    db.execute_batch("VACUUM;").map_err(|_| DB_ERR)?;
    Ok(())
}
fn store(path: &Path, raw: &[u8]) -> Result<()> {
    let mut f = File::create_new(path).map_err(disk)?;
    f.write_all(raw).map_err(disk)?;
    f.sync_all().map_err(disk)
}
fn sync_dir(path: &Path) -> Result<()> {
    #[cfg(unix)]
    File::open(path).and_then(|f| f.sync_all()).map_err(disk)?;
    #[cfg(not(unix))]
    let _ = path;
    Ok(())
}

pub(super) fn save(data: &Path, live: &Inventory, reason: Reason, rt: &Runtime) -> Result<Backup> {
    let base = vault(data, true)?;
    let tmp = tempfile::Builder::new()
        .prefix(".building-")
        .tempdir_in(&base)
        .map_err(disk)?;
    // Keep the unsanitized working SQLite file inside the recoverable Dev
    // transaction. No credential metadata is ever written under the vault.
    let root = journal::stage(data)?;
    files::copy(data, &root, live, &mut |n| rt.tick(n))?;
    quiet(data)?;
    scrub(&root)?;
    let (profiles, deleted) = counts(&root, true)?;
    let mut inv = live.clone();
    inv.take_db(&db_inventory(&root, rt)?)?;
    files::valid_snapshot(&inv, ROOTS)?;
    let raw = serde_json::to_vec(&inv).map_err(|_| BAD)?;
    if raw.len() as u64 > MAX {
        return Err("Слишком большой список файлов.".into());
    }
    store(&tmp.path().join("files.json"), &raw)?;
    let h = Header {
        format: 1,
        created_ns: time::OffsetDateTime::now_utc()
            .unix_timestamp_nanos()
            .try_into()
            .map_err(|_| BAD)?,
        nonce: uuid::Uuid::new_v4().simple().to_string(),
        reason,
        bytes: inv.bytes,
        files: inv.files,
        profiles,
        deleted,
        inventory: sha(&raw),
    };
    let bytes = serde_json::to_vec(&h).map_err(|_| BAD)?;
    let id = sha(&bytes);
    store(&tmp.path().join("backup.json"), &bytes)?;
    sync_dir(&root)?;
    fs::rename(&root, tmp.path().join(FOLDER)).map_err(disk)?;
    sync_dir(tmp.path())?;
    journal::recover(data)?;
    if read(&tmp.path().join("backup.json"), 4096)? != bytes
        || read(&tmp.path().join("files.json"), MAX)? != raw
    {
        return Err(BAD.into());
    }
    rt.tick(0)?;
    let dest = base.join(&id);
    ensure_real(&dest)?;
    if dest.try_exists().map_err(disk)? {
        return Err(BAD.into());
    }
    fs::rename(tmp.path(), &dest).map_err(disk)?;
    let _ = tmp.keep();
    sync_dir(&base)?;
    Ok(Backup {
        root: dest.join(FOLDER),
        summary: h.summary(id),
        inventory: inv,
    })
}
pub(super) fn verify(data: &Path, id: &str, rt: &Runtime) -> Result<Backup> {
    let base = vault(data, false)?;
    let h = header(&base, id)?;
    let dir = base.join(id);
    let bytes = read(&dir.join("files.json"), MAX)?;
    if sha(&bytes) != h.inventory {
        return Err(BAD.into());
    }
    let inv: Inventory = serde_json::from_slice(&bytes).map_err(|_| BAD)?;
    files::valid_snapshot(&inv, ROOTS)?;
    let root = dir.join(FOLDER);
    ensure_real(&root)?;
    for item in fs::read_dir(&root).map_err(disk)? {
        let name = item.map_err(disk)?.file_name();
        if !name.to_str().is_some_and(|s| inv.contains_root(s)) {
            return Err(BAD.into());
        }
    }
    files::verify(&root, &inv, &mut |n| rt.tick(n))?;
    if inv.bytes != h.bytes
        || inv.files != h.files
        || counts(&root, true)? != (h.profiles, h.deleted)
    {
        return Err(BAD.into());
    }
    Ok(Backup {
        root,
        summary: h.summary(id.to_owned()),
        inventory: inv,
    })
}
