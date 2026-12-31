//! A host can use a dedicated Minecraft server they name explicitly, or a
//! LAN world opened by this instance's live JVM. A log entry is never proof
//! that the port still belongs to that world. There is no range discovery.
mod status;
#[cfg(test)]
mod tests;

use crate::{ensure_real, profiles::one_link, Result};
use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

const CLOSED: &str = "WORLD_NOT_OPEN";
const TAIL: u64 = 512 * 1024;

pub(super) struct Window {
    pub(super) pid: u32,
    pub(super) root: std::path::PathBuf,
    pub(super) log: String,
}

impl super::Manager {
    pub(super) fn lan_candidate(&self, id: &str) -> Option<(u32, u16)> {
        let windows = self.lan_windows(id);
        if windows.is_empty() {
            return None;
        }
        #[cfg(windows)]
        let listeners =
            bh_tunnel::lan_listeners(&windows.iter().map(|w| w.pid).collect::<Vec<_>>());
        #[cfg(not(windows))]
        let listeners: Option<Vec<(u32, u16)>> = None;
        choose(&windows, listeners.as_deref())
    }

    pub(super) fn detect_lan(&self, id: &str) -> Result<(u32, u16)> {
        let candidate = self
            .lan_candidate(id)
            .filter(|&(pid, _)| self.owns_lan_process(id, pid));
        verify(candidate)
    }
}

// Wildcard listeners cover old Minecraft versions that only print the port
// in localized chat, log rotation and non-standard modpack logging. Never
// choose a random listener when a mod or second world introduces ambiguity.
// If Windows cannot provide a table, only a strict local log hint is eligible.
fn choose(windows: &[Window], listeners: Option<&[(u32, u16)]>) -> Option<(u32, u16)> {
    // The normal case (one open world) needs no disk I/O at all. If a
    // mod adds another listener the matching log is a tie-breaker only.
    if let Some(ports) = listeners {
        let mut active = ports.iter().copied().filter(|&(pid, port)| {
            pid != 0 && port >= 1024 && windows.iter().any(|w| w.pid == pid)
        });
        let first = active.next()?;
        if active.next().is_none() {
            return Some(first);
        }
    }
    let mut candidates = windows.iter().filter_map(|w| {
        if w.pid == 0 || listeners.is_some_and(|ports| !ports.iter().any(|&(pid, _)| pid == w.pid))
        {
            return None;
        }
        let active = |port: &u16| listeners.is_none_or(|ports| ports.contains(&(w.pid, *port)));
        let logged = from_log(&w.root)
            .filter(active)
            .or_else(|| log_port(&w.root.join("logs").join(&w.log)).filter(active))?;
        Some((w.pid, logged))
    });
    let candidate = candidates.next()?;
    candidates.next().is_none().then_some(candidate)
}

fn verify(candidate: Option<(u32, u16)>) -> Result<(u32, u16)> {
    candidate
        .filter(|&(pid, port)| check_owned(port, pid))
        .ok_or_else(|| CLOSED.into())
}

pub(super) fn manual_host(port: u16) -> Result<Option<u32>> {
    if port < 1024 {
        return Err(CLOSED.into());
    }
    status::resolve(port, None).ok_or_else(|| CLOSED.into())
}

pub(super) fn check(port: u16) -> bool {
    port >= 1024 && status::ping(port, None)
}

pub(super) fn check_owned(port: u16, pid: u32) -> bool {
    pid != 0 && port >= 1024 && status::ping(port, Some(pid))
}

pub(super) fn from_log(root: &Path) -> Option<u16> {
    log_port(&root.join("logs/latest.log"))
}

fn log_port(path: &Path) -> Option<u16> {
    ensure_real(path).ok()?;
    let metadata = fs::symlink_metadata(path).ok()?;
    if !metadata.is_file() || !one_link(path, &metadata) {
        return None;
    }
    let mut file = File::open(path).ok()?;
    let start = file.metadata().ok()?.len().saturating_sub(TAIL);
    file.seek(SeekFrom::Start(start)).ok()?;
    let mut bytes = vec![];
    file.take(TAIL).read_to_end(&mut bytes).ok()?;
    let tail = String::from_utf8_lossy(&bytes);
    // Never interpret a fragment of a long line as a new log record.
    let text = if start > 0 {
        tail.split_once('\n')?.1
    } else {
        &tail
    };
    latest(text)
}

fn message(line: &str) -> Option<&str> {
    // Match the complete prefix, not a quoted message, a mod's arbitrary
    // output or a user-controlled chat line. Forge may add a logger category.
    let (time, rest) = line
        .trim_start_matches('\u{feff}')
        .strip_prefix('[')?
        .split_once("] ")?;
    if time.is_empty()
        || time.len() > 48
        || !time.as_bytes()[0].is_ascii_digit()
        || !time.contains(':')
    {
        return None;
    }
    let (thread, rest) = rest.strip_prefix('[')?.split_once("/INFO]")?;
    if !matches!(
        thread,
        "Render thread" | "Server thread" | "Client thread" | "main"
    ) {
        return None;
    }
    let rest = if let Some(logger) = rest.strip_prefix(" [") {
        let (source, body) = logger.split_once(']')?;
        if source.is_empty()
            || !source
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"./_-$".contains(&c))
        {
            return None;
        }
        body
    } else {
        rest
    };
    rest.strip_prefix(": ").map(str::trim_end)
}

fn latest(text: &str) -> Option<u16> {
    for msg in text.lines().rev().filter_map(message) {
        if msg == "Stopping server"
            || msg.starts_with("Stopping singleplayer server")
            || msg.starts_with("Starting integrated minecraft server")
            || msg.starts_with("Stopped serving on ")
        {
            return None;
        }
        let Some(raw) = msg
            .strip_prefix("Started serving on ")
            .or_else(|| msg.strip_prefix("Local game hosted on port "))
        else {
            continue;
        };
        let raw = raw
            .strip_prefix('[')
            .and_then(|s| s.strip_suffix(']'))
            .unwrap_or(raw);
        if raw.len() > 5 || !raw.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        return raw.parse::<u16>().ok().filter(|n| *n >= 1024);
    }
    None
}
