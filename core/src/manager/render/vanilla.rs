//! A process-scoped resource pack for Vanilla. Its only texture is the
//! fallback selected by the already established offline UUID. No JAR edit,
//! identity change, network request or remote-player texture is involved.
use super::*;
use std::io::{Cursor, Write};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};
#[cfg(test)]
mod tests;
mod texture;

const MARKER: &str = ".bh/vanilla-player-skin-v1.json";
const PREFIX: &str = "BlockHarbor-PlayerSkin-";
const MAX_OPTIONS: u64 = 1024 * 1024;
const PROBLEM: &str = "Не удалось включить скин Vanilla. Проверь resourcePacks в options.txt.";
const KEY: &str = "resourcePacks:";

pub(in crate::manager) fn supported(v: &str) -> bool {
    crate::visual::resource_version(v).is_some() && !v.starts_with("1.6.") && !v.starts_with("1.7.")
}

// Two 2048² skins plus two 2048×1024 capes fit simultaneously. Charge
// the GPU area *per binding*, even for identical cached assets. The other
// roster rows still get compact textures, with the local player first.
const HD_BYTES: usize = 64 * 1024 * 1024;

use std::borrow::Cow;

/// An immutable display projection. Only the room worker or local wardrobe
/// creates one, and only the active room keeps references to it.
pub(in crate::manager) struct Prepared {
    compact: String,
    model: Option<Model>,
    widget: bool,
    scale: usize,
    decoded: usize,
    bytes: Box<[u8]>,
}

impl Prepared {
    pub(in crate::manager) fn len(&self) -> usize {
        self.decoded.max(self.bytes.len()) + self.compact.capacity() + std::mem::size_of::<Self>()
    }

    pub(in crate::manager) fn matches(
        &self, compact: &[u8], model: Option<Model>, is_widget: bool,
    ) -> bool {
        self.widget == is_widget && self.model == model && self.compact == digest(compact)
    }

    pub(super) fn provider_bytes(&self, bytes: &[u8], model: Option<Model>) -> bool {
        !self.widget && self.model == model && std::ptr::eq(bytes, self.bytes.as_ref())
    }
}

/// Convert the entire sheet once, on the bounded image worker. The game
/// receives only raw ARGB (widget) or a newly encoded RGBA8 PNG (provider).
pub(in crate::manager) fn prewarm(
    png: &[u8], compact: &[u8], model: Option<Model>, is_widget: bool,
) -> Option<Prepared> {
    if model == Some(Model::Slim) && legacy(compact) {
        return None;
    }
    let (scale, mut rgba) = texture::detail(png, compact, model)?;
    let decoded = rgba.len();
    let bytes = if is_widget {
        for pixel in rgba.as_chunks_mut::<4>().0 {
            pixel.rotate_right(1);
        }
        rgba
    } else {
        texture::encode(&rgba, (scale * 64) as u32).ok()?
    };
    Some(Prepared {
        compact: digest(compact),
        model, widget: is_widget, scale, decoded,
        bytes: bytes.into_boxed_slice(),
    })
}

type Image<'a> = (usize, Cow<'a, [u8]>);

fn display<'a>(
    compact: &'a [u8], model: Option<Model>, prepared: Option<&'a Prepared>,
    widget: bool, budget: &mut usize,
) -> Result<Image<'a>> {
    if let Some(full) = prepared.filter(|p| {
        p.decoded <= *budget && p.matches(compact, model, widget)
    }) {
        *budget -= full.decoded;
        return Ok((full.scale, Cow::Borrowed(&full.bytes)));
    }
    if model.is_none() && (!legacy(compact) || normalize(compact).as_deref() != Ok(compact)) {
        return Err(INVALID.into());
    }
    if !widget {
        return match model {
            Some(m) => Ok((1, Cow::Owned(texture::adapt(compact, m, m)?))),
            None => Ok((1, Cow::Borrowed(compact))),
        };
    }
    let mut rgba = if let Some(m) = model {
        texture::rgba(compact, m, m)?
    } else {
        let mut pixels = vec![0u8; 64 * 32 * 4];
        let mut reader = png::Decoder::new(Cursor::new(compact)).read_info().map_err(|_| INVALID)?;
        reader.next_frame(&mut pixels).map_err(|_| INVALID)?;
        pixels
    };
    for pixel in rgba.as_chunks_mut::<4>().0 {
        pixel.rotate_right(1);
    }
    Ok((1, Cow::Owned(rgba)))
}

