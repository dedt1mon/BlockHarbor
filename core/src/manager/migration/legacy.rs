//! Adapter for the Python 3.x store. Only the typed plan crosses from the
//! untrusted, immutable SQLite connection to the writable staging tree.
//! Never attach the original database or run its schema on a writable handle.
mod personal;
mod selection;
#[cfg(test)]
mod tests;

use crate::manager::{self, Player};
use crate::{disk, ensure_real, linked, profiles, safe_part, Result};
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, Row};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};

const DB: &str = "settings.sqlite3";
const BAD: &str =
    "Не удалось проверить базу BlockHarbor 3.x. Выбери папку с исходным файлом settings.sqlite3.";
const BUSY: &str =
    "Закрой BlockHarbor 3.x и Minecraft. Если остались журналы базы, открой 3.x и закрой штатно.";
const CHANGED: &str = "Данные 3.x изменились. Повтори предварительную проверку.";
const UNSAFE: &str = "В данных 3.x обнаружена ссылка или неподходящий тип файла.";
const WRITE: &str = "Не удалось подготовить копию базы. Проверь доступ к папке и свободное место.";
const LIMIT: &str = "Слишком много записей в базе 3.x для безопасного переноса.";
const PROFILES: usize = 4096;
// Legacy skin input was capped at 1 MiB. Installation stamps can also
// exceed the old 64 KiB cap for large modpacks.
const MAX_INPUT: usize = 1024 * 1024;

#[derive(Default)]
pub(super) struct Plan {
    pub copies: Vec<(PathBuf, PathBuf)>,
    pub profiles: usize,
    pub deleted: usize,
    pub skipped: usize,
    pub renamed: usize,
    pub settings: usize,
    pub notes: Vec<String>,
    builds: Vec<Build>,
    changes: BTreeMap<String, String>,
    days: Vec<(String, String, i64)>,
    archives: Vec<selection::Archive>,
    markers: Vec<(PathBuf, String, u8)>,
    observed: BTreeMap<PathBuf, Option<String>>,
    textures: Vec<personal::Texture>,
}

#[derive(Default)]
struct Details {
    description: String,
    group: String,
    favorite: bool,
    color: String,
    cover: String,
}
struct Build {
    original: String,
    id: String,
    name: String,
    version: String,
    loader: String,
    deleted: bool,
    details: Details,
    original_name: String,
    archived: bool,
    preferences: BTreeMap<String, String>,
}
impl Build {
    fn archive(&self) -> PathBuf {
        Path::new("recovery").join(&self.id).join("legacy-3x")
    }

    fn destination(&self) -> PathBuf {
        if self.archived {
            self.archive().join("files")
        } else {
            Path::new(self.root()).join(&self.id)
        }
    }

    fn write_summary(&self, staging: &Path) -> Result<()> {
        if !self.archived && self.name == self.original_name && self.preferences.is_empty()
            && self.details.cover.is_empty() {
            return Ok(());
        }
        let folder = staging.join(self.archive());
        ensure_real(&folder)?;
        fs::create_dir_all(&folder).map_err(disk)?;
        let summary = folder.join("profile.json");
        if summary.try_exists().map_err(disk)? {
            return Err(WRITE.into());
        }
        let details = &self.details;
        let info = json!({
            "format": "BlockHarborLegacy/1", "originalId": self.original, "targetId": self.id,
            "name": self.original_name, "displayName": self.name, "version": self.version,
            "loader": self.loader, "deleted": self.deleted, "archived": self.archived,
            "favorite": details.favorite, "color": details.color, "group": details.group,
            "description": details.description, "preferences": self.preferences,
            "notice": if self.archived {
                "Эта сборка несовместима с BlockHarbor 4. Исходные данные сохранены. Миры находятся в files/saves, если они были в этой сборке. Используй прежний загрузчик и версию игры."
            } else {
                "Сборка перенесена. Здесь сохранены исходное название и параметры версии 3.x."
            }
        });
        crate::atomic_write(&summary, &serde_json::to_vec_pretty(&info).map_err(|_| WRITE)?)
    }

    fn root(&self) -> &'static str {
        if self.deleted {
            "deleted-instances"
        } else {
            "instances"
        }
    }
}

fn db(_: rusqlite::Error) -> String {
    BAD.into()
}
fn write(_: rusqlite::Error) -> String {
    WRITE.into()
}

fn ordinary(path: &Path, dir: bool) -> Result<Option<fs::Metadata>> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(meta)
            if !linked(&meta)
                && (if dir {
                    meta.is_dir()
                } else {
                    meta.is_file() && profiles::one_link(path, &meta)
                }) =>
        {
            Ok(Some(meta))
        }
        Ok(_) => Err(UNSAFE.into()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(disk(e)),
    }
}

