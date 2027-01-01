//! World operations are scoped to one active Development profile. The WebView
//! supplies exact names from the inventory and single-use confirmation tokens,
//! never archive paths, download URLs, loader libraries or restore destinations.
mod backup;
mod bundle;
mod curse;
pub(crate) use curse::MapPage;
pub(crate) mod datapacks;
mod paxi;
mod restore;
mod scan;
#[cfg(test)]
mod tests;
mod trash;

/// Share one save enumeration. Home doesn't need level data, icons or pack contents.
pub(crate) fn home_counts(root: &std::path::Path) -> (Option<usize>, Option<usize>) {
    let Ok(names) = scan::names(root) else {
        return (None, None);
    };
    let packs = names.iter().try_fold(0usize, |n, name| {
        datapacks::home_count(&root.join("saves").join(name).join("datapacks")).map(|k| n + k)
    });
    (Some(names.len()), packs.ok())
}

pub(crate) fn refresh_maps(data: &Path, mode: NetworkMode) -> Result<Value> {
    scan::maps::github::refresh(data, mode)
}

pub(crate) fn pinned_map(project: u32, file: u32) -> bool {
    scan::maps::pinned(project, file)
}

use crate::{
    disk, ensure_real,
    mods::native,
    profiles::{self, Profile},
    NetworkMode, Result,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};

fn yes() -> bool {
    true
}
#[derive(Deserialize)]
#[serde(
    tag = "action",
    rename_all = "camelCase",
    rename_all_fields = "camelCase",
    deny_unknown_fields
)]
pub enum Op {
    List {},
    InstalledWorlds {},
    DatapackTarget {
        world: String,
    },
    WorldBackups {
        world: String,
    },
    RestoreWorld {
        world: String,
        backup: String,
    },
    Maps {},
    MapCatalog {},
    MapIcons {
        worlds: Vec<String>,
        #[serde(default)]
        edge: Option<u16>,
    },
    RefreshMaps {},
    DownloadCatalogMap {
        project: String,
        key: String,
    },
    CurseAccess {},
    CurseSearch {
        query: String,
        category: u32,
        sort: u32,
        offset: u32,
        compatible: bool,
    },
    CurseFiles {
        project: u32,
        offset: u32,
        compatible: bool,
    },
    CurseIcon {
        project: u32,
    },
    InstallCurse {
        project: u32,
        file: u32,
    },
    ImportMap {
        #[serde(skip)]
        path: Option<std::path::PathBuf>,
    },
    DownloadMap {
        project: String,
    },
    Settings {
        before: bool,
        after: bool,
        keep: u32,
    },
    Backup {
        world: String,
        live: bool,
    },
    BackupAll {
        live: bool,
    },
    Restore {
        backup: String,
    },
    OpenBackup {},
    RestoreFile {
        token: String,
    },
    Rollback {
        world: String,
        token: String,
    },
    ReturnBackup { world: String, backup: String },
    RemoveBackup {
        world: String,
        backup: String,
    },
    Folder {
        world: Option<String>,
        backups: bool,
    },
    Rename {
        world: String,
        name: String,
    },
    Duplicate {
        world: String,
        name: String,
    },
    Trash {
        world: String,
    },
    Recover {
        token: String,
    },
    Search {
        query: String,
        sort: String,
        category: String,
        offset: u32,
    },
    Versions {
        project: String,
    },
    Remote {
        world: String,
        save_id: Option<String>,
        project: String,
        version: String,
    },
    Datapacks {
        world: Option<String>,
    },
    Local {
        #[serde(skip)]
        path: Option<std::path::PathBuf>,
        #[serde(deserialize_with = "target")]
        world: Option<String>,
    },
    Confirm {
        token: String,
        #[serde(default = "yes")]
        backup: bool,
    },
    Discard {
        token: String,
    },
    EditPacks {
        #[serde(deserialize_with = "target")]
        world: Option<String>,
        mode: crate::visual::Edit,
        files: Vec<PackTarget>,
    },
    RemovePack {
        #[serde(deserialize_with = "target")]
        world: Option<String>,
        file: String,
        sha512: String,
        #[serde(default = "yes")]
        backup: bool,
    },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PackTarget {
    file: String,
    sha512: String,
}

// Removal always requires an explicit target, even when it is JSON null.
// Omitting a world name must never turn a local change into a global one.
fn target<'de, D: serde::Deserializer<'de>>(d: D) -> std::result::Result<Option<String>, D::Error> {
    Option::<String>::deserialize(d)
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
struct Settings {
    before: bool,
    after: bool,
    keep: u32,
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            before: false,
            after: false,
            keep: 10,
        }
    }
}
impl Settings {
    fn validate(self) -> Result<Self> {
        if !(1..=100).contains(&self.keep) {
            return Err("Укажи от 1 до 100 автокопий на каждый мир.".into());
        }
        Ok(self)
    }
}

