//! Only derived findings are persisted. No raw log lines, exception messages,
//! launch arguments, account names, or absolute paths are accepted here.
use super::{Finding, Run, Severity, Source};
use crate::{
    profiles::{self, Profile},
    Result,
};
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use serde::{Deserialize, Serialize};
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

pub(super) const LIMIT: usize = 50;
const DB_ERROR: &str = "Не удалось прочитать или сохранить историю ошибок сборки.";
#[derive(Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Event {
    pub id: String,
    pub created: u64,
    pub exit_code: Option<i32>,
    pub game: String,
    pub loader: String,
    pub stage: String,
    pub sources: Vec<String>,
    pub findings: Vec<Finding>,
}

pub(super) fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}
fn db(data: &Path) -> Result<Connection> {
    // Dev 01–08 already create build_errors. Leave older evidence untouched
    // and only deserialize our versioned, structured entries. Keep user_version
    // unchanged so that earlier Development builds can still open the store.
    let mut db = profiles::open(data)?;
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(|_| DB_ERROR)?;
    let migrated = tx
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM pragma_table_info('build_errors') WHERE name='run_key')",
            [],
            |row| row.get::<_, bool>(0),
        )
        .map_err(|_| DB_ERROR)?;
    if !migrated {
        tx.execute_batch("ALTER TABLE build_errors ADD COLUMN run_key TEXT;")
            .map_err(|_| DB_ERROR)?;
    }
    tx.execute_batch("CREATE UNIQUE INDEX IF NOT EXISTS bh9_run ON build_errors(pid,run_key);")
        .map_err(|_| DB_ERROR)?;
    tx.commit().map_err(|_| DB_ERROR)?;
    Ok(db)
}

pub(crate) fn list(data: &Path, p: &Profile) -> Result<Vec<Event>> {
    read_events(&db(data)?, &p.id)
}

// Home uses its existing read connection. Never take the migration write
// lock or turn a missing pre-diagnostics schema into a failed launch.
pub(crate) fn group_count(db: &Connection, id: &str) -> Option<usize> {
    if !db
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM pragma_table_info('build_errors') WHERE name='run_key')",
            [],
            |row| row.get::<_, bool>(0),
        )
        .ok()?
    {
        return Some(0);
    }
    // Keep the same groups as the Diagnostics list, including repeated runs.
    let groups: std::collections::HashSet<_> = read_events(db, id)
        .ok()?
        .into_iter()
        .flat_map(|event| event.findings)
        .map(|f| (f.id, f.title, f.advice))
        .collect();
    Some(groups.len())
}

fn read_events(db: &Connection, id: &str) -> Result<Vec<Event>> {
    let mut query=db.prepare("SELECT evidence FROM build_errors WHERE pid=?1 AND run_key IS NOT NULL AND length(evidence)<=65536 ORDER BY created DESC,id DESC LIMIT ?2").map_err(|_|DB_ERROR)?;
    let events = query
        .query_map(params![id, LIMIT], |row| row.get::<_, String>(0))
        .map_err(|_| DB_ERROR)?;
    let mut visible = Vec::new();
    for record in events {
        let mut event: Event = serde_json::from_str(&record.map_err(|_| DB_ERROR)?)
            .map_err(|_| DB_ERROR)?;
        // 4.0.8 promoted missing Modrinth tags into launch issues. Do
        // not mutate stored evidence or discard a mixed event's errors.
        event.findings.retain(visible_finding);
        if !event.findings.is_empty() {
            visible.push(event);
        }
    }
    Ok(visible)
}

fn visible_finding(finding: &Finding) -> bool {
    finding.severity == Severity::Error
        || !matches!(finding.id.as_str(), "catalog_game" | "catalog_loader")
}

/// Clear only the records the player actually saw. A fault that arrived
/// since the last render, even at the same timestamp, must be retained.
pub(crate) fn clear(data: &Path, p: &Profile, keys: &[String]) -> Result<usize> {
    if keys.is_empty() || keys.len() > LIMIT || keys.iter().any(|k| k.is_empty() || k.len() > 256) {
        return Err(DB_ERROR.into());
    }
    let mut db = db(data)?;
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(|_| DB_ERROR)?;
    let mut n = 0;
    for key in keys {
        n += tx
            .execute(
                "DELETE FROM build_errors WHERE pid=?1 AND run_key=?2",
                params![p.id, key],
            )
            .map_err(|_| DB_ERROR)?;
    }
    tx.commit().map_err(|_| DB_ERROR)?;
    Ok(n)
}