fn small(path: &Path) -> Result<Option<Vec<u8>>> {
    let Some(meta) = ordinary(path, false)? else {
        return Ok(None);
    };
    if meta.len() > MAX_INPUT as u64 {
        return Err("Слишком большой файл параметров или скина 3.x.".into());
    }
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(disk)?
        .take(MAX_INPUT as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(disk)?;
    if bytes.len() as u64 != meta.len() {
        return Err(CHANGED.into());
    }
    Ok(Some(bytes))
}
fn closed(data: &Path) -> Result<()> {
    for suffix in ["-wal", "-shm", "-journal"] {
        if ordinary(&data.join(format!("{DB}{suffix}")), false)?.is_some() {
            return Err(BUSY.into());
        }
    }
    Ok(())
}
fn read_store(data: &Path) -> Result<Connection> {
    let path = data.join(DB);
    if !data.is_absolute()
        || !ordinary(&path, false)?.is_some_and(|m| (100..=1024 * 1024 * 1024).contains(&m.len()))
    {
        return Err(BAD.into());
    }
    closed(data)?;
    // Percent encode actual file-name characters, in particular '?' and '#'.
    // Immutable mode avoids SQLite writing WAL sidecars even on first read.
    let mut url = url::Url::from_file_path(path).map_err(|_| BAD)?;
    if url.host_str().is_some() {
        return Err(BAD.into());
    }
    url.set_query(Some("mode=ro&immutable=1"));
    let c = Connection::open_with_flags(
        url.as_str(),
        OpenFlags::SQLITE_OPEN_READ_ONLY
            | OpenFlags::SQLITE_OPEN_URI
            | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE
            | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(db)?;
    c.execute_batch("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA temp_store=MEMORY;")
        .map_err(db)?;
    if c.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
        .map_err(db)?
        != 0
        || c.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type IN ('view','trigger') OR upper(sql) LIKE 'CREATE VIRTUAL%' OR substr(lower(name),1,7)='pragma_')",[], |r|r.get::<_,bool>(0)).map_err(db)?
        || !table(&c, "profiles")?
        || !table(&c, "settings")?
    {
        return Err(BAD.into());
    }
    let integrity: String = c
        .query_row("PRAGMA quick_check(1)", [], |r| r.get(0))
        .map_err(db)?;
    if integrity != "ok" {
        return Err(BAD.into());
    }
    Ok(c)
}
fn table(c: &Connection, name: &str) -> Result<bool> {
    let object = c
        .query_row(
            "SELECT type FROM pragma_table_list WHERE schema='main' AND name=?1 COLLATE NOCASE",
            [name],
            |r| r.get::<_, String>(0),
        )
        .optional()
        .map_err(db)?;
    match object.as_deref() {
        None => Ok(false),
        Some("table") => Ok(true),
        _ => Err(BAD.into()),
    }
}
fn text(row: &Row<'_>, column: usize, max: usize) -> rusqlite::Result<String> {
    let value = row.get_ref(column)?.as_str()?;
    if value.len() > max {
        return Err(rusqlite::Error::InvalidQuery);
    }
    Ok(value.to_owned())
}
fn key(c: &Connection, name: &str) -> Result<Option<String>> {
    c.query_row("SELECT value FROM settings WHERE key=?1", [name], |r| {
        text(r, 0, 4096)
    })
    .optional()
    .map_err(db)
}
fn id_ok(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

impl Plan {
    pub(super) fn empty(&self) -> bool {
        self.builds.is_empty() && self.settings == 0 && self.textures.is_empty()
    }
    pub(super) fn lock_source(&self, source: &Path) -> Result<Option<File>> {
        let path = source.join("activation-v10/.session/owner.lock");
        if ordinary(&path, false)?.is_none() {
            return Ok(None);
        }
        let f = File::open(path).map_err(disk)?;
        f.try_lock().map_err(|_| BUSY)?;
        Ok(Some(f))
    }
    pub(super) fn ensure_sources(&self, source: &Path) -> Result<()> {
        closed(source)?;
        selection::same_sections(self, source)?;
        for (rel, want) in &self.observed {
            let hash = small(&source.join(rel))?.as_deref().map(bh_skin::digest);
            if &hash != want {
                return Err(CHANGED.into());
            }
        }
        Ok(())
    }
    fn observe(&mut self, source: &Path, rel: PathBuf) -> Result<Option<Vec<u8>>> {
        let bytes = small(&source.join(&rel))?;
        self.observed
            .insert(rel, bytes.as_deref().map(bh_skin::digest));
        Ok(bytes)
    }
    fn set(&mut self, name: &str, value: String) {
        self.changes.insert(name.to_owned(), value);
        self.settings += 1;
    }
}

pub(super) fn inspect(source: &Path, current: &Path) -> Result<Plan> {
    let mut plan = Plan::default();
    let _guard = plan.lock_source(source)?;
    let old = read_store(source)?;
    let dev = read_store(current)?;
    if table(&old, "bh4_legacy_profiles")? || key(&old, "bh4:player")?.is_some() {
        return Err("Для переноса выбери данные 3.x, а не каталог BlockHarbor 4.".into());
    }
    selection::builds(&mut plan, &old, &dev, source, current)?;
    personal::inspect(&mut plan, &old, &dev, source, current)?;
    if !plan.textures.is_empty() || !plan.days.is_empty() || !plan.archives.is_empty() {
        let worlds = plan.archives.iter().filter(|a| a.scope == "world").count();
        plan.notes.push(format!(
            "Скины {} · Копии миров {} · Игровые дни {}",
            plan.textures.len(),
            worlds,
            plan.days.len()
        ));
    }
    closed(source)?;
    Ok(plan)
}

/// Caller owns the unpublished tree. A failure at any point discards the tree.
pub(super) fn apply(plan: &Plan, staging: &Path) -> Result<()> {
    let path = staging.join(DB);
    closed(staging)?;
    ordinary(&path, false)?.ok_or(WRITE)?;
    let mut c = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE
            | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE
            | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(write)?;
    c.execute_batch("PRAGMA trusted_schema=OFF;PRAGMA synchronous=FULL;")
        .map_err(write)?;
    let tx = c.transaction().map_err(write)?;
    tx.execute_batch("CREATE TABLE IF NOT EXISTS bh4_legacy_profiles(origin TEXT PRIMARY KEY, target TEXT NOT NULL UNIQUE);
    CREATE TABLE IF NOT EXISTS play_activity_days(profile TEXT NOT NULL,day TEXT NOT NULL,first_seen INTEGER NOT NULL,PRIMARY KEY(profile,day));
    CREATE TABLE IF NOT EXISTS care_snapshots(id TEXT PRIMARY KEY,pid TEXT NOT NULL,scope TEXT NOT NULL,world TEXT NOT NULL,label TEXT NOT NULL,created REAL NOT NULL,size INTEGER NOT NULL,count INTEGER NOT NULL);").map_err(write)?;
    for b in &plan.builds {
        b.write_summary(staging)?;
        tx.execute(
            "INSERT INTO bh4_legacy_profiles(origin,target) VALUES(?1,?2)",
            params![b.original, b.id],
        )
        .map_err(write)?;
        if b.archived {
            // No fake loader or guest-accessible, unlaunchable profile.
            continue;
        }
        let dest = staging.join(b.destination());
        for kind in ["mods", "resourcepacks", "shaderpacks"] {
            let dir = dest.join(kind);
            ensure_real(&dir)?;
            fs::create_dir_all(&dir).map_err(disk)?;
        }
        let sql = if b.deleted {
            "INSERT INTO deleted_profiles(id,name,version,loader) VALUES(?1,?2,?3,?4)"
        } else {
            "INSERT INTO profiles(id,name,version,loader) VALUES(?1,?2,?3,?4)"
        };
        tx.execute(sql, params![b.id, b.name, b.version, b.loader])
            .map_err(write)?;
        let d = &b.details;
        tx.execute("INSERT INTO build_details(profile,description,group_name,favorite,color) VALUES(?1,?2,?3,?4,?5)",
            params![b.id,d.description,d.group,d.favorite,d.color]).map_err(write)?;
    }
    for (name, value) in &plan.changes {
        tx.execute("INSERT INTO settings (key,value) VALUES (?1,?2) ON CONFLICT(key) DO UPDATE SET value=excluded.value",[name,value]).map_err(write)?;
    }
    {
        let mut stmt = tx
            .prepare("INSERT INTO play_activity_days(profile,day,first_seen) VALUES(?1,?2,?3)")
            .map_err(write)?;
        for (id, day, ts) in &plan.days {
            stmt.execute(params![id, day, ts]).map_err(write)?;
        }
    }
    for a in &plan.archives {
        tx.execute("INSERT INTO care_snapshots(id,pid,scope,world,label,created,size,count) VALUES(?1,?2,?3,?4,?5,?6,?7,?8)",
            params![a.id,a.pid,a.scope,a.world,a.label,a.created,a.size,a.count]).map_err(write)?;
    }
    // Preserve user files in secondary windows but always let the new mirror
    // rebuild its own static mod inventory and stamps on the next launch.
    for (rel, id, slot) in &plan.markers {
        let path = staging.join(rel).join(".blockharbor-run.json");
        ensure_real(&path)?;
        if path.try_exists().map_err(disk)? {
            return Err(WRITE.into());
        }
        crate::atomic_write(
            &path,
            &serde_json::to_vec(
                &json!({"format":"BlockHarborGameRun/4","id":id,"slot":slot,"files":{}}),
            )
            .map_err(|_| WRITE)?,
        )?;
    }
    personal::apply(plan, staging)?;
    tx.commit().map_err(write)
}
