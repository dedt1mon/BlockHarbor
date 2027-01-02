//! Portable BlockHarbor releases, scoped to the current user. The original
//! executable remains the entry point. Nothing rewrites a running executable.
mod package;
pub(crate) mod online;
pub mod relocate;
mod startup;
#[cfg(test)]
mod tests;

use crate::{atomic_write, disk, ensure_real, Result};
use package::Bundle;
use semver::Version;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

pub(crate) const CURRENT: &str = env!("CARGO_PKG_VERSION");
fn running_version() -> &'static str {
    #[cfg(test)]
    if let Some(version) = tests::TRIAL.get() {
        return version;
    }
    CURRENT
}
const BAD: &str = "Неверный формат обновления BlockHarbor для Windows x64.";
const SIGNATURE: &str = "Подпись Tauri не подтверждена. Не устанавливай этот файл.";
const STATE: &str = "Не удалось проверить журнал обновлений. Открой исходный комплект BlockHarbor.";
const STALE: &str = "Пакет изменился или больше недоступен. Проверь обновления заново.";
const BUSY: &str = "Уже запланирована смена версии. Сначала отмени её или перезапусти лаунчер.";
const NO_NEW: &str = "Версия пакета не новее установленной.";

#[derive(Clone, Copy, Debug, Serialize, Deserialize, Default, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Channel {
    // Historical wire name for the default 4.x channel. Public updates
    // additionally require a stable semver and the permanent signing key.
    #[default]
    Development,
    Beta,
}
impl Channel {
    fn accepts(self, v: &str) -> bool {
        let Ok(parsed) = Version::parse(v) else {
            return false;
        };
        let prefix = match self {
            Self::Development => "alpha.",
            Self::Beta => "beta.",
        };
        // The original 4.x format remains readable for old test fixtures.
        // Comparison below never crosses the 4.x / 3.1 update boundary.
        let current_line = parsed.major == 4 || (parsed.major == 3 && parsed.minor >= 1);
        if current_line && parsed.pre.is_empty() {
            return self == Self::Development && parsed.build.is_empty();
        }
        current_line
            && parsed.build.is_empty()
            && parsed.pre.as_str().strip_prefix(prefix).is_some_and(|s| {
                s.split('.')
                    .all(|n| !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit()))
            })
    }
    fn file(self) -> &'static str {
        match self {
            Self::Development => "development.bhupdate",
            Self::Beta => "beta.bhupdate",
        }
    }
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Status {},
    Verify {},
    Settings { channel: Channel, automatic: bool },
    Check {},
    Pick {},
    Stage { hash: String },
    Cancel {},
    Rollback {},
    Ready {},
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Slot {
    version: String,
    id: Option<String>,
}
impl Slot {
    fn base(v: &str) -> Self {
        Self {
            version: v.into(),
            id: None,
        }
    }
    fn valid(&self, base: &str) -> bool {
        match &self.id {
            None => self.version == base,
            Some(id) => {
                package::hash_ok(id)
                    && self.version.len() <= 64
                    && (Channel::Development.accepts(&self.version)
                        || Channel::Beta.accepts(&self.version))
            }
        }
    }
}

#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Pending {
    target: Slot,
    rollback: bool,
}
#[derive(Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Ledger {
    schema: u8,
    base: String,
    channel: Channel,
    automatic: bool,
    active: Slot,
    previous: Option<Slot>,
    pending: Option<Pending>,
    attempts: u8,
    notice: Option<Notice>,
}
#[derive(Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
enum Notice {
    Recovery,
    Invalid,
    Deferred,
    Staged,
    Reverted,
    Applied,
    AutoFailed,
    ReadyFailed,
}
impl Notice {
    fn message(self) -> &'static str {
        match self {
            Self::Recovery=>"После двух запусков без готового окна восстановлена предыдущая версия. Автообновление выключено.",
            Self::Invalid=>"Проверка обновления не пройдена. Запущена проверенная резервная версия.",
            Self::Deferred=>"Игра ещё запущена. Смена версии отложена.",
            Self::Staged=>"Автообновление подготовлено. Новая версия откроется при следующем запуске.",
            Self::Reverted=>"Возвращена предыдущая версия. Автообновление выключено.",
            Self::Applied=>"Обновление применено.",
            Self::AutoFailed=>"Не удалось проверить локальное обновление. Проверь пакет вручную.",
            Self::ReadyFailed=>"Предыдущий запуск не подтвердил готовность окна. При повторном сбое сработает откат.",
        }
    }
}
/// Only seed an absent settings file. A choice already made in 4.0.0 wins.
pub(crate) fn inherit_legacy_preference(data: &Path) -> Result<()> {
    let root = data.join("updates");
    if root.join("state-400-v1.json").try_exists().map_err(disk)? {
        return Ok(());
    }
    if crate::profiles::load_key(data, "bh4:legacyAutoUpdate")?.as_deref() == Some("0") {
        ensure_real(&root)?;
        std::fs::create_dir_all(&root).map_err(disk)?;
        let mut state = Ledger::new(running_version());
        state.automatic = false;
        state.save(&root)?;
    }
    Ok(())
}

