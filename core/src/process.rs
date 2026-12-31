//! Start a prepared game directly, without a shell or a pipe to the launcher.
//! The caller owns installation validation, profile locking and PID persistence.
use crate::{disk, ensure_real, Result};
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use uuid::Uuid;

#[cfg(any(windows, test))]
mod menu;
#[cfg(windows)]
mod windows;
#[cfg(windows)]
pub use windows::recover;
#[cfg(windows)]
pub(crate) use windows::{request_close, request_menu, window_ready};

#[cfg(not(windows))]
pub(crate) fn request_close(_pid: u32, _started: u64, _java: &Path) -> Result<()> {
    Err("Закрой окно Minecraft вручную.".into())
}

#[cfg(not(windows))]
type Process = std::process::Child;
#[cfg(windows)]
type Process = std::os::windows::io::OwnedHandle;

pub struct Running {
    process: Process,
    pid: u32,
    started: u64,
    log: String,
    arg_file: Option<PathBuf>,
}

impl Running {
    pub fn pid(&self) -> u32 {
        self.pid
    }

    /// The exact creation FILETIME on Windows, not the launcher clock.
    pub fn started(&self) -> u64 {
        self.started
    }

    /// The caller persists this name alongside PID and creation time. No name
    /// can be inferred from a recovered PID, so it is empty on recovery.
    pub fn log_name(&self) -> &str {
        &self.log
    }

    /// A dormant JVM is still sampled for play-day accounting. This
    /// timeout is only a heartbeat; an exit wakes the monitor immediately.
    pub(crate) fn wait_for_change(&mut self) -> Result<Option<i32>> {
        #[cfg(windows)]
        {
            let result = windows::wait(&self.process, 1_000)?;
            self.finish_poll(result)
        }
        #[cfg(not(windows))]
        {
            // Non-Windows processes are used only by the native tests.
            std::thread::sleep(std::time::Duration::from_millis(10));
            self.poll()
        }
    }

    pub fn poll(&mut self) -> Result<Option<i32>> {
        #[cfg(windows)]
        let result = windows::poll(&self.process)?;
        #[cfg(not(windows))]
        let result = self
            .process
            .try_wait()
            .map_err(disk)?
            .map(|s| s.code().unwrap_or(-1));
        self.finish_poll(result)
    }

    fn finish_poll(&mut self, result: Option<i32>) -> Result<Option<i32>> {
        if result.is_some() {
            if let Some(path) = self.arg_file.take() {
                remove_args(&path);
            }
        }
        Ok(result)
    }
}

/// Give the desktop its own read-only wait handle. Validation is identical
/// to crash recovery; the WebView never receives the handle or chooses a PID.
#[cfg(windows)]
pub(crate) fn wait_handle(pid: u32, started: u64, java: &Path) -> Option<Process> {
    recover(pid, started, java)
        .ok()
        .flatten()
        .map(|r| r.process)
}

/// Non-Windows processes are supported by native tests only.
#[cfg(not(windows))]
pub fn recover(_pid: u32, _started: u64, _java: &Path) -> Result<Option<Running>> {
    Ok(None)
}

fn validate_path(path: &Path) -> Result<()> {
    if !path.is_absolute() || path.components().any(|c| matches!(c, Component::ParentDir)) {
        return Err(
            "Для запуска требуется полный путь без переходов в родительский каталог.".into(),
        );
    }
    ensure_real(path)
}

fn create_fresh(path: &Path) -> Result<File> {
    ensure_real(path)?;
    let mut opt = OpenOptions::new();
    opt.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opt.mode(0o600);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        // Deny replacement or modification of an open log by a second writer.
        opt.share_mode(windows_sys::Win32::Storage::FileSystem::FILE_SHARE_READ);
    }
    opt.open(path).map_err(disk)
}

fn remove_args(path: &Path) {
    if ensure_real(path).is_ok() {
        let _ = fs::remove_file(path);
    }
}

const LIMIT: usize = 32767;
const TOO_LONG: &str =
    "Командная строка Minecraft слишком длинная для Windows. Сократи путь к папке игры.";

// Upper bound on CreateProcessW's UTF-16 size, including argv[0], quoting,
// separators, escapes for embedded quotes and final backslashes, and the NUL.
fn fits(java: &Path, args: &[String]) -> bool {
    let mut size = java.as_os_str().to_string_lossy().encode_utf16().count() + 3;
    for arg in args {
        let quoted = arg.is_empty() || arg.contains([' ', '\t']);
        size += 1 + 2 * usize::from(quoted);
        let mut slashes = 0;
        for c in arg.encode_utf16() {
            size += 1;
            if c == 34 {
                size += slashes + 1;
            }
            slashes = if c == 92 { slashes + 1 } else { 0 };
            if size > LIMIT {
                return false;
            }
        }
        if quoted {
            size += slashes;
        }
    }
    size <= LIMIT
}

