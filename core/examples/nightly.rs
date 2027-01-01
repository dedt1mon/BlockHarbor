//! Windows-only, opt-in. The installed launcher never starts this program.
//! Exercise the same Manager as the desktop in a fresh temporary tree.
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::process::ExitCode;

const VERSION: &str = env!("CARGO_PKG_VERSION");
const MATRIX: &str = include_str!("../../docs/testing/matrix.json");

#[derive(Deserialize)]
struct Matrix {
    version: String,
    rows: Vec<Case>,
}
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Case {
    minecraft: String,
    loader: String,
    loader_version: String,
    java: u64,
    #[serde(default, skip_serializing)]
    mods: bool,
    #[serde(default, skip_serializing)]
    prepared: bool,
    #[serde(default)]
    require_optimizer_set: bool,
}

impl Case {
    #[cfg(any(windows, test))]
    fn selected(&self, filter: Option<&str>) -> bool {
        match filter {
            None => true,
            Some("optimizers") => self.require_optimizer_set,
            Some(key) => key
                .split_once('/')
                .is_some_and(|(game, loader)| self.minecraft == game && self.loader == loader),
        }
    }
}

fn cases(raw: &str) -> Option<Vec<Case>> {
    let matrix: Matrix = serde_json::from_str(raw).ok()?;
    let mut keys = std::collections::HashSet::new();
    if matrix.version != VERSION
        || !(1..=128).contains(&matrix.rows.len())
        || matrix.rows.iter().any(|c| {
            !matches!(
                c.loader.as_str(),
                "Vanilla" | "Forge" | "NeoForge" | "Fabric"
            ) || c.java == 0
                || !bh_core::safe_part(&c.minecraft)
                || (!c.loader_version.is_empty() && !bh_core::safe_part(&c.loader_version))
                || c.require_optimizer_set
                    && (!c.mods
                        || !c.prepared
                        || c.loader_version.is_empty()
                        || !matches!(c.loader.as_str(), "NeoForge" | "Fabric"))
                || !keys.insert((&c.minecraft, &c.loader))
        })
    {
        return None;
    }
    Some(matrix.rows)
}

#[cfg(any(windows, test))]
#[path = "nightly/tray.rs"]
mod tray;

fn main() -> ExitCode {
    let Some(rows) = cases(MATRIX) else {
        eprintln!("Не удалось прочитать список проверок.");
        return ExitCode::from(2);
    };
    let args: Vec<_> = std::env::args().skip(1).collect();
    if args == ["--list"] {
        println!("{}", json!({"version":VERSION, "mode":"list", "rows":rows}));
        return ExitCode::SUCCESS;
    }
    #[cfg(windows)]
    {
        if args == ["--tray"] {
            return match tray::run() {
                Ok(()) => ExitCode::SUCCESS,
                Err(reason) => {
                    eprintln!("Проверка не пройдена. {reason}");
                    ExitCode::FAILURE
                }
            };
        }
        if args == ["--worker"] {
            return if windows::worker(&rows).is_ok() {
                ExitCode::SUCCESS
            } else {
                ExitCode::FAILURE
            };
        }
        if args.first().is_some_and(|s| s == "--run") && args.len() <= 2 {
            return windows::run(&rows, args.get(1).map(String::as_str));
        }
    }
    eprintln!(
        "Список проверок — BlockHarbor-Check.exe --list. Для запуска под Windows используй --run [версия/загрузчик], --run optimizers или --tray."
    );
    ExitCode::from(2)
}

#[cfg(any(windows, test))]
mod check {
    use super::*;
    use bh_core::{
        manager::{Manager, Progress},
        profiles::Op,
    };
    use std::{io::Read, path::Path, sync::Arc};

    pub fn create(m: &Arc<Manager>, c: &Case) -> Option<String> {
        let id = m
            .library(Some(Op::Create {
                optimize: true,
                name: format!("Nightly {} {}", c.minecraft, c.loader),
                version: c.minecraft.clone(),
                loader: c.loader.to_ascii_lowercase(),
                loader_version: (!c.loader_version.is_empty()).then(|| c.loader_version.clone()),
            }))
            .ok()?
            .active;
        let logs = m.logs(&id).ok()?;
        // Never credit a log that existed before this test.
        std::fs::read_dir(logs).ok()?.next().is_none().then_some(id)
    }

    pub fn clean_exit(id: &str, p: &Progress) -> bool {
        p.id == id
            && p.kind == "launch"
            && !p.playing
            && !p.running
            && !p.cancelled
            && p.success
            && p.exit_code == Some(0)
            && p.error.is_none()
    }

