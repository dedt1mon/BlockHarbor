//! Build the text pruning tables once per catalog revision. They are linked
//! only into binaries using CatalogData::EMBEDDED, never generated on startup.
use std::{env, fs, path::PathBuf};

fn main() {
    build_card_index();
    build_release_index();
    const INPUT: &str = "src/mods/api/addon-search.bin";
    println!("cargo:rerun-if-changed={INPUT}");
    let index = fs::read(INPUT).unwrap();
    let offset = |n: usize| u32::from_le_bytes(index[n..n + 4].try_into().unwrap()) as usize;
    let rows = (0..offset(0) - 4)
        .step_by(4)
        .find_map(|n| index[offset(n)..offset(n + 4)].strip_prefix(b"rows\0"))
        .expect("Missing local catalog rows");
    let rows = std::str::from_utf8(rows).unwrap();
    let count = rows.lines().count();
    assert!((1..=65535).contains(&count));
    let stride = count.div_ceil(8);
    let mut masks = vec![0u8; (36 * 36 + 36) * stride];
    for (i, line) in rows.lines().enumerate() {
        let mut last: Option<usize> = None;
        for ch in line.bytes() {
            let key = match ch.to_ascii_lowercase() {
                x @ b'a'..=b'z' => usize::from(x - b'a'),
                x @ b'0'..=b'9' => 26 + usize::from(x - b'0'),
                _ => {
                    last = None;
                    continue;
                }
            };
            masks[(36 * 36 + key) * stride + (i >> 3)] |= 1 << (i & 7);
            if let Some(prev) = last {
                masks[(prev * 36 + key) * stride + (i >> 3)] |= 1 << (i & 7);
            }
            last = Some(key);
        }
    }
    let output = PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("catalog-masks.bin");
    // Store one independent zlib member per symbol/bigram. At most 12
    // members are used by a query. Do not inflate the entire index at boot.
    use flate2::{write::ZlibEncoder, Compression};
    use std::io::Write;
    let mut directory = Vec::new();
    let mut compressed = Vec::new();
    let first = (masks.len() / stride + 1) * 4;
    let mut offset = |n: usize| {
        let position = u32::try_from(first + n).expect("search masks exceed 4 GiB");
        directory.extend_from_slice(&position.to_le_bytes());
    };
    for row in masks.chunks_exact(stride) {
        offset(compressed.len());
        let mut encoder = ZlibEncoder::new(&mut compressed, Compression::default());
        encoder.write_all(row).expect("compress search mask");
        encoder.finish().expect("finish search mask");
    }
    offset(compressed.len());
    directory.extend_from_slice(&compressed);
    fs::write(output, directory).expect("write search index");
}

// Keep lookups for cards and their exact thumbnail close together in the
// executable. A binary search through the original variable-sized records
// touched many unrelated pages of the catalog for each thumbnail.
fn build_card_index() {
    const INPUT: &str = "src/mods/api/addon-catalog.bin";
    println!("cargo:rerun-if-changed={INPUT}");
    let shelf = fs::read(INPUT).unwrap();
    let positions =
        |i: usize| u32::from_le_bytes(shelf[i * 4..i * 4 + 4].try_into().unwrap()) as usize;
    let count = positions(0) / 4 - 1;
    assert_eq!(positions(count), shelf.len());
    let mut rows = std::collections::BTreeMap::new();
    for n in 0..count {
        let record = &shelf[positions(n)..positions(n + 1)];
        let key = record.split(|&b| b == 0).next().unwrap();
        let number = u32::try_from(n).unwrap();
        if let Some(id) = key.strip_prefix(b"h/") {
            assert_eq!(id.len(), 8);
            assert!(rows.insert(id, (number, u32::MAX)).is_none());
        } else if let Some(path) = key.strip_prefix(b"i/") {
            let id = path.split(|&b| b == b'/').next().unwrap();
            let entry = rows.get_mut(id).expect("Thumbnail without project");
            assert_eq!(entry.1, u32::MAX, "Duplicate thumbnail");
            entry.1 = number;
        }
    }
    let mut bytes = Vec::with_capacity(rows.len() * 16);
    for (id, (project, image)) in rows {
        bytes.extend_from_slice(id);
        bytes.extend_from_slice(&project.to_le_bytes());
        bytes.extend_from_slice(&image.to_le_bytes());
    }
    fs::write(
        PathBuf::from(env::var_os("OUT_DIR").unwrap()).join("catalog-cards.bin"),
        bytes,
    )
    .unwrap();
}

#[path = "src/mods/api/release_row.rs"]
mod release_row;

