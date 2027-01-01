//! Only the opt-in Dev4 store. No discovery or writes to previous installations.
pub(crate) mod importing;
use crate::{linked, safe_part, Result};
use rusqlite::{params, Connection, OpenFlags, OptionalExtension, TransactionBehavior};
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Component, Path, PathBuf};
use uuid::Uuid;

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Profile {
    pub id: String,
    pub name: String,
    pub version: String,
    pub loader: String,
    pub loader_version: Option<String>,
    pub favorite: bool,
}

impl Profile {
    // Only the immutable destination and runtime affect a reviewed mod plan.
    // The snapshots and file hashes are still rechecked before it is applied.
    pub(crate) fn same_target(&self, other: &Self) -> bool {
        self.id == other.id
            && self.version == other.version
            && self.loader == other.loader
            && self.loader_version == other.loader_version
    }
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
pub struct State {
    pub profiles: Vec<Profile>,
    pub deleted: Vec<Profile>,
    pub active: String,
    // Omitted when the working build and the Home choice are identical.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub home: Option<String>,
    pub season: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(
    tag = "action",
    rename_all = "camelCase",
    rename_all_fields = "camelCase",
    deny_unknown_fields
)]
pub enum Op {
    Create {
        name: String,
        version: String,
        loader: String,
        loader_version: Option<String>,
        // Only a positive request may enqueue optional mods for a new build.
        #[serde(default)]
        optimize: bool,
    },
    Rename {
        id: String,
        name: String,
        expected: Option<String>,
    },
    Select {
        id: String,
    },
    SelectContext {
        id: String,
    },
    Favorite {
        id: String,
        favorite: bool,
    },
    Delete {
        id: String,
    },
    StarterPreference {
        enabled: bool,
    },
    FavoriteSelected {
        ids: Vec<String>,
        favorite: bool,
    },
    TrashSelected {
        ids: Vec<String>,
    },
    TrashAll {
        ids: Vec<String>,
    },
    Restore {
        id: String,
    },
    Season {
        season: String,
    },
}

const SCHEMA:&str="
CREATE TABLE IF NOT EXISTS profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wardrobe_players(skin TEXT PRIMARY KEY, player INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS deleted_profiles(id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, loader TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS build_errors(id INTEGER PRIMARY KEY, pid TEXT NOT NULL, created REAL NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL, advice TEXT NOT NULL, stage TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS build_errors_by_profile ON build_errors(pid,id);
CREATE TABLE IF NOT EXISTS build_purges(id TEXT PRIMARY KEY, completed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS build_details(profile TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '', group_name TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0, color TEXT NOT NULL DEFAULT 'green', cover TEXT NOT NULL DEFAULT '');";
const ACTIVE: &str = "instances";
const TRASH: &str = "deleted-instances";
const NEW: &str = "bh4:pendingInstance";
const KINDS: [&str; 3] = ["mods", "resourcepacks", "shaderpacks"];
const REDIRECT: &str =
    "Путь сборки перенаправлен или занят посторонним файлом. Изменения остановлены.";
const MISSING: &str = "Сборка не найдена. Обнови список сборок.";
const MOVE_ERROR: &str =
    "Не удалось переместить сборку. Закрой приложения, использующие её файлы, и повтори.";
const FILE_ERROR: &str = "Не удалось открыть папку сборок BlockHarbor. Проверь доступ к диску.";

fn db_error(_: rusqlite::Error) -> String {
    "Не удалось открыть или изменить базу сборок BlockHarbor. Проверь свободное место и доступ к файлам.".into()
}
fn valid_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
}
fn valid_version(v: &str) -> bool {
    !v.is_empty()
        && v.len() <= 150
        && safe_part(v)
        && !v.contains("..")
        && v.as_bytes()[0].is_ascii_alphanumeric()
        && v.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._+ -".contains(&b))
}
// Existing R58 databases and migrations may legitimately contain up to
// 48 characters. Never rewrite a title just because a user upgraded.
pub(crate) fn new_title(name: &str) -> Result<&str> {
    if name.trim().chars().count() > 24 {
        return Err("Название сборки не должно превышать 24 символа.".into());
    }
    title(name)
}
pub(crate) fn title(name: &str) -> Result<&str> {
    if !(1..=48).contains(&name.trim().chars().count())
        || name
            .chars()
            .any(|c| c.is_control() || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))
    {
        return Err("Используй название от 1 до 48 символов без управляющих знаков.".into());
    }
    Ok(name.trim())
}
pub(crate) fn check_settings(version: &str, loader: &str, pin: Option<&str>) -> Result<()> {
    if !matches!(loader, "forge" | "fabric" | "neoforge" | "vanilla")
        || !valid_version(version)
        || pin.is_some_and(|v| loader == "vanilla" || !valid_version(v) || v.contains(' '))
    {
        return Err("Проверь версию Minecraft и выбранный загрузчик.".into());
    }
    Ok(())
}
pub(crate) fn check_season(season: &str) -> Result<()> {
    if matches!(season, "auto" | "winter" | "spring" | "summer" | "autumn") {
        Ok(())
    } else {
        Err("Выбери время года из списка.".into())
    }
}

#[cfg(windows)]
pub(crate) fn one_link(path: &Path, _: &fs::Metadata) -> bool {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION,
    };
    let Ok(f) = fs::File::open(path) else {
        return false;
    };
    let mut info = std::mem::MaybeUninit::<BY_HANDLE_FILE_INFORMATION>::uninit();
    // SAFETY: f owns the live handle for the duration of this synchronous call.
    // The full output struct is initialized by Windows only on success.
    unsafe {
        GetFileInformationByHandle(f.as_raw_handle(), info.as_mut_ptr()) != 0
            && info.assume_init().nNumberOfLinks == 1
    }
}
#[cfg(unix)]
pub(crate) fn one_link(_: &Path, info: &fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    info.nlink() == 1
}
#[cfg(not(any(windows, unix)))]
pub(crate) fn one_link(_: &Path, _: &fs::Metadata) -> bool {
    false
}

/// Refuse junctions as well as symlinks, including dangling links.
fn present(path: &Path, dir: bool) -> Result<bool> {
    let info = match fs::symlink_metadata(path) {
        Ok(value) => value,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(_) => return Err(FILE_ERROR.into()),
    };
    if linked(&info)
        || (dir && !info.is_dir())
        || (!dir && (!info.is_file() || !one_link(path, &info)))
    {
        return Err(REDIRECT.into());
    }
    Ok(true)
}
fn ensure_dir(path: &Path) -> Result<()> {
    if !present(path, true)? {
        match fs::create_dir(path) {
            Ok(()) => {}
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(_) => return Err(FILE_ERROR.into()),
        }
        if !present(path, true)? {
            return Err(FILE_ERROR.into());
        }
    }
    Ok(())
}

pub(crate) fn open(data: &Path) -> Result<Connection> {
    if !data.is_absolute() || data.file_name() != Some(std::ffi::OsStr::new("BlockHarbor-4")) {
        return Err("Для этой сборки нужна отдельная папка BlockHarbor-4.".into());
    }
    let mut current = PathBuf::new();
    for component in data.components() {
        current.push(component);
        match component {
            Component::Normal(name) => {
                let lower = name.to_string_lossy().to_ascii_lowercase();
                if !safe_part(&lower) {
                    return Err(REDIRECT.into());
                }
                if matches!(lower.as_str(), "blockharbor" | "blockharbor-dev") {
                    return Err("Папка старого лаунчера недоступна для записи из BlockHarbor.".into());
                }
                if current != data && !present(&current, true)? {
                    return Err(FILE_ERROR.into());
                }
            }
            Component::RootDir | Component::Prefix(_) => {}
            _ => return Err(REDIRECT.into()),
        }
    }
    ensure_dir(data)?;
    for suffix in ["", "-journal", "-wal", "-shm"] {
        present(&data.join(format!("settings.sqlite3{suffix}")), false)?;
    }
    for dir in [ACTIVE, TRASH] {
        ensure_dir(&data.join(dir))?;
    }
    let db = Connection::open_with_flags(
        data.join("settings.sqlite3"),
        OpenFlags::SQLITE_OPEN_READ_WRITE
            | OpenFlags::SQLITE_OPEN_CREATE
            | OpenFlags::SQLITE_OPEN_NOFOLLOW
            | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE,
    )
    .map_err(db_error)?;
    db.busy_timeout(std::time::Duration::from_secs(5))
        .map_err(db_error)?;
    db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL;")
        .map_err(db_error)?;
    if db
        .query_row("PRAGMA user_version", [], |row| row.get::<_, i64>(0))
        .map_err(db_error)?
        != 0
    {
        return Err(
            "Эта база сборок создана другой версией. Открой её в совместимом лаунчере.".into(),
        );
    }
    Ok(db)
}

pub(crate) fn setting(db: &Connection, key: &str) -> Result<Option<String>> {
    db.query_row("SELECT value FROM settings WHERE key=?1", [key], |r| {
        r.get(0)
    })
    .optional()
    .map_err(db_error)
}
pub(crate) fn set(db: &Connection, key: &str, value: &str) -> Result<()> {
    db.execute(
        "INSERT INTO settings (key,value) VALUES (?1,?2)
         ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        [key, value],
    )
    .map_err(db_error)?;
    Ok(())
}
fn require_active(db: &Connection, id: &str) -> Result<()> {
    if !valid_id(id)
        || !db
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM profiles WHERE id=?1)",
                [id],
                |r| r.get::<_, bool>(0),
            )
            .map_err(db_error)?
    {
        return Err(MISSING.into());
    }
    Ok(())
}

