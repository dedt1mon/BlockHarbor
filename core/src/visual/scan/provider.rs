//! Detect installed providers by their active, client-compatible primary
//! descriptors. A JAR's filename is neither needed nor sufficient.
use super::{cache::Cache, Work};
use crate::{disk, ensure_real, linked, mods::jar, profiles::Profile, safe_part, Result};
use std::fs;
use std::io::Read;
use std::path::Path;

fn optifine(path: &Path) -> Option<String> {
    // Older Forge OptiFine builds ship as a tweaker or transformation
    // service and may have no conventional mod descriptor.
    let mut archive = jar::open_jar(path).ok()?;
    if ![
        "optifine/OptiFineTransformationService.class",
        "optifine/OptiFineForgeTweaker.class",
    ]
    .iter()
    .any(|name| archive.index_for_name(name).is_some())
    {
        return None;
    }
    let opts = zip::read::ZipReadOptions::new().enforce_header_consistency(true);
    let manifest = archive
        .by_name_with_options("META-INF/MANIFEST.MF", opts)
        .ok()?;
    if !manifest.is_file() || manifest.size() > 128 * 1024 {
        return None;
    }
    let size = manifest.size();
    let mut raw = String::new();
    manifest.take(size + 1).read_to_string(&mut raw).ok()?;
    if raw.len() as u64 != size {
        return None;
    }
    raw.lines()
        .take_while(|line| !line.is_empty())
        .any(|line| {
            line.split_once(':').is_some_and(|(key, value)| {
                (key.eq_ignore_ascii_case("Main-Class") && value.trim() == "optifine.Installer")
                    || (key.eq_ignore_ascii_case("TweakClass")
                        && value.trim() == "optifine.OptiFineForgeTweaker")
            })
        })
        .then(|| "OptiFine".into())
}

fn detect(path: &Path, p: &Profile) -> Option<String> {
    let descriptor = jar::inspect(path, &p.loader);
    if let Ok(entries) = descriptor {
        return entries
            .iter()
            .filter(|m| {
                !m.embedded
                    && m.side != "server"
                    && m.loader == p.loader
                    && !m.deps.iter().any(|dep| {
                        dep.id == "minecraft"
                            && dep.kind == "required"
                            && jar::matches(&p.version, &dep.range) == Some(false)
                    })
            })
            .find_map(|m| match m.id.to_ascii_lowercase().as_str() {
                "iris" => Some("Iris".into()),
                "oculus" => Some("Oculus".into()),
                "optifine" => Some("OptiFine".into()),
                _ => None,
            });
    }
    if p.loader == "forge" {
        optifine(path)
    } else {
        None
    }
}

pub(in crate::visual) fn shader_mod(work: &Work<'_>) -> Result<Option<String>> {
    work.check()?;
    if work.p.loader == "vanilla" {
        return Ok(None);
    }
    let dir = work.root.join("mods");
    ensure_real(&dir)?;
    if !dir.try_exists().map_err(disk)? {
        return Ok(None);
    }
    let mut entries = vec![];
    for (i, entry) in fs::read_dir(&dir).map_err(disk)?.enumerate() {
        work.check()?;
        if i >= 16384 || entries.len() >= 4096 {
            return Err("Слишком много объектов в папке mods.".into());
        }
        let entry = entry.map_err(disk)?;
        let Ok(name) = entry.file_name().into_string() else {
            continue;
        };
        if !name.to_ascii_lowercase().ends_with(".jar") || !safe_part(&name) {
            continue;
        }
        let Ok(meta) = fs::symlink_metadata(entry.path()) else {
            continue;
        };
        if !meta.is_file() || linked(&meta) {
            continue;
        }
        entries.push(name);
    }
    entries.sort_unstable();
    let mut cache = Cache::open(work.data, work.p, "shader-mod")?;
    let mut found = None;
    for name in entries {
        work.check()?;
        let path = dir.join(&name);
        let Ok(choice) = cache.get(&path, &name, || Ok(detect(&path, work.p))) else {
            continue;
        };
        if found.is_none() && matches!(choice.as_deref(), Some("Iris" | "Oculus" | "OptiFine")) {
            found = choice;
        }
    }
    work.check()?;
    cache.flush()?;
    Ok(found)
}