pub(crate) struct Work<'a> {
    pub history: crate::transfer::history::History,
    pub data: &'a Path,
    pub root: &'a Path,
    pub p: &'a Profile,
    pub mode: NetworkMode,
    pub stop: Arc<AtomicBool>,
    pub stage: &'a (dyn Fn(&str, u64, u64) + Sync),
}

enum Input {
    Recovery,
    Datapack(Option<String>),
}

enum Selection {
    Pack {
        world: Option<String>,
        plan: Box<datapacks::Plan>,
        mods: Option<paxi::Plan>,
    },
    Zip(restore::External),
}
pub(crate) struct Pending {
    bundle: Option<bundle::Prepared>,
    profile: Profile,
    token: String,
    expires: Instant,
    path: PathBuf,
    selection: Selection,
    // Delete a staged download when confirmed, cancelled or superseded.
    staging: Option<tempfile::TempDir>,
}
// A save may disappear or be replaced while the file picker is open or
// the download is in flight. Never issue a confirmation for the replacement.
fn checked_selection(view: Value, selected: &str, slot: &mut Option<Pending>) -> Result<Value> {
    if view["saveId"].as_str() != Some(selected) {
        *slot = None;
        return Err(CHANGED.into());
    }
    Ok(view)
}

const EXPIRED: &str = "Предпросмотр устарел. Выбери ZIP и проверь его ещё раз.";
const CHANGED: &str = "Состав файлов изменился. Открой предпросмотр заново.";
const PLAYING: &str =
    "Сначала выйди из игры. Во время игры доступна только ручная копия с подтверждением риска.";

impl Op {
    pub(crate) fn browse(self, api: crate::mods::api::Api, game: &str) -> Result<Value> {
        match self {
            Self::Search {
                query,
                sort,
                category,
                offset,
            } => {
                let mut page = json!(api.data_search(game, &query, &sort, &category, offset)?);
                api.attach_cached_covers(&mut page);
                Ok(page)
            }
            Self::Versions { project } => api.data_choices(game, &project),
            _ => Err("Выбери действие каталога датапаков.".into()),
        }
    }
    pub(crate) fn read_only(&self) -> bool {
        matches!(
            self,
            Self::List {}
                | Self::InstalledWorlds {}
                | Self::DatapackTarget { .. }
                | Self::WorldBackups { .. }
                | Self::Maps {}
                | Self::MapCatalog {}
                | Self::MapIcons { .. }
                | Self::RefreshMaps {}
                | Self::CurseAccess {}
                | Self::CurseSearch { .. }
                | Self::CurseFiles { .. }
                | Self::CurseIcon { .. }
                | Self::Search { .. }
                | Self::Versions { .. }
                | Self::Datapacks { .. }
                | Self::Discard { .. }
                | Self::Folder { .. }
        )
    }
    pub(crate) fn permitted(&self, playing: bool) -> Result<()> {
        if playing
            && !self.read_only()
            && !matches!(
                self,
                // Import assigns a new, collision-free saves directory.
                Self::ImportMap {..} | Self::DownloadMap { .. } | Self::DownloadCatalogMap { .. } | Self::InstallCurse { .. }
            )
        {
            return Err(PLAYING.into());
        }
        Ok(())
    }
}

pub(crate) fn recover(root: &Path) -> Result<()> {
    ensure_real(root)?;
    restore::recover(root)?;
    recover_paxi(root)
}
pub(crate) fn recover_paxi(root: &Path) -> Result<()> {
    ensure_real(root)?;
    paxi::recover(root)
}

