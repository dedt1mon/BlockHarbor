use super::*;
use flate2::{write::ZlibEncoder, Compression};
use std::io::Write;

fn packet(tag: &[u8; 4], data: &[u8]) -> Vec<u8> {
    let mut out = (data.len() as u32).to_be_bytes().to_vec();
    out.extend_from_slice(tag);
    out.extend_from_slice(data);
    out.extend_from_slice(&crc32fast::hash(&out[4..]).to_be_bytes());
    out
}
fn compressed(data: &[u8]) -> Vec<u8> {
    let mut z = ZlibEncoder::new(Vec::new(), Compression::fast());
    z.write_all(data).unwrap();
    z.finish().unwrap()
}
fn header(depth: u8, color: u8, adam7: bool) -> Vec<u8> {
    let mut data = SIGNATURE.to_vec();
    data.extend(packet(
        b"IHDR",
        &[0, 0, 0, 64, 0, 0, 0, 64, depth, color, 0, 0, adam7.into()],
    ));
    data
}
fn complete(mut png: Vec<u8>, idat: &[u8]) -> Vec<u8> {
    png.extend(packet(b"IDAT", idat));
    png.extend(packet(b"IEND", &[]));
    png
}
fn fixture(height: u32, color: ColorType, texel: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut enc = Encoder::new(&mut out, 64, height);
    enc.set_color(color);
    enc.set_depth(BitDepth::Eight);
    let mut writer = enc.write_header().unwrap();
    writer
        .write_image_data(&texel.repeat(64 * height as usize))
        .unwrap();
    writer.finish().unwrap();
    out
}
fn pixels(image: &[u8]) -> Vec<u8> {
    let mut r = Decoder::new(Cursor::new(image)).read_info().unwrap();
    let mut out = vec![0; r.output_buffer_size().unwrap()];
    let info = r.next_frame(&mut out).unwrap();
    assert_eq!(info.color_type, ColorType::Rgba);
    assert_eq!(info.bit_depth, BitDepth::Eight);
    out
}

#[test]
fn legacy_layout_and_transparent_colour_survive_two_roundtrips() {
    for h in [32, 64] {
        let input = fixture(h, ColorType::Rgba, &[10, 20, 30, 0]);
        let out = normalize(&input).unwrap();
        assert_eq!(pixels(&out), [10, 20, 30, 0].repeat(64 * h as usize));
        assert_eq!(legacy(&out), h == 32);
        assert!(out.len() < 17 * 1024);
        assert_eq!(normalize(&out).unwrap(), out);
        assert_eq!(normalize_base64(&STANDARD.encode(input)).unwrap(), out);
    }
    assert!(!legacy(&[]));
    assert_eq!(
        digest(b"abc"),
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    );
}

#[test]
fn equivalent_greyscale_rgb_rgba_and_adam7_share_one_digest() {
    let reference = normalize(&fixture(64, ColorType::Rgba, &[11, 11, 11, 255])).unwrap();
    for (color, pixel) in [
        (ColorType::Rgb, &[11u8, 11, 11][..]),
        (ColorType::Grayscale, &[11]),
        (ColorType::GrayscaleAlpha, &[11, 255]),
    ] {
        let image = normalize(&fixture(64, color, pixel)).unwrap();
        assert_eq!(digest(&reference), digest(&image));
    }
    let mut scan = Vec::new();
    for (cols, rows) in [
        (8, 8),
        (8, 8),
        (16, 8),
        (16, 16),
        (32, 16),
        (32, 32),
        (64, 32),
    ] {
        for _ in 0..rows {
            scan.push(0);
            scan.extend([11, 11, 11].repeat(cols));
        }
    }
    let interlaced = complete(header(8, 2, true), &compressed(&scan));
    assert_eq!(normalize(&interlaced).unwrap(), reference);
}

