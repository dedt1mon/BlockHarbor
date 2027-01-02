//! Local chooser / drop only. Nothing here is an accepted Steam payload.
//! The renderer requires integer UV cells. Expand to the next grid upwards
//! using pixel centres, preserving the original in a private local sidecar.
use super::{resample, validate, with_preview, Imported, INVALID, MAX_EDGE, MAX_IMPORT, SIGNATURE, TOO_LARGE};
use base64::{engine::general_purpose::STANDARD, Engine};
use png::{BitDepth, ColorType, Decoder};
use std::io::Cursor;

const SIZE: &str = "SKIN_DIMENSIONS";
#[derive(Clone, Copy)]
enum Layout {
    Full { grid: usize, height: usize },
    // The historical cape net occupies the top-left 22×17 UV units.
    CapeNet { scale: usize },
}
impl Layout {
    fn new(w: usize, h: usize, cape: bool) -> Result<Self, &'static str> {
        if !(16..=MAX_EDGE).contains(&w) || !(8..=MAX_EDGE).contains(&h) {
            return Err(SIZE);
        }
        let grid = w.next_multiple_of(64);
        if w == 2 * h || (!cape && w == h) {
            return Ok(Self::Full { grid, height: if w == h { grid } else { grid / 2 } });
        }
        if cape && w.is_multiple_of(22) && w / 22 <= MAX_EDGE / 64 && h == w / 22 * 17 {
            return Ok(Self::CapeNet { scale: w / 22 });
        }
        Err(SIZE)
    }
    fn expand(self, w: usize, h: usize, read: impl Fn(usize, usize) -> [u8; 4]) -> Result<Vec<u8>, String> {
        match self {
            Self::Full { grid, height } => {
                let from = |p: usize| (2 * p + 1) * w / (2 * grid);
                resample(grid, height, |x, y| read(from(x), from(y)))
            }
            Self::CapeNet { scale } => resample(64 * scale, 32 * scale, |x, y| {
                if x < w && y < h { read(x, y) } else { [0; 4] }
            }),
        }
    }
}

pub(super) fn allowed(w: usize, h: usize, cape: bool) -> bool {
    Layout::new(w, h, cape).is_ok()
}

pub fn local_base64(encoded: &str, cape: bool) -> Result<Imported, String> {
    if encoded.len() > MAX_IMPORT.div_ceil(3) * 4 {
        return Err(TOO_LARGE.into());
    }
    local(STANDARD.decode(encoded).map_err(|_| INVALID)?, cape)
}

pub fn local(bytes: Vec<u8>, cape: bool) -> Result<Imported, String> {
    if bytes.len() > MAX_IMPORT { return Err(TOO_LARGE.into()); }
    let mut image = if bytes.starts_with(SIGNATURE) {
        let w = u32::from_be_bytes(bytes.get(16..20).ok_or(INVALID)?.try_into().unwrap()) as usize;
        let h = u32::from_be_bytes(bytes.get(20..24).ok_or(INVALID)?.try_into().unwrap()) as usize;
        let layout = Layout::new(w, h, cape)?;
        if matches!(layout, Layout::Full { .. }) && super::import_grid(w).is_some() {
            with_preview(&bytes)?
        } else {
            let png = expand_png(&bytes, w, h, layout, cape)?;
            with_preview(&png)?
        }
    } else {
        let png = expand_bitmap(&bytes, cape)?;
        with_preview(&png)?
    };
    if image.preview.as_ref().unwrap_or(&image.canonical) != &bytes {
        image.original = Some(bytes);
    }
    Ok(image)
}

fn expand_png(bytes: &[u8], w: usize, h: usize, layout: Layout, cape: bool) -> Result<Vec<u8>, String> {
    let checked = validate::checked_image(bytes, true, Some(cape))?;
    let mut decoder = Decoder::new(Cursor::new(checked.as_ref()));
    decoder.set_limits(png::Limits { bytes: MAX_IMPORT });
    decoder.set_transformations(png::Transformations::normalize_to_color8());
    let mut reader = decoder.read_info().map_err(|_| INVALID)?;
    let len = reader.output_buffer_size().filter(|n| *n <= w * h * 4).ok_or(INVALID)?;
    let mut raw = vec![0; len];
    let frame = reader.next_frame(&mut raw).map_err(|_| INVALID)?;
    reader.finish().map_err(|_| INVALID)?;
    let channels = frame.color_type.samples();
    if frame.bit_depth != BitDepth::Eight || frame.color_type == ColorType::Indexed
        || frame.buffer_size() != len || len != w * h * channels
        || frame.width as usize != w || frame.height as usize != h {
        return Err(INVALID.into());
    }
    drop(reader);
    drop(checked);
    layout.expand(w, h, |x, y| {
        let i = (w * y + x) * channels;
        match &raw[i..i+channels] {
            [g] => [*g, *g, *g, 255],
            [g, a] => [*g, *g, *g, *a],
            [r, g, b] => [*r, *g, *b, 255],
            [r, g, b, a] => [*r, *g, *b, *a],
            _ => unreachable!(),
        }
    })
}

// Limit bitmap input to uncompressed direct-colour images. Require one
// complete pixel array and reject profiles, external tables or trailing data.
fn expand_bitmap(bytes: &[u8], cape: bool) -> Result<Vec<u8>, String> {
    if bytes.len() < 18 { return Err(INVALID.into()); }
    let word = |p: usize| u16::from_le_bytes([bytes[p], bytes[p+1]]) as usize;
    let dword = |p: usize| u32::from_le_bytes(bytes[p..p+4].try_into().unwrap()) as usize;
    let bmp = bytes.starts_with(b"BM");
    let (w, h, channels, start, top, alpha) = if bmp {
        if bytes.len() < 54 || dword(2) != bytes.len() || dword(6) != 0
            || dword(10) != 54 || dword(14) != 40 || word(26) != 1
            || !matches!(word(28), 24 | 32) || dword(30) != 0 || dword(46) != 0
            || (dword(34) != 0 && dword(34) != bytes.len() - 54) {
            return Err(INVALID.into());
        }
        let height = dword(22) as i32;
        // BI_RGB stores a reserved high byte. Some editors use it as
        // transparency, while Windows fills the entire plane with zeros.
        let alpha = word(28) == 32 && bytes[54..].chunks_exact(4).any(|p| p[3] != 0);
        (dword(18), height.unsigned_abs() as usize, word(28) / 8, 54, height < 0, alpha)
    } else {
        let depth = bytes[16];
        let flags = bytes[17];
        if bytes[1] != 0 || bytes[2] != 2 || bytes[3..8] != [0;5]
            || !matches!(depth, 24 | 32) || flags & 0xd0 != 0
            || !(flags & 15 == 0 || (depth == 32 && flags & 15 == 8)) {
            return Err(INVALID.into());
        }
        (word(12), word(14), depth as usize / 8, 18 + bytes[0] as usize, flags & 32 != 0, flags & 15 == 8)
    };
    let layout = Layout::new(w, h, cape)?;
    let stride = if bmp { (w * channels).next_multiple_of(4) } else { w * channels };
    let end = start + stride * h;
    let rest = bytes.get(end..).ok_or(INVALID)?;
    if !(rest.is_empty() || (!bmp && rest == b"\0\0\0\0\0\0\0\0TRUEVISION-XFILE.\0")) {
        return Err(INVALID.into());
    }
    layout.expand(w, h, |x, y| {
        let i = start + (if top { y } else { h - 1 - y }) * stride + x * channels;
        [bytes[i+2], bytes[i+1], bytes[i], if alpha { bytes[i+3] } else { 255 }]
    })
}
