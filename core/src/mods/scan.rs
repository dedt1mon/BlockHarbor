//! Per-instance jar index. No network I/O on list, launch check or edit.
//! Parse descriptors and hash only on a cache miss, with bounded parallelism.
use super::{
    api::Version,
    jar::{self, Meta},
    journal,
};
use crate::{disk, ensure_real, profiles, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha512};
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::Read;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::UNIX_EPOCH;

const CACHE: &str = "Не удалось обновить индекс модов. Проверь доступ к папке BlockHarbor 4.";
pub(super) const CHANGED: &str = "Состав модов изменился. Обнови список и повтори действие.";
pub(super) const MAX_BYTES: u64 = 256 * 1024 * 1024;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub(super) struct Entry {
    pub file: String,
    pub size: u64,
    pub sha: String,
    pub meta: Vec<Meta>,
    pub error: Option<String>,
    pub icon: Option<String>,
    #[serde(skip)]
    pub origin: Option<Version>,
}

impl Entry {
    pub fn enabled(&self) -> bool {
        self.file.to_ascii_lowercase().ends_with(".jar")
    }
    pub fn name(&self) -> &str {
        self.meta
            .first()
            .map(|m| m.name.as_str())
            .filter(|n| !n.is_empty())
            .unwrap_or(&self.file)
    }
    pub fn version(&self) -> &str {
        self.meta
            .first()
            .map(|m| m.version.as_str())
            .unwrap_or_default()
    }
    pub fn primary(&self) -> impl Iterator<Item = &Meta> {
        self.meta.iter().filter(|m| !m.embedded)
    }
    pub fn has(&self, id: &str) -> bool {
        self.meta.iter().any(|m| m.id == id)
    }
    pub fn inspect(
        path: &Path,
        file: String,
        p: &profiles::Profile,
        stop: &AtomicBool,
    ) -> Result<Self> {
        let size = regular(path)?.len();
        let mut item = Self {
            file,
            size,
            sha: String::new(),
            meta: vec![],
            error: None,
            icon: None,
            origin: None,
        };
        if size > MAX_BYTES {
            item.error = Some("Файл больше 256 МиБ. Проверь его вручную.".into());
            return Ok(item);
        }
        item.sha = digest(path, stop)?;
        if let Some(meta) = super::starter::optifine_meta(&item.sha) {
            item.meta.push(meta);
            return Ok(item);
        }
        match jar::inspect_for(path, &p.loader, &p.version) {
            Ok(mut m) => {
                // Early dual-target jars use one Forge descriptor. Only a
                // reviewed hash with both loaders on 1.20.1 can use this path.
                if p.loader == "neoforge" && p.version == "1.20.1"
                    && m.iter().any(|meta| meta.loader == "forge")
                    && super::api::authors::by_hash(&item.sha, "mod").is_some_and(|v| {
                        v.game_versions.contains(&p.version)
                            && v.loaders.contains(&p.loader)
                            && v.loaders.iter().any(|l| l == "forge")
                    })
                {
                    for meta in m.iter_mut().filter(|meta| meta.loader == "forge") {
                        meta.loader = p.loader.clone();
                        for dep in meta.deps.iter_mut().filter(|d| d.id == "forge") {
                            dep.id = p.loader.clone();
                        }
                    }
                }
                item.meta = m;
                item.icon = jar::icon(path, &p.loader);
            }
            Err(e) if e == jar::UNKNOWN && p.loader == "forge" && p.version == "1.12.2" => {
                // AssetMover's FML core plugin registers its container in Java.
                // No mcmod.info. Never infer identity from a name or manifest.
                if let Some(v) = super::api::authors::by_hash(&item.sha, "mod")
                    .filter(|v| v.project_id == "oTG4U7ur" && v.id == "BHghV828508614")
                {
                    item.meta.push(Meta {
                        id: "assetmover".into(),
                        name: "AssetMover".into(),
                        version: v.version_number,
                        loader: "forge".into(),
                        side: "unknown".into(),
                        deps: vec![jar::Dep {
                            id: "minecraft".into(), range: "1.12.2".into(), kind: "required".into(),
                        }],
                        ..Meta::default()
                    });
                } else {
                    item.error = Some(e);
                }
            }
            Err(e) => item.error = Some(e),
        }
        Ok(item)
    }
}