    type Project = (&'static str, &'static str, u8);
    const OPTIMIZERS: [Project; 3] = [
        ("sodium", "AANobbMI", b'S'),
        ("iris", "YL57xq9U", b'J'),
        ("lithium", "gvQqBUqZ", b'K'),
    ];
    const FABRIC_API: Project = ("fabric-api", "P7dR8mSH", b'F');

    // Only cases labelled in the release matrix require this set. Standard Forge,
    // older Fabric and Vanilla sessions have their own legitimate starter sets.
    pub fn expected(c: &Case) -> impl Iterator<Item = Project> + '_ {
        OPTIMIZERS
            .into_iter()
            .chain((c.loader == "Fabric").then_some(FABRIC_API))
            .filter(move |_| c.require_optimizer_set)
    }

    // Report only data from the isolated test case. No paths, JVM arguments,
    // account identifiers, log lines or arbitrary metadata cross the pipe.
    #[derive(Default, Debug, Deserialize, Serialize, PartialEq)]
    #[serde(rename_all = "camelCase", deny_unknown_fields)]
    pub struct Evidence {
        pub installed_versions: std::collections::BTreeMap<String, Option<String>>,
        pub renderer_ms: Option<u64>,
        pub window_close_requested: bool,
        pub exit_code: Option<i32>,
        pub final_log_verified: bool,
    }
    fn safe_version(s: &str) -> bool {
        (1..=120).contains(&s.len())
            && s.bytes().any(|b| b.is_ascii_digit())
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b".+-_".contains(&b))
    }
    impl Evidence {
        pub fn valid(&self, c: &Case, passed: bool) -> bool {
            self.installed_versions.iter().all(|(id, version)| {
                expected(c).any(|v| v.0 == id) && version.as_deref().is_none_or(safe_version)
            }) && (!passed
                || (self.installed_versions.len() == expected(c).count()
                    && self.renderer_ms.is_some()
                    && self.window_close_requested
                    && self.exit_code == Some(0)
                    && self.final_log_verified))
        }
    }

    // Bound each JSON message before allocating memory. A short, unrelated or
    // malformed response will never be mistaken for a passing test.
    pub const MAX_EVIDENCE: usize = 2048;
    pub fn send(
        out: &mut impl std::io::Write,
        index: u8,
        status: u8,
        report: &Evidence,
    ) -> std::io::Result<()> {
        let body = serde_json::to_vec(report)?;
        if body.len() > MAX_EVIDENCE {
            return Err(std::io::ErrorKind::InvalidData.into());
        }
        let [lo, hi] = (body.len() as u16).to_le_bytes();
        out.write_all(&[0xac, index, status, lo, hi, 0xfd])?;
        out.write_all(&body)?;
        out.flush()
    }
    pub fn receive(input: &mut impl Read) -> Option<(u8, u8, Evidence)> {
        let mut header = [0u8; 6];
        input.read_exact(&mut header).ok()?;
        let [0xac, index, status, lo, hi, 0xfd] = header else {
            return None;
        };
        let len = usize::from(u16::from_le_bytes([lo, hi]));
        if !(1..=MAX_EVIDENCE).contains(&len) {
            return None;
        }
        let mut body = vec![0u8; len];
        input.read_exact(&mut body).ok()?;
        Some((index, status, serde_json::from_slice(&body).ok()?))
    }

    pub fn verify_inventory(
        c: &Case,
        data: &serde_json::Value,
        report: &mut Evidence,
    ) -> Result<(), u8> {
        let items = data["items"].as_array().ok_or(b'M')?;
        for (id, project, stage) in expected(c) {
            let mut hits = items.iter().filter(|item| {
                item["enabled"] == true
                    && item["ids"]
                        .as_array()
                        .is_some_and(|ids| ids.iter().any(|v| v == id))
            });
            let item = hits.next().ok_or(stage)?;
            if hits.next().is_some()
                || item["project"] != project
                || !item["issues"].as_array().is_some_and(Vec::is_empty)
            {
                return Err(stage);
            }
            report.installed_versions.insert(
                id.to_owned(),
                item["version"]
                    .as_str()
                    .filter(|v| safe_version(v))
                    .map(str::to_owned),
            );
        }
        Ok(())
    }
    pub fn installed(
        m: &Arc<Manager>,
        id: &str,
        c: &Case,
        report: &mut Evidence,
    ) -> Result<(), u8> {
        verify_inventory(
            c,
            &m.mods(id, bh_core::mods::Op::List {}).map_err(|_| b'M')?,
            report,
        )
    }

    // In a clean profile Iris creates a pipeline even without a shader pack.
    // Listing the JAR, scanning its mixins or merely creating the first FML window is
    // not sufficient. Require the complete set in ONE log from the isolated session.
    pub fn initialized(text: &str) -> bool {
        let mut loaded = [false; 5];
        for line in text.lines() {
            if line.contains("/FATAL]")
                || line.contains("Failed to load mods")
                || line.contains("Incompatible mods found!")
            {
                return false;
            }
            if line.contains("/INFO]") {
                loaded[0] |= line.contains("Loaded configuration file for Sodium:");
                loaded[1] |= line.contains("Loaded configuration file for Lithium:");
            }
            if line.contains("Render thread/INFO]") {
                loaded[2] |= line.contains("Creating pipeline for dimension minecraft:overworld");
                loaded[3] |= line.contains("OpenGL Version: ");
                loaded[4] |=
                    line.contains("Created: ") && line.contains("textures/atlas/blocks.png-atlas");
            }
        }
        loaded.into_iter().all(|v| v)
    }
    pub fn renderer_started(logs: &Path, suite: bool) -> bool {
        // Windows does not guarantee ReadDir order. The current Minecraft
        // log can otherwise fall outside the first 32 entries.
        if suite {
            return inspect(&logs.join("latest.log"), true);
        }
        let Ok(entries) = std::fs::read_dir(logs) else {
            return false;
        };
        entries.flatten().take(32).any(|entry| {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            (name == "latest.log" || name.starts_with("blockharbor-") && name.ends_with(".log"))
                && inspect(&entry.path(), false)
        })
    }

    pub fn has_previous_log(logs: &Path) -> bool {
        !matches!(std::fs::symlink_metadata(logs.join("latest.log")),Err(e) if e.kind()==std::io::ErrorKind::NotFound)
    }

    fn inspect(path: &Path, suite: bool) -> bool {
        if bh_core::ensure_real(path).is_err()
            || !std::fs::symlink_metadata(path).is_ok_and(|m| m.is_file())
        {
            return false;
        }
        let Ok(file) = std::fs::File::open(path) else {
            return false;
        };
        // Never accept the head of an oversized log if the fatal error at
        // the end was not read. Also bound memory on a runaway logger.
        const MAX_LOG: u64 = 8 * 1024 * 1024;
        let mut buf = Vec::new();
        if file.take(MAX_LOG + 1).read_to_end(&mut buf).is_err() || buf.len() as u64 > MAX_LOG {
            return false;
        }
        let text = String::from_utf8_lossy(&buf);
        if suite {
            return initialized(&text);
        }
        text.lines().any(|line| {
            line.contains("Created: ") && line.contains("atlas")
                || line.contains("Sound engine started")
                || line.contains("LWJGL Version: ")
                || line.contains("Backend library: LWJGL version ")
        })
    }
}