// Never put player names, session data or access tokens on disk. Stop before
// mainClass, or earlier on an unknown JVM option that takes its own operand.
fn jvm_end(args: &[String]) -> usize {
    let mut i = 0;
    while let Some(arg) = args.get(i) {
        match arg.as_str() {
            "-cp"
            | "-classpath"
            | "--class-path"
            | "-p"
            | "--module-path"
            | "--upgrade-module-path"
            | "--add-exports"
            | "--add-opens"
            | "--add-reads"
            | "--add-modules"
            | "--limit-modules"
            | "--patch-module"
            | "--enable-native-access"
                if i + 1 < args.len() =>
            {
                i += 2
            }
            "-jar" | "-m" | "--module" | "--accessToken" | "--username" | "--uuid"
            | "--session" => break,
            opt if opt.starts_with('-') => i += 1,
            _ => break,
        }
    }
    i
}

fn quoted_prefix(args: &[String]) -> String {
    let mut body = String::new();
    for arg in args {
        body.push('"');
        for c in arg.chars() {
            match c {
                '\\' | '"' => {
                    body.push('\\');
                    body.push(c)
                }
                '\n' => body.push_str("\\n"),
                '\r' => body.push_str("\\r"),
                '\t' => body.push_str("\\t"),
                _ => body.push(c),
            }
        }
        body.push_str("\"\n");
    }
    body
}

fn prepare(
    cmd: &mut Command,
    java: &Path,
    args: &[String],
    dir: &Path,
    major: u64,
    id: &str,
) -> Result<Option<PathBuf>> {
    if args.iter().any(|s| s.contains('\0') || s.starts_with('@')) {
        return Err("В аргументах запуска найден недопустимый параметр.".into());
    }
    if fits(java, args) {
        cmd.args(args);
        return Ok(None);
    }
    if major < 9 {
        return Err(format!(
            "{TOO_LONG} Java 8 не поддерживает файлы аргументов."
        ));
    }
    let split = jvm_end(args);
    let rel = format!("logs/blockharbor-{id}.args");
    let mut short = vec![format!("@{rel}")];
    short.extend_from_slice(&args[split..]);
    if split == 0 || !fits(java, &short) {
        return Err(TOO_LONG.into());
    }
    let body = quoted_prefix(&args[..split]);
    #[cfg(windows)]
    let bytes = windows::launcher_bytes(&body)?;
    #[cfg(not(windows))]
    let bytes = body.into_bytes();

    // A relative ASCII filename works even for a Cyrillic Windows user folder.
    let path = dir.join(rel);
    let mut file = create_fresh(&path)?;
    if let Err(e) = file.write_all(&bytes).and_then(|_| file.flush()) {
        drop(file);
        remove_args(&path);
        return Err(disk(e));
    }
    cmd.args(short);
    Ok(Some(path))
}

fn clean_environment(cmd: &mut Command) {
    for key in [
        "CLASSPATH",
        "JAVA_HOME",
        "JRE_HOME",
        "JDK_HOME",
        "JAVA_OPTS",
        "JAVA_OPTIONS",
        "_JAVA_OPTIONS",
        "_JAVA_LAUNCHER_DEBUG",
        "JAVA_TOOL_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "JDK_JAVAC_OPTIONS",
        "JAVA_COMPILER",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
    ] {
        cmd.env_remove(key);
    }
}

/// Launch only an executable already verified by the runtime installer.
/// No kill-on-drop: a game should keep its log handles and finish independently.
pub fn spawn(java: &Path, args: &[String], game_dir: &Path, major: u64) -> Result<Running> {
    spawn_game(java, args, game_dir, major)
}

pub(crate) fn spawn_game(
    java: &Path,
    args: &[String],
    game_dir: &Path,
    major: u64,
) -> Result<Running> {
    validate_path(java)?;
    validate_path(game_dir)?;
    if !java.is_file() || !game_dir.is_dir() {
        return Err("Не найдена Java или папка сборки. Проверь файлы.".into());
    }
    #[cfg(windows)]
    if !windows::is_javaw(java) {
        return Err("Для игры требуется javaw.exe.".into());
    }

    let logs = game_dir.join("logs");
    ensure_real(&logs)?;
    if !logs.is_dir() {
        fs::create_dir(&logs).map_err(disk)?;
    }
    ensure_real(&logs)?;
    let id = Uuid::new_v4().simple().to_string();
    let log = format!("blockharbor-{id}.log");
    // Never truncate an existing path, even if an old log is a hard link.
    let output = create_fresh(&logs.join(&log))?;
    let mut cmd = Command::new(java);
    cmd.current_dir(game_dir).stdin(Stdio::null());
    let error = output.try_clone().map_err(disk)?;
    cmd.stdout(output).stderr(error);
    clean_environment(&mut cmd);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        use windows_sys::Win32::System::Threading::{CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW};
        cmd.creation_flags(CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP);
    }
    let arg_file = prepare(&mut cmd, java, args, game_dir, major, &id)?;
    let child = cmd.spawn().map_err(|e| {
        if let Some(ref path) = arg_file {
            remove_args(path)
        }
        format!("Не удалось запустить Java. {}", disk(e))
    })?;
    let pid = child.id();
    #[cfg(windows)]
    let (process, started) = {
        let process = Process::from(child);
        let started = windows::creation(&process)?;
        (process, started)
    };
    #[cfg(not(windows))]
    let (process, started) = (
        child,
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_micros() as u64,
    );
    Ok(Running {
        process,
        pid,
        started,
        log,
        arg_file,
    })
}

#[cfg(test)]
mod tests;
