//! Classic layout preferences and per-profile calendar. Only the native process
//! monitor can add a day. There is deliberately no IPC operation to mark a game.
use super::Manager;
use crate::{ensure_real, profiles, Result};
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime};
use time::Date;

pub(super) mod launch;
mod theme;
mod theme_file;
pub use theme::Theme;
const MOTION_KEY: &str = "bh684:harbor-motion:1";
use launch::WindowSize;
// Separate record keeps the strict appearance schema readable on rollback.
const SIZE_KEY: &str = "bh21:window:1";
const SHORE_KEY: &str = "bh22:sidebar-shore:1";
// R22 discards the entire colour/font record if even one tone is unknown.
const CONTROL_KEY: &str = "bh23:controls:1";
// Additional action and dashboard colours share this record so earlier
// builds can still read their known controls on rollback.
const CONTROL_TONES: [&str; 40] = [
    "logo",
    "slider",
    "hover",
    "choice",
    "hoverText",
    "choiceText",
    "pressed",
    "pressedText",
    "buttonInk",
    "primaryInk",
    "deleteInk",
    "toggleInk",
    "border",
    "focus",
    "tabIndicator",
    "highlightInk",
    "iconMods",
    "iconShaders",
    "iconResources",
    "iconNotifications",
    "iconMaps",
    "iconDatapacks",
    "iconErrors",
    "sceneBackground",
    "sceneShadow",
    "topBar",
    "topBarIcons",
    "inactiveLabel",
    "coverIcon",
    "starIcon",
    "starFavorite",
    "coopCard",
    "coopInvite",
    "coopOnline",
    "coopOffline",
    "coopError",
    "coopIcon",
    "coopArrow",
    "sceneButton",
    "sceneButtonInk",
];
type ControlColors = std::collections::BTreeMap<String, String>;
const KEY: &str = "bh16:appearance:1";
pub(super) const EXTRA: &str = "bh19:appearance:1";
const WRITE_ERROR: &str = "Не удалось сохранить параметры.";

// Dev 18 rejects unknown fields. Keep its exact schema intact for rollback.
// A single transaction updates the two records and a single snapshot reads them.
#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Extra {
    detail_colors: std::collections::BTreeMap<String, String>,
    font_family: String,
    prism: bool,
    small_scale: bool,
}
const ERR: &str = "История игровых дней временно недоступна.";
const SCHEMA: &str = "CREATE TABLE IF NOT EXISTS play_activity_days(
    profile TEXT NOT NULL, day TEXT NOT NULL, first_seen INTEGER NOT NULL,
    PRIMARY KEY(profile, day));
    CREATE INDEX IF NOT EXISTS play_activity_by_day ON play_activity_days(day,profile)";

// Missing fields identify the old format. Explicit false, "" and {} still
// mean reset; null or a mismatched type is not a valid preference.
fn supplied<'de, T: Deserialize<'de>, D: serde::Deserializer<'de>>(
    d: D,
) -> std::result::Result<Option<T>, D::Error> {
    T::deserialize(d).map(Some)
}

#[derive(Serialize, Deserialize, Default)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Options {
    theme_color: Option<String>,
    surface_color: Option<String>,
    accent_color: Option<String>,
    text_color: Option<String>,
    #[serde(
        default,
        deserialize_with = "supplied",
        skip_serializing_if = "Option::is_none"
    )]
    detail_colors: Option<std::collections::BTreeMap<String, String>>,
    #[serde(
        default,
        deserialize_with = "supplied",
        skip_serializing_if = "Option::is_none"
    )]
    font_family: Option<String>,
    #[serde(
        default,
        deserialize_with = "supplied",
        skip_serializing_if = "Option::is_none"
    )]
    prism: Option<bool>,
    #[serde(
        default,
        deserialize_with = "supplied",
        skip_serializing_if = "Option::is_none"
    )]
    window_size: Option<WindowSize>,
    #[serde(
        default,
        deserialize_with = "supplied",
        skip_serializing_if = "Option::is_none"
    )]
    sidebar_art: Option<bool>,
    #[serde(default, deserialize_with = "supplied", skip_serializing_if = "Option::is_none")]
    harbor_motion: Option<bool>,
    scale: u16,
    reduced: bool,
    language: String,
    // Older builds either omitted the navigation field or stored "expanded".
    #[serde(default, deserialize_with = "supplied")]
    layout: Option<String>,
    minimize: bool,
}
pub(super) const TONES: [&str; 15] = [
    "mainBackground",
    "panel",
    "sidebar",
    "divider",
    "mainText",
    "secondaryText",
    "activeLabel",
    "button",
    "primaryButton",
    "deleteButton",
    "input",
    "toggle",
    "scrollbar",
    "progress",
    "highlight",
];
pub(super) fn valid_font(s: &str) -> bool {
    s.len()<=256 && s.chars().count()<=128 && !s.chars().any(|c|c.is_control() || "\"\\<>;{}@".contains(c) || matches!(c,'\u{200b}'..='\u{200f}'|'\u{2028}'..='\u{202e}'|'\u{2060}'..='\u{206f}'|'\u{feff}'))
}
fn valid_tone(value: &str) -> bool {
    value.len() == 7 && value.starts_with('#') && value[1..].bytes().all(|c| c.is_ascii_hexdigit())
}
const RETIRED_COLORS: [&str; 3] = ["topDivider", "sceneActive", "sceneActiveInk"];

// R71's combined title/icon colour is still useful for icons. Keep explicit
// new values and never turn the retired overrides into global palette colours.
fn migrate_colors(colors: &mut Value) -> bool {
    let Some(map) = colors.as_object_mut() else { return false };
    let mut changed = false;
    if let Some(old) = map.remove("topBarText") {
        map.entry("topBarIcons").or_insert(old);
        changed = true;
    }
    for key in RETIRED_COLORS {
        changed |= map.remove(key).is_some();
    }
    changed
}

fn migrate_appearance(record: &mut Value) -> bool {
    // R63.3–R67.2 stored the optional tab fill separately from its colour.
    let mut changed = record.as_object_mut().and_then(|o| o.remove("tabFill")).is_some();
    if let Some(colors) = record.get_mut("detailColors") {
        changed |= colors.as_object_mut().and_then(|o| o.remove("activeTab")).is_some();
        changed |= migrate_colors(colors);
    }
    changed
}

fn stored_appearance<T: serde::de::DeserializeOwned>(
    raw: &str,
    migrate: fn(&mut Value) -> bool,
) -> Option<(T, bool)> {
    // Keep the steady-state startup path a single typed deserialization.
    if !raw.contains('\\')
        && !raw.contains("tabFill")
        && !raw.contains("activeTab")
        && !raw.contains("topBarText")
        && !RETIRED_COLORS.iter().any(|key| raw.contains(*key))
    {
        return serde_json::from_str(raw).ok().map(|value| (value, false));
    }
    let mut record = serde_json::from_str(raw).ok()?;
    let changed = migrate(&mut record);
    serde_json::from_value(record).ok().map(|value| (value, changed))
}

fn incoming_appearance<'de, D: serde::Deserializer<'de>>(
    d: D,
) -> std::result::Result<Options, D::Error> {
    let mut raw = Value::deserialize(d)?;
    migrate_appearance(&mut raw);
    serde_json::from_value(raw).map_err(serde::de::Error::custom)
}

fn forget_tab_switch(tx: &Connection) -> Result<()> {
    const RETIRED_KEY: &str = "bh633:tab-fill:1";
    if profiles::setting(tx, RETIRED_KEY)?.is_some() {
        tx.execute("DELETE FROM settings WHERE key=?1", [RETIRED_KEY])
            .map_err(|_| WRITE_ERROR)?;
    }
    Ok(())
}

fn valid_scale(scale: u16) -> bool {
    matches!(scale, 85 | 90 | 100 | 110 | 120 | 130 | 150)
}

impl Options {
    fn legacy_base_only(&self) -> bool {
        self.layout.as_deref() != Some("classic")
            && self.detail_colors.is_none()
            && self.font_family.is_none()
            && self.prism.is_none()
            && self.scale != 85
    }

    fn normalize_layout(&mut self) -> bool {
        if matches!(self.layout.as_deref(), None | Some("expanded")) {
            self.layout = Some("classic".into());
            return true;
        }
        false
    }

