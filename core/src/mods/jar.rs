//! Inspect only descriptors and explicitly declared children. Never extract paths,
//! invoke Java, or process arbitrary binary members of a mod on disk.
mod descriptors;
pub(super) mod icon;
mod ranges;

use crate::{archives, disk, Result};
use serde::{Deserialize, Serialize};
use std::fs::File;
use std::io::{BufReader, Cursor, Read, Seek, SeekFrom};
use std::path::Path;
use zip::{
    read::{ArchiveOffset, Config},
    ZipArchive,
};

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub(crate) struct Meta {
    pub id: String,
    pub name: String,
    pub version: String,
    pub loader: String,
    pub side: String,
    /// Bundled module or provided alias, not a separately installed mod.
    pub embedded: bool,
    pub deps: Vec<Dep>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub(crate) struct Dep {
    pub id: String,
    pub range: String,
    pub kind: String,
}

pub(crate) fn matches(version: &str, range: &str) -> Option<bool> {
    ranges::matches(version, range)
}

pub(super) fn thumbnail_png(input: &[u8]) -> Option<Vec<u8>> {
    icon::resize(input)
}

pub(super) fn icon(path: &Path, loader: &str) -> Option<String> {
    icon::thumbnail(path, loader)
}

const MIB: usize = 1024 * 1024;
const CORRUPT: &str = "Повреждена структура JAR.";
pub(super) const LIMIT: &str = "Превышен лимит чтения JAR или его вложений.";
pub(super) const UNKNOWN: &str = "В JAR нет поддерживаемого описания мода.";
const FABRIC: &str = "fabric.mod.json";
const QUILT: &str = "quilt.mod.json";
const FORGE: &str = "META-INF/mods.toml";
const NEO: &str = "META-INF/neoforge.mods.toml";
const LEGACY: &str = "mcmod.info";
const MANIFEST: &str = "META-INF/MANIFEST.MF";
const JARJAR: &str = "META-INF/jarjar/metadata.json";

fn order(preferred: &str) -> [&'static str; 5] {
    match preferred {
        "quilt" => [QUILT, FABRIC, NEO, FORGE, LEGACY],
        "forge" => [FORGE, LEGACY, NEO, FABRIC, QUILT],
        "neoforge" => [NEO, FORGE, LEGACY, FABRIC, QUILT],
        _ => [FABRIC, QUILT, NEO, FORGE, LEGACY],
    }
}

#[derive(Default)]
struct Inspection<'a> {
    legacy_game: Option<&'a str>,
    modern_neo: bool,
    mods: Vec<Meta>,
    entries: usize,
    bytes: usize,
    children: usize,
    deps: usize,
}

pub(crate) fn inspect(path: &Path, loader: &str) -> Result<Vec<Meta>> {
    inspect_for(path, loader, "")
}

pub(super) fn inspect_for(path: &Path, loader: &str, game: &str) -> Result<Vec<Meta>> {
    let (file, _) = archives::open_local(path, CORRUPT)?;
    let legacy_forge = loader == "forge"
        && game
            .strip_prefix("1.")
            .and_then(|v| v.split('.').next()?.parse::<u16>().ok())
            .is_some_and(|minor| minor <= 12);
    let mut scan = Inspection {
        legacy_game: legacy_forge.then_some(game),
        // 1.20.4 still read a shared mods.toml. Modern NeoForge requires
        // neoforge.mods.toml even for a JAR with no explicit Forge dependency.
        modern_neo: loader == "neoforge" && matches(game, ">=1.20.5") == Some(true),
        ..Default::default()
    };
    scan.visit(BufReader::new(file), loader, 0)?;
    if scan.mods.is_empty() {
        return Err(UNKNOWN.into());
    }
    Ok(scan.mods)
}