#[test]
fn indexed_one_bit_transparency_and_16_bit_channels() {
    let mut palette = header(1, 3, false);
    palette.extend(packet(b"PLTE", &[111, 90, 25, 30, 140, 100]));
    palette.extend(packet(b"tRNS", &[0, 150]));
    let scan = [0, 85, 85, 85, 85, 85, 85, 85, 85].repeat(64);
    let result = normalize(&complete(palette, &compressed(&scan))).unwrap();
    assert_eq!(
        pixels(&result),
        [111, 90, 25, 0, 30, 140, 100, 150].repeat(2048)
    );
    let wide = [vec![0], [1, 11, 2, 22, 3, 33, 4, 44].repeat(64)]
        .concat()
        .repeat(64);
    let result = normalize(&complete(header(16, 6, false), &compressed(&wide))).unwrap();
    assert_eq!(pixels(&result), [1, 2, 3, 4].repeat(4096));
}

#[test]
fn ancillary_data_is_stripped_and_never_decompressed() {
    let image = fixture(64, ColorType::Rgb, &[0, 0, 0]);
    let hidden = compressed(&vec![0; 2_000_000]);
    let mut edited = image[..33].to_vec();
    edited.extend(packet(
        b"zTXt",
        &[b"private\0\0".as_slice(), &hidden].concat(),
    ));
    edited.extend(packet(b"iCCP", &[b"test\0\0".as_slice(), &hidden].concat()));
    edited.extend(packet(b"tEXt", b"user\0metadata"));
    edited.extend(packet(b"vpAg", b"unknown private ancillary chunk"));
    edited.extend_from_slice(&image[33..]);
    let canonical = normalize(&edited).unwrap();
    assert_eq!(canonical, normalize(&image).unwrap());
    assert_eq!(&canonical[37..41], b"IDAT");
    let end = 45 + u32::from_be_bytes(canonical[33..37].try_into().unwrap()) as usize;
    assert_eq!(&canonical[end..], packet(b"IEND", &[]));
    edited[43] ^= 1;
    assert_eq!(normalize(&edited).unwrap_err(), INVALID);
}

#[test]
fn sized_before_decode_and_no_base64_overflow() {
    assert_eq!(normalize(&vec![0; MAX_BYTES + 1]).unwrap_err(), TOO_LARGE);
    assert_eq!(normalize_base64(&"A".repeat(90000)).unwrap_err(), TOO_LARGE);
    assert_eq!(
        normalize_base64("data:image/png;base64,AAAA").unwrap_err(),
        INVALID
    );
    let mut huge = SIGNATURE.to_vec();
    huge.extend(packet(
        b"IHDR",
        &[127, 255, 255, 255, 127, 255, 255, 255, 8, 6, 0, 0, 0],
    ));
    assert_eq!(normalize(&huge).unwrap_err(), "SKIN_DIMENSIONS");
    let mut max = fixture(64, ColorType::Rgb, &[0, 0, 0]);
    max.splice(
        33..33,
        packet(b"vpAg", &vec![0; MAX_BYTES - max.len() - 12]),
    );
    assert_eq!(max.len(), MAX_BYTES);
    assert!(normalize(&max).is_ok());
    assert_eq!(
        normalize_base64(&STANDARD.encode(&max)).unwrap(),
        normalize(&max).unwrap()
    );
    max.push(0);
    assert_eq!(
        normalize_base64(&STANDARD.encode(max)).unwrap_err(),
        TOO_LARGE
    );
}

#[test]
fn exact_zlib_length_checksum_and_end_of_file() {
    let valid = compressed(&vec![0; 64 * 257]);
    for z in [
        compressed(&vec![0; 64 * 257 + 1]),
        compressed(&vec![0; 64 * 257 - 1]),
        compressed(&vec![0; 2_000_000]),
        valid[..valid.len() - 1].to_vec(),
        [valid.clone(), valid.clone()].concat(),
    ] {
        assert_eq!(
            normalize(&complete(header(8, 6, false), &z)).unwrap_err(),
            INVALID
        );
    }
    let mut bad = valid.clone();
    *bad.last_mut().unwrap() ^= 1;
    assert_eq!(
        normalize(&complete(header(8, 6, false), &bad)).unwrap_err(),
        INVALID
    );
    let png = complete(header(8, 6, false), &valid);
    for end in 0..png.len() {
        assert!(normalize(&png[..end]).is_err());
    }
    assert!(normalize(&[png.as_slice(), b"extra"].concat()).is_err());
    let mut corrupt = png;
    corrupt[45] ^= 1;
    assert!(normalize(&corrupt).is_err());
}

