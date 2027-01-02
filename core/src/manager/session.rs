use super::*;
use crate::{
    diagnostics::{history, logs, Finding},
    process::{self, Running},
};
use std::thread;
#[cfg(test)]
use std::time::{Duration, SystemTime};

const KEY: &str = "bh4:game-process";
pub(super) mod slots;

#[derive(Clone, Serialize, Deserialize)]
struct Session {
    id: String,
    #[serde(default)]
    lan_patch: bool,
    pid: u32,
    started: u64,
    java: String,
    log: String,
    exit: Option<i32>,
}

fn note(f: &Finding) -> String {
    let source = match f.params.get("source").map(String::as_str) {
        Some("latest.log") => "latest.log",
        Some("crash-reports") => "crash-reports",
        Some("hs_err_pid") => "hs_err_pid*.log",
        _ => "запуск Minecraft",
    };
    format!("{}. {} Журнал — {}", f.title, f.advice, source)
}

// The first notification and the history panel always describe the same run.
// A read-only disk or unavailable mod cache must never prevent the final backup.
fn diagnosis_for(data: &Path, s: &Session) -> Option<String> {
    diagnosis_at(data, s, &data.join("instances").join(&s.id))
}

fn diagnosis_at(data: &Path, s: &Session, root: &Path) -> Option<String> {
    let p = profiles::get(data, &s.id).ok();
    if let Some(first) = p
        .as_ref()
        .and_then(|p| history::find(data, p, &logs::key(&s.log)).ok().flatten())
        .and_then(|e| e.findings.into_iter().next())
    {
        return Some(note(&first));
    }
    let run = logs::session(root, &s.log, s.pid, s.started);
    let findings = diagnostics::explain(
        data,
        p.as_ref(),
        &run,
        s.exit,
        Arc::new(AtomicBool::new(false)),
    );
    let msg = note(findings.first()?);
    if let Some(p) = p {
        let event = history::from_run(&p, run, s.exit, findings);
        let _ = history::save(data, &p, &event);
    }
    Some(msg)
}

// Extracted JNA and Netty binaries can remain locked for the lifetime of the JVM.
// They must not pollute the verified DLL directory shared by multiple profiles.
fn scratch_for_jvm(args: &mut [String]) -> Result<Option<tempfile::TempDir>> {
    let mut scratch: Option<tempfile::TempDir> = None;
    for arg in args {
        let Some((key, _)) = arg.split_once('=') else {
            continue;
        };
        if !matches!(
            key,
            "-Djna.tmpdir"
                | "-Dio.netty.native.workdir"
                | "-Dorg.lwjgl.system.SharedLibraryExtractPath"
        ) {
            continue;
        }
        let dir = match &scratch {
            Some(d) => d,
            None => scratch.insert(
                tempfile::Builder::new()
                    .prefix("BlockHarbor-")
                    .tempdir()
                    .map_err(disk)?,
            ),
        };
        let path = dir
            .path()
            .to_str()
            .ok_or("Недопустимый путь к временной папке Windows.")?;
        *arg = format!("{key}={path}");
    }
    Ok(scratch)
}

impl Session {
    fn running(&self) -> Progress {
        Progress {
            kind: "launch".into(),
            id: self.id.clone(),
            lan_patch: self.lan_patch,
            stage: "Minecraft запущен".into(),
            pid: Some(self.pid),
            process_identity: Some((self.started, self.java.clone())),
            playing: true,
            success: true,
            ..Default::default()
        }
    }
    fn save(&self, data: &Path) -> Result<()> {
        profiles::save_key(
            data,
            KEY,
            &serde_json::to_string(self).map_err(|_| "Не удалось записать состояние игры.")?,
        )
    }
    fn valid(&self) -> bool {
        self.id.len() == 32
            && self.id.bytes().all(|c| c.is_ascii_hexdigit())
            && self.pid > 0
            && self.started > 0
            && safe_part(&self.log)
            && self.log.starts_with("blockharbor-")
            && self.log.ends_with(".log")
            && safe_rel(&self.java)
            && self.java.starts_with("runtime/")
            && self.java.ends_with("/bin/javaw.exe")
    }
}

