//! Manage ZIPs in a single save or in the profile's standard Paxi folder.
//! ZIPs are never unpacked into a save. Everything in listings is read-only
//! until a scoped, hash-bound action is confirmed.
pub(crate) mod metadata;
#[cfg(test)]
mod tests;

use super::{scan, Work};
use crate::{
    disk, ensure_real, linked,
    packs::archive::{self, Archive},
    profiles::one_link,
    safe_part, Result,
};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde::Serialize;
use sha2::{Digest, Sha512};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use uuid::Uuid;

const MIB: u64 = 1024 * 1024;
const MAX_ZIP: u64 = 512 * MIB;
const MAX_META: u64 = 256 * 1024;
const MAX_ENTRIES: usize = 16_000;
const LIMIT: &str =
    "Слишком большой датапак. Допускается до 16 000 файлов, 512 МиБ суммарно и 256 МиБ на один файл.";
const UNSAFE: &str = "Проверь, что датапак и его папка не являются ссылками.";
const FILENAME: &str = "Выбери обычный ZIP датапака с допустимым именем.";
const CHANGED: &str = "Датапак изменился. Обнови список и повтори действие.";
const CONFLICT: &str =
    "Датапак с таким именем или содержимым уже есть. Существующий файл сохранён.";
const FOLDER: &str = "Проверь доступ к папке датапаков.";
const MANY: &str = "Слишком много объектов в папке датапаков или миров.";

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub(super) struct Plan {
    #[serde(rename = "saveId", skip_serializing_if = "Option::is_none")]
    pub save_id: Option<String>,
    pub file: String,
    pub bytes: u64,
    pub description: String,
    pub format: String,
    pub sha512: String,
    pub warnings: Vec<String>,
    #[serde(skip)]
    pub dest: PathBuf,
    #[serde(skip)]
    manual_copy: bool,
}

#[derive(Debug, Serialize, Default)]
pub(super) struct Item {
    pub enabled: bool,
    pub file: String,
    pub bytes: u64,
    pub description: String,
    pub format: String,
    pub sha512: String,
    pub warning: Option<String>,
    pub icon: Option<String>,
    pub project: Option<String>,
    pub version: Option<String>,
    #[serde(rename = "versionId")]
    pub version_id: Option<String>,
}

fn global(root: &Path) -> PathBuf {
    root.join("config/paxi/datapacks")
}

// Same profile-scoped world validation as the data-pack inventory.
pub(crate) fn icon_directory(root: &Path, world: &str) -> Result<PathBuf> {
    Ok(scan::world(root, world)?.join("datapacks"))
}

fn directory(path: &Path) -> Result<bool> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(disk(e)),
        Ok(m) if m.is_dir() && !linked(&m) => Ok(true),
        Ok(_) => Err(FOLDER.into()),
    }
}

fn target(work: &Work<'_>, world: Option<&str>, idle: bool) -> Result<PathBuf> {
    work.check()?;
    let path = match world {
        Some(name) => {
            let path = scan::world(work.root, name)?;
            if idle {
                scan::check_idle(&path)?;
            }
            path.join("datapacks")
        }
        None => {
            if idle {
                each_world(work, |_| Ok(()))?;
            }
            global(work.root)
        }
    };
    directory(&path)?;
    Ok(path)
}

// Revalidate just the selected directory, without decoding level data,
// reading archives or rescanning every save on each focus/monitor tick.
pub(super) fn availability(work: &Work<'_>, world: &str) -> Result<serde_json::Value> {
    let dir = target(work, Some(world), false)?;
    let save = dir.parent().ok_or(FOLDER)?;
    Ok(serde_json::json!({
        "folder": world, "saveId": scan::save_id(save)?,
        "locked": scan::check_idle(save).is_err()
    }))
}

pub(super) fn available(work: &Work<'_>, world: &str) -> Result<String> {
    let dir = target(work, Some(world), true)?;
    scan::save_id(dir.parent().ok_or(FOLDER)?)
}

fn regular(path: &Path) -> Result<u64> {
    ensure_real(path)?;
    let meta = fs::symlink_metadata(path).map_err(disk)?;
    if linked(&meta) || !meta.is_file() || !one_link(path, &meta) {
        return Err(UNSAFE.into());
    }
    if meta.len() > MAX_ZIP {
        return Err(LIMIT.into());
    }
    Ok(meta.len())
}