    pub(super) fn records(mut self) -> Result<(String, String)> {
        self.normalize_layout();
        if !self.valid() {
            return Err("Проверь параметры оформления.".into());
        }
        self.window_size = None;
        self.sidebar_art = None;
        self.harbor_motion = None;
        let extra = Extra {
            detail_colors: self.detail_colors.take().unwrap_or_default(),
            font_family: self.font_family.take().unwrap_or_default(),
            prism: self.prism.take().unwrap_or_default(),
            small_scale: self.scale == 85,
        };
        if extra.small_scale {
            self.scale = 90
        }
        Ok((
            serde_json::to_string(&self).map_err(|_| WRITE_ERROR)?,
            serde_json::to_string(&extra).map_err(|_| WRITE_ERROR)?,
        ))
    }
    fn read(path: &Path) -> Result<Option<Self>> {
        let db = profiles::open(path)?;
        let tx = db.unchecked_transaction().map_err(|_| WRITE_ERROR)?;
        let value = Self::read_tx(&tx)?;
        tx.commit().map_err(|_| WRITE_ERROR)?;
        Ok(value)
    }

    fn read_tx(tx: &Connection) -> Result<Option<Self>> {
        let Some((mut value, retired)) =
            profiles::setting(tx, KEY)?.and_then(|s| stored_appearance::<Self>(&s, migrate_appearance))
        else {
            return Ok(None);
        };
        let changed = value.normalize_layout() || retired;
        if !value.valid() {
            return Ok(None);
        }
        if changed {
            // Migrate only the base record, before merging the separate font,
            // colours and 85% scale flag. Keep the old 90% fallback on disk.
            let base = serde_json::to_string(&value).map_err(|_| WRITE_ERROR)?;
            profiles::set(tx, KEY, &base)?;
        }
        if let Some((extra, changed)) =
            profiles::setting(tx, EXTRA)?.and_then(|s| stored_appearance::<Extra>(&s, migrate_appearance))
        {
            let cleaned = changed.then(|| serde_json::to_string(&extra)).transpose().map_err(|_| WRITE_ERROR)?;
            let old_scale = value.scale;
            if extra.small_scale && old_scale == 90 {
                value.scale = 85;
            }
            value.detail_colors = (!extra.detail_colors.is_empty()).then_some(extra.detail_colors);
            value.font_family = (!extra.font_family.is_empty()).then_some(extra.font_family);
            value.prism = extra.prism.then_some(true);
            if !value.valid() {
                value.detail_colors = None;
                value.font_family = None;
                value.prism = None;
                value.scale = old_scale;
            } else if let Some(record) = cleaned {
                profiles::set(tx, EXTRA, &record)?;
            }
        }
        if let Some((controls, changed)) = profiles::setting(tx, CONTROL_KEY)?
            .and_then(|s| stored_appearance::<ControlColors>(&s, migrate_colors))
        {
            if changed {
                let clean = serde_json::to_string(&controls).map_err(|_| WRITE_ERROR)?;
                profiles::set(tx, CONTROL_KEY, &clean)?;
            }
            for (key, color) in controls {
                if CONTROL_TONES.contains(&key.as_str()) && valid_tone(&color) {
                    value
                        .detail_colors
                        .get_or_insert_with(Default::default)
                        .insert(key, color);
                }
            }
        }
        forget_tab_switch(tx)?;
        value.sidebar_art = profiles::setting(tx, SHORE_KEY)?.and_then(|s| s.parse().ok());
        value.window_size = profiles::setting(tx, SIZE_KEY)?
            .and_then(|s| serde_json::from_str::<WindowSize>(&s).ok())
            .filter(|size| size.valid());
        value.harbor_motion = profiles::setting(tx, MOTION_KEY)?.and_then(|s| s.parse().ok());
        Ok(Some(value))
    }

    pub(super) fn valid(&self) -> bool {
        self.window_size.is_none_or(WindowSize::valid)
            && self.font_family.as_deref().is_none_or(valid_font)
            && self.detail_colors.iter().flatten().all(|(k, v)| {
                (TONES.contains(&k.as_str()) || CONTROL_TONES.contains(&k.as_str()))
                    && valid_tone(v)
            })
            && valid_scale(self.scale)
            && matches!(
                self.language.as_str(),
                "ru" | "en" | "de" | "es" | "fr" | "pt-BR" | "pl" | "zh-Hans" | "ja" | "ar"
            )
            && self.layout.as_deref() == Some("classic")
            && [
                &self.theme_color,
                &self.surface_color,
                &self.accent_color,
                &self.text_color,
            ]
            .into_iter()
            .flatten()
            .all(|c| {
                c.len() == 7 && c.starts_with('#') && c[1..].bytes().all(|b| b.is_ascii_hexdigit())
            })
    }
}
// The import writes the season and all appearance records in the same transaction.
fn write_options(tx: &Connection, mut value: Options) -> Result<()> {
    let keep_extra = value.legacy_base_only();
    let window = value.window_size;
    let shore = value.sidebar_art;
    let motion = value.harbor_motion;
    let mut controls = ControlColors::new();
    if let Some(colors) = &mut value.detail_colors {
        // An R23 renderer may still submit its old override.
        // mainText is authoritative, including its seasonal default.
        colors.remove("details");
        for key in CONTROL_TONES {
            if let Some(color) = colors.remove(key) {
                if !valid_tone(&color) {
                    return Err("Проверь параметры оформления.".into());
                }
                controls.insert(key.to_owned(), color);
            }
        }
    }
    let (base, extra) = value.records()?;
    profiles::set(tx, KEY, &base)?;
    forget_tab_switch(tx)?;
    if let Some(show) = shore {
        profiles::set(tx, SHORE_KEY, if show { "true" } else { "false" })?;
    }
    if let Some(enabled) = motion {
        profiles::set(tx, MOTION_KEY, if enabled { "true" } else { "false" })?;
    }
    if let Some(size) = window {
        profiles::set(
            tx,
            SIZE_KEY,
            &serde_json::to_string(&size).map_err(|_| WRITE_ERROR)?,
        )?;
    }
    if !keep_extra || profiles::setting(tx, EXTRA)?.is_none() {
        profiles::set(tx, EXTRA, &extra)?;
        profiles::set(
            tx,
            CONTROL_KEY,
            &serde_json::to_string(&controls).map_err(|_| WRITE_ERROR)?,
        )?;
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Transfers {},
    ClearTransfers {},
    Preferences {},
    ExportTheme { theme: Theme },
    OpenTheme {},
    ApplyTheme { theme: Theme, language: String },
    Save { #[serde(deserialize_with = "incoming_appearance")] value: Options },
    Home { id: String },
}

#[cfg(windows)]
fn today() -> Date {
    use windows_sys::Win32::{Foundation::SYSTEMTIME, System::SystemInformation::GetLocalTime};
    let mut t = SYSTEMTIME::default();
    // SAFETY: the OS writes a local calendar timestamp into this owned struct.
    unsafe { GetLocalTime(&mut t) };
    if let Some(d) = time::Month::try_from(t.wMonth as u8)
        .ok()
        .and_then(|m| Date::from_calendar_date(t.wYear as i32, m, t.wDay as u8).ok())
    {
        return d;
    }
    time::OffsetDateTime::now_utc().date()
}
#[cfg(not(windows))]
fn today() -> Date {
    time::OffsetDateTime::now_utc().date()
}

fn record(data: &Path, id: &str, date: Date) -> Result<()> {
    let db = profiles::open(data)?;
    // Monitoring should never wait for the full interactive database timeout.
    db.busy_timeout(Duration::from_millis(50))
        .map_err(|_| ERR)?;
    db.execute_batch(SCHEMA).map_err(|_| ERR)?;
    let now = time::OffsetDateTime::now_utc().unix_timestamp();
    db.execute(
        "INSERT OR IGNORE INTO play_activity_days(profile,day,first_seen)
        SELECT id,?2,?3 FROM profiles WHERE id=?1",
        params![id, date.to_string(), now],
    )
    .map_err(|_| ERR)?;
    Ok(())
}
fn flame(days: u32) -> Option<&'static str> {
    match days {
        100.. => Some("green"),
        75.. => Some("purple"),
        50.. => Some("blue"),
        25.. => Some("red"),
        10.. => Some("orange"),
        _ => None,
    }
}
const WINDOW: usize = 20;
fn activity(db: &Connection, id: &str, today: Date) -> Result<Value> {
    let tx = db.unchecked_transaction().map_err(|_| ERR)?;
    let mut total = 0u32;
    let mut streak = 0u32;
    let mut days = Vec::with_capacity(WINDOW);
    let mut calendar = (0..WINDOW)
        .rev()
        .map(|n| {
            let day = (today - time::Duration::days(n as i64)).to_string();
            (day, false, false)
        })
        .collect::<Vec<_>>();
    let exists: bool = tx.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='play_activity_days')",
        [], |r|r.get(0)
    ).map_err(|_|ERR)?;
    if exists {
        let date = today.to_string();
        // Keep only the display window in memory. Long histories are counted
        // in SQLite and the streak scan stops at the very first gap.
        total = tx.query_row(
            "SELECT count(*) FROM (SELECT 1 FROM play_activity_days WHERE profile=?1 AND day<=?2 LIMIT 100000)",
            params![id,date], |r|r.get(0)
        ).map_err(|_|ERR)?;
        let mut recent = tx
            .prepare(
                "SELECT day, MAX(profile=?1), MAX(profile<>?1) FROM play_activity_days
             WHERE day BETWEEN ?2 AND ?3
             AND EXISTS (SELECT 1 FROM profiles p WHERE p.id=profile)
             GROUP BY day LIMIT 21",
            )
            .map_err(|_| ERR)?;
        let mut rows = recent
            .query(params![id, calendar[0].0, date])
            .map_err(|_| ERR)?;
        while let Some(row) = rows.next().map_err(|_| ERR)? {
            let when: String = row.get(0).map_err(|_| ERR)?;
            if let Some((_, played, other)) = calendar.iter_mut().find(|(day, _, _)| *day == when) {
                *played = row.get(1).map_err(|_| ERR)?;
                *other = row.get(2).map_err(|_| ERR)?;
            }
        }
        let mut cursor = if calendar[WINDOW - 1].1 {
            today
        } else {
            today.previous_day().ok_or(ERR)?
        };
        let mut history = tx.prepare(
            "SELECT day FROM play_activity_days WHERE profile=?1 AND day<=?2 ORDER BY day DESC LIMIT 100000"
        ).map_err(|_|ERR)?;
        let mut records = history.query(params![id, date]).map_err(|_| ERR)?;
        while let Some(row) = records.next().map_err(|_| ERR)? {
            if row.get::<_, String>(0).map_err(|_| ERR)? != cursor.to_string() {
                break;
            }
            streak += 1;
            let Some(prev) = cursor.previous_day() else {
                break;
            };
            cursor = prev;
        }
    }
    tx.commit().map_err(|_| ERR)?;
    for (date, played, other) in calendar {
        days.push(json!({"date":date,"played":played,"other":other}));
    }
    Ok(json!({"totalDays":total,"streakDays":streak,"days":days,"flame":flame(streak)}))
}