// Bound central-directory allocations before zip builds its index. Split,
// ZIP64 and prefixed archives aren't required for supported size/count limits.
fn preflight(src: &mut (impl Read + Seek)) -> Result<usize> {
    let len = src.seek(SeekFrom::End(0)).map_err(disk)?;
    if len > (512 * MIB) as u64 {
        return Err(LIMIT.into());
    }
    let n = len.min(65_535 + 22) as usize;
    let mut tail = vec![0; n];
    src.seek(SeekFrom::End(-(n as i64))).map_err(disk)?;
    src.read_exact(&mut tail).map_err(disk)?;
    let pos = tail
        .windows(4)
        .rposition(|w| w == b"PK\x05\x06")
        .ok_or(CORRUPT)?;
    let end = &tail[pos..];
    if end.len() < 22 || end[4..8] != [0; 4] || end[8..10] != end[10..12] {
        return Err(CORRUPT.into());
    }
    let field16 = |i| u16::from_le_bytes([end[i], end[i + 1]]) as usize;
    let field32 = |i| u32::from_le_bytes([end[i], end[i + 1], end[i + 2], end[i + 3]]) as u64;
    let count = field16(10);
    if count > 60_000 || field32(12) > (24 * MIB) as u64 {
        return Err(LIMIT.into());
    }
    if end.len() != 22 + field16(20) || field32(16) + field32(12) != len - end.len() as u64 {
        return Err(CORRUPT.into());
    }
    src.rewind().map_err(disk)?;
    Ok(count)
}

fn valid_member(path: &[u8]) -> bool {
    !path.is_empty()
        && path.len() <= 4096
        && !path
            .iter()
            .any(|b| matches!(b, b'\\' | b':') || b.is_ascii_control())
        && path
            .strip_suffix(b"/")
            .unwrap_or(path)
            .split(|b| *b == b'/')
            .all(|part| !part.is_empty() && part != b".." && part != b".")
}

/// One parser for descriptors, embedded JARs, thumbnails and provider probes.
/// Never decompress unreferenced members. Their sizes and physical ranges must
/// still be consistent before we accept any metadata from the archive.
fn checked_archive<R: Read + Seek>(mut src: R, remaining: usize) -> Result<ZipArchive<R>> {
    let count = preflight(&mut src)?;
    if count > remaining {
        return Err(LIMIT.into());
    }
    let config = Config {
        archive_offset: ArchiveOffset::Known(0),
    };
    let mut jar = ZipArchive::with_config(config, src).map_err(|_| CORRUPT)?;
    if jar.len() != count || jar.has_duplicate_names() {
        return Err(CORRUPT.into());
    }
    let mut total = 0u64;
    for i in 0..count {
        let item = jar.by_index_data(i).map_err(|_| CORRUPT)?;
        let name = item.name_raw();
        // Java class names are case-sensitive. Check ambiguous descriptors
        // specifically without rejecting valid A.class / a.class pairs.
        // Some nested Java archives use the unknown Unix mode 0xffff
        // for empty Maven metadata directories. These entries are never
        // read or extracted. All ordinary files retain strict validation.
        let maven_marker = item.is_dir()
            // zip treats all bits set as matching the symlink bit mask too.
            // Require the exact sentinel, never standard symlink attributes.
            && name.starts_with(b"META-INF/maven/")
            && name.ends_with(b"/")
            && item.external_attributes() == 0xffff0000
            && item.size() == 0
            && item.compressed_size() == 0;
        if !valid_member(name)
            || item.encrypted()
            || !(maven_marker || archives::regular(&item))
            || !archives::valid_sizes(&item)
            || [FABRIC, QUILT, FORGE, NEO, LEGACY, JARJAR, MANIFEST]
                .iter()
                .any(|s| name != s.as_bytes() && name.eq_ignore_ascii_case(s.as_bytes()))
        {
            return Err(CORRUPT.into());
        }
        total = total.checked_add(item.size()).ok_or(LIMIT)?;
        if total > 4096 * MIB as u64 {
            return Err(LIMIT.into());
        }
    }
    if jar.has_overlapping_entries().map_err(|_| CORRUPT)? {
        return Err(CORRUPT.into());
    }
    Ok(jar)
}

pub(crate) fn open_jar(path: &Path) -> Result<ZipArchive<BufReader<File>>> {
    let (file, _) = archives::open_local(path, CORRUPT)?;
    checked_archive(BufReader::new(file), 60_000)
}

