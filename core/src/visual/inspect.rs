//! Client resource packs and shader packs. Nothing from either archive is
//! extracted or evaluated. All checks use the same validated ZIP handle.
mod resource;
pub(crate) use resource::target as resource_version;

#[cfg(test)]
mod tests;

use super::Kind;
use crate::{
    disk, ensure_real, linked, mods,
    packs::archive::{self, Archive, Entry},
    profiles::one_link,
    Result,
};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde::{Deserialize, Serialize};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub(super) struct Info {
    pub description: String,
    pub format: String,
    pub icon: Option<String>,
    pub warnings: Vec<String>,
}

const MIB: u64 = 1024 * 1024;
const MAX_ENTRIES: usize = 40_000;
const MAX_SIZE: u64 = 2048 * MIB;
const MAX_FILE: u64 = 512 * MIB;
const MAX_META: u64 = 512 * 1024;
const MAX_ICON: u64 = 2 * MIB;
const LIMIT: &str =
    "Пак слишком большой. Допускаются до 40 000 записей, 2 ГиБ после распаковки и 512 МиБ на файл.";
const UNSAFE: &str = "В паке есть ссылка, недопустимое имя файла или специальный объект.";
const WRONG: &str = "Это мод или сборка Minecraft. Выбери ZIP ресурс-пака или шейдера.";
const EXEC: &str = "В паке обнаружен исполняемый файл или скрипт. Установка остановлена.";
const INVALID: &str = "ZIP повреждён или имеет неподдерживаемый формат.";
const CANCELLED: &str = "Операция отменена.";

fn check(stop: &AtomicBool) -> Result<()> {
    if stop.load(Ordering::Acquire) {
        Err(CANCELLED.into())
    } else {
        Ok(())
    }
}

fn archive_error(e: String) -> String {
    e.replace("Архив сборки", "ZIP")
        .replace("архиве сборки", "ZIP")
        .replace("В сборке повторяются", "В ZIP повторяются")
        .replace("архива сборки", "ZIP")
}

fn safe_content(path: &str) -> Result<()> {
    let name = path.to_ascii_lowercase();
    if matches!(
        name.as_str(),
        "modrinth.index.json"
            | "fabric.mod.json"
            | "quilt.mod.json"
            | "meta-inf/mods.toml"
            | "meta-inf/neoforge.mods.toml"
            | "mcmod.info"
    ) {
        return Err(WRONG.into());
    }
    let file = name.strip_suffix(".disabled").unwrap_or(&name);
    let ext = file.rsplit_once('.').map(|(_, e)| e).unwrap_or_default();
    // .csh is a compute shader in this context. Never evaluate pack contents.
    const BLOCKED: &[&str] = &[
        "exe", "com", "scr", "msi", "msp", "mst", "msix", "appx", "pif", "dll", "ocx", "sys",
        "cpl", "drv", "efi", "jar", "class", "war", "ear", "jnlp", "java", "so", "dylib", "app",
        "apk", "deb", "rpm", "bat", "cmd", "ps1", "ps1xml", "psm1", "psd1", "psc1", "pssc", "vbs",
        "vbe", "js", "jse", "mjs", "ws", "wsf", "wsc", "wsh", "hta", "reg", "inf", "sct", "scf",
        "url", "lnk", "chm", "msc", "gadget", "sh", "bash", "zsh", "fish", "command", "desktop",
        "py", "pyc", "pyw", "pl", "rb", "php", "wasm", "docm", "dotm", "xlsm", "xltm", "xlam",
        "xll", "pptm", "ppsm", "potm", "ppam", "vba", "vb", "xsl",
    ];
    if BLOCKED.contains(&ext) {
        return Err(EXEC.into());
    }
    Ok(())
}

#[derive(Default)]
struct Contents {
    bytes: u64,
    meta: bool,
    nested_meta: bool,
    icon: bool,
    assets: bool,
    custom_models: bool,
    data: bool,
    shaders: bool,
    shader_source: bool,
    nested_shaders: bool,
}

