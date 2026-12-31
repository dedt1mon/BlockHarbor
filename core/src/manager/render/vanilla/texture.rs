//! Build a display copy with the correct arm UV layout. The original
//! wardrobe texture and the Steam payload retain their original digest.
use super::*;
use std::io::Cursor;

fn arm(model: Model) -> usize {
    match model {
        Model::Slim => 3,
        Model::Classic => 4,
    }
}

// A limb has six faces. Remap each separately, never sampling across its
// edges. Old 64x32 skins use the right arm and leg mirrored on the left.
fn limb(
    input: &[u8],
    output: &mut [u8],
    src: (usize, usize, usize),
    dst: (usize, usize, usize),
    mirror: bool,
) {
    let scale = (output.len() / 4).isqrt() / 64;
    let stride = scale * 64;
    let (sx, sy, sw) = src;
    let (dx, dy, dw) = dst;
    let mut face = |x: usize, u: usize, top: usize, w: usize, width: usize, h: usize| {
        let w = w * scale;
        let width = width * scale;
        for row in top * scale..(top + h) * scale {
            for col in 0..width {
                let px = (2 * col + 1) * w / (2 * width);
                let from = ((sy * scale + row) * stride + (sx + x) * scale + if mirror { w - 1 - px } else { px }) * 4;
                let to = ((dy * scale + row) * stride + (dx + u) * scale + col) * 4;
                output[to..to + 4].copy_from_slice(&input[from..from + 4]);
            }
        }
    };
    face(4, 4, 0, sw, dw, 4);
    face(4 + sw, 4 + dw, 0, sw, dw, 4);
    face(if mirror { 4 + sw } else { 0 }, 0, 4, 4, 4, 12);
    face(4, 4, 4, sw, dw, 12);
    face(if mirror { 0 } else { 4 + sw }, 4 + dw, 4, 4, 4, 12);
    face(8 + sw, 8 + dw, 4, sw, dw, 12);
}

// Some editors export a slim layout without carrying its model flag. Use
// both arm gutters and actual painted pixels to distinguish this from one
// damaged classic sleeve. Preserve the user's target model in either case.
fn source_width(pixels: &[u8], model: Model) -> usize {
    let scale = (pixels.len() / 4).isqrt() / 64;
    let width = scale * 64;
    let slim = [(40, 16), (32, 48)].iter().all(|&(x, y)| {
        let painted = |left: usize, top: usize, w: usize, h: usize| {
            (top*scale..(top+h)*scale).any(|v|
                (left*scale..(left+w)*scale).any(|u|
                    pixels[((y*scale+v)*width+x*scale+u)*4+3] != 0
                )
            )
        };
        !painted(14,4,2,12) && !painted(10,0,2,4) && painted(13,4,1,12)
    });
    if slim {
        3
    } else {
        arm(model)
    }
}

// An empty base layer must not turn into a black rectangle when the game
// forces alpha to 255. Fill only missing texels from the same UV face.
// A visible black pixel is intentional. Overlays never become opaque.
fn repair_face(pixels: &mut [[u8; 4]], start: usize, w: usize, h: usize, fallback: [u8; 4]) {
    let stride = pixels.len().isqrt();
    let at = |i: usize| start + (i / w) * stride + i % w;
    if (0..w * h).all(|i| pixels[at(i)][3] != 0) {
        return;
    }
    let mut queue = std::collections::VecDeque::with_capacity(w * h);
    for i in 0..w * h {
        if pixels[at(i)][3] != 0 {
            queue.push_back(i);
        }
    }
    if queue.is_empty() {
        for i in 0..w * h {
            pixels[at(i)] = fallback;
        }
        return;
    }
    while let Some(i) = queue.pop_front() {
        let color = pixels[at(i)];
        let mut paint = |j| {
            if pixels[at(j)][3] == 0 {
                pixels[at(j)] = color;
                queue.push_back(j);
            }
        };
        if i % w > 0 {
            paint(i - 1);
        }
        if i % w + 1 < w {
            paint(i + 1);
        }
        if i >= w {
            paint(i - w);
        }
        if i + w < w * h {
            paint(i + w);
        }
    }
}

