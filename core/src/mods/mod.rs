//! Mod operations are scoped to one existing development profile. IPC supplies
//! only opaque ids, catalog keys and names from the current snapshot.
pub(crate) mod api;
pub use api::authors::Source;
pub(crate) mod diagnose;
pub(crate) mod jar;
pub(crate) mod journal;
pub(crate) mod native;
mod plan;
mod probe;
mod starter;
pub(crate) use plan::Required;
pub(crate) use starter::starter_pending;
mod resolve;
mod scan;
pub(crate) mod local_icon;
mod shaders;
mod sync;
pub(crate) use sync::{
    coop_guest, coop_host, guest_report, join_manifest, join_report, verify_join,
};
mod updates;

use crate::{disk, ensure_real, profiles::Profile, NetworkMode, Result};
use api::Api;
use journal::Action;
use scan::{check, Cache, Entry, Snapshot};
use serde::Deserialize;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::{atomic::AtomicBool, Arc};
use std::time::Instant;

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    SyncStatus {},
    SyncBuild {
        #[serde(default)]
        online: bool,
    },
    SyncSave {
        token: String,
        manifest: Box<bh_sync::Manifest>,
    },
    SyncLoad {
        kind: String,
        #[serde(default)]
        value: String,
    },
    SyncFix {
        token: String,
        #[serde(default)]
        large: bool,
    },
    SyncUndo {
        token: String,
    },
    List {},
    InventoryRevision {},
    LocalIcon {
        kind: String,
        file: String,
        edge: usize,
        world: Option<String>,
    },
    Check {},
    Optimize {},
    PrepareShaders {},
    Folder {},
    Search {
        #[serde(default)]
        source: Source,
        query: String,
        sort: String,
        category: String,
        offset: u32,
    },
    Versions {
        project: String,
        #[serde(default)]
        preview: bool,
    },
    Plan {
        project: String,
        #[serde(default)]
        version: String,
    },
    Edit {
        files: Vec<String>,
        mode: Edit,
    },
    Local {
        #[serde(skip)]
        path: Option<std::path::PathBuf>,
    },
    Repair {},
    Confirm {
        token: String,
    },
    Discard {
        token: String,
    },
    Undo {},
    Updates {
        #[serde(default)]
        beta: bool,
        #[serde(default)]
        alpha: bool,
    },
    PlanUpdates {
        token: String,
        files: Vec<String>,
    },
    Rollback {
        token: String,
    },
}

#[derive(Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Edit {
    Enable,
    Disable,
    Remove,
}

#[derive(Default)]
pub(crate) struct Session {
    preview: Option<Pending>,
    offer: Option<updates::Offer>,
    sync: Option<sync::Preview>,
}
pub(crate) struct Pending {
    graphics: Box<crate::visual::Linked>,
    profile: Profile,
    updates: Vec<journal::Update>,
    token: String,
    expires: Instant,
    _dir: Option<tempfile::TempDir>,
    actions: Vec<Action>,
    before: Snapshot,
    touched: Vec<(String, String)>,
}

pub(crate) struct Work<'a> {
    pub history: crate::transfer::history::History,
    pub data: &'a Path,
    pub root: PathBuf,
    pub p: &'a Profile,
    pub mode: NetworkMode,
    pub stop: Arc<AtomicBool>,
    pub stage: &'a dyn Fn(&str, u64, u64),
}

const EXPIRED: &str = "План установки устарел. Проверь состав модов ещё раз.";
pub(crate) const CATALOG_INSTALLED: &str = "Уже установлен";
const VANILLA: &str = "Для модов нужна сборка с Fabric, Forge или NeoForge.";

pub(crate) fn thumbnail_at(input: &[u8], edge: usize) -> Option<Vec<u8>> {
    jar::icon::resize_to(input, edge)
}

pub(crate) fn thumbnail_png(input: &[u8]) -> Option<Vec<u8>> {
    jar::thumbnail_png(input)
}

pub(crate) fn is_quickskin(path: &Path, loader: &str) -> bool {
    jar::inspect(path, loader).is_ok_and(|rows| rows.iter().any(|m| m.id == "quickskin"))
}

