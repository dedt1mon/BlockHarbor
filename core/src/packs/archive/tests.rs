use super::*;
use std::io::Cursor;
use tempfile::tempdir;
use zip::{write::SimpleFileOptions, ZipWriter};

fn fixture(files: &[(&str, &[u8])]) -> Vec<u8> {
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    let opt = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
    for &(name, bytes) in files {
        if name.ends_with('/') {
            zip.add_directory(name, opt).unwrap();
        } else {
            zip.start_file(name, opt).unwrap();
            zip.write_all(bytes).unwrap();
        }
    }
    zip.finish().unwrap().into_inner()
}

fn invalid(bytes: &[u8]) -> String {
    let dir = tempdir().unwrap();
    let path = dir.path().join("pack.zip");
    fs::write(&path, bytes).unwrap();
    Archive::open(&path).err().expect("bad ZIP accepted")
}

#[test]
fn paths_reject_escapes_devices_and_short_aliases() {
    for name in [
        "",
        "/x",
        r"\\server\file",
        "C:/file",
        r"..\file",
        "a//b",
        "a/../file",
        "a/./file",
        "a/b/",
        "a/b.",
        "a /b",
        "a/NUL.txt",
        "a/COM¹.foo",
        "a/aux .jar",
        "a/conout$",
        "a/Lpt9",
        "a/clock$.log",
        "a:stream",
        "CONFIG~1/other",
        "МОДЫ~12/file",
        "ДОКУМ~1 .txt",
        "a/\u{202e}txt",
    ] {
        assert!(validate(name).is_err(), "{name:?}");
    }
    assert!(validate(&("a/".repeat(24) + "f")).is_err());
    assert!(validate("overrides/config/Русское имя • (1.20.1).toml").is_ok());
    assert!(validate_files(["a/B", "A/b"]).is_err());
    assert!(validate_files(["FILE/sub", "file"]).is_err());
    assert!(validate_files(["file", "FILE/sub"]).is_err());
    assert!(validate_files(["mods/Раз.jar", "mods/РАЗ.JAR"]).is_err());
    assert!(validate_files(["a/b", "a/bc", "a/c"]).is_ok());
    assert!(validate_files(["config/a", "Config/b"]).is_err());
    assert!(validate_files(["mods/Ё.jar", "mods/Е\u{308}.jar"]).is_err());
    assert!(validate_files(["a/1/child", "a/2/child", "a/1", "a/10"]).is_err());
}

#[test]
fn zip_aliases_invalid_headers_and_file_as_parent() {
    for names in [
        ["mods/z.jar", "mods/Z.JAR"],
        ["config", "config/test.json"],
        ["config/test.json", "CONFIG"],
        ["config/", "config"],
        ["blockharbor.json", "mods/../sensitive"],
        ["blockharbor.json", "overrides/aux.txt"],
    ] {
        invalid(&fixture(&[(names[0], b""), (names[1], b"")]));
    }
    let mut bytes = fixture(&[("a", b"one"), ("b", b"two")]);
    let second = bytes.windows(4).rposition(|w| w == b"PK\x03\x04").unwrap();
    bytes[second + 30] = b'a';
    invalid(&bytes); // Local header no longer matches central directory.
    let central = bytes.windows(4).rposition(|w| w == b"PK\x01\x02").unwrap();
    bytes[central + 46] = b'a';
    assert_eq!(invalid(&bytes), CONFLICT); // Exact duplicates, often lost in an index.
}

#[test]
fn link_and_reparse_entry_are_refused() {
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    zip.add_symlink("config", "../outside", SimpleFileOptions::default())
        .unwrap();
    assert_eq!(invalid(&zip.finish().unwrap().into_inner()), UNSAFE);
    let mut bytes = fixture(&[("a", b"payload")]);
    let central = bytes.windows(4).position(|w| w == b"PK\x01\x02").unwrap();
    bytes[central + 39] |= 4;
    assert_eq!(invalid(&bytes), UNSAFE);
}

