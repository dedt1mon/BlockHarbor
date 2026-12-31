//! Sync has its own recursive view: disabled files and recoverable trash are
//! reusable inputs. Only real files below this instance enter the inventory.
mod build;
mod cache;
#[cfg(test)]
mod tests;

use crate::{
    disk, ensure_real, linked,
    mods::{
        jar, journal,
        scan::{check, regular, CHANGED, MAX_BYTES},
        Work,
    },
    profiles::Profile,
    safe_part, Result,
};
use bh_sync::{Local, Manifest, Role, Side, State};
use cache::Index;
use serde::{Deserialize, Serialize};
use sha1::Sha1;
use sha2::{Digest, Sha512};
use std::collections::{BTreeSet, HashSet};
use std::fs::{self, File};
use std::io::Read;
use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::time::UNIX_EPOCH;

pub(super) use build::{build, local_sources};

const LARGE: &str =
    "Слишком много файлов или вложенных папок в mods. Раздели сборку и повтори проверку.";
const BAD_NAME: &str = "Проверь имена файлов и папок в mods. Убери ссылки и повторяющиеся имена.";
const MAX_LOCAL: usize = 4096;

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Record {
    pub local: Local,
    pub path: PathBuf,
    pub sha1: String,
    pub suitable: bool,
}

#[derive(Serialize, Deserialize)]
struct Summary {
    suitable: bool,
    ids: Vec<String>,
    embedded: Vec<String>,
    side: Side,
    version: String,
    sha512: String,
    sha1: String,
}

#[derive(PartialEq, Eq)]
struct Candidate {
    display: String,
    path: PathBuf,
    key: String,
    stamp: Option<String>,
    size: u64,
    state: State,
    expected: Option<String>,
}

impl Candidate {
    fn read(
        work: &Work,
        path: PathBuf,
        display: String,
        state: State,
        expected: Option<String>,
    ) -> Result<Self> {
        let st = regular(&path)?;
        if st.len() > MAX_BYTES {
            return Err(format!(
                "Мод «{display}» больше 256 МиБ. Проверь файл вручную."
            ));
        }
        let stamp = crate::file_identity(&path, &st).map(|id| {
            let time = st
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|t| t.as_nanos())
                .unwrap_or_default();
            format!(
                "2:{}:{}:{}:{time}:{id}",
                work.p.loader,
                work.p.version,
                st.len()
            )
        });
        let key = path
            .strip_prefix(&work.root)
            .map_err(|_| BAD_NAME)?
            .to_str()
            .ok_or(BAD_NAME)?
            .to_owned();
        Ok(Self {
            display,
            path,
            key,
            stamp,
            size: st.len(),
            state,
            expected,
        })
    }
}

fn inventory(work: &Work) -> Result<Vec<Candidate>> {
    let dir = work.root.join("mods");
    ensure_real(&dir)?;
    if !dir.try_exists().map_err(disk)? {
        return Ok(vec![]);
    }
    let mut pending = vec![(dir, String::from("mods/"), 0usize)];
    let mut names = HashSet::new();
    let mut found = Vec::new();
    let mut seen = 0usize;
    while let Some((folder, prefix, depth)) = pending.pop() {
        check(&work.stop)?;
        ensure_real(&folder)?;
        for entry in fs::read_dir(folder).map_err(disk)? {
            check(&work.stop)?;
            seen += 1;
            if seen > 32_768 {
                return Err(LARGE.into());
            }
            let entry = entry.map_err(disk)?;
            let info = fs::symlink_metadata(entry.path()).map_err(disk)?;
            if linked(&info) {
                return Err(BAD_NAME.into());
            }
            let name = entry.file_name().into_string().map_err(|_| BAD_NAME)?;
            let display = format!("{prefix}{name}");
            if depth == 0 && crate::manager::render::managed(&entry.path()) {
                continue;
            }
            if info.is_dir() {
                if depth >= 64 || display.len() > 1024 {
                    return Err(LARGE.into());
                }
                if !safe_part(&name) {
                    return Err(BAD_NAME.into());
                }
                pending.push((entry.path(), format!("{display}/"), depth + 1));
                continue;
            }
            let lower = display.to_ascii_lowercase();
            let base = lower.strip_suffix(".disabled").unwrap_or(&lower);
            if !base.ends_with(".jar") && !base.ends_with(".zip") {
                continue;
            }
            if !bh_sync::valid_path(&display[..base.len()])
                || !safe_part(&name)
                || display.len() > 1029
                || !names.insert(display.to_lowercase())
            {
                return Err(BAD_NAME.into());
            }
            if found.len() >= MAX_LOCAL {
                return Err(LARGE.into());
            }
            let state = if base.len() == lower.len() {
                State::Active
            } else {
                State::Disabled
            };
            found.push(Candidate::read(work, entry.path(), display, state, None)?);
        }
    }
    found.sort_unstable_by(|a, b| a.display.cmp(&b.display));
    Ok(found)
}