impl Manager {
    /// Queue the same graceful close as clicking the game's window button.
    /// The process monitor, not this request, releases the profile after exit.
    pub fn close_game(&self, id: &str) -> Result<()> {
        self.close_game_with(id, process::request_close)
    }

    fn close_game_with(
        &self,
        id: &str,
        request: impl FnOnce(u32, u64, &Path) -> Result<()>,
    ) -> Result<()> {
        const NOT_PLAYING: &str = "В этой сборке сейчас нет запущенной игры.";
        const UNVERIFIED: &str = "Не удалось подтвердить сеанс Minecraft. Закрой игру вручную.";
        // Keep ownership and the PID stable during the nonblocking request.
        let job = self.job();
        if job.kind != "launch" || !job.playing || job.running || !job.uses(id) {
            return Err(NOT_PLAYING.into());
        }
        let job = job.game_for(id).ok_or(NOT_PLAYING)?;
        let pid = job.pid.filter(|&pid| pid > 0).ok_or(UNVERIFIED)?;
        let (started, relative) = job
            .process_identity
            .as_ref()
            .filter(|(t, _)| *t > 0)
            .ok_or(UNVERIFIED)?;
        self.signal_window(id, pid, *started, relative, request)
    }

    fn signal_window(
        &self,
        id: &str,
        pid: u32,
        started: u64,
        relative: &str,
        request: impl FnOnce(u32, u64, &Path) -> Result<()>,
    ) -> Result<()> {
        const UNVERIFIED: &str = "Не удалось подтвердить сеанс Minecraft. Закрой игру вручную.";
        let profile = profiles::get(&self.data, id)?;
        let receipt = previous(&marker(&self.data, &profile, false), &profile)
            .filter(|r| r.complete)
            .ok_or(UNVERIFIED)?;
        let expected = receipt.java.strip_suffix("java.exe").ok_or(UNVERIFIED)?;
        if relative != format!("{expected}javaw.exe") {
            return Err(UNVERIFIED.into());
        }
        let java = self.data.join("game").join(relative);
        ensure_real(&java)?;
        if !java.is_file() {
            return Err(UNVERIFIED.into());
        }
        request(pid, started, &java)
    }

    pub(super) fn restore_game(self: &Arc<Self>) -> Result<()> {
        if self.restore_windows(process::recover)? {
            return Ok(());
        }
        self.restore_using(process::recover)
    }

    fn restore_using(
        self: &Arc<Self>,
        recover: impl FnOnce(u32, u64, &Path) -> Result<Option<Running>>,
    ) -> Result<()> {
        let Some(raw) = profiles::load_key(&self.data, KEY)? else {
            return Ok(());
        };
        let Ok(s) = serde_json::from_str::<Session>(&raw) else {
            return Ok(());
        };
        if !s.valid() || profiles::get(&self.data, &s.id).is_err() {
            return Ok(());
        }
        let java = self.data.join("game").join(&s.java);
        let process = if s.exit.is_none() {
            ensure_real(&java).and_then(|()| recover(s.pid, s.started, &java))
        } else {
            Ok(None)
        };
        let error = match process {
            Ok(Some(proc)) => {
                *self.job() = s.running();
                self.register_primary(&s);
                let worker = self.clone();
                thread::Builder::new()
                    .name("minecraft".into())
                    .spawn(move || worker.monitor(proc, s, 0, None))
                    .map_err(disk)?;
                return Ok(());
            }
            Ok(None) if s.exit.is_none() => {
                // The user closed the launcher, and the recorded process
                // has already finished. Resume its final backup asynchronously.
                self.begin_exit(&s.id);
                let worker=self.clone();
                thread::Builder::new().name("worlds-after".into())
                    .spawn(move || {
                        let error=diagnosis_for(&worker.data,&s);
                        worker.finish_exit(s,error,true,false);
                    }).map_err(disk)?;
                return Ok(());
            }
            Ok(None) => diagnosis_for(&self.data, &s),
            // A PID may have been reused by an inaccessible Windows process.
            // Do not attach to it or permanently block the launcher on startup.
            Err(_) => Some("Не удалось проверить прошлый сеанс Minecraft. Перед повторным запуском убедись, что игра закрыта.".into()),
        };
        if let Some(msg) = error {
            *self.job() = Progress {
                kind: "launch".into(),
                id: s.id,
                exit_code: s.exit,
                error: Some(msg),
                ..Default::default()
            };
        }
        profiles::save_key(&self.data, KEY, "")?;
        Ok(())
    }

