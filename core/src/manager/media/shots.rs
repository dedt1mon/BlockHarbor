use super::*;
use crate::{file_identity, packs::native};
use base64::{engine::general_purpose::STANDARD, Engine};
use sha2::{Digest, Sha256};
use std::io::{Cursor, Read, Write};

const MAX: u64 = 32 * 1024 * 1024;
const PAGE: usize = 24;
const TRASH: &str = ".blockharbor-trash";
const BAD: &str =
    "Не удалось открыть PNG. Допускаются обычные скриншоты до 32 МиБ и 36 млн пикселей.";
const EXISTS: &str =
    "В папке уже есть снимок с таким именем. Переименуй его перед восстановлением.";
const PARTIAL: &str =
    "Не все операции завершены. Закрой программы, использующие снимки, и обнови список.";

fn id(s: &str) -> bool {
    s.len() == 32
        && s.bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}
fn png(name: &str) -> bool {
    safe_part(name)
        && Path::new(name)
            .extension()
            .is_some_and(|s| s.eq_ignore_ascii_case("png"))
}

fn resolve(folder: &Path, image: &Image) -> Result<PathBuf> {
    if !png(&image.name) {
        return Err(INVALID.into());
    }
    let path = if image.batch.is_empty() {
        folder.to_owned()
    } else {
        if !id(&image.batch) {
            return Err(INVALID.into());
        }
        folder.join(TRASH).join(&image.batch)
    };
    if !directory(&path)? {
        return Err(CHANGED.into());
    }
    Ok(path.join(&image.name))
}
fn stamp(path: &Path) -> Result<(String, u64, u64)> {
    let meta = leaf(path)?;
    let modified = meta
        .modified()
        .map_err(disk)?
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default();
    let mut sha = Sha256::new();
    sha.update(path.as_os_str().as_encoded_bytes());
    sha.update(meta.len().to_le_bytes());
    sha.update(modified.as_nanos().to_le_bytes());
    sha.update(file_identity(path, &meta).unwrap_or_default().as_bytes());
    Ok((
        hex::encode(sha.finalize()),
        meta.len(),
        modified.as_millis() as u64,
    ))
}
fn checked(folder: &Path, image: &Image) -> Result<(PathBuf, u64)> {
    let path = resolve(folder, image)?;
    let (token, size, _) = stamp(&path)?;
    if image.token != token {
        return Err(CHANGED.into());
    }
    Ok((path, size))
}