// Both direct creation and imports allocate only inside the final write
// transaction. A name proposed before downloading may already be taken.
fn available_title(tx: &rusqlite::Transaction<'_>, requested: &str) -> Result<String> {
    let requested = new_title(requested)?;
    let mut query = tx
        .prepare("SELECT name FROM profiles UNION ALL SELECT name FROM deleted_profiles")
        .map_err(db_error)?;
    let rows = query
        .query_map([], |row| row.get::<_, String>(0))
        .map_err(db_error)?;
    // Retain the names of restorable instances. SQLite NOCASE handles only
    // ASCII, so compare with the same Unicode keys as archive entries.
    let mut used = std::collections::HashSet::new();
    for row in rows {
        used.insert(crate::archives::key(row.map_err(db_error)?.trim()));
    }
    if !used.contains(&crate::archives::key(requested)) {
        return Ok(requested.to_owned());
    }
    for number in 1..=used.len() + 1 {
        let suffix = format!(" ({number})");
        let prefix: String = requested.chars().take(24 - suffix.len()).collect();
        let candidate = format!("{}{suffix}", prefix.trim_end());
        if !used.contains(&crate::archives::key(&candidate)) {
            return Ok(candidate);
        }
    }
    Err("Не удалось подобрать свободное название сборки.".into())
}

