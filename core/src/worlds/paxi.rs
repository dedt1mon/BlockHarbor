//! Build-wide datapacks for the supported NeoForge target only. The client
//! supplies neither mod identifiers nor URLs. Existing JARs are never replaced.
//! The checked ZIP and just the missing provider JARs share one commit point.
mod author;
mod journal;
#[cfg(test)]
mod tests;

use super::Work;
use crate::{
    disk, ensure_real, linked, mods::jar, packs::download, profiles::one_link, safe_part, Result,
};
use sha2::{Digest, Sha512};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};

const BASE: &str = "config/paxi/datapacks";
const PREFIX: &str = "1.21.1-NeoForge-";
const CHANGED: &str = "Моды или настройки Paxi изменились. Проверь датапак ещё раз.";
const UNSAFE: &str = "Допустимы только обычные файлы без ссылок в папке сборки.";
const UNSUPPORTED: &str = "Установка во все миры доступна для Minecraft 1.21.1 с NeoForge. Для других сборок выбери один мир.";
const MAX_JAR: u64 = 512 * 1024 * 1024;

#[derive(Clone, Copy, Debug)]
struct Release {
    id: &'static str,
    title: &'static str,
    version: &'static str,
    name: &'static str,
    url: &'static str,
    size: u64,
    hash: &'static str,
}

// Verified BlockHarbor 3.x paxi_catalog.json. Install the API first.
const RELEASES: [Release; 2] = [
    Release {
        id: "yungsapi",
        title: "YUNG’s API",
        version: "1.21.1-NeoForge-5.1.9",
        name: "YungsApi-1.21.1-NeoForge-5.1.9.jar",
        url: "https://cdn.modrinth.com/data/Ua7DFN59/versions/2prKITKh/YungsApi-1.21.1-NeoForge-5.1.9.jar",
        size: 413763,
        hash: "7e3cf0b429e8a1c51dca094c2d8eabf12245bb42cbcd8b6e3e54959f931bef93201b81a08d200b417059aaa438e8eb445c3978a09568597bfb588199b7775967",
    },
    Release {
        id: "paxi",
        title: "Paxi",
        version: "1.21.1-NeoForge-5.1.3",
        name: "Paxi-1.21.1-NeoForge-5.1.3.jar",
        url: "https://cdn.modrinth.com/data/CU0PAyzb/versions/CLZfFbCx/Paxi-1.21.1-NeoForge-5.1.3.jar",
        size: 102980,
        hash: "ed6a33eb9a4ac6ce4dd0cd03a45aba6068536121ab89cd4040d8c53964d59a7a8ceaee2f3bae13a3df3813eaf8d4fc4f82883e28ac4577b53aa26b750a181699",
    },
];

#[derive(Debug, Clone, PartialEq, Eq)]
struct Installed {
    filename: String,
    version: String,
    sha512: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Plan {
    profile: String,
    loader_version: Option<String>,
    existing: BTreeMap<&'static str, Installed>,
    authors: author::Sources,
}

impl Plan {
    fn missing(&self) -> impl Iterator<Item = &'static Release> + '_ {
        RELEASES
            .iter()
            .filter(|r| !self.existing.contains_key(r.id))
    }
    pub(super) fn required(&self) -> Vec<String> {
        self.missing()
            .map(|r| format!("{} {}", r.title, r.version.trim_start_matches(PREFIX)))
            .collect()
    }
    fn api_version(&self) -> &str {
        self.existing
            .get("yungsapi")
            .map_or(RELEASES[0].version, |item| item.version.as_str())
    }
}

fn support(work: &Work<'_>) -> Result<()> {
    work.check()?;
    if work.p.version != "1.21.1" || work.p.loader != "neoforge" {
        return Err(UNSUPPORTED.into());
    }
    if work
        .p
        .loader_version
        .as_ref()
        .is_some_and(|v| !v.starts_with("21.1."))
    {
        return Err("Для общих датапаков проверь версию NeoForge. Нужна ветка 21.1.".into());
    }
    Ok(())
}

fn file_info(path: &Path) -> Result<Option<fs::Metadata>> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_file() && !linked(&m) && one_link(path, &m) => Ok(Some(m)),
        Ok(_) => Err(UNSAFE.into()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(disk(e)),
    }
}

