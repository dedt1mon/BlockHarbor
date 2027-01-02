//! Slot 0 owns the original build. Extra Java processes get private, durable
//! directories. The existing job gate protects the entire group, including
//! over a restart. Never hand a file name or an arbitrary PID to the WebView.
use super::*;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

mod mirror;
#[cfg(test)]
mod tests;

const EXTRA: &str = "bh4:game-process-slots";
const MAX: u8 = 127;
const BUSY: &str = "Дождись завершения текущей операции.";
const INVALID: &str = "Выбери окно этой сборки.";
const LOST: &str = "Не удалось записать сеанс. Оставь лаунчер открытым до выхода из игры.";
const UNVERIFIED: &str =
    "Не удалось проверить одно из прошлых окон Minecraft. Перед повторным запуском убедись, что оно закрыто.";

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "camelCase", deny_unknown_fields)]
pub enum SlotOp {
    List {},
    Folder {},
    InstanceFolder {},
    Launch { slot: u8 },
    Close { slot: u8 },
}

#[derive(Default)]
pub(in crate::manager) struct Book {
    // The original group remains the legacy recovery record. Each other
    // profile has a private set of slots numbered from zero again.
    additional: BTreeMap<String, Book>,
    focus: String,
    active: BTreeMap<u8, Session>,
    pending: Option<u8>,
    errors: BTreeMap<u8, String>,
    id: String,
    approved: Option<(Profile, String, Vec<Finding>)>,
}
impl Book {
    fn group(&self, id: &str) -> Option<&Book> {
        if self.id == id {
            Some(self)
        } else {
            self.additional.get(id)
        }
    }
    fn group_mut(&mut self, id: &str) -> &mut Book {
        self.additional
            .retain(|k, v| k == id || !v.active.is_empty());
        if self.id.is_empty() || (self.active.is_empty() && self.additional.is_empty()) {
            self.id = id.to_owned();
        }
        if self.id == id {
            return self;
        }
        self.additional
            .entry(id.to_owned())
            .or_insert_with(|| Book {
                id: id.to_owned(),
                ..Default::default()
            })
    }
    fn persist(&self, data: &Path) -> Result<()> {
        let extra: Vec<_> = std::iter::once(self)
            .chain(self.additional.values())
            .flat_map(|g| {
                g.active
                    .iter()
                    .filter(|(slot, s)| **slot != 0 || s.id != self.id)
            })
            .collect();
        let raw = if extra.is_empty() {
            String::new()
        } else {
            serde_json::to_string(&extra).map_err(|_| LOST)?
        };
        profiles::save_key(data, EXTRA, &raw)
    }
    fn persist_after_start(&self, data: &Path, s: &Session, slot: u8) -> Result<()> {
        if slot == 0 && self.id == s.id {
            s.save(data)
        } else {
            self.persist(data)
        }
    }
    fn running(&self) -> Option<Progress> {
        let mut games = std::iter::once(self)
            .chain(self.additional.values())
            .filter_map(|group| {
                let mut g = group.active.values().next()?.running();
                if group.active.len() > 1 {
                    g.stage = format!("Открыто окон Minecraft · {}", group.active.len())
                }
                Some(g)
            })
            .collect::<Vec<_>>();
        if games.is_empty() {
            return None;
        }
        let index = games.iter().position(|g| g.id == self.focus).unwrap_or(0);
        let mut job = games.remove(index);
        job.other_games = games;
        Some(job)
    }
}
// R41 stored only the extra windows of one build as a map. The new list
// permits slot zero in several instances without changing that primary key.
fn load(db: &rusqlite::Connection) -> Result<Option<Vec<(u8, Session)>>> {
    let Some(raw) = profiles::setting(db, EXTRA)?.filter(|s| !s.is_empty()) else {
        return Ok(Some(Vec::new()));
    };
    if raw.len() > 512 * 1024 {
        return Ok(None);
    }
    let mut records = if let Ok(list) = serde_json::from_str::<Vec<(u8, Session)>>(&raw) {
        list
    } else if let Ok(old) = serde_json::from_str::<BTreeMap<u8, Session>>(&raw) {
        old.into_iter().filter(|(n, _)| *n > 0).collect()
    } else {
        return Ok(None);
    };
    let mut unique = BTreeSet::new();
    records.retain(|(n, s)| {
        *n <= MAX && s.valid() && s.exit.is_none() && unique.insert((s.id.clone(), *n))
    });
    Ok(Some(records))
}
pub(super) fn unfinished(db: &rusqlite::Connection) -> Result<bool> {
    Ok(load(db)?.is_none_or(|records| !records.is_empty()))
}
pub(super) fn directory(data: &Path, id: &str, slot: u8) -> PathBuf {
    if slot == 0 {
        data.join("instances").join(id)
    } else {
        data.join("game-runs").join(id).join(format!("slot-{slot}"))
    }
}
fn indices(data: &Path, id: &str) -> impl Iterator<Item = u8> {
    let root = data.join("game-runs").join(id);
    ensure_real(&root)
        .ok()
        .and_then(|_| fs::read_dir(root).ok())
        .into_iter()
        .flatten()
        .flatten()
        .take(4096)
        .filter_map(|entry| {
            let name = entry.file_name();
            let slot = name.to_str()?.strip_prefix("slot-")?.parse::<u8>().ok()?;
            ((1..=MAX).contains(&slot)
                && name == std::ffi::OsStr::new(&format!("slot-{slot}"))
                && ensure_real(&entry.path()).is_ok()
                && entry.file_type().ok()?.is_dir())
            .then_some(slot)
        })
}
pub(in crate::manager) fn has_folders(data: &Path, id: &str) -> bool {
    safe_part(id) && indices(data, id).next().is_some()
}
#[cfg(windows)]
fn show_folder(path: &Path) -> Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    let folder: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    // SAFETY: only open a prevalidated absolute local directory. Both
    // strings stay alive and terminated, no command or arguments are supplied.
    let null = std::ptr::null();
    let result = unsafe {
        ShellExecuteW(
            std::ptr::null_mut(),
            windows_sys::w!("open"),
            folder.as_ptr(),
            null,
            null,
            1,
        )
    };
    if (result as isize) <= 32 {
        return Err("Проводник не открыл папку.".into());
    }
    Ok(())
}
#[cfg(not(windows))]
fn show_folder(_: &Path) -> Result<()> {
    Err("Папки доступны в Проводнике Windows.".into())
}
impl Manager {
    fn windows(&self) -> MutexGuard<'_, Book> {
        self.game_windows.lock().unwrap_or_else(|e| e.into_inner())
    }
    pub(in crate::manager) fn remember_checked(
        &self,
        p: &Profile,
        fingerprint: String,
        findings: Vec<Finding>,
    ) {
        self.windows().group_mut(&p.id).approved = Some((p.clone(), fingerprint, findings));
    }
    pub(super) fn register_primary(&self, s: &Session) {
        let mut state = self.windows();
        state.focus.clone_from(&s.id);
        let group = state.group_mut(&s.id);
        group.errors.clear();
        group.active.insert(0, s.clone());
    }
    #[cfg(any(windows, test))]
    pub(in crate::manager) fn find_game<T>(
        &self,
        id: &str,
        mut probe: impl FnMut(u32, u64, &Path) -> Option<T>,
    ) -> Option<T> {
        // Never hold the slot or progress mutex while calling the OS.
        // Entries can outlive their JVM during crash analysis / cleanup.
        let games: Vec<_> = self
            .windows()
            .group(id)?
            .active
            .values()
            .filter(|s| s.id == id)
            .map(|s| (s.pid, s.started, self.data.join("game").join(&s.java)))
            .collect();
        games
            .into_iter()
            .find_map(|(pid, started, path)| probe(pid, started, &path))
    }

    // Do not derive a window directory or accept a PID from the webview.
    // Capture the book under the mutex, then check the process identity
    // outside it. The primary window may already have exited.
    pub(in crate::manager) fn lan_windows(&self, id: &str) -> Vec<crate::manager::port::Window> {
        let books = self.windows();
        let Some(book) = books.group(id) else {
            return vec![];
        };
        book.active
            .iter()
            .filter(|(_, s)| s.id == id && s.exit.is_none() && s.valid())
            .map(|(&slot, s)| crate::manager::port::Window {
                pid: s.pid,
                root: directory(&self.data, id, slot),
                log: s.log.clone(),
            })
            .collect()
    }

    fn lan_session(&self, id: &str, pid: u32) -> Option<Session> {
        self.windows()
            .group(id)?
            .active
            .values()
            .find(|s| s.id == id && s.pid == pid && s.exit.is_none() && s.valid())
            .cloned()
    }

    #[cfg(windows)]
    pub(in crate::manager) fn open_lan_menu(&self, id: &str, pid: u32) {
        if let Some(s) = self.lan_session(id, pid) {
            // No session or Steam mutex may remain locked during window messages.
            process::request_menu(s.pid, s.started, &self.data.join("game").join(s.java));
        }
    }

    pub(in crate::manager) fn owns_lan_process(&self, id: &str, pid: u32) -> bool {
        let record = self.lan_session(id, pid);
        #[cfg(windows)]
        return record.is_some_and(|s| {
            process::wait_handle(s.pid, s.started, &self.data.join("game").join(s.java)).is_some()
        });
        #[cfg(not(windows))]
        record.is_some()
    }

    #[cfg(windows)]
    pub(in crate::manager) fn has_games_for(&self, id: &str) -> bool {
        self.windows()
            .group(id)
            .is_some_and(|g| !g.active.is_empty())
    }
    pub fn sessions(self: &Arc<Self>, id: &str, op: SlotOp) -> Result<Value> {
        let p = profiles::get(&self.data, id)?;
        match op {
            SlotOp::List {} => (),
            SlotOp::InstanceFolder {} => {
                let root = directory(&self.data, &p.id, 0);
                ensure_real(&root)?;
                if !root.is_dir() {
                    return Err("Папка сборки не найдена.".into());
                }
                show_folder(&root)?;
            }
            SlotOp::Folder {} => {
                let root = self.data.join("game-runs").join(&p.id);
                ensure_real(&root)?;
                fs::create_dir_all(&root).map_err(disk)?;
                ensure_real(&root)?;
                if !root.is_dir() {
                    return Err(INVALID.into());
                }
                show_folder(&root)?;
            }
            SlotOp::Launch { slot } => self.launch_window(&p, slot)?,
            SlotOp::Close { slot } => self.close_window(id, slot, process::request_close)?,
        }
        Ok(self.window_list(&p))
    }
    fn window_list(&self, p: &Profile) -> Value {
        let exists: BTreeSet<_> = indices(&self.data, &p.id).collect();
        let books = self.windows();
        let empty = Book::default();
        let book = books.group(&p.id).unwrap_or(&empty);
        let same = book.id == p.id;
        let highest = exists
            .last()
            .copied()
            .unwrap_or(0)
            .saturating_add(1)
            .clamp(4, MAX)
            .max(if same {
                book.pending
                    .unwrap_or(0)
                    .max(book.active.keys().next_back().copied().unwrap_or(0))
            } else {
                0
            });
        let slots:Vec<_>=(0..=highest).map(|slot| {
            let process=book.active.get(&slot).filter(|s|s.id==p.id);
            json!({"slot":slot, "playing":process.is_some(), "pid":process.map(|s|s.pid),
                "exists":slot==0 || exists.contains(&slot), "preparing":same && book.pending==Some(slot),
                "error":book.errors.get(&slot).filter(|_|same)})
        }).collect();
        json!({"primary":same && book.active.contains_key(&0), "preparing":same && book.pending.is_some(), "slots":slots})
    }
    fn close_window(
        &self,
        id: &str,
        slot: u8,
        request: impl FnOnce(u32, u64, &Path) -> Result<()>,
    ) -> Result<()> {
        let job = self.job();
        if !job.uses(id) || job.running {
            return Err(INVALID.into());
        }
        let books = self.windows();
        let book = books.group(id).ok_or(INVALID)?;
        let s = book
            .active
            .get(&slot)
            .filter(|s| s.id == id && s.valid())
            .ok_or(INVALID)?;
        self.signal_window(id, s.pid, s.started, &s.java, request)
    }

    // Lock order matches manual world operations: world gate, job, then
    // window registry. Holding the gate through preparation prevents the last
    // monitor releasing the build while another launch is being prepared.
    fn launch_window(self: &Arc<Self>, p: &Profile, slot: u8) -> Result<()> {
        if slot > MAX {
            return Err(INVALID.into());
        }
        let _gate = self.world_pending.try_lock().map_err(|_| BUSY)?;
        {
            let mut job = self.job();
            let mut books = self.windows();
            if !job.uses(&p.id) {
                return Err(INVALID.into());
            }
            let book = books.group_mut(&p.id);
            if !job.playing
                || job.running
                || book.id != p.id
                || book.active.is_empty()
                || book.pending.is_some()
                || book.active.contains_key(&slot)
            {
                return Err(
                    "Для другого окна нужна уже запущенная сборка и свободная папка окна.".into(),
                );
            }
            book.pending = Some(slot);
            book.errors.remove(&slot);
            self.stop.store(false, Ordering::Release);
            job.running = true;
            job.stage = "Подготовка ещё одного окна Minecraft".into();
        }
        let result =
            std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| self.start_window(p, slot)))
                .unwrap_or_else(|_| Err("Не удалось открыть ещё одно окно Minecraft.".into()));
        let mut job = self.job();
        let mut books = self.windows();
        let book = books.group_mut(&p.id);
        book.pending = None;
        if let Err(message) = &result {
            book.errors.insert(slot, message.clone());
        }
        let warning = job.warning.take();
        if let Some(active) = books.running() {
            *job = active;
        }
        job.warning = warning;
        self.stop.store(false, Ordering::Release);
        result
    }

    fn start_window(self: &Arc<Self>, p: &Profile, slot: u8) -> Result<()> {
        let owner = self.clone();
        let ctx = Ctx::with_network(
            self.data.join("game"),
            self.stop.clone(),
            auth::network(&self.data)?,
            move |s, d, t| {
                let mut job = owner.job();
                job.stage = s.into();
                job.done = d;
                job.total = t;
            },
        )?
        .with_history(&self.transfers);
        let player = Player::read(&self.data, self.recommended_mb)?;
        let dir = directory(&self.data, &p.id, slot);
        if slot == 0 {
            self.automatic(p, true)?;
        } else {
            mirror::prepare(&self.data, p, slot, &ctx)?;
        }
        // Every slot must match the launch-approved set. Do not recover
        // or mutate a mod journal inside the already-running instance.
        if p.loader != "vanilla" {
            let mut scan = crate::mods::diagnose::report(&crate::mods::Work {
                history: self.transfers.clone(),
                data: &self.data,
                root: dir.clone(),
                p,
                mode: NetworkMode::Auto,
                stop: self.stop.clone(),
                stage: &|_, _, _| {},
            })?;
            scan.findings.retain(diagnostics::actionable);
            let books = self.windows();
            let book = books.group(&p.id).ok_or(INVALID)?;
            if let Some((profile, fingerprint, findings)) = &book.approved {
                if !profile.same_target(p)
                    || scan.fingerprint != *fingerprint
                    || scan.findings != *findings
                {
                    return Err(
                        "Состав модов изменился. Закрой игровые окна и заново проверь сборку."
                            .into(),
                    );
                }
            } else if !scan.findings.is_empty() {
                return Err(
                    "Закрой игровые окна и подтверди предупреждения о модах при обычном запуске."
                        .into(),
                );
            }
        }
        let mut prepared = integrity::prepare_in(&self.data, &ctx, p, &player, dir)?;
        crate::manager::hub::launch::apply(
            &self.data,
            &prepared.dir,
            &p.version,
            &mut prepared.plan.args,
        )?;
        let scratch = scratch_for_jvm(&mut prepared.plan.args)?;
        let use_widget = p.loader == "vanilla" && skins::widget_version(&p.version);
        let widget = if !use_widget && !skins::menu_version(p) {
            None
        } else if slot == 0 {
            coop::chat::attach(self, p, &prepared.dir, &mut prepared.plan.args)
        } else {
            coop::chat::isolated_skin(p, &mut prepared.plan.args)
        };
        let (skin_lease, skin_warning) = if use_widget && slot != 0 {
            (
                None,
                self.prepare_window_skin(&prepared.dir, widget.as_ref())?,
            )
        } else {
            self.prepare_skins(&ctx, p, &prepared.dir, slot == 0)?
        };
        let java = prepared
            .java
            .strip_prefix(&ctx.root)
            .ok()
            .and_then(Path::to_str)
            .ok_or("Недопустимый путь Java.")?
            .replace('\\', "/");
        let (tx, rx) = std::sync::mpsc::channel::<(Running, Session)>();
        let outfit_player = player;
        let outfit_profile = p.clone();
        let private_root = (slot != 0).then(|| prepared.dir.clone());
        let watcher = self.clone();
        thread::Builder::new()
            .name(format!("minecraft-{slot}"))
            .spawn(move || {
                let _scratch = scratch;
                let _widget = widget;
                if let Ok((proc, session)) = rx.recv() {
                    watcher.start_outfits(&outfit_profile, &outfit_player, _widget.as_ref(), private_root);
                    watcher.monitor(proc, session, slot, skin_lease);
                }
            })
            .map_err(disk)?;
        let mut job = self.job();
        ctx.check()?;
        let proc = process::spawn_game(
            &prepared.java,
            &prepared.plan.args,
            &prepared.dir,
            prepared.major,
        )?;
        let s = Session {
            id: p.id.clone(),
            lan_patch: false,
            pid: proc.pid(),
            started: proc.started(),
            java,
            log: proc.log_name().into(),
            exit: None,
        };
        if let Some(warning) = skin_warning {
            job.warning = Some(warning);
        }
        let mut book = self.windows();
        book.group_mut(&s.id).active.insert(slot, s.clone());
        if book.persist_after_start(&self.data, &s, slot).is_err() {
            job.warning = Some(LOST.into());
        }
        tx.send((proc, s)).map_err(|_| LOST.to_string())
    }

    // A terminating secondary process must never unlock the primary build.
    // Back up the primary saves once after all processes relinquish ownership.
    pub(super) fn release_window(&self, slot: u8, s: &Session, error: &Option<String>) -> bool {
        let _gate = self.world_pending.lock().unwrap_or_else(|e| e.into_inner());
        let mut job = self.wait_for_writer();
        let mut books = self.windows();
        if books
            .group(&s.id)
            .and_then(|b| b.active.get(&slot))
            .is_none_or(|old| old.id != s.id || old.pid != s.pid || old.started != s.started)
        {
            return false;
        }
        let base = books.id == s.id;
        let book = books.group_mut(&s.id);
        book.active.remove(&slot);
        if let Some(msg) = error {
            book.errors.insert(slot, msg.clone());
        }
        let done = book.active.is_empty();
        if done {
            book.approved = None;
        }
        let persisted = if base && slot == 0 {
            profiles::save_key(&self.data, KEY, "").is_ok()
        } else {
            books.persist(&self.data).is_ok()
        };
        let remaining = books.running().map(|mut live| {
            if !persisted {
                live.warning = Some(LOST.into());
            }
            live
        });
        if done {
            // Finalize this build, even when others remain live. Keep its
            // siblings protected until its own backup and cleanup complete.
            self.mark_closing(&mut job, &s.id);
            job.session = remaining.map(Box::new);
            true
        } else {
            *job = remaining.expect("live slot");
            false
        }
    }
    pub(super) fn publish_primary(&self, s: &Session) -> Progress {
        self.register_primary(s);
        let book = self.windows();
        let mut job = book.running().expect("registered primary");
        if book.persist_after_start(&self.data, s, 0).is_err() {
            job.success = false;
            job.stage = LOST.into();
        }
        job
    }
    pub(super) fn surviving_sessions(&self) -> Option<Progress> {
        self.windows().running()
    }

    pub(super) fn restore_windows(
        self: &Arc<Self>,
        recover: impl Fn(u32, u64, &Path) -> Result<Option<Running>>,
    ) -> Result<bool> {
        let Some(mut records) = load(&profiles::open(&self.data)?)? else {
            profiles::save_key(&self.data, EXTRA, "")?;
            self.job().warning = Some(UNVERIFIED.to_owned());
            return Ok(false);
        };
        if records.is_empty() {
            return Ok(false);
        }
        if let Some(s) = profiles::load_key(&self.data, KEY)?
            .and_then(|raw| serde_json::from_str::<Session>(&raw).ok())
            .filter(|s| s.valid() && s.exit.is_none())
        {
            records.insert(0, (0, s));
        }
        let mut live = vec![];
        let mut pids = BTreeSet::new();
        let mut book = self.windows();
        let mut warning = None;
        for (slot, s) in records {
            if profiles::get(&self.data, &s.id).is_err() {
                continue;
            }
            let java = self.data.join("game").join(&s.java);
            let proc = match ensure_real(&java).and_then(|()| recover(s.pid, s.started, &java)) {
                Ok(Some(proc)) => proc,
                Ok(None) => continue,
                // A PID reused by an inaccessible process after reboot must
                // not keep the launcher from recovering the remaining games.
                Err(_) => {
                    warning = Some(UNVERIFIED.to_owned());
                    continue;
                }
            };
            if !pids.insert(s.pid)
                || book
                    .group(&s.id)
                    .is_some_and(|g| g.active.contains_key(&slot))
            {
                warning = Some(UNVERIFIED.into());
                continue;
            }
            book.group_mut(&s.id).active.insert(slot, s.clone());
            live.push((slot, s, proc));
        }
        // If the original primary stopped in the meantime, promote the
        // first surviving build and make its primary durable before trimming.
        if let Some(s) = book.active.get(&0) {
            s.save(&self.data)?
        } else if !live.is_empty() {
            profiles::save_key(&self.data, KEY, "")?
        }
        book.persist(&self.data)?;
        if live.is_empty() {
            drop(book);
            self.job().warning = warning;
            return Ok(false);
        }
        let mut current = book.running().ok_or(INVALID)?;
        current.warning = warning;
        drop(book);
        *self.job() = current;
        for (slot, s, proc) in live {
            let worker = self.clone();
            thread::Builder::new()
                .name(format!("minecraft-{slot}"))
                .spawn(move || worker.monitor(proc, s, slot, None))
                .map_err(disk)?;
        }
        Ok(true)
    }
}