impl Contents {
    fn inspect(entries: &[Entry], stop: &AtomicBool) -> Result<Self> {
        if entries.len() > MAX_ENTRIES {
            return Err(LIMIT.into());
        }
        let mut found = Self::default();
        for entry in entries {
            check(stop)?;
            let name = entry.name.as_str();
            safe_content(name)?;
            if entry.size > MAX_FILE {
                return Err(LIMIT.into());
            }
            found.bytes += entry.size;
            if found.bytes > MAX_SIZE {
                return Err(LIMIT.into());
            }
            match name {
                "pack.mcmeta" => found.meta = true,
                "pack.png" if entry.size <= MAX_ICON => found.icon = true,
                _ if name.ends_with("/pack.mcmeta") => found.nested_meta = true,
                _ if name.starts_with("shaders/") && entry.size > 0 => {
                    found.shaders = true;
                    let ext = name.rsplit_once('.').map(|(_, e)| e).unwrap_or_default();
                    found.shader_source |= matches!(
                        ext,
                        "fsh"
                            | "vsh"
                            | "csh"
                            | "gsh"
                            | "glsl"
                            | "tcs"
                            | "tes"
                            | "frag"
                            | "vert"
                            | "comp"
                            | "spv"
                    );
                }
                _ => {
                    found.assets |= name.starts_with("assets/") || name.contains("/assets/");
                    // Modrinth may not declare CEM as a hard dependency.
                    // The same layout can appear under version overlays.
                    found.custom_models |= (name.starts_with("assets/minecraft/optifine/cem/")
                        || name.contains("/assets/minecraft/optifine/cem/"))
                        && (name.ends_with(".jem") || name.ends_with(".jpm"));
                    found.data |= name.starts_with("data/") || name.contains("/data/");
                    found.nested_shaders |= name.contains("/shaders/");
                }
            }
        }
        Ok(found)
    }

    fn info(
        &self,
        kind: Kind,
        game: &str,
        mut read: impl FnMut(&str, u64) -> Result<Vec<u8>>,
    ) -> Result<Info> {
        let mut info = match kind {
            Kind::Resource => {
                if !self.meta {
                    if self.shaders {
                        return Err("Это похоже на шейдер. Выбери раздел «Шейдеры».".into());
                    }
                    if self.nested_meta {
                        return Err("pack.mcmeta лежит во вложенной папке. В корне ZIP должен быть сам pack.mcmeta.".into());
                    }
                    return Err("В корне ресурс-пака нужен pack.mcmeta.".into());
                }
                if !self.assets && self.data {
                    return Err("Обнаружена папка data без ресурсов. Датапаки устанавливаются в разделе «Миры».".into());
                }
                if !self.assets && self.shaders {
                    return Err(
                        "Шейдер с папкой shaders в корне устанавливается в разделе «Шейдеры»."
                            .into(),
                    );
                }
                let raw = read("pack.mcmeta", MAX_META).map_err(|_| {
                    "Не удалось прочитать pack.mcmeta. Допускается файл до 512 КиБ."
                })?;
                let mut metadata = resource::parse(&raw, game)?;
                if !self.assets {
                    metadata.warnings.push("В паке нет папки assets. Проверь, что он подходит для Minecraft Java Edition.".into());
                }
                if self.custom_models {
                    metadata.warnings.push("Для моделей CEM нужна поддержка OptiFine или моды Entity Model Features и Entity Texture Features.".into());
                }
                metadata
            }
            Kind::Shader => {
                if !self.shaders {
                    if self.meta && self.assets {
                        return Err("Это похоже на ресурс-пак. Для шейдера нужна папка shaders в корне ZIP.".into());
                    }
                    if self.nested_shaders {
                        return Err("Папка shaders вложена слишком глубоко. Выбери ZIP с папкой shaders в корне.".into());
                    }
                    return Err("В корне ZIP шейдера нужна непустая папка shaders.".into());
                }
                let mut metadata = Info::default();
                if !self.shader_source {
                    metadata.warnings.push(
                        "В shaders нет знакомых файлов шейдера. Проверь содержимое пакета.".into(),
                    );
                }
                metadata
            }
        };
        if self.icon {
            info.icon = read("pack.png", MAX_ICON)
                .ok()
                .and_then(|v| mods::thumbnail_png(&v))
                .map(|png| format!("data:image/png;base64,{}", STANDARD.encode(png)));
        }
        Ok(info)
    }
}