fn zip_name(name: &str) -> bool {
    let key = name.to_ascii_lowercase();
    key.ends_with(".zip") || key.ends_with(".zip.disabled")
}

fn file_key(name: &str) -> String {
    let key = archive::key(name);
    key.strip_suffix(".disabled").unwrap_or(&key).to_owned()
}

fn normalized_name(name: &str) -> Result<String> {
    if !safe_part(name)
        || name.len() <= 4
        || name.starts_with('.')
        || !name.to_ascii_lowercase().ends_with(".zip")
        || archive::validate(name).is_err()
    {
        return Err(FILENAME.into());
    }
    // Both Minecraft and Paxi look for a lowercase .zip suffix.
    let mut name = name.to_owned();
    name.truncate(name.len() - 4);
    name.push_str(".zip");
    Ok(name)
}

fn digest(work: &Work<'_>, path: &Path, size: u64, mut out: impl Write) -> Result<String> {
    work.check()?;
    if regular(path)? != size {
        return Err(CHANGED.into());
    }
    let mut input = File::open(path).map_err(disk)?;
    let mut sum = Sha512::new();
    let mut buf = vec![0u8; 128 * 1024];
    let mut left = size;
    loop {
        work.check()?;
        let n = input.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        left = left.checked_sub(n as u64).ok_or(CHANGED)?;
        sum.update(&buf[..n]);
        out.write_all(&buf[..n]).map_err(disk)?;
    }
    if left != 0 {
        return Err(CHANGED.into());
    }
    Ok(hex::encode(sum.finalize()))
}

struct Inspected {
    icon: Option<String>,
    description: String,
    format: String,
    worldgen: bool,
    sha512: String,
}

fn inspect(work: &Work<'_>, path: &Path, full: bool) -> Result<Inspected> {
    work.check()?;
    let mut ar = Archive::open_with_stop(path, &work.stop).map_err(|e| {
        e.replace("архиве сборки", "ZIP датапака")
            .replace("Архив сборки", "ZIP датапака")
            .replace("В сборке повторяются", "В датапаке повторяются")
    })?;
    if ar.entries().len() > MAX_ENTRIES {
        return Err(LIMIT.into());
    }
    let raw = ar.read("pack.mcmeta", MAX_META).map_err(|_| {
        "В корне ZIP нет читаемого pack.mcmeta до 256 КиБ. Выбери датапак без внешней папки."
    })?;
    let meta = metadata::parse(&raw, &work.p.version)?;
    let mut size = 0;
    let mut worldgen = false;
    let mut content = false;
    let mut names = vec![];
    for entry in ar.entries() {
        work.check()?;
        size += entry.size;
        if size > MAX_ZIP || entry.size > 256 * MIB {
            return Err(LIMIT.into());
        }
        if entry.size > MIB && entry.size > ar.compressed_size(&entry.name)?.saturating_mul(200) {
            return Err("Слишком высокая степень сжатия файла в датапаке.".into());
        }
        let name = entry.name.as_str();
        // Overlays contribute data trees too. Warn conservatively even when
        // a particular overlay is inactive at the current pack version.
        let data = name.strip_prefix("data/").or_else(|| {
            let (prefix, path) = name.split_once("/data/")?;
            meta.overlays.contains(prefix).then_some(path)
        });
        if let Some((_, path)) = data.and_then(|path| path.split_once('/')) {
            content = true;
            if path
                .split('/')
                .any(|part| matches!(part, "worldgen" | "dimension" | "dimension_type"))
            {
                worldgen = true;
            }
        }
        if full {
            names.push(entry.name.clone());
        }
    }
    if !content {
        return Err("В ZIP нет содержимого data/<пространство имён>/. Проверь, что это датапак, а не ресурс-пак.".into());
    }
    for (i, name) in names.iter().enumerate() {
        if i % 64 == 0 {
            (work.stage)(
                "Проверяем содержимое датапака",
                i as u64,
                names.len() as u64,
            );
        }
        ar.stream(name, &mut std::io::sink(), &work.stop)
            .map_err(|_| {
                if work.check().is_err() {
                    "Операция отменена."
                } else {
                    "ZIP датапака повреждён. Скачай его заново."
                }
            })?;
    }
    let sha512 = ar.digest(&work.stop)?;
    let icon = if full {
        None
    } else {
        ar.read("pack.png", 2 * MIB)
            .ok()
            .and_then(|bytes| crate::mods::thumbnail_png(&bytes))
            .map(|png| format!("data:image/png;base64,{}", STANDARD.encode(png)))
    };
    Ok(Inspected {
        icon,
        description: meta.description,
        format: meta.format,
        worldgen,
        sha512,
    })
}

