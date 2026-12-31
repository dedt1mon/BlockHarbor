//! Manual, read-only installation check. Do not call the installers or
//! prepare_game here. Even constructing a download context creates directories.
use super::*;
use crate::diagnostics::{Finding, Severity};
use rusqlite::{Connection, OpenFlags, OptionalExtension};

mod files;
#[cfg(test)]
mod tests;

const REINSTALL: &str = "Запусти установку или проверку файлов этой сборки и повтори диагностику.";
const ACCESS: &str = "Закрой игру, проверь права доступа и убедись, что вместо обычных папок и файлов не используются ссылки.";

struct Audit<'a> {
    stop: &'a AtomicBool,
    stage: &'a dyn Fn(&str, u64, u64),
    issues: Vec<Finding>,
    checked: usize,
    buffer: Vec<u8>,
    remaining: u64,
}

impl Audit<'_> {
    fn running(&self) -> Result<()> {
        if self.stop.load(Ordering::Acquire) {
            Err("Диагностика отменена.".into())
        } else {
            Ok(())
        }
    }

    fn note(&mut self, id: &str, level: Severity, title: &str, detail: &str, hint: &str) {
        let mut item = Finding::new(id, level, title, detail, hint);
        item.actions.push("verify".into());
        self.issues.push(item);
    }

    fn repair(&mut self, id: &str, title: &str, detail: &str) {
        self.note(id, Severity::Error, title, detail, REINSTALL);
    }

    fn inspect(&mut self, data: &Path, p: &Profile) -> Result<()> {
        self.running()?;
        (self.stage)("Проверяем запись об установке", 0, 1);
        self.running()?;
        let path = marker(data, p, false);
        let dir = path.parent().expect("installation marker has a parent");
        if !matches!(directory(dir), Ok(true)) {
            self.note(
                "install.instance",
                Severity::Error,
                "Папка сборки недоступна",
                "Не удалось открыть рабочий каталог выбранной сборки.",
                ACCESS,
            );
            return Ok(());
        }
        let folders = [
            "logs",
            "crash-reports",
            "saves",
            "mods",
            "config",
            "resourcepacks",
            "shaderpacks",
        ];
        // The game creates many of these on first use. Absence is fine.
        if folders
            .iter()
            .any(|name| directory(&dir.join(name)).is_err())
            || regular(&dir.join("options.txt")).is_err()
        {
            self.note("install.folders", Severity::Error, "Недоступны данные сборки",
                "Один из каталогов игры или файл настроек имеет неверный тип, перенаправлен или недоступен.", ACCESS);
        }
        let record = regular(&path);
        let saved = load_index(data, &p.id);
        (self.stage)("Проверяем запись об установке", 1, 1);
        self.running()?;
        match record {
            Err(()) => {
                self.note(
                    "install.marker_access",
                    Severity::Error,
                    "Нельзя прочитать отметку установки",
                    "Нет доступа к локальной записи о завершении установки.",
                    ACCESS,
                );
                return Ok(());
            }
            Ok(None) => {
                match saved {
                    Ok(None) => self.note(
                        "install.pending",
                        Severity::Info,
                        "Сборка ещё не установлена",
                        "Проверка Minecraft и Java станет доступна после установки.",
                        "Установи сборку перед первым запуском.",
                    ),
                    Ok(Some(_)) => self.repair(
                        "install.marker_missing",
                        "Нет отметки установки",
                        "Сохранился список файлов, но подтвердить завершение установки нельзя.",
                    ),
                    Err(()) => self.index_unavailable(),
                }
                return Ok(());
            }
            Ok(Some(_)) => {}
        }
        let Some(r) = previous(&path, p).filter(|r| r.complete) else {
            self.repair(
                "install.marker_invalid",
                "Не удалось подтвердить установку",
                "Запись неполная, повреждена или относится к другой версии игры или загрузчика.",
            );
            return Ok(());
        };
        let raw = match saved {
            Err(()) => {
                self.index_unavailable();
                return Ok(());
            }
            Ok(None) => {
                self.note("install.index_missing", Severity::Warning, "Нет контрольных сумм",
                    "Возможно, сборку установили в старой версии лаунчера. Проверить целостность пока нельзя.", REINSTALL);
                return Ok(());
            }
            Ok(Some(bytes)) => bytes,
        };
        let Some(index) = serde_json::from_slice::<Index>(&raw)
            .ok()
            .filter(|index| valid_index(index, &r))
        else {
            self.repair("install.index_invalid", "Индекс запуска не соответствует сборке",
                "В списке файлов обнаружены пропуски, неверные записи или устаревшие параметры установки.");
            return Ok(());
        };
        drop(raw);
        self.running()?;
        let game = data.join("game");
        match directory(&game) {
            Ok(false) => self.repair(
                "install.game_missing",
                "Не найдены файлы игры",
                "После установки пропала общая папка Minecraft и Java.",
            ),
            Err(()) => self.note(
                "install.game_access",
                Severity::Error,
                "Нет доступа к файлам игры",
                "Не удалось открыть общую папку Minecraft и Java.",
                ACCESS,
            ),
            Ok(true) => self.launch_files(&game, &index)?,
        }
        Ok(())
    }

    fn index_unavailable(&mut self) {
        self.note("install.index_access", Severity::Unknown, "Индекс запуска недоступен",
            "Нет доступа к базе сборок или не удалось прочитать список контрольных сумм.",
            "Закрой другие копии лаунчера, проверь доступ к данным BlockHarbor 4 и повтори диагностику.");
    }
}

