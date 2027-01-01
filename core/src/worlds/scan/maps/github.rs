//! The manifest only describes assets in a single project. The UI never supplies
//! a URL, archive path or destination. A refresh cannot change a queued download.
use super::{archives, catalog, unpack, Checksum, Downloader, Work};
use crate::{atomic_write, disk, packs::download::Route, safe_part, NetworkMode, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    io::{Cursor, Read},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};
use url::Url;

const ORIGIN: &str =
    "https://raw.githubusercontent.com/dedt1mon/BlockHarbor-Maps/main/catalog-v1.json";
const RELEASES: &str = "https://github.com/dedt1mon/BlockHarbor-Maps/releases/download";
const BAD: &str = "Не удалось проверить каталог карт BlockHarbor.";
const STALE: &str = "Выпуск карты изменился. Выбери карту в каталоге ещё раз.";
const MAX: usize = 4 * 1024 * 1024;
const INTERVAL: Duration = Duration::from_secs(6 * 3600);
const RETRY: Duration = Duration::from_secs(15 * 60);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Feed {
    schema: u8,
    revision: u32,
    maps: Vec<Entry>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    name: String,
    author: String,
    games: Vec<String>,
    category: String,
    size: u64,
    sha512: String,
    tag: String,
    asset: String,
    #[serde(default)]
    icon: Option<String>,
}

fn label(s: &str) -> bool {
    !s.is_empty()
        && s.trim() == s
        && s.chars().count() <= 64
        && !s
            .chars()
            .any(|c| c.is_control() || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))
}
fn token(s: &str, n: usize) -> bool {
    s.len() <= n
        && s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        && !s.contains("..")
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}
fn version(s: &str) -> bool {
    (2..=3).contains(&s.split('.').count())
        && s.split('.')
            .all(|p| (1..=3).contains(&p.len()) && p.bytes().all(|x| x.is_ascii_digit()))
}

// Decode eagerly before committing the new snapshot. Never expose raw markup,
// animated images, arbitrary external URLs or oversized images to the WebView.
fn icon(s: &str) -> Result<()> {
    if s.len() > 43692 {
        return Err(BAD.into());
    }
    let raw = STANDARD.decode(s).map_err(|_| BAD)?;
    if raw.len() > 32768 || !raw.ends_with(b"\0\0\0\0IEND\xaeB\x60\x82") {
        return Err(BAD.into());
    }
    let mut d = png::Decoder::new(Cursor::new(&raw));
    d.set_limits(png::Limits { bytes: 1024 * 1024 });
    d.set_ignore_text_chunk(true);
    d.set_ignore_iccp_chunk(true);
    let info = d.read_header_info().map_err(|_| BAD)?;
    if !(1..=256).contains(&info.width) || !(1..=256).contains(&info.height) {
        return Err(BAD.into());
    }
    let mut r = d.read_info().map_err(|_| BAD)?;
    if r.info().animation_control.is_some() {
        return Err(BAD.into());
    }
    let mut buf = vec![
        0;
        r.output_buffer_size()
            .filter(|n| *n <= 512 * 1024)
            .ok_or(BAD)?
    ];
    r.next_frame(&mut buf).map_err(|_| BAD)?;
    r.finish().map_err(|_| BAD)?;
    Ok(())
}
fn parse(bytes: &[u8]) -> Result<Feed> {
    if bytes.len() > MAX {
        return Err(BAD.into());
    }
    let feed: Feed = serde_json::from_slice(bytes).map_err(|_| BAD)?;
    if feed.schema != 1 || !(1..=i32::MAX as u32).contains(&feed.revision) || feed.maps.len() > 512
    {
        return Err(BAD.into());
    }
    let mut pairs = HashSet::new();
    let mut assets = HashMap::new();
    for row in &feed.maps {
        if !label(&row.name)
            || !safe_part(&row.name)
            || archives::reserved(&row.name)
            || row.name.starts_with(".bh-")
            || !label(&row.author)
            || !matches!(row.category.as_str(), "survival" | "adventure" | "parkour")
            || !(1..=128).contains(&row.games.len())
            || !token(&row.tag, 64)
            || !token(&row.asset, 100)
            || !row.asset.ends_with(".zip")
            || !safe_part(&row.asset)
            || !safe_part(&row.tag)
            || !(1..=512 * super::MIB).contains(&row.size)
            || row.sha512.len() != 128
            || !row
                .sha512
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        {
            return Err(BAD.into());
        }
        let ident = (row.size, &row.sha512);
        if assets
            .insert((&row.tag, &row.asset), ident)
            .is_some_and(|v| v != ident)
        {
            return Err(BAD.into());
        }
        for game in &row.games {
            if !version(game) || !pairs.insert((archives::key(&row.name), game)) {
                return Err(BAD.into());
            }
        }
        if let Some(s) = row.icon.as_deref() {
            icon(s)?;
        }
    }
    Ok(feed)
}

