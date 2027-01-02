//! Single writer for one Dev4 tree. Validate every user-supplied network target.
pub mod compatibility;
#[cfg(test)]
mod concurrency;
pub mod coop;
mod diagnostics;
pub mod drops;
mod follow_game;
pub mod hub;
mod integrity;
mod join;
pub mod media;
pub mod migration;
mod network;
mod port;
pub(crate) mod weekly;
pub use join::JoinRequest;
mod mods;
mod packs;
use crate::{auth, NetworkMode};
mod preferences;
pub(crate) use preferences::maximum as maximum_memory_mb;
pub(crate) mod render;
mod session;
pub use session::slots::SlotOp;
pub mod skins;
pub mod storage;
mod visual;
mod worlds;
use crate::{
    atomic_write, disk, ensure_real, fabric, forge, java, minecraft,
    profiles::{self, Op, Profile},
    safe_part, safe_rel, Ctx, Result,
};
use preferences::Player;
use serde::{Deserialize, Serialize};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex, MutexGuard, OnceLock,
};

#[derive(Serialize, Deserialize, Clone, PartialEq, Eq)]
pub struct Game {
    pub id: String,
    #[serde(rename = "type")]
    pub kind: String,
}

pub fn versions() -> Result<&'static [Game]> {
    #[derive(Deserialize)]
    struct Manifest {
        versions: Vec<Game>,
    }
    static CATALOG: OnceLock<Result<Vec<Game>>> = OnceLock::new();
    CATALOG
        .get_or_init(|| {
            serde_json::from_slice::<Manifest>(include_bytes!("mojang.json"))
                .map(|m| m.versions)
                .map_err(|_| "Не удалось прочитать каталог Minecraft.".to_owned())
        })
        .as_ref()
        .map(Vec::as_slice)
        .map_err(Clone::clone)
}
pub(crate) fn known(game: &str) -> Result<()> {
    if !safe_part(game)
        || (!versions()?.iter().any(|g| g.id == game) && weekly::entry(game).is_none())
    {
        return Err("Версия отсутствует в каталоге Minecraft.".into());
    }
    Ok(())
}
fn choices(ctx: &Ctx, game: &str, loader: &str) -> Result<Vec<String>> {
    match loader {
        "vanilla" => Ok(Vec::new()),
        "fabric" => fabric::versions(ctx, game, loader),
        "forge" | "neoforge" => forge::versions(ctx, game, loader),
        _ => Err("Неизвестный загрузчик.".into()),
    }
}
#[derive(Default, Serialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct Progress {
    pub kind: String,
    pub playing: bool,
    pub lan_patch: bool,
    /// One head per simultaneously running build. Each head refers to its
    /// own primary JVM (or first surviving private window), never a PID from IPC.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub other_games: Vec<Progress>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub failed_launch: Option<String>,
    // During a foreground operation, keep the observed process independent
    // of the target instance. The desktop can recover both after a reload.
    #[serde(skip_serializing_if = "Option::is_none")]
    session: Option<Box<Progress>>,
    #[serde(skip)]
    finalizing: bool,
    pub pid: Option<u32>,
    // Process creation FILETIME and owned Java path never enter the WebView.
    #[serde(skip)]
    process_identity: Option<(u64, String)>,
    pub exit_code: Option<i32>,
    pub id: String,
    pub running: bool,
    pub stage: String,
    pub done: u64,
    pub total: u64,
    pub error: Option<String>,
    pub build_issue: bool,
    pub warning: Option<String>,
    pub cancelled: bool,
    pub success: bool,
}
impl Progress {
    // Writers are still serialized. Downloads capture their destination and
    // options on entry, so unrelated UI edits do not change the running task.
    // Unknown operations, auth and process transitions stay exclusive.
    fn background_download(&self) -> bool {
        self.running
            && !self.playing
            && matches!(
                self.kind.as_str(),
                "install" | "mods" | "visual" | "packs" | "worlds" | "diagnostics"
            )
    }

