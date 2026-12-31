//! BlockHarbor 3.x ZIP (blockharbor.json v1, plus NeoForge v2/v3).
//! The only input to an import is a validated archive. All game data goes
//! into a fresh profile, never into another installation's folders.
mod neo;
mod privacy;
#[cfg(test)]
mod tests;

use super::{
    archive::{self, Archive},
    Info, Work,
};
use crate::{
    disk, ensure_real, linked,
    profiles::{one_link, Profile},
    Result,
};
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;
use std::fs::{self, File};
use std::io::{Read, Seek, Write};
use std::path::{Path, PathBuf};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

const META: &str = "blockharbor.json";
const MIB: u64 = 1024 * 1024;
const MAX_CONFIG: u64 = 8 * MIB;
const LIMIT: &str =
    "Сборка превышает лимит ZIP. Допускается до 40 000 файлов, 512 МиБ на файл, 8 ГиБ суммарно.";
const CHANGED: &str = "Состав сборки изменился во время экспорта. Повтори выгрузку.";
const INVALID: &str =
    "Повреждено описание сборки BlockHarbor. Поддерживаются ZIP форматов 1, 2 и 3.";
const ZIP_ERR: &str = "Не удалось записать ZIP сборки. Проверь свободное место.";

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Metadata {
    format: String,
    format_version: u8,
    name: String,
    minecraft: String,
    loader: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    loader_version: Option<String>,
    #[serde(default)]
    worlds: bool,
    #[serde(default)]
    loader_files: bool,
    #[serde(default)]
    pack_options: Vec<String>,
}

pub(super) struct Plan {
    pub info: Info,
    options: Vec<u8>,
    bundle: Option<Box<neo::Bundle>>,
    payload: Vec<String>,
}

pub(super) fn parse(ar: &mut Archive) -> Result<Plan> {
    let meta: Metadata = serde_json::from_slice(&ar.read(META, 65536)?).map_err(|_| INVALID)?;
    if meta.format != "BlockHarbor"
        || !(1..=3).contains(&meta.format_version)
        || meta.loader_files != (meta.format_version >= 2)
        || (meta.loader_files && meta.loader != "neoforge")
        || meta
            .loader_version
            .as_ref()
            .is_some_and(|s| !privacy::valid_pin(s) || meta.loader == "vanilla")
        || !matches!(
            meta.loader.as_str(),
            "vanilla" | "fabric" | "forge" | "neoforge"
        )
    {
        return Err(INVALID.into());
    }
    let mut warnings = Vec::new();
    let bundle = if meta.loader_files {
        let pin = meta.loader_version.as_deref().ok_or(INVALID)?;
        let b = neo::Bundle::parse(ar, &meta.minecraft, pin, meta.format_version)?;
        if !crate::forge::pinned(&meta.minecraft, &meta.loader, pin) {
            warnings.push("Нет встроенной контрольной суммы этой версии NeoForge. Лаунчер получит её из официального источника при установке игры.".into());
        }
        Some(Box::new(b))
    } else {
        None
    };
    let mut payload = Vec::new();
    let mut bytes = 0;
    let mut saves = false;
    let mut settings = false;
    for entry in ar.entries() {
        let name = entry.name.as_str();
        if name == META {
            continue;
        }
        if meta.worlds && name.starts_with("saves/") {
            saves = true;
            continue;
        }
        if bundle.is_some() && name.starts_with("loader-files/") {
            bytes += entry.size;
            continue;
        }
        let config = privacy::config(name);
        if !privacy::compatible(name, true) || (config && entry.size > MAX_CONFIG) {
            return Err("В ZIP есть недопустимый файл или слишком большой файл настроек.".into());
        }
        if config {
            settings = true;
            if privacy::private_name(name) {
                continue;
            }
        } else if !name.starts_with("mods/") && privacy::private_name(name) {
            return Err("В ZIP обнаружен личный файл за пределами настроек.".into());
        }
        bytes += entry.size;
        payload.push(entry.name.clone());
    }
    if payload.iter().any(|f| privacy::script(f)) {
        warnings.push("Сборка содержит сценарии KubeJS или CraftTweaker. Импортируй её только из доверенного источника.".into());
    }
    if saves {
        warnings
            .push("В архиве есть миры. При импорте сборки они останутся в исходном ZIP.".into());
    }
    if settings {
        warnings.push("При импорте пропустим файлы настроек с признаками паролей, токенов или других личных данных. Остальные файлы перенесём.".into());
    }
    let options = privacy::options(&meta.pack_options, payload.iter().map(String::as_str))?;
    bytes += options.len() as u64;
    let info = Info {
        name: meta.name,
        version: meta.minecraft,
        loader: meta.loader,
        pin: meta.loader_version,
        bytes,
        files: payload.len()
            + usize::from(!options.is_empty())
            + bundle.as_ref().map_or(0, |b| b.len()),
        optional: 0,
        warnings,
    };
    Ok(Plan {
        info,
        options,
        bundle,
        payload,
    })
}

