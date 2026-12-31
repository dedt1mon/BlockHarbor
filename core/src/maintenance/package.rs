//! Signed portable updates. Authenticate the entire ZIP before invoking the ZIP
//! parser. The signed release inventory is verified again at every handoff.
use super::{Channel, Version, BAD, SIGNATURE};
use crate::{disk, ensure_real, profiles::one_link, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use minisign_verify::{PublicKey, Signature};
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs;
use std::io::{Cursor, Read, Write};
use std::path::{Path, PathBuf};

pub(super) const EXE: &str = "BlockHarbor.exe";
pub(super) const FILES: [&str; 5] = [
    EXE,
    "BlockHarbor-Steam.exe",
    "WebView2Loader.dll",
    "steam_api64.dll",
    "steam_appid.txt",
];
const META: &str = "release.json";
const SIG: &str = "release.json.sig";
const MAX: u64 = 80 * 1024 * 1024;
const MAX_SIG: u64 = 4096;
const MAX_META: u64 = 16384;
const PUBLIC_KEY: &str = include_str!("public.key");
// A signed, inert fixture can run a full transaction on one test thread.
// Release and debug applications have no alternate update identity.
fn update_key() -> &'static str {
    #[cfg(test)]
    if super::tests::TRIAL.get().is_some() {
        return include_str!("fixture.pub");
    }
    PUBLIC_KEY
}
const CHANGED: &str = "Состав обновления изменён. Выбери подписанный пакет заново.";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    name: String,
    size: u64,
    sha256: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    format: String,
    target: String,
    channel: Channel,
    version: String,
    notes: String,
    files: Vec<Entry>,
}

pub(super) fn digest(b: &[u8]) -> String {
    hex::encode(Sha256::digest(b))
}
pub(super) fn hash_ok(h: &str) -> bool {
    h.len() == 64
        && h.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}
fn checked_length(path: &Path, max: u64) -> Result<u64> {
    ensure_real(path)?;
    let m = fs::symlink_metadata(path).map_err(disk)?;
    if !m.is_file() || m.len() > max || !one_link(path, &m) {
        return Err(BAD.into());
    }
    Ok(m.len())
}
pub(super) fn read(path: &Path, max: u64) -> Result<Vec<u8>> {
    let size = checked_length(path, max)?;
    let mut bytes = Vec::with_capacity(size as usize + 1);
    fs::File::open(path)
        .map_err(disk)?
        .take(size + 1)
        .read_to_end(&mut bytes)
        .map_err(disk)?;
    if bytes.len() as u64 != size {
        return Err(CHANGED.into());
    }
    Ok(bytes)
}
// Inventory checks run both before a handoff and in the child. Stream each
// file into SHA-256 instead of retaining a second copy of the executable.
fn matches_file(path: &Path, expected: &Entry, buffer: &mut [u8]) -> Result<bool> {
    let mut remaining = checked_length(path, expected.size)?;
    if remaining != expected.size {
        return Ok(false);
    }
    let mut file = fs::File::open(path).map_err(disk)?;
    let mut sha = Sha256::new();
    while remaining != 0 {
        let count = buffer.len().min(remaining as usize);
        file.read_exact(&mut buffer[..count]).map_err(disk)?;
        sha.update(&buffer[..count]);
        remaining -= count as u64;
    }
    Ok(file.read(&mut buffer[..1]).map_err(disk)? == 0
        && hex::encode(sha.finalize()) == expected.sha256)
}
fn decoded(s: &[u8]) -> Result<String> {
    let v = std::str::from_utf8(s).map_err(|_| SIGNATURE)?.trim();
    String::from_utf8(STANDARD.decode(v).map_err(|_| SIGNATURE)?).map_err(|_| SIGNATURE.into())
}

