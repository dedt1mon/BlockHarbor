//! Opt-in data operations, independent of signed application updates.
//! Hold a single review in memory. An apply consumes its token and cannot
//! change the chosen source, destination, profile mapping or file digests.
mod files;
mod journal;
mod legacy;
mod operation;
mod upgrade;
pub(super) use upgrade::legacy_present;
#[cfg(test)]
mod tests;
mod vault;

use super::*;
use files::Inventory;
use operation::{Receipt, Task};
use std::sync::atomic::AtomicU64;
use std::sync::{RwLock, RwLockReadGuard};
use std::time::{Duration, Instant};

const DB: &str = "settings.sqlite3";
const ROOTS: &[&str] = &[
    DB,
    "instances",
    "deleted-instances",
    "skins",
    "game-runs",
    "recovery",
];
const UNDO: &str = "bh4:data:rollback:1";
const BUSY: &str = "Закрой Minecraft, выйди из лобби и дождись завершения других операций.";
const STALE: &str = "Данные изменились. Повтори предварительную проверку.";
const CANCEL: &str = "Операция отменена. Данные BlockHarbor 4 не изменены.";
const BLOCKED: &str = "Не удалось завершить восстановление. Закрой лаунчер и запусти его снова.";
const INVALID: &str = "Повтори предварительную проверку и подтверди действие.";
const SOURCE: &str = "Выбери папку 3.x с файлом settings.sqlite3.";

pub(super) fn recover(data: &Path) -> Result<()> {
    journal::recover(data)
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Status {},
    Pick {},
    Open {},
    Preview { action: Action, id: Option<String> },
    Verify { id: String },
    Apply { token: String },
    Cancel {},
    Ack {},
}
#[derive(Deserialize, Serialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum Action {
    Migrate,
    Backup,
    Restore,
    Rollback,
}

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
struct Preview {
    token: String,
    action: Action,
    id: Option<String>,
    bytes: u64,
    files: usize,
    profiles: usize,
    deleted: usize,
    skipped: usize,
    renamed: usize,
    settings: usize,
    notes: Vec<String>,
    backup_bytes: u64,
    can_apply: bool,
}

#[derive(Default, Serialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct State {
    busy: bool,
    phase: String,
    bytes: u64,
    cancellable: bool,
    source: String,
    backups: Vec<vault::Summary>,
    preview: Option<Preview>,
    error: String,
    message: String,
    reload: bool,
    rollback_id: Option<String>,
}
#[derive(Default)]
struct Control {
    view: State,
    source: PathBuf,
    receipt: Option<Box<Receipt>>,
}

#[derive(Default)]
pub(super) struct Runtime {
    gate: RwLock<()>,
    control: Mutex<Control>,
    abort: AtomicBool,
    blocked: AtomicBool,
    bytes: AtomicU64,
}

impl Runtime {
    fn ctl(&self) -> MutexGuard<'_, Control> {
        self.control.lock().unwrap_or_else(|e| e.into_inner())
    }
    fn tick(&self, n: u64) -> Result<()> {
        if self.abort.load(Ordering::Acquire) {
            return Err(CANCEL.into());
        }
        self.bytes.fetch_add(n, Ordering::Relaxed);
        Ok(())
    }
    fn phase(&self, value: &str) -> Result<()> {
        self.ctl().view.phase = value.into();
        self.bytes.store(0, Ordering::Relaxed);
        self.tick(0)
    }
    fn sealing(&self) -> Result<()> {
        let mut ctl = self.ctl();
        self.tick(0)?;
        ctl.view.cancellable = false;
        ctl.view.phase = "Применяем изменения…".into();
        self.bytes.store(0, Ordering::Relaxed);
        Ok(())
    }
}

