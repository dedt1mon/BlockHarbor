//! Bounded, deterministic mutation tests on the production parsers. No installs,
//! downloads, user profiles or extraction. A panic always fails the test.
use super::{archive, Archive, Info, Plan};
use serde_json::{json, Value};
use std::io::{Cursor, Write};
use std::path::Path;
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

const MR: &str = "modrinth.index.json";
const BH: &str = "blockharbor.json";
const SOURCE: &str = "https://cdn.modrinth.com/data/demo/versions/v1/demo.jar";

fn parameter(key: &str, fallback: u64) -> u64 {
    match std::env::var(key) {
        Ok(v) => v
            .parse()
            .unwrap_or_else(|_| panic!("Expected an unsigned decimal {key}")),
        Err(_) => fallback,
    }
}

// SplitMix64 for repeatable test choices across hosts. Start a fresh sequence
// for every index so changing the case count never changes the earlier samples.
struct Choices(u64);
impl Choices {
    fn pick(&mut self, n: usize) -> usize {
        self.0 = self.0.wrapping_add(0x9e3779b97f4a7c15);
        let z = (self.0 ^ (self.0 >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
        let z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
        ((z ^ (z >> 31)) % n as u64) as usize
    }

    fn mutate(&mut self, original: &[u8]) -> Vec<u8> {
        let mut bytes = original.to_vec();
        for _ in 0..=self.pick(4) {
            if bytes.is_empty() {
                break;
            }
            let start = self.pick(bytes.len());
            let end = start + 1 + self.pick((bytes.len() - start).min(16));
            match self.pick(6) {
                0 => bytes[start] ^= 1 << self.pick(8),
                1 => {
                    bytes.drain(start..end);
                }
                2 => bytes.extend_from_within(start..end),
                3 => bytes.truncate(start),
                4 => bytes[start..end].fill(self.pick(256) as u8),
                _ => bytes.insert(start, self.pick(256) as u8),
            }
        }
        bytes
    }
}

fn sweep(label: &str, check: impl Fn(u64, &mut Choices) -> bool) {
    let count = parameter("BH_FUZZ_CASES", 256);
    assert!(
        (16..=8192).contains(&count),
        "BH_FUZZ_CASES must be 16..=8192"
    );
    let seed = parameter("BH_FUZZ_SEED", 15042026);
    let mut accepted = 0;
    for i in 0..count {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            check(i, &mut Choices(seed.wrapping_add(i)))
        }))
        .unwrap_or_else(|_| panic!("{label}, BH_FUZZ_SEED={seed}, case={i} (zero based)"));
        accepted += u64::from(result);
    }
    assert!(accepted > 0 && accepted < count);
    eprintln!(
        "{label}, seed={seed}, cases={count}, accepted={accepted}, rejected={}",
        count - accepted
    );
}

fn json_sweep(label: &str, base: Value, name: &str, parse: impl Fn(&[u8]) -> bool) {
    let original = serde_json::to_vec(&base).unwrap();
    assert!(parse(&original));
    sweep(label, |i, rng| {
        let mut v = base.clone();
        let expected = match i % 8 {
            0 => {
                *v.pointer_mut(name).unwrap() = json!(format!("qa-{}", rng.pick(100_000)));
                true
            }
            1 => {
                v["formatVersion"] = json!([0, 2, 256, u64::MAX][rng.pick(4)]);
                false
            }
            2 => {
                // Reach field validation with structurally valid but differently typed JSON.
                let map = v.as_object_mut().unwrap();
                let index = rng.pick(map.len());
                let field = map.values_mut().nth(index).unwrap();
                *field = json!([{}, [], null, false, 1, ""])[rng.pick(6)].take();
                return parse(&serde_json::to_vec(&v).unwrap());
            }
            _ => return parse(&rng.mutate(&original)),
        };
        let success = parse(&serde_json::to_vec(&v).unwrap());
        assert_eq!(success, expected);
        success
    });
}