impl Work<'_> {
    fn check(&self) -> Result<()> {
        if self.stop.load(Ordering::Acquire) {
            Err("Операция с мирами отменена.".into())
        } else {
            Ok(())
        }
    }
    fn key(&self, key: &str) -> String {
        format!("bh4:worlds:{key}:{}", self.p.id)
    }
    fn settings(&self) -> Result<Settings> {
        let Some(raw) = profiles::load_key(self.data, &self.key("manual_settings_v2"))? else {
            return Ok(Settings::default());
        };
        serde_json::from_str::<Settings>(&raw)
            .map_err(|_| "Проверь настройки копирования миров.")?
            .validate()
    }
    pub(crate) fn notice(&self, msg: &str) {
        let _ = profiles::save_key(self.data, &self.key("notice"), msg);
    }
    pub(crate) fn read_inventory(&self, op: Op) -> Result<Value> {
        match op {
            Op::Maps {} => scan::maps::library(self),
            Op::MapCatalog {} => Ok(scan::maps::shelf(self)),
            Op::MapIcons { worlds, edge } => Ok(json!({"icons":scan::map_icons(self, worlds, edge.unwrap_or(96) as usize)?})),
            Op::DatapackTarget { world } => datapacks::availability(self, &world),
            Op::InstalledWorlds {} => Ok(json!({"worlds":scan::targets(self)?})),
            Op::WorldBackups { world } => {
                let path = scan::world(self.root, &world)?;
                let copies = backup::for_world(self, &world)?;
                let deleted = backup::trashed(self, &world)?;
                Ok(json!({"backups":copies,"deleted":deleted,"locked":scan::check_idle(&path).is_err()}))
            }
            Op::List {} => self.inventory(),
            Op::Datapacks { world } => Ok(json!(datapacks::list(self, world.as_deref())?)),
            _ => Err("Выбери список миров или датапаков.".into()),
        }
    }

    fn inventory(&self) -> Result<Value> {
        let worlds = scan::list(self)?;
        let snapshots = backup::list(self)?;
        let previous = restore::previous(self.root)?;
        let deleted = trash::list(self.root)?;
        let notice = profiles::load_key(self.data, &self.key("notice"))?.filter(|s| !s.is_empty());
        Ok(
            json!({"worlds":worlds,"backups":snapshots,"previous":previous,
            "trash":deleted,"settings":self.settings()?,"notice":notice}),
        )
    }

    fn snapshot(&self, world: &str, kind: &str, keep: u32) -> Result<()> {
        self.check()?;
        let path = scan::world(self.root, world)?;
        let _idle = scan::hold_idle(&path)?;
        backup::create(self, world, kind, keep)?;
        Ok(())
    }
    fn batch(&self, kind: &str, keep: u32) -> Result<()> {
        self.check()?;
        let names = scan::names(self.root)?;
        if names.is_empty() && matches!(kind, "manual" | "live") {
            return Err("В этой сборке ещё нет миров.".into());
        }
        let mut failed = None;
        for (i, world) in names.iter().enumerate() {
            self.check()?;
            (self.stage)(
                &format!("Резервная копия мира «{world}»"),
                i as u64,
                names.len() as u64,
            );
            if let Err(e) = self.snapshot(world, kind, keep) {
                self.check()?;
                failed.get_or_insert_with(|| format!("Не удалось сохранить мир «{world}». {e}"));
            }
        }
        failed.map_or(Ok(()), Err)
    }
    pub(crate) fn automatic(&self, before: bool) -> Result<()> {
        let settings = self.settings()?;
        if if before {
            settings.before
        } else {
            settings.after
        } {
            let kind = if before { "before" } else { "after" };
            self.batch(kind, settings.keep)?;
            self.notice("");
        }
        Ok(())
    }

    pub(crate) fn protect_mod_update(&self, stage: &dyn Fn(&str, u64, u64)) -> Result<()> {
        self.check()?;
        recover(self.root)?;
        let worlds = scan::protected_names(self.root)?;
        if worlds.is_empty() {
            return Ok(());
        }
        let idle = || {
            for world in &worlds {
                self.check()?;
                scan::check_idle(&self.root.join("saves").join(world))?;
            }
            Ok::<_, String>(())
        };
        idle()?;
        let keep = self.settings()?.keep;
        for (i, world) in worlds.iter().enumerate() {
            stage(
                &format!("Резервная копия мира «{world}»"),
                i as u64,
                worlds.len() as u64,
            );
            self.snapshot(world, "mods", keep)
                .map_err(|e| format!("Не удалось сохранить мир «{world}». {e}"))?;
        }
        self.check()?;
        if worlds != scan::protected_names(self.root)? {
            return Err("Список миров изменился. Проверь обновления модов заново.".into());
        }
        idle()
    }

    fn protect(&self, world: Option<&str>, backup: bool) -> Result<()> {
        if backup {
            let keep = self.settings()?.keep;
            match world {
                Some(folder) => self.snapshot(folder, "datapack", keep)?,
                None => self.batch("datapack", keep)?,
            }
        }
        self.check()
    }

    fn preview(
        &self,
        path: PathBuf,
        destination: Input,
        slot: &mut Option<Pending>,
    ) -> Result<Value> {
        self.check()?;
        ensure_real(&path)?;
        if !path
            .extension()
            .is_some_and(|s| s.eq_ignore_ascii_case("zip"))
        {
            return Err("Нужен файл ZIP.".into());
        }
        (self.stage)("Проверяем ZIP", 0, 0);
        let token = uuid::Uuid::new_v4().simple().to_string();
        let (selection, mut value) = match destination {
            Input::Recovery => {
                let info = restore::preview(self, &path)?;
                let value = json!({"world":info.world,"created":info.created,"version":info.version,"files":info.files,"bytes":info.bytes});
                (Selection::Zip(info), value)
            }
            Input::Datapack(world) => {
                let plan = Box::new(datapacks::preview(self, world.as_deref(), &path)?);
                let mut value = json!(plan);
                let mods = if world.is_none() {
                    paxi::check_dest(self, &plan.dest, &plan.sha512, plan.bytes)?;
                    Some(paxi::preview(self)?)
                } else {
                    None
                };
                value["required"] =
                    json!(mods.as_ref().map(paxi::Plan::required).unwrap_or_default());
                (Selection::Pack { world, plan, mods }, value)
            }
        };
        self.check()?;
        value["token"] = json!(token);
        *slot = Some(Pending {
            bundle: None,
            profile: self.p.clone(),
            token,
            path,
            selection,
            staging: None,
            expires: Instant::now() + Duration::from_secs(900),
        });
        Ok(value)
    }

    fn stage_pack(
        &self,
        world: String,
        path: PathBuf,
        staging: tempfile::TempDir,
        hash: &str,
        warnings: Vec<String>,
        slot: &mut Option<Pending>,
    ) -> Result<Value> {
        let mut view = self.preview(path, Input::Datapack(Some(world)), slot)?;
        if view["sha512"] != hash {
            *slot = None;
            return Err(CHANGED.into());
        }
        slot.as_mut().ok_or(EXPIRED)?.staging = Some(staging);
        if let Some(notes) = view["warnings"].as_array_mut() {
            notes.extend(warnings.into_iter().map(Value::String));
        }
        Ok(view)
    }
    fn confirm(
        &self,
        token: &str,
        slot: &mut Option<Pending>,
        external: bool,
        backup: bool,
    ) -> Result<()> {
        let p = slot
            .as_mut()
            // A standalone ZIP can be byte-for-byte identical after a game
            // or loader change. Reject it before rotating any world backups.
            .filter(|p| {
                p.profile.same_target(self.p) && p.token == token && p.expires > Instant::now()
            })
            .ok_or(EXPIRED)?;
        self.check()?;
        ensure_real(&p.path)?;
        match (&p.selection, external) {
            (Selection::Zip(info), true) => restore::restore_file(self, &p.path, info)?,
            (Selection::Pack { world, plan, mods }, false) => {
                let now = datapacks::preview(self, world.as_deref(), &p.path)?;
                if &now != plan.as_ref() {
                    return Err(CHANGED.into());
                }
                match (world, mods) {
                    (Some(folder), None) => {
                        self.protect(Some(folder), backup)?;
                        if let Some(bundle) = p.bundle.take() {
                            // A consumed graph must never be retried as a standalone ZIP.
                            p.expires = Instant::now();
                            bundle.commit(self, folder, &p.path, plan)?;
                        } else {
                            datapacks::install(self, folder, &p.path, plan)?;
                        }
                    }
                    (None, Some(expected)) => {
                        paxi::check_dest(self, &plan.dest, &plan.sha512, plan.bytes)?;
                        if &paxi::preview(self)? != expected {
                            return Err(CHANGED.into());
                        }
                        self.protect(None, backup)?;
                        paxi::install(self, expected, &p.path, &plan.dest, &plan.sha512)?;
                    }
                    _ => return Err(EXPIRED.into()),
                }
            }
            _ => return Err(EXPIRED.into()),
        }
        *slot = None;
        Ok(())
    }

    pub(crate) fn execute(
        &self,
        op: Op,
        slot: &mut Option<Pending>,
        playing: bool,
    ) -> Result<Value> {
        op.permitted(playing)?;
        if slot.as_ref().is_some_and(|p| p.expires <= Instant::now()) {
            *slot = None;
        }
        if !playing {
            recover(self.root)?;
            crate::mods::recover(self.root)?;
        }
        self.check()?;
        let manual = "manual";
        match op {
            Op::Maps {}
            | Op::MapCatalog {}
            | Op::MapIcons { .. }
            | Op::InstalledWorlds {}
            | Op::DatapackTarget { .. }
            | Op::WorldBackups { .. }
            | Op::List {}
            | Op::Datapacks { .. } => return self.read_inventory(op),
            Op::ImportMap { path } => {
                let Some(path) = (match path {
                    Some(path) => Some(path),
                    None => native::pick(native::Picker::WorldMap)?,
                }) else {
                    return Ok(Value::Null);
                };
                return scan::maps::import(self, &path);
            }
            Op::DownloadMap { project } => return scan::maps::download(self, &project),
            Op::DownloadCatalogMap { project, key } => {
                return scan::maps::github::install_selected(self, &project, &key)
            }
            Op::RefreshMaps {} => return refresh_maps(self.data, self.mode),
            Op::InstallCurse { project, file } => return curse::install(self, project, file),
            Op::CurseAccess {}
            | Op::CurseSearch { .. }
            | Op::CurseFiles { .. }
            | Op::CurseIcon { .. } => return Err("CURSE_INVALID".into()),
            Op::Settings {
                before,
                after,
                keep,
            } => {
                let settings = Settings {
                    before,
                    after,
                    keep,
                }
                .validate()?;
                profiles::save_key(
                    self.data,
                    &self.key("manual_settings_v2"),
                    &json!(settings).to_string(),
                )?;
                self.notice("");
            }
            // The old flag is still accepted by the wire format, but a raw
            // file copy while Minecraft is writing is never a safe save.
            Op::Backup { live:true, .. } | Op::BackupAll { live:true } => return Err(PLAYING.into()),
            Op::Backup { world, .. } => self.snapshot(&world, manual, self.settings()?.keep)?,
            Op::BackupAll { .. } => self.batch(manual, self.settings()?.keep)?,
            // A restore from the maps tab must never recreate a removed save
            // or infer its destination from a stale or substituted archive ID.
            Op::RestoreWorld { world, backup: id } => {
                let path = scan::world(self.root, &world)?;
                scan::check_idle(&path)?;
                let (item, archive) = backup::path(self, &id)?;
                if item.world != world {
                    return Err("Копия принадлежит другому миру.".into());
                }
                restore::restore_existing(self, &archive, &item)?;
            }
            Op::Restore { backup: id } => {
                let (item, path) = backup::path(self, &id)?;
                restore::restore(self, &path, &item.id, &item.world)?;
            }
            Op::Rollback { world, token } => restore::rollback(self, &world, &token)?,
            Op::ReturnBackup { world, backup: id } => {
                scan::check_idle(&scan::world(self.root, &world)?)?;
                backup::return_copy(self, &world, &id)?;
            }
            Op::RemoveBackup { world, backup: id } => {
                // Never infer a target from a stale row or remove a foreign
                // ZIP copied over a previously indexed filename.
                let save = scan::world(self.root, &world)?;
                scan::check_idle(&save)?;
                let (item, archive) = backup::path(self, &id)?;
                if item.world != world {
                    return Err("Копия принадлежит другому миру.".into());
                }
                (self.stage)("Сверяем содержимое копии мира", 0, item.files as u64);
                if !restore::matches_copy(self, &archive, &item, item.files, |i, _, _, _| {
                    (self.stage)("Сверяем содержимое копии мира", i as u64, item.files as u64);
                    Ok(true)
                })? {
                    return Err("Резервная копия повреждена или недоступна. Данные не заменены.".into());
                }
                scan::check_idle(&save)?;
                backup::remove(self, &id)?;
            }
            Op::Folder { world, backups } => {
                let path = match (world, backups) {
                    (None, true) => backup::folder(self)?,
                    (None, false) => self.root.join("saves"),
                    (Some(name), false) => scan::world(self.root, &name)?,
                    _ => return Err("Выбери папку мира или резервных копий.".into()),
                };
                ensure_real(&path)?;
                std::fs::create_dir_all(&path).map_err(disk)?;
                ensure_real(&path)?;
                if !path.is_dir() {
                    return Err("Папка недоступна.".into());
                }
                native::folder(&path)?;
            }
            Op::Rename { world, name } => {
                scan::title(&name)?;
                self.snapshot(&world, "manual", self.settings()?.keep)?;
                self.check()?;
                scan::rename(self, &world, &name)?;
            }
            Op::Duplicate { world, name } => {
                scan::duplicate(self, &world, &name)?;
            }
            Op::Trash { world } => return Ok(json!({"restore":trash::put(self, &world)?})),
            Op::Recover { token } => trash::take(self, &token)?,
            Op::Versions { .. } | Op::Search { .. } => {
                return op.browse(
                    crate::mods::api::Api::new(self.data, self.mode, self.stop.clone())?,
                    &self.p.version,
                )
            }
            Op::Remote {
                world,
                save_id,
                project,
                version,
            } => {
                *slot = None;
                let selected = datapacks::available(self, &world)?;
                if save_id.as_ref() != Some(&selected) {
                    return Err(CHANGED.into());
                }
                let view = self.remote(world, &project, &version, None, slot)?;
                return checked_selection(view, &selected, slot);
            }
            Op::Local { .. } | Op::OpenBackup {} => {
                *slot = None;
                let (destination, path) = match op {
                    Op::Local { world, path } => (Input::Datapack(world), path),
                    _ => (Input::Recovery, None),
                };
                // A missing target must never turn an ordinary import into a
                // global Paxi install, even for a crafted IPC request.
                let selected = match &destination {
                    Input::Datapack(Some(world)) => Some(datapacks::available(self, world)?),
                    Input::Datapack(None) => return Err("Выбери мир для установки датапака.".into()),
                    Input::Recovery => None,
                };
                let kind = match destination {
                    Input::Recovery => native::Picker::WorldBackup,
                    Input::Datapack(_) => native::Picker::Datapack,
                };
                let Some(path) = (match path {
                    Some(path) => Some(path),
                    None => native::pick(kind)?,
                }) else {
                    return Ok(Value::Null);
                };
                if let (Input::Datapack(Some(world)), Some(selected)) = (&destination, selected) {
                    let view = self.selected_pack(world.clone(), path, slot)?;
                    return checked_selection(view, &selected, slot);
                }
                return self.preview(path, destination, slot);
            }
            Op::Confirm { token, backup } => self.confirm(&token, slot, false, backup)?,
            Op::RestoreFile { token } => self.confirm(&token, slot, true, false)?,
            Op::Discard { token } => {
                if slot
                    .as_ref()
                    .is_some_and(|p| p.profile.same_target(self.p) && p.token == token)
                {
                    *slot = None;
                }
            }
            Op::EditPacks { world, mode, files } => {
                *slot = None;
                datapacks::edit(self, world.as_deref(), mode, files)?;
            }
            Op::RemovePack {
                world,
                file,
                sha512,
                backup,
            } => {
                datapacks::check_removal(self, world.as_deref(), &file, &sha512)?;
                self.protect(world.as_deref(), backup)?;
                datapacks::remove(self, world.as_deref(), &file, &sha512)?;
            }
        }
        Ok(Value::Bool(true))
    }
}