pub(crate) fn recover(root: &Path) -> Result<()> {
    ensure_real(root)?;
    journal::recover(root)
}

impl Work<'_> {
    fn graphics(&self) -> crate::visual::Work<'_> {
        crate::visual::Work {
            data: self.data,
            root: &self.root,
            p: self.p,
            mode: self.mode,
            stop: self.stop.clone(),
            history: self.history.clone(),
            stage: &|_, _, _| {},
        }
    }

    fn api(&self) -> Result<Api> {
        Ok(Api::new(self.data, self.mode, self.stop.clone())?.with_history(&self.history))
    }
    pub fn browse(&self, op: Op) -> Result<Value> {
        if self.p.loader == "vanilla" {
            return Err(VANILLA.into());
        }
        let (game, loader) = (&self.p.version, &self.p.loader);
        let api = self.api()?.browse();
        match op {
            Op::Search {
                source,
                query,
                sort,
                category,
                offset,
            } => {
                let mut result = api::authors::Query {
                    kind: "mod",
                    game,
                    loader: Some(loader),
                    source,
                    query: &query,
                    sort: &sort,
                    category: &category,
                    offset,
                }
                .run(|| api.search(game, loader, &query, &sort, &category, offset))?;
                scan::check(&self.stop)?;
                api.attach_cached_covers(&mut result);
                Ok(result)
            }
            Op::Versions { project, preview } => api.mod_choices(&project, game, loader, preview),
            _ => Err("Недоступная операция каталога.".into()),
        }
    }

    pub(crate) fn inventory(&self) -> Result<Value> {
        if self.p.loader == "vanilla" {
            return Err(VANILLA.into());
        }
        let (_, entries) = Cache::open(self.data)?.scan(&self.root, self.p, &self.stop)?;
        Ok(self.list(&entries, false, false))
    }

    fn list(&self, entries: &[Entry], summary: bool, committed: bool) -> Value {
        let issues = diagnose::details(entries, self);
        if committed {
            // A failure to persist diagnostics cannot undo a committed install.
            if let Err(err) = crate::diagnostics::history::installed_duplicates(self.data,self.p,&issues) {
                eprintln!("BlockHarbor: {err}");
            }
        }
        if summary {
            return json!(issues
                .iter()
                .map(|f| &f.message)
                .take(100)
                .collect::<Vec<_>>());
        }
        let items: Vec<_> = entries
            .iter()
            .map(|e| {
                let messages: Vec<_> = issues
                    .iter()
                    .filter(|f| f.files.contains(&e.file))
                    .map(|i| i.message.as_str())
                    .take(50)
                    .collect();
                json!({"file":e.file,"name":e.name(),"version":e.version(),
                "ids":e.primary().map(|m|&m.id).collect::<Vec<_>>(),
                "enabled":e.enabled(),"size":e.size,"sha512":e.sha,"issues":messages,
                "icon":e.icon,"project":e.origin.as_ref().map(|v|&v.project_id),
                "versionId":e.origin.as_ref().filter(|v| resolve::primary(v).is_some_and(|f| {
                    f.size == e.size && f.sha512.eq_ignore_ascii_case(&e.sha)
                })).map(|v| &v.id),
                "source":match &e.origin{Some(v) if v.id.starts_with("BHghV")=>"GitHub",Some(_)=>"Modrinth",None=>"Локальный"}})
            })
            .collect();
        json!({"items":items,"canUndo":journal::can_undo(&self.root),"rollback":journal::last_update(&self.root)})
    }

    #[cfg(test)]
    fn execute(&self, op: Op, slot: &mut Option<Pending>) -> Result<Value> {
        self.run(op, slot, &mut None)
    }

    pub fn execute_session(&self, op: Op, session: &mut Session) -> Result<Value> {
        if session
            .preview
            .as_ref()
            .is_some_and(|p| p.expires < Instant::now())
        {
            session.preview.take();
        }
        if session
            .offer
            .as_ref()
            .is_some_and(|offer| !offer.active(self.p))
        {
            session.offer.take();
        }
        if matches!(
            op,
            Op::SyncStatus {}
                | Op::SyncBuild { .. }
                | Op::SyncSave { .. }
                | Op::SyncLoad { .. }
                | Op::SyncFix { .. }
                | Op::SyncUndo { .. }
        ) {
            if !matches!(op, Op::SyncStatus {}) {
                session.preview.take();
                session.offer.take();
            }
            return sync::run(self, op, &mut session.sync);
        }
        if !matches!(
            op,
            Op::List {} | Op::Folder {} | Op::Check {} | Op::Discard { .. }
        ) {
            session.sync.take();
        }
        self.run(op, &mut session.preview, &mut session.offer)
    }

    fn apply_pending(&self, pending: Pending) -> Result<()> {
        if !pending.profile.same_target(self.p) {
            return Err(EXPIRED.into());
        }
        let root = &self.root;
        let dir = root.join("mods");
        if pending.expires < Instant::now() {
            return Err(EXPIRED.into());
        }
        if pending.before != scan::snapshot(root)? {
            return Err(scan::CHANGED.into());
        }
        // Back up once per confirmed batch. Searching, previewing, cancelling
        // and rolling back mods never write to saves/ or create world copies.
        if !pending.updates.is_empty() {
            crate::worlds::Work {
                data: self.data,
                root,
                p: self.p,
                mode: self.mode,
                history: self.history.clone(),
                stop: self.stop.clone(),
                stage: &|_, _, _| {},
            }
            .protect_mod_update(self.stage)?;
            // A large world can take a while. Never commit against a different
            // collection of installed files than the one the user reviewed.
            if pending.before != scan::snapshot(root)? {
                return Err(scan::CHANGED.into());
            }
        }
        for (file, sha) in &pending.touched {
            if !sha.is_empty() && scan::digest(&dir.join(file), &self.stop)? != *sha {
                return Err(scan::CHANGED.into());
            }
        }
        check(&self.stop)?;
        (self.stage)("Применяем изменения модов", 0, 0);
        pending.graphics.commit(&self.graphics(), || {
            if pending.actions.is_empty() {
                return Ok(());
            }
            if pending.updates.is_empty() {
                journal::apply(root, pending.actions)
            } else {
                // The journal repeats hash validation while moving the staged files.
                crate::space::mod_updates(root, 0)?;
                journal::apply_update(root, pending.actions, pending.updates)
            }
        })
    }

    fn run(
        &self,
        op: Op,
        slot: &mut Option<Pending>,
        offer: &mut Option<updates::Offer>,
    ) -> Result<Value> {
        if self.p.loader == "vanilla" {
            return Err(VANILLA.into());
        }
        let root = &self.root;
        recover(root)?;
        if matches!(op, Op::Optimize {}) {
            return self.optimize();
        }
        if matches!(op, Op::PrepareShaders {}) {
            slot.take();
            offer.take();
            return self.prepare_shaders();
        }
        if let Op::Discard { token } = op {
            if offer
                .as_ref()
                .is_some_and(|o| o.token == token && o.active(self.p))
            {
                offer.take();
            }
            if slot
                .as_ref()
                .is_some_and(|s| s.profile.same_target(self.p) && s.token == token)
            {
                slot.take();
            }
            return Ok(Value::Null);
        }
        let dir = root.join("mods");
        ensure_real(&dir)?;
        std::fs::create_dir_all(&dir).map_err(disk)?;
        if matches!(op, Op::Folder {}) {
            native::folder(&dir)?;
            return Ok(Value::Null);
        }
        (self.stage)("Читаем список модов", 0, 0);
        let mut cache = Cache::open(self.data)?;
        match op {
            Op::Confirm { token } => {
                if !slot
                    .as_ref()
                    .is_some_and(|s| s.profile.same_target(self.p) && s.token == token)
                {
                    return Err(EXPIRED.into());
                }
                let pending = slot.take().ok_or(EXPIRED)?;
                self.apply_pending(pending)?;
            }
            Op::Rollback { token } => {
                slot.take();
                check(&self.stop)?;
                (self.stage)("Возвращаем предыдущие версии модов", 0, 0);
                journal::rollback(root, &token)?;
            }
            Op::Undo {} => {
                slot.take();
                check(&self.stop)?;
                (self.stage)("Восстанавливаем моды", 0, 0);
                journal::undo(root)?;
            }
            _ => {
                let (before, entries) = cache.scan(root, self.p, &self.stop)?;
                if matches!(op, Op::List {} | Op::Check {}) {
                    return Ok(self.list(&entries, matches!(op, Op::Check {}), false));
                }
                slot.take();
                if let Op::Updates { beta, alpha } = op {
                    offer.take();
                    let (result, view) = updates::query(
                        self,
                        &cache,
                        before,
                        entries,
                        updates::Channel::from_flags(beta, alpha),
                    )?;
                    *offer = result;
                    return Ok(view);
                }
                if let Op::PlanUpdates { token, files } = op {
                    let offer = offer
                        .as_ref()
                        .ok_or("Сначала проверь обновления для этой сборки.")?;
                    let roots = offer.select(self.p, &token, &before, &entries, files)?;
                    let mut plan = plan::Draft::new(self, &cache, entries);
                    plan.updates(&roots, offer.channel)?;
                    check(&self.stop)?;
                    if scan::snapshot(root)? != before {
                        return Err(scan::CHANGED.into());
                    }
                    return plan.finish(before, slot);
                }
                let mut plan = plan::Draft::new(self, &cache, entries);
                match op {
                    Op::Edit { files, mode } => plan.edit(files, mode)?,
                    Op::Local { path } => {
                        let Some(path) = (match path {
                            Some(path) => Some(path),
                            None => native::choose()?,
                        }) else {
                            return Ok(Value::Null);
                        };
                        if path
                            .extension()
                            .is_some_and(|s| s.eq_ignore_ascii_case("zip"))
                        {
                            plan.local_archive(&path)?;
                        } else {
                            plan.local(&path)?;
                        }
                    }
                    Op::Plan { project, version } => plan.catalog(&project, &version)?,
                    Op::Repair {} => plan.repair()?,
                    _ => return Err("Неизвестная операция с модами.".into()),
                }
                check(&self.stop)?;
                return plan.finish(before, slot);
            }
        }
        offer.take();
        // Once the journal is committed a late cancellation must not misreport
        // a successful transaction as failed.
        let (_, entries) = cache.scan(root, self.p, &AtomicBool::new(false))?;
        Ok(self.list(&entries, false, true))
    }
}