#[test]
fn chunks_must_be_contiguous_static_and_known() {
    let z = compressed(&vec![0; 64 * 257]);
    let mut split = header(8, 6, false);
    split.extend(packet(b"IDAT", &z[..4]));
    assert!(normalize(&complete(split.clone(), &z[4..])).is_ok());
    split.extend(packet(b"tEXt", b"note\0gap"));
    assert!(normalize(&complete(split, &z[4..])).is_err());
    for name in [b"acTL", b"fcTL", b"fdAT"] {
        let mut start = header(8, 6, false);
        start.extend(packet(name, &[0; 8]));
        assert_eq!(
            normalize(&complete(start, &z)).unwrap_err(),
            "ANIMATED_SKIN"
        );
    }
    for name in [b"IHDR", b"BADC", b"IEND", b"tRNS", b"PLTE", b"aa!z"] {
        let mut start = header(8, 6, false);
        start.extend(packet(name, &[]));
        assert_eq!(normalize(&complete(start, &z)).unwrap_err(), INVALID);
    }
}

#[test]
fn model_wire_names_and_player_names() {
    for (model, value) in [(Model::Classic, "\"classic\""), (Model::Slim, "\"slim\"")] {
        assert_eq!(serde_json::to_string(&model).unwrap(), value);
        assert_eq!(serde_json::from_str::<Model>(value).unwrap(), model);
    }
    for name in ["_a0", "DedTimon", "1234567890abcdef"] {
        assert!(valid_nick(name));
    }
    for name in [
        "",
        "12",
        "hello!",
        "1234567890abcdefg",
        "abc\0",
        "имя",
        "xx y",
        "Ste/ve",
    ] {
        assert!(!valid_nick(name));
    }
}

#[test]
fn larger_local_files_are_normalized_before_transfer() {
    for (w, h) in
        (2..=10).flat_map(|factor| [(64 * factor, 64 * factor), (64 * factor, 32 * factor)])
    {
        let mut bytes = Vec::new();
        let mut enc = Encoder::new(&mut bytes, w, h);
        enc.set_color(ColorType::Rgba);
        enc.set_depth(BitDepth::Eight);
        enc.set_compression(png::Compression::NoCompression);
        let mut writer = enc.write_header().unwrap();
        writer
            .write_image_data(&[20u8, 50, 60, 128].repeat((w * h) as usize))
            .unwrap();
        writer.finish().unwrap();
        let output = import_base64(&STANDARD.encode(&bytes)).unwrap();
        assert_eq!(normalize(&output).unwrap(), output);
        assert!(output.len() < MAX_BYTES && normalize(&bytes).is_err());
        assert_eq!(legacy(&output), h * 2 == w);
    }
    let mut big = fixture(64, ColorType::Rgb, &[0, 125, 255]);
    let expected = normalize(&big).unwrap();
    big.splice(
        33..33,
        packet(b"vpAg", &vec![0; MAX_IMPORT - big.len() - 12]),
    );
    assert_eq!(import(&big).unwrap(), expected);
    assert_eq!(normalize(&big).unwrap_err(), TOO_LARGE);
    big.push(0);
    assert_eq!(import(&big).unwrap_err(), TOO_LARGE);
}

