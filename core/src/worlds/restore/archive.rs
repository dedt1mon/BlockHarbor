//! ZIP64 is required even for a single world. Preflight the central directory
//! without allocating from untrusted sizes. Keep one read handle throughout.
use super::*;
use sha2::{Digest, Sha256, Sha512};
use std::collections::HashMap;
use std::io::{BufReader, Seek, Write};
use zip::read::{ArchiveOffset, Config, OwnedZipFileEntry};
use zip::unstable::read::ZipIterable;
use zip::{HasZipMetadata, ZipReadOptions};

const MANIFEST: &str = "recovery.json";
const MAX_MANIFEST: u64 = 16 * MIB;
const TOTAL: u64 = 16 * 1024 * MIB;
const MAX_ARCHIVE: u64 = TOTAL + 128 * MIB;
const HASH: &str = "Контрольная сумма файла мира не совпадает. Восстановление остановлено.";

#[derive(Deserialize)]
struct Descriptor {
    format: String,
    version: u32,
    id: String,
    profile: Owner,
    scope: String,
    world: String,
    sections: [String; 1],
    files: Vec<Record>,
    created: f64,
}
#[derive(Deserialize)]
struct Owner {
    id: String,
    #[serde(default)]
    version: String,
}
#[derive(Deserialize)]
struct Record {
    path: String,
    size: u64,
    sha256: String,
}

pub(super) struct Pack {
    pub world: String,
    pub pid: String,
    pub id: String,
    version: String,
    created: u64,
    bytes: u64,
    reader: BufReader<File>,
    payload: Vec<(String, OwnedZipFileEntry, String)>,
}

fn stream(
    reader: &mut BufReader<File>,
    entry: &OwnedZipFileEntry,
    work: &Work<'_>,
    mut out: impl Write,
    progress: impl Fn(u64),
) -> Result<String> {
    let mut body = entry
        .as_ref()
        .with_reader(
            reader,
            ZipReadOptions::new().enforce_header_consistency(true),
        )
        .map_err(|_| INVALID)?;
    let mut hash = Sha256::new();
    let mut copied = 0u64;
    let mut buf = vec![0u8; 128 * 1024];
    loop {
        work.check()?;
        // ZIP checks CRC at EOF. Never copy a byte beyond the manifest size.
        let cap = (entry.size() - copied + 1).min(buf.len() as u64) as usize;
        let n = body.read(&mut buf[..cap]).map_err(|_| INVALID)?;
        if n == 0 {
            break;
        }
        copied += n as u64;
        if copied > entry.size() {
            return Err(INVALID.into());
        }
        out.write_all(&buf[..n]).map_err(disk)?;
        hash.update(&buf[..n]);
        progress(copied);
    }
    if copied != entry.size() {
        return Err(INVALID.into());
    }
    Ok(hex::encode(hash.finalize()))
}

fn entries(
    work: &Work<'_>,
    reader: &mut BufReader<File>,
    len: u64,
) -> Result<HashMap<String, OwnedZipFileEntry>> {
    let config = Config {
        archive_offset: ArchiveOffset::Known(0),
    };
    let mut zip = ZipIterable::try_new(reader, config)
        .map_err(|_| INVALID)?
        .enforce_header_consistency(true);
    let count = zip.len();
    if !(2..=MAX_FILES + 1).contains(&count) {
        return Err(INVALID.into());
    }
    let mut rows = HashMap::new();
    let mut ranges = Vec::new();
    let mut central = None;
    let mut total = 0u64;
    let iter = zip.files().map_err(|_| INVALID)?;
    while let Some(item) = iter.next() {
        work.check()?;
        let item = item.map_err(|_| INVALID)?;
        let start = *central.get_or_insert(item.central_header_start());
        if rows.len() >= count || len.checked_sub(start).ok_or(INVALID)? > 32 * MIB + 65536 {
            return Err(LIMIT.into());
        }
        if item.encrypted() || item.is_dir() || !archives::regular(&item) {
            return Err(UNSAFE.into());
        }
        let name = item.name().map_err(|_| UNSAFE)?.into_owned();
        if item.name_raw() != name.as_bytes()
            || !(name == MANIFEST || name.starts_with("payload/saves/"))
        {
            return Err(UNSAFE.into());
        }
        if name == MANIFEST {
            if item.size() > MAX_MANIFEST {
                return Err(LIMIT.into());
            }
        } else {
            total = total.checked_add(item.size()).ok_or(LIMIT)?;
            if total > TOTAL {
                return Err(LIMIT.into());
            }
        }
        if !archives::valid_sizes(&item) {
            return Err(INVALID.into());
        }
        let data = item
            .get_metadata()
            .data_start(iter.reader_mut())
            .map_err(|_| INVALID)?;
        let end = data.checked_add(item.compressed_size()).ok_or(INVALID)?;
        if end > start || item.header_start() >= data {
            return Err(INVALID.into());
        }
        ranges.push((item.header_start(), end));
        if rows.insert(name, item.into()).is_some() {
            return Err(UNSAFE.into());
        }
    }
    ranges.sort_unstable();
    if rows.len() != count || ranges[0].0 != 0 || ranges.windows(2).any(|p| p[0].1 > p[1].0) {
        return Err(INVALID.into());
    }
    Ok(rows)
}