    fn locks_settings(&self) -> bool {
        self.running && !self.background_download()
    }
    fn game(&self) -> Option<&Progress> {
        self.session.as_deref().or(self.playing.then_some(self))
    }
    fn uses(&self, id: &str) -> bool {
        self.game_for(id).is_some()
    }
    fn games(&self) -> impl Iterator<Item = &Progress> {
        self.game()
            .into_iter()
            .flat_map(|g| std::iter::once(g).chain(&g.other_games))
    }
    fn game_for(&self, id: &str) -> Option<&Progress> {
        self.games().find(|g| g.id == id)
    }
    fn coop_available(&self, id: &str) -> bool {
        !self.running || (self.uses(id) && self.background_download() && self.id != id)
    }
    fn begin_work(&mut self, mut task: Progress) -> Progress {
        debug_assert!(!self.running && self.session.is_none());
        if self.playing {
            task.session = Some(Box::new(self.clone()));
        }
        std::mem::replace(self, task)
    }
}
#[derive(Serialize, Deserialize, Clone, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
struct Receipt {
    id: String,
    game: String,
    loader: String,
    pin: Option<String>,
    target: String,
    java: String,
    java_major: u64,
    complete: bool,
}
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Build {
    #[serde(flatten)]
    pub profile: Profile,
    pub installed: bool,
    pub installed_version: Option<String>,
    pub java_major: Option<u64>,
    pub extra_game_folders: bool,
}
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Library {
    pub network_mode: NetworkMode,
    pub nickname: String,
    pub memory_mb: u32,
    pub recommended_mb: u32,
    pub max_memory_mb: u32,
    pub auto_memory: bool,
    pub profiles: Vec<Build>,
    pub deleted: Vec<Build>,
    pub active: String,
    // While a game is running, active remains the previously selected build.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub created_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub home: Option<String>,
    pub season: String,
    pub starter_enabled: bool,
}
fn marker(data: &Path, p: &Profile, deleted: bool) -> PathBuf {
    data.join(if deleted {
        "deleted-instances"
    } else {
        "instances"
    })
    .join(&p.id)
    .join("bh-install.json")
}
fn previous(path: &Path, p: &Profile) -> Option<Receipt> {
    ensure_real(path).ok()?;
    let mut bytes = Vec::new();
    File::open(path)
        .ok()?
        .take(8193)
        .read_to_end(&mut bytes)
        .ok()?;
    if bytes.len() > 8192 {
        return None;
    }
    let r: Receipt = serde_json::from_slice(&bytes).ok()?;
    let pin_ok = match &r.pin {
        Some(v) => {
            p.loader != "vanilla"
                && safe_part(v)
                && p.loader_version.as_ref().is_none_or(|s| s == v)
        }
        None => p.loader == "vanilla",
    };
    (r.id == p.id
        && r.game == p.version
        && r.loader == p.loader
        && pin_ok
        && safe_part(&r.target)
        && safe_rel(&r.java)
        && r.java.starts_with("runtime/")
        && r.java.ends_with("/bin/java.exe"))
    .then_some(r)
}
/// Only diagnose an installed runtime when the receipt belongs to this exact build.
pub(crate) fn installed_runtime(root: &Path, p: &Profile) -> Option<(Option<String>, u64)> {
    previous(&root.join("bh-install.json"), p)
        .filter(|r| r.complete)
        .map(|r| (r.pin, r.java_major))
}

fn exists(path: &Path) -> bool {
    ensure_real(path).is_ok() && fs::metadata(path).is_ok_and(|m| m.is_file() && m.len() > 0)
}
fn decorate(data: &Path, p: Profile, deleted: bool) -> Build {
    decorate_with(data, p, deleted, exists)
}
// One library snapshot can contain many profiles using the exact same
// runtime, vanilla client and metadata. Never share checks with a launch,
// subsequent snapshot, marker, or another instance's save directory.
fn snapshot_probe(mut test: impl FnMut(&Path) -> bool) -> impl FnMut(&Path) -> bool {
    let mut files = std::collections::HashMap::<std::ffi::OsString,bool>::new();
    move |path| {
        if let Some(&value) = files.get(path.as_os_str()) { return value; }
        let value = test(path);
        files.insert(path.as_os_str().to_owned(),value);
        value
    }
}
fn decorate_with(data: &Path, p: Profile, deleted: bool, mut exists: impl FnMut(&Path) -> bool) -> Build {
    let game = data.join("game");
    let r = previous(&marker(data, &p, deleted), &p).filter(|r| {
        let v = game.join("versions");
        r.complete
            && exists(&game.join(&r.java))
            && exists(&v.join(&r.target).join(format!("{}.json", r.target)))
            && exists(&v.join(&p.version).join(format!("{}.json", p.version)))
            && exists(&v.join(&p.version).join(format!("{}.jar", p.version)))
    });
    Build {
        extra_game_folders: !deleted && session::slots::has_folders(data, &p.id),
        profile: p,
        installed: r.is_some(),
        installed_version: r.as_ref().and_then(|r| r.pin.clone()),
        java_major: r.map(|r| r.java_major),
    }
}
fn save(path: &Path, r: &Receipt) -> Result<()> {
    atomic_write(
        path,
        &serde_json::to_vec(r).map_err(|_| "Не удалось записать результат установки.")?,
    )
}
fn prepare(ctx: &Ctx, p: &Profile, old: Option<&Receipt>) -> Result<Option<String>> {
    known(&p.version)?;
    if p.loader == "vanilla" {
        return Ok(None);
    }
    if let Some(r) = old {
        return Ok(r.pin.clone());
    }
    ctx.progress("Проверяем совместимость загрузчика", 0, 1);
    let pin = if let Some(v) = &p.loader_version {
        if !forge::pinned(&p.version, &p.loader, v)
            && !choices(ctx, &p.version, &p.loader)?.contains(v)
        {
            return Err("Выбранная версия загрузчика недоступна для этой версии Minecraft.".into());
        }
        v.clone()
    } else if matches!(p.loader.as_str(), "fabric") {
        fabric::recommended(ctx, &p.version, &p.loader)?
    } else {
        forge::recommended(ctx, &p.version, &p.loader)?
    };
    ctx.check()?;
    Ok(Some(pin))
}
fn run(data: &Path, ctx: &Ctx, p: &Profile) -> Result<()> {
    let path = marker(data, p, false);
    install_at(data, ctx, p, path.clone())?;
    // Retry an interrupted first setup. Optional add-ons must never
    // invalidate a working base game or change existing builds.
    if matches!(p.loader.as_str(), "forge" | "neoforge" | "fabric")
        && crate::mods::starter_pending(data, p)
    {
        let (stop, history) = ctx.starter_io();
        let mut actual = p.clone();
        if let Some(r) = previous(&path, p) {
            actual.loader_version = r.pin;
        }
        let w = crate::mods::Work {
            data,
            root: data.join("instances").join(&p.id),
            p: &actual,
            stop,
            history,
            mode: auth::network(data)?,
            stage: &|s, d, t| ctx.progress(s, d, t),
        };
        let _ = w.optimize();
    }
    ctx.check()
}