fn no_conflict(
    work: &Work<'_>,
    dir: &Path,
    filename: &str,
    unique_content: Option<(&str, u64)>,
) -> Result<()> {
    if !directory(dir)? {
        return Ok(());
    }
    let key = file_key(filename);
    for (i, item) in fs::read_dir(dir).map_err(disk)?.enumerate() {
        work.check()?;
        if i >= 4096 {
            return Err(MANY.into());
        }
        let entry = item.map_err(disk)?;
        let name = entry.file_name().into_string().map_err(|_| FILENAME)?;
        if file_key(&name) == key {
            return Err(CONFLICT.into());
        }
        if !zip_name(&name) {
            continue;
        }
        let path = entry.path();
        let m = fs::symlink_metadata(&path).map_err(disk)?;
        if linked(&m) {
            return Err(UNSAFE.into());
        }
        let Some((sha512, bytes)) = unique_content else {
            continue;
        };
        if m.is_file()
            && m.len() == bytes
            && digest(work, &path, m.len(), std::io::sink())? == sha512
        {
            return Err(CONFLICT.into());
        }
    }
    Ok(())
}

fn each_world(work: &Work<'_>, check: impl Fn(&Path) -> Result<()>) -> Result<()> {
    for name in scan::names(work.root)? {
        work.check()?;
        let dir = work.root.join("saves").join(name);
        ensure_real(&dir)?;
        scan::check_idle(&dir)?;
        check(&dir)?;
    }
    Ok(())
}

// Paxi may need to download mods. Recheck all affected worlds immediately
// before publication as a save may have been opened during the download.
pub(super) fn check_global(work: &Work<'_>, dest: &Path, sha512: &str, size: u64) -> Result<()> {
    work.check()?;
    let file = dest.file_name().and_then(|f| f.to_str()).ok_or(FILENAME)?;
    if global(work.root).join(file) != dest {
        return Err(CHANGED.into());
    }
    no_conflict(work, &global(work.root), file, Some((sha512, size)))?;
    each_world(work, |dir| {
        no_conflict(work, &dir.join("datapacks"), file, Some((sha512, size)))
    })
}

fn conflicts(work: &Work<'_>, world: Option<&str>, plan: &Plan) -> Result<()> {
    if let Some(name) = world {
        let dir = scan::world(work.root, name)?;
        // The filename, world identity and no-clobber publication are
        // mandatory even when the user wants another byte-identical ZIP.
        let unique = (!plan.manual_copy).then_some((plan.sha512.as_str(), plan.bytes));
        no_conflict(work, &global(work.root), &plan.file, unique)?;
        no_conflict(work, &dir.join("datapacks"), &plan.file, unique)
    } else {
        check_global(work, &plan.dest, &plan.sha512, plan.bytes)
    }
}

pub(super) fn preview(work: &Work<'_>, world: Option<&str>, source: &Path) -> Result<Plan> {
    preview_scoped(work, world, source, &[])
}

