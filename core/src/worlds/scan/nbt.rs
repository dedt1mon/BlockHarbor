//! Small, bounded reader for the named big-endian NBT in Java Edition level.dat.
//! Skip other tags without building a tree. For a rename splice precisely the
//! original LevelName value, preserving all unknown vanilla and mod payloads.
use super::{read_file, MIB};
use crate::{disk, Result};
use flate2::{bufread::GzDecoder, write::GzEncoder, Compression};
use std::io::{Read, Write};
use std::ops::Range;
use std::path::Path;

const MAX_NBT: usize = 32 * MIB;
const MAX_INPUT: usize = 8 * MIB;
const MAX_TAGS: usize = 1_000_000;
const INVALID: &str = "Не удалось безопасно прочитать level.dat. Проверь файл мира.";
const LIMIT: &str = "Слишком большой или сложный файл level.dat.";
const NO_NAME: &str = "В level.dat нет обычного поля LevelName. Переименование недоступно.";

#[derive(Default)]
pub(super) struct Metadata {
    pub name: Option<String>,
    pub version: Option<String>,
    pub last_played: Option<u64>,
    pub mode: Option<String>,
    pub hardcore: bool,
    name_range: Option<Range<usize>>,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Scope {
    Root,
    Data,
    Version,
    Other,
}

struct Reader<'a> {
    buf: &'a [u8],
    offset: usize,
    tags: usize,
    data: bool,
    meta: Metadata,
}

impl<'a> Reader<'a> {
    fn bytes(&mut self, n: usize) -> Result<&'a [u8]> {
        let end = self.offset.checked_add(n).ok_or(LIMIT)?;
        let slice = self.buf.get(self.offset..end).ok_or(INVALID)?;
        self.offset = end;
        Ok(slice)
    }
    fn fixed<const N: usize>(&mut self) -> Result<[u8; N]> {
        self.bytes(N)?.try_into().map_err(|_| INVALID.into())
    }
    fn byte(&mut self) -> Result<u8> {
        Ok(self.bytes(1)?[0])
    }
    fn string(&mut self) -> Result<&'a [u8]> {
        let n = u16::from_be_bytes(self.fixed()?) as usize;
        self.bytes(n)
    }
    fn count(&mut self) -> Result<usize> {
        usize::try_from(i32::from_be_bytes(self.fixed()?)).map_err(|_| INVALID.into())
    }
    fn account(&mut self) -> Result<()> {
        self.tags += 1;
        if self.tags > MAX_TAGS {
            return Err(LIMIT.into());
        }
        Ok(())
    }
    fn compound(&mut self, scope: Scope, depth: usize) -> Result<()> {
        if depth > 96 {
            return Err(LIMIT.into());
        }
        loop {
            let tag = self.byte()?;
            if tag == 0 {
                return Ok(());
            }
            self.account()?;
            let key = self.string()?;
            match (scope, key, tag) {
                (Scope::Root, b"Data", 10) if !self.data => {
                    self.data = true;
                    self.compound(Scope::Data, depth + 1)?;
                }
                (Scope::Root, b"Data", _) => return Err(INVALID.into()),
                (Scope::Data, b"Version", 10) => self.compound(Scope::Version, depth + 1)?,
                (Scope::Data, b"LevelName", 8) if self.meta.name_range.is_none() => {
                    let start = self.offset;
                    self.meta.name = display(self.string()?);
                    self.meta.name_range = Some(start..self.offset);
                }
                (Scope::Data, b"LevelName", _) => return Err(INVALID.into()),
                (Scope::Version, b"Name", 8) => self.meta.version = display(self.string()?),
                (Scope::Data, b"LastPlayed", 4) => {
                    let time = i64::from_be_bytes(self.fixed()?);
                    self.meta.last_played = (1..=253_402_300_799_999)
                        .contains(&time)
                        .then_some(time as u64);
                }
                (Scope::Data, b"GameType", 3) => {
                    self.meta.mode = match i32::from_be_bytes(self.fixed()?) {
                        0 => Some("Выживание"),
                        1 => Some("Творческий"),
                        2 => Some("Приключение"),
                        3 => Some("Наблюдатель"),
                        _ => None,
                    }
                    .map(str::to_owned);
                }
                (Scope::Data, b"hardcore", 1) => self.meta.hardcore = self.byte()? != 0,
                _ => self.skip(tag, depth + 1)?,
            }
        }
    }

    fn skip(&mut self, tag: u8, depth: usize) -> Result<()> {
        if depth > 96 {
            return Err(LIMIT.into());
        }
        match tag {
            1..=6 => {
                self.bytes([0, 1, 2, 4, 8, 4, 8][tag as usize])?;
            }
            7 | 11 | 12 => {
                let len = self.count()?;
                let width = match tag {
                    7 => 1,
                    11 => 4,
                    _ => 8,
                };
                self.bytes(len.checked_mul(width).ok_or(LIMIT)?)?;
            }
            8 => {
                self.string()?;
            }
            9 => {
                let inner = self.byte()?;
                let len = self.count()?;
                if (inner == 0 && len != 0) || inner > 12 {
                    return Err(INVALID.into());
                }
                if len > MAX_TAGS - self.tags {
                    return Err(LIMIT.into());
                }
                for _ in 0..len {
                    self.account()?;
                    self.skip(inner, depth + 1)?;
                }
            }
            10 => self.compound(Scope::Other, depth)?,
            _ => return Err(INVALID.into()),
        }
        Ok(())
    }
}