fn create(
    db: &rusqlite::Transaction<'_>,
    data: &Path,
    name: &str,
    version: &str,
    loader: &str,
    pin: Option<&str>,
) -> Result<String> {
    let id = Uuid::new_v4().simple().to_string();
    insert_profile(db, data, &id, name, version, loader, pin)?;
    // Publish the folder creation intent in the same commit as the profile.
    // The caller clears it only when every required folder exists.
    set(db, NEW, &id)?;
    Ok(id)
}

fn insert_profile(
    db: &rusqlite::Transaction<'_>,
    data: &Path,
    id: &str,
    name: &str,
    version: &str,
    loader: &str,
    pin: Option<&str>,
) -> Result<String> {
    let name = available_title(db, name)?;
    check_settings(version, loader, pin)?;
    if !valid_id(id) {
        return Err(MISSING.into());
    }
    if present(&data.join(ACTIVE).join(id), true)? || present(&data.join(TRASH).join(id), true)? {
        return Err("Идентификатор сборки уже занят. Повтори создание.".into());
    }
    db.execute(
        "INSERT INTO profiles(id,name,version,loader) VALUES (?1,?2,?3,?4)",
        [id, name.as_str(), version, loader],
    )
    .map_err(db_error)?;
    if let Some(v) = pin {
        set(db, &format!("bh4:loaderVersion:{id}"), v)?;
    }
    set(db, "active", id)?;
    Ok(name)
}

fn finish_create(db: &Connection, data: &Path) -> Result<()> {
    if let Some(id) = setting(db, NEW)? {
        require_active(db, &id)?;
        let folder = data.join(ACTIVE).join(&id);
        if present(&data.join(TRASH).join(&id), true)? {
            return Err(REDIRECT.into());
        }
        ensure_dir(&folder)?;
        for dir in KINDS {
            ensure_dir(&folder.join(dir))?;
        }
        db.execute("DELETE FROM settings WHERE key=?1", [NEW])
            .map_err(db_error)?;
    }
    Ok(())
}