// Plan siblings together before publishing any file. Recompute the same
// names on commit so a late new file never redirects a pending install.
pub(super) fn preview_scoped(
    work: &Work<'_>,
    world: Option<&str>,
    source: &Path,
    reserved: &[String],
) -> Result<Plan> {
    let dir = target(work, world, world.is_some())?;
    let save_id = world.map(|_| scan::save_id(dir.parent().ok_or(FOLDER)?)).transpose()?;
    if world.is_none() && (work.p.version != "1.21.1" || work.p.loader != "neoforge") {
        return Err(
            "Для всех миров доступна установка на NeoForge 1.21.1. Выбери отдельный мир.".into(),
        );
    }
    let original = source
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or(FILENAME)?;
    let mut file = normalized_name(original)?;
    if world.is_some() {
        let mut names = crate::visual::ZipNames::default();
        for pending in reserved {
            names.reserve(pending);
        }
        for folder in [&dir, &global(work.root)] {
            if directory(folder)? {
                for (i, entry) in fs::read_dir(folder).map_err(disk)?.enumerate() {
                    work.check()?;
                    if i >= 4096 {
                        return Err(MANY.into());
                    }
                    names.reserve(entry.map_err(disk)?.file_name().to_str().ok_or(FILENAME)?);
                }
            }
        }
        file = names.available(&file)?;
    }
    let bytes = regular(source)?;
    let inspected = inspect(work, source, true)?;
    let mut warnings = Vec::new();
    if original != file {
        warnings.push(format!("Имя файла в сборке — {file}."));
    }
    if inspected.worldgen {
        warnings.push("Датапак меняет генерацию или измерения. Старые чанки сохранятся, а после удаления пакета мир может не загрузиться. Сохрани резервную копию.".into());
    }
    let plan = Plan {
        // A dependency plan always reserves at least the primary filename.
        manual_copy: world.is_some() && reserved.is_empty(),
        save_id,
        dest: dir.join(&file),
        file,
        bytes,
        description: inspected.description,
        format: inspected.format,
        sha512: inspected.sha512,
        warnings,
    };
    conflicts(work, world, &plan)?;
    work.check()?;
    Ok(plan)
}

fn installed(work: &Work<'_>, path: &Path, name: String) -> Result<Item> {
    let bytes = regular(path)?;
    let mut item = Item {
        bytes,
        enabled: !name.to_ascii_lowercase().ends_with(".disabled"),
        file: name,
        ..Item::default()
    };
    let mut warnings = Vec::new();
    if item.file.to_ascii_lowercase().ends_with(".disabled") {
        warnings.push("Отключённый ZIP.".to_string());
    } else if !item.file.ends_with(".zip") {
        warnings.push("Для загрузки в игре нужно расширение .zip в нижнем регистре.".to_string());
    }
    match inspect(work, path, false) {
        Ok(p) => {
            item.sha512 = p.sha512;
            item.icon = p.icon;
            item.format = p.format;
            item.description = p.description;
            if p.worldgen {
                warnings.push("Содержит генерацию мира или измерения.".into());
            }
        }
        Err(e) => {
            work.check()?;
            warnings.push(e);
            // A damaged ZIP can still be removed after the exact file is confirmed.
            item.sha512 = digest(work, path, bytes, std::io::sink())?;
        }
    }
    if !warnings.is_empty() {
        item.warning = Some(warnings.join(" "));
    }
    Ok(item)
}

// Cover local files, disabled ZIPs and expanded packs in every visible save.
// Do not open archives or follow reparse points for a dashboard counter.
pub(super) fn home_count(dir: &Path) -> Result<usize> {
    if !directory(dir)? {
        return Ok(0);
    }
    let mut count = 0;
    for (i, item) in fs::read_dir(dir).map_err(disk)?.enumerate() {
        if i >= 4096 || count >= 1024 {
            return Err(MANY.into());
        }
        let item = item.map_err(disk)?;
        let name = item.file_name();
        let Some(file) = name.to_str().filter(|f| safe_part(f)) else {
            continue;
        };
        let kind = item.file_type().map_err(disk)?;
        if (kind.is_file() && zip_name(file))
            || (kind.is_dir()
                && directory(&item.path())?
                && fs::symlink_metadata(item.path().join("pack.mcmeta"))
                    .is_ok_and(|f| f.is_file() && !linked(&f)))
        {
            count += 1;
        }
    }
    Ok(count)
}