struct Source {
    cache: PathBuf,
    preview: Option<PathBuf>,
}
impl Source {
    fn new(data: &Path) -> Self {
        let preview = std::env::var_os("BH_MAPS_PREVIEW")
            .filter(|s| !s.is_empty())
            .map(PathBuf::from);
        let name = if let Some(folder) = &preview {
            let hash = Sha256::digest(folder.as_os_str().as_encoded_bytes());
            format!("preview-{}.json", hex::encode(&hash[..12]))
        } else {
            "catalog-v1.json".to_string()
        };
        Self {
            cache: data.join("maps-github-v1").join(name),
            preview,
        }
    }
    fn load(&self) -> Option<Arc<Feed>> {
        let bytes = read(&self.cache).ok()?;
        let digest: [u8; 32] = Sha256::digest(&bytes).into();
        // Reuse the decoded icons without relying on filesystem timestamp granularity.
        type Decoded = ([u8; 32], Arc<Feed>);
        static LAST: Mutex<Option<Decoded>> = Mutex::new(None);
        let mut last = LAST.lock().ok()?;
        if let Some((sum, feed)) = &*last {
            if *sum == digest {
                return Some(feed.clone());
            }
        }
        let feed = Arc::new(parse(&bytes).ok()?);
        *last = Some((digest, feed.clone()));
        Some(feed)
    }
    fn active(&self) -> Option<Arc<Feed>> {
        self.load()
            .filter(|f| self.preview.is_some() || f.revision >= bundled_revision())
    }
    fn accept(&self, bytes: &[u8]) -> Result<bool> {
        let next = parse(bytes)?;
        if (self.preview.is_none() && next.revision < bundled_revision())
            || self.load().is_some_and(|v| v.revision >= next.revision)
        {
            return Ok(false);
        }
        atomic_write(&self.cache, bytes)?;
        Ok(true)
    }
    fn dir(&self) -> Result<&Path> {
        let d = self.preview.as_deref().ok_or(BAD)?;
        if !d.is_absolute()
            || d.as_os_str().as_encoded_bytes().starts_with(b"//")
            || d.as_os_str().as_encoded_bytes().starts_with(b"\\\\")
        {
            return Err(BAD.into());
        }
        crate::ensure_real(d)?;
        Ok(d)
    }
    fn update(&self, mode: NetworkMode) -> Result<bool> {
        if self.preview.is_some() {
            let file = self.dir()?.join("Repository/catalog-v1.json");
            self.accept(&read(&file)?)
        } else {
            self.accept(&remote(mode)?)
        }
    }
}
fn read(path: &Path) -> Result<Vec<u8>> {
    let (f, meta) = archives::open_local(path, BAD)?;
    if meta.len() > MAX as u64 {
        return Err(BAD.into());
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    f.take(MAX as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(disk)?;
    if bytes.len() as u64 != meta.len() {
        return Err(BAD.into());
    }
    Ok(bytes)
}
async fn fetch_manifest(route: &Route, url: &Url) -> Result<Vec<u8>> {
    let mut response = route.get(url).await.map_err(|_| BAD)?;
    if response.status() != 200 || response.content_length().is_some_and(|v| v > MAX as u64) {
        return Err(BAD.into());
    }
    let mut buf = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| BAD)? {
        if buf.len() + chunk.len() > MAX {
            return Err(BAD.into());
        }
        buf.extend_from_slice(&chunk)
    }
    Ok(buf)
}
fn remote(mode: NetworkMode) -> Result<Vec<u8>> {
    let url = Url::parse(ORIGIN).map_err(|_| BAD)?;
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(disk)?;
    let get = |direct| -> Result<Vec<u8>> {
        let route = Route::pinned(direct, None)?;
        rt.block_on(async {
            tokio::time::timeout(Duration::from_secs(9), fetch_manifest(&route, &url))
                .await
                .map_err(|_| BAD)?
        })
    };
    match get(mode == NetworkMode::Direct) {
        Err(_) if mode == NetworkMode::Auto => get(true),
        r => r,
    }
}

pub(in crate::worlds) fn refresh(data: &Path, mode: NetworkMode) -> Result<Value> {
    // Never wait behind another network request. No lock on the installed worlds.
    static POLL: Mutex<Option<(PathBuf, Instant)>> = Mutex::new(None);
    let source = Source::new(data);
    let Ok(mut slot) = POLL.try_lock() else {
        return Ok(json!({"changed":false}));
    };
    if source.preview.is_none()
        && slot
            .as_ref()
            .is_some_and(|(key, next)| key == &source.cache && Instant::now() < *next)
    {
        return Ok(json!({"changed":false}));
    }
    let result = source.update(mode);
    let delay = if result.is_ok() { INTERVAL } else { RETRY };
    *slot = Some((source.cache, Instant::now() + delay));
    Ok(json!({"changed":result.as_ref().is_ok_and(|b|*b),"available":result.is_ok()}))
}

// The small author-approved 1.12.2 map works even before the first GitHub
// release. New remote revisions take precedence over this exact edition.
fn starter() -> &'static Entry {
    static ENTRY: std::sync::OnceLock<Entry> = std::sync::OnceLock::new();
    ENTRY.get_or_init(|| serde_json::from_str(include_str!("starter.json")).expect("built-in map"))
}
// The shipped snapshot and the owner's repository use the same validation.
// No network access is needed to populate or search the shelf on the first run.
fn bundled_bytes() -> Vec<u8> {
    let mut decoded = Vec::new();
    flate2::read::GzDecoder::new(&include_bytes!("blockharbor-v1.json.gz")[..])
        .take(MAX as u64 + 1)
        .read_to_end(&mut decoded)
        .expect("bundled map snapshot");
    decoded
}
fn builtin() -> &'static Feed {
    static BUNDLED: std::sync::OnceLock<Feed> = std::sync::OnceLock::new();
    BUNDLED.get_or_init(|| parse(&bundled_bytes()).expect("validated BlockHarbor maps"))
}
pub(super) fn bundled_revision() -> u32 {
    builtin().revision
}