#[cfg(windows)]
mod windows {
    use super::*;
    use bh_core::manager::Manager;
    use std::{
        io::{self, Read, Write},
        os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle},
        process::{Child, Command, Stdio},
        sync::mpsc,
        thread,
        time::{Duration, Instant},
    };
    use windows_sys::Win32::System::{JobObjects::*, Threading::GetCurrentProcess};

    const POLL: Duration = Duration::from_millis(500);
    const HARD_LIMIT: Duration = Duration::from_secs(30 * 60);

    // Every response includes the case index. Unexpected output, EOF and timeout fail closed.
    fn stage(code: u8) -> &'static str {
        match code {
            b'P' => "passed",
            b'C' => "create",
            b'I' => "install",
            b'V' => "receipt",
            b'S' => "sodiumInventory",
            b'J' => "irisInventory",
            b'K' => "lithiumInventory",
            b'F' => "fabricApiInventory",
            b'M' => "modInventory",
            b'A' => "optimizerRenderer",
            b'B' => "preexistingGameLog",
            b'D' => "finalGameLog",
            b'L' => "launch",
            b'E' => "earlyExit",
            b'R' => "renderer",
            b'W' => "window",
            b'X' => "exit",
            b'T' => "timeout",
            _ => "worker",
        }
    }

    fn test_case(
        manager: &std::sync::Arc<Manager>,
        c: &Case,
        report: &mut check::Evidence,
    ) -> Result<(), u8> {
        let m = manager;
        let id = check::create(m, c).ok_or(b'C')?;
        m.start(&id).map_err(|_| b'I')?;
        loop {
            let p = m.progress();
            if !p.running {
                if p.id != id
                    || p.kind != "install"
                    || !p.success
                    || p.cancelled
                    || p.error.is_some()
                {
                    return Err(b'I');
                }
                break;
            }
            thread::sleep(POLL);
        }
        let installed = m
            .library(None)
            .map_err(|_| b'V')?
            .profiles
            .into_iter()
            .find(|b| b.profile.id == id)
            .ok_or(b'V')?;
        if !installed.installed
            || installed.java_major != Some(c.java)
            || installed.profile.version != c.minecraft
            || installed.profile.loader != c.loader.to_ascii_lowercase()
            || !c.loader_version.is_empty()
                && installed.installed_version.as_deref() != Some(&c.loader_version)
        {
            return Err(b'V');
        }
        if c.require_optimizer_set {
            check::installed(m, &id, c, report)?;
        }
        let logs = m.logs(&id).map_err(|_| b'L')?;
        if c.require_optimizer_set && check::has_previous_log(&logs) {
            return Err(b'B');
        }
        m.launch(&id).map_err(|_| b'L')?;
        let started = Instant::now();
        let mut rendering = None;
        loop {
            let p = m.progress();
            if p.kind != "launch"
                || p.id != id
                || p.error.is_some()
                || p.cancelled
                || !(p.playing || p.running)
            {
                if p.kind == "launch" && p.id == id {
                    report.exit_code = p.exit_code;
                }
                return Err(if p.exit_code.is_some() { b'E' } else { b'L' });
            }
            if p.playing && p.pid.is_some() {
                if rendering.is_none() && check::renderer_started(&logs, c.require_optimizer_set) {
                    rendering = Some(Instant::now());
                    report.renderer_ms = Some(started.elapsed().as_millis() as u64);
                }
                // close_game independently verifies PID, FILETIME, javaw path and a unique
                // visible GLFW/LWJGL window before sending WM_CLOSE to this session only.
                if rendering.is_some_and(|t| t.elapsed() >= Duration::from_secs(15))
                    && m.close_game(&id).is_ok()
                {
                    report.window_close_requested = true;
                    break;
                }
            }
            if started.elapsed() > Duration::from_secs(300) {
                let _ = m.close_game(&id);
                return Err(if rendering.is_some() {
                    b'W'
                } else if c.require_optimizer_set {
                    b'A'
                } else {
                    b'R'
                });
            }
            thread::sleep(POLL);
        }
        let closing = Instant::now();
        while closing.elapsed() < Duration::from_secs(90) {
            let p = m.progress();
            if !p.playing && !p.running {
                if p.kind == "launch" && p.id == id {
                    report.exit_code = p.exit_code;
                }
                report.final_log_verified = check::renderer_started(&logs, c.require_optimizer_set);
                if !report.final_log_verified {
                    return Err(b'D');
                }
                return check::clean_exit(&id, &p).then_some(()).ok_or(b'X');
            }
            thread::sleep(POLL);
        }
        Err(b'X')
    }

    pub fn worker(rows: &[Case]) -> io::Result<()> {
        let mut command = [0];
        let mut input = io::stdin().lock();
        // Wait for the supervisor to attach this process before touching any data.
        input.read_exact(&mut command)?;
        let mut assigned = 0;
        // SAFETY: pseudo-handle for this process and valid BOOL output.
        if unsafe { IsProcessInJob(GetCurrentProcess(), std::ptr::null_mut(), &mut assigned) } == 0
            || assigned == 0
        {
            return Err(io::Error::other("no process boundary"));
        }
        let root = tempfile::tempdir()?;
        let m = Manager::open(root.path().join("BlockHarbor-4")).map_err(io::Error::other)?;
        let mb = m.library(None).map_err(io::Error::other)?.recommended_mb;
        m.preferences("BH_Nightly".into(), mb)
            .map_err(io::Error::other)?;
        let mut out = io::stdout().lock();
        loop {
            let row = rows
                .get(usize::from(command[0]))
                .ok_or(io::ErrorKind::InvalidInput)?;
            let mut report = check::Evidence::default();
            let response = test_case(&m, row, &mut report).err().unwrap_or(b'P');
            check::send(&mut out, command[0], response, &report)?;
            if response != b'P' || input.read(&mut command)? == 0 {
                return Ok(());
            }
        }
    }

    // The supervisor owns the only job handle. Windows reaps only test descendants
    // even if the script crashes or the worker hangs before it can record a PID.
    struct Worker {
        child: Child,
        job: OwnedHandle,
        reply: mpsc::Receiver<(u8, u8, check::Evidence)>,
        outer: tempfile::TempDir,
    }
    impl Worker {
        fn start() -> io::Result<Self> {
            // SAFETY: anonymous job with default, non-inheritable security attributes.
            let raw = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
            if raw.is_null() {
                return Err(io::Error::last_os_error());
            }
            // SAFETY: unique freshly created Windows handle.
            let job = unsafe { OwnedHandle::from_raw_handle(raw) };
            let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            // SAFETY: pointer and size refer to the matching C structure.
            if unsafe {
                SetInformationJobObject(
                    raw,
                    JobObjectExtendedLimitInformation,
                    std::ptr::addr_of!(info).cast(),
                    std::mem::size_of_val(&info) as u32,
                )
            } == 0
            {
                return Err(io::Error::last_os_error());
            }
            let outer = tempfile::Builder::new().prefix("bh15-").tempdir()?;
            let mut child = Command::new(std::env::current_exe()?)
                .arg("--worker")
                .current_dir(outer.path())
                .env("TEMP", outer.path())
                .env("TMP", outer.path())
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .spawn()?;
            // SAFETY: both handles remain owned here. The worker is blocked on stdin.
            if unsafe { AssignProcessToJobObject(raw, child.as_raw_handle()) } == 0 {
                let err = io::Error::last_os_error();
                let _ = child.kill();
                let _ = child.wait();
                return Err(err);
            }
            let mut output = child.stdout.take().ok_or(io::ErrorKind::BrokenPipe)?;
            let (tx, reply) = mpsc::sync_channel(1);
            thread::Builder::new().spawn(move || {
                while let Some(reply) = check::receive(&mut output) {
                    if tx.send(reply).is_err() {
                        break;
                    }
                }
            })?;
            Ok(Self {
                child,
                job,
                reply,
                outer,
            })
        }
        fn check(&mut self, index: usize, case: &Case) -> (u8, check::Evidence) {
            if self
                .child
                .stdin
                .as_mut()
                .is_none_or(|s| s.write_all(&[index as u8]).is_err())
            {
                return (b'?', check::Evidence::default());
            }
            match self.reply.recv_timeout(HARD_LIMIT) {
                Ok((row, code, evidence))
                    if usize::from(row) == index && evidence.valid(case, code == b'P') =>
                {
                    (code, evidence)
                }
                Ok(_) | Err(mpsc::RecvTimeoutError::Disconnected) => {
                    (b'?', check::Evidence::default())
                }
                Err(mpsc::RecvTimeoutError::Timeout) => (b'T', check::Evidence::default()),
            }
        }
        fn finish(mut self) -> bool {
            drop(self.child.stdin.take());
            let start = Instant::now();
            let mut clean = false;
            while start.elapsed() < Duration::from_secs(30) {
                if let Ok(Some(exit)) = self.child.try_wait() {
                    clean = exit.success();
                    break;
                }
                thread::sleep(POLL);
            }
            drop(self.job);
            let _ = self.child.wait();
            self.outer.close().is_ok() && clean
        }
    }

    pub fn run(rows: &[Case], filter: Option<&str>) -> ExitCode {
        let mut worker = None;
        let mut results = Vec::new();
        let mut ok = true;
        let mut clean = true;
        let start = time::OffsetDateTime::now_utc().unix_timestamp();
        for (index, c) in rows.iter().enumerate() {
            let key = format!("{}/{}", c.minecraft, c.loader);
            if !c.selected(filter) {
                continue;
            }
            let now = Instant::now();
            eprintln!("Проверяем {key}");
            if worker.is_none() {
                worker = Worker::start().ok();
            }
            let (status, evidence) = worker
                .as_mut()
                .map_or_else(|| (b'?', check::Evidence::default()), |w| w.check(index, c));
            if status != b'P' {
                ok = false;
                if let Some(w) = worker.take() {
                    clean &= w.finish();
                }
            }
            let required = check::expected(c).map(|v| v.0).collect::<Vec<_>>();
            results.push(
                json!({"case":c,"result":stage(status),"elapsedMs":now.elapsed().as_millis(),
                    "evidence":evidence,"requiredMods":required,"verifiedMods":if status == b'P' {required.as_slice()}else{&[]}}),
            );
        }
        if let Some(w) = worker {
            clean &= w.finish();
        }
        ok &= clean && !results.is_empty();
        println!(
            "{}",
            json!({"version":VERSION,"mode":"local-profile-window","revision":format!("v{VERSION}"),"startedUnix":start,
            "fullMatrix":filter.is_none(),"cleanShutdown":clean,"passed":ok,"rows":results})
        );
        if ok {
            ExitCode::SUCCESS
        } else {
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use bh_core::{manager::Manager, manager::Progress};
    #[test]
    fn rejects_empty_duplicate_or_wrong_build() {
        let row = json!({"minecraft":"1.20.1","loader":"Vanilla","loaderVersion":"","java":17});
        assert!(cases(&json!({"version":VERSION,"rows":[]}).to_string()).is_none());
        assert!(cases(&json!({"version":"wrong","rows":[row]}).to_string()).is_none());
        assert!(cases(&json!({"version":VERSION,"rows":[row,row]}).to_string()).is_none());
    }
    #[test]
    fn uses_temporary_profile_and_requires_game_evidence() {
        let key = json!({"minecraft":"1.20.1","loader":"Forge","loaderVersion":"47.4.32","java":17,
            "prepared":false, "note":"sensitive log text"});
        let rows = cases(&json!({"version":VERSION,"rows":[key]}).to_string()).unwrap();
        assert!(!json!(rows).to_string().contains("sensitive"));
        let root = tempfile::tempdir().unwrap();
        let m = Manager::open(root.path().join("BlockHarbor-4")).unwrap();
        let id = check::create(&m, &rows[0]).unwrap();
        let l = m.library(None).unwrap();
        let b = l.profiles.iter().find(|b| b.profile.id == id).unwrap();
        assert_eq!(b.profile.loader_version.as_deref(), Some("47.4.32"));
        assert!(!b.installed);
        let logs = m.logs(&id).unwrap();
        let put = |name: &str, text: &str| std::fs::write(logs.join(name), text).unwrap();
        put("old.log", "Sound engine started");
        put(
            "latest.log",
            "Picked up JAVA_TOOL_OPTIONS\n[main/INFO] starting\n",
        );
        assert!(!check::renderer_started(&logs, false));
        put(
            "latest.log",
            "[Render thread/INFO]: Created: 1024x1024x4 minecraft:textures/atlas/blocks.png-atlas",
        );
        assert!(check::renderer_started(&logs, false));
        assert!(!check::renderer_started(&logs, true));
        assert!(check::expected(&rows[0]).next().is_none());
        let required = cases(MATRIX)
            .unwrap()
            .into_iter()
            .find(|c| c.require_optimizer_set)
            .unwrap();
        assert!(check::installed(&m, &id, &required, &mut check::Evidence::default()).is_err());
    }
    #[test]
    fn optimizer_cases_are_data_driven_and_other_profiles_are_skipped() {
        let rows = cases(MATRIX).unwrap();
        let suites = rows
            .iter()
            .filter(|c| c.selected(Some("optimizers")))
            .collect::<Vec<_>>();
        for key in [
            "1.21.10/NeoForge",
            "1.21.1/NeoForge",
            "1.20.1/Fabric",
            "1.21.1/Fabric",
            "1.21.4/Fabric",
        ] {
            assert_eq!(suites.iter().filter(|c| c.selected(Some(key))).count(), 1);
        }
        for row in &rows {
            assert!(row.selected(None));
            assert!(!row.selected(Some("1.21")));
            if !row.require_optimizer_set {
                assert_eq!(check::expected(row).count(), 0);
            } else {
                assert_eq!(
                    check::expected(row).count(),
                    if row.loader == "Fabric" { 4 } else { 3 }
                );
            }
        }
        let future = json!({"minecraft":"1.21.8","loader":"NeoForge","loaderVersion":"21.8.1","java":21,
                             "mods":true, "prepared":true,"requireOptimizerSet":true});
        let validate =
            |row: &serde_json::Value| cases(&json!({"version":VERSION,"rows":[row]}).to_string());
        assert!(validate(&future).is_some());
        for (field, wrong) in [
            ("loader", json!("Vanilla")),
            ("loader", json!("Forge")),
            ("loaderVersion", json!("")),
            ("prepared", json!(false)),
            ("mods", json!(false)),
        ] {
            let mut invalid = future.clone();
            invalid[field] = wrong;
            assert!(validate(&invalid).is_none());
        }
    }
    #[test]
    fn inventory_requires_each_correct_active_project_once() {
        for c in cases(MATRIX)
            .unwrap()
            .iter()
            .filter(|r| r.require_optimizer_set)
        {
            let mut items: Vec<_> = check::expected(c)
                .map(
                    |(id, project, _)| json!({"enabled":true,"ids":[id],"project":project,"issues":[]}),
                )
                .collect();
            let verify = |data: &[serde_json::Value]| {
                check::verify_inventory(c, &json!({"items":data}), &mut check::Evidence::default())
            };
            assert_eq!(verify(&items), Ok(()));
            for (idx, (_, _, stage)) in check::expected(c).enumerate() {
                for (field, bad_value) in [
                    ("project", json!("other")),
                    ("issues", json!(["wrong loader"])),
                    ("enabled", json!(false)),
                ] {
                    let mut bad = items.clone();
                    bad[idx][field] = bad_value;
                    assert_eq!(verify(&bad), Err(stage));
                }
                let mut missing = items.clone();
                missing.remove(idx);
                assert_eq!(verify(&missing), Err(stage));
                items.push(items[idx].clone());
                assert_eq!(verify(&items), Err(stage));
                items.pop();
            }
        }
    }
    #[test]
    fn optimizer_set_requires_one_complete_fresh_log() {
        let rows = cases(MATRIX).unwrap();
        assert!(rows.iter().any(|r| r.require_optimizer_set
            && r.minecraft == "1.21.10"
            && r.loader_version == "21.10.64"));
        let temp = tempfile::tempdir().unwrap();
        let log = temp.path().join("latest.log");
        let records = [
            "[main/INFO] [Sodium/]: Loaded configuration file for Sodium: 42 options available",
            "[main/INFO] [Lithium/]: Loaded configuration file for Lithium: 163 options available",
            "[Render thread/INFO] [Iris/]: Creating pipeline for dimension minecraft:overworld",
            "[Render thread/INFO] OpenGL Version: 4.5",
            "[Render thread/INFO] Created: 1024x512x4 minecraft:textures/atlas/blocks.png-atlas",
        ];
        for i in 0..records.len() {
            let mut lines = records.to_vec();
            std::fs::write(temp.path().join("blockharbor-test.log"), lines.remove(i)).unwrap();
            std::fs::write(
                &log,
                format!(
                    "Found sodium.jar, iris.jar, lithium.jar\n{}",
                    lines.join("\n")
                ),
            )
            .unwrap();
            assert!(!check::renderer_started(temp.path(), true));
        }
        let text = records.join("\n");
        std::fs::write(&log, &text).unwrap();
        assert!(check::renderer_started(temp.path(), true));
        std::fs::write(&log, format!("{text}\n[main/FATAL]")).unwrap();
        assert!(!check::renderer_started(temp.path(), true));
    }
    #[test]
    fn plain_crlf_log_requires_render_thread_and_no_late_failure() {
        // The standard Mojang layout does not include the logger name.
        let plain = [
            "[17:03:31] [main/INFO]: Loaded configuration file for Lithium: 131 options available, 0 override(s) found",
            "[17:03:31] [main/INFO]: Loaded configuration file for Sodium: 42 options available, 3 override(s) found",
            "[17:03:35] [Render thread/INFO]: OpenGL Version: 4.6",
            "[17:03:37] [Render thread/INFO]: Creating pipeline for dimension minecraft:overworld",
            "[17:03:38] [Render thread/INFO]: Created: 1024x512x4 minecraft:textures/atlas/blocks.png-atlas",
        ].join("\r\n");
        assert!(check::initialized(&plain));
        assert!(!check::initialized(
            &plain.replace("Render thread/INFO", "main/INFO")
        ));
        assert!(!check::initialized(&format!(
            "{plain}\r\n[main/ERROR]: Incompatible mods found!"
        )));
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("latest.log");
        // A previous four MiB prefix must not hide a following fatal error.
        std::fs::write(
            &path,
            format!("{plain}\r\n{}\r\n[main/FATAL]", " ".repeat(4 * 1024 * 1024)),
        )
        .unwrap();
        assert!(!check::renderer_started(temp.path(), true));
        std::fs::File::options()
            .write(true)
            .open(&path)
            .unwrap()
            .set_len(9 * 1024 * 1024)
            .unwrap();
        assert!(!check::renderer_started(temp.path(), true));
    }
    #[test]
    #[ignore = "BH_RENDER_LOGS points to a fresh NeoForge or Fabric log directory"]
    fn optimizer_set_rendered_from_actual_log() {
        let dir = std::path::PathBuf::from(std::env::var_os("BH_RENDER_LOGS").unwrap());
        assert!(check::renderer_started(&dir, true));
    }
    #[test]
    fn rejects_incomplete_stage_reports_and_unexpected_metadata() {
        let rows = cases(MATRIX).unwrap();
        let c = rows
            .iter()
            .find(|c| c.require_optimizer_set && c.loader == "Fabric")
            .unwrap();
        let items: Vec<_> = check::expected(c)
            .map(|(id, project, _)| {
                let version = match id {
                    "sodium" => "0.5.12-beta.2+mc1.20.1",
                    "iris" => "1.7.6",
                    "fabric-api" => "0.92.13+1.20.1",
                    _ => r"C:\Users\Локальный профиль\1.0",
                };
                json!({"enabled":true,"ids":[id],"project":project,"version":version,
                   "issues":[],"unexpectedToken":"omit-me"})
            })
            .collect();
        let mut report = check::Evidence::default();
        check::verify_inventory(c, &json!({"items":items}), &mut report).unwrap();
        assert_eq!(
            report.installed_versions["sodium"].as_deref(),
            Some("0.5.12-beta.2+mc1.20.1")
        );
        assert_eq!(report.installed_versions["lithium"], None);
        let text = serde_json::to_string(&report).unwrap();
        assert!(!text.contains("Users") && !text.contains("omit-me"));
        assert!(report.valid(c, false));
        assert!(!report.valid(c, true));
        report.renderer_ms = Some(4800);
        report.exit_code = Some(0);
        report.window_close_requested = true;
        assert!(!report.valid(c, true));
        report.final_log_verified = true;
        assert!(report.valid(c, true));
        report.installed_versions.remove("fabric-api");
        assert!(!report.valid(c, true));
        report.installed_versions.insert("unknown".to_owned(), None);
        assert!(!report.valid(c, false));
    }

    #[test]
    fn worker_protocol_rejects_short_damaged_and_unbounded_frames() {
        let mut raw = Vec::new();
        let report = check::Evidence::default();
        check::send(&mut raw, 4, b'D', &report).unwrap();
        for i in 0..raw.len() {
            assert!(check::receive(&mut &raw[..i]).is_none());
        }
        let mut pair = raw.clone();
        check::send(&mut pair, 6, b'X', &report).unwrap();
        let mut input = pair.as_slice();
        assert_eq!(
            check::receive(&mut input),
            Some((4, b'D', check::Evidence::default()))
        );
        assert_eq!(
            check::receive(&mut input),
            Some((6, b'X', check::Evidence::default()))
        );
        assert!(input.is_empty());
        for i in [0, 5, 6] {
            let mut bad = raw.clone();
            bad[i] = 0;
            assert!(check::receive(&mut bad.as_slice()).is_none());
        }
        let mut large = report;
        large
            .installed_versions
            .insert("large".into(), Some("9".repeat(check::MAX_EVIDENCE)));
        assert!(check::send(&mut Vec::new(), 1, b'P', &large).is_err());
        assert!(check::receive(&mut &[0xac, 1, b'P', 0xff, 0xff, 0xfd][..]).is_none());
    }

    #[test]
    fn scans_only_the_fresh_game_log_in_unicode_directories() {
        let root = tempfile::tempdir().unwrap();
        let logs = root.path().join("Профиль теста ! 100%").join("logs");
        std::fs::create_dir_all(&logs).unwrap();
        let text = [
            "[main/INFO]: Loaded configuration file for Lithium: 150 options",
            "[main/INFO]: Loaded configuration file for Sodium: 50 options",
            "[Render thread/INFO]: OpenGL Version: 4.6",
            "[Render thread/INFO]: Creating pipeline for dimension minecraft:overworld",
            "[Render thread/INFO]: Created: 1024x512x4 minecraft:textures/atlas/blocks.png-atlas",
        ]
        .join("\r\n");
        for i in 0..48 {
            std::fs::write(logs.join(format!("blockharbor-{i}.log")), &text).unwrap();
        }
        assert!(!check::has_previous_log(&logs));
        assert!(!check::renderer_started(&logs, true));
        std::fs::write(logs.join("latest.log"), &text).unwrap();
        assert!(check::has_previous_log(&logs));
        assert!(check::renderer_started(&logs, true));
        std::fs::write(
            logs.join("latest.log"),
            format!("{text}\r\n[Client shutdown watchdog/FATAL]: stopped"),
        )
        .unwrap();
        assert!(!check::renderer_started(&logs, true));
    }

    #[test]
    fn early_or_unverified_exit_is_not_a_pass() {
        let mut p = Progress::default();
        p.id = "a".into();
        p.kind = "launch".into();
        p.success = true;
        assert!(!check::clean_exit("a", &p));
        p.exit_code = Some(0);
        assert!(check::clean_exit("a", &p));
        assert!(!check::clean_exit("b", &p));
        p.playing = true;
        assert!(!check::clean_exit("a", &p));
        p.playing = false;
        p.exit_code = Some(1);
        assert!(!check::clean_exit("a", &p));
    }
}
