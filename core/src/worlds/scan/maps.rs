//! A world is published as a new save, never over an existing folder.
//! Only built-in entries, verified project releases and validated CurseForge
//! responses can supply map data. Remote rows cannot select a ZIP root.
pub(in crate::worlds) mod github;
use super::{copy, inventory, nbt, Work};
use crate::{archives, disk, ensure_real, packs::download::Downloader, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::fs::{self, File};
use std::io::{BufReader, Read, Write};
use std::path::Path;
use zip::read::{ArchiveOffset, Config, OwnedZipFileEntry};
use zip::unstable::read::ZipIterable;
use zip::{HasZipMetadata, ZipReadOptions};

const MIB: u64 = 1024 * 1024;
const LIMIT: &str = "Архив карты слишком большой или содержит слишком много файлов.";
const UNSAFE: &str = "В ZIP найдены небезопасные или конфликтующие пути.";
const INVALID: &str = "Нужен ZIP с одним миром Minecraft Java и файлом level.dat.";
const INCOMPATIBLE: &str = "Нет выпуска этой карты для версии Minecraft в сборке.";

pub(in crate::worlds) const DUPLICATE: &str = "Эта версия карты уже установлена.";
const ORIGINS: &str = ".bh/map-origins-v1.json";
const BAD_ORIGINS: &str = "Не удалось проверить источник установленных карт.";

// Saves change as the player explores. Record the verified archive once, outside
// the save tree. A rename preserves the directory ID, a replacement does not.
#[derive(Clone, Debug, serde::Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(super) struct Origin {
    map_key: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    curse_project: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    curse_file: Option<u32>,
}

type Origins = std::collections::BTreeMap<String, Origin>;

pub(super) fn origins(root: &Path) -> Result<Origins> {
    let path = root.join(ORIGINS);
    ensure_real(&path)?;
    if !path.try_exists().map_err(disk)? {
        return Ok(Origins::new());
    }
    let (file, meta) = archives::open_local(&path, BAD_ORIGINS)?;
    if meta.len() > 8 * MIB || !crate::profiles::one_link(&path, &meta) {
        return Err(BAD_ORIGINS.into());
    }
    let rows: Origins = serde_json::from_reader(BufReader::new(file.take(8 * MIB)))
        .map_err(|_| BAD_ORIGINS)?;
    if rows.values().any(|r| r.map_key.len() != 128
        || !r.map_key.bytes().all(|b| b.is_ascii_hexdigit())
        || r.curse_project.is_some() != r.curse_file.is_some()) {
        return Err(BAD_ORIGINS.into());
    }
    Ok(rows)
}

fn installed(work: &Work<'_>, matches: impl Fn(&Origin) -> bool) -> Result<Vec<Origin>> {
    let mut rows = origins(work.root)?;
    rows.retain(|_, r| matches(r));
    let mut found = Vec::new();
    if !rows.is_empty() {
        for folder in super::names(work.root)? {
            work.check()?;
            let dir = work.root.join("saves").join(folder);
            if let Some(origin) = rows.remove(&super::save_id(&dir)?) {
                found.push(origin);
            }
        }
    }
    Ok(found)
}

pub(in crate::worlds) fn installed_curse(work: &Work<'_>, project: u32) -> Result<Vec<u32>> {
    Ok(installed(work, |r| r.curse_project == Some(project))?
        .into_iter().filter_map(|r| r.curse_file).collect())
}

fn ensure_new(work: &Work<'_>, digest: &str) -> Result<()> {
    if !installed(work, |r| r.map_key.eq_ignore_ascii_case(digest))?.is_empty() {
        return Err(DUPLICATE.into());
    }
    Ok(())
}