fn images<'a>(
    players: &[Texture<'a>], widget: bool,
) -> Result<Vec<(Image<'a>, Option<Image<'a>>)>> {
    if players.len() > bh_tunnel::MAX_PLAYERS {
        return Err(INVALID.into());
    }
    let mut budget = HD_BYTES;
    let mut images = Vec::with_capacity(players.len());
    for row in players {
        if !valid_nick(row.nick) || (legacy(row.png) && row.model != Model::Classic) {
            return Err(INVALID.into());
        }
        let skin = display(row.png, Some(row.model), row.hd_skin, widget, &mut budget)?;
        let cape = row.cape.map(|png| {
            display(png, None, row.hd_cape, widget, &mut budget)
        }).transpose()?;
        images.push((skin, cape));
    }
    Ok(images)
}

// A menu preview carries only a single canonical 64x64 skin and, if
// selected, a 64x32 cape. Never send a PNG, path or HD allocation request.
pub(in crate::manager) fn outfit_pixels(row: Texture<'_>) -> Result<Vec<u8>> {
    let slim = row.model == Model::Slim;
    let (body, cape) = images(&[row], true)?.pop().ok_or(INVALID)?;
    let mut bytes = vec![u8::from(slim) | (u8::from(cape.is_some()) << 1)];
    for (scale, pixels) in std::iter::once(body).chain(cape) {
        if scale != 1 { return Err(INVALID.into()); }
        bytes.extend_from_slice(&pixels);
    }
    Ok(bytes)
}

