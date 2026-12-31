//! Collect a bounded window of evidence for a *single* Minecraft process.
//! The caller owns the instance path. The WebView never selects a path, sees
//! file contents or receives a physical filename from this module.
mod reader;
#[cfg(test)]
mod tests;

use super::{Evidence, Run, Source};
use crate::{ensure_real, safe_part, Result};
use reader::{candidates, Candidate};
use sha2::{Digest, Sha256};
use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

fn launcher(name: &str) -> bool {
    name.starts_with("blockharbor-")
        && name.ends_with(".log")
        && name.len() > "blockharbor-.log".len()
        && safe_part(name)
}

fn jvm_pid(name: &str) -> Option<u32> {
    let id = name.strip_prefix("hs_err_pid")?.strip_suffix(".log")?;
    if id.is_empty() || id.len() > 10 || !id.bytes().all(|c| c.is_ascii_digit()) {
        return None;
    }
    id.parse().ok().filter(|n| *n != 0)
}

fn stamp(time: SystemTime) -> u64 {
    time.duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
        .try_into()
        .unwrap_or_default()
}

pub(crate) fn key(log: &str) -> String {
    hex::encode(Sha256::digest(log.as_bytes()))
}

// See process::spawn_game. The stored value belongs to the OS, not the
// launcher clock. This also handles a manually removed output log, or a
// filesystem whose metadata lacks a creation time.
fn process_start(started: u64) -> Option<SystemTime> {
    #[cfg(windows)]
    let duration = {
        let ticks = started.checked_sub(116_444_736_000_000_000)?;
        Duration::new(ticks / 10_000_000, (ticks % 10_000_000) as u32 * 100)
    };
    #[cfg(not(windows))]
    let duration = Duration::from_micros(started);
    let at = UNIX_EPOCH.checked_add(duration)?;
    (duration.as_secs() >= 946_684_800
        && at <= SystemTime::now().checked_add(Duration::from_secs(30))?)
    .then_some(at)
}

fn valid_jvm(text: &str, pid: u32) -> bool {
    let mut header = false;
    for line in text.lines().take(12) {
        let line = line.trim_start_matches(['\u{feff}', '#', ' ']);
        header |= line
            .starts_with("A fatal error has been detected by the Java Runtime Environment")
            || line.starts_with("There is insufficient memory for the Java Runtime Environment")
            || line.starts_with("Native memory allocation (");
        if let Some((_, r)) = line.split_once("pid=") {
            let digits = r
                .trim_start()
                .split(|c: char| !c.is_ascii_digit())
                .next()
                .unwrap_or_default();
            if digits.parse::<u32>() != Ok(pid) {
                return false;
            }
        }
    }
    header
}

fn evidence(source: Source, candidate: &Candidate) -> Option<Evidence> {
    let text = candidate.read()?;
    if text.trim().is_empty() {
        return None;
    }
    if source == Source::Launcher
        && text
            .trim_start_matches('\u{feff}')
            .starts_with("Вход Microsoft.")
    {
        return None;
    }
    if source == Source::Jvm {
        let pid = candidate
            .path
            .file_name()
            .and_then(|n| n.to_str())
            .and_then(jvm_pid);
        if !pid.is_some_and(|id| valid_jvm(&text, id)) {
            return None;
        }
    }
    Some(Evidence { source, text })
}

fn reports(
    root: &Path,
    pid: Option<u32>,
    since: SystemTime,
    until: Option<SystemTime>,
) -> Vec<(Source, Candidate)> {
    // The upper bound matters if recovery is requested for a previously
    // recorded session and another launch has already rotated latest.log.
    let fresh =
        |file: &Candidate| file.modified >= since && until.is_none_or(|t| file.modified < t);
    let mut picked = vec![];
    if let Some(latest) = Candidate::file(root.join("logs/latest.log")).filter(fresh) {
        picked.push((Source::Latest, latest));
    }
    let report = candidates(&root.join("crash-reports"), |name| {
        name.starts_with("crash-") && name.ends_with(".txt")
    })
    .filter(fresh)
    .max_by_key(|r| r.modified);
    if let Some(report) = report {
        picked.push((Source::Report, report));
    }
    // With a known PID there is no need to scan a whole instance.
    let jvm = if let Some(id) = pid {
        Candidate::file(root.join(format!("hs_err_pid{id}.log"))).filter(fresh)
    } else {
        candidates(root, |name| jvm_pid(name).is_some())
            .filter(fresh)
            .max_by_key(|r| r.modified)
    };
    if let Some(file) = jvm {
        picked.push((Source::Jvm, file))
    }
    picked
}