impl Inspection<'_> {
    fn read<R: Read + Seek>(
        &mut self,
        jar: &mut ZipArchive<R>,
        path: &str,
        cap: usize,
    ) -> Result<Vec<u8>> {
        let options = zip::read::ZipReadOptions::new().enforce_header_consistency(true);
        let f = jar
            .by_name_with_options(path, options)
            .map_err(|_| CORRUPT)?;
        if !f.is_file() || f.size() > cap as u64 {
            return Err(LIMIT.into());
        }
        let size = f.size() as usize;
        self.bytes += size;
        if self.bytes > 96 * MIB {
            return Err(LIMIT.into());
        }
        let mut bytes = Vec::with_capacity(size);
        f.take(size as u64 + 1)
            .read_to_end(&mut bytes)
            .map_err(|_| CORRUPT)?;
        if bytes.len() != size {
            return Err(CORRUPT.into());
        }
        Ok(bytes)
    }

    fn visit<R: Read + Seek>(&mut self, src: R, preferred: &str, depth: u8) -> Result<()> {
        let mut jar = checked_archive(src, 120_000 - self.entries)?;
        self.entries += jar.len();
        let path = match order(preferred)
            .into_iter()
            .find(|p| jar.index_for_name(p).is_some())
        {
            // Some library wrappers include mcmod.info for display only.
            // Their actual modern loader descriptor is in the nested JAR.
            legacy @ (None | Some(LEGACY))
                if depth == 0
                    && jar.index_for_name(JARJAR).is_some()
                    && jar.index_for_name(MANIFEST).is_some() =>
            {
                let manifest = self.read(&mut jar, MANIFEST, MIB)?;
                let wrapper = String::from_utf8_lossy(&manifest)
                    .lines()
                    .take_while(|line| !line.is_empty())
                    .any(|line| {
                        line.split_once(':').is_some_and(|(key, value)| {
                            key.eq_ignore_ascii_case("FMLModType")
                                && (value.trim().eq_ignore_ascii_case("LIBRARY")
                                    || value.trim().eq_ignore_ascii_case("GAMELIBRARY"))
                        })
                    });
                if wrapper {
                    JARJAR
                } else {
                    legacy.ok_or(UNKNOWN)?
                }
            }
            Some(p) => p,
            // Libraries packaged by JarJar need not be mods themselves.
            None => return Ok(()),
        };
        // Older Forge only uses mcmod.info. A 1.12.2 backport can retain an
        // unrelated modern mods.toml. Require an exact mcversion and valid
        // metadata before preferring the legacy descriptor over the modern one.
        let backport = self
            .legacy_game
            .filter(|_| path == FORGE && depth == 0 && jar.index_for_name(LEGACY).is_some())
            .and_then(|game| {
                let bytes = self.read(&mut jar, LEGACY, MIB).ok()?;
                descriptors::legacy(&bytes, Some(game)).ok()
            })
            .filter(|mods| !mods.is_empty());
        let mut children = Vec::new();
        let mut mods = if let Some(mods) = backport {
            mods
        } else {
            let data = self.read(&mut jar, path, MIB)?;
            match path {
                JARJAR => {
                    descriptors::jarjar(&data, &mut children)?;
                    vec![]
                }
                FABRIC | QUILT => descriptors::json_mod(&data, path == QUILT, &mut children)?,
                LEGACY => descriptors::legacy(&data, None)?,
                _ => {
                    let fallback = if self.modern_neo && path == FORGE {
                        "forge"
                    } else {
                        preferred
                    };
                    let mut mods = descriptors::fml(&data, path == NEO, fallback)?;
                    if mods.iter().any(|m| m.version == "${file.jarVersion}") {
                        let manifest = if jar.index_for_name(MANIFEST).is_some() {
                            self.read(&mut jar, MANIFEST, MIB)?
                        } else {
                            Vec::new()
                        };
                        descriptors::resolve_manifest(&mut mods, &manifest);
                    }
                    if jar.index_for_name(JARJAR).is_some() {
                        let child_data = self.read(&mut jar, JARJAR, MIB)?;
                        descriptors::jarjar(&child_data, &mut children)?;
                    }
                    mods
                }
            }
        };
        if mods.is_empty() && path != JARJAR {
            return Err(UNKNOWN.into());
        }
        for m in &mut mods {
            m.embedded |= depth > 0;
            self.deps += m.deps.len();
        }
        self.children += children.len();
        if self.mods.len() + mods.len() > 1024 || self.deps > 8192 || self.children > 256 {
            return Err(LIMIT.into());
        }
        self.mods.extend(mods);
        if depth < 2 {
            for path in children {
                if !valid_member(path.as_bytes()) || !path.to_ascii_lowercase().ends_with(".jar") {
                    return Err(CORRUPT.into());
                }
                let bytes = self.read(&mut jar, &path, 48 * MIB)?;
                self.visit(Cursor::new(bytes), preferred, depth + 1)?;
            }
        }
        if path == JARJAR {
            let idx = self
                .mods
                .iter()
                .position(|m| matches!(m.loader.as_str(), "forge" | "neoforge"))
                .ok_or(UNKNOWN)?;
            self.mods.swap(0, idx);
            self.mods[0].embedded = false;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests;