// The widget never parses PNG. BHS2 extends the session-private BHS1
// snapshot with one scale per actual texture. Empty/compact snapshots keep
// the previous format and revoke all previously uploaded details.
pub(in crate::manager) fn legacy_skins(dir: &Path, rows: &[Texture<'_>]) -> Result<()> {
    let images = images(rows, true)?;
    let hd = images.iter().any(|(s, c)| s.0 != 1 || c.as_ref().is_some_and(|p| p.0 != 1));
    let bytes: usize = images.iter().map(|(s,c)| {
        20 + s.1.len() + c.as_ref().map_or(0, |p| p.1.len())
    }).sum();
    let mut output = Vec::with_capacity(5 + bytes);
    output.extend_from_slice(if hd { b"BHS2" } else { b"BHS1" });
    output.push(rows.len() as u8);
    for (row, (skin, cape)) in rows.iter().zip(images) {
        output.push(row.nick.len() as u8);
        output.extend_from_slice(row.nick.as_bytes());
        output.push(u8::from(row.model == Model::Slim) | (u8::from(row.cape.is_some()) << 1));
        for (scale, argb) in std::iter::once(skin).chain(cape) {
            if hd {
                output.push(scale as u8);
            }
            output.extend_from_slice(&argb);
        }
    }
    crate::atomic_write(&dir.join("skins"), &output)
}

// Both adapters use the same scaled skin layout. CustomSkinLoader gets
// canonical display PNGs with alpha intact, never the received file itself.
pub(in crate::manager) fn project(root: &Path, players: &[Texture<'_>]) -> Result<()> {
    project_using(root, players, super::update)
}

pub(super) fn project_using(
    root: &Path, players: &[Texture<'_>], publish: fn(&Path, &[Texture<'_>]) -> Result<()>,
) -> Result<()> {
    let images = images(players, false)?;
    let rows = players.iter().zip(&images).map(|(p, (body, cloak))| Texture {
        nick: p.nick,
        model: p.model,
        png: &body.1,
        cape: cloak.as_ref().map(|c| c.1.as_ref()),
        hd_skin: p.hd_skin.filter(|_| body.0 > 1),
        hd_cape: p.hd_cape.filter(|_| cloak.as_ref().is_some_and(|c| c.0 > 1)),
    }).collect::<Vec<_>>();
    publish(root, &rows)
}

fn slot(uuid: uuid::Uuid, format: u32) -> (String, Model) {
    // Java UUID.hashCode folds the four signed big-endian words via XOR.
    let hash = uuid
        .as_bytes()
        .as_chunks::<4>()
        .0
        .iter()
        .fold(0i32, |h, v| h ^ i32::from_be_bytes(*v));
    if format < 12 {
        return if hash & 1 == 1 {
            ("alex".into(), Model::Slim)
        } else {
            ("steve".into(), Model::Classic)
        };
    }
    const NAMES: [&str; 9] = [
        "alex", "ari", "efe", "kai", "makena", "noor", "steve", "sunny", "zuri",
    ];
    let n = hash.rem_euclid(18) as usize;
    let (arm, model) = if n < 9 {
        ("slim", Model::Slim)
    } else {
        ("wide", Model::Classic)
    };
    (format!("player/{arm}/{}", NAMES[n % 9]), model)
}

fn pack(
    uuid: uuid::Uuid,
    png: &[u8],
    source: Model,
    (major, minor): (u32, u32),
) -> Result<Vec<u8>> {
    let (path, target) = slot(uuid, major);
    let texture = texture::adapt(png, source, target)?;
    let mut meta = json!({"description":"BlockHarbor · Local skin"});
    if major >= 65 {
        meta["min_format"] = json!([major, minor]);
        meta["max_format"] = json!([major, minor]);
    } else {
        meta["pack_format"] = json!(major);
    }
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    let options = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
    zip.start_file("pack.mcmeta", options)
        .map_err(|_| INVALID)?;
    zip.write_all(json!({"pack":meta}).to_string().as_bytes())
        .map_err(disk)?;
    zip.start_file(
        format!("assets/minecraft/textures/entity/{path}.png"),
        options,
    )
    .map_err(|_| INVALID)?;
    zip.write_all(&texture).map_err(disk)?;
    Ok(zip.finish().map_err(|_| INVALID)?.into_inner())
}

pub(crate) fn private_pack(name: &str) -> bool {
    name.strip_prefix(PREFIX)
        .and_then(|n| n.strip_suffix(".zip"))
        .is_some_and(|id| id.len() == 32 && id.bytes().all(|b| b.is_ascii_hexdigit()))
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Mount {
    file: String,
    sha256: String,
    existed: bool,
    original: String,
}
impl Mount {
    fn read(root: &Path) -> Result<Option<Self>> {
        let Some(bytes) = files::read(&root.join(MARKER), 1024)? else {
            return Ok(None);
        };
        let m: Self = serde_json::from_slice(&bytes).map_err(|_| CHANGED)?;
        if !private_pack(&m.file)
            || [&m.sha256, &m.original]
                .iter()
                .any(|s| s.len() != 64 || !s.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            return Err(CHANGED.into());
        }
        Ok(Some(m))
    }
}

fn options(root: &Path) -> Result<Option<String>> {
    files::read(&root.join("options.txt"), MAX_OPTIONS)?
        .map(|bytes| String::from_utf8(bytes).map_err(|_| PROBLEM.to_string()))
        .transpose()
}
fn entries(value: &str) -> Result<Vec<String>> {
    serde_json::from_str(value).map_err(|_| PROBLEM.into())
}

// Append one pack at the highest user priority without reserializing any
// existing option, including unknown mod settings, a BOM or line endings.
fn enable(raw: &str, name: &str) -> Result<String> {
    let mut output = String::with_capacity(raw.len() + 128);
    let raw = if let Some(rest) = raw.strip_prefix('\u{feff}') {
        output.push('\u{feff}');
        rest
    } else {
        raw
    };
    let mut found = false;
    for line in raw.split_inclusive('\n') {
        if let Some(value) = line.strip_prefix(KEY) {
            if found {
                return Err(PROBLEM.into());
            }
            found = true;
            let list = entries(value)?;
            let end = line.rfind(']').ok_or(PROBLEM)?;
            output.push_str(&line[..end]);
            if !list.is_empty() {
                output.push(',')
            }
            output.push('"');
            output.push_str(name);
            output.push('"');
            output.push_str(&line[end..]);
        } else {
            if let Some(value) = line.strip_prefix("incompatibleResourcePacks:") {
                entries(value)?;
            }
            output.push_str(line);
        }
    }
    if !found {
        let nl = if raw.contains("\r\n") { "\r\n" } else { "\n" };
        if !raw.is_empty() && !raw.ends_with('\n') {
            output.push_str(nl);
        }
        output.push_str(&format!("{KEY}[\"{name}\"]{nl}"));
    }
    if output.len() > MAX_OPTIONS as usize {
        return Err(PROBLEM.into());
    }
    Ok(output)
}

// The client can rewrite all settings on exit. Never restore a whole
// options.txt from backup: subtract only our own entry in those two lists.
fn clean(raw: &str, m: &Mount) -> Result<String> {
    let id = format!("file/{}", m.file);
    let prefix = raw.strip_prefix('\u{feff}').unwrap_or(raw);
    let mut out = raw[..raw.len() - prefix.len()].to_owned();
    for line in prefix.split_inclusive('\n') {
        let Some((k, list)) = [KEY, "incompatibleResourcePacks:"]
            .iter()
            .find_map(|key| line.strip_prefix(key).map(|l| (*key, l)))
        else {
            out.push_str(line);
            continue;
        };
        let mut packs = entries(list)?;
        let before = packs.len();
        packs.retain(|p| p != &id && p != &m.file);
        if packs.len() == before {
            out.push_str(line);
            continue;
        }
        if packs.is_empty() && k == KEY && line.len() + out.len() == raw.len() {
            // A previously absent key (or file) can be removed only if the
            // exact pre-launch bytes can be reconstructed.
            for candidate in [
                Some(out.as_str()),
                out.strip_suffix("\r\n"),
                out.strip_suffix('\n'),
            ]
            .into_iter()
            .flatten()
            {
                if digest(candidate.as_bytes()) == m.original {
                    return Ok(candidate.to_owned());
                }
            }
        }
        let end = list.rfind(']').ok_or(PROBLEM)?;
        let mut restored = false;
        if before == packs.len() + 1 {
            for name in [&id, &m.file] {
                let needle = format!("{}\"{}\"", if packs.is_empty() { "" } else { "," }, name);
                if let Some(base) = list[..end].strip_suffix(&needle) {
                    out.push_str(k);
                    out.push_str(base);
                    out.push_str(&list[end..]);
                    restored = true;
                    break;
                }
            }
        }
        if !restored {
            out.push_str(k);
            out.push_str(&serde_json::to_string(&packs).map_err(|_| PROBLEM)?);
            out.push_str(&list[end + 1..]);
        }
    }
    Ok(out)
}

fn write_if_same(root: &Path, before: Option<&str>, after: Option<&str>) -> Result<()> {
    let path = root.join("options.txt");
    if options(root)?.as_deref() != before {
        return Err(CHANGED.into());
    }
    match (before, after) {
        (Some(_), None) => fs::remove_file(path).map_err(disk),
        (None, Some(text)) => files::create(&path, text.as_bytes()),
        (Some(_), Some(text)) => crate::atomic_write(&path, text.as_bytes()),
        _ => Ok(()),
    }
}

// Extra windows seed settings from the main window, without its lease.
pub(crate) fn clean_seed(root: &Path, copy: &Path) -> Result<()> {
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let Some(m) = Mount::read(root)? else {
        return Ok(());
    };
    let Some(bytes) = files::read(copy, MAX_OPTIONS)? else {
        return Err(CHANGED.into());
    };
    let text = std::str::from_utf8(&bytes).map_err(|_| PROBLEM)?;
    let clean = clean(text, &m)?;
    if clean != text {
        fs::write(copy, clean.as_bytes()).map_err(disk)?;
    }
    Ok(())
}

// LOCK is held by the caller. Keep the journal for a retry on failure.
pub(super) fn detach(root: &Path) -> Result<()> {
    let Some(m) = Mount::read(root)? else {
        return Ok(());
    };
    let dst = root.join("resourcepacks").join(&m.file);
    let pack = files::read(&dst, 128 * 1024)?;
    if pack.as_ref().is_some_and(|raw| digest(raw) != m.sha256) {
        return Err(CHANGED.into());
    }
    if let Some(before) = options(root)? {
        let after = clean(&before, &m)?;
        if before != after {
            let keep = m.existed || !after.is_empty();
            write_if_same(root, Some(&before), keep.then_some(after.as_str()))?;
        }
    }
    if pack.is_some() {
        fs::remove_file(dst).map_err(disk)?;
    }
    fs::remove_file(root.join(MARKER)).map_err(disk)
}

pub(in crate::manager) fn begin(
    root: &Path,
    game: &str,
    uuid: &str,
    png: &[u8],
    source: Model,
) -> Result<Lease> {
    if !supported(game) {
        return Err(INVALID.into());
    }
    let version = crate::visual::resource_version(game).ok_or(INVALID)?;
    let data = pack(
        uuid::Uuid::parse_str(uuid).map_err(|_| INVALID)?,
        png,
        source,
        version,
    )?;
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let before = options(root)?;
    let raw = before.as_deref().unwrap_or_default();
    let m = Mount {
        file: format!("{PREFIX}{}.zip", uuid::Uuid::new_v4().simple()),
        sha256: digest(&data),
        existed: before.is_some(),
        original: digest(raw.as_bytes()),
    };
    let name = if version.0 <= 3 {
        m.file.clone()
    } else {
        format!("file/{}", m.file)
    };
    let after = enable(raw, &name)?;
    let dst = root.join("resourcepacks").join(&m.file);
    ensure_real(&dst)?;
    if dst.try_exists().map_err(disk)? {
        return Err(CHANGED.into());
    }
    files::create(
        &root.join(MARKER),
        &serde_json::to_vec(&m).map_err(|_| INVALID)?,
    )?;
    if let Err(e) = files::create(&dst, &data)
        .and_then(|_| write_if_same(root, before.as_deref(), Some(&after)))
    {
        let _ = detach(root);
        return Err(e);
    }
    Ok(Lease::Vanilla(root.to_owned()))
}