pub(super) fn list(
    data: &Path,
    pid: &str,
    slot: u8,
    folder: &Path,
    removed: bool,
    page: u32,
) -> Result<Value> {
    let mut slots = vec![0];
    let runs = data.join("game-runs").join(pid);
    if directory(&runs).unwrap_or(false) {
        for n in 1..=127 {
            if directory(&runs.join(format!("slot-{n}"))).unwrap_or(false) {
                slots.push(n);
            }
        }
    }
    let dir = if removed {
        folder.join(TRASH)
    } else {
        folder.to_path_buf()
    };
    let mut groups = Vec::new();
    let mut skipped = 0u32;
    let mut seen = 0usize;
    let mut tick = || {
        seen += 1;
        if seen > 50_000 {
            Err("Слишком много файлов. Раздели архив скриншотов в проводнике.")
        } else {
            Ok(())
        }
    };
    if directory(&dir)? {
        if removed {
            for entry in fs::read_dir(&dir).map_err(disk)? {
                tick()?;
                let entry = entry.map_err(disk)?;
                let k = entry.file_name().to_string_lossy().into_owned();
                if id(&k) && directory(&entry.path()).unwrap_or(false) {
                    groups.push((entry.path(), k));
                }
            }
        } else {
            groups.push((dir, String::new()));
        }
    }
    let mut rows = Vec::new();
    for (group, batch) in groups {
        // Moving a PNG does not change its modification date. The new
        // directory's creation time records the deletion, even after restart.
        let deleted_at = if removed {
            let meta = fs::symlink_metadata(&group).map_err(disk)?;
            meta.created()
                .or_else(|_| meta.modified())
                .ok()
                .and_then(|time| time.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|delta| delta.as_millis() as u64)
        } else {
            None
        };
        for entry in fs::read_dir(&group).map_err(disk)? {
            tick()?;
            let entry = entry.map_err(disk)?;
            let Some(name) = entry.file_name().to_str().map(str::to_owned) else {
                continue;
            };
            if !png(&name) {
                continue;
            }
            if let Ok((token, size, modified)) = stamp(&entry.path()) {
                rows.push((deleted_at, batch.clone(), modified, name, token, size));
            } else {
                skipped += 1;
            }
        }
    }
    rows.sort_unstable_by(|a, b| b.cmp(a));
    let total = rows.len();
    // Keep each action's exact set together, with the same maximum as
    // validate(). An oversized foreign directory is still paged safely.
    let mut starts = vec![0];
    let mut start = 0;
    for batch in rows.chunk_by(|a, b| a.1 == b.1) {
        let prev = *starts.last().unwrap();
        if start > prev && start + batch.len() - prev > PAGE {
            starts.push(start);
        }
        starts.extend((start + PAGE..start + batch.len()).step_by(PAGE));
        start += batch.len();
    }
    let page = (page as usize).min(starts.len() - 1);
    let first = starts[page];
    let last = starts.get(page + 1).copied().unwrap_or(total);
    let entries=rows.into_iter().skip(first).take(last-first).map(|(deleted_at,batch,modified,name,token,size)|{
        json!({"image":Image{name,batch,token},"modified":modified,"size":size,"deletedAt":deleted_at})
    }).collect::<Vec<_>>();
    Ok(
        json!({"items":entries,"slots":slots,"slot":slot,"removed":removed,"page":page,"pages":starts.len(),"total":total,"skipped":skipped}),
    )
}
pub(super) fn read(folder: &Path, image: &Image) -> Result<Vec<u8>> {
    let (path, size) = checked(folder, image)?;
    if !(1..=MAX).contains(&size) {
        return Err(BAD.into());
    }
    let file = fs::File::open(&path).map_err(disk)?;
    let info = file.metadata().map_err(disk)?;
    if !info.is_file() || !profiles::one_link(&path, &info) {
        return Err(INVALID.into());
    }
    let mut bytes = Vec::new();
    file.take(MAX + 1).read_to_end(&mut bytes).map_err(disk)?;
    if size != bytes.len() as u64 || checked(folder, image)?.1 != size {
        return Err(CHANGED.into());
    }
    Ok(bytes)
}

// Each destination pixel is an exact weighted box over source pixels. Work
// in the integer grid of the destination size and premultiply before summing
// so that wholly transparent pixels do not tint the borders of opaque ones.
fn thumbnail(
    input: &[u8],
    channels: usize,
    (width, height): (usize, usize),
    (tw, th): (usize, usize),
) -> Vec<u8> {
    let has_alpha = matches!(channels, 2 | 4);
    let colors = channels - usize::from(has_alpha);
    let area = (width * height) as u64;
    let mut out = Vec::with_capacity(tw * th * channels);
    for y in 0..th {
        let (top, bottom) = (y * height, (y + 1) * height);
        for x in 0..tw {
            let (left, right) = (x * width, (x + 1) * width);
            let mut sums = [0u64; 3];
            let mut alpha = 0u64;
            for sy in top / th..bottom.div_ceil(th) {
                let dy = bottom.min((sy + 1) * th) - top.max(sy * th);
                for sx in left / tw..right.div_ceil(tw) {
                    let dx = right.min((sx + 1) * tw) - left.max(sx * tw);
                    let base = (sy * width + sx) * channels;
                    let a = if has_alpha { input[base + colors] as u64 } else { 1 };
                    let weight = (dx * dy) as u64 * a;
                    alpha += weight;
                    for c in 0..colors {
                        sums[c] += weight * u64::from(input[base + c]);
                    }
                }
            }
            for sum in &sums[..colors] {
                out.push(((sum + alpha / 2) / alpha.max(1)) as u8);
            }
            if has_alpha {
                out.push(((alpha + area / 2) / area) as u8);
            }
        }
    }
    out
}