pub(crate) fn find(data: &Path, p: &Profile, key: &str) -> Result<Option<Event>> {
    let db = db(data)?;
    let value=db.query_row("SELECT evidence FROM build_errors WHERE pid=?1 AND run_key=?2 AND length(evidence)<=65536",
        params![p.id,key],|r|r.get::<_,String>(0)).optional().map_err(|_|DB_ERROR)?;
    value
        .map(|s| serde_json::from_str(&s).map_err(|_| DB_ERROR.to_owned()))
        .transpose()
}

// One current install finding per profile, independent of the historical
// launch records. Never clear another event or let a stale Clear remove a
// newly detected conflict. Called only after a committed mods journal.
pub(crate) fn installed_duplicates(data: &Path, p: &Profile, issues: &[Finding]) -> Result<()> {
    let mut event = Event {
        id: format!("inventory-dupes:{}", uuid::Uuid::new_v4().simple()),
        created: now(),
        exit_code: None,
        game: p.version.clone(),
        loader: p.loader.clone(),
        stage: "install".into(),
        sources: vec!["mods".into()],
        findings: Vec::new(),
    };
    let mut used = serde_json::to_vec(&event).map_err(|_| DB_ERROR)?.len();
    for f in issues.iter().filter(|f| f.id == "duplicate" && f.severity == Severity::Error) {
        let mut row = f.clone();
        row.files.truncate(32);
        let size = serde_json::to_vec(&row).map_err(|_| DB_ERROR)?.len() + 1;
        if used + size > 65536 {
            break;
        }
        used += size;
        event.findings.push(row);
    }
    let mut db = db(data)?;
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate).map_err(|_| DB_ERROR)?;
    tx.execute(
        "DELETE FROM build_errors WHERE pid=?1 AND run_key GLOB 'inventory-dupes:*'",
        [&p.id],
    ).map_err(|_| DB_ERROR)?;
    if !event.findings.is_empty() {
        insert(&tx,p,&event)?;
    }
    tx.commit().map_err(|_| DB_ERROR.to_owned())
}

pub(crate) fn save(data: &Path, p: &Profile, event: &Event) -> Result<()> {
    if event.findings.is_empty() {
        return Ok(());
    }
    let mut db = db(data)?;
    let tx = db
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(|_| DB_ERROR)?;
    insert(&tx, p, event)?;
    tx.execute("DELETE FROM build_errors WHERE id IN (SELECT id FROM build_errors WHERE pid=?1 AND run_key IS NOT NULL ORDER BY created DESC,id DESC LIMIT -1 OFFSET ?2)",
        params![p.id,LIMIT]).map_err(|_|DB_ERROR)?;
    tx.commit().map_err(|_| DB_ERROR.to_owned())
}

fn insert(tx: &Connection, p: &Profile, event: &Event) -> Result<()> {
    let Some(top) = event.findings.first() else {
        return Ok(());
    };
    let json = serde_json::to_string(event).map_err(|_| DB_ERROR)?;
    if json.len() > 65536 {
        return Err(DB_ERROR.into());
    }
    tx.execute(
        "INSERT INTO build_errors(pid,created,category,title,advice,stage,evidence,run_key)
    VALUES(?1,?2,?3,?4,?5,?6,?7,?8) ON CONFLICT(pid,run_key) DO NOTHING",
        params![
            p.id,
            event.created as f64 / 1000.,
            top.id,
            top.title,
            top.advice,
            event.stage,
            json,
            event.id
        ],
    )
    .map_err(|_| DB_ERROR)?;
    Ok(())
}

/// Keep the highest priority findings within the existing event size cap.
/// Repeated launches of an unchanged set must not crowd crashes out of history.
pub(crate) fn mod_conflicts(
    data: &Path,
    p: &Profile,
    fingerprint: &str,
    findings: &[Finding],
) -> Result<()> {
    let mut event = Event {
        id: format!("mods:{}:{}:{}", p.loader, p.version, fingerprint),
        created: now(),
        exit_code: None,
        game: p.version.clone(),
        loader: p.loader.clone(),
        stage: "launch".into(),
        sources: vec!["mods".into()],
        findings: Vec::new(),
    };
    let mut used = serde_json::to_vec(&event).map_err(|_| DB_ERROR)?.len();
    for f in findings.iter().filter(|f| visible_finding(f)) {
        let bytes = serde_json::to_vec(f).map_err(|_| DB_ERROR)?.len() + 1;
        if used + bytes > 65536 {
            break;
        }
        used += bytes;
        event.findings.push(f.clone());
    }
    save(data, p, &event)
}