impl Ledger {
    fn new(base: &str) -> Self {
        Self {
            schema: 1,
            base: base.to_owned(),
            channel: Channel::Development,
            automatic: true,
            active: Slot::base(base),
            previous: None,
            pending: None,
            attempts: 0,
            notice: None,
        }
    }
    fn read(root: &Path) -> Result<Self> {
        let file = root.join("state-400-v1.json");
        ensure_real(&file)?;
        if !file.try_exists().map_err(disk)? {
            return Ok(Self::new(running_version()));
        }
        let s: Self = serde_json::from_slice(&package::read(&file, 8192)?).map_err(|_| STATE)?;
        if s.schema != 1
            || s.attempts > 2
            || Version::parse(&s.base).is_err()
            || !s.active.valid(&s.base)
            || s.previous.as_ref().is_some_and(|v| !v.valid(&s.base))
            || s.pending.as_ref().is_some_and(|p| {
                !p.target.valid(&s.base)
                    || if p.rollback {
                        Some(&p.target) != s.previous.as_ref()
                    } else {
                        p.target.id.is_none()
                            || !s.channel.accepts(&p.target.version)
                            || !newer(&p.target.version, &s.active.version)
                    }
            })
        {
            return Err(STATE.into());
        }
        Ok(s)
    }
    fn save(&self, root: &Path) -> Result<()> {
        atomic_write(
            &root.join("state-400-v1.json"),
            &serde_json::to_vec(self).map_err(|_| STATE)?,
        )
    }
    fn available(&self, b: &Bundle) -> Result<()> {
        if self.pending.is_some() {
            return Err(BUSY.into());
        }
        if b.channel != self.channel {
            return Err("Пакет предназначен для другого канала обновлений.".into());
        }
        if !newer(&b.version, &self.active.version) {
            return Err(NO_NEW.into());
        }
        Ok(())
    }
    // Persist the target and its notice in a single journal write, after
    // checking the staged inventory. The caller commits with save().
    fn prepare(&mut self, root: &Path, b: &Bundle) -> Result<()> {
        self.available(b)?;
        b.install(&root.join("versions"))?;
        self.record_update(Slot { version: b.version.clone(), id: Some(b.id.clone()) });
        Ok(())
    }
    fn record_update(&mut self, target: Slot) {
        self.pending = Some(Pending {
            target,
            rollback: false,
        });
        self.notice = None;
    }

    fn history(&self, archived: &[String]) -> Vec<String> {
        // A download can reach disk before it is committed to the journal.
        // Keep newer candidates (including cancelled ones) out of history.
        let earlier = archived.iter().filter(|v| newer(&self.active.version, v));
        let releases: std::collections::BTreeSet<Version> = [&self.base, &self.active.version]
            .into_iter()
            .chain(self.previous.iter().map(|s| &s.version))
            .chain(earlier)
            .filter(|v| online::stable(Channel::Development, v))
            .filter_map(|v| Version::parse(v).ok())
            .collect();
        releases.into_iter().rev().map(|v| v.to_string()).collect()
    }
}
fn newer(v: &str, current: &str) -> bool {
    matches!((Version::parse(v),Version::parse(current)), (Ok(a),Ok(b)) if a.major == b.major && a>b)
}