// Never forward ancillary chunks, oversized raw PNGs or animations to WebView.
// A large preview uses all validated pixels. No 1600px intermediate copy.
pub(super) fn preview(raw: &[u8], large: bool, edge: Option<u16>) -> Result<Value> {
    let mut decoder = png::Decoder::new(Cursor::new(raw));
    decoder.set_limits(png::Limits {
        bytes: 64 * 1024 * 1024,
    });
    decoder.set_ignore_text_chunk(true);
    decoder.set_ignore_iccp_chunk(true);
    decoder.set_transformations(png::Transformations::normalize_to_color8());
    let info = decoder.read_header_info().map_err(|_| BAD)?;
    let (w, h) = (info.width, info.height);
    if !(1..=16384).contains(&w) || !(1..=16384).contains(&h) || w * h > 36_000_000 {
        return Err(BAD.into());
    }
    let mut reader = decoder.read_info().map_err(|_| BAD)?;
    if reader.info().animation_control.is_some() {
        return Err(BAD.into());
    }
    let mut frame = vec![
        0;
        reader
            .output_buffer_size()
            .filter(|n| *n <= 144_000_000)
            .ok_or(BAD)?
    ];
    let result = reader.next_frame(&mut frame).map_err(|_| BAD)?;
    reader.finish().map_err(|_| BAD)?;
    if result.width != w || result.height != h || result.bit_depth != png::BitDepth::Eight {
        return Err(BAD.into());
    }
    let channels = result.color_type.samples();
    if frame.len() != w as usize * h as usize * channels {
        return Err(BAD.into());
    }
    let side = w.max(h);
    let bound = if large {
        side
    } else {
        u32::from(edge.unwrap_or(320).clamp(64, 2048)).min(side)
    };
    let tw = ((w * bound + side / 2) / side).max(1);
    let th = ((h * bound + side / 2) / side).max(1);
    let pixels = if bound == side {
        frame
    } else {
        thumbnail(&frame, channels, (w as usize, h as usize), (tw as usize, th as usize))
    };
    let mut out = Vec::new();
    let mut encoder = png::Encoder::new(&mut out, tw, th);
    encoder.set_color(result.color_type);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.set_compression(png::Compression::Fast);
    let mut writer = encoder.write_header().map_err(|_| BAD)?;
    writer.write_image_data(&pixels).map_err(|_| BAD)?;
    writer.finish().map_err(|_| BAD)?;
    drop(pixels);
    let mut reply = json!({"width":w,"height":h,"previewWidth":tw,"previewHeight":th});
    reply["png"] = Value::String(STANDARD.encode(out));
    Ok(reply)
}

pub(super) fn save(data: &Path, _name: &str, raw: &[u8]) -> Result<Value> {
    preview(raw, false, None)?;
    #[cfg(windows)]
    let dest = native::screenshot_path(
        Path::new(_name)
            .file_stem()
            .and_then(|x| x.to_str())
            .ok_or(INVALID)?,
    )?;
    #[cfg(not(windows))]
    let dest = std::env::var_os("BH_TEST_SCREENSHOT_SAVE")
        .filter(|p| !p.is_empty())
        .map(PathBuf::from);
    let Some(path) = dest else {
        return Ok(Value::Bool(false));
    };
    write_png(data, &path, raw)?;
    Ok(Value::Bool(true))
}

fn write_png(data: &Path, path: &Path, raw: &[u8]) -> Result<()> {
    native::check_output(path, data, "png")?;
    let mut tmp = tempfile::NamedTempFile::new_in(path.parent().ok_or(INVALID)?).map_err(disk)?;
    tmp.write_all(raw).map_err(disk)?;
    tmp.as_file().sync_all().map_err(disk)?;
    native::check_output(path, data, "png")?;
    tmp.persist_noclobber(path).map_err(|e| disk(e.error))?;
    Ok(())
}