pub(crate) fn from_run(p: &Profile, run: Run, exit: Option<i32>, findings: Vec<Finding>) -> Event {
    Event {
        id: run.key,
        created: if run.created == 0 { now() } else { run.created },
        exit_code: exit,
        game: p.version.clone(),
        loader: p.loader.clone(),
        stage: "game".into(),
        sources: run
            .logs
            .iter()
            .map(|l| {
                match l.source {
                    Source::Launcher => "Журнал запуска",
                    Source::Latest => "latest.log",
                    Source::Report => "crash-reports",
                    Source::Jvm => "hs_err_pid*.log",
                }
                .into()
            })
            .collect(),
        findings,
    }
}

// Worker failures may contain provider text. Map to our own fixed messages.
fn classify(text: &str) -> Finding {
    let lower = text.to_lowercase();
    let has = |needles: &[&str]| needles.iter().any(|needle| lower.contains(needle));
    let (id, title, advice, action) = if has(&["вернул http 429", "временно ограничил запросы"])
    {
        (
            "network",
            "Источник временно ограничил загрузку",
            "Подожди несколько минут и повтори установку. Уже проверенные файлы сохранятся.",
            "verify",
        )
    } else if has(&["вернул http 404", "вернул http 410"]) {
        (
            "files",
            "У источника нет нужного файла",
            "Проверь доступность выбранной версии и повтори установку позже.",
            "verify",
        )
    } else if has(&["прокси", "proxy"]) {
        (
            "proxy",
            "Не удалось подключиться через прокси",
            "Проверь системный прокси Windows и выбранный режим сети в лаунчере.",
            "settings",
        )
    } else if has(&["tls", "защищённ", "сертификат", "ssl"]) {
        ("tls","Ошибка защищённого соединения","Проверь дату, время и доступ к сети. Повтори загрузку после восстановления соединения.","settings")
    } else if has(&["неверный json", "неверный формат манифеста", "неверные данные файла в манифесте",
        "повреждённый манифест", "не удалось разобрать метаданные", "некорректные метаданные"]) {
        ("metadata", "Источник вернул некорректное описание версии",
         "Обнови список версий и повтори загрузку. Если ошибка повторится, проверь доступность этой версии у источника.", "verify")
    } else if has(&[
        "сети",
        "таймаут", "timed out", "dns", "не удалось подключиться",
        "сеть",
        "соединен",
        "соединён",
        "источник недоступен",
        "скачать",
        "загрузки с",
        "вернул http ",
        "загрузка прервалась",
        "загрузка файла прервалась",
        "размер ответа",
        "подключени",
    ]) {
        (
            "network",
            "Загрузка прервалась",
            "Проверь подключение к интернету и настройки сети. Повтори установку.",
            "settings",
        )
    } else if has(&["вход", "microsoft", "учётн", "токен", "xbox"]) {
        (
            "account",
            "Не удалось подтвердить вход",
            "Открой настройки профиля и войди снова.",
            "settings",
        )
    } else if has(&[
        "места",
        "место на",
        "доступ к папке",
        "доступ к файлу запрещён",
        "ошибка работы с файлами",
        "не удалось заменить файл",
        "доступ к диску",
        "записать",
        "занят",
    ]) {
        ("storage","Не удалось записать файлы","Проверь свободное место и права доступа к папке сборки. Закрой программы, которые используют её файлы.","verify")
    } else if has(&["резервн", "копию мира", "автокоп"]) {
        (
            "backup",
            "Не удалось подготовить копию мира",
            "Закрой другие экземпляры игры и проверь состояние мира и свободное место.",
            "worlds",
        )
    } else if has(&["памяти", "память"]) {
        (
            "memory",
            "Не удалось выделить память",
            "Проверь объём памяти в настройках и закрой лишние программы.",
            "settings",
        )
    } else if has(&["java", "jvm"]) {
        (
            "java",
            "Не удалось подготовить Java",
            "Проверь файлы сборки и установленную версию Java.",
            "verify",
        )
    } else if has(&["загрузчик", "forge", "fabric", "quilt"]) {
        (
            "loader",
            "Ошибка загрузчика",
            "Проверь совместимость загрузчика с версией Minecraft и восстанови файлы.",
            "verify",
        )
    } else if has(&["контрольн", "хеш", "хэш", "файл", "архив", "библиотек"])
    {
        (
            "files",
            "Ошибка файлов сборки",
            "Проверь файлы сборки. Если проверка покажет повреждения, запусти восстановление.",
            "verify",
        )
    } else {
        (
            "unknown",
            "Не удалось завершить операцию",
            "Запусти диагностику сборки и проверь последнее сообщение лаунчера.",
            "verify",
        )
    };
    let mut f = Finding::new(
        format!("build.{id}"),
        if id == "unknown" {
            Severity::Unknown
        } else {
            Severity::Error
        },
        title,
        "",
        advice,
    );
    f.actions.push(action.into());
    f
}
// Distinguish faults of a particular instance from connectivity, storage
// and account problems that need a launcher-wide warning.
pub(crate) fn build_issue(text: &str) -> bool {
    !matches!(
        classify(text).id.as_str(),
        "build.proxy" | "build.tls" | "build.account" | "build.network" | "build.storage" | "build.metadata"
    )
}