fn db_inventory(root: &Path, rt: &Runtime) -> Result<Inventory> {
    vault::quiet(root)?;
    files::scan(root, &[(DB.into(), DB.into())], &mut |n| rt.tick(n))
}
fn valid_source(data: &Path, src: &Path) -> Result<()> {
    use std::path::Component;
    if !src.is_absolute()
        || src.parent().is_none()
        || src.components().any(|c| match c {
            Component::Normal(s) => !s.to_str().is_some_and(safe_part),
            Component::ParentDir | Component::CurDir => true,
            _ => false,
        })
    {
        return Err(SOURCE.into());
    }
    #[cfg(windows)]
    if !matches!(src.components().next(),Some(Component::Prefix(p)) if matches!(p.kind(),std::path::Prefix::Disk(_)))
    {
        return Err(SOURCE.into());
    }
    ensure_real(src)?;
    ensure_real(&src.join(DB))?;
    if !src.is_dir() || !src.join(DB).is_file() {
        return Err(SOURCE.into());
    }
    let normalized = |p: &Path| -> Result<PathBuf> {
        let p = fs::canonicalize(p).map_err(disk)?;
        if cfg!(windows) {
            Ok(PathBuf::from(p.to_string_lossy().to_lowercase()))
        } else {
            Ok(p)
        }
    };
    let src = normalized(src)?;
    let dev = normalized(data)?;
    let vault = dev.with_file_name("blockharbor-4-backups");
    let vault = if cfg!(windows) {
        vault
    } else {
        vault::vault(data, false)?
    };
    if [&dev, &vault]
        .iter()
        .any(|p| src.starts_with(p) || p.starts_with(&src))
    {
        return Err(
            "Исходная папка должна находиться отдельно от BlockHarbor 4 и его резервных копий."
                .into(),
        );
    }
    Ok(())
}

