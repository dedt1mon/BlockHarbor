//! The inventory is deterministic and includes empty directories. All paths in
//! manifests use '/' even on Windows. The source field is only used in memory,
//! while mapping 3.x files into a newly allocated profile.
use crate::{archives, disk, ensure_real, linked, profiles, safe_part, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Component, Path, PathBuf};

const MAX_NODES: usize = 500_000;
const MAX_MANIFEST: usize = 64 * 1024 * 1024;
const MAX_BYTES: u64 = 4 * 1024 * 1024 * 1024 * 1024;
const CHUNK: usize = 512 * 1024;
const LIMIT: &str = "Слишком много данных или слишком длинный путь для одной копии.";
const INVALID: &str = "Список файлов резервной копии повреждён.";
const UNSAFE: &str = "В данных есть ссылка, специальный файл или недопустимое имя для Windows.";
const CONFLICT: &str = "Имена файлов совпадают в Windows. Переименуй один из файлов.";
const CHANGED: &str =
    "Файлы изменились или повреждены. Закрой игру и лаунчер 3.x и повтори проверку.";

type Tick<'a> = dyn FnMut(u64) -> Result<()> + 'a;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(super) struct Inventory {
    pub bytes: u64,
    pub files: usize,
    entries: Vec<Entry>,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Entry {
    path: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    source: Option<String>,
    size: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    sha256: Option<String>, // None denotes a directory, including empty ones.
}

impl Inventory {
    fn get(&self, path: &str) -> Option<&Entry> {
        self.entries
            .binary_search_by(|entry| entry.path.as_str().cmp(path))
            .ok()
            .map(|index| &self.entries[index])
    }

    pub(super) fn contains_root(&self, name: &str) -> bool {
        !name.contains('/') && self.get(name).is_some()
    }

    /// Only the sanitized SQLite file changes after the rest has been copied.
    pub(super) fn take_db(&mut self, one: &Inventory) -> Result<()> {
        let db = "settings.sqlite3";
        valid_snapshot(one, &[db])?;
        let slot = self
            .entries
            .binary_search_by(|e| e.path.as_str().cmp(db))
            .map_err(|_| INVALID)?;
        let old = &self.entries[slot];
        if old.sha256.is_none() || old.source.is_some() {
            return Err(INVALID.into());
        }
        self.bytes = self
            .bytes
            .checked_sub(old.size)
            .and_then(|bytes| bytes.checked_add(one.bytes))
            .filter(|&bytes| bytes <= MAX_BYTES)
            .ok_or(LIMIT)?;
        self.entries[slot] = one.entries[0].clone();
        Ok(())
    }
}

fn check_path(path: &str) -> Result<()> {
    if path.len() > 4096 || path.split('/').count() > 96 {
        return Err(LIMIT.into());
    }
    if !path
        .split('/')
        .all(|s| safe_part(s) && !archives::reserved(s))
    {
        return Err(UNSAFE.into());
    }
    Ok(())
}

fn relative(path: &Path) -> Result<String> {
    let path = path.to_str().ok_or(UNSAFE)?;
    #[cfg(windows)]
    let path = path.replace('\\', "/");
    #[cfg(not(windows))]
    let path = path.to_owned();
    check_path(&path)?;
    Ok(path)
}

// safe_part rejects quotes, backslashes and control characters, so these
// paths require no JSON escaping. Reserve room for field names and counts.
fn charge(available: &mut usize, entry: &Entry) -> Result<()> {
    let size = entry.path.len()
        + entry.source.as_ref().map_or(0, |p| p.len() + 16)
        + if entry.sha256.is_some() { 124 } else { 32 };
    *available = available.checked_sub(size).ok_or(LIMIT)?;
    Ok(())
}

fn validate(inv: &Inventory, roots: Option<&[&str]>) -> Result<()> {
    if inv.entries.len() > MAX_NODES || inv.bytes > MAX_BYTES {
        return Err(LIMIT.into());
    }
    let mut budget = MAX_MANIFEST - 128;
    let mut bytes = 0u64;
    let mut files = 0usize;
    let mut paths = Vec::with_capacity(inv.entries.len());
    let mut previous = "";
    for entry in &inv.entries {
        let path = entry.path.as_str();
        check_path(path)?;
        if previous >= path {
            return Err(INVALID.into());
        }
        previous = path;
        if let Some(source) = &entry.source {
            check_path(source)?;
        }
        charge(&mut budget, entry)?;
        if let Some(allowed) = roots {
            let top = path.split('/').next().ok_or(INVALID)?;
            if entry.source.is_some() || !allowed.contains(&top) {
                return Err(INVALID.into());
            }
            if let Some((parent, _)) = path.rsplit_once('/') {
                if inv.get(parent).is_none_or(|p| p.sha256.is_some()) {
                    return Err(INVALID.into());
                }
            } else if (top == "settings.sqlite3") != entry.sha256.is_some() {
                return Err(INVALID.into());
            }
        }
        if let Some(digest) = &entry.sha256 {
            if digest.len() != 64
                || !digest
                    .bytes()
                    .all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f'))
            {
                return Err(INVALID.into());
            }
            bytes = bytes.checked_add(entry.size).ok_or(LIMIT)?;
            files += 1;
        } else if entry.size != 0 {
            return Err(INVALID.into());
        }
        paths.push((archives::key(path), path, entry.sha256.is_none()));
    }
    if (files, bytes) != (inv.files, inv.bytes) {
        return Err(INVALID.into());
    }
    archives::check_tree(&mut paths, MAX_NODES, CONFLICT, LIMIT)
}

pub(super) fn valid_snapshot(inv: &Inventory, allowed: &[&str]) -> Result<()> {
    validate(inv, Some(allowed))?;
    if !inv.contains_root("settings.sqlite3") {
        return Err(INVALID.into());
    }
    Ok(())
}

fn directory(path: &Path) -> Result<()> {
    let meta = fs::symlink_metadata(path).map_err(disk)?;
    if linked(&meta) || !meta.is_dir() {
        return Err(UNSAFE.into());
    }
    Ok(())
}

fn check_root(path: &Path) -> Result<()> {
    if !path.is_absolute() || path.components().any(|v| matches!(v, Component::ParentDir)) {
        return Err(UNSAFE.into());
    }
    ensure_real(path)?;
    directory(path)
}

// Reuse the archive reader's no-follow, nonblocking opens and Windows
// share mode. Check the same handle before and after the entire read.
fn digest(
    path: &Path,
    size: u64,
    mut output: Option<&mut File>,
    buffer: &mut [u8],
    tick: &mut Tick<'_>,
) -> Result<String> {
    let (mut file, meta) = archives::open_local(path, UNSAFE)?;
    if !profiles::one_link(path, &meta) {
        return Err(UNSAFE.into());
    }
    if meta.len() != size {
        return Err(CHANGED.into());
    }
    let modified = meta.modified().map_err(disk)?;
    let mut sum = Sha256::new();
    let mut left = size;
    while left != 0 {
        let len = left.min(buffer.len() as u64) as usize;
        let chunk = &mut buffer[..len];
        file.read_exact(chunk).map_err(disk)?;
        sum.update(&*chunk);
        if let Some(out) = &mut output {
            out.write_all(chunk).map_err(disk)?;
        }
        left -= len as u64;
        tick(len as u64)?;
    }
    ensure_real(path)?;
    let after = file.metadata().map_err(disk)?;
    if after.len() != size
        || after.modified().map_err(disk)? != modified
        || !profiles::one_link(path, &after)
    {
        return Err(CHANGED.into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        let current = fs::symlink_metadata(path).map_err(disk)?;
        if (current.dev(), current.ino()) != (meta.dev(), meta.ino())
            || (meta.ctime(), meta.ctime_nsec()) != (after.ctime(), after.ctime_nsec())
        {
            return Err(CHANGED.into());
        }
    }
    if let Some(out) = output {
        out.set_modified(modified).map_err(disk)?;
    }
    Ok(hex::encode(sum.finalize()))
}

struct Scanner<'a, 'b> {
    root: &'a Path,
    inv: Inventory,
    budget: usize,
    buffer: Vec<u8>,
    tick: &'a mut Tick<'b>,
}

impl Scanner<'_, '_> {
    fn visit(&mut self, source: String, path: String) -> Result<()> {
        (self.tick)(0)?;
        if self.inv.entries.len() >= MAX_NODES {
            return Err(LIMIT.into());
        }
        check_path(&source)?;
        check_path(&path)?;
        let local = self.root.join(&source);
        ensure_real(&local)?;
        let info = fs::symlink_metadata(&local).map_err(disk)?;
        if linked(&info) || !(info.is_dir() || info.is_file()) {
            return Err(UNSAFE.into());
        }
        let mut entry = Entry {
            source: (source != path).then(|| source.clone()),
            path,
            size: 0,
            sha256: None,
        };
        if info.is_file() {
            entry.size = info.len();
            self.inv.bytes = self.inv.bytes.checked_add(entry.size).ok_or(LIMIT)?;
            if self.inv.bytes > MAX_BYTES {
                return Err(LIMIT.into());
            }
            entry.sha256 = Some(digest(
                &local,
                entry.size,
                None,
                &mut self.buffer,
                self.tick,
            )?);
            self.inv.files += 1;
        }
        charge(&mut self.budget, &entry)?;
        let index = self.inv.entries.len();
        self.inv.entries.push(entry);
        if info.is_dir() {
            for item in fs::read_dir(&local).map_err(disk)? {
                let name = item.map_err(disk)?.file_name();
                let name = name.to_str().ok_or(UNSAFE)?;
                self.visit(
                    format!("{source}/{name}"),
                    format!("{}/{name}", self.inv.entries[index].path),
                )?;
            }
            directory(&local)?;
        }
        Ok(())
    }
}

pub(super) fn scan(
    root: &Path,
    copies: &[(PathBuf, PathBuf)],
    tick: &mut Tick<'_>,
) -> Result<Inventory> {
    check_root(root)?;
    if copies.len() > MAX_NODES {
        return Err(LIMIT.into());
    }
    let mut scanner = Scanner {
        root,
        inv: Inventory {
            bytes: 0,
            files: 0,
            entries: Vec::new(),
        },
        buffer: vec![0; CHUNK],
        budget: MAX_MANIFEST - 128,
        tick,
    };
    for (from, to) in copies {
        scanner.visit(relative(from)?, relative(to)?)?;
    }
    let mut inv = scanner.inv;
    inv.entries.sort_unstable_by(|a, b| a.path.cmp(&b.path));
    validate(&inv, None)?;
    Ok(inv)
}

// Create parents one at a time. Never use create_dir_all through an untrusted
// tree. An existing *directory* can receive new files, never replacements.
fn make_dirs(root: &Path, rel: &str) -> Result<()> {
    let mut at = root.to_owned();
    for part in rel.split('/') {
        at.push(part);
        match fs::symlink_metadata(&at) {
            Ok(info) if info.is_dir() && !linked(&info) => (),
            Ok(_) => return Err(UNSAFE.into()),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                ensure_real(&at)?;
                fs::create_dir(&at).map_err(disk)?;
                directory(&at)?;
            }
            Err(e) => return Err(disk(e)),
        }
    }
    Ok(())
}

/// Only call on a disposable staging directory. Caller discards it on error.
/// Progress includes both the write and a separate read after closing the file.
pub(super) fn copy(from: &Path, to: &Path, inv: &Inventory, tick: &mut Tick<'_>) -> Result<()> {
    validate(inv, None)?;
    check_root(from)?;
    check_root(to)?;
    let mut buffer = vec![0; CHUNK];
    for entry in &inv.entries {
        tick(0)?;
        let input = from.join(entry.source.as_ref().unwrap_or(&entry.path));
        let Some(expected) = &entry.sha256 else {
            ensure_real(&input)?;
            directory(&input)?;
            make_dirs(to, &entry.path)?;
            continue;
        };
        if let Some((parent, _)) = entry.path.rsplit_once('/') {
            make_dirs(to, parent)?;
        }
        let output = to.join(&entry.path);
        ensure_real(&output)?;
        let mut writer = File::options()
            .write(true)
            .create_new(true)
            .open(&output)
            .map_err(disk)?;
        if digest(&input, entry.size, Some(&mut writer), &mut buffer, tick)? != *expected {
            return Err(CHANGED.into());
        }
        writer.sync_all().map_err(disk)?;
        drop(writer);
        if digest(&output, entry.size, None, &mut buffer, tick)? != *expected {
            return Err(CHANGED.into());
        }
    }
    #[cfg(unix)]
    {
        let dirs = inv
            .entries
            .iter()
            .flat_map(|entry| {
                Path::new(&entry.path)
                    .ancestors()
                    .skip(usize::from(entry.sha256.is_some()))
            })
            .collect::<BTreeSet<_>>();
        for dir in dirs.into_iter().rev() {
            tick(0)?;
            let dir = to.join(dir);
            ensure_real(&dir)?;
            File::open(dir).and_then(|f| f.sync_all()).map_err(disk)?;
        }
    }
    Ok(())
}

/// Re-enumerate the *entire* selected trees, not just paths named in the
/// manifest. A sibling outside those roots belongs to other launcher state.
pub(super) fn verify(root: &Path, inv: &Inventory, tick: &mut Tick<'_>) -> Result<()> {
    validate(inv, None)?;
    let tops: BTreeSet<_> = inv
        .entries
        .iter()
        .filter_map(|e| e.path.split('/').next())
        .collect();
    let copies: Vec<_> = tops
        .into_iter()
        .map(|name| (name.into(), name.into()))
        .collect();
    let actual = scan(root, &copies, tick)?;
    if inv.bytes != actual.bytes || inv.files != actual.files {
        return Err(CHANGED.into());
    }
    for entry in &inv.entries {
        if actual
            .get(&entry.path)
            .is_none_or(|e| (e.size, &e.sha256) != (entry.size, &entry.sha256))
        {
            return Err(CHANGED.into());
        }
    }
    // A mapped 3.x file may require implicit parent directories.
    for entry in &actual.entries {
        if entry.sha256.is_none() && inv.get(&entry.path).is_none() {
            let prefix = format!("{}/", entry.path);
            let first = inv.entries.partition_point(|e| e.path < prefix);
            if !inv
                .entries
                .get(first)
                .is_some_and(|e| e.path.starts_with(&prefix))
            {
                return Err(CHANGED.into());
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::{tempdir, TempDir};

    fn mapping(a: &str, b: &str) -> (PathBuf, PathBuf) {
        (a.into(), b.into())
    }

    fn fixture() -> (TempDir, Inventory) {
        let dir = tempdir().unwrap();
        let data = dir.path();
        fs::write(data.join("settings.sqlite3"), b"abc").unwrap();
        fs::create_dir_all(data.join("instances/A/.bh/пустая папка")).unwrap();
        fs::write(data.join("instances/A/Мой мир.zip"), b"zip!").unwrap();
        fs::write(data.join("instances/A/zero"), b"").unwrap();
        fs::write(data.join("credentials"), b"do not include").unwrap();
        let mut bytes = 0;
        let inv = scan(
            data,
            &[
                mapping("settings.sqlite3", "settings.sqlite3"),
                mapping("instances", "instances"),
            ],
            &mut |n| {
                bytes += n;
                Ok(())
            },
        )
        .unwrap();
        assert_eq!((bytes, inv.bytes, inv.files), (7, 7, 3));
        assert_eq!(
            inv.get("settings.sqlite3").unwrap().sha256.as_deref(),
            Some("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        );
        (dir, inv)
    }

    #[test]
    fn replacing_sanitized_db_hash_changes_only_the_database() {
        let (src, mut inv) = fixture();
        fs::write(src.path().join("settings.sqlite3"), b"clean").unwrap();
        assert!(inv.take_db(&inv.clone()).is_err());
        let one = scan(
            src.path(),
            &[mapping("settings.sqlite3", "settings.sqlite3")],
            &mut |_| Ok(()),
        )
        .unwrap();
        inv.take_db(&one).unwrap();
        assert_eq!((inv.bytes, inv.files), (9, 3));
        verify(src.path(), &inv, &mut |_| Ok(())).unwrap();
        for path in [
            ".minecraft/mods/sodium-fabric-0.8.0+mc1.21.1.jar",
            ".bh-cache/.hidden",
            ".minecraft/saves/Мой мир/region/r.-1.0.mca",
            "instances/id/.fabric/.cache/e.json",
        ] {
            check_path(path).unwrap();
        }
    }

    #[test]
    fn exact_roundtrip_preserves_empty_dirs_and_ignores_outside_state() {
        let (src, inv) = fixture();
        let json = serde_json::to_string(&inv).unwrap();
        assert!(!json.contains("credentials"));
        assert!(!json.contains("source"));
        let inv: Inventory = serde_json::from_str(&json).unwrap();
        valid_snapshot(&inv, &["instances", "settings.sqlite3"]).unwrap();
        verify(src.path(), &inv, &mut |_| Ok(())).unwrap();
        let dst = tempdir().unwrap();
        let mut bytes = 0;
        copy(src.path(), dst.path(), &inv, &mut |n| {
            bytes += n;
            Ok(())
        })
        .unwrap();
        assert_eq!(bytes, inv.bytes * 2);
        verify(dst.path(), &inv, &mut |_| Ok(())).unwrap();
        assert!(!dst.path().join("credentials").exists());
        let empty = dst.path().join("instances/A/.bh/пустая папка");
        assert!(empty.is_dir());
        fs::remove_dir(&empty).unwrap();
        assert!(verify(dst.path(), &inv, &mut |_| Ok(())).is_err());
        fs::create_dir(empty).unwrap();
        let extra = dst.path().join("instances/extra");
        fs::create_dir(&extra).unwrap();
        assert!(verify(dst.path(), &inv, &mut |_| Ok(())).is_err());
        fs::remove_dir(&extra).unwrap();
        fs::write(&extra, []).unwrap();
        assert!(verify(dst.path(), &inv, &mut |_| Ok(())).is_err());
        fs::remove_file(extra).unwrap();
        fs::write(dst.path().join("settings.sqlite3"), b"xyz").unwrap();
        assert!(verify(dst.path(), &inv, &mut |_| Ok(())).is_err());
    }

    #[test]
    fn mapped_trees_create_implicit_parents_without_clobbering_files() {
        let (src, _) = fixture();
        let dst = tempdir().unwrap();
        let inv = scan(
            src.path(),
            &[
                mapping("instances/A/.bh", "instances/B/.bh"),
                mapping("instances/A/Мой мир.zip", "recovery/B/1.zip"),
            ],
            &mut |_| Ok(()),
        )
        .unwrap();
        copy(src.path(), dst.path(), &inv, &mut |_| Ok(())).unwrap();
        assert!(dst.path().join("instances/B/.bh/пустая папка").is_dir());
        let file = dst.path().join("recovery/B/1.zip");
        assert_eq!(fs::read(&file).unwrap(), b"zip!");
        verify(dst.path(), &inv, &mut |_| Ok(())).unwrap();
        fs::write(&file, b"keep").unwrap();
        assert!(copy(src.path(), dst.path(), &inv, &mut |_| Ok(())).is_err());
        assert_eq!(fs::read(&file).unwrap(), b"keep");
        fs::remove_file(file).unwrap();
        fs::write(src.path().join("instances/A/Мой мир.zip"), b"edit").unwrap();
        assert!(copy(src.path(), dst.path(), &inv, &mut |_| Ok(())).is_err());
    }

    #[test]
    fn rejects_tampered_manifests_before_writing() {
        let (src, mut inv) = fixture();
        let roots = &["settings.sqlite3", "instances"];
        let reject = |i: &Inventory| assert!(valid_snapshot(i, roots).is_err());
        let saved = inv.clone();
        inv.bytes += 1;
        reject(&inv);
        inv = saved.clone();
        inv.files += 1;
        reject(&inv);
        inv = saved.clone();
        inv.entries.last_mut().unwrap().source = Some("credentials".into());
        reject(&inv);
        inv.entries.last_mut().unwrap().source = Some("../outside".into());
        let dst = tempdir().unwrap();
        assert!(copy(src.path(), dst.path(), &inv, &mut |_| Ok(())).is_err());
        assert_eq!(fs::read_dir(dst.path()).unwrap().count(), 0);
        inv = saved.clone();
        inv.entries.last_mut().unwrap().sha256 = Some("X".repeat(64));
        reject(&inv);
        inv = saved.clone();
        inv.entries.remove(0);
        reject(&inv);
        inv = saved.clone();
        inv.entries.push(inv.entries.last().unwrap().clone());
        reject(&inv);
        inv = saved.clone();
        inv.entries.last_mut().unwrap().path = "updates".into();
        reject(&inv);
        inv = saved;
        inv.entries.pop();
        inv.bytes -= 3;
        inv.files -= 1;
        reject(&inv);
    }

    #[test]
    fn rejects_ambiguous_names_and_parent_collisions() {
        let (src, _) = fixture();
        for path in [
            "",
            "/tmp/file",
            "D:/a",
            "../escape",
            "./a",
            "a//b",
            "a/../b",
            "a/",
            "a/COM¹.zip",
            "a/NUL",
            "a/Clock$",
            "a/name~1.jar",
            "a/b:ads",
            "a/unsafe.",
            "a/name ",
            "a/n\u{202e}ame",
            "a/\0name",
        ] {
            assert!(
                scan(src.path(), &[mapping("instances", path)], &mut |_| Ok(())).is_err(),
                "{path:?}"
            );
        }
        for (one, two) in [
            ("A/ДОМ", "A/дом"),
            ("A/e\u{301}", "A/é"),
            ("A/f", "a/g"),
            ("a", "a/b"),
            ("a", "a"),
        ] {
            assert!(
                scan(
                    src.path(),
                    &[
                        mapping("settings.sqlite3", one),
                        mapping("settings.sqlite3", two)
                    ],
                    &mut |_| Ok(())
                )
                .is_err(),
                "{one} vs {two}"
            );
        }
    }

    #[test]
    fn scan_and_copy_cancel_during_one_large_file() {
        let src = tempdir().unwrap();
        let dst = tempdir().unwrap();
        fs::write(src.path().join("big"), vec![1; CHUNK + 1]).unwrap();
        let entries = [mapping("big", "big")];
        let mut cancel = |bytes| {
            if bytes > 0 {
                Err("stop".into())
            } else {
                Ok(())
            }
        };
        assert_eq!(scan(src.path(), &entries, &mut cancel).unwrap_err(), "stop");
        let inv = scan(src.path(), &entries, &mut |_| Ok(())).unwrap();
        assert_eq!(
            copy(src.path(), dst.path(), &inv, &mut cancel).unwrap_err(),
            "stop"
        );
        assert_eq!(
            fs::metadata(src.path().join("big")).unwrap().len(),
            (CHUNK + 1) as u64
        );
        assert!(verify(dst.path(), &inv, &mut |_| Ok(())).is_err());
    }

    #[test]
    fn hard_links_cannot_smuggle_another_file_into_the_backup() {
        let (src, inv) = fixture();
        let dst = tempdir().unwrap();
        fs::hard_link(
            src.path().join("settings.sqlite3"),
            src.path().join("second"),
        )
        .unwrap();
        assert!(verify(src.path(), &inv, &mut |_| Ok(())).is_err());
        assert!(copy(src.path(), dst.path(), &inv, &mut |_| Ok(())).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn links_in_parents_are_never_followed_and_non_utf8_is_refused() {
        use std::ffi::OsStr;
        use std::os::unix::ffi::OsStrExt;
        use std::os::unix::fs::symlink;
        let (src, inv) = fixture();
        let dst = tempdir().unwrap();
        let outside = tempdir().unwrap();
        symlink(outside.path(), dst.path().join("instances")).unwrap();
        assert!(copy(src.path(), dst.path(), &inv, &mut |_| Ok(())).is_err());
        assert_eq!(fs::read_dir(outside.path()).unwrap().count(), 0);
        symlink(src.path().join("instances/A"), src.path().join("alias")).unwrap();
        assert!(scan(src.path(), &[mapping("alias/zero", "ok")], &mut |_| Ok(())).is_err());
        fs::write(
            src.path()
                .join("instances")
                .join(OsStr::from_bytes(&[0xFF])),
            b"",
        )
        .unwrap();
        assert!(verify(src.path(), &inv, &mut |_| Ok(())).is_err());
    }
}
