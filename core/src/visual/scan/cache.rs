//! Index only closed, regular files. Cache entries are a display optimization;
//! the journal independently verifies the byte digest before any change.
use super::{disk, ensure_real, profiles, Result, MAX_BYTES};
use rusqlite::{params, Connection, OptionalExtension};
use serde::{de::DeserializeOwned, Serialize};
use std::collections::BTreeSet;
use std::fs;
use std::path::Path;
use std::time::UNIX_EPOCH;

const CACHE: &str = "Не удалось обновить индекс графики в папке BlockHarbor 4.";
const UNSAFE: &str = "Допускаются только обычные файлы без ссылок.";
const CHANGED: &str = "Файл изменился во время проверки. Обнови список.";

pub(super) fn regular(path: &Path) -> Result<fs::Metadata> {
    ensure_real(path)?;
    let st = fs::symlink_metadata(path).map_err(disk)?;
    if !st.is_file() || !profiles::one_link(path, &st) {
        return Err(UNSAFE.into());
    }
    if st.len() > MAX_BYTES {
        return Err("Размер файла превышает 512 МиБ. Проверь его вручную.".into());
    }
    Ok(st)
}

fn stamp(path: &Path) -> Result<Option<String>> {
    let st = regular(path)?;
    let modified = st
        .modified()
        .ok()
        .and_then(|v| v.duration_since(UNIX_EPOCH).ok());
    Ok(modified
        .zip(crate::file_identity(path, &st))
        .map(|(time, id)| format!("{}:{}:{id}", st.len(), time.as_nanos())))
}

pub(super) struct Cache<'a> {
    db: Connection,
    id: &'a str,
    section: &'static str,
    scope: String,
    seen: BTreeSet<String>,
    fresh: Vec<(String, String, String)>,
}

impl<'a> Cache<'a> {
    pub fn open(data: &Path, p: &'a profiles::Profile, section: &'static str) -> Result<Self> {
        let db = profiles::open(data)?;
        db.execute_batch(
            "CREATE TABLE IF NOT EXISTS bh8_visual_index(
             profile TEXT NOT NULL, section TEXT NOT NULL, file TEXT NOT NULL,
             stamp TEXT NOT NULL, entry TEXT NOT NULL, PRIMARY KEY(profile,section,file))",
        )
        .map_err(|_| CACHE)?;
        let schema = if section == "shader-mod" && matches!(p.loader.as_str(), "forge" | "neoforge")
        {
            3 // FML version recommendations no longer exclude valid shader providers.
        } else {
            2
        };
        Ok(Self {
            db,
            id: &p.id,
            section,
            scope: format!(
                "{schema}:{}:{}:{}",
                p.version,
                p.loader,
                p.loader_version.as_deref().unwrap_or_default()
            ),
            seen: BTreeSet::new(),
            fresh: vec![],
        })
    }

    pub fn get<T: Serialize + DeserializeOwned>(
        &mut self,
        path: &Path,
        name: &str,
        load: impl FnOnce() -> Result<T>,
    ) -> Result<T> {
        let Some(before) = stamp(path)? else {
            return load();
        };
        let key = format!("{}:{before}", self.scope);
        self.seen.insert(name.to_owned());
        let data: Option<String> = self
            .db
            .prepare_cached(
                "SELECT entry FROM bh8_visual_index WHERE profile=?1 AND section=?2
             AND file=?3 AND stamp=?4 AND length(entry)<=131072",
            )
            .map_err(|_| CACHE)?
            .query_row(params![self.id, self.section, name, key], |r| r.get(0))
            .optional()
            .map_err(|_| CACHE)?;
        if let Some(item) = data.and_then(|s| serde_json::from_str::<T>(&s).ok()) {
            return Ok(item);
        }
        let entry = load()?;
        if stamp(path)?.as_deref() != Some(before.as_str()) {
            return Err(CHANGED.into());
        }
        let value = serde_json::to_string(&entry).map_err(|_| CACHE)?;
        if value.len() <= 131072 {
            self.fresh.push((name.to_owned(), key, value));
        }
        Ok(entry)
    }

    pub fn flush(mut self) -> Result<()> {
        let mut stale = vec![];
        {
            let mut query = self
                .db
                .prepare("SELECT file FROM bh8_visual_index WHERE profile=?1 AND section=?2")
                .map_err(|_| CACHE)?;
            for item in query
                .query_map(params![self.id, self.section], |r| r.get::<_, String>(0))
                .map_err(|_| CACHE)?
            {
                let name = item.map_err(|_| CACHE)?;
                if !self.seen.contains(&name) {
                    stale.push(name);
                }
            }
        }
        if stale.is_empty() && self.fresh.is_empty() {
            return Ok(());
        }
        let tx = self.db.transaction().map_err(|_| CACHE)?;
        for name in stale {
            tx.execute(
                "DELETE FROM bh8_visual_index WHERE profile=?1 AND section=?2 AND file=?3",
                params![self.id, self.section, name],
            )
            .map_err(|_| CACHE)?;
        }
        for (name, stamp, value) in self.fresh {
            tx.execute(
                "INSERT OR REPLACE INTO bh8_visual_index(profile,section,file,stamp,entry)
                    VALUES(?1,?2,?3,?4,?5)",
                params![self.id, self.section, name, stamp, value],
            )
            .map_err(|_| CACHE)?;
        }
        tx.commit().map_err(|_| CACHE)?;
        Ok(())
    }
}
