//! Build the host preview. Only this explicitly online option may identify
//! files over the network, never the guest inventory or its follow-up checks.
use super::{check, Index, Record, Work};
use crate::{mods::api::Version, Result};
use bh_sync::{
    validate, validate_source, Hashes, Manifest, ModFile, Role, Side, Source, State, FORMAT,
};
use std::collections::{BTreeSet, HashMap};

fn matching_source(file: &ModFile, version: &Version) -> Option<Source> {
    let prefix = format!(
        "https://cdn.modrinth.com/data/{}/versions/{}/",
        version.project_id, version.id
    );
    version.files.iter().find_map(|f| {
        if f.sha512 != file.hashes.sha512 || f.size != file.size || !f.url.starts_with(&prefix) {
            return None;
        }
        let source = Source {
            kind: "modrinth".into(),
            version_id: version.id.clone(),
            url: f.url.clone(),
        };
        validate_source(&source).ok().map(|_| source)
    })
}

/// Steam hosts start offline with respect to the catalog. Share only canonical,
/// already known public Modrinth releases required for play. Local paths and
/// ad-hoc links never leave the host. Guests verify the artifact again.
pub(in crate::mods::sync) fn local_sources(work: &Work, list: &mut Manifest) -> Result<()> {
    let db = Index::open(work.data)?;
    for file in &mut list.files {
        if file.role != Role::Required || file.side == Side::Server || !file.sources.is_empty() {
            continue;
        }
        if let Some(source) = db
            .origin(&file.hashes.sha512, file.size)
            .and_then(|v| matching_source(file, &v))
        {
            file.sources.push(source);
        }
    }
    Ok(())
}

fn resolve(work: &Work, files: &mut [ModFile]) -> Result<()> {
    let api = work.api()?;
    let hashes: Vec<_> = files.iter().map(|f| f.hashes.sha512.clone()).collect();
    (work.stage)("Ищем источники модов на Modrinth", 0, files.len() as u64);
    let versions = api.hashes(&hashes)?;
    let mut projects = BTreeSet::new();
    let mut pending = HashMap::new();
    for file in files.iter_mut() {
        let Some(v) = versions.get(&file.hashes.sha512) else {
            continue;
        };
        if let Some(source) = matching_source(file, v) {
            file.sources.push(source);
            if file.side == Side::Unknown {
                projects.insert(v.project_id.as_str());
                pending.insert(file.hashes.sha512.clone(), v.project_id.as_str());
            }
        }
    }
    check(&work.stop)?;
    if !projects.is_empty() {
        (work.stage)("Уточняем назначение модов", 0, projects.len() as u64);
        // Missing optional side metadata must not discard already matched CDN files.
        let sides = api.sync_sides(projects).unwrap_or_default();
        check(&work.stop)?;
        let mut learned = Vec::new();
        for file in files.iter_mut() {
            if let Some(&side) = pending
                .get(&file.hashes.sha512)
                .and_then(|id| sides.get(*id))
            {
                if side != Side::Unknown {
                    file.side = side;
                    learned.push((file.hashes.sha512.as_str(), side));
                }
            }
        }
        Index::open(work.data)?.remember_sides(&learned)?;
    }
    Ok(())
}

pub(in crate::mods::sync) fn build(
    work: &Work,
    records: &[Record],
    online: bool,
) -> Result<Manifest> {
    check(&work.stop)?;
    let mut files = Vec::new();
    let mut ids = BTreeSet::new();
    for record in records.iter().filter(|r| r.local.state == State::Active) {
        let local = &record.local;
        let mod_id = local.ids.first().ok_or_else(|| {
            format!(
                "Не удалось прочитать описание «{}». Проверь файл в «Диагностике» или отключи его.",
                local.path
            )
        })?;
        // The wire format names one primary ID. Check all of them here so a
        // secondary ID in a multi-mod JAR cannot make the host plan impossible.
        for id in &local.ids {
            if !ids.insert(id.to_ascii_lowercase()) {
                return Err(format!(
                    "У хоста несколько модов с ID «{id}». Отключи лишние копии и повтори проверку."
                ));
            }
        }
        files.push(ModFile {
            path: local.path.clone(),
            mod_id: mod_id.clone(),
            version: local.version.clone(),
            side: local.side,
            role: Role::Required,
            size: local.size,
            hashes: Hashes {
                sha512: local.sha512.clone(),
                sha1: record.sha1.clone(),
            },
            sources: vec![],
        });
    }
    let mut manifest = Manifest {
        format: FORMAT.into(),
        format_version: 1,
        game: super::super::game(work),
        policy: Default::default(),
        files,
        forbidden: vec![],
    };
    validate(&manifest)?;
    if online && !manifest.files.is_empty() {
        resolve(work, &mut manifest.files)?;
    }
    for file in &mut manifest.files {
        if file.side == Side::Client {
            file.role = Role::Optional;
        }
    }
    check(&work.stop)?;
    validate(&manifest)?;
    Ok(manifest)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mods::api;

    #[test]
    fn only_a_matching_hash_size_and_project_bound_release_supplies_a_source() {
        let target = ModFile {
            path: "mods/renamed.jar".into(),
            mod_id: "example".into(),
            version: "2".into(),
            side: Side::Unknown,
            role: Role::Required,
            size: 123,
            hashes: Hashes {
                sha512: "a".repeat(128),
                sha1: "1".repeat(40),
            },
            sources: vec![],
        };
        let mut response = Version {
            id: "version123".into(),
            project_id: "project123".into(),
            files: vec![api::ModFile {
                size: 123,
                sha512: target.hashes.sha512.clone(),
                url: "https://cdn.modrinth.com/data/project123/versions/version123/mod.jar".into(),
                ..Default::default()
            }],
            ..Default::default()
        };
        assert_eq!(
            matching_source(&target, &response).unwrap().version_id,
            "version123"
        );
        response.files[0].size += 1;
        assert!(matching_source(&target, &response).is_none());
        response.files[0].size -= 1;
        response.files[0].sha512 = "b".repeat(128);
        assert!(matching_source(&target, &response).is_none());
        response.files[0].sha512.clone_from(&target.hashes.sha512);
        response.project_id = "unrelated".into();
        assert!(matching_source(&target, &response).is_none());
        response.project_id = "project123".into();
        response.files[0].url.push_str("?access_token=secret");
        assert!(matching_source(&target, &response).is_none());
    }
}
