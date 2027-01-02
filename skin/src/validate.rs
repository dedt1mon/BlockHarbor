//! Check bounds before decoding. Ancillary chunks can be compressed as
//! well, so strip them before any content is handed to the PNG library.
use super::{INVALID, MAX_BYTES, MAX_IMPORT, SIGNATURE, TOO_LARGE};
use flate2::{Decompress, FlushDecompress, Status};
use std::borrow::Cow;
type Result<T> = std::result::Result<T, &'static str>;

struct Chunk<'a> {
    tag: &'a [u8],
    data: &'a [u8],
    whole: &'a [u8],
}

fn chunk<'a>(input: &mut &'a [u8]) -> Result<Chunk<'a>> {
    let len = u32::from_be_bytes(
        input
            .get(..4)
            .ok_or(INVALID)?
            .try_into()
            .map_err(|_| INVALID)?,
    ) as usize;
    if len > MAX_IMPORT {
        return Err(INVALID);
    }
    let whole = input.get(..len + 12).ok_or(INVALID)?;
    let tag = &whole[4..8];
    if !tag.iter().all(u8::is_ascii_alphabetic)
        || !tag[2].is_ascii_uppercase()
        || crc32fast::hash(&whole[4..8 + len]).to_be_bytes() != whole[8 + len..]
    {
        return Err(INVALID);
    }
    *input = &input[whole.len()..];
    Ok(Chunk {
        tag,
        data: &whole[8..8 + len],
        whole,
    })
}

// Do not allocate an image, collect compressed chunks, or touch any ancillary
// data until both the texture dimensions and PNG layout have been checked.
fn expected(header: &[u8], importing: bool, local_cape: Option<bool>) -> Result<usize> {
    let width = u32::from_be_bytes(header[..4].try_into().map_err(|_| INVALID)?) as usize;
    let height = u32::from_be_bytes(header[4..8].try_into().map_err(|_| INVALID)?) as usize;
    if let Some(cape) = local_cape {
        if !super::local::allowed(width, height, cape) { return Err("SKIN_DIMENSIONS"); }
    } else if !(width == 64 || (importing && super::import_grid(width).is_some()))
        || !(height == width || height == width / 2)
    {
        return Err("SKIN_DIMENSIONS");
    }
    if header[10..12] != [0, 0] || header[12] > 1 {
        return Err(INVALID);
    }
    let channels = match (header[9], header[8]) {
        (0, 1 | 2 | 4 | 8 | 16) | (3, 1 | 2 | 4 | 8) => 1,
        (2, 8 | 16) => 3,
        (4, 8 | 16) => 2,
        (6, 8 | 16) => 4,
        _ => return Err(INVALID),
    };
    let bits = channels * header[8] as usize;
    // Adam7 has independent byte padding and filter bytes on every pass.
    // In particular 1000x500 has only 62 rows in its third pass.
    let pass = |x: usize, y: usize, dx: usize, dy: usize| {
        let cols = (width - x).div_ceil(dx);
        let rows = (height - y).div_ceil(dy);
        rows * (1 + (cols * bits).div_ceil(8))
    };
    Ok(if header[12] == 0 {
        pass(0, 0, 1, 1)
    } else {
        pass(0, 0, 8, 8)
            + pass(4, 0, 8, 8)
            + pass(0, 4, 4, 8)
            + pass(2, 0, 4, 4)
            + pass(0, 2, 2, 4)
            + pass(1, 0, 2, 2)
            + pass(0, 1, 1, 2)
    })
}

// Validate one complete zlib stream across arbitrary IDAT boundaries. No
// concatenated copy of the input or full-size decompression buffer is needed.
struct Stream {
    decoder: Decompress,
    expected: usize,
    done: bool,
    scratch: Vec<u8>,
}
impl Stream {
    fn new(expected: usize) -> Self {
        Self {
            decoder: Decompress::new(true),
            expected,
            done: false,
            scratch: vec![0; (expected + 1).min(32 * 1024)],
        }
    }

