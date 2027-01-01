//! Content-addressed catalog metadata. Renaming, undoing and importing files
//! keep their provenance without trusting the local filename.
use super::{scan::Item, Kind};
use crate::{mods::api::Version, profiles, Result};
use rusqlite::{params, OptionalExtension};
use std::collections::HashMap;
use std::path::Path;

const ERR: &str = "Нет доступа к индексу версий пакетов.";
fn open(data: &Path) -> Result<rusqlite::Connection> {
    let db = profiles::open(data)?;
    db.execute_batch(
        "CREATE TABLE IF NOT EXISTS bh8_visual_sources(
        kind TEXT NOT NULL, sha TEXT NOT NULL, version TEXT NOT NULL,
        PRIMARY KEY(kind,sha))",
    )
    .map_err(|_| ERR)?;
    Ok(db)
}

pub(super) fn read(
    data: &Path,
    kind: Kind,
    items: &mut [Item],
) -> Result<HashMap<String, Version>> {
    let mut out = HashMap::new();
    if items.is_empty() {
        return Ok(out);
    }
    let db = open(data)?;
    let mut q=db.prepare("SELECT version FROM bh8_visual_sources WHERE kind=?1 AND sha=?2 AND length(version)<=1048576").map_err(|_|ERR)?;
    for item in items.iter_mut().filter(|i| !i.sha512.is_empty()) {
        let raw: Option<String> = q
            .query_row(params![kind.key(), item.sha512], |r| r.get(0))
            .optional()
            .map_err(|_| ERR)?;
        if let Some(v) = raw
            .and_then(|s| serde_json::from_str::<Version>(&s).ok())
            .filter(|v| v.files.iter().any(|f| f.sha512 == item.sha512))
            .or_else(|| crate::mods::api::authors::by_hash(&item.sha512, kind.project_type()))
        {
            item.github = v.id.starts_with("BHghV");
            item.project = Some(v.project_id.clone());
            item.version = Some(v.version_number.clone());
            item.version_id = v.files.iter().any(|f| {
                (v.files.len() == 1 || f.primary) && f.size == item.size
                    && f.sha512.eq_ignore_ascii_case(&item.sha512)
            }).then(|| v.id.clone());
            out.insert(item.sha512.clone(), v);
        }
    }
    Ok(out)
}

pub(super) fn remember(data: &Path, kind: Kind, pairs: &[(String, Version)]) -> Result<()> {
    if pairs.is_empty() {
        return Ok(());
    }
    let mut db = open(data)?;
    let tx = db.transaction().map_err(|_| ERR)?;
    for (sha, v) in pairs {
        if !v.files.iter().any(|f| f.sha512 == *sha) {
            return Err(ERR.into());
        }
        let raw = serde_json::to_string(v).map_err(|_| ERR)?;
        if raw.len() <= 1024 * 1024 {
            tx.execute(
                "INSERT OR REPLACE INTO bh8_visual_sources (kind,sha,version) VALUES(?1,?2,?3)",
                params![kind.key(), sha, raw],
            )
            .map_err(|_| ERR)?;
        }
    }
    tx.commit().map_err(|_| ERR)?;
    Ok(())
}