impl Manager {
    /// Each desktop command touching the tree takes a shared guard. Transfer
    /// workers also register in job before the originating command returns.
    pub fn user_access(&self) -> Result<RwLockReadGuard<'_, ()>> {
        let read = self
            .migration
            .gate
            .try_read()
            .map_err(|_| "Идёт работа с данными.")?;
        if self.migration.blocked.load(Ordering::Acquire) {
            return Err(BLOCKED.into());
        }
        if self.migration_busy() {
            return Err("Идёт работа с данными.".into());
        }
        Ok(read)
    }
    /// Recheck availability *after* the folder picker returns. Block new
    /// game and download requests only during the copy and restart.
    #[cfg(any(windows, test))]
    pub fn move_installation<T>(&self, task: impl FnOnce() -> Result<T>) -> Result<T> {
        const WAIT: &str = "Закрой Minecraft, выйди из лобби и дождись завершения загрузок.";
        let _exclusive = self.migration.gate.try_write().map_err(|_| WAIT)?;
        if self.migration.blocked.load(Ordering::Acquire)
            || self.migration_busy()
            || !self.can_uninstall()
            || self.tray_profile().is_some()
        {
            return Err(WAIT.into());
        }
        let result = task()?;
        self.migration.blocked.store(true, Ordering::Release);
        Ok(result)
    }
    // Maintenance shares the same exclusive gate as backup and restore. A
    // short overlap with a status poll should not force a second click.
    pub(super) fn storage_write(&self) -> Result<std::sync::RwLockWriteGuard<'_, ()>> {
        for _ in 0..12 {
            if self.migration.blocked.load(Ordering::Acquire) || self.migration_busy() {
                break;
            }
            if let Ok(write) = self.migration.gate.try_write() {
                if !self.migration.blocked.load(Ordering::Acquire) && !self.migration_busy() {
                    return Ok(write);
                }
                break;
            }
            std::thread::sleep(std::time::Duration::from_millis(12));
        }
        Err("STORAGE_BUSY".into())
    }

    /// Window close must not interrupt a storage write or data relocation.
    pub fn data_write_busy(&self) -> bool {
        self.migration.gate.try_read().is_err() || self.migration_busy()
    }

    pub fn migration_busy(&self) -> bool {
        self.migration.ctl().view.busy
    }
    fn inspect_vault(&self, state: &mut State) -> Result<()> {
        let (items, bad) = vault::list(&self.data)?;
        state.rollback_id =
            profiles::load_key(&self.data, UNDO)?.filter(|s| items.iter().any(|i| i.id == *s));
        state.backups = items;
        if bad > 0 && state.message.is_empty() {
            state.message =
                "Некоторые копии повреждены и скрыты. Проверь папку резервных копий.".into()
        }
        Ok(())
    }
    pub fn migration(
        self: &Arc<Self>,
        op: Op,
        pick: impl FnOnce() -> Result<Option<PathBuf>>,
    ) -> Result<State> {
        let rt = &self.migration;
        let mut ctl = rt.ctl();
        if ctl.source.as_os_str().is_empty() {
            ctl.source = self.data.with_file_name("BlockHarbor");
            ctl.view.source = ctl.source.display().to_string();
        }
        if ctl.view.busy {
            if matches!(op, Op::Cancel {}) && ctl.view.cancellable {
                rt.abort.store(true, Ordering::Release);
                ctl.view.cancellable = false;
                ctl.view.phase = "Отменяем операцию…".into();
            } else if !matches!(op, Op::Status {} | Op::Cancel {}) {
                return Err(BUSY.into());
            }
            ctl.view.bytes = rt.bytes.load(Ordering::Relaxed);
            return Ok(ctl.view.clone());
        }
        if rt.blocked.load(Ordering::Acquire) {
            return Err(BLOCKED.into());
        }
        if ctl
            .receipt
            .as_ref()
            .is_some_and(|r| r.when.elapsed() > Duration::from_secs(30 * 60))
        {
            ctl.receipt = None;
            ctl.view.preview = None;
        }
        if matches!(op, Op::Status {} | Op::Cancel {} | Op::Ack {}) || ctl.view.reload {
            if matches!(op, Op::Ack {}) {
                ctl.view.reload = false;
                ctl.view.message.clear()
            }
            if let Err(e) = self.inspect_vault(&mut ctl.view) {
                ctl.view.error = e
            }
            return Ok(ctl.view.clone());
        }
        let source = ctl.source.clone();
        let task = match op {
            Op::Pick {} => {
                // The native dialog owns no database handles. Release the mutex
                // while it is open so the UI thread can still handle Close.
                ctl.view.busy = true;
                ctl.view.phase = "Выбери папку BlockHarbor 3.x".into();
                drop(ctl);
                let result = pick();
                let mut ctl = rt.ctl();
                ctl.view.busy = false;
                if let Some(p) = result? {
                    valid_source(&self.data, &p)?;
                    ctl.source = p;
                    ctl.view.source = ctl.source.display().to_string();
                    ctl.view.error.clear();
                    ctl.view.message.clear();
                    ctl.receipt = None;
                    ctl.view.preview = None;
                }
                return Ok(ctl.view.clone());
            }
            Op::Open {} => {
                crate::mods::native::folder(&vault::vault(&self.data, true)?)?;
                return Ok(ctl.view.clone());
            }
            Op::Verify { id } if vault::valid_id(&id) => Task::Verify(id),
            Op::Preview { action, id }
                if match action {
                    Action::Restore => id.as_deref().is_some_and(vault::valid_id),
                    _ => id.is_none(),
                } =>
            {
                Task::Preview { action, id, source }
            }
            Op::Apply { token }
                if ctl
                    .receipt
                    .as_ref()
                    .is_some_and(|r| r.preview.token == token && r.preview.can_apply) =>
            {
                Task::Apply(ctl.receipt.take().ok_or(INVALID)?)
            }
            _ => return Err(INVALID.into()),
        };
        ctl.receipt = None;
        ctl.view.preview = None;
        ctl.view.error.clear();
        ctl.view.message.clear();
        ctl.view.phase = "Проверяем данные…".into();
        ctl.view.busy = true;
        ctl.view.cancellable = true;
        ctl.view.bytes = 0;
        rt.bytes.store(0, Ordering::Relaxed);
        rt.abort.store(false, Ordering::Release);
        let service = self.clone();
        if let Err(e) = std::thread::Builder::new()
            .name("bh-data".into())
            .spawn(move || service.run_task(task))
        {
            ctl.view.busy = false;
            ctl.view.cancellable = false;
            return Err(disk(e));
        }
        Ok(ctl.view.clone())
    }
}