// Internal runtime receipts use their own fixed cache location. The
// installer, Mojang manifest and executable verification are identical.
fn install_at(data: &Path, ctx: &Ctx, p: &Profile, path: PathBuf) -> Result<()> {
    ensure_real(&path)?;
    // Per-file replacements are atomic. Retain the last completed installation
    // through cancellation or a transient error. Verification reports separately.
    let old = previous(&path, p);
    let pin = prepare(ctx, p, old.as_ref())?;
    let meta = minecraft::install(ctx, &p.version)?;
    let java = java::install(ctx, &meta)?;
    // Integration tests on Unix prepare a Windows installation using a host JVM
    // for the installer processors only. The recorded runtime is always Mojang's.
    #[cfg(all(test, unix))]
    let processor = std::env::var_os("BH_TEST_PROCESSOR_JAVA").map(PathBuf::from);
    #[cfg(all(test, unix))]
    let processor_java = processor.as_deref().unwrap_or(&java);
    #[cfg(not(all(test, unix)))]
    let processor_java = &java;
    let target = match p.loader.as_str() {
        "vanilla" => p.version.clone(),
        "fabric" => fabric::install(ctx, &p.version, &p.loader, pin.as_deref())?,
        "forge" | "neoforge" => {
            forge::install(ctx, &p.version, &p.loader, pin.as_deref(), processor_java)?
        }
        _ => return Err("Неизвестный загрузчик.".into()),
    };
    let java = java
        .strip_prefix(&ctx.root)
        .ok()
        .and_then(Path::to_str)
        .ok_or("Не удалось определить путь Java.")?
        .replace('\\', "/");
    if !safe_part(&target)
        || !safe_rel(&java)
        || !exists(&ctx.resolve(Path::new(&format!("versions/{target}/{target}.json")))?)
    {
        return Err("Нет итогового профиля для установки.".into());
    }
    let r = Receipt {
        id: p.id.clone(),
        game: p.version.clone(),
        loader: p.loader.clone(),
        pin,
        target,
        java,
        java_major: meta["javaVersion"]["majorVersion"].as_u64().unwrap_or(8),
        complete: true,
    };
    ctx.check()?;
    integrity::record(data, ctx, &r)?;
    save(&path, &r)
}

pub struct Manager {
    transfers: crate::transfer::history::History,
    migration: migration::Runtime,
    drops: Mutex<drops::Inbox>,
    home_cache: Mutex<hub::Cache>,
    game_windows: Mutex<session::slots::Book>,
    compatibility_lock: Mutex<()>,
    maintenance: Mutex<crate::maintenance::Runtime>,
    updater: OnceLock<std::sync::mpsc::SyncSender<()>>,
    coop: Mutex<coop::Rooms>,
    invite_chat: Mutex<std::collections::BTreeMap<String, std::sync::Weak<coop::chat::Channel>>>,
    wardrobe: Mutex<()>,
    outfit_revision: std::sync::atomic::AtomicU64,
    diagnostic_approval: Mutex<Option<diagnostics::Approval>>,
    visual_query: Mutex<Option<Arc<AtomicBool>>>,
    world_query: Mutex<Option<Arc<AtomicBool>>>,
    map_query: Mutex<Option<Arc<crate::worlds::MapPage>>>,
    visual_pending: Mutex<Option<crate::visual::Pending>>,
    world_pending: Mutex<Option<crate::worlds::Pending>>,
    media_pending: Mutex<Option<media::Pending>>,
    pack_query: Mutex<Option<Arc<AtomicBool>>>,
    pack_pending: Mutex<Option<crate::packs::Pending>>,
    mod_query: Mutex<Option<Arc<AtomicBool>>>,
    update_scan: Mutex<Option<Arc<AtomicBool>>>,
    mod_pending: Mutex<Option<crate::mods::Session>>,
    data: PathBuf,
    storage_preview: Mutex<Option<storage::Preview>>,
    storage_totals: Mutex<storage::Totals>,
    tree_lock: File,
    recommended_mb: u32,
    job: Mutex<Progress>,
    writer_done: std::sync::Condvar,
    stop: Arc<AtomicBool>,
    listings: Mutex<Option<Arc<AtomicBool>>>,
}
impl Drop for Manager {
    fn drop(&mut self) {
        self.coop
            .get_mut()
            .unwrap_or_else(|e| e.into_inner())
            .shutdown();
        // Release ownership explicitly. A concurrent fork may briefly retain a
        // duplicate descriptor until exec even with close-on-exec enabled.
        self.visual_pending
            .get_mut()
            .unwrap_or_else(|e| e.into_inner())
            .take();
        let _ = self.tree_lock.unlock();
    }
}