impl Pack {
    pub(super) fn open(work: &Work<'_>, path: &Path) -> Result<Self> {
        work.check()?;
        (work.stage)("Проверяем архив мира", 0, 1);
        if !file(path)? {
            return Err("Резервная копия не найдена.".into());
        }
        let (input, meta) = archives::open_local(path, UNSAFE)?;
        if !one_link(path, &meta) {
            return Err(UNSAFE.into());
        }
        let len = meta.len();
        if len > MAX_ARCHIVE {
            return Err(LIMIT.into());
        }
        let mut reader = BufReader::new(input);
        let mut entries = entries(work, &mut reader, len)?;
        let desc = entries.remove(MANIFEST).ok_or(INVALID)?;
        let mut bytes = Vec::with_capacity(desc.size() as usize);
        stream(&mut reader, &desc, work, &mut bytes, |_| {})?;
        let meta: Descriptor = serde_json::from_slice(&bytes).map_err(|_| INVALID)?;
        drop(bytes);
        let world_dir = format!("saves/{}", meta.world);
        if meta.format != "BlockHarborRecovery"
            || meta.version != 1
            || meta.scope != "world"
            || !token_ok(&meta.profile.id)
            || !token_ok(&meta.id)
            || !world_name(&meta.world)
            || meta.sections[0] != world_dir
            || meta.files.len() != entries.len()
            || !meta.created.is_finite()
            || !(0.0..253_402_300_800.0).contains(&meta.created)
        {
            return Err(INVALID.into());
        }
        validate_files(meta.files.iter().map(|r| r.path.as_str()))?;
        let prefix = format!("{world_dir}/");
        let mut payload = Vec::with_capacity(meta.files.len());
        let mut bytes = 0;
        let mut has_level = false;
        for record in meta.files {
            let rel = record.path.strip_prefix(&prefix).ok_or(MISMATCH)?;
            let info = entries
                .remove(&format!("payload/{}", record.path))
                .ok_or(INVALID)?;
            if info.size() != record.size
                || record.sha256.len() != 64
                || !record.sha256.bytes().all(|b| b.is_ascii_hexdigit())
            {
                return Err(INVALID.into());
            }
            has_level |= rel == "level.dat" && record.size > 0;
            bytes += record.size;
            payload.push((rel.to_owned(), info, record.sha256));
        }
        if !has_level || !entries.is_empty() {
            return Err(INVALID.into());
        }
        let version = meta.profile.version;
        let version = if safe_part(&version) && version.len() <= 150 {
            version
        } else {
            String::new()
        };
        Ok(Self {
            world: meta.world,
            pid: meta.profile.id,
            id: meta.id,
            version,
            created: (meta.created * 1000.).round() as u64,
            bytes,
            reader,
            payload,
        })
    }

    pub(super) fn digest(&mut self, work: &Work<'_>) -> Result<String> {
        self.reader.rewind().map_err(disk)?;
        let len = self.reader.get_ref().metadata().map_err(disk)?.len();
        let mut hash = Sha512::new();
        let mut buf = vec![0u8; 256 * 1024];
        let mut read = 0u64;
        loop {
            work.check()?;
            let n = self.reader.read(&mut buf).map_err(disk)?;
            if n == 0 {
                break;
            }
            read += n as u64;
            if read > MAX_ARCHIVE || read > len {
                return Err(CHANGED.into());
            }
            hash.update(&buf[..n]);
            (work.stage)("Сверяем содержимое копии мира", read, len);
        }
        if read != len {
            return Err(CHANGED.into());
        }
        Ok(hex::encode(hash.finalize()))
    }

    pub(super) fn preview(&mut self, work: &Work<'_>) -> Result<External> {
        Ok(External {
            world: self.world.clone(),
            version: self.version.clone(),
            created: self.created,
            files: self.payload.len(),
            bytes: self.bytes,
            sha512: self.digest(work)?,
        })
    }

    // Even if a manifest describes the current world exactly, a corrupt
    // payload must never count as the recovery point for a new update.
    pub(super) fn matches_files(
        mut self,
        work: &Work<'_>,
        count: usize,
        mut matches: impl FnMut(usize, &str, u64, &str) -> Result<bool>,
    ) -> Result<bool> {
        if self.payload.len() != count {
            return Ok(false);
        }
        for (idx, (rel, entry, expected)) in self.payload.iter().enumerate() {
            work.check()?;
            if !matches(idx, rel, entry.size(), expected)?
                || stream(&mut self.reader, entry, work, io::sink(), |_| {})? != *expected
            {
                return Ok(false);
            }
        }
        Ok(true)
    }

    pub(super) fn extract(self, work: &Work<'_>, root: &Path) -> Result<()> {
        backup::check_space(root, self.bytes)?;
        let total = self.bytes;
        let mut done = 0;
        let mut reader = self.reader;
        for (rel, entry, checksum) in self.payload {
            work.check()?;
            let target = root.join(&rel);
            make_dir(target.parent().ok_or(UNSAFE)?)?;
            ensure_real(&target)?;
            let mut out = File::create_new(&target).map_err(disk)?;
            let hash = stream(&mut reader, &entry, work, &mut out, |count| {
                (work.stage)("Восстанавливаем файлы мира", done + count, total);
            })?;
            if !checksum.eq_ignore_ascii_case(&hash) {
                return Err(HASH.into());
            }
            out.sync_all().map_err(disk)?;
            done += entry.size();
        }
        work.check()
    }
}