pub(super) fn list(work: &Work<'_>, world: Option<&str>) -> Result<Vec<Item>> {
    let dir = target(work, world, false)?;
    let mut rows = Vec::new();
    let mut budget = 8 * 1024 * 1024;
    let origins = crate::mods::api::datapacks::Origins::open(work.data);
    if !directory(&dir)? {
        return Ok(rows);
    }
    for (i, item) in fs::read_dir(&dir).map_err(disk)?.enumerate() {
        work.check()?;
        if i >= 4096 || rows.len() >= 1024 {
            return Err(MANY.into());
        }
        let path = item.map_err(disk)?.path();
        let Some(file) = path
            .file_name()
            .and_then(|f| f.to_str())
            .filter(|f| safe_part(f))
        else {
            continue;
        };
        let m = fs::symlink_metadata(&path).map_err(disk)?;
        let mut row = Item {
            file: file.to_owned(),
            enabled: !file.to_ascii_lowercase().ends_with(".disabled"),
            ..Item::default()
        };
        if linked(&m) {
            row.warning = Some("Ссылка. Изменения недоступны.".into());
        } else if m.is_dir() {
            let meta = path.join("pack.mcmeta");
            if !fs::symlink_metadata(&meta).is_ok_and(|f| f.is_file() && !linked(&f)) {
                continue;
            }
            row.warning = Some("Распакованная папка. Управление доступно только для ZIP.".into());
        } else if m.is_file() && zip_name(file) {
            (work.stage)("Читаем список датапаков", i as u64, 0);
            match installed(work, &path, file.to_owned()) {
                Ok(found) => row = found,
                Err(e) => {
                    work.check()?;
                    row.warning = Some(e);
                }
            }
        } else {
            continue;
        }
        row.icon = row.icon.filter(|s| {
            if s.len() > budget {
                return false;
            }
            budget -= s.len();
            true
        });
        if !row.sha512.is_empty() {
            if let Some((project, version)) = origins.as_ref().and_then(|db| db.get(&row.sha512)) {
                row.project = Some(project);
                row.version_id = Some(version.clone());
                row.version = Some(version);
            }
        }
        rows.push(row);
    }
    rows.sort_by_cached_key(|row| archive::key(&row.file));
    work.check()?;
    Ok(rows)
}

pub(super) fn install(work: &Work<'_>, world: &str, source: &Path, plan: &Plan) -> Result<()> {
    let dir = target(work, Some(world), true)?;
    let save = dir.parent().ok_or(FOLDER)?;
    let _idle = scan::hold_idle(save)?;
    if !safe_part(&plan.file) || dir.join(&plan.file) != plan.dest
        || Some(scan::save_id(save)?) != plan.save_id
    {
        return Err(CHANGED.into());
    }
    conflicts(work, Some(world), plan)?;
    ensure_real(&dir)?;
    // Never recreate a vanished save or its parents.
    if !directory(&dir)? {
        fs::create_dir(&dir).map_err(disk)?;
    }
    ensure_real(&dir)?;
    let mut temp = tempfile::Builder::new()
        .prefix(".bh-pack-")
        .suffix(".part")
        .tempfile_in(&dir)
        .map_err(disk)?;
    (work.stage)("Копируем датапак", 0, 1);
    if digest(work, source, plan.bytes, temp.as_file_mut())? != plan.sha512 {
        return Err(CHANGED.into());
    }
    temp.as_file().sync_all().map_err(disk)?;
    target(work, Some(world), true)?;
    conflicts(work, Some(world), plan)?;
    ensure_real(&plan.dest)?;
    work.check()?;
    if Some(scan::save_id(save)?) != plan.save_id {
        return Err(CHANGED.into());
    }
    temp.persist_noclobber(&plan.dest).map_err(|e| {
        if e.error.kind() == std::io::ErrorKind::AlreadyExists {
            CONFLICT.to_owned()
        } else {
            disk(e.error)
        }
    })?;
    Ok(())
}

pub(super) fn check_removal(
    work: &Work<'_>,
    world: Option<&str>,
    filename: &str,
    sha512: &str,
) -> Result<PathBuf> {
    if !safe_part(filename) || !zip_name(filename) || sha512.len() != 128 {
        return Err(CHANGED.into());
    }
    let dir = target(work, world, true)?;
    let path = dir.join(filename);
    // Compare the actual directory spelling as well as the hash. Windows
    // short names and case aliases must not grant an extra removal handle.
    if !fs::read_dir(&dir)
        .map_err(disk)?
        .any(|entry| entry.is_ok_and(|e| e.file_name() == filename))
    {
        return Err(CHANGED.into());
    }
    let size = regular(&path)?;
    if digest(work, &path, size, std::io::sink())? != sha512 {
        return Err(CHANGED.into());
    }
    work.check()?;
    Ok(path)
}