pub enum Boot {
    Open(Arc<Manager>, Option<String>),
    Redirect(PathBuf),
}

/// Recovery for one profile is ordered, but each verified instance id has
/// its own directory and journal. Keep the tree lock and join all workers
/// before exposing the manager. On a thread creation failure the calling
/// thread still consumes the entire unclaimed tail.
fn recover_profiles(profiles: &[Profile], recover: impl Fn(&str) + Sync) {
    use std::{collections::HashSet, sync::atomic::AtomicUsize, thread};
    // The normal SQLite snapshot contains unique lower-case hex ids.
    // Even a damaged database must not start two writers on one directory.
    let mut seen = HashSet::new();
    if profiles.len() < 4 || !profiles.iter().all(|p| seen.insert(p.id.as_str())) {
        for p in profiles {
            recover(&p.id);
        }
        return;
    }
    let cursor = AtomicUsize::new(0);
    let drain = || {
        while let Some(p) = profiles.get(cursor.fetch_add(1, Ordering::Relaxed)) {
            recover(&p.id);
        }
    };
    thread::scope(|scope| {
        // At most two additional workers, even with thousands of instances.
        for _ in 0..(profiles.len() / 4).min(2) {
            if thread::Builder::new()
                .name("bh-recover".into())
                .spawn_scoped(scope, drain)
                .is_err()
            {
                break;
            }
        }
        drain();
    });
}

impl Manager {
    pub fn open(data: PathBuf) -> Result<Arc<Self>> {
        let lock = Self::lock_tree(&data)?;
        Self::open_locked(data, lock)
    }
    pub fn desktop(data: PathBuf) -> Result<Boot> {
        Self::desktop_with_status(data, |_| {})
    }