#[test]
fn local_hd_inputs_are_bounded_and_preserve_pixel_centres() {
    for (width, height) in [
        (640, 640),
        (640, 320),
        (639, 639),
        (704, 353),
        (640, 319),
        (644, 644),
    ] {
        let mut bytes = Vec::new();
        let mut enc = Encoder::new(&mut bytes, width, height);
        enc.set_color(ColorType::Rgba);
        enc.set_depth(BitDepth::Eight);
        enc.set_compression(png::Compression::NoCompression);
        let mut writer = enc.write_header().unwrap();
        let mut rgba = vec![0u8; (width * height * 4) as usize];
        for y in 0..height {
            for x in 0..width {
                let i = ((y * width + x) * 4) as usize;
                if x % 10 == 5 && y % 10 == 5 {
                    rgba[i..i + 4].copy_from_slice(&[(x / 10) as u8, (y / 10) as u8, 45, 255]);
                }
            }
        }
        writer.write_image_data(&rgba).unwrap();
        writer.finish().unwrap();
        if width != 640 || height % 320 != 0 {
            assert_eq!(import(&bytes).unwrap_err(), "SKIN_DIMENSIONS");
            continue;
        }
        assert!(bytes.len() > 512 * 1024);
        assert!(normalize(&bytes).is_err());
        let normal = import(&bytes).unwrap();
        let output = pixels(&normal);
        assert_eq!(output.len(), (64 * height / 10 * 4) as usize);
        for (n, px) in output.chunks_exact(4).enumerate() {
            assert_eq!(px, [(n % 64) as u8, (n / 64) as u8, 45, 255]);
        }
    }
}

fn hd_fixture(width: u32, height: u32) -> Vec<u8> {
    let mut image = Vec::new();
    let mut enc = Encoder::new(&mut image, width, height);
    enc.set_color(ColorType::Rgba);
    enc.set_depth(BitDepth::Eight);
    enc.set_compression(png::Compression::Fast);
    let mut writer = enc.write_header().unwrap();
    // Thin stripes including the first/last rows, transparency and hidden RGB.
    let mut raw = Vec::with_capacity((width * height * 4) as usize);
    for y in 0..height {
        for x in 0..width {
            raw.extend_from_slice(&[x as u8, y as u8, 177, (x ^ y) as u8]);
        }
    }
    writer.write_image_data(&raw).unwrap();
    writer.finish().unwrap();
    image
}

#[test]
fn hd_grid_preserves_original_and_wire_limits() {
    assert_eq!(MAX_IMPORT, 32 * 1024 * 1024);
    assert_eq!(MAX_BYTES, 65_536);
    for width in [704, 1024, 1984, 2048] {
        for height in [width, width / 2] {
            let bytes = hd_fixture(width, height);
            let detail = with_preview(&bytes).unwrap();
            assert_eq!(detail.preview.as_deref(), Some(bytes.as_slice()));
            assert_eq!(legacy(&detail.canonical), width == height * 2);
            assert_eq!(normalize(&detail.canonical).unwrap(), detail.canonical);
            let half = (width / 128) as u8;
            assert_eq!(&pixels(&detail.canonical)[..4], &[half, half, 177, 0]);
            assert!(detail.canonical.len() < 17 * 1024 && normalize(&bytes).is_err());
        }
    }
}

#[test]
fn decimal_sizes_use_full_extent_and_survive_reimport() {
    for (width, grid) in [(1000usize, 1024usize), (2000, 2048)] {
        for aspect in [1, 2] {
            let height = width / aspect;
            let source = hd_fixture(width as u32, height as u32);
            let first = with_preview(&source).unwrap();
            let hd = first.preview.unwrap();
            assert_eq!(&hd[16..20], &(grid as u32).to_be_bytes());
            assert_eq!(&hd[20..24], &((grid / aspect) as u32).to_be_bytes());
            let image = pixels(&hd);
            let map = |p: usize| ((p * width + width / 2) / grid) as u8;
            for y in 0..grid / aspect {
                for x in [0, 1, grid / 4 - 1, grid / 4, grid / 2, grid - 2, grid - 1] {
                    let i = (y * grid + x) * 4;
                    assert_eq!(&image[i..i+4], &[map(x), map(y), 177, map(x) ^ map(y)]);
                }
            }
            assert_eq!(first.canonical, import(&source).unwrap());
            assert_eq!(legacy(&first.canonical), aspect == 2);
            let second = with_preview(&hd).unwrap();
            assert_eq!(second.canonical, first.canonical);
            assert_eq!(second.preview.as_deref(), Some(hd.as_slice()));
        }
    }
}

fn hd_header(width: u32, height: u32, depth: u8, color: u8, adam7: bool) -> Vec<u8> {
    let mut info = width.to_be_bytes().to_vec();
    info.extend_from_slice(&height.to_be_bytes());
    info.extend_from_slice(&[depth, color, 0, 0, adam7.into()]);
    [SIGNATURE.as_slice(), &packet(b"IHDR", &info)].concat()
}