impl Plan {
    pub(super) fn install(&self, ar: &mut Archive, work: &Work<'_>, root: &Path) -> Result<()> {
        work.check()?;
        for (i, name) in self.payload.iter().enumerate() {
            work.check()?;
            (work.stage)("Распаковка сборки", i as u64, self.payload.len() as u64);
            if privacy::config(name) {
                let bytes = ar.read(name, MAX_CONFIG)?;
                if privacy::secret(&bytes) {
                    continue;
                }
                let dest = root.join(name);
                ensure_real(&dest)?;
                fs::create_dir_all(dest.parent().ok_or(INVALID)?).map_err(disk)?;
                File::create_new(&dest)
                    .and_then(|mut f| f.write_all(&bytes))
                    .map_err(disk)?;
            } else {
                ar.extract(name, root, name, &work.stop)?;
            }
        }
        if !self.options.is_empty() {
            File::create_new(root.join("options.txt"))
                .and_then(|mut f| f.write_all(&self.options))
                .map_err(disk)?;
        }
        if let Some(bundle) = &self.bundle {
            bundle.install(ar, work, root)?;
        }
        work.check()
    }
}

struct Row {
    name: String,
    path: PathBuf,
    size: u64,
    expected: Option<neo::Digest>,
}

fn open(path: &Path, size: u64) -> Result<File> {
    ensure_real(path)?;
    let before = fs::symlink_metadata(path).map_err(disk)?;
    if linked(&before) || !before.is_file() || before.len() != size {
        return Err(CHANGED.into());
    }
    let f = File::open(path).map_err(disk)?;
    let meta = f.metadata().map_err(disk)?;
    if !meta.is_file() || meta.len() != size || !one_link(path, &meta) {
        return Err(CHANGED.into());
    }
    Ok(f)
}

fn collect(
    root: &Path,
    work: &Work<'_>,
    p: &Profile,
    config: bool,
    warnings: &mut Vec<String>,
) -> Result<Vec<Row>> {
    let mut todo: Vec<String> = ["mods", "resourcepacks", "shaderpacks"]
        .into_iter()
        .map(str::to_owned)
        .collect();
    if config {
        todo.extend(
            [
                "config",
                "defaultconfigs",
                "datapacks",
                "scripts",
                "kubejs",
                "resources",
                "global_packs",
            ]
            .into_iter()
            .map(str::to_owned),
        );
    }
    let mut rows = vec![];
    let mut skipped = false;
    let mut quickskin = false;
    let mut visited = 0;
    while let Some(name) = todo.pop() {
        work.check()?;
        let path = root.join(&name);
        let m = match fs::symlink_metadata(&path) {
            Ok(m) => m,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound && !name.contains('/') => continue,
            Err(e) => return Err(disk(e)),
        };
        if linked(&m) || !(m.is_dir() || (m.is_file() && one_link(&path, &m))) {
            skipped = true;
            continue;
        }
        ensure_real(&path)?;
        archive::validate(&name)?;
        if m.is_dir() {
            if name.starts_with("mods/") || privacy::private_name(&name) {
                skipped = true;
                continue;
            }
            for child in fs::read_dir(&path).map_err(disk)? {
                work.check()?;
                visited += 1;
                if visited > 100_000 {
                    return Err(LIMIT.into());
                }
                let leaf = child
                    .map_err(disk)?
                    .file_name()
                    .into_string()
                    .map_err(|_| "Невозможно прочитать имя файла сборки.")?;
                if !leaf.starts_with('.') {
                    todo.push(format!("{name}/{leaf}"));
                }
            }
        } else if privacy::allowed(&name, config) {
            if name.starts_with("mods/") && crate::manager::render::managed(&path) {
                continue;
            }
            if m.len() > 512 * MIB || rows.len() >= 39_999 {
                return Err(LIMIT.into());
            }
            if privacy::config(&name) && m.len() > MAX_CONFIG {
                skipped = true;
                continue;
            }
            if name.starts_with("mods/")
                && (name.to_ascii_lowercase().contains("quickskin")
                    || crate::mods::is_quickskin(&path, &p.loader))
            {
                quickskin = true;
                continue;
            }
            rows.push(Row {
                name,
                path,
                size: m.len(),
                expected: None,
            });
        } else {
            skipped = true;
        }
    }
    if quickskin {
        warnings.push("Quick Skin не включён в архив. Этот мод нужно получить из официального источника отдельно.".into());
    }
    if skipped {
        warnings.push("Пропущены личные или неподдерживаемые файлы и ссылки.".into());
    }
    rows.sort_unstable_by(|a, b| a.name.cmp(&b.name));
    Ok(rows)
}