/// Keep the exact category and an actionable recovery step. Do not expose
/// addresses, tokens, filenames or raw response bodies in the short message.
pub(crate) fn preparation_error(text: String, stage: &str) -> String {
    let f = worker_finding(&text, stage);
    if matches!(f.id.as_str(), "build.metadata" | "build.network" | "build.tls" | "build.proxy") {
        return [f.title, f.message, f.advice].into_iter()
            .filter(|s| !s.is_empty()).collect::<Vec<_>>().join(" ");
    }
    text
}

// Do not persist a progress label supplied by a worker or extract host names,
// paths, URLs or other strings from a diagnostic. Emit only known literals.
fn worker_finding(text: &str, progress: &str) -> Finding {
    // Ctx::batch prepends the name of the stage and file. That prefix used
    // to make an interrupted JAR, checksum or storage error look like a
    // loader incompatibility. Classify the cause without saving raw text.
    let library = text
        .strip_prefix("Библиотеки загрузчика · ")
        .and_then(|tail| tail.split_once(". "));
    let detail = library.map_or(text, |(_, cause)| cause);
    let mut finding = classify(detail);
    let step = match progress {
        "Описание Minecraft" => "описание Minecraft",
        "Клиент Minecraft" => "клиент Minecraft",
        "Библиотеки Minecraft" => "библиотеки Minecraft",
        "Библиотеки Windows" => "библиотеки Windows",
        "Индекс ресурсов Minecraft" => "индекс ресурсов Minecraft",
        "Ресурсы Minecraft" | "Ресурсы старых версий" => {
            "ресурсы Minecraft"
        }
        "Проверяем совместимость загрузчика"
        | "Проверка версии загрузчика"
        | "Подбор версии загрузчика" => "выбор версии загрузчика",
        "Профиль загрузчика" | "Сохранение профиля загрузчика" => {
            "профиль загрузчика"
        }
        "Контрольные суммы загрузчика" => {
            "проверка контрольных сумм загрузчика"
        }
        "Библиотеки загрузчика" | "Библиотеки Forge" => {
            "библиотеки загрузчика"
        }
        "Получение установщика Forge" | "Получение установщика" => {
            "установщик загрузчика"
        }
        "Сохраняем контрольные суммы" => "проверка установленной сборки",
        "Запускаем Minecraft" => "запуск Minecraft",
        s if s.starts_with("Устанавливаем Java ") || s.starts_with("Проверяем Java ") => {
            "среда Java"
        }
        _ => "",
    };
    if !step.is_empty() {
        finding.message = format!("Этап работы — {step}.");
        if finding.id == "build.unknown" {
            finding.title = format!("Операция прервалась на этапе «{step}»");
        }
    }
    if progress == "Библиотеки загрузчика" || library.is_some() {
        let reason = [
            (
                "Контрольная сумма файла не совпала",
                "Не совпала контрольная сумма файла.",
            ),
            (
                "Сервер указал неверный размер файла",
                "Сервер вернул неверный размер файла.",
            ),
            ("Размер файла превысил ожидаемый", "Файл больше ожидаемого."),
            ("Файл скачан не полностью", "Файл загружен не полностью."),
            ("Загрузка файла прервалась", "Загрузка файла прервалась."),
            (
                "Доступ к файлу запрещён",
                "Windows запретила запись или чтение файла.",
            ),
            (
                "Путь содержит ссылку или точку подключения",
                "Обнаружена ссылка в каталоге библиотеки.",
            ),
        ];
        if let Some((_, label)) = reason.iter().find(|(pattern, _)| detail.contains(pattern)) {
            finding.message = format!("{} {label}", finding.message)
                .trim_start()
                .to_owned();
        }
    }
    for host in [
        "meta.quiltmc.org",
        "maven.quiltmc.org",
        "meta.fabricmc.net",
        "maven.fabricmc.net",
        "libraries.minecraft.net",
        "resources.download.minecraft.net",
        "piston-meta.mojang.com",
        "piston-data.mojang.com",
        "maven.minecraftforge.net",
        "maven.neoforged.net",
    ] {
        if text.contains(host) {
            finding.params.insert("source".into(), host.into());
            break;
        }
    }
    if let Some(code) = text
        .split_once("вернул HTTP ")
        .and_then(|(_, rest)| rest.split_once('.'))
        .and_then(|(code, _)| code.parse::<u16>().ok())
        .filter(|n| (400..=599).contains(n))
    {
        finding.message = format!("{} HTTP {code}.", finding.message)
            .trim_start()
            .to_owned();
    }
    finding
}