const NO_DOWNLOADS: &str = "Папка загрузок недоступна.";

#[cfg(windows)]
pub(crate) fn downloads() -> Result<PathBuf> {
    use std::{ffi::OsString, os::windows::ffi::OsStringExt, ptr};
    use windows_sys::Win32::{
        System::Com::CoTaskMemFree,
        UI::Shell::{FOLDERID_Downloads, SHGetKnownFolderPath},
    };
    let mut buffer = ptr::null_mut();
    // SAFETY: the shell produces a NUL-terminated string in the task allocator.
    // Release that allocation even if the lookup reports a failing HRESULT.
    unsafe {
        let hr = SHGetKnownFolderPath(&FOLDERID_Downloads, 0, ptr::null_mut(), &mut buffer);
        if buffer.is_null() {
            return Err(NO_DOWNLOADS.into());
        }
        let path = if hr >= 0 {
            let mut n = 0;
            while *buffer.add(n) != 0 {
                n += 1;
            }
            Some(PathBuf::from(OsString::from_wide(
                std::slice::from_raw_parts(buffer, n),
            )))
        } else {
            None
        };
        CoTaskMemFree(buffer.cast());
        path.ok_or_else(|| NO_DOWNLOADS.into())
    }
}

#[cfg(not(windows))]
pub(crate) fn downloads() -> Result<PathBuf> {
    // Test adapter only. No path is accepted from a WebView request.
    std::env::var_os("BH_TEST_SCREENSHOT_DOWNLOADS")
        .map(PathBuf::from)
        .ok_or_else(|| NO_DOWNLOADS.into())
}

pub(super) fn download_to(data: &Path, dir: &Path, name: &str, raw: &[u8]) -> Result<Value> {
    if !png(name) || !dir.is_absolute() || !directory(dir)? {
        return Err(INVALID.into());
    }
    preview(raw, false, None)?;
    let stem = Path::new(name)
        .file_stem()
        .and_then(|n| n.to_str())
        .ok_or(INVALID)?;
    for i in 0..=999 {
        let candidate = if i == 0 {
            name.into()
        } else {
            format!("{stem} ({i}).png")
        };
        let dest = dir.join(&candidate);
        ensure_real(&dest)?;
        if dest.try_exists().map_err(disk)? {
            continue;
        }
        write_png(data, &dest, raw)?;
        return Ok(json!({"name":candidate}));
    }
    Err("Файл с таким именем уже существует. Выбери другое имя.".into())
}

pub(super) fn validate(folder: &Path, images: &[Image], action: Action) -> Result<u64> {
    if !(1..=PAGE).contains(&images.len()) {
        return Err("Выбери снимки на текущей странице.".into());
    }
    let mut names = std::collections::BTreeSet::new();
    let mut bytes = 0u64;
    for image in images {
        if matches!(action, Action::Trash) != image.batch.is_empty() {
            return Err(INVALID.into());
        }
        let (path, size) = checked(folder, image)?;
        let key = if matches!(action, Action::Restore) {
            folder.join(&image.name)
        } else {
            path
        };
        if !names.insert(key.to_string_lossy().to_lowercase()) {
            return Err(EXISTS.into());
        }
        if matches!(action, Action::Restore)
            && folder.join(&image.name).try_exists().map_err(disk)?
        {
            return Err(EXISTS.into());
        }
        bytes = bytes.checked_add(size).ok_or(INVALID)?;
    }
    Ok(bytes)
}

fn move_one(src: &Path, dst: &Path) -> Result<()> {
    ensure_real(dst)?;
    // A hard link is only used to provide a no-replace move inside one
    // volume. A failed unlink keeps the original available.
    if dst.try_exists().map_err(disk)? {
        return Err(EXISTS.into());
    }
    fs::hard_link(src, dst).map_err(disk)?;
    if let Err(e) = fs::remove_file(src) {
        let _ = fs::remove_file(dst);
        return Err(disk(e));
    }
    Ok(())
}