    fn chunk(&mut self, mut data: &[u8], finish: bool) -> Result<()> {
        while !data.is_empty() || (finish && !self.done) {
            if self.done {
                return Err(INVALID);
            }
            let before = self.decoder.total_in();
            let produced = self.decoder.total_out() as usize;
            let limit = self.scratch.len().min(self.expected + 1 - produced);
            let status = self.decoder
                .decompress(data, &mut self.scratch[..limit], FlushDecompress::None)
                .map_err(|_| INVALID)?;
            let consumed = (self.decoder.total_in() - before) as usize;
            let written = self.decoder.total_out() as usize;
            if written > self.expected || (consumed == 0 && produced == written && status != Status::StreamEnd) {
                return Err(INVALID);
            }
            self.done = status == Status::StreamEnd;
            data = &data[consumed..];
        }
        if finish && self.decoder.total_out() as usize != self.expected {
            return Err(INVALID);
        }
        Ok(())
    }
}

pub(super) fn image(bytes: &[u8], importing: bool) -> Result<Cow<'_, [u8]>> {
    checked_image(bytes, importing, None)
}

pub(super) fn checked_image(bytes: &[u8], importing: bool, local_cape: Option<bool>) -> Result<Cow<'_, [u8]>> {
    if bytes.len() > if importing { MAX_IMPORT } else { MAX_BYTES } {
        return Err(TOO_LARGE);
    }
    let mut rest = bytes.strip_prefix(SIGNATURE).ok_or(INVALID)?;
    let first = chunk(&mut rest)?;
    if first.tag != b"IHDR" || first.data.len() != 13 {
        return Err(INVALID);
    }
    let size = expected(first.data, importing, local_cape)?;
    let color = first.data[9];
    let depth = first.data[8];

    // Most textures contain no ancillary data. Borrow those directly and
    // allocate a sanitized copy only at the first discarded chunk.
    let mut clean: Option<Vec<u8>> = None;
    let mut palette = 0;
    let mut transparency = false;
    let mut started = false;
    let mut ended = false;
    let mut idat = Stream::new(size);
    loop {
        let c = chunk(&mut rest)?;
        match c.tag {
            b"acTL" | b"fcTL" | b"fdAT" => return Err("ANIMATED_SKIN"),
            b"PLTE" if !started && !transparency && palette == 0 && matches!(color, 2 | 3 | 6) => {
                if !c.data.len().is_multiple_of(3) || !(3..=768).contains(&c.data.len()) {
                    return Err(INVALID);
                }
                palette = c.data.len() / 3;
                if color == 3 && palette > 1 << depth {
                    return Err(INVALID);
                }
            }
            b"tRNS" if !started && !transparency => {
                if !match color {
                    0 => c.data.len() == 2,
                    2 => c.data.len() == 6,
                    3 => (1..=palette).contains(&c.data.len()),
                    _ => false,
                } {
                    return Err(INVALID);
                }
                transparency = true;
            }
            b"tRNS" => return Err(INVALID),
            b"IDAT" if !ended => {
                if color == 3 && palette == 0 {
                    return Err(INVALID);
                }
                started = true;
                idat.chunk(c.data, false)?;
            }
            b"IEND" if rest.is_empty() && c.data.is_empty() && started => {
                idat.chunk(&[], true)?;
                if let Some(mut out) = clean {
                    out.extend_from_slice(c.whole);
                    return Ok(Cow::Owned(out));
                }
                return Ok(Cow::Borrowed(bytes));
            }
            _ if c.tag[0].is_ascii_lowercase() => {
                ended = started;
                if clean.is_none() {
                    let before = bytes.len() - rest.len() - c.whole.len();
                    let mut out = Vec::with_capacity(bytes.len() - c.whole.len());
                    out.extend_from_slice(&bytes[..before]);
                    clean = Some(out);
                }
                continue;
            }
            _ => return Err(INVALID),
        }
        if let Some(out) = clean.as_mut() {
            out.extend_from_slice(c.whole);
        }
    }
}
