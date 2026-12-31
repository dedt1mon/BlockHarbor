//! Build one all-or-nothing transaction from an already approved native preview.
//! Downloaded files are not visible to the loader until every source passes.
//! A second comparison runs while the journal can still undo the entire batch.
use super::{compare, io, scan, Preview, Record, CHANGED, INVALID};
use crate::{
    disk, ensure_real,
    mods::{
        diagnose, jar,
        journal::{self, Action},
        scan::{check, regular},
        Work,
    },
    Result,
};
use bh_sync::{Item, ModFile, Plan, State};
use std::collections::{HashMap, HashSet};
use std::path::Path;

fn name(record: &Record) -> Result<String> {
    record
        .local
        .path
        .strip_prefix("mods/")
        .map(str::to_owned)
        .ok_or_else(|| INVALID.into())
}

fn artifact(work: &Work<'_>, path: &Path, file: &ModFile) -> Result<()> {
    check(&work.stop)?;
    let bad = || {
        format!(
            "Файл «{}» не соответствует списку хоста. Проверь размер, ID, загрузчик и версию мода.",
            file.path
        )
    };
    if regular(path)?.len() != file.size {
        return Err(bad());
    }
    let metadata = jar::inspect_for(path, &work.p.loader, &work.p.version).map_err(|_| bad())?;
    if !metadata.iter().find(|m| !m.embedded).is_some_and(|m| {
        let version = if m.version.is_empty() {
            "?"
        } else {
            m.version.as_str()
        };
        m.id == file.mod_id
            && version == file.version
            && m.side != "server"
            && diagnose::suitable(m, work.p)
    }) {
        return Err(bad());
    }
    Ok(())
}

// Host subfolders can contain distinct files with the same basename. Keep
// retained client mods in place and show the final relative names in the UI.
pub(super) fn destinations(preview: &Preview) -> HashMap<String, String> {
    let mut output = HashMap::new();
    let Some(plan) = &preview.plan else {
        return output;
    };
    let replaced: HashMap<_, _> = plan
        .items
        .iter()
        .filter(|i| i.action == "quarantine")
        .filter_map(|i| preview.records.get(i.local?))
        .map(|r| (r.local.path.to_lowercase(), &r.local.path))
        .collect();
    let mut used: HashSet<_> = preview
        .records
        .iter()
        .filter(|r| r.local.state == State::Active)
        .map(|r| r.local.path.to_lowercase())
        .filter(|p| !replaced.contains_key(p))
        .collect();
    for item in &plan.items {
        if !matches!(item.action.as_str(), "enable" | "restore" | "download") {
            continue;
        }
        let Some(file) = item.target.and_then(|i| preview.manifest.files.get(i)) else {
            continue;
        };
        let candidate = if item.action == "enable" {
            let Some(r) = item.local.and_then(|i| preview.records.get(i)) else {
                continue;
            };
            let path = &r.local.path;
            if !path.to_ascii_lowercase().ends_with(".disabled") {
                continue;
            }
            path[..path.len() - ".disabled".len()].to_string()
        } else {
            format!("mods/{}", file.path.rsplit('/').next().unwrap_or_default())
        };
        let suffix = if candidate.to_ascii_lowercase().ends_with(".jar") {
            "jar"
        } else {
            "zip"
        };
        // Reuse a vacated name with identical casing when Windows would see
        // both spellings as the same path.
        let mut dest = replaced
            .get(&candidate.to_lowercase())
            .copied()
            .cloned()
            .unwrap_or(candidate);
        let mut serial = 0;
        while !used.insert(dest.to_lowercase()) {
            serial += 1;
            let name = format!("mods/bh-{}-{serial}.{suffix}", &file.hashes.sha512[..16]);
            dest = replaced.get(&name).copied().cloned().unwrap_or(name);
        }
        output.insert(file.path.clone(), dest);
    }
    output
}