    pub(super) fn play(
        self: &Arc<Self>,
        ctx: &Ctx,
        p: &Profile,
        player: &Player,
        join: Option<JoinRequest>,
    ) -> Result<()> {
        // Only a dedicated, explicit launch request after guest comparison can
        // supply a target. A normal Play never consults a persisted address.
        let mut pending = join
            .map(|request| self.begin_join(ctx, p, request))
            .transpose()?;
        crate::visual::recover(&self.data.join("instances").join(&p.id))?;
        self.automatic(p, true)?;
        ctx.check()?;
        crate::mods::recover(&self.data.join("instances").join(&p.id))?;
        let connected = p.version == "1.8" && p.loader == "vanilla" && self.bridge().connected();
        let patch = join::lan_client(p, connected, pending.as_ref());
        let mut prepared = match &patch {
            Some(client) => integrity::prepare_lan_client(&self.data, ctx, p, client, player)?,
            None => integrity::prepare_game(&self.data, ctx, p, player)?,
        };
        let runtime = patch.as_ref().unwrap_or(p);
        crate::manager::hub::launch::apply(
            &self.data,
            &prepared.dir,
            &runtime.version,
            &mut prepared.plan.args,
        )?;
        let _scratch = scratch_for_jvm(&mut prepared.plan.args)?;
        // The session-owned channel carries Vanilla 1.8.x textures, too. Its
        // temporary files are removed when this particular game exits.
        let _invite = coop::chat::attach(self, runtime, &prepared.dir, &mut prepared.plan.args);
        let (skin_lease, skin_warning) = self.prepare_skins(ctx, runtime, &prepared.dir, true)?;
        // The first skin setup may download a provider. Verify the room,
        // manifest and guest port again after it, immediately before launch.
        if let Some(intent) = &mut pending {
            self.check_join(ctx, p, intent)?;
        }
        ctx.progress("Запускаем Minecraft", 0, 0);
        let rel = prepared
            .java
            .strip_prefix(&ctx.root)
            .ok()
            .and_then(Path::to_str)
            .ok_or("Недопустимый путь Java.")?
            .replace('\\', "/");
        // Serialize the last cancellation check with spawning and recording the PID.
        let mut job = self.job();
        ctx.check()?;
        if let Some(intent) = pending {
            intent.consume(p, &mut prepared)?;
        }
        let proc = process::spawn_game(
            &prepared.java,
            &prepared.plan.args,
            &prepared.dir,
            prepared.major,
        )?;
        drop(prepared.plan);
        let s = Session {
            id: p.id.clone(),
            lan_patch: patch.is_some(),
            pid: proc.pid(),
            started: proc.started(),
            java: rel,
            log: proc.log_name().into(),
            exit: None,
        };
        *job = self.publish_primary(&s);
        if let Some(message) = skin_warning {
            job.success = false;
            job.stage = message;
        }
        drop(job);
        self.writer_done.notify_all();
        self.start_outfits(runtime, player, _invite.as_ref(), None);
        self.monitor(proc, s, 0, skin_lease);
        Ok(())
    }
    fn monitor(
        &self,
        mut proc: Running,
        mut s: Session,
        slot: u8,
        skin_lease: Option<render::Lease>,
    ) {
        let mut day = hub::GameDay::default();
        let mut result = proc.poll();
        while matches!(result, Ok(None)) {
            day.alive(self, &s.id);
            result = proc.wait_for_change();
        }
        s.exit = result.as_ref().ok().copied().flatten();
        let exited = s.exit.is_some();
        let error = match result {
            Ok(_) if slot != 0 => {
                diagnosis_at(&self.data, &s, &slots::directory(&self.data, &s.id, slot))
            }
            Ok(_) => diagnosis_for(&self.data, &s),
            Err(e) => Some(e),
        };
        // Release this process's temporary adapter before a new launch can
        // claim the same instance. A reattached JVM has no in-memory lease.
        if skin_lease.is_none() && exited {
            let _ = render::remove_stale(&slots::directory(&self.data, &s.id, slot));
        }
        drop(skin_lease);
        if self.release_window(slot, &s, &error) {
            // release_window already marked the handoff under both locks.
            self.clear_solo(&s.id);
            self.finish_exit(s, error, exited, slot == 0);
        }
    }

