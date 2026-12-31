//! Shared ZIP preflight for legacy archives and Modrinth packs. Keep the same
//! open handle through preflight and extraction. Never use an entry name as a target
//! until the format-specific importer has selected and validated it.
pub(crate) use crate::archives::key;
use crate::{archives, disk, ensure_real, safe_rel, Result};
use sha2::{Digest, Sha512};
use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{BufReader, Read, Seek, SeekFrom, Write};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use zip::read::{ArchiveOffset, Config, OwnedZipFileEntry};
use zip::unstable::read::ZipIterable;
use zip::{CompressionMethod, HasZipMetadata, ZipReadOptions};

const MIB: u64 = 1024 * 1024;
const MAX_ARCHIVE: u64 = 8192 * MIB;
const MAX_DIRECTORY: u64 = 24 * MIB;
const MAX_ENTRIES: usize = 40_000;
const LIMIT: &str = "Архив сборки слишком большой или содержит слишком много файлов.";
const RATIO: &str = "Слишком высокая степень сжатия архива сборки.";
const INVALID: &str = "Архив сборки повреждён или имеет неподдерживаемый формат.";
const UNSAFE: &str = "В архиве сборки есть ссылка или недопустимое имя файла.";
const CONFLICT: &str = "В сборке повторяются имена файлов или совпадают имена файла и папки.";
const CANCELLED: &str = "Импорт отменён.";

#[derive(Clone, Debug)]
pub(crate) struct Entry {
    pub name: String,
    pub size: u64,
}

pub(crate) struct Archive {
    reader: BufReader<File>,
    entries: Vec<Entry>,
    files: HashMap<String, OwnedZipFileEntry>,
}

pub(crate) fn validate(rel: &str) -> Result<()> {
    if !safe_rel(rel)
        || rel.chars().count() > 512
        || rel.split('/').count() > 24
        || rel.split('/').any(archives::reserved)
    {
        return Err(UNSAFE.into());
    }
    Ok(())
}

pub(crate) fn validate_files<'s>(files: impl IntoIterator<Item = &'s str>) -> Result<()> {
    validate_tree(files.into_iter().map(|name| (name, false)))
}

// Check complete paths and file-as-parent conflicts in either archive order.
// Directories may appear explicitly or be implied by their children.
fn validate_tree<'s>(names: impl IntoIterator<Item = (&'s str, bool)>) -> Result<()> {
    let mut paths = Vec::new();
    for (name, dir) in names {
        validate(name)?;
        if paths.len() >= MAX_ENTRIES {
            return Err(LIMIT.into());
        }
        paths.push((key(name), name, dir));
    }
    archives::check_tree(&mut paths, 4 * MAX_ENTRIES, CONFLICT, LIMIT)
}

// A large stored file must not mask thousands of individually small,
// highly compressed entries. Allow a generous amount of sparse game data.
#[derive(Default)]
struct Expansion {
    total: u64,
    compressed: u64,
    dense: u64,
}

impl Expansion {
    fn add(&mut self, size: u64, compressed: u64) -> Result<()> {
        self.total = self.total.checked_add(size).ok_or(LIMIT)?;
        self.compressed = self.compressed.checked_add(compressed).ok_or(LIMIT)?;
        if self.total > MAX_ARCHIVE - 32 * MIB {
            return Err(LIMIT.into());
        }
        if excessive(size, compressed) {
            self.dense += size;
            if size > 8 * MIB || self.dense > 128 * MIB {
                return Err(RATIO.into());
            }
        }
        Ok(())
    }

    fn finish(self) -> Result<()> {
        if self.total > 8 * MIB && excessive(self.total, self.compressed) {
            return Err(RATIO.into());
        }
        Ok(())
    }
}

fn excessive(size: u64, compressed: u64) -> bool {
    size > compressed.max(1).saturating_mul(350)
}

impl Archive {
    #[cfg(test)]
    pub(crate) fn open(path: &Path) -> Result<Self> {
        Self::open_with_stop(path, &AtomicBool::new(false))
    }

