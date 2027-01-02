//! One skin format for local files, account textures and Steam transfers.
//! Callers associate the model with the texture and force Classic for legacy
//! layouts. Local HD artwork is kept separately from the compact, canonical
//! PNG used for compatibility and the room protocol.
mod validate;
mod local;
pub use local::{local, local_base64};

use base64::{engine::general_purpose::STANDARD, Engine};
use png::{BitDepth, ColorType, Decoder, Encoder};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::io::{Cursor, Write};

pub const MAX_BYTES: usize = 65_536;
/// Local file and drag-and-drop budget. Never propagate this to Steam.
pub const MAX_IMPORT: usize = 32 * 1024 * 1024;
pub const MAX_SCALE: usize = 32;
const MAX_EDGE: usize = 64 * MAX_SCALE;

fn import_grid(width: usize) -> Option<usize> {
    match width {
        1000 => Some(1024),
        2000 => Some(2048),
        64..=MAX_EDGE if width.is_multiple_of(64) => Some(width),
        _ => None,
    }
}

pub fn import_base64(encoded: &str) -> Result<Vec<u8>, String> {
    if encoded.len() > MAX_IMPORT.div_ceil(3) * 4 {
        return Err(TOO_LARGE.into());
    }
    import(&STANDARD.decode(encoded).map_err(|_| INVALID)?)
}

/// Preserve the pixel grid only in an optional, metadata-free local preview.
/// A wardrobe can use both images to distinguish skins with identical
/// downsampled pixels. The wire digest remains that of the canonical PNG.
pub struct Imported {
    pub canonical: Vec<u8>,
    pub preview: Option<Vec<u8>>,
    /// Raw local artwork only. Not a texture for clients or the room.
    pub original: Option<Vec<u8>>,
}
pub fn with_preview(bytes: &[u8]) -> Result<Imported, String> {
    decode(bytes, true, true)
}
pub fn with_preview_base64(encoded: &str) -> Result<Imported, String> {
    if encoded.len() > MAX_IMPORT.div_ceil(3) * 4 {
        return Err(TOO_LARGE.into());
    }
    with_preview(&STANDARD.decode(encoded).map_err(|_| INVALID)?)
}

pub fn import(bytes: &[u8]) -> Result<Vec<u8>, String> {
    Ok(decode(bytes, true, false)?.canonical)
}
const INVALID: &str = "INVALID_SKIN";
const TOO_LARGE: &str = "SKIN_TOO_LARGE";
const SIGNATURE: &[u8; 8] = b"\x89PNG\r\n\x1a\n";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Model {
    Classic,
    Slim,
}

pub fn digest(canonical: &[u8]) -> String {
    hex::encode(Sha256::digest(canonical))
}

/// This inspects the IHDR of an already normalized image.
pub fn legacy(canonical: &[u8]) -> bool {
    canonical.get(16..24) == Some(&[0, 0, 0, 64, 0, 0, 0, 32])
}