#[test]
fn sync_json() {
    let input = json!({
        "format":"blockharbor.sync","formatVersion":1,
        "game":{"minecraft":"1.20.1","loader":"fabric","loaderVersion":"0.16.0"},
        "files":[{"modId":"demo","version":"1","path":"mods/demo.jar","size":42,
            "hashes":{"sha512":"AB".repeat(64)},
            "sources":[{"type":"modrinth","versionId":"v1","url":SOURCE}]}]
    });
    json_sweep("sync", input, "/files/0/version", |bytes| {
        let result = bh_sync::parse(bytes);
        assert_eq!(result, bh_sync::parse(bytes));
        let Ok(m) = result else {
            return false;
        };
        bh_sync::validate(&m).unwrap();
        assert_eq!(m, bh_sync::parse(&serde_json::to_vec(&m).unwrap()).unwrap());
        for file in &m.files {
            assert!(bh_sync::valid_path(&file.path));
            assert_eq!(file.hashes.sha512, file.hashes.sha512.to_ascii_lowercase());
        }
        true
    });
}

fn pack(metadata: &str, bytes: &[u8], method: CompressionMethod) -> Vec<u8> {
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    let options = SimpleFileOptions::default()
        .last_modified_time(zip::DateTime::default())
        .compression_method(method);
    let extra = if metadata == MR {
        "overrides/config/demo.json"
    } else {
        "config/demo.json"
    };
    for (name, data) in [(metadata, bytes), (extra, b"{}".as_slice())] {
        zip.start_file(name, options).unwrap();
        zip.write_all(data).unwrap();
    }
    zip.finish().unwrap().into_inner()
}

fn inspect(path: &Path, expect_valid_container: bool) -> crate::Result<Info> {
    let mut zip = match Archive::open(path) {
        Ok(z) => z,
        Err(e) if !expect_valid_container => return Err(e),
        Err(e) => panic!("test container failed to open: {e}"),
    };
    for entry in zip.entries().to_vec() {
        archive::validate(&entry.name).unwrap();
        let data = zip.read(&entry.name, 8192)?;
        assert_eq!(entry.size, data.len() as u64);
    }
    let plan = Plan::parse(&mut zip)?;
    let info = plan.info();
    assert!(info.files <= 40_000 && info.optional <= info.files);
    assert!(info.bytes <= 8 * 1024 * 1024 * 1024);
    assert!(!info.version.is_empty() && !info.loader.is_empty());
    assert!(info.loader != "vanilla" || info.pin.is_none());
    Ok(info.clone())
}

fn check_file(path: &Path, bytes: &[u8], expect_valid_container: bool) -> bool {
    assert!(bytes.len() <= 8192);
    std::fs::write(path, bytes).unwrap();
    let result = inspect(path, expect_valid_container);
    assert_eq!(result, inspect(path, expect_valid_container));
    assert_eq!(std::fs::read(path).unwrap(), bytes);
    result.is_ok()
}

fn manifest_sweep(label: &str, input: Value) {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("input.zip");
    json_sweep(label, input, "/name", |bytes| {
        // Recreate the central directory and CRC every time. Otherwise the ZIP
        // reader would reject most mutations before they reach the JSON parser.
        check_file(&path, &pack(label, bytes, CompressionMethod::Stored), true)
    });
}

#[test]
fn modrinth_index() {
    manifest_sweep(
        MR,
        json!({
            "formatVersion":1,"name":"Зима","game":"minecraft","versionId":"v1",
            "dependencies":{"minecraft":"1.20.1","fabric-loader":"0.16.0"},
            "files":[{"path":"mods/demo.jar","fileSize":42,
                "hashes":{"sha512":"AB".repeat(64)},"downloads":[SOURCE]}]
        }),
    );
}

fn legacy() -> Value {
    json!({"format":"BlockHarbor","formatVersion":1,"name":"Сборка",
        "minecraft":"1.20.1","loader":"forge","loaderVersion":"47.4.32"})
}

#[test]
fn blockharbor_manifest() {
    manifest_sweep(BH, legacy());
}

#[test]
fn zip_container() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("input.zip");
    let data = serde_json::to_vec(&legacy()).unwrap();
    let cases = [CompressionMethod::Stored, CompressionMethod::Deflated]
        .map(|method| pack(BH, &data, method));
    sweep("zip", |i, rng| {
        let original = &cases[(i % 2) as usize];
        match i {
            // Known valid and truncated controls for both compression methods.
            0 | 1 => {
                assert!(check_file(&path, original, true));
                true
            }
            2 | 3 => {
                assert!(!check_file(&path, &original[..rng.pick(22)], false));
                false
            }
            _ => check_file(&path, &rng.mutate(original), false),
        }
    });
}