fn remember(root: &Path, stage: &Path, origin: &Origin) -> Result<()> {
    let mut rows = origins(root)?;
    rows.insert(super::save_id(stage)?, origin.clone());
    let bytes = serde_json::to_vec(&rows).map_err(|_| BAD_ORIGINS)?;
    if bytes.len() as u64 > 8 * MIB {
        return Err(BAD_ORIGINS.into());
    }
    crate::atomic_write(&root.join(ORIGINS), &bytes)
}

#[derive(Deserialize)]
struct Release {
    name: String,
    games: Vec<String>,
    sha512: String,
    size: u64,
    commit: Option<String>,
    file: Option<u32>,
    source: Option<u32>,
    author: Option<String>,
    category: Option<String>,
    // Pinned maps can bundle alternative saves and data-pack templates.
    // Local, untrusted imports must always contain exactly one world.
    main: Option<String>,
    // Only pinned, reviewed releases can specify a second save or dependencies.
    #[serde(default)]
    roots: std::collections::BTreeMap<String, String>,
    loader: Option<String>,
    required: Option<String>,
}

impl Release {
    fn compatible(&self, game: &str) -> bool {
        self.games.iter().any(|g| game == g)
    }
    fn required_mod(&self) -> Option<&str> {
        self.required.as_deref()
    }
    fn allows(&self, game: &str, loader: &str) -> bool {
        self.compatible(game) && self.loader.as_deref().is_none_or(|v| v == loader)
    }
    fn root_for(&self, game: &str) -> Option<&str> {
        self.roots
            .get(game)
            .map(String::as_str)
            .or(self.main.as_deref())
    }
    fn fetch(&self, work: &Work<'_>) -> Result<std::path::PathBuf> {
        let net = Downloader::new(work.data, work.mode, work.stop.clone())?;
        match (&self.commit, self.file) {
            (Some(rev), None) if rev.len() == 40 && rev.bytes().all(|b| b.is_ascii_hexdigit()) => {
                let file = format!("{}.zip", self.name);
                let url = format!("https://raw.githubusercontent.com/HielkeMaps/Hielkemaps.com/{rev}/downloads/{}",file.replace(' ',"%20"));
                net.with_redirect_filter(|_, _| false).fetch_named(
                    &[url],
                    &self.sha512,
                    self.size,
                    &work.history,
                    Path::new(&file),
                )
            }
            (None, Some(file)) => {
                let project = self.source.ok_or(INCOMPATIBLE)?;
                let name = format!("{}.zip", self.name);
                net.curse_map(
                    project,
                    file,
                    &self.sha512,
                    self.size,
                    &work.history,
                    Path::new(&name),
                )
            }
            _ => Err(INCOMPATIBLE.into()),
        }
    }
}

fn catalog() -> &'static [Release] {
    static DATA: std::sync::OnceLock<Vec<Release>> = std::sync::OnceLock::new();
    DATA.get_or_init(|| {
        serde_json::from_str(include_str!("maps/catalog.json")).expect("validated world catalog")
    })
}

pub(in crate::worlds) fn pinned(project: u32, file: u32) -> bool {
    catalog()
        .iter()
        .any(|r| r.source == Some(project) && r.file == Some(file))
}

// Keep the combined operation for earlier tooling. Desktop reads the shelf
// independently so a busy, huge or unreadable saves tree cannot hold it up.
pub(in crate::worlds) fn library(work: &Work<'_>) -> Result<Value> {
    let mut combined = shelf(work);
    combined["worlds"] = json!(inventory(work, false, true)?);
    Ok(combined)
}

pub(in crate::worlds) fn shelf(work: &Work<'_>) -> Value {
    let mut games = catalog()
        .iter()
        .filter(|item| item.commit.is_some() && item.allows(&work.p.version, &work.p.loader))
        .map(|item| {
            json!({
                "project":item.name, "author":item.author.as_deref().unwrap_or("Hielke"),
                "category":item.category.as_deref().unwrap_or("parkour"), "size":item.size,
                "curseProject":item.source, "key":item.sha512
            })
        })
        .collect::<Vec<_>>();
    let revision = github::merge(work, &mut games);
    let managed = option_env!("BH_MAPS_ORIGIN").is_some_and(|s| !s.is_empty())
        || std::env::var_os("BH_MAPS_ORIGIN").is_some_and(|s| !s.is_empty());
    json!({"catalog":games, "managed":managed,"revision":revision,"bundledRevision":github::bundled_revision()})
}