pub(super) fn regular(path: &Path) -> Result<fs::Metadata> {
    ensure_real(path)?;
    let st = fs::symlink_metadata(path).map_err(disk)?;
    if !st.is_file() || !profiles::one_link(path, &st) {
        return Err("Моды должны быть обычными файлами без ссылок.".into());
    }
    Ok(st)
}

pub(super) fn check(stop: &AtomicBool) -> Result<()> {
    if stop.load(Ordering::Acquire) {
        Err("Операция отменена.".into())
    } else {
        Ok(())
    }
}

pub(super) fn digest(path: &Path, stop: &AtomicBool) -> Result<String> {
    regular(path)?;
    let mut input = File::open(path).map_err(disk)?.take(MAX_BYTES + 1);
    let mut sha = Sha512::new();
    let mut buf = vec![0u8; 128 * 1024];
    loop {
        check(stop)?;
        let n = input.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        if input.limit() == 0 {
            return Err("Размер мода превышает 256 МиБ.".into());
        }
        sha.update(&buf[..n]);
    }
    Ok(hex::encode(sha.finalize()))
}

pub(super) type Snapshot = BTreeMap<String, String>;
pub(super) fn snapshot(root: &Path) -> Result<Snapshot> {
    let dir = root.join("mods");
    ensure_real(&dir)?;
    // A read racing a profile move must never recreate its directory.
    let mut files = BTreeMap::new();
    let rows = match fs::read_dir(dir) {
        Ok(rows) => rows,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(files),
        Err(e) => return Err(disk(e)),
    };
    for file in rows {
        let file = file.map_err(disk)?;
        let name = file.file_name();
        let name = name.to_string_lossy();
        let lower = name.to_ascii_lowercase();
        if !lower.ends_with(".jar") && !lower.ends_with(".jar.disabled") {
            continue;
        }
        if !journal::valid(&name) || file.file_name().to_str().is_none() {
            return Err(
                "В папке mods есть недопустимое имя файла. Проверь папку в Проводнике.".into(),
            );
        }
        let st = regular(&file.path())?;
        if crate::manager::render::managed(&file.path()) {
            continue;
        }
        let epoch = |t: std::io::Result<std::time::SystemTime>| {
            t.ok()
                .and_then(|v| v.duration_since(UNIX_EPOCH).ok())
                .map(|v| v.as_nanos())
                .unwrap_or_default()
        };
        let stamp = format!(
            "{}:{}:{}:{}",
            st.len(),
            epoch(st.modified()),
            epoch(st.created()),
            crate::file_identity(&file.path(), &st).unwrap_or_default()
        );
        if files.len() >= 4096 {
            return Err("В папке больше 4096 модов. Раздели их на несколько сборок.".into());
        }
        files.insert(name.into_owned(), stamp);
    }
    Ok(files)
}

pub(super) struct Cache {
    db: Connection,
}
impl Cache {
    pub fn open(data: &Path) -> Result<Self> {
        let db = profiles::open(data)?;
        db.execute_batch("CREATE TABLE IF NOT EXISTS bh5_mod_index(
             profile TEXT NOT NULL, file TEXT NOT NULL, stamp TEXT NOT NULL, entry TEXT NOT NULL,
             PRIMARY KEY(profile,file));
            CREATE TABLE IF NOT EXISTS bh5_mod_sources(sha TEXT PRIMARY KEY, version TEXT NOT NULL);")
            .map_err(|_|CACHE)?;
        Ok(Self { db })
    }