// The last committed row determines which directory owns the files. If a
// rename succeeded just before rollback or process death, return that folder.
// Never merge two directories, overwrite a target or touch an untracked folder.
fn recover_moves(db: &Connection, data: &Path) -> Result<()> {
    let mut query = db
        .prepare(
            "SELECT id,0 FROM profiles WHERE id NOT IN (SELECT id FROM build_purges)
             UNION ALL
             SELECT id,1 FROM deleted_profiles WHERE id NOT IN (SELECT id FROM build_purges)",
        )
        .map_err(db_error)?;
    let rows = query
        .query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, bool>(1)?)))
        .map_err(db_error)?;
    let mut seen = std::collections::HashSet::new();
    let mut repairs = Vec::new();
    for row in rows {
        let (id, deleted) = row.map_err(db_error)?;
        if !valid_id(&id) || !seen.insert(id.clone()) {
            return Err("Проверь идентификаторы сборок в базе BlockHarbor.".into());
        }
        let (expected, other) = if deleted {
            (TRASH, ACTIVE)
        } else {
            (ACTIVE, TRASH)
        };
        let expected = data.join(expected).join(&id);
        let other = data.join(other).join(&id);
        if !present(&expected, true)? && present(&other, true)? {
            repairs.push((other, expected));
        }
    }
    // Validate the entire set before changing anything. A corrupted database
    // may, for example, list the same ID as both present and deleted.
    for (other, expected) in repairs {
        fs::rename(other, expected).map_err(|_| MOVE_ERROR.to_string())?;
    }
    Ok(())
}

fn change_location(db: &Connection, data: &Path, id: &str, restore: bool) -> Result<()> {
    if !valid_id(id) {
        return Err(MISSING.into());
    }
    let (from, to, insert, remove) = if restore {
        (
            TRASH,
            ACTIVE,
            "INSERT INTO profiles(id,name,version,loader)
             SELECT id,name,version,loader FROM deleted_profiles WHERE id=?1",
            "DELETE FROM deleted_profiles WHERE id=?1",
        )
    } else {
        (
            ACTIVE,
            TRASH,
            "INSERT INTO deleted_profiles(id,name,version,loader)
             SELECT id,name,version,loader FROM profiles WHERE id=?1",
            "DELETE FROM profiles WHERE id=?1",
        )
    };
    if db
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM build_purges WHERE id=?1)",
            [id],
            |r| r.get::<_, bool>(0),
        )
        .map_err(db_error)?
    {
        return Err("Эта сборка помечена для безвозвратного удаления.".into());
    }
    let count = db.execute(insert, [id]).map_err(db_error)?;
    if count == 0 {
        // A caller may retry if the first response was lost.
        let already = db
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM profiles WHERE id=?1),
                        EXISTS(SELECT 1 FROM deleted_profiles WHERE id=?1)",
                [id],
                |r| r.get::<_, bool>(if restore { 0 } else { 1 }),
            )
            .map_err(db_error)?;
        if already {
            return Ok(());
        }
        return Err(MISSING.into());
    }
    db.execute(remove, [id]).map_err(db_error)?;
    let source = data.join(from).join(id);
    let target = data.join(to).join(id);
    if !present(&source, true)? {
        return Err("Папка сборки не найдена. Проверь файлы на диске.".into());
    }
    if present(&target, true)? {
        return Err("В месте назначения уже есть копия. Обе папки сохранены.".into());
    }
    fs::rename(source, target).map_err(|_| MOVE_ERROR.to_string())
}