    pub fn desktop_with_status(data: PathBuf, indicator: fn(bool)) -> Result<Boot> {
        weekly::restore(&data);
        let lock = Self::lock_tree(&data)?;
        let current = crate::maintenance::current_dir()?;
        let root = data.join("updates");
        let busy = session::unfinished(&data)?;
        let warning = match crate::maintenance::launch_target(&root, &current, busy) {
            Ok(Some(exe)) => {
                lock.unlock().map_err(disk)?;
                return Ok(Boot::Redirect(exe));
            }
            Ok(None) => None,
            Err(error) => {
                if crate::maintenance::managed(&root, &current) {
                    return Err(error);
                }
                Some(error)
            }
        };
        let upgrading = migration::legacy_present(&data);
        if upgrading && !data.join("settings.sqlite3").try_exists().map_err(disk)? {
            profiles::prepare_upgrade(&data)?;
        }
        let service = Self::open_locked(data, lock)?;
        let mut notices = warning.map(|e| format!("Обновление не применено. {e}")).into_iter().collect::<Vec<_>>();
        if upgrading {
            if let Some(note) = service.upgrade_legacy(indicator)? {
                notices.push(note);
            }
            if let Err(e) = crate::maintenance::inherit_legacy_preference(&service.data) {
                notices.push(e);
            }
        }
        Ok(Boot::Open(service, (!notices.is_empty()).then(|| notices.join("\n"))))
    }
    /// The installer must keep this guard through the last filesystem change.
    /// No account is touched during install, repair or application-only removal.
    pub fn setup_lock(data: &Path, forget_account: bool) -> Result<File> {
        let guard = Self::lock_tree(data)?;
        if session::unfinished(data)? {
            return Err("Закрой Minecraft. При необходимости открой и закрой лаунчер.".into());
        }
        #[cfg(not(windows))]
        let _ = forget_account;
        #[cfg(windows)]
        if forget_account && data.join("settings.sqlite3").try_exists().map_err(disk)? {
            auth::forget_legacy(data)?;
            crate::curse_access::forget_legacy()?;
        }
        Ok(guard)
    }
    fn lock_tree(data: &Path) -> Result<File> {
        if !data.is_absolute() || data.file_name() != Some("BlockHarbor-4".as_ref()) {
            return Err("Нужна отдельная папка BlockHarbor.".into());
        }
        let path = data.join("development.lock");
        ensure_real(&path)?;
        fs::create_dir_all(data).map_err(disk)?;
        let lock = File::options()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(path)
            .map_err(disk)?;
        lock.try_lock()
            .map_err(|_| "Другая копия BlockHarbor уже использует папку сборок.")?;
        migration::recover(data)?;
        Ok(lock)
    }
    fn open_locked(data: PathBuf, lock: File) -> Result<Arc<Self>> {
        // Recovery has exclusive ownership. A recovered import may only
        // discard an uncommitted staging directory, never publish a profile.
        let startup_profiles = profiles::state(&data)?.profiles;
        for p in &startup_profiles {
            if crate::safe_part(&p.id) {
                let _ = render::update(&data.join("instances").join(&p.id), &[]);
            }
        }
        let service = Arc::new(Self {
            transfers: Default::default(),
            migration: migration::Runtime::default(),
            drops: Mutex::default(),
            home_cache: Mutex::default(),
            game_windows: Mutex::default(),
            maintenance: Mutex::default(),
            updater: OnceLock::new(),
            compatibility_lock: Mutex::default(),
            coop: Mutex::default(),
            invite_chat: Mutex::default(),
            wardrobe: Mutex::default(),
            outfit_revision: std::sync::atomic::AtomicU64::new(1),
            visual_query: Mutex::new(None),
            world_query: Mutex::new(None),
            map_query: Mutex::new(None),
            diagnostic_approval: Mutex::new(None),
            visual_pending: Mutex::new(None),
            world_pending: Mutex::new(None),
            media_pending: Mutex::default(),
            pack_query: Mutex::new(None),
            pack_pending: Mutex::new(None),
            mod_query: Mutex::new(None),
            update_scan: Mutex::new(None),
            mod_pending: Mutex::new(None),
            data,
            storage_preview: Mutex::default(),
            storage_totals: Mutex::default(),
            tree_lock: lock,
            recommended_mb: preferences::recommended(),
            job: Mutex::new(Progress::default()),
            writer_done: std::sync::Condvar::new(),
            stop: Arc::new(AtomicBool::new(false)),
            listings: Mutex::new(None),
        });
        join::discard_interrupted(&service.data);
        service.restore_game()?;
        if !service.progress().playing && !service.progress().running {
            // A locked staging file must not block other profiles. Recovery
            // is mandatory before the next import can reserve a new id.
            let _ = profiles::importing::recover(&service.data);
            let instances = service.data.join("instances");
            recover_profiles(&startup_profiles, |id| {
                let root = instances.join(id);
                // A locked JAR in one profile must not prevent using others.
                // The same recovery is mandatory on access and before starting Java.
                let _ = crate::visual::recover(&root);
                crate::visual::clean_previews(&root);
                let _ = crate::worlds::recover(&root);
                let _ = crate::mods::recover(&root);
                crate::mods::clean_previews(&root);
            });
        }
        Ok(service)
    }
    fn job(&self) -> MutexGuard<'_, Progress> {
        self.job.lock().unwrap_or_else(|e| e.into_inner())
    }
    fn finish_work(&self, previous: Progress) {
        *self.job() = previous;
        self.writer_done.notify_all();
    }
    // Never restore a previous launch after its monitor has committed exit.
    // Waiting releases the mutex used by progress, cancel and the worker.
    fn wait_for_writer(&self) -> MutexGuard<'_, Progress> {
        self.writer_done
            .wait_while(self.job(), |j| j.session.is_some())
            .unwrap_or_else(|e| e.into_inner())
    }
    // If a plan for B resolves as A exits, wait for A's final backup.
    // Do not lose B's one-shot approval or treat an unrelated job as done.
    fn writer_slot(&self) -> MutexGuard<'_, Progress> {
        self.writer_done
            .wait_while(self.job(), |j| j.finalizing)
            .unwrap_or_else(|e| e.into_inner())
    }
    pub fn library(&self, op: Option<Op>) -> Result<Library> {
        let guard = self.job();
        let (state, db, created_id) = if let Some(op) = op {
            let parallel_create = guard.game().filter(|_| matches!(op, Op::Create { .. }));
            // Editing a different profile must never change the identity of
            // the running JVM or redirect a Steam session to another folder.
            if let Op::TrashAll { ids } | Op::TrashSelected { ids } = &op {
                if guard.running
                    || guard.games().next().is_some()
                    || session::unfinished(&self.data).unwrap_or(true)
                    || ids.iter().any(|id| self.bridge().using_profile(id))
                {
                    return Err("Сначала закрой игру и лобби и дождись завершения загрузок.".into());
                }
            }
            if let Op::Delete { id } = &op {
                if guard.uses(id) || self.bridge().using_profile(id) {
                    return Err("Закрой игру или лобби этой сборки перед удалением.".into());
                }
            }
            if guard.running && !guard.background_download() {
                return Err("Дождись завершения операции или отмени её.".into());
            }
            if guard.running && matches!(&op, Op::Delete { id } if id == &guard.id) {
                return Err(
                    "Эта сборка сейчас используется. Дождись завершения операции или отмени её."
                        .into(),
                );
            }
            if let Op::Create { version, .. } = &op {
                known(version)?;
            }
            if let Some(game) = parallel_create {
                profiles::operate(&self.data, Some(op), Some(&game.id))?
            } else {
                // A download can hold the pending-plan mutex during its
                // progress callback (which needs job). Never invert that
                // order here. Each plan is also scoped to a validated id.
                if !guard.running
                    && matches!(
                        &op,
                        Op::Create { .. }
                            | Op::Select { .. }
                            | Op::SelectContext { .. }
                            | Op::Delete { .. }
                            | Op::TrashAll { .. }
                            | Op::TrashSelected { .. }
                            | Op::Restore { .. }
                    )
                {
                    self.media_pending
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .take();
                    // A queued file drop already has explicit user intent.
                    // Preserve it across navigation between staging and
                    // commit. Destructive edits still expire on navigation.
                    {
                        let mut slot = self
                            .visual_pending
                            .lock()
                            .unwrap_or_else(|e| e.into_inner());
                        if !matches!(
                            op,
                            Op::Select { .. } | Op::SelectContext { .. } | Op::Create { .. } | Op::Restore { .. }
                        ) || !slot
                            .as_ref()
                            .is_some_and(crate::visual::Pending::active_drop)
                        {
                            slot.take();
                        }
                    }
                    if matches!(
                        op,
                        Op::Delete { .. } | Op::TrashAll { .. } | Op::TrashSelected { .. }
                    ) {
                        self.mod_pending
                            .lock()
                            .unwrap_or_else(|e| e.into_inner())
                            .take();
                    }
                    self.diagnostic_approval
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .take();
                }
                profiles::operate(&self.data, Some(op), None)?
            }
        } else {
            profiles::operate(&self.data, None, None)?
        };
        let mut probe = snapshot_probe(exists);
        let mut list = |v: Vec<Profile>, d| v.into_iter()
            .map(|p| decorate_with(&self.data, p, d, &mut probe)).collect();
        let (player, auto_memory) = Player::resolved_from(&db, self.recommended_mb)?;
        Ok(Library {
            network_mode: auth::network_from(&db)?,
            nickname: player.nickname,
            memory_mb: player.memory_mb,
            auto_memory,
            recommended_mb: self.recommended_mb,
            max_memory_mb: preferences::maximum(),
            profiles: list(state.profiles, false),
            deleted: list(state.deleted, true),
            active: state.active,
            created_id,
            home: state.home,
            season: state.season,
            // Existing explicit choices survive updates. Do not infer consent from
            // a missing legacy setting or change any existing per-build receipts.
            starter_enabled: profiles::setting(&db, "bh4:starterEnabled")?.as_deref() == Some("1"),
        })
    }
    pub fn loaders(&self, game: &str, loader: &str) -> Result<Vec<String>> {
        known(game)?;
        let stop = Arc::new(AtomicBool::new(false));
        let old = self
            .listings
            .lock()
            .map_err(|_| "Каталог сейчас недоступен.")?
            .replace(stop.clone());
        if let Some(old) = old {
            old.store(true, Ordering::Release);
        }
        if let Some(list) = weekly::fresh_loader(&self.data.join("game"), game, loader)? {
            return Ok(list);
        }
        let ctx = Ctx::with_network(
            self.data.join("game"),
            stop,
            auth::network(&self.data)?,
            |_, _, _| {},
        )?
        .with_history(&self.transfers);
        weekly::loader_versions(&ctx, game, loader)
    }
    pub fn progress(&self) -> Progress {
        self.job().clone()
    }
    /// Return the live job immediately when idle or between progress
    /// updates. On contention, the caller can dispatch the ordinary read
    /// on a blocking worker without stalling the async command executor.
    pub fn try_progress(&self) -> Option<Progress> {
        self.job.try_lock().ok().map(|job| job.clone())
    }
    pub fn cancel(&self) {
        let job = self.job();
        if job.running {
            self.stop.store(true, Ordering::Release);
        }
    }
    /// Run on the desktop blocking pool. The caller owns this request's
    /// completion, even if the game's last window exits during a download.
    pub fn install_beside_game(self: &Arc<Self>, id: &str) -> Result<()> {
        let mut job = self.writer_slot();
        if job.running || job.uses(id) || self.bridge().using_profile(id) {
            return Err("Сборка уже используется. Выбери другую сборку.".into());
        }
        let profile = profiles::get(&self.data, id)?;
        known(&profile.version)?;
        self.stop.store(false, Ordering::Release);
        let previous = job.begin_work(Progress {
            kind: "install".into(),
            running: true,
            id: id.into(),
            stage: "Подготовка".into(),
            ..Default::default()
        });
        drop(job);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let worker = Arc::clone(self);
            let ctx = Ctx::with_network(
                self.data.join("game"),
                self.stop.clone(),
                auth::network(&self.data)?,
                move |s, d, t| {
                    let mut j = worker.job();
                    j.stage = s.into();
                    j.done = d;
                    j.total = t;
                },
            )?
            .with_history(&self.transfers)
            .with_legacy_cache(&self.data);
            run(&self.data, &ctx, &profile)
        }))
        .unwrap_or_else(|_| Err("Не удалось завершить установку сборки.".into()));
        if let Err(message) = &result {
            if !self.stop.load(Ordering::Acquire) {
                let stage = self.job().stage.clone();
                let _ = crate::diagnostics::history::failure_at(
                    &self.data, &profile, "install", message, &stage,
                );
            }
        }
        self.finish_work(previous);
        result
    }
    pub fn start(self: &Arc<Self>, id: &str) -> Result<()> {
        self.schedule(id, false, None, None)
    }
    pub fn launch(self: &Arc<Self>, id: &str) -> Result<()> {
        self.schedule(id, true, None, None)
    }
    pub fn launch_with_approval(
        self: &Arc<Self>,
        id: &str,
        approval: Option<String>,
    ) -> Result<()> {
        self.schedule(id, true, approval, None)
    }
    pub fn launch_request(
        self: &Arc<Self>,
        id: &str,
        approval: Option<String>,
        join: Option<JoinRequest>,
    ) -> Result<()> {
        self.schedule(id, true, approval, join)
    }
    fn schedule(
        self: &Arc<Self>,
        id: &str,
        launch: bool,
        approval: Option<String>,
        join: Option<JoinRequest>,
    ) -> Result<()> {
        let mut job = self.job();
        if job.uses(id) || (job.playing && !launch) {
            return Err("Игра уже запущена.".into());
        }
        if job.running {
            return Err("Уже выполняется другая операция.".into());
        }
        let profile = profiles::get(&self.data, id)?;
        known(&profile.version)?;
        let player = Player::read(&self.data, self.recommended_mb)?;
        if launch {
            player.validate(true)?;
            if !decorate(&self.data, profile.clone(), false).installed {
                return Err("Сначала установи файлы сборки.".into());
            }
        }
        let kind = if launch { "launch" } else { "install" };
        self.stop.store(false, Ordering::Release);
        let previous = job.begin_work(Progress {
            kind: kind.into(),
            id: id.to_owned(),
            running: true,
            stage: "Подготовка".into(),
            ..Progress::default()
        });
        let worker = Arc::clone(self);
        let spawn = std::thread::Builder::new()
            .name(kind.into())
            .spawn(move || {
                let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                    let owner = Arc::clone(&worker);
                    let ctx = Ctx::with_network(
                        worker.data.join("game"),
                        worker.stop.clone(),
                        auth::network(&worker.data)?,
                        move |s, d, t| {
                            let mut job = owner.job();
                            job.stage = s.into();
                            job.done = d;
                            job.total = t;
                        },
                    )?
                    .with_history(&worker.transfers);
                    if launch {
                        // Do not change a guest's negotiated manifest or an approved
                        // diagnostic snapshot. An optional first-run repair can retry
                        // after a network outage without preventing an offline launch.
                        if profile.loader == "fabric" && join.is_none() && approval.is_none() {
                            let (stop, history) = ctx.starter_io();
                            let _ = crate::mods::Work {
                                data: &worker.data,
                                root: worker.data.join("instances").join(&profile.id),
                                p: &profile,
                                stop,
                                history,
                                mode: auth::network(&worker.data)?,
                                stage: &|s, d, t| ctx.progress(s, d, t),
                            }
                            .complete_fabric_starter();
                            ctx.check()?;
                        }
                        worker.check_launch(&profile, approval.as_deref())?;
                        worker.play(&ctx, &profile, &player, join)
                    } else {
                        let ctx = ctx.with_legacy_cache(&worker.data);
                        run(&worker.data, &ctx, &profile)
                    }
                }))
                .unwrap_or_else(|_| Err("Операция прервалась из-за внутренней ошибки.".into()));
                // monitor() publishes the final launch status. Do not overwrite
                // a newer job if another request was accepted in the meantime.
                if launch && result.is_ok() {
                    return;
                }
                if launch && result.is_err() {
                    worker.clear_solo(&profile.id);
                }
                if let Err(message) = &result {
                    if !worker.stop.load(Ordering::Acquire) && message != diagnostics::CHANGED {
                        let stage = worker.job().stage.clone();
                        let _ = crate::diagnostics::history::failure_at(
                            &worker.data,
                            &profile,
                            kind,
                            message,
                            &stage,
                        );
                    }
                }
                let mut job = worker.job();
                job.running = false;
                job.success = result.is_ok();
                job.cancelled = result.is_err() && worker.stop.load(Ordering::Acquire);
                if !job.cancelled {
                    job.error = result.err();
                    job.build_issue = job
                        .error
                        .as_deref()
                        .is_some_and(crate::diagnostics::history::build_issue);
                    if let Some(text) = job.error.take() {
                        job.error = Some(crate::diagnostics::history::preparation_error(text, &job.stage));
                    }
                }
                if let Some(mut live) = job.session.take() {
                    // Preparation of B failed, but A is still observed by its
                    // own monitor. Resume its queue and report B separately.
                    live.failed_launch = Some(profile.id);
                    live.error = job.error.take();
                    live.build_issue = job.build_issue;
                    *job = *live;
                    worker.writer_done.notify_all();
                }
            });
        if let Err(e) = spawn {
            *job = previous;
            self.writer_done.notify_all();
            return Err(disk(e));
        }
        Ok(())
    }
}