    pub(crate) fn open_with_stop(path: &Path, stop: &AtomicBool) -> Result<Self> {
        if stop.load(Ordering::Acquire) {
            return Err(CANCELLED.into());
        }
        let (file, meta) = archives::open_local(path, UNSAFE)?;
        let len = meta.len();
        if len > MAX_ARCHIVE {
            return Err(LIMIT.into());
        }

        // ZipIterable discovers the directory without preallocating from an
        // untrusted count. In contrast to an index by name it retains duplicates.
        let mut reader = BufReader::new(file);
        // Pack ZIPs do not have a self-extracting prefix. Never let a forged
        // offset trigger a signature search across gigabytes of input.
        let config = Config {
            archive_offset: ArchiveOffset::Known(0),
        };
        let mut zip = ZipIterable::try_new(&mut reader, config)
            .map_err(|_| INVALID)?
            .enforce_header_consistency(true);
        if zip.len() > MAX_ENTRIES {
            return Err(LIMIT.into());
        }
        let mut entries = Vec::new();
        let mut files = HashMap::new();
        let mut dirs = Vec::new();
        let mut ranges = Vec::new();
        let mut central = None;
        let mut expansion = Expansion::default();
        let iter = zip.files().map_err(|_| INVALID)?;
        while let Some(item) = iter.next() {
            if stop.load(Ordering::Acquire) {
                return Err(CANCELLED.into());
            }
            let item = item.map_err(|_| INVALID)?;
            let start = *central.get_or_insert(item.central_header_start());
            if len.checked_sub(start).ok_or(INVALID)? > MAX_DIRECTORY {
                return Err(LIMIT.into());
            }
            if item.encrypted()
                || !matches!(
                    item.compression(),
                    CompressionMethod::Stored | CompressionMethod::Deflated
                )
            {
                return Err(
                    "Для импорта нужен ZIP без пароля со сжатием Deflate или без сжатия.".into(),
                );
            }
            let name = item.name().map_err(|_| UNSAFE)?.into_owned();
            let dir = item.is_dir();
            if !archives::regular(&item) {
                return Err(UNSAFE.into());
            }
            if item.size() > 512 * MIB || item.compressed_size() > len {
                return Err(LIMIT.into());
            }
            expansion.add(item.size(), item.compressed_size())?;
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
            if dir {
                dirs.push(name.strip_suffix('/').ok_or(UNSAFE)?.to_owned());
            } else {
                entries.push(Entry {
                    name: name.clone(),
                    size: item.size(),
                });
                if files.insert(name, item.into()).is_some() {
                    return Err(CONFLICT.into());
                }
            }
        }
        expansion.finish()?;
        ranges.sort_unstable();
        if entries.is_empty() || ranges[0].0 != 0 || ranges.windows(2).any(|w| w[0].1 > w[1].0) {
            return Err(INVALID.into());
        }
        validate_tree(
            entries
                .iter()
                .map(|e| (e.name.as_str(), false))
                .chain(dirs.iter().map(|dir| (dir.as_str(), true))),
        )?;
        Ok(Self {
            reader,
            entries,
            files,
        })
    }

    pub(crate) fn compressed_size(&self, name: &str) -> Result<u64> {
        Ok(self.files.get(name).ok_or(INVALID)?.compressed_size())
    }

    pub(crate) fn entries(&self) -> &[Entry] {
        &self.entries
    }

    pub(crate) fn digest(&mut self, stop: &AtomicBool) -> Result<String> {
        let reader = &mut self.reader;
        let pos = reader.stream_position().map_err(disk)?;
        let result = (|| {
            reader.rewind().map_err(disk)?;
            let mut hash = Sha512::new();
            let mut buf = [0; 65536];
            let mut total = 0u64;
            loop {
                if stop.load(Ordering::Acquire) {
                    return Err(CANCELLED.into());
                }
                let n = reader.read(&mut buf).map_err(disk)?;
                if n == 0 {
                    return Ok(hex::encode(hash.finalize()));
                }
                total += n as u64;
                if total > MAX_ARCHIVE {
                    return Err(LIMIT.into());
                }
                hash.update(&buf[..n]);
            }
        })();
        reader.seek(SeekFrom::Start(pos)).map_err(disk)?;
        result
    }

    pub(crate) fn read(&mut self, name: &str, limit: u64) -> Result<Vec<u8>> {
        let size = self.files.get(name).ok_or(INVALID)?.size();
        if size > limit.min(32 * MIB) {
            return Err("Файл описания сборки слишком большой.".into());
        }
        let mut buf = Vec::with_capacity(size as usize);
        self.stream(name, &mut buf, &AtomicBool::new(false))?;
        Ok(buf)
    }

    pub(crate) fn extract(
        &mut self,
        name: &str,
        root: &Path,
        rel: &str,
        stop: &AtomicBool,
    ) -> Result<()> {
        validate(rel)?;
        if stop.load(Ordering::Acquire) {
            return Err(CANCELLED.into());
        }
        let dst = root.join(rel);
        ensure_real(&dst)?;
        fs::create_dir_all(dst.parent().ok_or(UNSAFE)?).map_err(disk)?;
        ensure_real(&dst)?;
        let mut out = File::create_new(&dst).map_err(disk)?;
        let result = self.stream(name, &mut out, stop);
        if result.is_err() {
            drop(out);
            let _ = fs::remove_file(&dst);
        }
        result
    }

    pub(crate) fn stream(
        &mut self,
        name: &str,
        out: &mut impl Write,
        stop: &AtomicBool,
    ) -> Result<()> {
        let item = self.files.get(name).ok_or(INVALID)?;
        let mut body = item
            .as_ref()
            .with_reader(
                &mut self.reader,
                ZipReadOptions::new().enforce_header_consistency(true),
            )
            .map_err(|_| INVALID)?;
        let mut left = item.size();
        let mut buf = [0; 65536];
        loop {
            if stop.load(Ordering::Acquire) {
                return Err(CANCELLED.into());
            }
            // Read to EOF even for empty files: zip checks CRC32 on the last read.
            let cap = (left + 1).min(buf.len() as u64) as usize;
            let n = body.read(&mut buf[..cap]).map_err(|_| INVALID)?;
            if n == 0 {
                return if left == 0 {
                    Ok(())
                } else {
                    Err(INVALID.into())
                };
            }
            left = left.checked_sub(n as u64).ok_or(INVALID)?;
            out.write_all(&buf[..n]).map_err(disk)?;
        }
    }
}

#[cfg(test)]
mod tests;