fn listing(db: &Connection, deleted: bool) -> Result<Vec<Profile>> {
    let table = if deleted {
        "deleted_profiles"
    } else {
        "profiles"
    };
    let order = if deleted {
        "p.rowid DESC"
    } else {
        "COALESCE(d.favorite,0) DESC, p.rowid"
    };
    let mut sql = db
        .prepare(&format!(
            "SELECT p.id,p.name,p.version,p.loader,s.value,COALESCE(d.favorite,0)
        FROM {table} AS p LEFT JOIN build_details d ON d.profile=p.id
        LEFT JOIN settings s ON s.key='bh4:loaderVersion:'||p.id
        WHERE lower(p.loader) <> 'quilt' ORDER BY {order}"
        ))
        .map_err(db_error)?;
    let rows = sql
        .query_map([], |r| {
            Ok(Profile {
                id: r.get(0)?,
                name: r.get(1)?,
                version: r.get(2)?,
                loader: r.get(3)?,
                loader_version: r.get(4)?,
                favorite: r.get(5)?,
            })
        })
        .map_err(db_error)?;
    let mut result = Vec::new();
    for row in rows {
        let profile = row.map_err(db_error)?;
        if !valid_id(&profile.id) {
            return Err(MISSING.into());
        }
        title(&profile.name)?;
        check_settings(
            &profile.version,
            &profile.loader,
            profile.loader_version.as_deref(),
        )?;
        result.push(profile);
    }
    Ok(result)
}
pub(crate) fn storage_snapshot(db: &Connection) -> Result<State> {
    Ok(State {
        profiles: listing(db, false)?,
        deleted: listing(db, true)?,
        active: String::new(),
        home: None,
        season: String::new(),
    })
}
const HOME: &str = "bh4:homeProfile";

fn snapshot(db: &Connection) -> Result<State> {
    let profiles = listing(db, false)?;
    let deleted = listing(db, true)?;
    let mut active = setting(db, "active")?.unwrap_or_default();
    if !profiles.iter().any(|p| p.id == active) {
        let fallback = profiles.first().map_or("", |p| p.id.as_str());
        if active != fallback {
            set(db, "active", fallback)?;
            active = fallback.to_owned();
        }
    }
    // R67.5 had just one id. Adopt it once, then only an explicit picker
    // change or removal of the chosen build can change the Home preference.
    let saved = setting(db, HOME)?;
    let home = match saved.as_deref() {
        None => active.as_str(),
        Some(id) if id == active || profiles.iter().any(|p| p.id == id) => id,
        Some(_) => profiles.first().map_or("", |p| p.id.as_str()),
    };
    if saved.as_deref() != Some(home) {
        set(db, HOME, home)?;
    }
    let home = (home != active).then(|| home.to_owned());
    let season = setting(db, "uiSeason")?.unwrap_or_else(|| "auto".into());
    check_season(&season)?;
    Ok(State {
        profiles,
        deleted,
        active,
        home,
        season,
    })
}