impl Manager {
    /// The window has flushed its preferences. Recheck native activity after
    /// acquiring the same exclusive gate used to move an installation.
    #[cfg(any(windows, test))]
    pub fn restart_update(&self, launch: impl FnOnce(&std::path::Path) -> Result<()>) -> Result<()> {
        self.move_installation(|| {
            if session::unfinished(&self.data)? {
                return Err("Дождись завершения игры.".into());
            }
            let runtime = self.maintenance.try_lock().map_err(|_| "Обновление занято.")?;
            runtime.restart_staged(&self.data, launch)
        })
    }

    pub fn maintenance(&self, op: crate::maintenance::Op) -> Result<serde_json::Value> {
        use crate::maintenance::Op;
        let mut runtime = self
            .maintenance
            .lock()
            .map_err(|_| "Перезапусти лаунчер.")?;
        // Never hold the game lock while Windows is showing its file chooser.
        let selection = if matches!(op, Op::Pick {}) {
            crate::maintenance::pick()?
        } else {
            None
        };
        let guard = self.job();
        let locked = if matches!(op, Op::Settings { .. }) {
            guard.locks_settings()
        } else {
            guard.running || guard.playing || self.bridge().in_room()
        };
        if !matches!(op, Op::Status {} | Op::Ready {}) && locked {
            return Err("Дождись завершения операций, выйди из игры и закрой лобби.".into());
        }
        let notify = matches!(op, Op::Settings { .. });
        let result = runtime.run(&self.data, op, selection)?;
        drop(guard);
        drop(runtime);
        if notify {
            if let Some(worker) = self.updater.get() {
                let _ = worker.try_send(());
            }
        }
        Ok(result)
    }
}