#[test]
fn advertised_size_and_ratio_checked_before_any_entry_is_read() {
    for (size, reason) in [(9 * MIB, RATIO), (513 * MIB, LIMIT)] {
        let mut bytes = fixture(&[("x", b"?")]);
        let central = bytes.windows(4).position(|w| w == b"PK\x01\x02").unwrap();
        for at in [22, central + 24] {
            bytes[at..at + 4].copy_from_slice(&(size as u32).to_le_bytes());
        }
        assert_eq!(invalid(&bytes), reason);
    }
    let count = (MAX_ENTRIES + 1) as u16;
    let mut bytes = fixture(&[("x", b"?")]);
    let offset = bytes.len() - 22;
    let directory = bytes.windows(4).position(|w| w == b"PK\x01\x02").unwrap();
    let mut end = bytes.split_off(offset);
    end[8..10].copy_from_slice(&count.to_le_bytes());
    end[10..12].copy_from_slice(&count.to_le_bytes());
    let size = u32::from(count) * 47;
    end[12..16].copy_from_slice(&size.to_le_bytes());
    bytes.resize(directory + size as usize, 0);
    bytes.extend(end);
    assert_eq!(invalid(&bytes), LIMIT);
}

#[test]
fn aggregate_ratio_catches_many_individually_small_entries() {
    let payload = vec![0u8; MIB as usize];
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    let opts = SimpleFileOptions::default().compression_method(CompressionMethod::Deflated);
    for i in 0..9 {
        zip.start_file(format!("config/{i}.bin"), opts).unwrap();
        zip.write_all(&payload).unwrap();
    }
    assert_eq!(invalid(&zip.finish().unwrap().into_inner()), RATIO);
}

#[test]
fn overlapping_entries_and_prefixed_payloads_are_refused() {
    let mut bytes = fixture(&[("a", b"one"), ("b", b"two")]);
    let central = bytes.windows(4).position(|w| w == b"PK\x01\x02").unwrap();
    for at in [18, 22, central + 20, central + 24] {
        bytes[at..at + 4].copy_from_slice(&5_u32.to_le_bytes());
    }
    assert_eq!(invalid(&bytes), INVALID);
    let mut bytes = b"MZ".to_vec();
    bytes.extend(fixture(&[("a", b"file")]));
    assert_eq!(invalid(&bytes), INVALID);
}

#[test]
fn read_and_stream_verify_crc_and_leave_no_partial_file() {
    let mut bytes = fixture(&[("a", b"secret")]);
    bytes[31] ^= 0x10;
    let dir = tempdir().unwrap();
    let path = dir.path().join("pack.zip");
    fs::write(&path, bytes).unwrap();
    let mut archive = Archive::open(&path).unwrap();
    assert!(archive.read("a", 16).is_err());
    assert!(archive
        .extract("a", dir.path(), "broken", &AtomicBool::new(false))
        .is_err());
    assert!(!dir.path().join("broken").exists());
}