fn hash(path: &Path, stop: &AtomicBool) -> Result<String> {
    let info = file_info(path)?.ok_or(CHANGED)?;
    if info.len() > MAX_JAR {
        return Err("Файл слишком большой.".into());
    }
    let mut f = File::open(path).map_err(disk)?;
    let mut buf = vec![0; 128 * 1024];
    let mut digest = Sha512::new();
    let mut total = 0;
    loop {
        if stop.load(Ordering::Acquire) {
            return Err("Установка датапака отменена.".into());
        }
        let n = f.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        total += n as u64;
        if total > info.len() {
            return Err(CHANGED.into());
        }
        digest.update(&buf[..n]);
    }
    if total != info.len() {
        return Err(CHANGED.into());
    }
    Ok(hex::encode(digest.finalize()))
}

fn check_component(component: &Release, meta: &jar::Meta) -> Result<()> {
    let valid = match component.id {
        "paxi" => meta.version == component.version,
        "yungsapi" => meta
            .version
            .strip_prefix("1.21.1-NeoForge-5.1.")
            .is_some_and(|patch| {
                patch.bytes().all(|b| b.is_ascii_digit())
                    && patch.parse::<u32>().is_ok_and(|n| n >= 4)
            }),
        _ => false,
    };
    if !valid || meta.loader != "neoforge" || meta.embedded {
        let wanted = if component.id == "paxi" {
            "Paxi 5.1.3"
        } else {
            "YUNG’s API 5.1.4 или новее в ветке 5.1"
        };
        return Err(format!(
            "Для NeoForge 1.21.1 требуется {wanted}. Проверь установленный мод в разделе «Моды»."
        ));
    }
    Ok(())
}

fn check_rules(plan: &Plan, meta: &jar::Meta) -> Result<()> {
    for d in meta
        .deps
        .iter()
        .filter(|d| d.kind == "required" || d.kind == "incompatible")
    {
        let matched = |v: &str| jar::matches(v, &d.range);
        let result = match d.id.as_str() {
            "minecraft" => matched("1.21.1"),
            "neoforge" => {
                if let Some(pin) = &plan.loader_version {
                    matched(pin)
                } else {
                    let baseline = matched("21.1.0");
                    if baseline == matched("21.1.999999999") {
                        baseline
                    } else {
                        None
                    }
                }
            }
            "yungsapi" | "paxi" => {
                let ver = if d.id == "yungsapi" {
                    plan.api_version()
                } else {
                    RELEASES[1].version
                };
                jar::matches(ver.trim_start_matches(PREFIX), &d.range.replace(PREFIX, ""))
            }
            _ if d.kind == "incompatible" => continue,
            _ => None,
        };
        if result != Some(d.kind == "required") {
            return Err(format!(
                "Проверь совместимость {} с {} {} в разделе «Моды».",
                meta.name, d.id, d.range
            ));
        }
    }
    Ok(())
}

pub(super) fn preview(work: &Work<'_>) -> Result<Plan> {
    support(work)?;
    let authors = author::read(work)?;
    let mut plan = Plan {
        profile: work.p.id.clone(),
        loader_version: work.p.loader_version.clone(),
        existing: BTreeMap::new(),
        authors,
    };
    let mut components = vec![];
    let mut names = BTreeSet::new();
    let dir = work.root.join("mods");
    ensure_real(&dir)?;
    if dir.try_exists().map_err(disk)? {
        for (i, item) in fs::read_dir(dir).map_err(disk)?.enumerate() {
            work.check()?;
            if i >= 4096 {
                return Err("В папке mods слишком много файлов для проверки Paxi.".into());
            }
            let item = item.map_err(disk)?;
            let filename = item.file_name().into_string().map_err(|_| UNSAFE)?;
            let key = filename.to_ascii_lowercase();
            let disabled = key.ends_with(".jar.disabled");
            if !disabled && !key.ends_with(".jar") {
                continue;
            }
            if !safe_part(&filename) {
                return Err(UNSAFE.into());
            }
            let path = item.path();
            file_info(&path)?.ok_or(CHANGED)?;
            names.insert(key.clone());
            let rows = match jar::inspect(&path, "neoforge") {
                Ok(rows) => rows,
                Err(_) if key.starts_with("paxi") || key.starts_with("yungsapi") => {
                    return Err(format!(
                        "Не удалось проверить {filename}. Проверь файл в разделе «Моды»."
                    ));
                }
                Err(_) => continue,
            };
            for mut meta in rows {
                let Some(component) = RELEASES.iter().find(|r| r.id == meta.id) else {
                    // Adding the API must also respect versions requested by
                    // the other enabled NeoForge mods already in this build.
                    if !disabled && meta.loader == "neoforge" {
                        meta.deps.retain(|d| RELEASES.iter().any(|r| r.id == d.id));
                        if !meta.deps.is_empty() {
                            components.push(meta);
                        }
                    }
                    continue;
                };
                if plan.existing.contains_key(component.id) {
                    return Err(format!(
                        "В сборке несколько копий {}. Убери дубликаты в разделе «Моды».",
                        component.title
                    ));
                }
                if disabled {
                    return Err(format!(
                        "{} отключён. Включи его в разделе «Моды».",
                        component.title
                    ));
                }
                check_component(component, &meta)?;
                plan.existing.insert(
                    component.id,
                    Installed {
                        filename: filename.clone(),
                        version: meta.version.clone(),
                        sha512: hash(&path, &work.stop)?,
                    },
                );
                components.push(meta);
            }
        }
    }
    for component in plan.missing() {
        let key = component.name.to_ascii_lowercase();
        if names.contains(&key) || names.contains(&format!("{key}.disabled")) {
            return Err(format!(
                "Имя файла {} уже занято. Проверь папку mods.",
                component.name
            ));
        }
    }
    for meta in components {
        check_rules(&plan, &meta)?;
    }
    work.check()?;
    Ok(plan)
}

