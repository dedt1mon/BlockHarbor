//! Optional, read-only thumbnail. Only newly encoded pixels cross IPC.
use super::{open_jar, order, valid_member, Inspection, FABRIC, FORGE, LEGACY, MIB, NEO, QUILT};
use base64::{engine::general_purpose::STANDARD, Engine};
use png::{BitDepth, ColorType, Decoder, Encoder, Limits, Transformations};
use serde_json::Value;
#[cfg(test)]
use std::fs::File;
use std::io::Cursor;
use std::path::Path;

const EDGE: usize = 96;
const PREFIX: &str = "data:image/png;base64,";

pub(super) fn thumbnail(path: &Path, loader: &str) -> Option<String> {
    let image = original(path, loader, EDGE)?;
    let mut bytes = resize(&image)?;
    if bytes.len().div_ceil(3) * 4 + PREFIX.len() > 32 * 1024 {
        bytes = resize_to(&image, 64)?;
        if bytes.len().div_ceil(3) * 4 + PREFIX.len() > 32 * 1024 {
            return None;
        }
    }
    Some(format!("{PREFIX}{}", STANDARD.encode(bytes)))
}

pub(in crate::mods) fn original(path: &Path, loader: &str, edge: usize) -> Option<Vec<u8>> {
    let mut jar = open_jar(path).ok()?;
    let descriptor = order(loader)
        .into_iter()
        .find(|p| jar.index_for_name(p).is_some())?;
    let mut scan = Inspection::default();
    let data = scan.read(&mut jar, descriptor, MIB).ok()?;
    let name = declared(descriptor, &data, edge)?;
    // Some loader descriptors spell archive-relative resources with a leading slash.
    let name = name
        .strip_prefix('/')
        .or_else(|| name.strip_prefix("./"))
        .unwrap_or(&name);
    if !valid_member(name.as_bytes()) || !name.to_ascii_lowercase().ends_with(".png") {
        return None;
    }
    scan.read(&mut jar, name, MIB).ok()
}

fn declared(descriptor: &str, bytes: &[u8], edge: usize) -> Option<String> {
    let s = std::str::from_utf8(bytes)
        .ok()?
        .trim_start_matches('\u{feff}');
    let v: Value = if matches!(descriptor, FORGE | NEO) {
        toml::from_str(s).ok()?
    } else {
        serde_json::from_str(s).ok()?
    };
    let icon = match descriptor {
        FABRIC => &v["icon"],
        QUILT => &v["quilt_loader"]["metadata"]["icon"],
        FORGE | NEO => &v["mods"][0]["logoFile"],
        LEGACY if v.is_array() => &v[0]["logoFile"],
        LEGACY => &v["modList"][0]["logoFile"],
        _ => return None,
    };
    let value = if let Some(s) = icon.as_str() {
        s
    } else {
        icon.as_object()?
            .iter()
            .filter_map(|(k, v)| {
                let size = k.parse::<u32>().ok()?;
                // Prefer the smallest non-upscaled candidate. If all
                // sizes are too small, preserve the largest source.
                let target = edge as u32;
                Some(((size < target, size.abs_diff(target)), v.as_str()?))
            })
            .min_by_key(|t| t.0)?
            .1
    };
    (value.len() <= 4096).then(|| value.to_owned())
}

pub(super) fn resize(input: &[u8]) -> Option<Vec<u8>> {
    resize_to(input, EDGE)
}