#[cfg(test)]
pub(crate) fn failure(data: &Path, p: &Profile, stage: &str, text: &str) -> Result<()> {
    failure_at(data, p, stage, text, "")
}

pub(crate) fn failure_at(
    data: &Path,
    p: &Profile,
    stage: &str,
    text: &str,
    progress: &str,
) -> Result<()> {
    let event = Event {
        id: uuid::Uuid::new_v4().simple().to_string(),
        created: now(),
        exit_code: None,
        game: p.version.clone(),
        loader: p.loader.clone(),
        stage: stage.into(),
        sources: vec!["BlockHarbor".into()],
        findings: vec![worker_finding(text, progress)],
    };
    save(data, p, &event)
}

#[cfg(test)]
mod artifact_tests {
    use super::*;
    #[test]
    fn distinguish_metadata_transport_and_game() {
        let bad = "Источник вернул неверный JSON.";
        assert_eq!(classify(bad).id, "build.metadata");
        assert!(!build_issue(bad));
        assert_eq!(classify("Таймаут при запросе DNS").id, "build.network");
        assert_eq!(classify("Ошибка TLS").id, "build.tls");
        assert_eq!(classify("Неверный формат манифеста Java.").id, "build.metadata");
        let detail = preparation_error(format!("{bad} https://example.invalid/?token=secret"), "");
        assert!(detail.contains("описание версии") && !detail.contains("secret"));
        let crash = "Minecraft завершился с кодом 1";
        assert_eq!(preparation_error(crash.into(), ""), crash);
    }
    #[test]
    fn loader_distinguishes_transfer_integrity_and_storage_without_leaking_text() {
        for (cause, id, marker) in [
            ("Загрузка файла прервалась.", "build.network", "прервалась"),
            (
                "Контрольная сумма файла не совпала.",
                "build.files",
                "контрольная сумма",
            ),
            ("Доступ к файлу запрещён.", "build.storage", "Windows"),
        ] {
            let f = worker_finding(
                &format!("Библиотеки загрузчика · hashed-1.17.1.jar. {cause} SecretCredential"),
                "Библиотеки загрузчика",
            );
            assert_eq!(f.id, id);
            assert!(!f.message.contains("hashed-1.17.1.jar"));
            assert!(f.message.contains(marker));
            assert!(!serde_json::to_string(&f).unwrap().contains("Secret"));
        }
        let p = worker_finding(
            r"Библиотеки загрузчика · C:\Users\Secret\hashed-1.17.1.jar. Сервер указал неверный размер файла.",
            "Библиотеки загрузчика",
        );
        assert!(!p.message.contains(".jar"));
        assert!(!serde_json::to_string(&p).unwrap().contains("Secret"));
    }
}