pub(super) fn apply(folder: &Path, images: &[Image], action: Action) -> Result<()> {
    validate(folder, images, action)?;
    let target = if matches!(action, Action::Trash) {
        let trash = folder.join(TRASH);
        if !directory(&trash)? {
            fs::create_dir(&trash).map_err(disk)?;
        }
        if !directory(&trash)? {
            return Err(INVALID.into());
        }
        let group = trash.join(uuid::Uuid::new_v4().simple().to_string());
        fs::create_dir(&group).map_err(disk)?;
        group
    } else {
        folder.to_path_buf()
    };
    let mut moved = Vec::<(PathBuf, PathBuf)>::new();
    for image in images {
        let handle = || -> Result<Option<(PathBuf, PathBuf)>> {
            let (path, _) = checked(folder, image)?;
            if matches!(action, Action::Erase) {
                fs::remove_file(path).map_err(disk)?;
                Ok(None)
            } else {
                let dest = target.join(&image.name);
                move_one(&path, &dest)?;
                Ok(Some((path, dest)))
            }
        };
        match handle() {
            Ok(Some(pair)) => moved.push(pair),
            Ok(None) => (),
            Err(e) => {
                for (src, dst) in moved.into_iter().rev() {
                    move_one(&dst, &src).map_err(|_| PARTIAL)?;
                }
                return Err(if matches!(action, Action::Erase) {
                    PARTIAL.into()
                } else {
                    e
                });
            }
        }
    }
    if !matches!(action, Action::Trash) {
        for image in images {
            let dir = folder.join(TRASH).join(&image.batch);
            if directory(&dir).unwrap_or(false) {
                let _ = fs::remove_dir(dir);
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod rendition_tests {
    use super::*;

    #[test]
    fn gallery_area_sampling_preserves_transparency_and_fractional_coverage() {
        // Opaque white beside transparent blue must produce half-opaque white.
        let rgba = [255, 255, 255, 255, 0, 0, 255, 0];
        assert_eq!(thumbnail(&rgba, 4, (2, 1), (1, 1)), [255, 255, 255, 128]);
        assert_eq!(thumbnail(&[9, 0, 7, 0], 2, (1, 2), (1, 1)), [0, 0]);
        assert_eq!(thumbnail(&[0, 150, 255], 1, (3, 1), (2, 1)), [50, 220]);
        assert_eq!(thumbnail(&[210, 20, 0, 0, 40, 20], 3, (1, 2), (1, 1)), [105, 30, 10]);
    }

    #[test]
    fn gallery_viewer_keeps_all_original_pixels_and_bounds_grid_requests() {
        let mut png = Vec::new();
        let mut encoder = png::Encoder::new(&mut png, 2304, 360);
        encoder.set_color(png::ColorType::Rgba);
        let mut writer = encoder.write_header().unwrap();
        let original = (0..2304 * 360 * 4).map(|n| (n % 251) as u8).collect::<Vec<_>>();
        writer.write_image_data(&original).unwrap();
        writer.finish().unwrap();
        for (large, edge, expected) in [
            (false, None, 320), (false, Some(640), 640), (false, Some(65535), 2048),
            (true, Some(64), 2304),
        ] {
            let result = preview(&png, large, edge).unwrap();
            let raw = STANDARD.decode(result["png"].as_str().unwrap()).unwrap();
            let mut reader = png::Decoder::new(Cursor::new(raw)).read_info().unwrap();
            assert_eq!(reader.info().width, expected);
            assert_eq!(reader.info().height, expected * 5 / 32);
            if large {
                let mut copy = vec![0; reader.output_buffer_size().unwrap()];
                reader.next_frame(&mut copy).unwrap();
                assert_eq!(copy, original);
            }
        }
    }
}