fn signed(key: &str, data: &[u8], sig: &[u8], name: &str) -> Result<String> {
    let key = PublicKey::decode(&decoded(key.as_bytes())?).map_err(|_| SIGNATURE)?;
    let text = decoded(sig)?;
    if text.lines().count() != 4
        || text.lines().next() != Some("untrusted comment: signature from tauri secret key")
    {
        return Err(SIGNATURE.into());
    }
    let sig = Signature::decode(&text).map_err(|_| SIGNATURE)?;
    key.verify(data, &sig, false).map_err(|_| SIGNATURE)?;
    let mut fields = sig.trusted_comment().split('\t');
    let stamp = fields
        .next()
        .and_then(|v| v.strip_prefix("timestamp:"))
        .and_then(|v| v.parse::<u64>().ok());
    if stamp.is_none() || fields.next().and_then(|v| v.strip_prefix("file:")) != Some(name) {
        return Err(SIGNATURE.into());
    }
    let version = fields
        .next()
        .and_then(|v| v.strip_prefix("version:"))
        .ok_or(SIGNATURE)?;
    if fields.next().is_some() || version.len() > 64 {
        return Err(SIGNATURE.into());
    }
    Ok(version.to_owned())
}
fn inspect(key: &str, bytes: &[u8], sig: &[u8]) -> Result<Manifest> {
    let version = signed(key, bytes, sig, META)?;
    let m: Manifest = serde_json::from_slice(bytes).map_err(|_| BAD)?;
    if m.format != "blockharbor.portable/1"
        || m.target != "windows-x86_64"
        || m.version != version
        || !m.channel.accepts(&version)
        || m.notes.trim().is_empty()
        || m.notes.chars().count() > 1200
        || m.notes.chars().any(|c| {
            (c.is_control() && c != '\n')
                || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}')
        })
        || m.files.len() != FILES.len()
        || m.files
            .iter()
            .zip(FILES)
            .any(|(f, name)| f.name != name || f.size == 0 || f.size > MAX || !hash_ok(&f.sha256))
        || m.files.iter().map(|f| f.size).sum::<u64>() > MAX
    {
        return Err(BAD.into());
    }
    Ok(m)
}

pub(super) struct Bundle {
    pub version: String,
    pub channel: Channel,
    pub notes: String,
    pub hash: String,
    pub size: u64,
    pub id: String,
    entries: BTreeMap<String, Vec<u8>>,
}
// Optional, single-build signing identity for this installer.
// Never used to select, stage or boot a downloaded application update.
// A normal build has no local identity and trusts only public.key.
const SETUP_KEY: Option<&str> = option_env!("BH_V401_SETUP_PUB");
fn local_setup(channel: Channel, version: &str, notes: &str) -> bool {
    channel == Channel::Development
        && version == "4.0.1"
        && notes == "BlockHarbor 4.0.1 · Windows x64"
}
impl Bundle {
    pub fn from_path(path: &Path) -> Result<Self> {
        Self::read_bundle(path, false)
    }
    pub(super) fn distribution(path: &Path) -> Result<Self> {
        Self::read_bundle(path, true)
    }
    fn read_bundle(path: &Path, setup: bool) -> Result<Self> {
        if !path.is_absolute()
            || !path
                .extension()
                .is_some_and(|s| s.eq_ignore_ascii_case("bhupdate"))
        {
            return Err(BAD.into());
        }
        let bytes = read(path, MAX)?;
        let verified = Self::parse(update_key(), &bytes);
        if setup && verified.as_ref().is_err_and(|e| e == SIGNATURE) {
            if let Some(key) = SETUP_KEY {
                let local = Self::parse(key, &bytes)?;
                if local_setup(local.channel, &local.version, &local.notes) {
                    return Ok(local);
                }
            }
        }
        verified
    }
    pub(super) fn parse(key: &str, data: &[u8]) -> Result<Self> {
        if data.len() < 13 || data.len() > MAX as usize || &data[..8] != b"BHUPD1\r\n" {
            return Err(BAD.into());
        }
        let n = u32::from_be_bytes(data[8..12].try_into().map_err(|_| BAD)?) as usize;
        if !(1..=MAX_SIG as usize).contains(&n) || data.len() <= 12 + n {
            return Err(BAD.into());
        }
        let (sig, payload) = data[12..].split_at(n);
        let version = signed(key, payload, sig, "payload.zip")?;
        let mut archive = zip::ZipArchive::new(Cursor::new(payload)).map_err(|_| BAD)?;
        if archive.len() != FILES.len() + 2 || archive.offset() != 0 {
            return Err(BAD.into());
        }
        let mut entries = BTreeMap::new();
        let mut total = 0;
        for i in 0..archive.len() {
            let member = archive.by_index(i).map_err(|_| BAD)?;
            let name = member.name().map_err(|_| BAD)?.into_owned();
            let limit = match name.as_str() {
                META => MAX_META,
                SIG => MAX_SIG,
                v if FILES.contains(&v) => MAX,
                _ => return Err(BAD.into()),
            };
            let size = member.size();
            if size == 0
                || size > limit
                || !member.is_file()
                || !crate::archives::regular(&member.entry())
                || !crate::archives::valid_sizes(&member.entry())
                || member.encrypted()
                || member.name_raw() != name.as_bytes()
                || entries.contains_key(&name)
            {
                return Err(BAD.into());
            }
            total += size;
            if total > MAX + MAX_SIG + MAX_META {
                return Err(BAD.into());
            }
            let mut raw = Vec::with_capacity(size as usize + 1);
            member
                .take(size + 1)
                .read_to_end(&mut raw)
                .map_err(|_| BAD)?;
            if raw.len() as u64 != size {
                return Err(BAD.into());
            }
            entries.insert(name, raw);
        }
        let m = inspect(key, &entries[META], &entries[SIG])?;
        if version != m.version
            || m.files.iter().any(|e| {
                let bytes = &entries[&e.name];
                bytes.len() as u64 != e.size || digest(bytes) != e.sha256
            })
            || entries["steam_appid.txt"] != b"480"
        {
            return Err(CHANGED.into());
        }
        Ok(Self {
            version,
            channel: m.channel,
            notes: m.notes,
            hash: digest(data),
            size: data.len() as u64,
            id: digest(&entries[META]),
            entries,
        })
    }
    pub fn install(&self, root: &Path) -> Result<PathBuf> {
        self.install_to(root, false)
    }
    pub(super) fn install_to(&self, root: &Path, setup: bool) -> Result<PathBuf> {
        let dest = root.join(&self.id);
        ensure_real(&dest)?;
        fs::create_dir_all(root).map_err(disk)?;
        if !dest.try_exists().map_err(disk)? {
            let tmp = tempfile::Builder::new()
                .prefix("staging-")
                .tempdir_in(root)
                .map_err(disk)?;
            for (name, bytes) in &self.entries {
                let mut file = fs::File::create_new(tmp.path().join(name)).map_err(disk)?;
                file.write_all(bytes).map_err(disk)?;
                file.sync_all().map_err(disk)?;
            }
            fs::rename(tmp.path(), &dest).map_err(disk)?;
        }
        if setup {
            if !inventory(&dest, &self.version, Some(&self.id), true)?.is_empty() {
                return Err(CHANGED.into());
            }
        } else {
            check_slot(&dest, &self.version, &self.id)?;
        }
        Ok(dest)
    }
}