fn start(out: &mut ZipWriter<&mut File>, name: &str) -> Result<()> {
    out.start_file(
        name,
        SimpleFileOptions::default().compression_method(CompressionMethod::Stored),
    )
    .map_err(|_| ZIP_ERR.into())
}

fn read_exact(file: File, size: u64) -> Result<Vec<u8>> {
    let mut data = Vec::new();
    file.take(size + 1).read_to_end(&mut data).map_err(disk)?;
    if data.len() as u64 != size {
        return Err(CHANGED.into());
    }
    Ok(data)
}

pub(super) fn export(
    work: &Work<'_>,
    p: &Profile,
    config: bool,
    output: &mut File,
) -> Result<Info> {
    work.check()?;
    let root = work.data.join("instances").join(&p.id);
    ensure_real(&root)?;
    if !root.is_dir() {
        return Err("Папка сборки недоступна.".into());
    }
    let mut warnings = Vec::new();
    (work.stage)("Проверка состава сборки", 0, 1);
    let mut rows = collect(&root, work, p, config, &mut warnings)?;
    let options = if config {
        privacy::from_profile(&root, &rows)?
    } else {
        String::new()
    };
    let mut meta = Metadata {
        format: "BlockHarbor".to_owned(),
        format_version: 1,
        name: p.name.clone(),
        minecraft: p.version.clone(),
        loader: p.loader.clone(),
        loader_version: p.loader_version.clone(),
        worlds: false,
        loader_files: false,
        pack_options: options.lines().map(str::to_owned).collect(),
    };
    let mut bundle = None;
    if p.loader == "neoforge" {
        (work.stage)("Проверка установщика и библиотек NeoForge", 0, 1);
        bundle = neo::prepare(work, p, &mut rows)?;
        if bundle.is_some() {
            meta.format_version = 2;
            meta.loader_files = true;
        } else {
            warnings.push("Нет проверенного комплекта NeoForge. Лаунчер загрузит нужные файлы при установке игры.".into());
        }
    }
    let raw = serde_json::to_vec(&meta).map_err(|_| INVALID)?;
    if raw.len() > 65536 {
        return Err("Список ресурс-паков слишком велик для ZIP BlockHarbor.".into());
    }
    let mut headers = vec![(META, raw)];
    if let Some(raw) = bundle {
        headers.push((neo::MANIFEST, raw));
    }
    let size = rows.iter().map(|r| r.size).sum::<u64>()
        + headers.iter().map(|(_, b)| b.len() as u64).sum::<u64>();
    if rows.len() + headers.len() > 40_000 || size > 8160 * MIB {
        return Err(LIMIT.into());
    }
    archive::validate_files(rows.iter().map(|r| r.name.as_str()))?;
    let mut out = ZipWriter::new(output);
    for (name, bytes) in headers {
        start(&mut out, name)?;
        out.write_all(&bytes).map_err(disk)?;
    }
    let mut buffer = vec![0u8; 256 * 1024];
    let mut files = 0;
    let mut bytes = 0;
    let mut private = false;
    for (i, row) in rows.iter().enumerate() {
        work.check()?;
        (work.stage)("Запись ZIP сборки", i as u64, rows.len() as u64);
        let mut f = open(&row.path, row.size)?;
        if privacy::config(&row.name) {
            let data = read_exact(f, row.size)?;
            if privacy::secret(&data) {
                private = true;
                continue;
            }
            start(&mut out, &row.name)?;
            out.write_all(&data).map_err(disk)?;
        } else {
            start(&mut out, &row.name)?;
            let mut checksum = row.expected.as_ref().map(|_| neo::Hash::default());
            let mut copied = 0;
            loop {
                work.check()?;
                let n = f.read(&mut buffer).map_err(disk)?;
                if n == 0 {
                    break;
                }
                copied += n as u64;
                if copied > row.size {
                    return Err(CHANGED.into());
                }
                if let Some(h) = checksum.as_mut() {
                    h.update(&buffer[..n]);
                }
                out.write_all(&buffer[..n]).map_err(disk)?;
            }
            if copied != row.size || checksum.map(neo::Hash::finish) != row.expected {
                return Err(CHANGED.into());
            }
        }
        files += 1;
        bytes += row.size;
    }
    if private {
        warnings.push(
            "Настройки с признаками паролей, ключей или других личных данных пропущены.".into(),
        );
    }
    if out
        .finish()
        .map_err(|_| ZIP_ERR)?
        .stream_position()
        .map_err(disk)?
        > 8192 * MIB
    {
        return Err(LIMIT.into());
    }
    work.check()?;
    Ok(Info {
        name: p.name.clone(),
        version: p.version.clone(),
        loader: p.loader.clone(),
        pin: p.loader_version.clone(),
        files,
        bytes,
        optional: 0,
        warnings,
    })
}