fn inbox(root: &Path, channel: Channel) -> Result<Option<PathBuf>> {
    let path = root.join("inbox").join(channel.file());
    ensure_real(&path)?;
    Ok(path.try_exists().map_err(disk)?.then_some(path))
}
pub(crate) fn pick() -> Result<Option<PathBuf>> {
    #[cfg(windows)]
    return crate::packs::native::update_path();
    #[cfg(all(not(windows), debug_assertions))]
    return Ok(std::env::var_os("BH_TEST_UPDATE_OPEN").map(PathBuf::from));
    #[cfg(all(not(windows), not(debug_assertions)))]
    Ok(None)
}
pub(crate) fn current_dir() -> Result<PathBuf> {
    let exe = std::env::current_exe().map_err(disk)?;
    let parent = exe.parent().ok_or(STATE)?;
    ensure_real(parent)?;
    Ok(parent.to_owned())
}
#[derive(Default)]
pub(crate) struct Runtime {
    candidate: Option<(PathBuf, Value)>,
    integrity: Option<Value>,
    archived: Option<Vec<String>>,
}
impl Runtime {
    pub(crate) fn run(&mut self, data: &Path, op: Op, selected: Option<PathBuf>) -> Result<Value> {
        let root = &data.join("updates");
        let mut s = Ledger::read(root)?;
        let version = running_version();
        if s.active.version != version {
            return Err(STATE.into());
        }
        let mut notice = None;
        match op {
            Op::Status {} => (),
            Op::Ready {} => {
                if s.active.id.is_some() && s.attempts != 0 {
                    s.attempts = 0;
                    if matches!(s.notice, Some(Notice::ReadyFailed)) {
                        s.notice = None
                    }
                    s.save(root)?;
                }
                return Ok(Value::Null);
            }
            Op::Settings { channel, automatic } => {
                if s.pending.is_some() {
                    return Err(BUSY.into());
                }
                self.candidate = None;
                s.channel = channel;
                s.automatic = automatic;
                s.notice = None;
                if automatic {
                    let dir = root.join("inbox");
                    ensure_real(&dir)?;
                    std::fs::create_dir_all(dir).map_err(disk)?;
                }
                s.save(root)?;
            }
            Op::Verify {} => {
                self.integrity = None;
                self.integrity = Some(package::verify(&current_dir()?, version)?);
            }
            Op::Check {} | Op::Pick {} => {
                let check = matches!(op, Op::Check {});
                let path = if check {
                    inbox(root, s.channel)?
                } else {
                    selected
                };
                if check || path.is_some() {
                    self.candidate = None;
                }
                if let Some(path) = path {
                    let b = Bundle::from_path(&path)?;
                    s.available(&b)?;
                    self.candidate = Some((
                        path,
                        json!({"hash":b.hash,"size":b.size,"version":b.version,"notes":b.notes}),
                    ));
                    notice = Some("Подписи пакета и состава файлов проверены.");
                } else if check {
                    notice = Some("Нет новых локальных пакетов для выбранного канала.");
                }
            }
            Op::Stage { hash } => {
                let (path, v) = self.candidate.take().ok_or(STALE)?;
                if v["hash"] != hash || !package::hash_ok(&hash) {
                    return Err(STALE.into());
                }
                let b = Bundle::from_path(&path)?;
                if b.hash != hash {
                    return Err(STALE.into());
                }
                s.prepare(root, &b)?;
                s.save(root)?;
            }
            Op::Rollback {} => {
                if s.pending.is_some() {
                    return Err(BUSY.into());
                }
                let target = s
                    .previous
                    .clone()
                    .ok_or("Предыдущей версии для отката нет.")?;
                if let Some(id) = &target.id {
                    package::check_slot(&root.join("versions").join(id), &target.version, id)?;
                }
                s.pending = Some(Pending {
                    target,
                    rollback: true,
                });
                self.candidate = None;
                s.automatic = false;
                s.notice = None;
                s.save(root)?;
            }
            Op::Cancel {} => {
                s.pending.take().ok_or("Смена версии уже отменена.")?;
                s.automatic = false;
                s.notice = None;
                s.save(root)?;
                notice = Some("Смена версии отменена. Автообновление выключено.");
            }
        }
        // The runtime belongs to one data directory. Read historical
        // manifests once per session, never during the Ready handoff.
        let archived = self.archived.get_or_insert_with(|| {
            package::archived_versions(&root.join("versions"))
        });
        Ok(json!({
            "version":version,"automatic":s.automatic,"channel":s.channel,"online":online::stable(s.channel,version),
            "history":s.history(archived),
            "integrity":self.integrity,"notice":notice.or_else(||s.notice.map(Notice::message)),
            "available":self.candidate.as_ref().map(|(_,v)|v),
            "previous":s.previous.as_ref().map(|p|&p.version),
            "pending":s.pending.as_ref().map(|p|json!({"version":p.target.version,"rollback":p.rollback})),
        }))
    }
}

pub(crate) use startup::{managed, launch_target};

/// Stage the fixed inventory only after both release signatures, version,
/// archive members and hashes have been checked. The installer owns `root`.
pub fn stage_setup(root: &Path, update: &Path) -> Result<PathBuf> {
    let b = Bundle::from_path(update)?;
    if b.version != CURRENT || b.channel != Channel::Development {
        return Err(BAD.into());
    }
    b.install(root)
}

/// The installed files, signed inventory and portable payload must agree.
pub fn verify_distribution(dir: &Path, update: &Path) -> Result<()> {
    let b = Bundle::from_path(update)?;
    if b.version != CURRENT
        || package::verify(dir, CURRENT)?["ok"] != true
        || b.id != package::digest(&package::read(&dir.join("release.json"), 16384)?)
    {
        return Err(BAD.into());
    }
    Ok(())
}

// Bound to the single bh-update worker only. Other reads (manual verification,
// startup slot checks, manual export) can never claim the download dock.
type Reporter = Box<dyn Fn(&str,u64,u64,&str)>;
thread_local! {
    static REPORT: std::cell::RefCell<Option<Reporter>> = const {std::cell::RefCell::new(None)};
}
pub(crate) fn reporting(callback: impl Fn(&str,u64,u64,&str)+'static) {
    REPORT.with(|slot| *slot.borrow_mut() = Some(Box::new(callback)));
}
pub(crate) fn report(stage:&str,done:u64,total:u64,detail:&str) {
    REPORT.with(|slot| {
        if let Some(send)=slot.borrow().as_ref() {send(stage,done,total,detail);}
    });
}