// A session samples the clock only when its existing native monitor verifies
// that the game is still alive. This also covers restored and secondary windows.
#[derive(Default)]
pub(super) struct GameDay {
    recorded: Option<Date>,
    retry: Option<(Date, Instant)>,
}
impl GameDay {
    pub(super) fn alive(&mut self, manager: &Manager, id: &str) {
        self.sample(today(), Instant::now(), |date| {
            record(&manager.data, id, date)
        });
    }
    fn sample(&mut self, day: Date, now: Instant, write: impl FnOnce(Date) -> Result<()>) {
        if self.recorded == Some(day)
            || self
                .retry
                .is_some_and(|(date, after)| day == date && now < after)
        {
            return;
        }
        if write(day).is_ok() {
            self.recorded = Some(day);
            self.retry = None;
        } else {
            self.retry = Some((day, now + Duration::from_secs(2)));
        }
    }
}

fn strip_ascii_suffix<'a>(name: &'a [u8], suffix: &[u8]) -> Option<&'a [u8]> {
    let split = name.len().checked_sub(suffix.len())?;
    name[split..]
        .eq_ignore_ascii_case(suffix)
        .then_some(&name[..split])
}
fn count(dir: &Path, ext: &[u8]) -> Option<usize> {
    let mut total = 0;
    for (n, item) in fs::read_dir(dir).ok()?.enumerate() {
        if n >= 20000 {
            return None;
        }
        let entry = item.ok()?;
        let name = entry.file_name();
        // ASCII extensions can be matched directly even in a Unicode filename.
        let name = name.as_encoded_bytes();
        let base = strip_ascii_suffix(name, b".disabled").unwrap_or(name);
        let matches = strip_ascii_suffix(base, ext).is_some();
        let folder = ext == b".zip" && !base.starts_with(b".");
        if !matches && !folder {
            continue;
        }
        let kind = entry.file_type().ok()?;
        if (matches && kind.is_file()) || (folder && kind.is_dir()) {
            // Match mods::scan::snapshot. The invite and skin adapters belong
            // to the running game. Same-name user JARs still count.
            if ext == b".jar" && crate::manager::render::managed(&entry.path()) {
                continue;
            }
            total += 1;
        }
    }
    Some(total)
}

// Bounded to the three folders of one profile. Never use cached counts to
// decide what can be installed, deleted or launched. They are UI hints only.
const MAX_AGE: Duration = Duration::from_secs(3);
#[derive(Default)]
pub(super) struct Cache {
    id: String,
    entries: [Option<Snapshot>; 3],
}
struct Snapshot {
    modified: SystemTime,
    checked: Instant,
    count: usize,
}
fn stamp(dir: &Path) -> Option<SystemTime> {
    let info = fs::symlink_metadata(dir).ok()?;
    if !info.is_dir() || crate::linked(&info) {
        return None;
    }
    info.modified().ok()
}
fn cached(dir: &Path, ext: &[u8], slot: &mut Option<Snapshot>) -> Option<usize> {
    ensure_real(dir).ok()?;
    if !dir.try_exists().ok()? {
        *slot = None;
        return Some(0);
    }
    for _ in 0..2 {
        let Some(modified) = stamp(dir) else {
            *slot = None;
            return None;
        };
        if let Some(c) = slot
            .as_ref()
            .filter(|s| s.modified == modified && s.checked.elapsed() < MAX_AGE)
        {
            return Some(c.count);
        }
        *slot = None;
        let n = count(dir, ext)?;
        if stamp(dir) == Some(modified) {
            *slot = Some(Snapshot {
                modified,
                checked: Instant::now(),
                count: n,
            });
            return Some(n);
        }
        // A writer raced the scan. Retry once, then return an unavailable
        // counter rather than publishing a partial result as a valid one.
    }
    None
}
impl Manager {
    pub(super) fn invalidate_home_files(&self, id: &str) {
        let mut cache = self.home_cache.lock().unwrap_or_else(|e| e.into_inner());
        if cache.id == id {
            *cache = Cache::default();
        }
    }
    // An in-place change to an adapter can change its ownership without
    // changing the directory mtime. Drop only a stale mod counter.
    pub(super) fn reconcile_mod_count(&self, id: &str, count: usize) {
        let mut cache = self.home_cache.lock().unwrap_or_else(|e| e.into_inner());
        if cache.id == id && cache.entries[0].as_ref().is_some_and(|s| s.count != count) {
            cache.entries[0] = None;
        }
    }
    fn counts(&self, id: &str) -> Value {
        let dir = self.data.join("instances").join(id);
        let (maps, datapacks) = crate::worlds::home_counts(&dir);
        let mut cache = self.home_cache.lock().unwrap_or_else(|e| e.into_inner());
        if cache.id != id {
            *cache = Cache {
                id: id.to_owned(),
                ..Default::default()
            };
        }
        json!({
            "maps":maps,
            "datapacks":datapacks,
            "mods":cached(&dir.join("mods"),b".jar",&mut cache.entries[0]),
            "shaderpacks":cached(&dir.join("shaderpacks"),b".zip",&mut cache.entries[1]),
            "resourcepacks":cached(&dir.join("resourcepacks"),b".zip",&mut cache.entries[2])
        })
    }
    pub fn hub(&self, op: Op) -> Result<Value> {
        match op {
            Op::Transfers {} => Ok(json!(self.transfers.snapshot())),
            Op::ClearTransfers {} => {
                self.transfers.clear();
                Ok(json!(self.transfers.snapshot()))
            }
            Op::Preferences {} => Ok(json!(Options::read(&self.data)?)),
            Op::ExportTheme { theme } => {
                Ok(json!(theme_file::save(&self.data, &theme.encode()?)?))
            }
            Op::OpenTheme {} => match theme_file::open()? {
                Some(bytes) => Ok(json!(Theme::decode(&bytes)?)),
                None => Ok(Value::Null),
            },
            Op::ApplyTheme { theme, language } => theme.apply(&self.data, language),
            Op::Save { value } => {
                let db = profiles::open(&self.data)?;
                let tx = db.unchecked_transaction().map_err(|_| WRITE_ERROR)?;
                write_options(&tx, value)?;
                tx.commit().map_err(|_| WRITE_ERROR)?;
                Ok(json!(true))
            }
            Op::Home { id } => {
                let db = profiles::home(&self.data, &id)?;
                let days = activity(&db, &id, today()).ok();
                let diagnostics = crate::diagnostics::history::group_count(&db, &id);
                drop(db);
                let mut counts = self.counts(&id);
                counts["diagnostics"] = json!(diagnostics);
                Ok(json!({"id":id,"activity":days,"counts":counts}))
            }
        }
    }
    /// Both settings come from the same SQLite snapshot before the HWND is created.
    pub fn startup_icon(&self) -> Result<(String, Option<u32>)> {
        let db = profiles::open(&self.data)?;
        let tx = db.unchecked_transaction().map_err(|_| WRITE_ERROR)?;
        let season = profiles::setting(&tx, "uiSeason")?.unwrap_or_default();
        let rgb = profiles::setting(&tx, CONTROL_KEY)?
            .and_then(|s| stored_appearance::<ControlColors>(&s, migrate_colors))
            .and_then(|(colors, _)| crate::seasonal::color::parse(colors.get("logo")?));
        Ok((season, rgb))
    }
    pub fn can_uninstall(&self) -> bool {
        let job = self.job();
        !job.playing && !job.running && !self.bridge().in_room()
    }
    fn check_local_update(&self) -> Result<bool> {
        Ok(self.with_update_idle(|runtime| runtime.check_idle(&self.data))?.is_some())
    }
    // Keep the same order as maintenance and never block a UI operation
    // waiting on Steam. Only short journal transitions run under these guards.
    fn with_update_idle<T>(
        &self, f: impl FnOnce(&mut crate::maintenance::Runtime) -> Result<T>,
    ) -> Result<Option<T>> {
        let Ok(_read) = self.user_access() else { return Ok(None) };
        let Ok(mut runtime) = self.maintenance.try_lock() else { return Ok(None) };
        let Ok(progress) = self.job.try_lock() else { return Ok(None) };
        if progress.playing || progress.running { return Ok(None); }
        let Ok(rooms) = self.coop.try_lock() else { return Ok(None) };
        if rooms.in_room() { return Ok(None); }
        drop(rooms);
        f(&mut runtime).map(Some)
    }