pub(super) fn check_dest(work: &Work<'_>, dest: &Path, sha512: &str, size: u64) -> Result<()> {
    support(work)?;
    author::read(work)?
        .check(work, dest, sha512, size)
        .map(|_| ())
}

pub(super) fn recover(root: &Path) -> Result<()> {
    journal::recover(root)
}

fn stage_components(work: &Work<'_>, plan: &Plan, stage: &Path) -> Result<Vec<journal::Item>> {
    let mut rows = Vec::new();
    if plan.missing().next().is_none() {
        return Ok(rows);
    }
    let net = download::Downloader::new(work.data, work.mode, work.stop.clone())?;
    for component in plan.missing() {
        work.check()?;
        (work.stage)(
            &format!("Проверяем {}", component.title),
            rows.len() as u64,
            plan.missing().count() as u64,
        );
        let file = net.fetch_named(
            &[component.url.into()],
            component.hash,
            component.size,
            &work.history,
            std::path::Path::new(component.name),
        )?;
        let local = stage.join(component.name);
        download::materialize(&file, &local, component.hash, component.size, &work.stop)?;
        let rows_in_jar = jar::inspect(&local, "neoforge")?;
        let mut found = rows_in_jar.iter().filter(|m| m.id == component.id);
        let meta = found.next().ok_or(CHANGED)?;
        if found.next().is_some() || meta.version != component.version {
            return Err(CHANGED.into());
        }
        check_component(component, meta)?;
        check_rules(plan, meta)?;
        rows.push(journal::Item::new(&local, component.hash)?);
    }
    Ok(rows)
}

pub(super) fn install(
    work: &Work<'_>,
    plan: &Plan,
    staged_zip: &Path,
    dest: &Path,
    sha512: &str,
) -> Result<()> {
    support(work)?;
    recover(work.root)?;
    if &preview(work)? != plan {
        return Err(CHANGED.into());
    }
    let size = file_info(staged_zip)?.ok_or(CHANGED)?.len();
    if !(1..=MAX_JAR).contains(&size) {
        return Err(CHANGED.into());
    }
    let filename = plan.authors.check(work, dest, sha512, size)?;
    let bh = work.root.join(".bh");
    ensure_real(&bh)?;
    fs::create_dir_all(&bh).map_err(disk)?;
    ensure_real(&bh)?;
    let tmp = tempfile::Builder::new()
        .prefix("paxi-stage-")
        .tempdir_in(&bh)
        .map_err(disk)?;
    let mut files = stage_components(work, plan, tmp.path())?;
    let local = tmp.path().join(filename);
    download::materialize(staged_zip, &local, sha512, size, &work.stop)?;
    files.push(journal::Item::new(&local, sha512)?);
    // Re-check the on-disk JARs and custom author config after the network
    // phase, immediately before the first change in the live directories.
    if &preview(work)? != plan {
        return Err(CHANGED.into());
    }
    plan.authors.check(work, dest, sha512, size)?;
    super::datapacks::check_global(work, dest, sha512, size)?;
    journal::apply(work, tmp.path(), files)
}