#[cfg(test)]
mod tests;

// An abrupt process exit can skip TempDir::drop. Only the owner of the
// Development lock calls this, before opening any preview or starting a game.
// Never recursively remove an unknown directory or consume a journal backup.
pub(crate) fn clean_previews(root: &Path) {
    let dir = root.join(".bh");
    if ensure_real(&dir).is_err() {
        return;
    }
    let Ok(folders) = std::fs::read_dir(dir) else {
        return;
    };
    let generated = |s: &str| s.len() == 24 && s.bytes().all(|b| b.is_ascii_alphanumeric());
    for folder in folders.flatten() {
        let name = folder.file_name();
        if !name
            .to_str()
            .and_then(|n| n.strip_prefix("mod-preview-"))
            .is_some_and(generated)
        {
            continue;
        }
        let path = folder.path();
        if ensure_real(&path).is_err() {
            continue;
        }
        let Ok(files) = std::fs::read_dir(&path) else {
            continue;
        };
        for file in files.flatten() {
            let name = file.file_name();
            let Some(stem) = name.to_str().and_then(|n| n.strip_suffix(".part")) else {
                continue;
            };
            let ours = stem.strip_prefix("fetch-").is_some_and(generated)
                || (stem.len() == 32 && stem.bytes().all(|b| b.is_ascii_hexdigit()));
            if ours && scan::regular(&file.path()).is_ok() {
                let _ = std::fs::remove_file(file.path());
            }
        }
        let _ = std::fs::remove_dir(path);
    }
}
