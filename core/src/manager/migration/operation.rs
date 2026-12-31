use super::*;
use vault::{Backup, Reason};

pub(super) enum Task {
    Preview {
        action: Action,
        id: Option<String>,
        source: PathBuf,
    },
    Apply(Box<Receipt>),
    Verify(String),
}
pub(super) struct Receipt {
    pub when: Instant,
    pub preview: Preview,
    live: Inventory,
    target: Target,
}
struct Import {
    plan: legacy::Plan,
    source: PathBuf,
    db: Inventory,
    files: Inventory,
}
enum Target {
    Backup,
    Restore(String),
    Import(Box<Import>),
}
enum Done {
    Review(Box<Receipt>),
    Success(&'static str, bool),
}
fn roots(data: &Path) -> Result<Vec<(PathBuf, PathBuf)>> {
    let mut list = Vec::new();
    vault::quiet(data)?;
    for &name in ROOTS {
        let p = data.join(name);
        ensure_real(&p)?;
        if p.try_exists().map_err(disk)? {
            list.push((name.into(), name.into()))
        }
    }
    Ok(list)
}
fn scan_live(data: &Path, rt: &Runtime) -> Result<Inventory> {
    let inv = files::scan(data, &roots(data)?, &mut |n| rt.tick(n))?;
    files::valid_snapshot(&inv, ROOTS)?;
    Ok(inv)
}
fn enough(data: &Path, p: &Preview) -> Result<()> {
    let mut needed = p.backup_bytes;
    match p.action {
        Action::Backup => (),
        Action::Migrate => needed = needed.saturating_mul(2).saturating_add(p.bytes),
        _ => needed = needed.saturating_add(p.bytes),
    }
    // Reserve room for the journal, manifests, SQLite VACUUM and allocation
    // rounding. Even a late disk-full error aborts before the switch.
    needed = needed.saturating_add(32 * 1024 * 1024);
    #[cfg(windows)]
    if let Some(free) = crate::space::available_on(data) {
        if free < needed {
            return Err(format!(
                "Недостаточно места. Освободи ещё {} МиБ на диске BlockHarbor 4.",
                (needed - free).div_ceil(1024 * 1024)
            ));
        }
    }
    #[cfg(not(windows))]
    let _ = (data, needed);
    Ok(())
}
fn preview(
    data: &Path,
    rt: &Runtime,
    action: Action,
    id: Option<String>,
    source: PathBuf,
) -> Result<Done> {
    if action == Action::Migrate {
        valid_source(data, &source)?
    }
    let live = scan_live(data, rt)?;
    let (active, deleted) = vault::counts(data, false)?;
    let mut p = Preview {
        action,
        token: uuid::Uuid::new_v4().simple().to_string(),
        id,
        profiles: active,
        deleted,
        bytes: live.bytes,
        files: live.files,
        backup_bytes: live.bytes,
        skipped: 0,
        renamed: 0,
        settings: 0,
        notes: Vec::new(),
        can_apply: true,
    };
    let target = match action {
        Action::Backup => Target::Backup,
        Action::Migrate => {
            rt.phase("Проверяем файлы 3.x…")?;
            let db = db_inventory(&source, rt)?;
            let plan = legacy::inspect(&source, data)?;
            let _guard = plan.lock_source(&source)?;
            let files = files::scan(&source, &plan.copies, &mut |n| rt.tick(n))?;
            plan.ensure_sources(&source)?;
            if db_inventory(&source, rt)? != db {
                return Err(STALE.into());
            }
            p.profiles = plan.profiles;
            p.deleted = plan.deleted;
            p.skipped = plan.skipped;
            p.renamed = plan.renamed;
            p.settings = plan.settings;
            p.notes = plan.notes.clone();
            p.bytes = files.bytes;
            p.files = files.files;
            p.can_apply = !plan.empty();
            if !p.can_apply {
                p.notes.push("Новых данных для переноса нет.".into())
            }
            Target::Import(Box::new(Import {
                plan,
                source,
                db,
                files,
            }))
        }
        Action::Rollback | Action::Restore => {
            rt.phase("Проверяем резервную копию…")?;
            if action == Action::Rollback {
                p.id = profiles::load_key(data, UNDO)?
            }
            let id = p.id.as_ref().ok_or("Нет копии для отката.")?.clone();
            let backup = vault::verify(data, &id, rt)?;
            p.profiles = backup.summary.profiles;
            p.deleted = backup.summary.deleted;
            p.files = backup.summary.files;
            p.bytes = backup.summary.bytes;
            Target::Restore(id)
        }
    };
    if p.can_apply {
        enough(data, &p)?
    }
    rt.tick(0)?;
    Ok(Done::Review(Box::new(Receipt {
        when: Instant::now(),
        preview: p,
        live,
        target,
    })))
}
pub(super) fn automatic(service: &Manager) -> Result<Option<String>> {
    let source = service.data.with_file_name("BlockHarbor");
    let Done::Review(r) = preview(&service.data, &service.migration, Action::Migrate, None, source)?
        else { return Err(INVALID.into()); };
    if !r.preview.can_apply {
        // There is nothing to import. Avoid rehashing a large 4.x library.
        profiles::save_key(&service.data, upgrade::COMPLETE, "empty")?;
        return Ok(None);
    }
    let note = r.preview.notes.iter().filter(|s| s.contains("legacy-3x") || s.contains("Пропущен"))
        .cloned().collect::<Vec<_>>().join("\n");
    apply(service, *r)?;
    Ok((!note.is_empty()).then_some(note))
}

fn apply(service: &Manager, r: Receipt) -> Result<Done> {
    let data = &service.data;
    let rt = &service.migration;
    let p = &r.preview;
    enough(data, p)?;
    let _source_guard = if let Target::Import(s) = &r.target {
        valid_source(data, &s.source)?;
        let guard = s.plan.lock_source(&s.source)?;
        s.plan.ensure_sources(&s.source)?;
        rt.phase("Проверяем файлы 3.x…")?;
        if db_inventory(&s.source, rt)? != s.db
            || files::scan(&s.source, &s.plan.copies, &mut |n| rt.tick(n))? != s.files
        {
            return Err(STALE.into());
        }
        guard
    } else {
        None
    };
    let changed = {
        let mut chk = r.live.clone();
        chk.take_db(&db_inventory(data, rt)?)?;
        chk != r.live
    };
    if changed {
        return Err(STALE.into());
    }
    let mut restore: Option<Backup> = None;
    if let Target::Restore(id) = &r.target {
        rt.phase("Проверяем резервную копию…")?;
        restore = Some(vault::verify(data, id, rt)?);
    }
    rt.phase("Сохраняем резервную копию…")?;
    let reason = match p.action {
        Action::Backup => Reason::Manual,
        Action::Migrate => Reason::Migration,
        Action::Restore => Reason::Restore,
        Action::Rollback => Reason::Rollback,
    };
    if p.action == Action::Backup && scan_live(data, rt)? != r.live {
        return Err(STALE.into());
    }
    let saved = vault::save(data, &r.live, reason, rt)?;
    if p.action == Action::Backup {
        return Ok(Done::Success("Резервная копия сохранена.", false));
    }
    rt.phase("Подготавливаем данные…")?;
    let stage = journal::stage(data)?;
    let base = restore.as_ref().unwrap_or(&saved);
    files::copy(&base.root, &stage, &base.inventory, &mut |n| rt.tick(n))?;
    vault::counts(&stage, true)?;
    if let Target::Import(s) = &r.target {
        files::copy(&s.source, &stage, &s.files, &mut |n| rt.tick(n))?;
        legacy::apply(&s.plan, &stage)?;
        if s.source == data.with_file_name("BlockHarbor") {
            profiles::save_key(&stage, "bh4:cache:3x", "1")?;
            let report = serde_json::json!({
                "version": crate::maintenance::CURRENT,
                "profiles":p.profiles, "deleted":p.deleted, "skipped":p.skipped,
                "renamed":p.renamed, "settings":p.settings, "files":p.files,
                "backup":saved.summary.id, "notes":p.notes
            });
            profiles::save_key(&stage, upgrade::COMPLETE, &report.to_string())?;
        }
        s.plan.ensure_sources(&s.source)?;
        if db_inventory(&s.source, rt)? != s.db {
            return Err(STALE.into());
        }
    }
    // Neither account references nor rollback pointers may come from a backup.
    if let Some(raw) = profiles::load_key(data, auth::STORE)? {
        profiles::save_key(&stage, auth::STORE, &raw)?;
    }
    // A deliberate restore must not cause another automatic import on restart.
    if restore.is_some() {
        if let Some(done) = profiles::load_key(data, upgrade::COMPLETE)? {
            profiles::save_key(&stage, upgrade::COMPLETE, &done)?;
        }
    }
    profiles::save_key(&stage, UNDO, &saved.summary.id)?;
    if session::unfinished(&stage)? {
        return Err(BUSY.into());
    }
    profiles::state(&stage)?;
    vault::counts(&stage, false)?;
    rt.phase("Сверяем файлы…")?;
    if scan_live(data, rt)? != r.live {
        return Err(STALE.into());
    }
    rt.sealing()?;
    journal::commit(data)?;
    service.invalidate_reviewed_data();
    let message = match p.action {
        Action::Migrate => "Данные 3.x перенесены.",
        Action::Rollback => "Откат выполнен.",
        _ => "Данные восстановлены.",
    };
    Ok(Done::Success(message, true))
}

impl Manager {
    fn invalidate_reviewed_data(&self) {
        macro_rules! reset{($($field:ident),+)=>{$(
            *self.$field.lock().unwrap_or_else(|e|e.into_inner())=Default::default();
        )+}}
        reset!(
            home_cache,
            game_windows,
            diagnostic_approval,
            mod_pending,
            pack_pending,
            visual_pending,
            world_pending,
            media_pending,
            storage_preview,
            storage_totals,
            job
        );
        self.bridge().shutdown();
    }
    fn execute_task(&self, task: Task) -> Result<Done> {
        let job = self.progress();
        if job.running || job.playing || self.bridge().in_room() || session::unfinished(&self.data)?
        {
            return Err(BUSY.into());
        }
        let rt = &self.migration;
        journal::recover(&self.data)?;
        match task {
            Task::Preview { action, id, source } => preview(&self.data, rt, action, id, source),
            Task::Verify(id) => {
                rt.phase("Проверяем резервную копию…")?;
                vault::verify(&self.data, &id, rt)?;
                Ok(Done::Success("Резервная копия прошла проверку.", false))
            }
            Task::Apply(r) => apply(self, *r),
        }
    }
    pub(super) fn run_task(&self, task: Task) {
        let rt = &self.migration;
        // A foreground request may be finishing. No new readers are admitted.
        let mut guard = rt.gate.try_write();
        for _ in 0..40 {
            if guard.is_ok() {
                break;
            }
            std::thread::sleep(Duration::from_millis(20));
            guard = rt.gate.try_write()
        }
        let outcome = if guard.is_ok() {
            let result =
                std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| self.execute_task(task)))
                    .unwrap_or_else(|_| Err("Операция прервана. Проверь резервные копии.".into()));
            if result.is_err() && journal::recover(&self.data).is_err() {
                rt.blocked.store(true, Ordering::Release);
                Err(BLOCKED.into())
            } else {
                result
            }
        } else {
            Err(BUSY.into())
        };
        let mut ctl = rt.ctl();
        ctl.view.cancellable = false;
        ctl.view.bytes = 0;
        ctl.view.phase.clear();
        match outcome {
            Ok(Done::Review(r)) => {
                ctl.view.preview = Some(r.preview.clone());
                if r.preview.can_apply {
                    ctl.receipt = Some(r)
                }
            }
            Ok(Done::Success(msg, reload)) => {
                ctl.view.message = msg.into();
                ctl.view.reload = reload;
            }
            Err(e) => ctl.view.error = e,
        }
        ctl.view.busy = false;
    }
}