    pub fn remember(&self, sha: &str, v: &Version) -> Result<()> {
        if sha.len() != 128 || !v.files.iter().any(|f| f.sha512.eq_ignore_ascii_case(sha)) {
            return Err("Не совпадает SHA-512 версии мода.".into());
        }
        self.db
            .execute(
                "INSERT OR REPLACE INTO bh5_mod_sources(sha,version) VALUES(?1,?2)",
                params![sha, serde_json::to_string(v).map_err(|_| CACHE)?],
            )
            .map_err(|_| CACHE)?;
        Ok(())
    }

    pub fn scan(
        &mut self,
        root: &Path,
        p: &profiles::Profile,
        stop: &AtomicBool,
    ) -> Result<(Snapshot, Vec<Entry>)> {
        let files = snapshot(root)?;
        // Descriptor selection depends on the Minecraft release for Forge backports.
        // Reparse older FML entries to pick up Java feature constraints and
        // the version-dependent NeoForge descriptor name.
        let schema = if matches!(p.loader.as_str(), "forge" | "neoforge") {
            14
        } else {
            11
        };
        let cache_key = |stamp: &str| format!("v{schema}:{}:{}:{stamp}", p.loader, p.version);
        check(stop)?;
        let mut entries = vec![];
        let mut missing = Vec::new();
        {
            let mut query = self
                .db
                .prepare_cached(
                    "SELECT entry FROM bh5_mod_index WHERE profile=?1 AND file=?2 AND stamp=?3",
                )
                .map_err(|_| CACHE)?;
            for (file, stamp) in &files {
                let key = cache_key(stamp);
                let cached: Option<String> = query
                    .query_row(params![p.id, file, key], |r| r.get(0))
                    .optional()
                    .map_err(|_| CACHE)?;
                if let Some(e) = cached
                    .and_then(|s| serde_json::from_str::<Entry>(&s).ok())
                    .filter(|e| e.file == *file)
                {
                    entries.push(e);
                } else {
                    missing.push(file.clone());
                }
            }
        }
        if !missing.is_empty() {
            let workers = std::thread::available_parallelism()
                .map_or(2, usize::from)
                .min(4)
                .min(missing.len());
            let batches = std::thread::scope(|scope| {
                let mut handles = vec![];
                for n in 0..workers {
                    let jobs = missing.iter().skip(n).step_by(workers);
                    handles.push(scope.spawn(move || {
                        jobs.map(|file| {
                            Entry::inspect(&root.join("mods").join(file), file.clone(), p, stop)
                        })
                        .collect::<Result<Vec<_>>>()
                    }));
                }
                handles
                    .into_iter()
                    .map(|h| h.join().map_err(|_| "Ошибка чтения JAR.")?)
                    .collect::<Result<Vec<_>>>()
            })?;
            if files != snapshot(root)? {
                return Err(CHANGED.into());
            }
            let tx = self.db.transaction().map_err(|_| CACHE)?;
            for entry in batches.into_iter().flatten() {
                let key = cache_key(&files[&entry.file]);
                tx.execute("INSERT OR REPLACE INTO bh5_mod_index(profile,file,stamp,entry) VALUES(?1,?2,?3,?4)",
                    params![p.id,entry.file,key,serde_json::to_string(&entry).map_err(|_|CACHE)?]).map_err(|_|CACHE)?;
                entries.push(entry);
            }
            tx.commit().map_err(|_| CACHE)?;
        }
        let mut source = self
            .db
            .prepare_cached("SELECT version FROM bh5_mod_sources WHERE sha=?1")
            .map_err(|_| CACHE)?;
        for entry in &mut entries {
            let value: Option<String> = source
                .query_row([&entry.sha], |r| r.get(0))
                .optional()
                .map_err(|_| CACHE)?;
            entry.origin = value
                .and_then(|s| serde_json::from_str::<Version>(&s).ok())
                .filter(|v| {
                    v.files
                        .iter()
                        .any(|f| f.sha512.eq_ignore_ascii_case(&entry.sha))
                })
                .or_else(|| super::api::authors::by_hash(&entry.sha, "mod"));
        }
        entries.sort_by_cached_key(|e| e.name().to_lowercase());
        Ok((files, entries))
    }
}