/// A missing file is distinct from a link, a non-file or a permissions error.
fn regular(path: &Path) -> std::result::Result<Option<u64>, ()> {
    ensure_real(path).map_err(|_| ())?;
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_file() && !linked(&m) && profiles::one_link(path, &m) => Ok(Some(m.len())),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        _ => Err(()),
    }
}

fn directory(path: &Path) -> std::result::Result<bool, ()> {
    ensure_real(path).map_err(|_| ())?;
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_dir() && !linked(&m) => fs::read_dir(path).map(|_| true).map_err(|_| ()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        _ => Err(()),
    }
}

// profiles::open also bootstraps a tree. The diagnostic only reads an existing
// settings row. Bound the raw data in SQLite before allocating it in Rust.
fn load_index(data: &Path, id: &str) -> std::result::Result<Option<Vec<u8>>, ()> {
    let path = data.join("settings.sqlite3");
    if regular(&path)?.is_none() {
        return Ok(None);
    }
    for suffix in ["-journal", "-wal", "-shm"] {
        regular(&data.join(format!("settings.sqlite3{suffix}")))?;
    }
    let db = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY
            | OpenFlags::SQLITE_OPEN_NOFOLLOW
            | OpenFlags::SQLITE_OPEN_PRIVATE_CACHE,
    )
    .map_err(|_| ())?;
    db.busy_timeout(std::time::Duration::from_millis(250))
        .map_err(|_| ())?;
    db.execute_batch("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON;")
        .map_err(|_| ())?;
    db.query_row(
        "SELECT CASE WHEN length(CAST(value AS BLOB)) <= ?2
          THEN CAST(value AS BLOB) ELSE x'' END FROM settings WHERE key=?1",
        (key(id), 16 * 1024 * 1024),
        |row| row.get::<_, Vec<u8>>(0),
    )
    .optional()
    .map_err(|_| ())
}

fn valid_index(index: &Index, r: &Receipt) -> bool {
    let files = &index.files;
    index.receipt == *r
        && (r.loader == "vanilla") == (r.target == r.game)
        && files.len() <= 50_000
        && files.contains_key(&version_json(&r.game))
        && files.contains_key(&version_json(&r.target))
        && files.contains_key(&format!("versions/{0}/{0}.jar", r.game))
        && files.iter().all(|(name, hash)| {
            safe_rel(name)
                && needed(Path::new(name))
                && hash.len() == 64
                && hash
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        })
}

/// A pending profile without either record is distinct from an interrupted
/// installation. Never infer ownership from the contents of a directory.
pub(in crate::manager) fn retained_launch(
    data: &Path,
    p: &Profile,
    path: &Path,
) -> std::result::Result<Option<(String, Vec<String>)>, ()> {
    match (regular(path)?, load_index(data, &p.id)?) {
        (None, None) => Ok(None),
        (Some(_), Some(raw)) => {
            let r = previous(path, p).filter(|r| r.complete).ok_or(())?;
            let index = serde_json::from_slice::<Index>(&raw).map_err(|_| ())?;
            if !valid_index(&index, &r) {
                return Err(());
            }
            let libs = index
                .files
                .into_keys()
                .filter(|name| name.starts_with("libraries/"))
                .collect();
            Ok(Some((r.java, libs)))
        }
        _ => Err(()),
    }
}

pub(in crate::manager) fn check(
    data: &Path,
    p: &Profile,
    stop: &AtomicBool,
    stage: &dyn Fn(&str, u64, u64),
) -> Result<(Vec<Finding>, usize)> {
    if !safe_part(&p.id) || !safe_part(&p.version) {
        return Err("Не удалось определить данные выбранной сборки.".into());
    }
    let mut audit = Audit {
        stop,
        stage,
        issues: Vec::new(),
        checked: 0,
        buffer: vec![0; 128 * 1024],
        remaining: 8 * 1024 * 1024 * 1024,
    };
    audit.inspect(data, p)?;
    audit.running()?;
    Ok((audit.issues, audit.checked))
}