fn inventory(
    dir: &Path,
    version: &str,
    id: Option<&str>,
    local_setup_allowed: bool,
) -> Result<Vec<String>> {
    let raw = read(&dir.join(META), MAX_META)
        .map_err(|_| "Список файлов release.json недоступен. Распакуй комплект целиком.")?;
    let sig = read(&dir.join(SIG), MAX_SIG).map_err(|_| SIGNATURE)?;
    let m = match (inspect(update_key(), &raw, &sig), SETUP_KEY) {
        (Err(e), Some(key)) if local_setup_allowed && e == SIGNATURE => {
            let local = inspect(key, &raw, &sig)?;
            if !local_setup(local.channel, &local.version, &local.notes) {
                return Err(e);
            }
            local
        }
        (m, _) => m?,
    };
    if version != m.version || id.is_some_and(|h| h != digest(&raw)) {
        return Err(CHANGED.into());
    }
    let mut changed = Vec::new();
    let mut buffer = vec![0; 64 * 1024];
    for e in m.files {
        if !matches_file(&dir.join(&e.name), &e, &mut buffer).unwrap_or(false) {
            changed.push(e.name);
        }
    }
    if id.is_some() {
        for file in fs::read_dir(dir).map_err(disk)? {
            let name = file.map_err(disk)?.file_name();
            let v = name.to_str().ok_or(CHANGED)?;
            if v != SIG && v != META && !FILES.contains(&v) {
                return Err(CHANGED.into());
            }
        }
    }
    Ok(changed)
}
pub(super) fn verify(dir: &Path, version: &str) -> Result<serde_json::Value> {
    let changed = inventory(dir, version, None, true)?;
    Ok(serde_json::json!({"ok":changed.is_empty(),"checked":FILES.len(),"changed":changed}))
}
pub(super) fn check_slot(dir: &Path, version: &str, id: &str) -> Result<()> {
    if !hash_ok(id)
        || Version::parse(version).is_err()
        || !inventory(dir, version, Some(id), false)?.is_empty()
    {
        return Err(CHANGED.into());
    }
    Ok(())
}
