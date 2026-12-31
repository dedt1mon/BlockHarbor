//! Recolour the built-in cube directly in its Win32 representation. No
//! decoding, resampling, or filesystem access takes place on the window thread.

/// The same canonical form used by detailColors.logo in the saved preferences.
pub fn parse(value: &str) -> Option<u32> {
    let hex = value.strip_prefix('#')?;
    if hex.len() != 6 || !hex.bytes().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }
    u32::from_str_radix(hex, 16).ok()
}

type Bgr = [u8; 3];

fn mix(a: Bgr, b: Bgr, amount: f64) -> Bgr {
    std::array::from_fn(|i| {
        let base = f64::from(a[i]);
        (base + (f64::from(b[i]) - base) * amount).round() as u8
    })
}

fn luminance([b, g, r]: Bgr) -> f64 {
    let linear = |channel: u8| {
        let c = f64::from(channel) / 255.0;
        if c <= 0.04045 {
            c / 12.92
        } else {
            ((c + 0.055) / 1.055).powf(2.4)
        }
    };
    0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)
}

/// Match the rounding and contrast fallbacks in desktop/ui/appearance.js.
/// Black and white remain usable without flattening the three faces.
fn faces(rgb: u32) -> [Bgr; 3] {
    let [b, g, r, _] = rgb.to_le_bytes();
    let color = [b, g, r];
    let dark = mix(color, [0; 3], 0.34);
    let light = mix(color, [255; 3], 0.49);
    let level = luminance(color) + 0.05;
    let top = if (luminance(light) + 0.05) / level < 1.15 {
        color
    } else {
        light
    };
    let right = if level / (luminance(dark) + 0.05) < 1.15 {
        color
    } else {
        dark
    };
    let left = if top == color || right == color {
        mix(dark, light, 0.37)
    } else {
        color
    };
    [left, top, right]
}

fn recolor(dib: &mut [u8], [left, top, right]: [Bgr; 3]) {
    // The compiled winter frames use a 40-byte BITMAPINFOHEADER and straight
    // BGRA. biSizeImage counts just the pixels, excluding the 1-bit AND mask.
    let size = word(dib, 20);
    for pixel in dib[40..40 + size].as_chunks_mut::<4>().0 {
        if pixel[3] == 0 {
            continue;
        }
        // Recover the original antialiasing weights from red and green.
        // In the winter artwork these are (108,185), (214,245), (66,105).
        // Subtract the right face and invert [(42,80), (148,140)].
        // Clamp ringing from downsampling before renormalising.
        const DET: i32 = 80 * 148 - 42 * 140;
        let r = i32::from(pixel[2]) - 66;
        let g = i32::from(pixel[1]) - 105;
        let l = 148 * g - 140 * r;
        let t = 80 * r - 42 * g;
        let [l, t, d] = [l, t, DET - l - t].map(|w| w.clamp(0, DET));
        let total = l + t + d;
        for i in 0..3 {
            let channel = i32::from(left[i]) * l + i32::from(top[i]) * t + i32::from(right[i]) * d;
            pixel[i] = ((channel + total / 2) / total) as u8;
        }
    }
}

fn word(bytes: &[u8], at: usize) -> usize {
    u32::from_le_bytes(bytes[at..at + 4].try_into().unwrap()) as usize
}

/// Recolour one raw DIB from the embedded winter ICO, preserving its alpha
/// channel and AND mask. Reject incompatible headers without changing memory.
pub fn tint_dib(dib: &mut [u8], rgb: u32) {
    if dib.len() < 40 || word(dib, 0) != 40 {
        return;
    }
    let edge = word(dib, 4);
    if (1..=256).contains(&edge)
        && word(dib, 8) == edge * 2
        && dib[12..20] == [1, 0, 32, 0, 0, 0, 0, 0]
        && word(dib, 20) == edge * edge * 4
        && dib.len() >= 40 + edge * edge * 4
    {
        recolor(dib, faces(rgb));
    }
}

/// An independent, multi-resolution Windows icon for Explorer and shortcuts.
pub fn ico(rgb: u32) -> Vec<u8> {
    let template = super::ICONS[0];
    let mut output = template.to_vec();
    let palette = faces(rgb);
    let count = u16::from_le_bytes([template[4], template[5]]) as usize;
    for entry in template[6..6 + count * 16].as_chunks::<16>().0 {
        let start = word(entry, 12);
        recolor(&mut output[start..start + word(entry, 8)], palette);
    }
    output
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_six_hex_digits_after_the_hash() {
        assert_eq!(parse("#aB012F"), Some(0xab012f));
        assert_eq!(parse("#000000"), Some(0));
        for s in [
            "",
            "112233",
            "#fff",
            "#+00000",
            "#0102ф",
            "#00ffaa11",
            "#ffaa4g",
        ] {
            assert_eq!(parse(s), None);
        }
    }

    #[test]
    fn title_bar_palette_including_contrast_fallbacks() {
        // --logo-left, --logo-top, --logo-right from AppearanceColors.palette.
        for (rgb, expected) in [
            (0, [0x2e2e2e, 0x7d7d7d, 0]),
            (0xffffff, [0xc8c8c8, 0xffffff, 0xa8a8a8]),
            (0x171717, [0x3c3c3c, 0x898989, 0x171717]),
            (0xc81b6a, [0xc81b6a, 0xe38bb3, 0x841246]),
            (0x18f58c, [0x3dc382, 0x18f58c, 0x10a25c]),
            (0x123456, [0x123456, 0x8697a9, 0x0c2239]),
        ] {
            assert_eq!(
                faces(rgb).map(|[b, g, r]| u32::from_le_bytes([b, g, r, 0])),
                expected
            );
        }
    }

    #[test]
    fn window_and_shell_have_identical_pixels_at_all_sizes() {
        let source = super::super::ICONS[0];
        let rgb = 0x123456;
        let result = ico(rgb);
        assert_eq!(result.len(), source.len());
        const END: usize = 6 + 9 * 16;
        assert_eq!(source[..END], result[..END]);
        assert_eq!(&source[..6], &[0, 0, 1, 0, 9, 0]);
        for (entry, n) in source[6..END]
            .as_chunks::<16>()
            .0
            .iter()
            .zip([16, 20, 24, 32, 40, 48, 64, 128, 256])
        {
            let start = word(entry, 12);
            let end = start + word(entry, 8);
            let before = &source[start..end];
            let after = &result[start..end];
            assert_eq!(word(before, 4), n);
            assert_eq!(word(before, 20), n * n * 4);
            assert_eq!(before[..40], after[..40]);
            assert_eq!(before[40 + n * n * 4..], after[40 + n * n * 4..]);
            let mut window = before.to_vec();
            tint_dib(&mut window, rgb);
            assert_eq!(window, after);
            let mut found = [false; 3];
            let colors = faces(rgb);
            for (old, new) in before[40..40 + n * n * 4]
                .as_chunks::<4>()
                .0
                .iter()
                .zip(after[40..].as_chunks::<4>().0)
            {
                assert_eq!(old[3], new[3]);
                if old[3] == 0 {
                    assert_eq!(old, new);
                }
                for (i, base) in [[228, 185, 108], [255, 245, 214], [165, 105, 66]]
                    .iter()
                    .enumerate()
                {
                    if old[3] == 255 && old[..3] == *base {
                        assert_eq!(new[..3], colors[i]);
                        found[i] = true;
                    }
                }
            }
            assert!(found.into_iter().all(|v| v));
        }
    }
}