    fn check_online_update(
        &self,
        poll: &mut crate::maintenance::online::Poll,
        cached: &mut Option<crate::maintenance::online::Installed>,
        downloading: &dyn Fn(&str),
        ready: &dyn Fn(&str),
    ) -> Result<Duration> {
        use crate::maintenance::online::INTERVAL;
        const RETRY_IDLE: Duration = Duration::from_secs(5);
        let idle = self.check_local_update()?;
        let (pending, enabled) = {
            let Ok(_read) = self.user_access() else { return Ok(RETRY_IDLE) };
            let Ok(runtime) = self.maintenance.try_lock() else { return Ok(RETRY_IDLE) };
            (runtime.online_pending(&self.data)?, runtime.online_enabled(&self.data)?)
        };
        if !enabled {
            if cached.take().is_some() { downloading(""); }
            poll.wake();
            if let Some(version) = pending {
                // The desktop rechecks idleness under its exclusive gate. Retry
                // if an operation started between this snapshot and handoff.
                if idle { ready(&version); }
                return Ok(RETRY_IDLE);
            }
            return Ok(INTERVAL);
        }
        if cached.is_none() {
            // Even during play the small feed can be checked. A cached offer
            // waits without issuing another request on every idle retry.
            if !poll.delay().is_zero() {
                if !poll.has_offer() { return Ok(poll.delay()); }
                if !idle { return Ok(RETRY_IDLE); }
            }
            let mode = {
                let Ok(_read) = self.user_access() else { return Ok(RETRY_IDLE) };
                crate::auth::network(&self.data)?
            };
            let Some(version) = poll.check(mode)? else { return Ok(poll.delay()) };
            if self.with_update_idle(|r| r.online_enabled(&self.data))? != Some(true) {
                return Ok(RETRY_IDLE);
            }
            downloading(version);
            let download = poll.download(mode)?;
            let _read = self.user_access()?;
            let enabled = self.maintenance.lock().map_err(|_| WRITE_ERROR)?.online_enabled(&self.data)?;
            if !enabled {
                drop(_read);
                downloading("");
                poll.wake();
                return Ok(INTERVAL);
            }
            // Extract only into the immutable, unreferenced version directory.
            // A game started mid-transfer must delay activation, not cause a
            // second download or keep an entire signed package in memory.
            *cached = Some(download.install(&self.data)?);
        }
        if let Some(download) = cached.as_ref() {
            let Some(staged) = self.with_update_idle(|r| r.commit_online(&self.data, download))?
                else { return Ok(RETRY_IDLE) };
            *cached = None;
            if let Some(version) = staged {
                ready(&version);
            } else {
                downloading("");
            }
        }
        Ok(RETRY_IDLE)
    }

    pub fn observe_desktop(self: &Arc<Self>) {
        self.observe_updates(|_| {}, |_| {}, |_,_,_,_| {});
    }