pub(in crate::worlds) fn download(work: &Work<'_>, project: &str) -> Result<Value> {
    let item = catalog()
        .iter()
        .find(|r| r.name == project && github::legacy_allowed(work, r))
        .ok_or(INCOMPATIBLE)?;
    ensure_new(work, &item.sha512)?;
    (work.stage)("Скачиваем карту", 0, item.size);
    let path = item.fetch(work)?;
    install(work, &path, Some(item))
}

struct Row {
    path: String,
    entry: OwnedZipFileEntry,
}

// Only game data can be copied. Files intended for a launcher, server,
// modpack root or OS (even beside the actual world) never leave the ZIP.
fn keep(rel: &str) -> bool {
    if matches!(
        rel,
        "level.dat"
            | "level.dat_old"
            | "icon.png"
            | "resources.zip"
            | "resourcepacks/resources.zip"
    ) {
        return true;
    }
    let Some((first, _)) = rel.split_once('/') else {
        return false;
    };
    if !matches!(
        first,
        "region"
            | "poi"
            | "entities"
            | "data"
            | "playerdata"
            | "players"
            | "advancements"
            | "stats"
            | "DIM2595"
            | "DIM1"
            | "DIM-1"
            | "dimensions"
            | "generated"
            | "datapacks"
            | "structures"
            | "playerdata_old"
    ) {
        return false;
    }
    let ext = rel.rsplit_once('.').map_or("", |(_, ext)| ext);
    matches!(
        ext,
        "mca"
            | "mcr"
            | "mcc"
            | "dat"
            | "dat_old"
            | "nbt"
            | "json"
            | "mcmeta"
            | "mcfunction"
            | "snbt"
            | "bin"
            | "png"
            | "txt"
    ) || (first == "datapacks" && ext == "zip" && rel.matches('/').count() == 1)
}

fn inspect(
    work: &Work<'_>,
    reader: &mut BufReader<File>,
    len: u64,
    main: Option<&str>,
) -> Result<(Vec<Row>, u64)> {
    if len > 2 * 1024 * MIB {
        return Err(LIMIT.into());
    }
    let config = Config {
        archive_offset: ArchiveOffset::Known(0),
    };
    let mut archive = ZipIterable::try_new(reader, config)
        .map_err(|_| INVALID)?
        .enforce_header_consistency(true);
    let count = archive.len();
    if !(1..=50_000).contains(&count) {
        return Err(LIMIT.into());
    }
    let iter = archive.files().map_err(|_| INVALID)?;
    let mut central = None;
    let mut ranges = Vec::new();
    let mut rows = Vec::new();
    let mut total = 0u64;
    let mut base = None;
    while let Some(item) = iter.next() {
        work.check()?;
        let item = item.map_err(|_| INVALID)?;
        let header = *central.get_or_insert(item.central_header_start());
        if len.checked_sub(header).ok_or(INVALID)? > 16 * MIB || rows.len() >= count {
            return Err(LIMIT.into());
        }
        if item.encrypted() || !archives::regular(&item) || !archives::valid_sizes(&item) {
            return Err(UNSAFE.into());
        }
        let raw = item.name().map_err(|_| UNSAFE)?;
        let rel = raw.strip_suffix('/').unwrap_or(&raw);
        if !crate::safe_rel(rel)
            || rel.split('/').any(archives::reserved)
            || rel.split('/').count() > 48
        {
            return Err(UNSAFE.into());
        }
        if item.size() > 1024 * MIB || item.size() > 4 * 1024 * MIB - total {
            return Err(LIMIT.into());
        }
        total += item.size();
        if !item.is_dir()
            && rel.rsplit('/').next() == Some("level.dat")
            && main.is_none_or(|main| main == rel)
        {
            if item.size() > 8 * MIB || base.is_some() {
                return Err(INVALID.into());
            }
            base = Some(rel[..rel.len() - "level.dat".len()].to_owned());
        }
        let start = item
            .get_metadata()
            .data_start(iter.reader_mut())
            .map_err(|_| INVALID)?;
        let end = start.checked_add(item.compressed_size()).ok_or(INVALID)?;
        if end > header || item.header_start() >= start {
            return Err(INVALID.into());
        }
        ranges.push((item.header_start(), end));
        rows.push(Row {
            path: rel.to_owned(),
            entry: item.into(),
        });
    }
    ranges.sort_unstable();
    if rows.len() != count || ranges[0].0 != 0 || ranges.windows(2).any(|p| p[0].1 > p[1].0) {
        return Err(INVALID.into());
    }
    let base = base.ok_or(INVALID)?;
    let mut tree = rows
        .iter()
        .map(|r| (archives::key(&r.path), r.path.as_str(), r.entry.is_dir()))
        .collect::<Vec<_>>();
    archives::check_tree(&mut tree, 100_000, UNSAFE, LIMIT)?;
    rows.retain_mut(|r| {
        if r.entry.is_dir() || !r.path.strip_prefix(&base).is_some_and(keep) {
            return false;
        }
        r.path.drain(..base.len());
        true
    });
    Ok((rows, total))
}