    fn begin_exit(&self, id: &str) {
        self.clear_solo(id);
        // If a manual ZIP was started in-game, wait for that one copy.
        // Never hold the progress mutex while waiting for the world lock.
        let _gate = self.world_pending.lock().unwrap_or_else(|e| e.into_inner());
        let mut job = self.wait_for_writer();
        self.mark_closing(&mut job, id);
    }
    fn mark_closing(&self, job: &mut Progress, id: &str) {
        self.stop.store(false, Ordering::Release);
        *job = Progress {
            kind: "launch".into(),
            id: id.to_owned(),
            running: true,
            stage: "Завершаем сеанс Minecraft".into(),
            finalizing: true,
            ..Default::default()
        };
    }

    fn finish_exit(&self, s: Session, error: Option<String>, exited: bool, remember_error: bool) {
        let warning = if exited {
            profiles::get(&self.data, &s.id)
                .and_then(|p| self.automatic(&p, false))
                .err()
        } else {
            None
        };
        if let Some(mut live) = self.surviving_sessions() {
            if error.is_some() {
                live.failed_launch = Some(s.id);
                live.error = error;
                live.build_issue = true;
            }
            live.warning = warning;
            self.finish_work(live);
            return;
        }
        if remember_error && error.is_some() && s.exit.is_some() {
            let _ = s.save(&self.data);
        } else {
            let _ = profiles::save_key(&self.data, KEY, "");
        }
        self.finish_work(Progress {
            id: s.id,
            kind: "launch".into(),
            exit_code: s.exit,
            success: error.is_none(),
            error,
            warning,
            ..Default::default()
        });
    }
}