pub(super) fn remove(
    work: &Work<'_>,
    world: Option<&str>,
    filename: &str,
    sha512: &str,
) -> Result<()> {
    // The optional snapshot precedes this operation. Recheck the exact
    // file after it completes, even if a preliminary check already passed.
    let path = check_removal(work, world, filename, sha512)?;
    let trash = work
        .root
        .join(".bh/datapack-trash")
        .join(Uuid::new_v4().simple().to_string());
    ensure_real(&trash)?;
    fs::create_dir_all(trash.parent().ok_or(FOLDER)?).map_err(disk)?;
    fs::create_dir(&trash).map_err(disk)?;
    let result = (|| {
        ensure_real(&trash)?;
        target(work, world, true)?;
        ensure_real(&path)?;
        work.check()?;
        fs::rename(&path, trash.join(filename)).map_err(disk)
    })();
    if result.is_err() {
        let _ = fs::remove_dir(&trash);
    }
    result
}

// Validate the whole selection before moving the first file. The no-clobber
// primitive is shared with the mod journal. A late destination collision,
// cancellation or changed file reverses only this operation's completed moves.
pub(super) fn edit(
    work: &Work<'_>,
    world: Option<&str>,
    mode: crate::visual::Edit,
    files: Vec<super::PackTarget>,
) -> Result<()> {
    use crate::{mods::journal::move_new, visual::Edit};
    if !(1..=1024).contains(&files.len()) {
        return Err(MANY.into());
    }
    let dir = target(work, world, true)?;
    let trash = work
        .root
        .join(".bh/datapack-trash")
        .join(Uuid::new_v4().simple().to_string());
    let mut keys = std::collections::BTreeSet::new();
    let mut steps = vec![];
    for t in files {
        if !keys.insert(archive::key(&t.file)) {
            return Err(CHANGED.into());
        }
        let source = check_removal(work, world, &t.file, &t.sha512)?;
        let disabled = t.file.to_ascii_lowercase().ends_with(".disabled");
        let dest = match mode {
            Edit::Remove => trash.join(&t.file),
            Edit::Enable if disabled => {
                let name = normalized_name(&t.file[..t.file.len() - ".disabled".len()])?;
                if inspect(work, &source, true)?.sha512 != t.sha512 {
                    return Err(CHANGED.into());
                }
                dir.join(name)
            }
            Edit::Disable if !disabled => {
                let name = format!("{}.disabled", t.file);
                if !safe_part(&name) {
                    return Err(FILENAME.into());
                }
                dir.join(name)
            }
            _ => continue,
        };
        ensure_real(&dest)?;
        if dest.try_exists().map_err(disk)? {
            return Err(CONFLICT.into());
        }
        steps.push((source, dest, t));
    }
    if mode == Edit::Remove {
        ensure_real(&trash)?;
        fs::create_dir_all(trash.parent().ok_or(FOLDER)?).map_err(disk)?;
        fs::create_dir(&trash).map_err(disk)?;
    }
    for (i, (source, dest, t)) in steps.iter().enumerate() {
        let result = (|| {
            check_removal(work, world, &t.file, &t.sha512)?;
            ensure_real(dest)?;
            move_new(source, dest).map_err(disk)
        })();
        if let Err(e) = result {
            let mut failed = false;
            for (prev, next, _) in steps[..i].iter().rev() {
                if ensure_real(prev).is_err()
                    || regular(next).is_err()
                    || move_new(next, prev).is_err()
                {
                    failed = true;
                }
            }
            if mode == Edit::Remove {
                let _ = fs::remove_dir(&trash);
            }
            if failed {
                return Err(format!("{e} Не все файлы удалось вернуть. Проверь папку датапаков и .bh/datapack-trash."));
            }
            return Err(e);
        }
    }
    Ok(())
}