fn inspect(item: &Candidate, profile: &Profile, stop: &AtomicBool) -> Result<Summary> {
    check(stop)?;
    if regular(&item.path)?.len() != item.size {
        return Err(CHANGED.into());
    }
    let mut src = File::open(&item.path).map_err(disk)?.take(item.size + 1);
    let mut sha512 = Sha512::new();
    let mut sha1 = Sha1::new();
    let mut buf = vec![0; 128 * 1024];
    loop {
        check(stop)?;
        let n = src.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        sha512.update(&buf[..n]);
        sha1.update(&buf[..n]);
    }
    if src.limit() != 1 {
        return Err(CHANGED.into());
    }
    // A broken mod remains visible to the guest as unknown. Do not invent a
    // modId from its filename. Host export demands a real primary descriptor.
    let metadata =
        jar::inspect_for(&item.path, &profile.loader, &profile.version).unwrap_or_default();
    let suitable = metadata
        .iter()
        .find(|m| !m.embedded)
        .is_some_and(|m| crate::mods::diagnose::suitable(m, profile));
    let mut ids = Vec::new();
    let mut embedded = BTreeSet::new();
    let mut version = String::new();
    let mut side = Side::Unknown;
    for m in metadata {
        if m.embedded {
            embedded.insert(m.id);
            continue;
        }
        let declared = match m.side.as_str() {
            "client" => Side::Client,
            "server" => Side::Server,
            "both" => Side::Both,
            _ => Side::Unknown,
        };
        if ids.is_empty() {
            version = m.version;
            side = declared;
        } else if side != declared {
            side = Side::Unknown;
        }
        ids.push(m.id);
    }
    if version.is_empty() {
        version = "?".into();
    }
    Ok(Summary {
        suitable,
        ids,
        embedded: embedded.into_iter().collect(),
        side,
        version,
        sha512: hex::encode(sha512.finalize()),
        sha1: hex::encode(sha1.finalize()),
    })
}