pub(in crate::worlds) fn import(work: &Work<'_>, path: &Path) -> Result<Value> {
    install(work, path, None)
}

fn install(work: &Work<'_>, path: &Path, release: Option<&Release>) -> Result<Value> {
    unpack(
        work,
        path,
        release.map(|item| item.name.as_str()),
        release.and_then(|item| item.root_for(&work.p.version)),
        if let Some(item) = release {
            let mut digest = [0; 64];
            hex::decode_to_slice(&item.sha512, &mut digest).map_err(|_| INVALID)?;
            Some((item.size, Checksum::Github(digest)))
        } else {
            None
        },
    )
}

pub(in crate::worlds) fn install_online(
    work: &Work<'_>,
    path: &Path,
    name: &str,
    size: u64,
    sha1: [u8; 20],
    project: u32,
    file: u32,
) -> Result<Value> {
    unpack(
        work,
        path,
        Some(name),
        None,
        Some((size, Checksum::Curse(sha1, project, file))),
    )
}

enum Checksum {
    Curse([u8; 20], u32, u32),
    Github([u8; 64]),
}
// Hash the same open file we will extract. Manual imports also get a
// receipt but are never refused merely because an identical ZIP exists.
fn identify(
    reader: &mut BufReader<File>,
    work: &Work<'_>,
    size: u64,
    expected: Option<(u64, Checksum)>,
) -> Result<Origin> {
    use sha2::Digest;
    use std::io::Seek;
    if size > 2 * 1024 * MIB {
        return Err(LIMIT.into());
    }
    let mut hash = sha2::Sha512::new();
    let mut sha1 = matches!(&expected, Some((_, Checksum::Curse(..)))).then(sha1::Sha1::new);
    let mut buf = vec![0; 128 * 1024];
    loop {
        work.check()?;
        let n = reader.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        hash.update(&buf[..n]);
        if let Some(h) = &mut sha1 {
            h.update(&buf[..n]);
        }
    }
    reader.rewind().map_err(disk)?;
    let digest: [u8; 64] = hash.finalize().into();
    let map_key = hex::encode(digest);
    let source = match expected {
        Some((len, Checksum::Curse(want, project, file))) => {
            if len != size || sha1.is_none_or(|h| h.finalize()[..] != want) {
                return Err("CURSE_INTEGRITY".into());
            }
            Some((project, file))
        }
        other => {
            if let Some((len, Checksum::Github(want))) = other {
                if len != size || digest != want {
                    return Err("Размер или контрольная сумма карты не совпадают с каталогом.".into());
                }
            }
            catalog().iter().find(|r| r.sha512 == map_key).and_then(|r| r.source.zip(r.file))
        }
    };
    let (curse_project, curse_file) = source.unzip();
    Ok(Origin { map_key, curse_project, curse_file })
}