#[test]
fn zip64_deflate_can_be_read_twice_and_cancelled() {
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    let options = SimpleFileOptions::default().compression_method(CompressionMethod::Deflated);
    zip.add_directory("mods", options).unwrap();
    let name = "mods/Имя мода.jar";
    zip.start_file(name, options.large_file(true)).unwrap();
    let contents = vec![42; 200_000];
    zip.write_all(&contents).unwrap();
    let bytes = zip.finish().unwrap().into_inner();
    let dir = tempdir().unwrap();
    let path = dir.path().join("pack.zip");
    fs::write(&path, &bytes).unwrap();
    let mut archive = Archive::open(&path).unwrap();
    assert_eq!(archive.entries().len(), 1);
    assert_eq!(archive.entries()[0].name, name);
    assert_eq!(archive.entries()[0].size, contents.len() as u64);
    assert!(archive.read(name, 65536).is_err());
    assert_eq!(archive.read(name, MIB).unwrap(), contents);
    let stop = AtomicBool::new(true);
    assert_eq!(
        Archive::open_with_stop(&path, &stop).err().as_deref(),
        Some(CANCELLED)
    );
    let pos = archive.reader.stream_position().unwrap();
    assert_eq!(archive.digest(&stop).unwrap_err(), CANCELLED);
    assert_eq!(archive.reader.stream_position().unwrap(), pos);
    assert_eq!(
        archive.extract(name, dir.path(), name, &stop).unwrap_err(),
        CANCELLED
    );
    assert!(!dir.path().join(name).exists());
    stop.store(false, Ordering::Release);
    assert_eq!(
        archive.digest(&stop).unwrap(),
        hex::encode(Sha512::digest(&bytes))
    );
    assert_eq!(archive.reader.stream_position().unwrap(), pos);
    assert!(archive.extract(name, dir.path(), "../exit", &stop).is_err());
    archive.extract(name, dir.path(), name, &stop).unwrap();
    assert_eq!(fs::read(dir.path().join(name)).unwrap(), contents);
    assert!(archive.extract(name, dir.path(), name, &stop).is_err());
}

#[cfg(unix)]
#[test]
fn preexisting_symlink_in_staging_is_never_followed() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("pack.zip");
    fs::write(&path, fixture(&[("mod", b"payload")])).unwrap();
    let mut archive = Archive::open(&path).unwrap();
    let output = dir.path().join("out");
    let other = dir.path().join("other");
    fs::create_dir(&output).unwrap();
    fs::create_dir(&other).unwrap();
    std::os::unix::fs::symlink(&other, output.join("mods")).unwrap();
    assert!(archive
        .extract("mod", &output, "mods/m.jar", &AtomicBool::new(false))
        .is_err());
    assert!(!other.join("m.jar").exists());
}

#[test]
fn stored_and_deflated_sizes_are_plausible_even_for_small_files() {
    // Change only headers on a single-byte fixture. No decompression needed.
    for (method, claimed) in [(0u16, 2u32), (8, 2048)] {
        let mut bytes = fixture(&[("a", b"x")]);
        let central = bytes.windows(4).position(|w| w == b"PK\x01\x02").unwrap();
        for at in [8, central + 10] {
            bytes[at..at + 2].copy_from_slice(&method.to_le_bytes());
        }
        for at in [22, central + 24] {
            bytes[at..at + 4].copy_from_slice(&claimed.to_le_bytes());
        }
        assert_eq!(invalid(&bytes), INVALID);
    }
}

#[test]
fn stored_files_do_not_buy_unlimited_high_ratio_members() {
    // Exercise the arithmetic directly, without creating an expanded payload.
    let mut budget = Expansion::default();
    budget.add(512 * MIB, 512 * MIB).unwrap();
    for _ in 0..128 {
        budget.add(MIB, 1024).unwrap();
    }
    assert_eq!(budget.add(MIB, 1024).unwrap_err(), RATIO);
}

#[test]
fn mixed_modpack_below_limits_is_accepted() {
    let mut budget = Expansion::default();
    for _ in 0..600 {
        budget.add(4 * MIB, 3 * MIB).unwrap();
    }
    for _ in 0..30_000 {
        budget.add(16 * 1024, 1024).unwrap();
    }
    for _ in 0..8 {
        budget.add(8 * MIB, 8192).unwrap();
    }
    budget.finish().unwrap();
}

#[cfg(unix)]
#[test]
fn changed_local_header_is_rejected_before_streaming() {
    let dir = tempdir().unwrap();
    let path = dir.path().join("pack.zip");
    let mut bytes = fixture(&[("a", b"body")]);
    fs::write(&path, &bytes).unwrap();
    let mut archive = Archive::open(&path).unwrap();
    bytes[30] = b'b';
    fs::write(&path, &bytes).unwrap();
    let mut out = Vec::new();
    assert!(archive
        .stream("a", &mut out, &AtomicBool::new(false))
        .is_err());
    assert!(out.is_empty());
}