#[cfg(test)]
mod startup_recovery {
    #[test]
    fn duplicate_file_probes_are_scoped_to_one_library_snapshot() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("client.jar");
        std::fs::write(&file, b"client").unwrap();
        let mut reads = 0;
        {
            let mut exists = super::snapshot_probe(|p| { reads += 1; super::exists(p) });
            assert!(exists(&file));
            assert!(exists(&file));
            assert!(!exists(&dir.path().join("missing.jar")));
        }
        assert_eq!(reads, 2);
        std::fs::remove_file(&file).unwrap();
        assert!(!super::snapshot_probe(super::exists)(&file));
        assert!(!super::exists(&file));
    }
    use super::*;

    fn sample(n: usize) -> Profile {
        Profile {
            id: format!("{n:032x}"),
            name: n.to_string(),
            version: "1.20.1".into(),
            loader: "vanilla".into(),
            loader_version: None,
            favorite: false,
        }
    }

    #[test]
    fn every_instance_is_finished_once_before_return() {
        for count in [0, 1, 3, 4, 8, 71] {
            let profiles = (0..count).map(sample).collect::<Vec<_>>();
            let finished = Mutex::new(Vec::new());
            recover_profiles(&profiles, |id| {
                std::thread::yield_now();
                finished.lock().unwrap().push(id.to_owned());
            });
            let mut result = finished.into_inner().unwrap();
            result.sort_unstable();
            assert_eq!(
                result,
                profiles.into_iter().map(|p| p.id).collect::<Vec<_>>()
            );
        }
    }

    #[test]
    fn duplicate_roots_keep_original_single_writer_order() {
        let owner = std::thread::current().id();
        let ids = [8, 4, 6, 1, 4, 5, 0, 2];
        let profiles = ids.map(sample);
        let finished = Mutex::new(Vec::new());
        recover_profiles(&profiles, |id| {
            assert_eq!(owner, std::thread::current().id());
            finished
                .lock()
                .unwrap()
                .push(usize::from_str_radix(id, 16).unwrap());
        });
        assert_eq!(finished.into_inner().unwrap(), ids);
    }
}