// Compile only display data. Grouping identical game/loader vectors means a
// query tests each combination once. A record length lets the picker skip
// all nonmatching rows without parsing any individual strings or dates.
fn release_block(tag: u8, id: &str, mut rows: Vec<release_row::Release>) -> Vec<u8> {
    use std::collections::{BTreeMap, BTreeSet};
    fn small(dst: &mut Vec<u8>, n: usize) {
        dst.extend_from_slice(&u16::try_from(n).unwrap().to_le_bytes());
    }
    fn string(dst: &mut Vec<u8>, text: &str) {
        small(dst, text.len());
        dst.extend_from_slice(text.as_bytes());
    }
    fn strings(dst: &mut Vec<u8>, values: &[String]) {
        small(dst, values.len());
        for v in values {
            string(dst, v);
        }
    }
    let is_mod = tag == 0;
    let mut seen = BTreeSet::new();
    for row in &rows {
        assert!(row.id.len() == 8 && row.id.bytes().all(|v| v.is_ascii_alphanumeric()));
        assert!(
            row.eligible(is_mod) && seen.insert(&row.id),
            "invalid or duplicate release in {id}"
        );
    }
    rows.sort_by_cached_key(|r| r.order(is_mod));
    let mut groups = BTreeMap::new();
    let mut table = Vec::new();
    let mut entries = Vec::new();
    for row in &rows {
        let key = (&row.games, &row.loaders);
        let next = groups.len();
        let group = *groups.entry(key).or_insert_with(|| {
            strings(&mut table, &row.games);
            strings(&mut table, &row.loaders);
            next
        });
        small(&mut entries, group);
        let len = entries.len();
        small(&mut entries, 0);
        entries.extend_from_slice(row.id.as_bytes());
        string(&mut entries, &row.name);
        string(&mut entries, &row.number);
        entries.push(match row.kind.as_str() {
            "release" => 0,
            "beta" => 1,
            "alpha" => 2,
            _ => unreachable!(),
        });
        string(&mut entries, &row.date);
        if is_mod {
            assert_eq!(row.size, 0);
        } else {
            entries.extend_from_slice(&u32::try_from(row.size).unwrap().to_le_bytes());
        }
        let bytes = u16::try_from(entries.len() - len - 2).unwrap();
        entries[len..len + 2].copy_from_slice(&bytes.to_le_bytes());
    }
    let mut raw = vec![tag];
    raw.extend_from_slice(id.as_bytes());
    small(&mut raw, groups.len());
    raw.append(&mut table);
    raw.append(&mut entries);
    assert!(raw.len() <= 12 * 1024 * 1024);
    raw
}

// Keep the directory separate from the gzip members. A binary search reads
// only the tiny directory, and a miss never touches the compressed pages.
fn build_release_index() {
    use flate2::{write::GzEncoder, Compression};
    use std::io::Write;
    println!("cargo:rerun-if-changed=src/mods/api/release_row.rs");
    const INPUT: &str = "src/mods/api/release_index.jsonl";
    println!("cargo:rerun-if-changed={INPUT}");
    let source = fs::read_to_string(INPUT).unwrap();
    let mut projects = std::collections::BTreeMap::new();
    for line in source.lines() {
        let (kind, id, rows): (&str, &str, Vec<release_row::Release>) =
            serde_json::from_str(line).expect("Invalid release snapshot");
        let tag = match kind {
            "mod" => 0u8,
            "modpack" => 1,
            _ => panic!("Unknown project type: {kind}"),
        };
        // Match tools/build_release_index.py. Keep case significant.
        assert!(id.len() == 8 && id.bytes().all(|c| c.is_ascii_alphanumeric()));
        assert!(line.len() <= 12 * 1024 * 1024);
        assert!(
            projects
                .insert((tag, id), release_block(tag, id, rows))
                .is_none(),
            "Duplicate project {kind}/{id}"
        );
    }
    assert!(!projects.is_empty());
    let mut directory = Vec::new();
    let mut data = Vec::new();
    for ((tag, id), line) in projects {
        let start = data.len();
        let mut block = GzEncoder::new(&mut data, Compression::best());
        block.write_all(&line).unwrap();
        block.finish().unwrap();
        // 1-byte type, 8-byte project ID, start, end and raw size (LE u32).
        directory.push(tag);
        directory.extend_from_slice(id.as_bytes());
        for value in [start, data.len(), line.len()] {
            directory.extend_from_slice(&u32::try_from(value).unwrap().to_le_bytes());
        }
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    fs::write(out.join("release-directory.bin"), directory).unwrap();
    fs::write(out.join("release-blocks.gz"), data).unwrap();
}