/// Return the checked connection *after* committing the profile transaction.
/// Reuse it for this response only. Never cache it across user operations,
/// migrations, or application restarts.
pub(crate) fn operate(
    data: &Path,
    op: Option<Op>,
    playing: Option<&str>,
) -> Result<(State, Connection, Option<String>)> {
    if playing.is_some() && !matches!(op, Some(Op::Create { .. })) {
        return Err("Сначала выйди из игры.".into());
    }
    let mut db = open(data)?;
    let mut tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(db_error)?;
    tx.execute_batch(SCHEMA).map_err(db_error)?;
    finish_create(&tx, data)?;
    recover_moves(&tx, data)?;
    if setting(&tx, "steamStarterAdded")?.is_none() {
        let empty = tx
            .query_row(
                "SELECT NOT EXISTS(SELECT 1 FROM profiles UNION ALL SELECT 1 FROM deleted_profiles)",
                [],
                |r| r.get::<_, bool>(0),
            )
            .map_err(db_error)?;
        set(&tx, "steamStarterAdded", "1")?;
        if empty {
            create(&tx, data, "Моя сборка", "1.20.1", "forge", None)?;
            tx.commit().map_err(db_error)?;
            tx = db
                .transaction_with_behavior(TransactionBehavior::Immediate)
                .map_err(db_error)?;
            finish_create(&tx, data)?;
        }
    }
    let mut created_id = None;
    if let Some(op) = op {
        // Also migrate before a write that arrives before the first read.
        if matches!(op, Op::SelectContext { .. } | Op::Create { .. }) && setting(&tx, HOME)?.is_none() {
            if let Some(id) = setting(&tx, "active")? {
                set(&tx, HOME, &id)?;
            }
        }
        let all = matches!(op, Op::TrashAll { .. });
        match op {
            Op::Create {
                name,
                version,
                loader,
                loader_version,
                optimize,
            } => {
                // While playing, creating a profile should leave the library
                // on the build the user is browsing, even if another JVM owns A.
                let selected = if let Some(id) = playing {
                    Some(setting(&tx, "active")?.unwrap_or_else(|| id.to_owned()))
                } else {
                    None
                };
                let id = create(
                    &tx,
                    data,
                    &name,
                    &version,
                    &loader,
                    loader_version.as_deref(),
                )?;
                // Only an explicitly created build opts into the one-shot starter set.
                // Imports, migrations, repairs and already installed builds have no such row.
                if matches!(loader.as_str(), "fabric" | "forge" | "neoforge") {
                    // A clean profile must also stay out of legacy Fabric starter repair.
                    let marker = if optimize { "pending" } else { "off" };
                    set(&tx, &format!("bh4:starter:{id}"), marker)?;
                }
                created_id = Some(id);
                // Keep selection atomic even across recovery of the NEW marker.
                if let Some(id) = selected.as_deref() {
                    require_active(&tx, id)?;
                    set(&tx, "active", id)?;
                }
                tx.commit().map_err(db_error)?;
                tx = db
                    .transaction_with_behavior(TransactionBehavior::Immediate)
                    .map_err(db_error)?;
                finish_create(&tx, data)?;
            }
            Op::Select { id } => {
                require_active(&tx, &id)?;
                set(&tx, HOME, &id)?;
                set(&tx, "active", &id)?;
            }
            Op::SelectContext { id } => {
                require_active(&tx, &id)?;
                set(&tx, "active", &id)?;
            }
            Op::Favorite { id, favorite } => {
                require_active(&tx, &id)?;
                tx.execute(
                    "INSERT INTO build_details(profile,favorite) VALUES (?1,?2)
                     ON CONFLICT(profile) DO UPDATE SET favorite=excluded.favorite",
                    params![id, favorite],
                )
                .map_err(db_error)?;
            }
            Op::Rename { id, name, expected } => {
                require_active(&tx, &id)?;
                let name = new_title(&name)?;
                if tx
                    .execute(
                        "UPDATE profiles SET name=?1 WHERE id=?2 AND (?3 IS NULL OR name=?3)",
                        params![name, id, expected],
                    )
                    .map_err(db_error)?
                    != 1
                {
                    return Err("Название изменено в другом окне. Обнови список сборок.".into());
                }
            }
            Op::StarterPreference { enabled } => {
                set(&tx, "bh4:starterEnabled", if enabled { "1" } else { "0" })?;
            }
            Op::FavoriteSelected { ids, favorite } => {
                let mut seen = std::collections::HashSet::new();
                if ids.is_empty() || ids.iter().any(|id| !seen.insert(id)) {
                    return Err(MISSING.into());
                }
                for id in &ids {
                    require_active(&tx, id)?;
                    tx.execute(
                        "INSERT INTO build_details(profile,favorite) VALUES (?1,?2)
                         ON CONFLICT(profile) DO UPDATE SET favorite=excluded.favorite",
                        params![id, favorite],
                    )
                    .map_err(db_error)?;
                }
            }
            Op::TrashSelected { ids } | Op::TrashAll { ids } => {
                // The old command still requires the exact full set. A filtered
                // selection can move only the requested, still-active IDs.
                let current = listing(&tx, false)?;
                let requested: std::collections::HashSet<_> = ids.iter().collect();
                if ids.is_empty()
                    || (all && ids.len() != current.len())
                    || requested.len() != ids.len()
                    || current.iter().filter(|p| requested.contains(&p.id)).count() != ids.len()
                {
                    return Err("Список сборок изменился. Обнови список и попробуй снова.".into());
                }
                for id in &ids {
                    if !present(&data.join(ACTIVE).join(id), true)?
                        || present(&data.join(TRASH).join(id), true)?
                    {
                        return Err(MOVE_ERROR.into());
                    }
                }
                for id in &ids {
                    if let Err(error) = change_location(&tx, data, id, false) {
                        // Reconcile the already moved directories with the last
                        // committed database, also after interrupted I/O.
                        tx.rollback().map_err(db_error)?;
                        let repair = db
                            .transaction_with_behavior(TransactionBehavior::Immediate)
                            .map_err(db_error)?;
                        recover_moves(&repair, data)?;
                        repair.commit().map_err(db_error)?;
                        return Err(error);
                    }
                }
            }
            Op::Delete { id } => change_location(&tx, data, &id, false)?,
            Op::Restore { id } => change_location(&tx, data, &id, true)?,
            Op::Season { season } => {
                check_season(&season)?;
                set(&tx, "uiSeason", &season)?;
            }
        }
    }
    let state = snapshot(&tx)?;
    tx.commit().map_err(db_error)?;
    Ok((state, db, created_id))
}