pub(in crate::mods) fn resize_to(input: &[u8], edge: usize) -> Option<Vec<u8>> {
    let mut decoder = Decoder::new_with_limits(Cursor::new(input), Limits { bytes: 8 * MIB });
    decoder.set_ignore_text_chunk(true);
    decoder.set_ignore_iccp_chunk(true);
    decoder.set_transformations(Transformations::normalize_to_color8());
    let info = decoder.read_header_info().ok()?;
    if !(1..=1024).contains(&info.width) || !(1..=1024).contains(&info.height) {
        return None;
    }
    let mut reader = decoder.read_info().ok()?;
    if reader.info().animation_control.is_some() {
        return None;
    }
    let len = reader.output_buffer_size()?;
    if len > 4 * MIB {
        return None;
    }
    let mut raw = vec![0; len];
    let frame = reader.next_frame(&mut raw).ok()?;
    reader.finish().ok()?;
    if frame.bit_depth != BitDepth::Eight || frame.color_type == ColorType::Indexed {
        return None;
    }
    let (w, h) = (frame.width as usize, frame.height as usize);
    let n = frame.color_type.samples();
    if w == 0 || h == 0 || w > 1024 || h > 1024 || n * w * h != len {
        return None;
    }
    if !(1..=512).contains(&edge) {
        return None;
    }
    let scale = w.max(h).max(edge);
    let fitted = |side: usize| ((side * edge + scale / 2) / scale).max(1);
    let (width, height) = (fitted(w), fitted(h));
    let mut out = Vec::with_capacity(width * height * 4);
    // Exact-area filtering. Pixels split by a non-integral downscale
    // contribute to both destinations. Premultiply to avoid dark fringes.
    let area = (w * h) as u64;
    for y in 0..height {
        let (top, bottom) = (y * h, (y + 1) * h);
        for x in 0..width {
            let (left, right) = (x * w, (x + 1) * w);
            let mut rgb = [0u64; 3];
            let mut alpha = 0u64;
            for row in top / height..bottom.div_ceil(height) {
                let dy = bottom.min((row + 1) * height) - top.max(row * height);
                for col in left / width..right.div_ceil(width) {
                    let dx = right.min((col + 1) * width) - left.max(col * width);
                    let offset = (row * w + col) * n;
                    let (r, g, b, a) = match &raw[offset..offset + n] {
                        [g] => (*g, *g, *g, 255),
                        [g, a] => (*g, *g, *g, *a),
                        [r, g, b] => (*r, *g, *b, 255),
                        [r, g, b, a] => (*r, *g, *b, *a),
                        _ => return None,
                    };
                    let weight = a as u64 * (dx * dy) as u64;
                    alpha += weight;
                    for (dst, src) in rgb.iter_mut().zip([r, g, b]) {
                        *dst += src as u64 * weight;
                    }
                }
            }
            out.extend(rgb.map(|v| ((v + alpha / 2) / alpha.max(1)) as u8));
            out.push(((alpha + area / 2) / area) as u8);
        }
    }
    let mut png = Vec::new();
    let mut encoder = Encoder::new(&mut png, width as u32, height as u32);
    encoder.set_color(ColorType::Rgba);
    encoder.set_depth(BitDepth::Eight);
    let mut writer = encoder.write_header().ok()?;
    writer.write_image_data(&out).ok()?;
    writer.finish().ok()?;
    Some(png)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use zip::{write::SimpleFileOptions, ZipWriter};

    fn image(w: u32, h: u32) -> Vec<u8> {
        let mut bytes = Vec::new();
        let mut encoder = Encoder::new(&mut bytes, w, h);
        encoder.set_color(ColorType::Grayscale);
        encoder.set_depth(BitDepth::Eight);
        encoder
            .add_text_chunk("Tag".into(), "hidden!".into())
            .unwrap();
        let mut wr = encoder.write_header().unwrap();
        wr.write_image_data(&vec![100; (w * h) as usize]).unwrap();
        wr.finish().unwrap();
        bytes
    }

    fn from_jar(name: &str, data: &[u8]) -> Option<String> {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("logo.jar");
        let mut zip = ZipWriter::new(File::create(&path).unwrap());
        let meta = serde_json::json!({"id":"test","version":"1","icon":name});
        zip.start_file(FABRIC, SimpleFileOptions::default())
            .unwrap();
        zip.write_all(meta.to_string().as_bytes()).unwrap();
        zip.start_file("logo.png", SimpleFileOptions::default())
            .unwrap();
        zip.write_all(data).unwrap();
        drop(zip.finish().unwrap());
        super::super::icon(&path, "fabric")
    }

    #[test]
    fn png_is_resized_and_reencoded_without_metadata() {
        let encoded = from_jar("logo.png", &image(192, 96)).unwrap();
        assert!(encoded.len() <= 32 * 1024);
        let clean = STANDARD
            .decode(encoded.strip_prefix(PREFIX).unwrap())
            .unwrap();
        assert!(!clean.windows(7).any(|s| s == b"hidden!"));
        let mut r = Decoder::new(Cursor::new(clean)).read_info().unwrap();
        let mut rgba = vec![0; r.output_buffer_size().unwrap()];
        let frame = r.next_frame(&mut rgba).unwrap();
        assert_eq!((frame.width, frame.height), (96, 48));
        assert_eq!(&rgba[..4], &[100, 100, 100, 255]);
    }

    #[test]
    fn malformed_external_and_oversized_images_fall_back() {
        let sample = image(16, 16);
        assert!(from_jar("https://example.org/logo.png", &sample).is_none());
        assert!(from_jar("../logo.png", &sample).is_none());
        assert!(from_jar("logo.png", b"<svg/>").is_none());
        assert!(from_jar("logo.png", &image(1025, 1)).is_none());
        assert!(from_jar("logo.png", &vec![0; MIB + 1]).is_none());
    }

    #[test]
    fn incompressible_thumbnail_respects_ipc_budget() {
        let mut bytes = Vec::new();
        let mut encoder = Encoder::new(&mut bytes, 96, 96);
        encoder.set_color(ColorType::Rgba);
        encoder.set_depth(BitDepth::Eight);
        let mut writer = encoder.write_header().unwrap();
        let mut seed = 17u32;
        let noise: Vec<u8> = (0..96 * 96 * 4)
            .map(|_| {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                (seed >> 24) as u8
            })
            .collect();
        writer.write_image_data(&noise).unwrap();
        writer.finish().unwrap();
        assert!(resize(&bytes).unwrap().len() > 32 * 1024);
        let icon = from_jar("logo.png", &bytes).unwrap();
        assert!(icon.len() <= 32 * 1024);
        assert_eq!(icon, from_jar("/logo.png", &bytes).unwrap());
        assert_eq!(icon, from_jar("./logo.png", &bytes).unwrap());
    }

    #[test]
    fn choose_sufficient_source_for_physical_size() {
        let meta = br#"{"icon":{"64":"small.png","256":"large.png","512":"xl.png"}}"#;
        for (edge, expected) in [(64, "small.png"), (96, "large.png"), (192, "large.png"), (384, "xl.png"), (700, "xl.png")] {
            assert_eq!(declared(FABRIC, meta, edge).as_deref(), Some(expected));
        }
    }

    #[test]
    fn non_integral_resize_keeps_alpha_and_never_enlarges() {
        let mut bytes = Vec::new();
        let mut encoder = Encoder::new(&mut bytes, 3, 1);
        encoder.set_color(ColorType::Rgba);
        encoder.set_depth(BitDepth::Eight);
        let mut writer = encoder.write_header().unwrap();
        writer.write_image_data(&[255,0,0,255, 0,255,0,0, 0,0,255,255]).unwrap();
        writer.finish().unwrap();
        let clean = resize_to(&bytes,2).unwrap();
        let mut r = Decoder::new(Cursor::new(clean)).read_info().unwrap();
        let mut rgba=vec![0;r.output_buffer_size().unwrap()];
        r.next_frame(&mut rgba).unwrap();
        assert_eq!(rgba,[255,0,0,170,0,0,255,170]);
        let output=resize_to(&bytes,192).unwrap();
        assert_eq!(&output[16..24], &[0,0,0,3,0,0,0,1]);
    }

    #[test]
    fn descriptor_icon_variants() {
        for (path, raw) in [
            (QUILT, r#"{"quilt_loader":{"metadata":{"icon":"ok.png"}}}"#),
            (
                FABRIC,
                r#"{"icon":{"32":"small.png","96":"ok.png","256":"big.png"}}"#,
            ),
            (FORGE, "[[mods]]\nlogoFile='ok.png'"),
            (NEO, "[[mods]]\nlogoFile='ok.png'"),
            (LEGACY, r#"[{"logoFile":"ok.png"}]"#),
        ] {
            assert_eq!(declared(path, raw.as_bytes(), EDGE).as_deref(), Some("ok.png"));
        }
    }
}