#[test]
fn hd_rejects_bad_dimensions_before_pixels_and_corrupt_chunks() {
    for (w, h) in [
        (u32::MAX, u32::MAX), (2112, 1056), (2049, 2049), (2000, 999),
        (1000, 1024), (1024, 1023), (0, 0), (999, 999),
    ] {
        let header = hd_header(w, h, 8, 6, false);
        assert_eq!(import(&header).unwrap_err(), "SKIN_DIMENSIONS");
    }
    let mut valid = hd_fixture(2048, 1024);
    let len = valid.len();
    assert!(with_preview(&valid[..len-1]).is_err());
    valid[50] ^= 0x80;
    assert!(with_preview(&valid).is_err());
    let mut apng = hd_header(2048, 2048, 8, 6, false);
    apng.extend(packet(b"acTL", &[0; 8]));
    assert_eq!(import(&apng).unwrap_err(), "ANIMATED_SKIN");
}

#[test]
fn decimal_adam7_indexed_passes_use_independent_padding() {
    let mut png = hd_header(1000, 500, 1, 3, true);
    png.extend(packet(b"PLTE", &[7, 45, 99, 130, 110, 0]));
    png.extend(packet(b"tRNS", &[33, 99]));
    let mut scan = Vec::new();
    for (width, rows) in [
        (125usize, 63), (125, 63), (250, 62), (250, 125),
        (500, 125), (500, 250), (1000, 250),
    ] {
        scan.resize(scan.len() + rows * (1 + width.div_ceil(8)), 0);
    }
    for byte in compressed(&scan) {
        png.extend(packet(b"IDAT", &[byte]));
    }
    png.extend(packet(b"IEND", &[]));
    let image = with_preview(&png).unwrap();
    assert_eq!(pixels(&image.canonical), [7, 45, 99, 33].repeat(64 * 32));
    let hd = pixels(&image.preview.unwrap());
    assert_eq!(hd.len(), 1024 * 512 * 4);
    assert!(hd.chunks_exact(4).all(|p| p == [7, 45, 99, 33]));
}

#[test]
fn hd_16bit_validation_handles_expansion_larger_than_import_bytes() {
    let header = hd_header(2048, 2048, 16, 6, false);
    let row = [vec![0], [1, 11, 2, 22, 3, 33, 4, 44].repeat(2048)].concat();
    let mut z = ZlibEncoder::new(Vec::new(), Compression::fast());
    for _ in 0..2048 {
        z.write_all(&row).unwrap();
    }
    let image = complete(header, &z.finish().unwrap());
    assert_eq!(pixels(&import(&image).unwrap()), [1, 2, 3, 4].repeat(4096));
}

#[test]
fn local_d2_any_scale_preserves_alpha_and_original_but_not_wire_policy() {
    for w in [16u32, 24, 31, 32, 48, 63, 64, 65, 80, 96, 100, 160, 224, 500, 999, 1128, 2000, 2047, 2048] {
        for cape in [false, true] {
            if cape && w % 2 != 0 { continue; }
            let h = if cape { w / 2 } else { w };
            let source = hd_fixture(w, h);
            let image = local(source.clone(), cape).unwrap();
            let artwork = image.preview.as_ref().unwrap_or(&image.canonical);
            let target = w.next_multiple_of(64);
            assert_eq!(u32::from_be_bytes(artwork[16..20].try_into().unwrap()), target);
            assert_eq!(legacy(&image.canonical), cape);
            assert_eq!(normalize(&image.canonical).unwrap(), image.canonical);
            assert_eq!(image.original.as_ref().unwrap_or(artwork), &source);
            if w != 64 { assert!(normalize(&source).is_err()); }
            let rgba = pixels(artwork);
            let nearest = |p| ((2 * p + 1) * w / (2 * target)) as u8;
            for x in 0..target {
                let y = x % (if cape { target / 2 } else { target });
                let i = ((y * target + x) * 4) as usize;
                assert_eq!(&rgba[i..i+4], &[nearest(x), nearest(y), 177, nearest(x) ^ nearest(y)]);
            }
        }
    }
}