impl Entry {
    // No path or mod requirement supplied by a feed is trusted. The same
    // immutable bytes keep their restrictions even if an asset is renamed.
    fn pin(&self) -> Option<&'static super::Release> {
        catalog()
            .iter()
            .find(|r| r.size == self.size && r.sha512 == self.sha512)
    }
    fn eligible(&self, game: &str, loader: &str) -> bool {
        self.games.iter().any(|v| v == game) && self.pin().is_none_or(|p| p.allows(game, loader))
    }
}
// Only pinned records can declare requirements. Read the existing native
// descriptor index once per relevant request, not once per card. Never
// match on a JAR filename. A renamed .disabled file is not an active mod.
#[derive(Default)]
struct Requirements(std::cell::OnceCell<HashSet<String>>);

fn identity(s: &str) -> String {
    s.chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '+')
        .map(|c| c.to_ascii_lowercase())
        .collect()
}

impl Requirements {
    fn installed(work: &Work<'_>) -> HashSet<String> {
        let mods = crate::mods::Work {
            data: work.data,
            root: work.root.to_owned(),
            p: work.p,
            mode: work.mode,
            stop: work.stop.clone(),
            history: work.history.clone(),
            stage: work.stage,
        };
        let mut names = HashSet::new();
        if let Ok(list) = mods.inventory() {
            for item in list["items"].as_array().into_iter().flatten() {
                if item["enabled"] != true || !item["issues"].as_array().is_some_and(Vec::is_empty)
                {
                    continue;
                }
                let Some(ids) = item["ids"].as_array().filter(|ids| !ids.is_empty()) else {
                    continue;
                };
                names.extend(
                    ids.iter()
                        .chain([&item["name"]])
                        .filter_map(Value::as_str)
                        .map(identity),
                );
            }
        }
        names
    }
    fn supports(&self, work: &Work<'_>, map: &Entry) -> bool {
        if !map.eligible(&work.p.version, &work.p.loader) {
            return false;
        }
        map.pin()
            .is_none_or(|release| self.dependencies(work, release))
    }
    fn dependencies(&self, work: &Work<'_>, release: &super::Release) -> bool {
        let Some(required) = release.required_mod() else {
            return true;
        };
        // A BedWars arena is a standalone vanilla save. Its server
        // mini-game plugin is informational, never a client dependency.
        if required == "BedWars • серверный плагин" {
            return true;
        }
        if work.p.loader == "vanilla" {
            return false;
        }
        let enabled = self.0.get_or_init(|| Self::installed(work));
        required.split(',').all(|part| {
            let key = identity(part);
            let alias = match key.as_str() {
                "fiskssuperheroes" => "fiskheroes",
                "decocraft" => "props",
                "loot++" => "lootplusplus",
                "thutselevators" => "thuttech",
                _ => key.as_str(),
            };
            !key.is_empty() && (enabled.contains(&key) || enabled.contains(alias))
        })
    }
}
pub(super) fn legacy_allowed(work: &Work<'_>, release: &super::Release) -> bool {
    release.allows(&work.p.version, &work.p.loader)
        && Requirements::default().dependencies(work, release)
}