fn repair(raw: &mut [u8], arm: usize) {
    let pixels = raw.as_chunks_mut::<4>().0;
    // The chin, then torso, supplies a last resort if an entire part is
    // absent. A fully blank export has no colour to recover.
    let stride = pixels.len().isqrt();
    let scale = stride / 64;
    let mut fallback = pixels[(30 * stride + 24) * scale];
    if fallback[3] == 0 {
        fallback = pixels
            .iter()
            .copied()
            .find(|p| p[3] != 0)
            .unwrap_or([183, 140, 110, 255]);
    }
    for (x, y, ox, oy, w, d, h) in [
        (0, 0, 32, 0, 8, 8, 8),
        (16, 16, 16, 32, 8, 4, 12),
        (40, 16, 40, 32, arm, 4, 12),
        (32, 48, 48, 48, arm, 4, 12),
        (0, 16, 0, 32, 4, 4, 12),
        (16, 48, 0, 48, 4, 4, 12),
    ] {
        let base = (y * stride + x) * scale;
        let outer = (oy * stride + ox) * scale;
        let (w, d, h) = (w * scale, d * scale, h * scale);
        let faces = [
            (d, w, d),
            (d + w, w, d),
            (stride * d, d, h),
            (stride * d + d, w, h),
            (stride * d + d + w, d, h),
            (stride * d + 2 * d + w, w, h),
        ];
        for (offset, width, height) in faces {
            for j in 0..height {
                for i in 0..width {
                    let p = offset + stride * j + i;
                    if pixels[base + p][3] == 0 && pixels[outer + p][3] != 0 {
                        pixels[base + p] = pixels[outer + p];
                    }
                }
            }
        }
        let center = base + stride * (d + h - 2 * scale) + d + w / 2;
        let local = std::iter::once(center)
            .chain(
                faces
                    .into_iter()
                    .flat_map(|(o, a, b)| (0..a * b).map(move |i| base + o + (i / a) * stride + i % a)),
            )
            .map(|p| pixels[p])
            .find(|c| c[3] != 0);
        if let Some(color) = local.filter(|_| x == 0 && y == 0) {
            fallback = color;
        }
        for (offset, width, height) in faces {
            repair_face(
                pixels,
                base + offset,
                width,
                height,
                local.unwrap_or(fallback),
            );
        }
    }
}

pub(super) fn rgba(png: &[u8], source: Model, target: Model) -> Result<Vec<u8>> {
    let canonical = normalize(png)?;
    let old = legacy(&canonical);
    let mut reader = png::Decoder::new(Cursor::new(&canonical))
        .read_info()
        .map_err(|_| INVALID)?;
    let mut pixels = vec![0u8; 64 * 64 * 4];
    reader.next_frame(&mut pixels).map_err(|_| INVALID)?;
    Ok(layout(pixels, old, source, target, 1))
}

