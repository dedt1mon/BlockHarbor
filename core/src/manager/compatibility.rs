//! Preparation evidence belongs to the build. Manual results belong to a
//! specific version on this computer and never change the support matrix.
use super::Manager;
use crate::{atomic_write, disk, ensure_real, packs::native, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use time::{format_description::well_known::Rfc3339, OffsetDateTime};

const VERSION: &str = env!("CARGO_PKG_VERSION");
const MATRIX: &str = include_str!("../../../docs/testing/matrix.json");
const INVALID: &str = "Не удалось проверить встроенный список версий.";
const CHECKS: &[(&str, &str, &str)] = &[
    ("window", "Окно лаунчера", "Измени масштаб Windows, разверни и восстанови окно. Проверь, что кнопки видны и доступны с клавиатуры."),
    ("local", "Локальная игра", "Создай чистую сборку, зайди в мир с локальным профилем, закрой игру и запусти её снова."),
    ("invite", "Приглашение в Steam", "На двух ПК с разными аккаунтами создай лобби и прими приглашение. Проверь отображение обоих игроков."),
    ("mods", "Синхронизация модов", "На тестовой сборке гостя проверь список отличий, подтверди изменения и сверь моды с хостом."),
    ("network", "Мультиплеер", "Открой мир для сети. Подключись со второго ПК через Steam, перезайди и убедись, что выход закрывает соединение."),
    ("skins", "Скины в лобби", "Смени скин и надень плащ. Проверь у друга, что оба изменения видны в игре. Сними плащ и проверь снова."),
    ("update", "Обновление и откат", "Проверь файлы, переход с предыдущей версии BlockHarbor 4, откат и возврат. Убедись, что сборки остались на месте."),
    ("home", "Главная без скачков", "Выбери сборки с коротким и длинным названием. Пока загружаются счётчики, кнопка «Играть» и плитки остаются на месте."),
    ("library", "Мои сборки", "Найди сборку, добавь в избранное и переименуй по F2. Проверь имя и избранное после перезапуска."),
    ("profile", "Профиль и гардероб", "Измени локальный ник, выбери модель и надень скин. Открой профиль снова и сверь выбор."),
    ("sessions", "Окна Minecraft", "Запусти два окна. Проверь разные папки миров, сворачивание и возврат лаунчера после выхода."),
    ("screenshots", "Скриншоты", "Сделай снимок по F2 в игре. Сохрани копию PNG, удали тестовый снимок и восстанови его."),
    ("setup", "Установка и удаление", "Проверь папку и ярлыки. Удали только программу, установи её снова и сверь список сборок."),
];

#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq, Default)]
#[serde(rename_all = "lowercase")]
pub enum Status {
    #[default]
    Pending,
    Passed,
    Failed,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Overview {},
    Record { id: String, status: Status },
    Export {},
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Row {
    minecraft: String,
    loader: String,
    loader_version: String,
    java: u64,
    prepared: bool,
    mods: bool,
    #[serde(default, skip_serializing)]
    require_optimizer_set: bool,
    note: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Matrix {
    version: String,
    rows: Vec<Row>,
}

fn rows(source: &str) -> Result<Vec<Row>> {
    let m: Matrix = serde_json::from_str(source).map_err(|_| INVALID)?;
    let mut seen = HashSet::new();
    if m.version != VERSION
        || m.rows.is_empty()
        || m.rows.iter().any(|r| {
            !matches!(
                r.loader.as_str(),
                "Vanilla" | "Forge" | "NeoForge" | "Fabric"
            ) || r.minecraft.is_empty()
                || (r.require_optimizer_set
                    && (!r.mods
                        || !r.prepared
                        || !matches!(r.loader.as_str(), "NeoForge" | "Fabric")))
                || !seen.insert((&r.minecraft, &r.loader, &r.loader_version, r.java))
                || (r.prepared
                    && (r.java == 0 || (r.loader != "Vanilla" && r.loader_version.is_empty())))
                || (!r.prepared && r.note.trim().is_empty())
        })
    {
        return Err(INVALID.into());
    }
    Ok(m.rows)
}

#[cfg(windows)]
fn platform() -> String {
    use windows_sys::Win32::System::SystemInformation::{GetVersionExW, OSVERSIONINFOEXW};
    let mut info = OSVERSIONINFOEXW {
        dwOSVersionInfoSize: std::mem::size_of::<OSVERSIONINFOEXW>() as u32,
        ..Default::default()
    };
    // The EX structure starts with OSVERSIONINFOW. The executable manifest
    // opts into version reporting for Windows 10 and 11.
    if unsafe { GetVersionExW((&raw mut info).cast()) } == 0 {
        return "Windows x64".into();
    }
    let build = info.dwBuildNumber;
    let os = match (info.wProductType, info.dwMajorVersion, build) {
        (1, 10, 22000..) => "Windows 11",
        (1, 10, _) => "Windows 10",
        _ => "Windows",
    };
    format!("{os} x64 · {build}")
}
#[cfg(not(windows))]
fn platform() -> String {
    format!("{} · {}", std::env::consts::OS, std::env::consts::ARCH)
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Results {
    version: String,
    platform: String,
    marks: BTreeMap<String, Status>,
}
fn known(id: &str) -> bool {
    CHECKS.iter().any(|(key, _, _)| *key == id)
}
fn local_path(data: &Path) -> PathBuf {
    data.join("testing").join(format!("checks-{VERSION}.json"))
}
fn read_local(file: &Path, os: &str) -> Result<(Results, Option<&'static str>)> {
    let empty = || Results {
        version: VERSION.to_owned(),
        platform: os.to_owned(),
        marks: BTreeMap::new(),
    };
    ensure_real(file)?;
    match fs::symlink_metadata(file) {
        Ok(m) if m.is_file() => (),
        Ok(_) => return Err("Для отметок проверок нужен обычный файл.".into()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok((empty(), None)),
        Err(e) => return Err(disk(e)),
    }
    let mut raw = Vec::new();
    File::open(file)
        .map_err(disk)?
        .take(8193)
        .read_to_end(&mut raw)
        .map_err(disk)?;
    if raw.len() <= 8192 {
        if let Ok(saved) = serde_json::from_slice::<Results>(&raw) {
            if saved.version != VERSION || saved.platform != os {
                return Ok((empty(), None));
            }
            if saved.marks.keys().all(|id| known(id)) {
                return Ok((saved, None));
            }
        }
    }
    Ok((
        empty(),
        Some("Не удалось прочитать старые отметки. Следующая отметка создаст новый список."),
    ))
}

fn overview(results: &Results, warning: Option<&str>) -> Result<Value> {
    let checks: Vec<_> = CHECKS
        .iter()
        .map(|(id, title, hint)| {
            let status = results.marks.get(*id).copied().unwrap_or_default();
            json!({ "id":id, "title":title, "hint":hint, "status":status })
        })
        .collect();
    Ok(
        json!({"format":"BlockHarbor.Compatibility/1", "version":VERSION,
        "platform":results.platform, "scope":"preparation", "preparationSource":"Dev 19", "rows":rows(MATRIX)?,
        "checks":checks, "warning":warning}),
    )
}

#[cfg(windows)]
fn pick(now: OffsetDateTime) -> Result<Option<PathBuf>> {
    native::report_path(&format!(
        "BlockHarbor-compatibility-{}",
        now.unix_timestamp()
    ))
}
#[cfg(not(windows))]
fn pick(_: OffsetDateTime) -> Result<Option<PathBuf>> {
    Ok(std::env::var_os("BH_TEST_COMPAT_SAVE")
        .filter(|p| !p.is_empty())
        .map(PathBuf::from))
}
fn save(data: &Path, dest: &Path, report: &Value) -> Result<()> {
    native::check_output(dest, data, "json")?;
    let mut temp = tempfile::NamedTempFile::new_in(dest.parent().ok_or("Выбери папку отчёта.")?)
        .map_err(disk)?;
    serde_json::to_writer_pretty(&mut temp, report).map_err(|_| "Не удалось записать отчёт.")?;
    temp.write_all(b"\n").map_err(disk)?;
    temp.as_file().sync_all().map_err(disk)?;
    native::check_output(dest, data, "json")?;
    temp.persist_noclobber(dest).map_err(|e| disk(e.error))?;
    Ok(())
}

impl Manager {
    pub fn compatibility(&self, op: Op) -> Result<Value> {
        // Separate from the game job and from user-selected instances. The
        // caller cannot supply a path, free text, a platform or test evidence.
        let _lock = self
            .compatibility_lock
            .try_lock()
            .map_err(|_| "Дождись завершения предыдущей проверки.")?;
        let path = local_path(&self.data);
        let (mut current, mut warning) = read_local(&path, &platform())?;
        if let Op::Record { ref id, status } = op {
            if !known(id) {
                return Err("Выбери проверку из списка.".into());
            }
            if status == Status::Pending {
                current.marks.remove(id);
            } else {
                current.marks.insert(id.clone(), status);
            }
            warning = None;
        }
        let mut view = overview(&current, warning)?;
        match op {
            Op::Record { .. } => {
                atomic_write(
                    &path,
                    &serde_json::to_vec(&current).map_err(|_| "Не удалось сохранить отметку.")?,
                )?;
                Ok(view)
            }
            Op::Overview {} => Ok(view),
            Op::Export {} => {
                let now = OffsetDateTime::now_utc();
                let Some(dest) = pick(now)? else {
                    return Ok(json!({"saved":false}));
                };
                view["exportedAt"] = Value::String(
                    now.format(&Rfc3339)
                        .map_err(|_| "Проверь время на компьютере.")?,
                );
                save(&self.data, &dest, &view)?;
                Ok(json!({"saved":true}))
            }
        }
    }
}

#[cfg(test)]
mod tests;