pub(super) fn execute(work: &Work<'_>, preview: &Preview) -> Result<(Vec<Record>, Plan)> {
    let plan = preview.plan.as_ref().ok_or(INVALID)?;
    (work.stage)("Перепроверяем файлы перед исправлением", 0, 0);
    preview.refreshed(work)?;
    let local = |item: &Item| {
        item.local
            .and_then(|i| preview.records.get(i))
            .ok_or(INVALID)
    };
    let target = |item: &Item| {
        item.target
            .and_then(|i| preview.manifest.files.get(i))
            .ok_or(INVALID)
    };
    let base = work.root.join(".bh");
    ensure_real(&base)?;
    std::fs::create_dir_all(&base).map_err(disk)?;
    let dir = tempfile::Builder::new()
        .prefix("mod-preview-")
        .rand_bytes(24)
        .tempdir_in(&base)
        .map_err(disk)?;
    let mut actions = vec![];
    let mut expected = HashMap::new();
    let names = destinations(preview);
    let mut jobs = vec![];
    // Remove before adding: a replacement can reuse the same filename.
    for item in &plan.items {
        if item.action == "quarantine" {
            let record = local(item)?;
            let name = name(record)?;
            if record.local.state != State::Active
                || expected
                    .insert(name.clone(), record.local.sha512.clone())
                    .is_some()
            {
                return Err(INVALID.into());
            }
            actions.push(Action::Remove { name });
        }
    }
    let mut staging_bytes = 0_u64;
    for item in &plan.items {
        check(&work.stop)?;
        match item.action.as_str() {
            "none" | "quarantine" => continue,
            "enable" | "restore" | "download" => {}
            _ => return Err(INVALID.into()),
        }
        let file = target(item)?;
        let dest = names
            .get(&file.path)
            .and_then(|path| path.strip_prefix("mods/"))
            .ok_or(INVALID)?
            .to_owned();
        if item.action == "download" {
            let src = dir
                .path()
                .join(format!("{}.part", uuid::Uuid::new_v4().simple()));
            jobs.push((file, src.clone()));
            actions.push(Action::Add {
                src,
                name: dest,
                sha512: file.hashes.sha512.clone(),
            });
            staging_bytes = staging_bytes.saturating_add(file.size);
        } else {
            let record = local(item)?;
            if file.hashes.sha512 != record.local.sha512
                || file.size != record.local.size
                || (!file.hashes.sha1.is_empty() && file.hashes.sha1 != record.sha1)
            {
                return Err(CHANGED.into());
            }
            artifact(work, &record.path, file)?;
            match (record.local.state, item.action.as_str()) {
                (State::Disabled, "enable") => {
                    let from = name(record)?;
                    expected.insert(from.clone(), record.local.sha512.clone());
                    actions.push(Action::Rename { from, to: dest });
                }
                (State::Trash, "restore") => {
                    // The journal copies the old slot before installing it.
                    // Its original history entry remains independently usable.
                    staging_bytes = staging_bytes.saturating_add(file.size);
                    actions.push(Action::Add {
                        src: record.path.clone(),
                        name: dest,
                        sha512: file.hashes.sha512.clone(),
                    });
                }
                _ => return Err(INVALID.into()),
            }
        }
    }
    if actions.is_empty() || actions.len() > 4096 {
        return Err(
            "Слишком много изменений за один раз. Раздели сборку и повтори проверку.".into(),
        );
    }
    crate::space::mod_updates(
        &work.root,
        staging_bytes.saturating_add(plan.download_bytes),
    )?;
    if !jobs.is_empty() {
        io::downloads(work, &jobs)?;
        for (file, path) in &jobs {
            artifact(work, path, file)?;
        }
        // Download latency means other processes had time to edit the pack.
        preview.refreshed(work)?;
    }
    check(&work.stop)?;
    crate::space::mod_updates(&work.root, staging_bytes)?;
    (work.stage)("Применяем исправление и проверяем результат", 0, 0);
    let mut verified = None;
    journal::apply_sync_checked(&work.root, actions, &expected, || {
        check(&work.stop)?;
        let records = scan::scan(work, false, true)?;
        let result = compare(work, &preview.manifest, &records)?;
        if !result.allowed || result.items.iter().any(|item| item.action != "none") {
            return Err(
                "После исправления моды не совпали со списком хоста. Возвращаем прежние файлы."
                    .into(),
            );
        }
        check(&work.stop)?;
        verified = Some((records, result));
        Ok(())
    })?;
    verified.ok_or_else(|| INVALID.into())
}