fn has_bundled_art(id: u32) -> bool {
    matches!(id, 71671 | 224139 | 246026 | 278774 | 307740 | 348511 | 356362 |
        422034 | 438650 | 674973 | 872580 | 893551 | 1123725 | 1205928 | 1598798 | 1606883)
}

pub(super) fn merge(work: &Work<'_>, entries: &mut Vec<Value>) -> u32 {
    let required = Requirements::default();
    let source = Source::new(work.data);
    let feed = source.active();
    let mut positions = entries
        .iter()
        .enumerate()
        .map(|(i, e)| (archives::key(e["project"].as_str().unwrap_or("")), i))
        .collect::<HashMap<_, _>>();
    for (m, local) in builtin()
        .maps
        .iter()
        .map(|m| (m, true))
        .chain(feed.iter().flat_map(|f| &f.maps).map(|m| (m, false)))
        .filter(|(m, _)| required.supports(work, m))
    {
        let key = archives::key(&m.name);
        let mut row = json!({"project":m.name,"author":m.author,"category":m.category,"size":m.size,"key":m.sha512});
        let pinned = m.pin();
        if let Some(required) = pinned.and_then(|r| r.required_mod()) {
            row["requiresMod"] = json!(required);
        }
        // Desktop already ships these 256 px originals. Identify by the
        // reviewed archive hash AND size. Never override refreshed feed art.
        let original = pinned.and_then(|r| r.source).filter(|id| local && has_bundled_art(*id));
        if let Some(project) = original {
            row["curseProject"] = json!(project);
        } else if let Some(s) = &m.icon {
            row["icon"] = json!(format!("data:image/png;base64,{s}"));
        }
        if let Some(&i) = positions.get(&key) {
            if original.is_none() && m.icon.is_none() {
                row["curseProject"] = entries[i]["curseProject"].clone()
            }
            entries[i] = row;
        } else {
            positions.insert(key, entries.len());
            entries.push(row);
        }
    }
    feed.map_or(0, |f| f.revision)
}
fn release_redirect(from: &Url, to: &Url) -> bool {
    from.host_str() == Some("github.com")
        && matches!(
            to.host_str(),
            Some("release-assets.githubusercontent.com" | "objects.githubusercontent.com")
        )
        && to.path().starts_with("/github-production-release-asset")
}
fn install_release(work: &Work<'_>, source: &Source, m: &Entry) -> Result<Value> {
    super::ensure_new(work, &m.sha512)?;
    (work.stage)("Скачиваем карту", 0, m.size);
    let temp;
    let path = if m.sha512 == starter().sha512 && source.preview.is_none() {
        use std::io::Write;
        let mut file = tempfile::Builder::new()
            .prefix("bh-map-")
            .suffix(".zip")
            .tempfile_in(work.data)
            .map_err(disk)?;
        file.write_all(include_bytes!("skyblock-8170478.zip"))
            .map_err(disk)?;
        temp = file.into_temp_path();
        temp.to_path_buf()
    } else if source.preview.is_some() {
        source.dir()?.join("Releases").join(&m.tag).join(&m.asset)
    } else {
        let url = format!("{RELEASES}/{}/{}", m.tag, m.asset);
        Downloader::new(work.data, work.mode, work.stop.clone())?
            .with_redirect_filter(release_redirect)
            .fetch_named(
                &[url],
                &m.sha512,
                m.size,
                &work.history,
                Path::new(&m.asset),
            )?
    };
    unpack_release(work, &path, m)
}
fn unpack_release(work: &Work<'_>, path: &Path, m: &Entry) -> Result<Value> {
    let mut digest = [0; 64];
    hex::decode_to_slice(&m.sha512, &mut digest).map_err(|_| BAD)?;
    // The digest is checked on the same file handle from which the world is unpacked.
    unpack(
        work,
        path,
        Some(&m.name),
        m.pin().and_then(|r| r.root_for(&work.p.version)),
        Some((m.size, Checksum::Github(digest))),
    )
}
pub(in crate::worlds) fn install_selected(work: &Work<'_>, name: &str, key: &str) -> Result<Value> {
    let source = Source::new(work.data);
    let required = Requirements::default();
    if let Some(feed) = source.active() {
        if let Some(m) = feed
            .maps
            .iter()
            .find(|r| archives::key(&r.name) == archives::key(name) && required.supports(work, r))
        {
            if m.sha512 != key || m.name != name {
                return Err(STALE.into());
            }
            return install_release(work, &source, m);
        }
    }
    if let Some(m) = builtin()
        .maps
        .iter()
        .find(|m| archives::key(&m.name) == archives::key(name) && required.supports(work, m))
    {
        if m.name != name || m.sha512 != key {
            return Err(STALE.into());
        }
        if m.sha512 == starter().sha512 || source.preview.is_some() {
            return install_release(work, &source, m);
        }
        // Until the first public release, use the exact pinned author's file.
        // Verify the bytes again on the file handle used for extraction.
        super::ensure_new(work, &m.sha512)?;
        let pinned = m.pin().ok_or(STALE)?;
        (work.stage)("Скачиваем карту", 0, m.size);
        let file = pinned.fetch(work)?;
        return unpack_release(work, &file, m);
    }
    if !catalog().iter().any(|r| {
        r.commit.is_some()
            && r.name == name
            && r.allows(&work.p.version, &work.p.loader)
            && r.sha512 == key
    }) {
        return Err(STALE.into());
    }
    super::download(work, name)
}
#[cfg(test)]
mod tests;