fn parse(buf: &[u8]) -> Result<Metadata> {
    let mut r = Reader {
        buf,
        offset: 0,
        tags: 0,
        data: false,
        meta: Metadata::default(),
    };
    if r.byte()? != 10 {
        return Err(INVALID.into());
    }
    r.string()?;
    r.compound(Scope::Root, 0)?;
    if !r.data || r.offset != buf.len() {
        return Err(INVALID.into());
    }
    Ok(r.meta)
}

// NBT strings written by DataOutput.writeUTF encode each UTF-16 code unit
// separately. Also accept standard UTF-8 from third-party tools.
fn decode(bytes: &[u8]) -> Option<String> {
    if let Ok(value) = std::str::from_utf8(bytes) {
        return Some(value.to_owned());
    }
    let mut units = Vec::new();
    let mut bytes = bytes.iter().copied();
    while let Some(b) = bytes.next() {
        let mut tail = || {
            bytes
                .next()
                .filter(|n| n & 0xc0 == 0x80)
                .map(|n| (n & 0x3f) as u16)
        };
        let unit = match b {
            0..=127 => b as u16,
            0xc0 if tail()? == 0 => 0,
            0xc2..=0xdf => ((b & 0x1f) as u16) << 6 | tail()?,
            0xe0..=0xef => {
                let u = ((b & 0xf) as u16) << 12 | (tail()? << 6) | tail()?;
                if u < 0x800 {
                    return None;
                }
                u
            }
            _ => return None,
        };
        units.push(unit);
    }
    String::from_utf16(&units).ok()
}

fn display(value: &[u8]) -> Option<String> {
    let value = decode(value)?;
    let value: String = value
        .trim()
        .chars()
        .filter(|c| super::display_char(*c))
        .take(128)
        .collect();
    (!value.is_empty()).then_some(value)
}

fn encode(name: &str) -> Result<Vec<u8>> {
    let mut out = vec![0, 0];
    for u in name.encode_utf16() {
        let tail = |n: u16| 0x80 | (n & 0x3f) as u8;
        match u {
            1..=127 => out.push(u as u8),
            0..=0x7ff => out.extend([0xc0 | (u >> 6) as u8, tail(u)]),
            _ => out.extend([0xe0 | (u >> 12) as u8, tail(u >> 6), tail(u)]),
        }
    }
    let len = u16::try_from(out.len() - 2).map_err(|_| LIMIT)?;
    out[0..2].copy_from_slice(&len.to_be_bytes());
    Ok(out)
}