fn layout(mut pixels: Vec<u8>, old: bool, source: Model, target: Model, scale: usize) -> Vec<u8> {
    let stride = scale * 64;
    // Vanilla's normal player loader makes base layers opaque. Textures in
    // a resource pack skip that loader, so do the same for the base only.
    if old {
        let hat = (0..16*scale).flat_map(|y| (32*scale..stride).map(move |x| (stride * y + x) * 4 + 3));
        if hat.clone().all(|i| pixels[i] >= 128) {
            for i in hat {
                pixels[i] = 0;
            }
        }
    }
    let mut output = pixels.clone();
    let sw = if old {
        4
    } else {
        source_width(&pixels, source)
    };
    let dw = arm(target);
    if old {
        limb(&pixels, &mut output, (0, 16, 4), (16, 48, 4), true);
        limb(&pixels, &mut output, (40, 16, 4), (32, 48, dw), true);
    }
    if sw != dw {
        for (x, y) in [(40, 16), (40, 32), (32, 48), (48, 48)] {
            if !old || y == 16 {
                limb(&pixels, &mut output, (x, y, sw), (x, y, dw), false);
            }
        }
    }
    if !old {
        // A 64x32 image is sometimes saved on a taller transparent canvas.
        // Mirror intact limbs in either direction before repairing tiny gaps.
        for (a, b, original) in [
            ((0, 16, 4), (16, 48, 4), 4),
            ((40, 16, dw), (32, 48, dw), sw),
        ] {
            let present = |(x, y, width): (usize, usize, usize)| {
                (4*scale..16*scale).any(|j| {
                    (0..(8 + 2 * width)*scale).any(|i| output[4 * ((y*scale + j) * stride + x*scale + i) + 3] != 0)
                })
            };
            let (from, to) = match (present(a), present(b)) {
                (true, false) => (a, b),
                (false, true) => (b, a),
                _ => continue,
            };
            limb(&pixels, &mut output, (from.0, from.1, original), to, true);
        }
    }
    repair(&mut output, dw);
    for (x, y, width) in [(0, 0, 32), (0, 16, 48 + 2 * dw), (16, 48, 24 + 2 * dw)] {
        for row in y*scale..(y+16)*scale {
            for col in x*scale..(x+width)*scale {
                output[4 * (stride * row + col) + 3] = 255;
            }
        }
    }
    output
}

// Use the very same UV and transparency rules on the full pixel grid.
// The compact sample authenticates the ownership/layout pairing; never hand
// an untrusted peer PNG, metadata or compressed payload directly to Java.
pub(super) fn detail(png: &[u8], base: &[u8], model: Option<Model>) -> Option<(usize,Vec<u8>)> {
    let width=u32::from_be_bytes(png.get(16..20)?.try_into().ok()?) as usize;
    if !(128..=2048).contains(&width) || width % 64 != 0 {return None;}
    let old = legacy(base);
    if model.is_none() && !old {return None;}
    let len = width*width*if model.is_some(){4}else{2};
    let imported = bh_skin::with_preview(png).ok()?;
    if imported.canonical != base {return None;}
    let safe=imported.preview?;
    let mut decoder=png::Decoder::new(Cursor::new(&safe));
    decoder.set_limits(png::Limits{bytes:bh_skin::MAX_IMPORT});
    decoder.set_transformations(png::Transformations::normalize_to_color8());
    let mut reader=decoder.read_info().ok()?;
    let n=reader.output_buffer_size()?;
    if n > len {return None;}
    let mut raw=vec![0;n];
    let frame=reader.next_frame(&mut raw).ok()?;
    if frame.width as usize!=width || frame.height as usize!=if old {width/2}else{width} || frame.bit_depth!=png::BitDepth::Eight || frame.buffer_size()!=n {return None;}
    let mut rgba=if frame.color_type==png::ColorType::Rgba {raw} else {
        let mut pixels=Vec::with_capacity(len);
        for texel in raw.chunks_exact(frame.color_type.samples()) {
            pixels.extend_from_slice(&match texel {
                [g] => [*g,*g,*g,255],
                [g,a] => [*g,*g,*g,*a],
                [r,g,b] => [*r,*g,*b,255],
                _=>return None,
            });
        }
        pixels
    };
    rgba.resize(len,0);
    let scale=width/64;
    Some((scale,match model {
        Some(arms)=>layout(rgba, old, arms, arms, scale),
        None=>rgba,
    }))
}


pub(super) fn adapt(png: &[u8], source: Model, target: Model) -> Result<Vec<u8>> {
    let output = rgba(png, source, target)?;
    encode(&output,64)
}

pub(super) fn encode(output: &[u8], width: u32) -> Result<Vec<u8>> {
    let mut buf = vec![];
    let mut encoder = png::Encoder::new(&mut buf, width, output.len() as u32/(4*width));
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.set_compression(png::Compression::NoCompression);
    let mut writer = encoder.write_header().map_err(|_| INVALID)?;
    writer.write_image_data(output).map_err(|_| INVALID)?;
    writer.finish().map_err(|_| INVALID)?;
    Ok(buf)
}