#[test]
fn local_d2_padded_cape_preserves_net_without_stretching() {
    for scale in [1, 2, 5, 16, 32] {
        let w = 22 * scale;
        let h = 17 * scale;
        let source = hd_fixture(w, h);
        assert!(local(source.clone(), false).is_err());
        let image = local(source.clone(), true).unwrap();
        assert_eq!(image.original, Some(source));
        let rgba = pixels(image.preview.as_ref().unwrap_or(&image.canonical));
        assert_eq!(rgba.len(), (64 * scale * 32 * scale * 4) as usize);
        let x = w - 1;
        let y = h - 1;
        let i = ((64 * scale * y + x) * 4) as usize;
        assert_eq!(&rgba[i..i+4], &[x as u8, y as u8, 177, (x ^ y) as u8]);
        assert_eq!(&rgba[i+4..i+8], &[0;4]);
        assert_eq!(rgba.last(), Some(&0));
    }
}

#[test]
fn local_d2_bmp_tga_orientation_padding_limits_and_corruption() {
    let mut bmp = vec![0u8; 54];
    bmp[..2].copy_from_slice(b"BM");
    bmp[2..6].copy_from_slice(&(54u32+52*17).to_le_bytes());
    bmp[10] = 54;
    bmp[14] = 40;
    bmp[18] = 17;
    bmp[22] = 17;
    bmp[26] = 1;
    bmp[28] = 24;
    for y in 0..17 {
        bmp.extend([19, 13, y].repeat(17));
        bmp.push(0);
    }
    let skin = local(bmp.clone(), false).unwrap();
    let rgba = pixels(&skin.canonical);
    assert_eq!(&rgba[..4], &[16, 13, 19, 255]);
    assert_eq!(&rgba[rgba.len()-4..], &[0, 13, 19, 255]);
    assert_eq!(skin.original, Some(bmp.clone()));
    assert!(normalize(&bmp).is_err());
    bmp[30] = 1;
    assert!(local(bmp, false).is_err());

    let mut tga = vec![0u8;18];
    tga[2] = 2;
    tga[12] = 48;
    tga[14] = 24;
    tga[16] = 32;
    tga[17] = 40;
    tga.extend([91, 73, 85, 33].repeat(48*24));
    let cape = local_base64(&STANDARD.encode(&tga), true).unwrap();
    assert_eq!(pixels(&cape.canonical), [85, 73, 91, 33].repeat(64*32));
    assert_eq!(cape.original, Some(tga.clone()));
    for n in 0..tga.len() {
        assert!(local(tga[..n].to_vec(), true).is_err());
    }
    tga.push(0);
    assert!(local(tga, true).is_err());
    for (w, h) in [(0,0), (15,15), (33,16), (100,49), (22,16), (2049,2049), (726,561), (u32::MAX,u32::MAX)] {
        assert!(local(hd_header(w,h,8,6,false), true).is_err());
        assert!(local(hd_header(w,h,8,6,false), false).is_err());
    }
    assert!(local(hd_fixture(64,64), true).is_err());
    let mut damaged = hd_fixture(112,56);
    damaged[45] ^= 0x20;
    assert!(local(damaged, true).is_err());
}

#[test]
fn local_d2_peak_near_limit() {
    let mut raw = vec![0u8; 18];
    raw[2] = 2;
    raw[12..14].copy_from_slice(&2047u16.to_le_bytes());
    raw[14..16].copy_from_slice(&2047u16.to_le_bytes());
    raw[16] = 32;
    raw[17] = 40;
    let mut seed = 53u32;
    for _ in 0..2047 * 2047 {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        raw.extend_from_slice(&seed.to_le_bytes());
    }
    let start = std::time::Instant::now();
    let image = local(raw, false).unwrap();
    let preview = image.preview.unwrap();
    assert_eq!(&preview[16..20], &2048u32.to_be_bytes());
    assert!(preview.len() <= MAX_IMPORT);
    println!("TGA 2047×2047 → PNG 2048×2048 + compact 64². {} + {} + {} bytes in {:?}",
        image.original.unwrap().len(), preview.len(), image.canonical.len(), start.elapsed());
}
