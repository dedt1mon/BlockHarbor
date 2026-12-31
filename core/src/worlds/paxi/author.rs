//! Paxi supports additional, author-owned roots and load order. Inspect
//! only paths inside the instance. Never rewrite a config or its targets.
use super::*;
use crate::safe_rel;
use serde::Deserialize;
use std::path::PathBuf;

const CONFIG: &str = "Не удалось проверить настройки Paxi. Проверь файлы paxi-neoforge-1_21.toml и datapack_load_order.json.";
const LIMIT: u64 = 1024 * 1024;
const MAX_ENTRIES: usize = 4096;

#[derive(Clone, Debug, PartialEq, Eq, Default)]
pub(super) struct Sources {
    config: Option<String>,
    order: Option<String>,
    paths: BTreeSet<PathBuf>,
}

fn read_text(path: &Path) -> Result<Option<String>> {
    let Some(info) = file_info(path)? else {
        return Ok(None);
    };
    let mut raw = String::new();
    if info.len() > LIMIT {
        return Err(CONFIG.into());
    }
    File::open(path)
        .map_err(disk)?
        .take(LIMIT + 1)
        .read_to_string(&mut raw)
        .map_err(|_| CONFIG)?;
    if raw.len() as u64 != info.len() {
        return Err(CONFIG.into());
    }
    Ok(Some(raw))
}

fn key(name: &str) -> String {
    let key = crate::packs::archive::key(name);
    key.strip_suffix(".disabled").unwrap_or(&key).into()
}

fn entries(root: &Path) -> Result<BTreeSet<PathBuf>> {
    ensure_real(root)?;
    let mut out = BTreeSet::new();
    if root.try_exists().map_err(disk)? {
        for (i, item) in fs::read_dir(root).map_err(disk)?.enumerate() {
            if i >= MAX_ENTRIES {
                return Err("Слишком много файлов в папке датапаков Paxi.".into());
            }
            let item = item.map_err(disk)?;
            ensure_real(&item.path())?;
            out.insert(item.path());
        }
    }
    Ok(out)
}

#[derive(Deserialize)]
struct Order {
    #[serde(rename = "loadOrder")]
    entries: Vec<String>,
}

pub(super) fn read(work: &Work<'_>) -> Result<Sources> {
    let root = work.root;
    let config = read_text(&root.join("config/paxi-neoforge-1_21.toml"))?;
    let order = read_text(&root.join("config/paxi/datapack_load_order.json"))?;
    let mut out = Sources::default();
    let mut load_root = true;
    if let Some(raw) = config {
        let parsed: toml::Table =
            toml::from_str(raw.trim_start_matches('\u{feff}')).map_err(|_| CONFIG)?;
        if let Some(general) = parsed.get("General") {
            if let Some(enabled) = general
                .as_table()
                .ok_or(CONFIG)?
                .get("Load from base 'datapacks' directory")
            {
                load_root = enabled.as_bool().ok_or(CONFIG)?;
            }
        }
        out.config = Some(hex::encode(Sha512::digest(raw.as_bytes())));
    }
    if load_root {
        out.paths = entries(&root.join("datapacks"))?;
    }
    if let Some(raw) = order {
        let parsed: Order =
            serde_json::from_str(raw.trim_start_matches('\u{feff}')).map_err(|_| CONFIG)?;
        if parsed.entries.len() > MAX_ENTRIES {
            return Err(CONFIG.into());
        }
        out.order = Some(hex::encode(Sha512::digest(raw.as_bytes())));
        for entry in parsed.entries {
            work.check()?;
            let rel = entry.replace('\\', "/");
            if !safe_rel(&rel) || rel.len() > 700 || rel.split('/').count() > 48 {
                return Err("Порядок загрузки Paxi содержит недопустимый путь. Проверь datapack_load_order.json.".into());
            }
            let mut file = root.join(&rel);
            ensure_real(&file)?;
            if !file.try_exists().map_err(disk)? {
                file = root.join(BASE).join(rel);
                ensure_real(&file)?;
            }
            if file.try_exists().map_err(disk)? {
                out.paths.insert(file);
            }
        }
    }
    Ok(out)
}

pub(super) fn zip_name(s: &str) -> bool {
    safe_part(s)
        && !s.starts_with('.')
        && !s.to_ascii_lowercase().starts_with("clock$.")
        && s.ends_with(".zip")
        && !s[..s.len() - 4].trim_matches(['.', ' ']).is_empty()
}

impl Sources {
    pub(super) fn check<'a>(
        &self,
        work: &Work<'_>,
        dest: &'a Path,
        sha512: &str,
        size: u64,
    ) -> Result<&'a str> {
        let dir = work.root.join(BASE);
        let name = dest
            .file_name()
            .and_then(|n| n.to_str())
            .filter(|s| zip_name(s))
            .ok_or(UNSAFE)?;
        if dest != dir.join(name) {
            return Err(UNSAFE.into());
        }
        ensure_real(dest)?;
        let target = key(name);
        let basename = |path: &Path| {
            path.file_name()
                .and_then(|s| s.to_str())
                .map(key)
                .ok_or(UNSAFE)
        };
        for path in &self.paths {
            work.check()?;
            let entry = basename(path)?;
            if entry == target {
                return Err("Такое имя уже используется в авторской папке датапаков Paxi. Выбери другое имя ZIP.".into());
            }
            if entry.ends_with(".zip") {
                ensure_real(path)?;
                let meta = fs::symlink_metadata(path).map_err(disk)?;
                if meta.is_file() && meta.len() == size && hash(path, &work.stop)? == sha512 {
                    return Err(
                        "Этот датапак уже установлен в авторской папке Paxi под другим именем."
                            .into(),
                    );
                }
            }
        }
        for path in entries(&dir)? {
            if basename(&path)? == target {
                return Err(
                    "В общих датапаках уже есть файл с таким именем. Переименуй новый ZIP.".into(),
                );
            }
        }
        Ok(name)
    }
}