fn collect(
    root: &Path,
    log: &str,
    marker: Option<&Candidate>,
    pid: Option<u32>,
    start: Option<SystemTime>,
    until: Option<SystemTime>,
) -> Run {
    let mut logs = Vec::new();
    if let Some(file) = marker {
        logs.extend(evidence(Source::Launcher, file));
    }
    if let Some(at) = start {
        for (source, file) in reports(root, pid, at, until) {
            logs.extend(evidence(source, &file));
        }
    }
    Run {
        key: key(log),
        created: stamp(start.unwrap_or_else(SystemTime::now)),
        logs,
    }
}

/// On exit, only the marker explicitly stored with the process can provide
/// stdout. A missing marker does not redirect to another process's file.
pub(crate) fn session(root: &Path, log: &str, pid: u32, started: u64) -> Run {
    let start = process_start(started);
    if !launcher(log) || pid == 0 || ensure_real(root).is_err() {
        return Run {
            key: key(log),
            created: stamp(start.unwrap_or_else(SystemTime::now)),
            logs: vec![],
        };
    }
    let dir = root.join("logs");
    let marker = Candidate::file(dir.join(log));
    let since = start.or_else(|| marker.as_ref().map(|m| m.created));
    let until = since.and_then(|at| {
        candidates(&dir, |name| launcher(name) && name != log)
            .filter(|m| m.created > at)
            .map(|m| m.created)
            .min()
    });
    collect(root, log, marker.as_ref(), Some(pid), since, until)
}

/// Manual scan. Old Development profiles already have per-launch output
/// names but may lack a persisted exit code. Select the newest creation,
/// not whichever old transcript was last edited by another program.
pub(crate) fn latest(root: &Path) -> Result<Option<Run>> {
    ensure_real(root)?;
    if let Some(file) =
        candidates(&root.join("logs"), launcher).max_by_key(|m| (m.created, m.modified))
    {
        let name = file
            .path
            .file_name()
            .and_then(|n| n.to_str())
            .ok_or("Некорректное имя журнала.")?;
        let run = collect(root, name, Some(&file), None, Some(file.created), None);
        return Ok((!run.logs.is_empty()).then_some(run));
    }
    // Without a marker, prefer the last evidence and avoid attaching past
    // crashes to a later clean log. No exit code can be inferred here.
    // Validate before choosing the newest source: an empty or malformed
    // hs_err file must not hide a real crash report from the last run.
    let candidates = reports(root, None, UNIX_EPOCH, None);
    let start = candidates
        .iter()
        .find(|(source, _)| *source == Source::Latest)
        .map_or(UNIX_EPOCH, |(_, file)| file.created);
    let picked: Vec<_> = candidates
        .into_iter()
        .filter(|(_, file)| file.modified >= start)
        .filter_map(|(source, file)| Some((evidence(source, &file)?, file)))
        .collect();
    let Some((_, newest)) = picked.iter().max_by_key(|(_, file)| file.modified) else {
        return Ok(None);
    };
    let start = if start == UNIX_EPOCH {
        newest.modified
    } else {
        start
    };
    let name = newest
        .path
        .file_name()
        .unwrap_or_default()
        .to_string_lossy();
    let at = newest.modified;
    let created = stamp(at);
    let fingerprint = key(&format!("standalone:{name}:{created}"));
    let logs = picked
        .into_iter()
        .filter(|(_, file)| {
            file.modified >= start
                && at
                    .duration_since(file.modified)
                    .is_ok_and(|d| d <= Duration::from_secs(120))
        })
        .map(|(record, _)| record)
        .collect();
    Ok(Some(Run {
        key: fingerprint,
        created,
        logs,
    }))
}