pub(super) fn zip(path: &Path, kind: Kind, game: &str, stop: &AtomicBool) -> Result<Info> {
    check(stop)?;
    let mut ar = Archive::open_with_stop(path, stop).map_err(archive_error)?;
    let contents = Contents::inspect(ar.entries(), stop)?;
    let info = contents.info(kind, game, |name, limit| ar.read(name, limit))?;
    // stream() bounds each decompressed entry and checks its CRC at EOF.
    // Do this even for textures that the launcher itself never interprets.
    let names: Vec<_> = ar.entries().iter().map(|e| e.name.clone()).collect();
    for name in names {
        check(stop)?;
        if ar.stream(&name, &mut io::sink(), stop).is_err() {
            check(stop)?;
            return Err(INVALID.into());
        }
    }
    check(stop)?;
    Ok(info)
}

fn regular(path: &Path) -> Result<u64> {
    ensure_real(path)?;
    let meta = fs::symlink_metadata(path).map_err(disk)?;
    if linked(&meta) || !meta.is_file() || !one_link(path, &meta) {
        return Err(UNSAFE.into());
    }
    Ok(meta.len())
}

fn read_local(path: &Path, limit: u64) -> Result<Vec<u8>> {
    let size = regular(path)?;
    if size > limit {
        return Err(LIMIT.into());
    }
    let mut data = Vec::with_capacity(size as usize);
    File::open(path)
        .map_err(disk)?
        .take(size + 1)
        .read_to_end(&mut data)
        .map_err(disk)?;
    if data.len() as u64 != size {
        return Err("Содержимое пака изменилось.".into());
    }
    Ok(data)
}

// Expanded packs are read-only. Inspect only regular files in this tree;
// neither follow links nor hash arbitrary directory contents on every read.
pub(super) fn folder(
    path: &Path,
    kind: Kind,
    game: &str,
    stop: &AtomicBool,
) -> Result<(Info, u64)> {
    check(stop)?;
    let mut todo = vec![path.to_owned()];
    let mut entries = Vec::new();
    let mut visited = 0usize;
    while let Some(dir) = todo.pop() {
        check(stop)?;
        ensure_real(&dir)?;
        if !fs::symlink_metadata(&dir).map_err(disk)?.is_dir() {
            return Err(UNSAFE.into());
        }
        for entry in fs::read_dir(dir).map_err(disk)? {
            check(stop)?;
            visited += 1;
            if visited > MAX_ENTRIES {
                return Err(LIMIT.into());
            }
            let src = entry.map_err(disk)?.path();
            let rel = src
                .strip_prefix(path)
                .ok()
                .and_then(Path::to_str)
                .ok_or(UNSAFE)?;
            #[cfg(windows)]
            let rel = rel.replace('\\', "/");
            #[cfg(windows)]
            let rel = rel.as_str();
            archive::validate(rel).map_err(|_| UNSAFE)?;
            let meta = fs::symlink_metadata(&src).map_err(disk)?;
            if linked(&meta) {
                return Err(UNSAFE.into());
            }
            if meta.is_dir() {
                todo.push(src);
            } else if meta.is_file() && one_link(&src, &meta) {
                entries.push(Entry {
                    name: rel.to_string(),
                    size: meta.len(),
                });
            } else {
                return Err(UNSAFE.into());
            }
        }
    }
    archive::validate_files(entries.iter().map(|e| e.name.as_str())).map_err(archive_error)?;
    let contents = Contents::inspect(&entries, stop)?;
    let info = contents.info(kind, game, |name, limit| {
        read_local(&path.join(name), limit)
    })?;
    check(stop)?;
    Ok((info, contents.bytes))
}