fn unpack(input: &[u8]) -> Result<(bool, Vec<u8>)> {
    if !input.starts_with(&[0x1f, 0x8b]) {
        return Ok((false, input.to_vec()));
    }
    let mut gzip = GzDecoder::new(input);
    let mut buf = Vec::new();
    gzip.by_ref()
        .take(MAX_NBT as u64 + 1)
        .read_to_end(&mut buf)
        .map_err(|_| INVALID)?;
    if buf.len() > MAX_NBT {
        return Err(LIMIT.into());
    }
    if !gzip.into_inner().is_empty() {
        return Err(INVALID.into());
    }
    Ok((true, buf))
}

pub(super) fn read(path: &Path) -> Result<Metadata> {
    let (_, bytes) = unpack(&read_file(path, MAX_INPUT)?)?;
    parse(&bytes)
}

pub(super) fn rename(path: &Path, name: &str) -> Result<()> {
    let original = read_file(path, MAX_INPUT)?;
    let (compressed, mut buf) = unpack(&original)?;
    let meta = parse(&buf)?;
    let range = meta.name_range.ok_or(NO_NAME)?;
    buf.splice(range, encode(name)?);
    if buf.len() > MAX_NBT || parse(&buf)?.name.as_deref() != Some(name) {
        return Err(INVALID.into());
    }
    let bytes = if compressed {
        let mut gzip = GzEncoder::new(Vec::new(), Compression::default());
        gzip.write_all(&buf).map_err(disk)?;
        gzip.finish().map_err(disk)?
    } else {
        buf
    };
    if bytes.len() > MAX_INPUT {
        return Err(LIMIT.into());
    }
    let parent = path.parent().ok_or(INVALID)?;
    let mut tmp = tempfile::NamedTempFile::new_in(parent).map_err(disk)?;
    tmp.write_all(&bytes).map_err(disk)?;
    tmp.as_file().sync_all().map_err(disk)?;
    if read_file(path, MAX_INPUT)? != original {
        return Err(super::CHANGED.into());
    }
    super::check_idle(parent)?;
    crate::publish(tmp, path)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn modified_utf8_roundtrip_and_bad_sequences() {
        for name in ["Яркий 🌌 мир", "Привет", "A\0B", "名🌎", "𐐷𐐷"] {
            let encoded = encode(name).unwrap();
            assert_eq!(decode(&encoded[2..]).unwrap(), name);
            assert_eq!(decode(name.as_bytes()).unwrap(), name);
        }
        for bytes in [
            &[0xc0, 0x81][..],
            &[0xc1, 0x81],
            &[0xed, 0xa0, 0x80],
            &[0xc2],
            &[0xe0, 0x80, 0x81],
        ] {
            assert!(decode(bytes).is_none());
        }
    }
    #[test]
    fn name_only_read_at_data_level_and_deeply_nested_or_truncated_nbt_is_rejected() {
        let mut raw = b"\x0a\0\0\x0a\0\x04Data".to_vec();
        raw.extend(b"\x09\0\x01L\x0a\0\0\0\x01\x08\0\x09LevelName\0\x04oops\0");
        raw.extend(b"\x07\0\0\0\0\0\x03abc\x0b\0\0\0\0\0\x01abcd\x0c\0\0\0\0\0\x01abcdefgh");
        raw.extend(b"\x08\0\x09LevelName\0\x02ok\0\0");
        assert_eq!(parse(&raw).unwrap().name.as_deref(), Some("ok"));
        for end in 0..raw.len() {
            assert!(parse(&raw[..end]).is_err());
        }
        raw.truncate(10);
        raw.extend(b"\x07\0\0\x7f\xff\xff\xff\0\0");
        assert!(parse(&raw).is_err());
        raw.truncate(10);
        for _ in 0..100 {
            raw.extend(b"\x0a\0\0");
        }
        raw.extend([0; 102]);
        assert!(parse(&raw).is_err());
    }
}