    /// Runs after the window has been acknowledged. Callbacks run on the
    /// updater thread. Progress sinks must only enqueue events. An empty version clears a failed
    /// download indication. The same ready version may be offered again.
    pub fn observe_updates(
        self: &Arc<Self>,
        downloading: impl Fn(&str) + Send + 'static,
        ready: impl Fn(&str) + Send + 'static,
        progress: impl Fn(&str,u64,u64,&str) + Send + 'static,
    ) {
        let weak = Arc::downgrade(self);
        let _ = std::thread::Builder::new()
            .name("bh-update".into())
            .spawn(move || {
                use std::sync::mpsc::{sync_channel, RecvTimeoutError};
                let Some(manager) = weak.upgrade() else { return };
                let (send, changes) = sync_channel(1);
                if manager.updater.set(send).is_err() { return }
                drop(manager);
                crate::maintenance::reporting(progress);
                let mut poll = crate::maintenance::online::Poll::default();
                let mut cached = None;
                // Let the webview finish mounting the notification listener.
                let mut delay = Duration::from_millis(1200);
                loop {
                    // Coalesce preference changes, including those made while a
                    // request was in flight. Never bypass GitHub's Retry-After.
                    match changes.recv_timeout(delay) {
                        Ok(()) => poll.wake(),
                        Err(RecvTimeoutError::Timeout) => (),
                        Err(RecvTimeoutError::Disconnected) => break,
                    }
                    let Some(m) = weak.upgrade() else { break };
                    delay = match m.check_online_update(&mut poll, &mut cached, &downloading, &ready) {
                        Ok(delay) => delay,
                        Err(error) => {
                            crate::maintenance::report("error",0,0,&error);
                            cached = None;
                            downloading("");
                            poll.failed()
                        }
                    };
                }
            });
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    pub(super) fn fixture() -> (tempfile::TempDir, Arc<Manager>, String) {
        let dir = tempfile::tempdir().unwrap();
        let m = Manager::open(dir.path().join("BlockHarbor-4")).unwrap();
        let id = m.library(None).unwrap().active;
        (dir, m, id)
    }
    #[test]
    fn transfers_are_session_scoped_and_clear_preserves_live_workers() {
        let (_d, m, _) = fixture();
        let (_other, n, _) = fixture();
        let call = |app: &Manager, kind: &str| {
            app.hub(serde_json::from_value(json!({"kind":kind})).unwrap())
                .unwrap()
        };
        let ticket = m.transfers.begin(Path::new("hidden/mod.jar"), 12, &m.stop);
        assert_eq!(call(&n, "transfers"), json!([]));
        assert_eq!(call(&m, "transfers")[0]["title"], "mod.jar");
        assert_eq!(call(&m, "clearTransfers")[0]["state"], "queued");
        ticket.done();
        assert_eq!(call(&m, "transfers")[0]["state"], "done");
        assert_eq!(call(&m, "clearTransfers"), json!([]));
        assert_eq!(call(&m, "transfers"), json!([]));
    }
    #[test]
    fn active_game_is_the_only_source_of_days() {
        let (_d, m, id) = fixture();
        let date = Date::from_calendar_date(2026, time::Month::April, 1).unwrap();
        let db = profiles::open(&m.data).unwrap();
        assert_eq!(activity(&db, &id, date).unwrap()["totalDays"], 0);
        for n in 1..=12 {
            record(&m.data, &id, date - time::Duration::days(n)).unwrap();
        }
        record(&m.data, &id, date - time::Duration::days(1)).unwrap();
        record(&m.data, "missing", date).unwrap();
        let view = activity(&db, &id, date).unwrap();
        assert_eq!(view["streakDays"], 12);
        assert_eq!(view["flame"], "orange");
        assert_eq!(view["days"].as_array().unwrap().len(), 20);
        assert_eq!(view["totalDays"], 12);
        assert_eq!(activity(&db, "missing", date).unwrap()["totalDays"], 0);
        assert_eq!(
            activity(&db, &id, date.next_day().unwrap()).unwrap()["streakDays"],
            0
        );
        for (n, c) in [(25, "red"), (50, "blue"), (75, "purple"), (100, "green")] {
            assert_eq!(flame(n), Some(c));
        }
    }
    #[test]
    fn window_and_locale_survive_restart_and_preserve_legacy_preferences() {
        let (dir, manager, _) = fixture();
        let data = manager.data.clone();
        let save = |m: &Manager, width: u16, height: u16| {
            m.hub(
                serde_json::from_value(json!({"kind":"save","value":{
                    "layout":"classic","language":"pt-BR","scale":100,
                    "minimize":true,"reduced":false,"windowSize":{"width":width,"height":height}
                }}))
                .unwrap(),
            )
        };
        save(&manager, 1780, 920).unwrap();
        assert!(save(&manager, 10, 0).is_err());
        assert!(save(&manager, 65000, 720).is_err());
        assert!(!profiles::load_key(&data, KEY)
            .unwrap()
            .unwrap()
            .contains("windowSize"));
        drop(manager);
        let next = Manager::open(data.clone()).unwrap();
        let value = next.hub(Op::Preferences {}).unwrap();
        assert_eq!(value["windowSize"], json!({"width":1780,"height":920}));
        let game = dir.path().join("game");
        let mut args = vec!["main".to_string()];
        launch::apply(&data, &game, "1.8.9", &mut args).unwrap();
        assert_eq!(args, ["main", "--width", "1780", "--height", "920"]);
        let path = game.join("options.txt");
        assert_eq!(fs::read_to_string(&path).unwrap(), "lang:pt_BR\n");
        save(&next, 0, 0).unwrap();
        let mut args = vec![];
        launch::apply(&data, &game, "1.20.1", &mut args).unwrap();
        assert!(args.is_empty());
        assert_eq!(fs::read_to_string(&path).unwrap(), "lang:pt_br\n");
    }
    #[test]
    fn sidebar_art_survive_restart_and_previous_clients() {
        let (_dir, manager, _) = fixture();
        let data = manager.data.clone();
        let save = |manager: &Manager, visible: Option<bool>| {
            let mut value = json!({"layout":"classic","language":"ru","scale":100,
                "minimize":true,"reduced":false});
            if let Some(show) = visible {
                value["sidebarArt"] = json!(show);
            }
            manager
                .hub(serde_json::from_value(json!({"kind":"save","value":value})).unwrap())
                .unwrap();
        };
        save(&manager, Some(false));
        save(&manager, None);
        for key in [KEY, EXTRA] {
            assert!(!profiles::load_key(&data, key)
                .unwrap()
                .unwrap()
                .contains("sidebarArt"));
        }
        drop(manager);
        let next = Manager::open(data).unwrap();
        assert_eq!(next.hub(Op::Preferences {}).unwrap()["sidebarArt"], false);
        save(&next, Some(true));
        assert_eq!(next.hub(Op::Preferences {}).unwrap()["sidebarArt"], true);
    }
    #[test]
    fn preferences_roundtrip_and_reject_invalid_values() {
        let (_d, m, _) = fixture();
        let data = m.data.clone();
        let v = json!({"layout":"classic","language":"ru","scale":110,"minimize":true,"reduced":true,"accentColor":"#aabbcc"});
        let set = |m: &Manager, v: &Value| {
            m.hub(serde_json::from_value(json!({"kind":"save","value":v})).unwrap())
        };
        assert!(set(&m, &v).is_ok());
        for (key, bad) in [
            ("language", json!("unknown")),
            ("layout", json!("x")),
            ("scale", json!(105)),
            ("fontFamily", json!("Bad; font")),
            ("fontFamily", json!("\u{202e}hidden")),
            ("detailColors", json!({"btn":"#123456"})),
            ("detailColors", json!({"panel":"#12345g"})),
            ("detailColors", json!({"logo":"#12345g"})),
            ("detailColors", json!({"iconMaps":"url(http://invalid)"})),
            ("detailColors", json!({"iconNotifications":"#abc"})),
            ("detailColors", json!({"pressedText":"#000000ff"})),
            ("accentColor", json!("url(test)")),
        ] {
            let mut invalid = v.clone();
            invalid[key] = bad;
            assert!(set(&m, &invalid).is_err());
        }
        drop(m);
        let next = Manager::open(data).unwrap();
        assert_eq!(
            next.hub(Op::Preferences {}).unwrap()["accentColor"],
            "#aabbcc"
        );
    }
    #[test]
    fn legacy_layout_is_repaired_on_read_and_save_without_resetting_the_same_profile() {
        use crate::manager::{skins::Op as Skins, Boot};

        for layout in [Some("expanded"), None] {
            let (_dir, m, id) = fixture();
            let data = m.data.clone();
            m.preferences("HarborFox".into(), 2048).unwrap();
            let wardrobe = m.skins(Skins::Status {}).unwrap();
            assert!(wardrobe.get("send").is_none() && wardrobe.get("receive").is_none());
            profiles::save_key(&data, "uiSeason", "winter").unwrap();
            let expected = json!({
                "layout":"classic","language":"pt-BR","scale":85,
                "minimize":true,"reduced":true,"prism":true,
                "fontFamily":"Segoe UI","detailColors":{"sidebar":"#abbacc","button":"#07b2fe"},
                "themeColor":"#142838","surfaceColor":"#343a47",
                "accentColor":"#abcdef","textColor":"#fafafa"
            });
            let legacy = |mut v: Value| {
                if let Some(old) = layout {
                    v["layout"] = json!(old);
                } else {
                    v.as_object_mut().unwrap().remove("layout");
                }
                v
            };
            // Model a stale WebView saving its earlier navigation preference.
            m.hub(
                serde_json::from_value(json!({"kind":"save","value":legacy(expected.clone())}))
                    .unwrap(),
            )
            .unwrap();
            let base = || {
                serde_json::from_str::<Value>(&profiles::load_key(&data, KEY).unwrap().unwrap())
                    .unwrap()
            };
            let original = base();
            assert_eq!(original["layout"], "classic");
            assert_eq!(original["scale"], 90);
            let extra = profiles::load_key(&data, EXTRA).unwrap();
            // A legacy save of just the base record has no knowledge of the
            // separate detail colours, font, Prism mode or 85% scale flag.
            m.hub(
                serde_json::from_value(json!({"kind":"save","value":legacy(original.clone())}))
                    .unwrap(),
            )
            .unwrap();
            assert_eq!(base(), original);
            assert_eq!(profiles::load_key(&data, EXTRA).unwrap(), extra);
            drop(m);
            // Model an in-place reinstall over the old database, then restart.
            profiles::save_key(&data, KEY, &legacy(original.clone()).to_string()).unwrap();
            for _ in 0..2 {
                let Boot::Open(app, None) = Manager::desktop(data.clone()).unwrap() else {
                    panic!("expected normal startup");
                };
                assert_eq!(app.library(None).unwrap().active, id);
                assert_eq!(app.hub(Op::Preferences {}).unwrap(), expected);
                assert_eq!(base(), original);
                assert_eq!(profiles::load_key(&data, EXTRA).unwrap(), extra);
                assert_eq!(app.startup_icon().unwrap().0, "winter");
                assert_eq!(app.skins(Skins::Status {}).unwrap(), wardrobe);
            }
            // An explicit reset from the UI is still honoured.
            let m = Manager::open(data.clone()).unwrap();
            let mut reset = legacy(original);
            reset["prism"] = json!(false);
            reset["detailColors"] = json!({});
            reset["fontFamily"] = json!("");
            m.hub(serde_json::from_value(json!({"kind":"save","value":reset})).unwrap())
                .unwrap();
            let cleared = m.hub(Op::Preferences {}).unwrap();
            assert_eq!(cleared["scale"], 90);
            assert_eq!(cleared["layout"], "classic");
            for key in ["detailColors", "fontFamily", "prism"] {
                assert!(cleared.get(key).is_none());
            }
        }
    }

    #[test]
    fn classic_details_survive_restart_and_legacy_base_update() {
        let (_d, m, _) = fixture();
        let data = m.data.clone();
        let colors: std::collections::BTreeMap<_, _> = TONES
            .into_iter()
            .chain(CONTROL_TONES)
            .map(|k| (k, "#123abC"))
            .collect();
        let v = json!({"layout":"classic","language":"ru","scale":85,"minimize":true,"reduced":false,
          "detailColors":colors,"fontFamily":"Segoe UI","prism":true});
        let op = serde_json::from_value(json!({"kind":"save","value":v})).unwrap();
        m.hub(op).unwrap();
        drop(m);
        let mut base: Value =
            serde_json::from_str(&profiles::load_key(&data, KEY).unwrap().unwrap()).unwrap();
        for field in ["detailColors", "fontFamily", "prism"] {
            assert!(base.get(field).is_none());
        }
        assert_eq!(base["scale"], 90);
        let extra: Extra =
            serde_json::from_str(&profiles::load_key(&data, EXTRA).unwrap().unwrap()).unwrap();
        assert_eq!(extra.detail_colors.len(), TONES.len());
        assert!(extra
            .detail_colors
            .keys()
            .all(|k| TONES.contains(&k.as_str())));
        let m = Manager::open(data.clone()).unwrap();
        let got = m.hub(Op::Preferences {}).unwrap();
        for key in ["detailColors", "fontFamily", "prism", "scale"] {
            assert_eq!(got[key], v[key]);
        }
        base["scale"] = json!(110);
        profiles::save_key(&data, KEY, &base.to_string()).unwrap();
        assert_eq!(m.hub(Op::Preferences {}).unwrap()["scale"], 110);
    }
    #[test]
    fn retired_fill_migrates_before_validation_without_losing_any_live_colour() {
        let (_dir, m, _) = fixture();
        let path = m.data.clone();
        let mut colours = serde_json::Map::new();
        for (i, key) in TONES.into_iter().chain(CONTROL_TONES).enumerate() {
            colours.insert(key.into(), json!(format!("#{:06x}", 12345 * (i + 1))));
        }
        let opts = json!({"layout":"classic","language":"ru","scale":85,"minimize":true,
            "reduced":false,"detailColors":colours,"fontFamily":"Segoe UI","prism":true,"sidebarArt":false});
        m.hub(serde_json::from_value(json!({"kind":"save","value":opts})).unwrap()).unwrap();
        let expected = m.hub(Op::Preferences {}).unwrap();
        // Emulate the old split records plus a stray obsolete field in the base.
        for key in [KEY, EXTRA] {
            let mut raw: Value = serde_json::from_str(&profiles::load_key(&path,key).unwrap().unwrap()).unwrap();
            if key==KEY {
                raw["tabFill"]=json!(true);
            } else {
                raw["detailColors"]["activeTab"]=json!("#ffcc00");
            }
            profiles::save_key(&path,key,&raw.to_string()).unwrap();
        }
        profiles::save_key(&path,"bh633:tab-fill:1","true").unwrap();
        drop(m);
        let again = Manager::open(path.clone()).unwrap();
        assert_eq!(again.hub(Op::Preferences {}).unwrap(),expected);
        assert_eq!(expected["detailColors"], Value::Object(colours));
        assert_eq!(expected["scale"],85);
        for key in [KEY,EXTRA,CONTROL_KEY] {
            let raw=profiles::load_key(&path,key).unwrap().unwrap();
            assert!(!raw.contains("activeTab") && !raw.contains("tabFill"));
        }
        assert!(profiles::load_key(&path,"bh633:tab-fill:1").unwrap().is_none());
        let mut old=opts.clone();
        old["tabFill"]=json!(true);
        old["detailColors"]["activeTab"]=json!({"obsolete":true});
        again.hub(serde_json::from_value(json!({"kind":"save","value":old})).unwrap()).unwrap();
        assert_eq!(again.hub(Op::Preferences {}).unwrap(),expected);
        old["detailColors"]["activeLabel"]=json!("invalid");
        assert!(again.hub(serde_json::from_value(json!({"kind":"save","value":old})).unwrap()).is_err());
        assert_eq!(again.hub(Op::Preferences {}).unwrap(),expected);
        assert!(profiles::load_key(&path,"bh633:tab-fill:1").unwrap().is_none());
    }
    #[test]
    fn r71_saved_controls_migrate_once_without_recoloring_unrelated_settings() {
        let (_dir, m, _) = fixture();
        let path = m.data.clone();
        let prefs = json!({"layout":"classic","language":"ru","scale":85,
            "fontFamily":"Segoe UI","minimize":true,"reduced":false,"detailColors":{
                "mainText":"#010203","divider":"#202020","logo":"#ffee11","topBar":"#112233",
                "topBarIcons":"#0acdd1","iconNotifications":"#f69059","choice":"#060606",
                "choiceText":"#999999","sceneButton":"#405060","sceneButtonInk":"#abcdef"
            }});
        m.hub(serde_json::from_value(json!({"kind":"save","value":prefs})).unwrap()).unwrap();
        let expected = m.hub(Op::Preferences {}).unwrap();
        let clean = profiles::load_key(&path, CONTROL_KEY).unwrap().unwrap();
        let mut old: Value = serde_json::from_str(&clean).unwrap();
        old["topBarText"] = old.as_object_mut().unwrap().remove("topBarIcons").unwrap();
        old["topDivider"] = json!("#33aaaa");
        old["sceneActive"] = json!("#eeeeee");
        old["sceneActiveInk"] = json!("#123456");
        let legacy = old.to_string().replace("topBarText", r"topBar\u0054ext");
        profiles::save_key(&path, CONTROL_KEY, &legacy).unwrap();
        drop(m);
        let m = Manager::open(path.clone()).unwrap();
        assert_eq!(m.startup_icon().unwrap().1, Some(0xffee11));
        assert_eq!(m.hub(Op::Preferences {}).unwrap(), expected);
        assert_eq!(profiles::load_key(&path, CONTROL_KEY).unwrap().unwrap(), clean);
        drop(m);
        let again = Manager::open(path).unwrap();
        assert_eq!(again.hub(Op::Preferences {}).unwrap(), expected);
    }

    #[test]
    fn legacy_save_prefers_explicit_icon_color_and_keeps_selection_inherited() {
        let (_dir, m, _) = fixture();
        let mut v = json!({"layout":"classic","language":"ru","scale":100,"minimize":true,
            "reduced":false,"detailColors":{"topBarText":"#111111","topDivider":"#222222",
                "sceneActive":"#333333","sceneActiveInk":"#444444"}});
        let save = |value: &Value| {
            m.hub(serde_json::from_value(json!({"kind":"save","value":value})).unwrap())
        };
        save(&v).unwrap();
        assert_eq!(m.hub(Op::Preferences {}).unwrap()["detailColors"], json!({"topBarIcons":"#111111"}));
        v["detailColors"]["topBarIcons"] = json!("#bada55");
        save(&v).unwrap();
        assert_eq!(m.hub(Op::Preferences {}).unwrap()["detailColors"], json!({"topBarIcons":"#bada55"}));
        v["detailColors"]["topBarIcons"] = json!("invalid");
        assert!(save(&v).is_err());
        assert_eq!(m.hub(Op::Preferences {}).unwrap()["detailColors"], json!({"topBarIcons":"#bada55"}));
    }

    #[test]
    fn upgrade_uses_main_text_and_preserves_other_controls() {
        let (_dir, m, _) = fixture();
        let mut v = json!({"layout":"classic","language":"ru","scale":100,"minimize":true,
            "reduced":false, "detailColors":{"mainText":"#EEEECC","details":"#aa0000","logo":"#cc1100"}});
        m.hub(serde_json::from_value(json!({"kind":"save","value":v})).unwrap())
            .unwrap();
        profiles::save_key(
            &m.data,
            CONTROL_KEY,
            r##"{"details":"#aa0000","logo":"#cc1100"}"##,
        )
        .unwrap();
        assert_eq!(m.startup_icon().unwrap().1, Some(0xcc1100));
        v["detailColors"].as_object_mut().unwrap().remove("details");
        assert_eq!(
            m.hub(Op::Preferences {}).unwrap()["detailColors"],
            v["detailColors"]
        );
        v["detailColors"] = json!({});
        m.hub(serde_json::from_value(json!({"kind":"save","value":v})).unwrap())
            .unwrap();
        assert_eq!(m.startup_icon().unwrap().1, None);
    }
    #[test]
    fn new_build_preserves_the_game_but_browsing_is_independent() {
        let (_dir, m, id) = fixture();
        let create = || profiles::Op::Create {
            optimize: true,
            name: "Параллельная".into(),
            version: "1.20.1".into(),
            loader: "fabric".into(),
            loader_version: None,
        };
        let count = m.library(None).unwrap().profiles.len();
        {
            let mut job = m.job();
            job.kind = "launch".into();
            job.id = id.clone();
            job.playing = true;
            job.running = true;
        }
        assert!(m.library(Some(create())).is_err());
        m.job().running = false;
        let library = m.library(Some(create())).unwrap();
        assert_eq!(library.profiles.len(), count + 1);
        assert_eq!(library.active, id);
        assert_eq!(profiles::state(&m.data).unwrap().active, id);
        let other = library
            .profiles
            .iter()
            .find(|p| p.profile.name == "Параллельная")
            .unwrap();
        assert!(m
            .data
            .join("instances")
            .join(&other.profile.id)
            .join("mods")
            .is_dir());
        assert!(m
            .library(Some(profiles::Op::Select {
                id: other.profile.id.clone()
            }))
            .is_ok());
        assert!(m
            .library(Some(profiles::Op::Delete { id: id.clone() }))
            .is_err());
        assert_eq!(m.progress().id, id);
        assert!(m.progress().playing);
        m.job().playing = false;
        assert_eq!(
            m.library(Some(profiles::Op::Select {
                id: other.profile.id.clone()
            }))
            .unwrap()
            .active,
            other.profile.id
        );
    }
    #[test]
    fn old_signin_preferences_are_inert_and_never_enter_the_webview() {
        let (_d, m, _) = fixture();
        let raw =
            r#"{"mode":"microsoft","client":"old-app","saved":{"name":"OldName","sealed":"test"}}"#;
        profiles::save_key(&m.data, crate::auth::STORE, raw).unwrap();
        let state = m.preferences("Local_Name".into(), 1024).unwrap();
        let view = serde_json::to_value(state).unwrap();
        assert_eq!(view["nickname"], "Local_Name");
        for key in ["clientId", "accountMode", "microsoftName"] {
            assert!(view.get(key).is_none());
        }
        assert!(!view.to_string().contains("OldName"));
        assert_eq!(
            profiles::load_key(&m.data, crate::auth::STORE)
                .unwrap()
                .unwrap(),
            raw
        );
        assert!(serde_json::from_value::<Op>(
            json!({"kind":"client","client":"11111111-2222-4333-8444-555555555555"})
        )
        .is_err());
    }
    #[test]
    fn update_preferences_queue_one_wakeup_even_during_a_request() {
        use crate::maintenance::{Channel, Op as Maintenance};
        let (_dir, m, _) = fixture();
        let (send, changes) = std::sync::mpsc::sync_channel(1);
        m.updater.set(send).unwrap();
        for automatic in [false, true, false] {
            m.maintenance(Maintenance::Settings { channel: Channel::Development, automatic }).unwrap();
        }
        assert!(changes.try_recv().is_ok());
        assert!(changes.try_recv().is_err());
        let mut poll = crate::maintenance::online::Poll::default();
        let idle = m.check_online_update(
            &mut poll, &mut None, &|_| panic!("disabled"), &|_| panic!("disabled"),
        ).unwrap();
        assert_eq!(idle, Duration::from_secs(300));
        m.maintenance(Maintenance::Settings {
            channel: Channel::Development, automatic: true,
        }).unwrap();
        assert!(changes.try_recv().is_ok());
        poll.wake();
        assert!(poll.delay().is_zero());
    }
    #[test]
    fn automatic_handoff_waits_for_idle_and_invokes_callbacks_without_locks() {
        use crate::maintenance::{online::Poll, CURRENT};
        let (_dir, m, _) = fixture();
        let state = json!({
            "schema":1, "base":CURRENT, "channel":"development", "automatic":true,
            "active":{"version":CURRENT, "id":null}, "previous":null, "attempts":0,
            "pending":{"rollback":false, "target":{"version":"4.99.1", "id":"a".repeat(64)}},
            "notice":"Staged"
        });
        crate::atomic_write(
            &m.data.join("updates/state-400-v1.json"), &serde_json::to_vec(&state).unwrap(),
        ).unwrap();
        let ready = std::cell::Cell::new(0);
        let mut poll = Poll::default();
        let mut cached = None;
        let mut tick = || m.check_online_update(
            &mut poll,
            &mut cached,
            &|_| panic!("pending update should not be downloaded again"),
            &|version| {
                assert_eq!(version, "4.99.1");
                assert!(m.job.try_lock().is_ok());
                assert!(m.coop.try_lock().is_ok());
                assert!(m.maintenance.try_lock().is_ok());
                ready.set(ready.get() + 1);
            },
        ).unwrap();
        m.job().playing = true;
        assert_eq!(tick(), Duration::from_secs(5));
        m.job().playing = false;
        let room = m.coop.lock().unwrap();
        assert_eq!(tick(), Duration::from_secs(5));
        drop(room);
        assert_eq!(ready.get(), 0);
        tick();
        assert_eq!(ready.get(), 1);
    }
    #[test]
    fn no_staging_while_running_and_no_implicit_opt_in() {
        let (_dir, m, id) = fixture();
        m.job().playing = true;
        assert!(!m.check_local_update().unwrap());
        m.job().playing = false;
        assert!(m.check_local_update().unwrap());
        assert!(!m.data.join("updates/state-400-v1.json").exists());
        let file = m
            .data
            .join("instances")
            .join(&id)
            .join("mods/example.jar.disabled");
        std::fs::create_dir_all(file.parent().unwrap()).unwrap();
        std::fs::write(&file, b"example").unwrap();
        assert_eq!(m.hub(Op::Home { id }).unwrap()["counts"]["mods"], 1);
        assert!(serde_json::from_value::<Op>(json!({"kind":"record","id":"other"})).is_err());
    }

    #[test]
    fn living_session_credits_midnight_once_and_retries_failed_writes() {
        let start = Instant::now();
        let today = today();
        let next = today.next_day().unwrap();
        let mut game = GameDay::default();
        game.sample(today, start, |_| Err("busy".into()));
        game.sample(today, start + Duration::from_secs(1), |_| {
            panic!("retry throttled")
        });
        game.sample(today, start + Duration::from_secs(2), |_| Ok(()));
        assert_eq!(game.recorded, Some(today));
        game.sample(today, start + Duration::from_secs(3), |_| {
            panic!("already committed")
        });
        game.sample(next, start + Duration::from_secs(4), |d| {
            assert_eq!(d, next);
            Ok(())
        });
        assert_eq!(game.recorded, Some(next));
        game.sample(next, start + Duration::from_secs(5), |_| {
            panic!("duplicate")
        });
    }
    #[test]
    fn calendar_distinguishes_other_active_builds_and_a_long_streak() {
        let (_d, m, id) = fixture();
        let day = today();
        let other = profiles::apply(
            &m.data,
            profiles::Op::Create {
                optimize: true,
                name: "Вторая".into(),
                version: "1.20.1".into(),
                loader: "forge".into(),
                loader_version: None,
            },
        )
        .unwrap()
        .active;
        let db = profiles::open(&m.data).unwrap();
        for n in 1..=31 {
            record(&m.data, &id, day - time::Duration::days(n)).unwrap();
        }
        record(&m.data, &other, day).unwrap();
        record(&m.data, &other, day.previous_day().unwrap()).unwrap();
        record(&m.data, &id, day.next_day().unwrap()).unwrap();
        let a = activity(&db, &id, day).unwrap();
        assert_eq!(a["totalDays"], 31);
        assert_eq!(a["streakDays"], 31);
        assert_eq!(a["days"][19]["played"], false);
        assert_eq!(a["days"][19]["other"], true);
        assert_eq!(a["days"][18]["played"], true);
        assert_eq!(a["days"][18]["other"], true);
        assert_eq!(a["days"][17]["other"], false);
        profiles::apply(&m.data, profiles::Op::Delete { id: other.clone() }).unwrap();
        assert_eq!(activity(&db, &id, day).unwrap()["days"][19]["other"], false);
        assert!(m.hub(Op::Home { id: other.clone() }).is_err());
        profiles::apply(&m.data, profiles::Op::Restore { id: other }).unwrap();
        assert_eq!(activity(&db, &id, day).unwrap()["days"][19]["other"], true);
    }
    #[test]
    fn home_reads_without_a_writer_and_ignores_invalid_profile_paths() {
        let (_d, m, id) = fixture();
        let db = profiles::open(&m.data).unwrap();
        db.execute_batch("BEGIN IMMEDIATE").unwrap();
        let report = m.hub(Op::Home { id: id.clone() }).unwrap();
        assert_eq!(report["activity"]["totalDays"], 0);
        assert_eq!(report["counts"]["mods"], 0);
        db.execute_batch("ROLLBACK").unwrap();
        assert!(m
            .hub(Op::Home {
                id: "../profiles".into()
            })
            .is_err());
        assert!(m.hub(Op::Home { id: "a".repeat(32) }).is_err());
        db.execute("UPDATE profiles SET loader='unknown' WHERE id=?1", [&id])
            .unwrap();
        assert!(m.hub(Op::Home { id }).is_err());
    }
    #[test]
    fn home_matches_mod_inventory_with_temporary_client_adapters() {
        let (_d, m, id) = fixture();
        let db = profiles::open(&m.data).unwrap();
        db.execute("UPDATE profiles SET loader='forge' WHERE id=?1", [&id])
            .unwrap();
        let mods = m.data.join("instances").join(&id).join("mods");
        let adapter = mods.join("BlockHarbor-Invite-Forge-1.20.1.jar");
        let compare = |expected: usize| {
            let list = m.mods(&id, crate::mods::Op::List {}).unwrap();
            assert_eq!(list["items"].as_array().unwrap().len(), expected);
            assert_eq!(m.counts(&id)["mods"], expected);
        };
        fs::write(&adapter, include_bytes!("coop/chat/forge-1.20.1.zip")).unwrap();
        fs::write(mods.join("upload.jar.part"), []).unwrap();
        compare(0);
        compare(0);
        fs::write(mods.join("Example.JAR.DISABLED"), b"mod").unwrap();
        m.invalidate_home_files(&id);
        compare(1);
        // Replacing the file in place may leave directory mtime unchanged.
        fs::write(&adapter, b"other mod").unwrap();
        compare(2);
    }

    #[test]
    fn home_counts_worlds_packs_and_error_groups_without_opening_archives() {
        let (_d, m, id) = fixture();
        let get = || m.hub(Op::Home { id: id.clone() }).unwrap()["counts"].clone();
        let saves = m.data.join("instances").join(&id).join("saves");
        for world in ["one", "two", "not-a-save"] {
            let dir = saves.join(world);
            let dp = dir.join("datapacks");
            fs::create_dir_all(dp.join("local")).unwrap();
            fs::create_dir_all(dp.join("other")).unwrap();
            if world != "not-a-save" {
                fs::write(dir.join("level.dat"), []).unwrap();
            }
            for file in [
                "local/pack.mcmeta",
                "rules.zip.disabled",
                "other.zip.tmp",
                "pack.ZIP",
            ] {
                fs::write(dp.join(file), []).unwrap();
            }
        }
        assert_eq!(get()["maps"], 2);
        assert_eq!(get()["datapacks"], 6);
        fs::remove_file(saves.join("two/datapacks/rules.zip.disabled")).unwrap();
        assert_eq!(get()["datapacks"], 5);
        assert_eq!(get()["diagnostics"], 0);
        use crate::diagnostics::{history, Finding, Severity};
        let p = profiles::lookup(&m.data, &id).unwrap();
        for (i, title) in ["Same", "Same", "Different"].iter().enumerate() {
            let f = Finding::new("memory", Severity::Error, *title, "message", "action");
            let ev = history::Event {
                id: format!("test{i}"),
                created: i as u64,
                exit_code: Some(1),
                game: p.version.clone(),
                loader: p.loader.clone(),
                stage: "game".into(),
                sources: vec![],
                findings: vec![f],
            };
            history::save(&m.data, &p, &ev).unwrap();
        }
        assert_eq!(get()["diagnostics"], 2);
        history::clear(
            &m.data,
            &p,
            &["test0".into(), "test1".into(), "test2".into()],
        )
        .unwrap();
        assert_eq!(get()["diagnostics"], 0);
    }

    #[test]
    fn home_counts_reuse_only_fresh_snapshots_and_honor_changes() {
        let (_d, m, id) = fixture();
        let root = m.data.join("instances").join(&id);
        let mods = root.join("mods");
        for name in [
            "Семь.JAR",
            "例.jar.DISABLED",
            "落.jar.disabled.bak",
            "README.txt",
            ".jar.tmp",
        ] {
            fs::write(mods.join(name), []).unwrap();
        }
        fs::create_dir(root.join("resourcepacks").join("local")).unwrap();
        fs::create_dir(root.join("resourcepacks").join(".hidden")).unwrap();
        fs::write(root.join("shaderpacks").join("ZIP.zip.disabled"), []).unwrap();
        let get = || m.hub(Op::Home { id: id.clone() }).unwrap()["counts"].clone();
        assert_eq!(
            get(),
            json!({"mods":2,"resourcepacks":1,"shaderpacks":1,"maps":0,"datapacks":0,"diagnostics":0})
        );
        let clocks = || {
            m.home_cache
                .lock()
                .unwrap()
                .entries
                .each_ref()
                .map(|s| s.as_ref().unwrap().checked)
        };
        let first = clocks();
        assert_eq!(get()["mods"], 2);
        assert_eq!(clocks(), first);
        fs::write(mods.join("New.jar"), []).unwrap();
        {
            // Simulate storage with coarse-grained modification times.
            let mut cache = m.home_cache.lock().unwrap();
            let entry = cache.entries[0].as_mut().unwrap();
            entry.modified = stamp(&mods).unwrap();
            entry.checked -= MAX_AGE;
        }
        assert_eq!(get()["mods"], 3);
        assert_eq!(clocks()[1..], first[1..]);
        let second = clocks();
        m.invalidate_home_files("other");
        assert_eq!(clocks(), second);
        m.invalidate_home_files(&id);
        assert!(m
            .home_cache
            .lock()
            .unwrap()
            .entries
            .iter()
            .all(Option::is_none));
        assert_eq!(get()["mods"], 3);
        fs::remove_dir_all(&mods).unwrap();
        assert_eq!(get()["mods"], 0);
    }
    #[cfg(unix)]
    #[test]
    fn cached_profile_does_not_follow_replaced_content_directory() {
        let (_d, m, id) = fixture();
        let dir = m.data.join("instances").join(&id).join("mods");
        assert_eq!(
            m.hub(Op::Home { id: id.clone() }).unwrap()["counts"]["mods"],
            0
        );
        fs::remove_dir(&dir).unwrap();
        std::os::unix::fs::symlink(&m.data, &dir).unwrap();
        assert!(m.hub(Op::Home { id }).is_err());
    }
}