fn resolve(
    work: &Work,
    db: &mut Index,
    files: Vec<Candidate>,
    fresh: bool,
    trash: bool,
) -> Result<Vec<Record>> {
    check(&work.stop)?;
    let mut entries = vec![];
    let mut missing = vec![];
    for (i, item) in files.iter().enumerate() {
        let cached = if fresh {
            None
        } else {
            db.lookup(&work.p.id, item)?
        };
        if let Some(summary) = cached {
            entries.push((i, summary));
        } else {
            missing.push(i);
        }
    }
    if !missing.is_empty() {
        (work.stage)(
            "Читаем файлы для синхронизации",
            entries.len() as u64,
            files.len() as u64,
        );
        let workers = std::thread::available_parallelism()
            .map_or(2, usize::from)
            .min(4)
            .min(missing.len());
        let (p, stop, all) = (work.p, work.stop.as_ref(), files.as_slice());
        let rows = std::thread::scope(|scope| {
            let mut tasks = Vec::new();
            for i in 0..workers {
                let jobs = missing.iter().copied().skip(i).step_by(workers);
                tasks.push(scope.spawn(move || {
                    jobs.map(|index| Ok((index, inspect(&all[index], p, stop)?)))
                        .collect::<Result<Vec<_>>>()
                }));
            }
            let mut rows = Vec::new();
            for task in tasks {
                rows.extend(task.join().map_err(|_| "Не удалось прочитать моды.")??);
            }
            Ok::<_, String>(rows)
        })?;
        check(&work.stop)?;
        if !trash && inventory(work)? != files {
            return Err(CHANGED.into());
        }
        db.store(&work.p.id, &rows, &files)?;
        entries.extend(rows);
        entries.sort_unstable_by_key(|(i, _)| *i);
        (work.stage)(
            "Читаем файлы для синхронизации",
            files.len() as u64,
            files.len() as u64,
        );
    }
    let mut results = Vec::with_capacity(entries.len());
    let catalog = std::cell::OnceCell::new();
    let mut learned = Vec::new();
    for (index, s) in entries {
        let item = &files[index];
        if item
            .expected
            .as_ref()
            .is_some_and(|sha| !sha.eq_ignore_ascii_case(&s.sha512))
        {
            continue;
        }
        let mut s = s;
        let mut side = s.side;
        if let Some(info) = crate::mods::starter::optifine_meta(&s.sha512) {
            if s.ids.is_empty() {
                s.ids.push(info.id);
                s.version = info.version;
                s.suitable = true;
            }
            side = Side::Client;
        } else if matches!(side, Side::Unknown | Side::Both) && !s.ids.is_empty() {
            // An optimizer may run on a server without a matching client.
            // Recognition uses an exact digest, never a JAR name or an alias.
            let stored = db.side(&s.sha512)?;
            if stored != Side::Unknown {
                side = stored;
            } else if let Some(version) = db.origin(&s.sha512, item.size) {
                let id = version.project_id;
                let hint = if crate::mods::starter::is_optimizer(&id) {
                    Some(Side::Client)
                } else {
                    catalog
                        .get_or_init(|| crate::mods::api::LocalSides::open(work.data))
                        .as_ref()
                        .and_then(|sides| sides.side(&id))
                };
                if let Some(known @ (Side::Client | Side::Server | Side::Both)) = hint {
                    side = known;
                    learned.push((s.sha512.clone(), known));
                }
            }
        }
        results.push(Record {
            local: Local {
                path: item.display.clone(),
                ids: s.ids,
                embedded: s.embedded,
                version: s.version,
                side,
                size: item.size,
                sha512: s.sha512,
                state: item.state,
            },
            path: item.path.clone(),
            sha1: s.sha1,
            suitable: s.suitable,
        });
    }
    if !learned.is_empty() {
        let rows = learned
            .iter()
            .map(|(hash, side)| (hash.as_str(), *side))
            .collect::<Vec<_>>();
        db.remember_sides(&rows)?;
    }
    Ok(results)
}

fn collect(
    work: &Work,
    fresh: bool,
    trash: bool,
    manifest: Option<&Manifest>,
) -> Result<Vec<Record>> {
    check(&work.stop)?;
    let mut db = Index::open(work.data)?;
    let mut records = resolve(work, &mut db, inventory(work)?, fresh, false)?;
    if !trash {
        return Ok(records);
    }
    // Index hints avoid re-reading the entire ten-operation history. A matching
    // candidate still has to pass its own digest and descriptor checks.
    let needed = manifest.map(|m| {
        let mut wanted = m
            .files
            .iter()
            .filter(|f| f.role == Role::Required && f.side != Side::Server)
            .map(|f| f.hashes.sha512.to_ascii_lowercase())
            .collect::<HashSet<_>>();
        for r in &records {
            wanted.remove(&r.local.sha512);
        }
        wanted
    });
    if needed.as_ref().is_some_and(HashSet::is_empty) {
        return Ok(records);
    }
    let mut candidates = Vec::new();
    for (name, path, sha) in journal::sync_trash(&work.root)? {
        check(&work.stop)?;
        if needed
            .as_ref()
            .is_some_and(|hashes| !hashes.contains(&sha.to_ascii_lowercase()))
        {
            continue;
        }
        if candidates.len() >= MAX_LOCAL {
            break;
        }
        if !safe_part(&name) {
            return Err(BAD_NAME.into());
        }
        candidates.push(Candidate::read(
            work,
            path,
            format!("trash/{name}"),
            State::Trash,
            Some(sha),
        )?);
    }
    let mut seen = HashSet::new();
    for r in resolve(work, &mut db, candidates, fresh, true)? {
        if seen.insert(r.local.sha512.clone()) {
            records.push(r);
        }
    }
    Ok(records)
}

pub(super) fn scan(work: &Work, trash: bool, fresh: bool) -> Result<Vec<Record>> {
    collect(work, fresh, trash, None)
}

pub(super) fn guest(work: &Work, manifest: &Manifest, fresh: bool) -> Result<Vec<Record>> {
    collect(work, fresh, true, Some(manifest))
}