// Read only the recovery marker before choosing a launcher version. No
// monitors or backup threads can own the single-writer lock at this point.
pub(super) fn unfinished(data: &Path) -> Result<bool> {
    if !data
        .join("settings.sqlite3")
        .try_exists()
        .map_err(crate::disk)?
    {
        return Ok(false);
    }
    let db = profiles::open(data)?;
    let has_settings: bool = db
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='settings')",
            [],
            |r| r.get(0),
        )
        .map_err(|_| "Не удалось проверить запуск Minecraft.")?;
    if !has_settings {
        return Ok(false);
    }
    Ok(slots::unfinished(&db)?
        || profiles::setting(&db, KEY)?
            .and_then(|raw| serde_json::from_str::<Session>(&raw).ok())
            .is_some_and(|s| s.valid() && s.exit.is_none()))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn close_only_requests_for_the_playing_instance_and_its_verified_runtime() {
        let temp = tempfile::tempdir().unwrap();
        let data = temp.path().join("BlockHarbor-4");
        let m = Manager::open(data.clone()).unwrap();
        let id = m.library(None).unwrap().active;
        let p = profiles::get(&data, &id).unwrap();
        let java = data.join("game/runtime/test/bin/javaw.exe");
        fs::create_dir_all(java.parent().unwrap()).unwrap();
        fs::write(&java, b"placeholder").unwrap();
        let session = Session {
            id: id.clone(),
            lan_patch: false,
            pid: 333,
            started: 1234,
            java: "runtime/test/bin/javaw.exe".into(),
            log: "blockharbor-test.log".into(),
            exit: None,
        };
        let rejected = |profile: &str| {
            assert!(m
                .close_game_with(profile, |_, _, _| panic!("unexpected window request"))
                .is_err());
        };
        rejected(&id);
        *m.job() = session.running();
        rejected(&id); // No installation receipt.
        let mut receipt = Receipt {
            id: id.clone(),
            game: p.version.clone(),
            loader: p.loader.clone(),
            pin: Some("47.4.32".into()),
            target: p.version.clone(),
            java: "runtime/other/bin/java.exe".into(),
            java_major: 17,
            complete: true,
        };
        let path = marker(&data, &p, false);
        save(&path, &receipt).unwrap();
        rejected(&id); // Receipt points to a different Java.
        receipt.java = "runtime/test/bin/java.exe".into();
        save(&path, &receipt).unwrap();
        rejected(&"0".repeat(32));
        m.job().running = true;
        rejected(&id); // Don't race a manual world backup.
        m.job().running = false;
        let mut called = false;
        m.close_game_with(&id, |pid, start, expected| {
            called = true;
            assert_eq!((pid, start, expected), (333, 1234, java.as_path()));
            Ok(())
        })
        .unwrap();
        assert!(called);
        assert!(m.progress().playing);
        assert!(m
            .close_game_with(&id, |_, _, _| Err("no window".into()))
            .is_err());
        assert!(m.progress().playing);
        let serialized = serde_json::to_string(&m.progress()).unwrap();
        assert!(!serialized.contains("javaw") && !serialized.contains("processIdentity"));
        m.job().process_identity = None;
        rejected(&id);
    }

    #[test]
    fn isolate_jvm_temp_files() {
        let mut args = vec![
            "-Djava.library.path=readonly".into(),
            "-Djna.tmpdir=readonly".into(),
            "-Dio.netty.native.workdir=readonly".into(),
            "-Dorg.lwjgl.system.SharedLibraryExtractPath=readonly".into(),
        ];
        let scratch = scratch_for_jvm(&mut args).unwrap().unwrap();
        let path = scratch.path().to_owned();
        assert!(path.is_dir());
        assert_eq!(args[0], "-Djava.library.path=readonly");
        for arg in &args[1..] {
            assert_eq!(arg.split_once('=').unwrap().1, path.to_str().unwrap());
        }
        drop(scratch);
        assert!(!path.exists());
    }
    #[test]
    fn inaccessible_reused_pid_does_not_lock_profiles_or_repeat() {
        let dir = tempfile::tempdir().unwrap();
        let data = dir.path().join("BlockHarbor-4");
        let m = Manager::open(data.clone()).unwrap();
        let id = m.library(None).unwrap().active;
        Session {
            id: id.clone(),
            lan_patch: false,
            pid: 7,
            started: 1,
            java: "runtime/test/bin/javaw.exe".into(),
            log: "blockharbor-test.log".into(),
            exit: None,
        }
        .save(&data)
        .unwrap();
        m.restore_using(|_, _, _| Err("access denied".into()))
            .unwrap();
        let state = m.progress();
        assert!(!state.playing && !state.running && !state.success);
        assert!(state.error.unwrap().contains("прошлый сеанс"));
        m.library(Some(Op::Select { id })).unwrap();
        drop(m);
        assert!(Manager::open(data).unwrap().progress().error.is_none());
    }

    #[test]
    fn online_diagnosis_is_current_and_never_exposes_game_text() {
        let dir = tempfile::tempdir().unwrap();
        let s = Session {
            id: "0123456789abcdef0123456789abcdef".into(),
            lan_patch: false,
            pid: 1,
            started: 1,
            java: "runtime/test/bin/javaw.exe".into(),
            log: "blockharbor-run.log".into(),
            exit: Some(1),
        };
        let logs = dir.path().join("instances").join(&s.id).join("logs");
        fs::create_dir_all(&logs).unwrap();
        fs::write(logs.join(&s.log), "Вход Microsoft.").unwrap();
        let latest = logs.join("latest.log");
        fs::write(&latest, "OutOfMemoryError private-test-value").unwrap();
        let f = File::options().write(true).open(latest).unwrap();
        f.set_modified(SystemTime::now() - Duration::from_secs(60))
            .unwrap();
        assert!(!diagnosis_for(dir.path(), &s).unwrap().contains("памяти"));
        f.set_modified(SystemTime::now() + Duration::from_secs(1))
            .unwrap();
        let error = diagnosis_for(dir.path(), &s).unwrap();
        assert!(
            error.contains("памяти")
                && error.contains("latest.log")
                && !error.contains("private-test-value")
        );
    }
    #[test]
    fn zero_exit_only_reports_a_current_crash() {
        let dir = tempfile::tempdir().unwrap();
        let s = Session {
            id: "0123456789abcdef0123456789abcdef".into(),
            lan_patch: false,
            pid: 7,
            started: 1,
            java: "runtime/test/bin/javaw.exe".into(),
            log: "blockharbor-test.log".into(),
            exit: Some(0),
        };
        let root = dir.path().join("instances").join(&s.id);
        fs::create_dir_all(root.join("logs")).unwrap();
        fs::create_dir(root.join("crash-reports")).unwrap();
        let log = root.join("logs").join(&s.log);
        fs::write(&log, "Bye").unwrap();
        let report = root.join("crash-reports/crash-this-run.txt");
        fs::write(&report, "GLFW error").unwrap();
        let info = fs::metadata(&log).unwrap();
        let created = info.created().or_else(|_| info.modified()).unwrap();
        let date_report = |when| {
            File::options()
                .write(true)
                .open(&report)
                .unwrap()
                .set_modified(when)
                .unwrap()
        };
        date_report(created - Duration::from_secs(60));
        assert!(diagnosis_for(dir.path(), &s).is_none());
        date_report(created + Duration::from_secs(1));
        assert!(diagnosis_for(dir.path(), &s).unwrap().contains("OpenGL"));
    }

    #[test]
    fn explains_errors_without_returning_user_data() {
        for (msg, hint) in [
            ("OutOfMemoryError", "памяти"),
            ("GLFW error", "OpenGL"),
            ("unsupportedclassversionerror", "Java"),
            ("incompatible mods", "модами"),
            ("classnotfoundexception", "файлы"),
        ] {
            let text = format!("{} secret example", msg.to_ascii_lowercase());
            use crate::diagnostics::{crash, Evidence, Source};
            let diagnoses = crash::analyze(
                &[Evidence {
                    source: Source::Launcher,
                    text,
                }],
                Some(1),
                &[],
            );
            let note = note(&diagnoses[0]);
            assert!(note.contains(hint) && !note.contains("secret"));
        }
    }
    #[test]
    fn last_error_is_restored_once_and_paths_are_bounded() {
        let dir = tempfile::tempdir().unwrap();
        let data = dir.path().join("BlockHarbor-4");
        let m = Manager::open(data.clone()).unwrap();
        let id = m.library(None).unwrap().active;
        let mut s = Session {
            id: id.clone(),
            lan_patch: false,
            pid: 7,
            started: 1,
            java: "runtime/test/bin/javaw.exe".into(),
            log: "blockharbor-test.log".into(),
            exit: Some(2),
        };
        fs::write(
            m.logs(&id).unwrap().join(&s.log),
            "java.lang.OutOfMemoryError",
        )
        .unwrap();
        s.save(&data).unwrap();
        drop(m);
        let m = Manager::open(data.clone()).unwrap();
        assert_eq!(m.progress().exit_code, Some(2));
        assert!(m.progress().error.unwrap().contains("памяти"));
        let analyzed = m
            .diagnostics(&id, crate::diagnostics::Op::Analyze {})
            .unwrap();
        assert_eq!(analyzed["exitCode"], 2);
        let events = m
            .diagnostics(&id, crate::diagnostics::Op::History {})
            .unwrap();
        assert_eq!(events, serde_json::json!([analyzed]));
        drop(m);
        assert!(Manager::open(data).unwrap().progress().error.is_none());
        s.log = "../file".into();
        assert!(!s.valid());
    }
}

#[cfg(test)]
mod world_tests;
