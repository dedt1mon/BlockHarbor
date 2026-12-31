//! Shared rules for ZIP readers. A path can become a Windows file name only
//! after the importer also validates its own permitted subdirectories.
use crate::{disk, ensure_real, linked, Result};
use std::fs::{self, File, Metadata};
use std::path::Path;
use zip::{read::ZipFileEntry, CompressionMethod};

/// Inspect the opened handle too. A directory entry may have changed between
/// the path checks and open. Keep this handle through validation and reading.
pub(crate) fn open_local(path: &Path, unsafe_file: &str) -> Result<(File, Metadata)> {
    ensure_real(path)?;
    if !fs::symlink_metadata(path).map_err(disk)?.is_file() {
        return Err(unsafe_file.into());
    }
    let mut options = File::options();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_FLAG_OPEN_REPARSE_POINT, FILE_SHARE_READ,
        };
        options
            .share_mode(FILE_SHARE_READ)
            .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.open(path).map_err(disk)?;
    let meta = file.metadata().map_err(disk)?;
    if linked(&meta) || !meta.is_file() {
        return Err(unsafe_file.into());
    }
    Ok((file, meta))
}

/// Reject links, Windows reparse points, special files and disguised payloads.
pub(crate) fn regular(item: &ZipFileEntry<'_>) -> bool {
    let dir = item.is_dir();
    let mode = item.unix_mode().unwrap_or_default() & 0o170000;
    !item.is_symlink()
        && item.external_attributes() & 0x400 == 0
        && (mode == 0 || mode == if dir { 0o040000 } else { 0o100000 })
        && (!dir || item.size() == 0)
}

/// Deflate can encode long runs of identical bytes, especially in world data.
/// A generous ceiling accommodates this. Stored entries have exact lengths.
pub(crate) fn valid_sizes(item: &ZipFileEntry<'_>) -> bool {
    let compressed = item.compressed_size();
    match item.compression() {
        CompressionMethod::Stored => item.size() == compressed,
        CompressionMethod::Deflated => {
            compressed != 0 && item.size() <= compressed.saturating_mul(1100)
        }
        _ => false,
    }
}

/// Additional checks for paths already validated with safe_part or safe_rel.
/// A non-ASCII short name may occupy more than eight bytes in UTF-8.
pub(crate) fn reserved(part: &str) -> bool {
    let stem = part.split('.').next().unwrap_or_default().trim_end();
    stem.eq_ignore_ascii_case("CLOCK$")
        || stem.rsplit_once('~').is_some_and(|(_, digits)| {
            !digits.is_empty()
                && digits.bytes().all(|n| n.is_ascii_digit())
                && icu_normalizer::ComposingNormalizer::new_nfc()
                    .normalize(stem)
                    .chars()
                    .count()
                    <= 8
        })
}

pub(crate) fn key(rel: &str) -> String {
    icu_normalizer::ComposingNormalizer::new_nfc()
        .normalize(rel)
        .to_uppercase()
        .to_lowercase()
}

/// Sort by components so every family of descendants follows its parent.
/// Count implied directories too, without allocating every full prefix.
pub(crate) fn check_tree(
    paths: &mut [(String, &str, bool)],
    max_nodes: usize,
    conflict: &str,
    limit: &str,
) -> Result<()> {
    paths.sort_unstable_by(|a, b| a.0.split('/').cmp(b.0.split('/')));
    let mut previous: Option<(&str, &str, bool)> = None;
    let mut remaining = max_nodes;
    for (path, original, dir) in paths.iter() {
        let mut shared = 0;
        if let Some((left, first, is_dir)) = previous {
            if left == path
                || (!is_dir && path.strip_prefix(left).is_some_and(|s| s.starts_with('/')))
            {
                return Err(conflict.into());
            }
            shared = left
                .split('/')
                .zip(path.split('/'))
                .take_while(|(l, r)| l == r)
                .count();
            if !first
                .split('/')
                .take(shared)
                .eq(original.split('/').take(shared))
            {
                return Err(conflict.into());
            }
        }
        let created = path.split('/').count() - shared;
        remaining = remaining.checked_sub(created).ok_or(limit)?;
        previous = Some((path, original, *dir));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tree_counts_each_implicit_parent_once() {
        let mut shared = [
            (key("mods/xx/a"), "mods/xx/a", false),
            (key("mods/xx/b"), "mods/xx/b", false),
            (key("mods"), "mods", true),
        ];
        check_tree(&mut shared, 4, "conflict", "limit").unwrap();
        assert_eq!(
            check_tree(&mut shared, 3, "conflict", "limit").unwrap_err(),
            "limit"
        );
        let mut separate = [
            (key("a/b/c/d"), "a/b/c/d", false),
            (key("w/x/y/z"), "w/x/y/z", false),
        ];
        assert_eq!(
            check_tree(&mut separate, 7, "conflict", "limit").unwrap_err(),
            "limit"
        );
    }

    #[test]
    fn short_alias_uses_characters_instead_of_utf8_length() {
        assert!(reserved("ДОКУМ~1.txt"));
        assert!(reserved("МОДЕЛЕ\u{308}~1.txt"));
        assert!(reserved("МОДЫ~12 .zip"));
        assert!(!reserved("Текстуры~1.zip"));
        assert!(!reserved("Тест~.zip"));
    }
}