pub fn valid_nick(name: &str) -> bool {
    (3..=16).contains(&name.len()) && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

/// Strict standard base64, without a data URI. Bound allocation before decoding.
pub fn normalize_base64(encoded: &str) -> Result<Vec<u8>, String> {
    if encoded.len() > MAX_BYTES.div_ceil(3) * 4 {
        return Err(TOO_LARGE.into());
    }
    normalize(&STANDARD.decode(encoded).map_err(|_| INVALID)?)
}

/// Decode one whitelisted static skin, then rebuild it from RGBA8 pixels.
/// No comments, post-image payload, EXIF, colour profile or APNG can survive.
pub fn normalize(bytes: &[u8]) -> Result<Vec<u8>, String> {
    Ok(decode(bytes, false, false)?.canonical)
}

fn decode(bytes: &[u8], importing: bool, keep_hd: bool) -> Result<Imported, String> {
    let checked = validate::image(bytes, importing)?;
    let mut decoder = Decoder::new(Cursor::new(checked.as_ref()));
    decoder.set_limits(png::Limits {
        bytes: if importing { MAX_IMPORT } else { 1024 * 1024 },
    });
    decoder.set_transformations(png::Transformations::normalize_to_color8());
    let mut reader = decoder.read_info().map_err(|_| INVALID)?;
    let size = reader
        .output_buffer_size()
        .filter(|n| *n <= MAX_EDGE * MAX_EDGE * 4)
        .ok_or(INVALID)?;
    let mut raw = vec![0; size];
    let frame = reader.next_frame(&mut raw).map_err(|_| INVALID)?;
    reader.finish().map_err(|_| INVALID)?;
    if frame.bit_depth != BitDepth::Eight || frame.buffer_size() != size {
        return Err(INVALID.into());
    }

    drop(reader);
    let width = frame.width as usize;
    let grid = import_grid(width).ok_or(INVALID)?;
    let height = grid * frame.height as usize / width;
    let scale = grid / 64;
    let channels = frame.color_type.samples();
    if frame.color_type == ColorType::Indexed || raw.len() != width * frame.height as usize * channels {
        return Err(INVALID.into());
    }
    // Pixel-centre nearest neighbour in both axes. Preserve the very first
    // and last texels, transparent RGB and UV boundaries. The compact texture
    // samples this same grid so reopening the HD version is idempotent.
    let source = |p: usize| (2 * p + 1) * width / (2 * grid);
    let texel = |x: usize, y: usize| {
        let start = (source(y) * width + source(x)) * channels;
        match &raw[start..start + channels] {
            [g] => [*g, *g, *g, 255],
            [g, a] => [*g, *g, *g, *a],
            [r, g, b] => [*r, *g, *b, 255],
            [r, g, b, a] => [*r, *g, *b, *a],
            _ => unreachable!("PNG decoder only returns one to four channels"),
        }
    };
    let mut rgba = Vec::with_capacity(64 * 64 * 4);
    for y in (scale / 2..height).step_by(scale) {
        for x in (scale / 2..grid).step_by(scale) {
            rgba.extend_from_slice(&texel(x, y));
        }
    }
    let preview = if !keep_hd || width == 64 {
        None
    } else if grid == width {
        // Preserve clean PNG bytes, including older wardrobe files, without
        // allocating or recompressing an extra full-frame RGBA buffer.
        drop(raw);
        Some(checked.into_owned())
    } else {
        drop(checked);
        Some(resample(grid, height, texel)?)
    };
    // Stored blocks, no adaptive filters. This keeps the hash stable across
    // CPUs and compressor backends. Even a modern skin fits in 17 KiB.
    let mut result = Vec::with_capacity(17 * 1024);
    let mut encoder = Encoder::new(&mut result, 64, (height / scale) as u32);
    encoder.set_color(ColorType::Rgba);
    encoder.set_depth(BitDepth::Eight);
    encoder.set_compression(png::Compression::NoCompression);
    let mut writer = encoder.write_header().map_err(|_| INVALID)?;
    writer.write_image_data(&rgba).map_err(|_| INVALID)?;
    writer.finish().map_err(|_| INVALID)?;
    Ok(Imported { canonical: result, preview, original: None })
}

/// Non-grid sources are expanded locally. A streaming
/// encoder needs one output row rather than another decoded 16 MiB image.
fn resample(
    width: usize,
    height: usize,
    texel: impl Fn(usize, usize) -> [u8; 4],
) -> Result<Vec<u8>, String> {
    let mut output = Vec::new();
    let mut encoder = Encoder::new(&mut output, width as u32, height as u32);
    encoder.set_color(ColorType::Rgba);
    encoder.set_depth(BitDepth::Eight);
    encoder.set_filter(png::Filter::Sub);
    encoder.set_deflate_compression(png::DeflateCompression::Level(1));
    let mut writer = encoder.write_header().map_err(|_| INVALID)?;
    let mut stream = writer.stream_writer_with_size(64 * 1024).map_err(|_| INVALID)?;
    let mut row = vec![0; width * 4];
    for y in 0..height {
        for (x, pixel) in row.chunks_exact_mut(4).enumerate() {
            pixel.copy_from_slice(&texel(x, y));
        }
        stream.write_all(&row).map_err(|_| INVALID)?;
    }
    stream.finish().map_err(|_| INVALID)?;
    writer.finish().map_err(|_| INVALID)?;
    if output.len() > MAX_IMPORT {
        return Err(TOO_LARGE.into());
    }
    Ok(output)
}

#[cfg(test)]
mod tests;