fn unpack(
    work: &Work<'_>,
    path: &Path,
    label: Option<&str>,
    main: Option<&str>,
    expected: Option<(u64, Checksum)>,
) -> Result<Value> {
    work.check()?;
    (work.stage)("Проверяем карту", 0, 0);
    let (file, meta) = archives::open_local(path, UNSAFE)?;
    if !crate::profiles::one_link(path, &meta) {
        return Err(UNSAFE.into());
    }
    let mut reader = BufReader::new(file);
    let remote = expected.is_some();
    let origin = identify(&mut reader, work, meta.len(), expected)?;
    if remote {
        ensure_new(work, &origin.map_key)?;
    }
    let (rows, total) = inspect(work, &mut reader, meta.len(), main)?;
    super::super::backup::check_space(work.root, total)?;
    ensure_real(work.root)?;
    let stage = tempfile::Builder::new()
        .prefix(".bh-map-")
        .tempdir_in(work.root)
        .map_err(disk)?;
    let mut buf = vec![0; 128 * 1024];
    let mut done = 0;
    for row in rows {
        work.check()?;
        let target = stage.path().join(&row.path);
        ensure_real(&target)?;
        fs::create_dir_all(target.parent().ok_or(UNSAFE)?).map_err(disk)?;
        ensure_real(&target)?;
        let mut out = File::create_new(&target).map_err(disk)?;
        let mut data = row
            .entry
            .as_ref()
            .with_reader(
                &mut reader,
                ZipReadOptions::new().enforce_header_consistency(true),
            )
            .map_err(|_| INVALID)?;
        let mut left = row.entry.size();
        loop {
            work.check()?;
            let cap = (left + 1).min(buf.len() as u64) as usize;
            let n = data.read(&mut buf[..cap]).map_err(|_| INVALID)?;
            if n == 0 {
                break;
            }
            left = left.checked_sub(n as u64).ok_or(INVALID)?;
            out.write_all(&buf[..n]).map_err(disk)?;
            done += n as u64;
            (work.stage)("Устанавливаем карту", done, total);
        }
        if left != 0 {
            return Err(INVALID.into());
        }
    }
    let info = nbt::read(&stage.path().join("level.dat"))?;
    let name = label
        .or(info.name.as_deref())
        .or_else(|| path.file_stem().and_then(|x| x.to_str()))
        .unwrap_or("Мир");
    let saves = work.root.join("saves");
    ensure_real(&saves)?;
    fs::create_dir_all(&saves).map_err(disk)?;
    ensure_real(&saves)?;
    let folder = copy::destination(&saves, name)?;
    let dest = saves.join(&folder);
    ensure_real(&dest)?;
    work.check()?;
    // Publish metadata first. Until the atomic move succeeds, its directory
    // is outside saves/ and cannot count as installed.
    remember(work.root, stage.path(), &origin)?;
    work.check()?;
    crate::mods::journal::move_new(stage.path(), &dest).map_err(disk)?;
    let _ = stage.keep();
    let mut result = json!(origin);
    result["folder"] = json!(folder);
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pinned_map_records_are_unique_and_bounded() {
        let mut seen = std::collections::BTreeSet::new();
        for row in catalog() {
            assert!(
                row.size > 0
                    && row.size < 512 * MIB
                    && row.sha512.len() == 128
                    && row.sha512.bytes().all(|b| b.is_ascii_hexdigit())
            );
            assert!(row.file.is_some() ^ row.commit.is_some());
            assert_eq!(row.source.is_some(), row.file.is_some());
            if let Some(main) = row.main.as_deref() {
                assert!(crate::safe_rel(main) && main.ends_with("/level.dat"));
            }
            for (game, root) in &row.roots {
                assert!(
                    row.main.is_some()
                        && row.compatible(game)
                        && crate::safe_rel(root)
                        && root.ends_with("/level.dat")
                );
            }
            if let Some(loader) = &row.loader {
                assert!(matches!(loader.as_str(), "fabric" | "forge"));
                assert!(row.required.is_some());
            }
            if row.source.is_some() {
                assert!(row.author.as_deref().is_some_and(|v| !v.is_empty()));
                assert!(matches!(
                    row.category.as_deref(),
                    Some("survival" | "adventure" | "parkour")
                ));
            }
            assert!(crate::safe_part(&row.name));
            assert!(!row.games.is_empty());
            for game in &row.games {
                assert!(seen.insert((&row.name, game)));
            }
        }
    }
    #[test]
    #[ignore = "downloads two public Java world ZIPs through the native downloader"]
    fn live_map_sources_and_offline_reuse() {
        super::super::tests::fixture(|work, root| {
            for name in ["Parkour Paradise", "OneBlock"] {
                let result = download(work, name).unwrap();
                assert_eq!(result["folder"], name);
                assert!(root.join("saves").join(name).join("level.dat").is_file());
                let record = catalog()
                    .iter()
                    .find(|c| c.name == name && c.compatible(&work.p.version))
                    .unwrap();
                let file = work.data.join("pack-cache-v1").join(&record.sha512);
                assert!(file.is_file());
                assert_eq!(record.fetch(work).unwrap(), file);
            }
        });
    }
    #[test]
    #[ignore = "requires downloaded map fixtures by SHA-512 in BH_TEST_MAPS"]
    fn real_archive_matrix() {
        use sha2::{Digest, Sha512};
        let dir = std::path::PathBuf::from(std::env::var_os("BH_TEST_MAPS").unwrap());
        let mut failures = Vec::new();
        let extra = std::env::var_os("BH_EXTRA_MAPS_ONLY").is_some();
        let selection = std::env::var("BH_MAP_FILE_IDS").ok();
        let mut tested = 0;
        for row in catalog()
            .iter()
            .filter(|r| !extra || (r.source.is_some() && r.source != Some(307740)))
            .filter(|r| {
                selection.as_ref().is_none_or(|ids| {
                    r.file
                        .is_some_and(|file| ids.split(',').any(|id| id.parse() == Ok(file)))
                })
            })
        {
            tested += 1;
            let path = dir.join(format!("{}.zip", row.sha512));
            assert_eq!(path.metadata().unwrap().len(), row.size);
            assert_eq!(
                hex::encode(Sha512::digest(fs::read(&path).unwrap())),
                row.sha512
            );
            super::super::tests::fixture(|work, root| match install(work, &path, Some(row)) {
                Ok(_) => {
                    let dir = root.join("saves").join(&row.name);
                    assert!(dir.join("level.dat").is_file());
                    assert!(
                        dir.join("region").is_dir()
                            || dir.join("dimensions").is_dir()
                            || (matches!(row.source, Some(422034 | 674973 | 1606883 | 872580))
                                && dir.join("datapacks").read_dir().unwrap().next().is_some()),
                        "{}",
                        row.name
                    );
                    assert_eq!(crate::worlds::home_counts(root).0, Some(1));
                    if row.file == Some(10344095) {
                        assert!(dir.join("resourcepacks/resources.zip").is_file());
                    }
                    println!("{} {:?} {}", row.name, row.games, row.size);
                }
                Err(e) => failures.push(format!("{} {:?} {}", row.name, row.games, e)),
            });
        }
        assert!(tested > 0 && failures.is_empty(), "{failures:#?}");
    }
}