/// Skip the demo instance only on a fresh migration, never remove a 4.x profile.
pub(crate) fn prepare_upgrade(data: &Path) -> Result<()> {
    let mut db = open(data)?;
    let tx = db.transaction().map_err(db_error)?;
    tx.execute_batch(SCHEMA).map_err(db_error)?;
    set(&tx, "steamStarterAdded", "1")?;
    tx.commit().map_err(db_error)
}

pub fn state(data: &Path) -> Result<State> {
    operate(data, None, None).map(|(state, _, _)| state)
}
pub fn apply(data: &Path, op: Op) -> Result<State> {
    operate(data, Some(op), None).map(|(state, _, _)| state)
}
pub fn get(data: &Path, id: &str) -> Result<Profile> {
    let p = record(data, id)?;
    check_instance(data, &p)?;
    Ok(p)
}

// History and diagnostics stay available when an instance folder has been
// moved externally. All normal operations still go through get().
pub(crate) fn record(data: &Path, id: &str) -> Result<Profile> {
    if !valid_id(id) {
        return Err(MISSING.into());
    }
    state(data)?
        .profiles
        .into_iter()
        .find(|p| p.id == id)
        .ok_or_else(|| MISSING.into())
}
pub(crate) fn check_instance(data: &Path, p: &Profile) -> Result<()> {
    check_instance_id(data, &p.id)
}

// Home is read-only. Replaying all move intents and enumerating the entire
// library under BEGIN IMMEDIATE on every counter refresh disturbed writers.
// The manager runs recovery on startup and before every profile mutation.
pub(crate) fn home(data: &Path, id: &str) -> Result<Connection> {
    read_record(data, id).map(|(db, _)| db)
}

/// Catalog and inventory readers must never replay a writer's directory journal.
pub(crate) fn lookup(data: &Path, id: &str) -> Result<Profile> {
    read_record(data, id).map(|(_, profile)| profile)
}

pub(crate) fn read_record(data: &Path, id: &str) -> Result<(Connection, Profile)> {
    if !valid_id(id) {
        return Err(MISSING.into());
    }
    let db = open(data)?;
    let p = db
        .query_row(
            "SELECT p.name,p.version,p.loader,s.value,COALESCE(d.favorite,0) FROM profiles p
         LEFT JOIN settings s ON s.key='bh4:loaderVersion:'||p.id
         LEFT JOIN build_details d ON d.profile=p.id
         WHERE p.id=?1 AND NOT EXISTS(SELECT 1 FROM deleted_profiles WHERE id=?1)",
            [id],
            |r| {
                Ok(Profile {
                    id: id.into(),
                    name: r.get(0)?,
                    version: r.get(1)?,
                    loader: r.get(2)?,
                    loader_version: r.get(3)?,
                    favorite: r.get(4)?,
                })
            },
        )
        .optional()
        .map_err(db_error)?
        .ok_or(MISSING)?;
    title(&p.name)?;
    check_settings(&p.version, &p.loader, p.loader_version.as_deref())?;
    check_instance_id(data, id)?;
    Ok((db, p))
}
fn check_instance_id(data: &Path, id: &str) -> Result<()> {
    let dir = data.join(ACTIVE).join(id);
    if !present(&dir, true)? {
        return Err("Папка сборки не найдена.".into());
    }
    for kind in KINDS {
        present(&dir.join(kind), true)?;
    }
    Ok(())
}

// Separate keys keep the original Development schema readable across builds.
pub(crate) fn load_key(data: &Path, key: &str) -> Result<Option<String>> {
    setting(&open(data)?, key)
}
pub(crate) fn save_key(data: &Path, key: &str, value: &str) -> Result<()> {
    set(&open(data)?, key, value)
}

#[cfg(test)]
mod tests;
