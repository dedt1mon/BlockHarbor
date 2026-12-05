//! Benchmark-only operations on generated fixtures, not production validation.
#![forbid(unsafe_code)]

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::error::Error;
use std::fs::{self, File};
use std::io::{self, BufRead, Read, Write};
use std::path::{Path, PathBuf};
use std::time::Instant;

type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn hex(bytes: impl AsRef<[u8]>) -> String {
    bytes.as_ref().iter().map(|byte| format!("{byte:02x}")).collect()
}

fn inventory(root: &Path) -> Result<Value> {
    let mut pending = vec![root.to_path_buf()];
    let mut rows: Vec<(String, u64)> = Vec::new();
    while let Some(folder) = pending.pop() {
        for entry in fs::read_dir(folder)? {
            let entry = entry?;
            let kind = entry.file_type()?;
            if kind.is_symlink() {
                return Err("Generated fixtures must not contain symlinks".into());
            }
            let path = entry.path();
            if kind.is_dir() {
                pending.push(path);
            } else if kind.is_file() {
                let name = path.strip_prefix(root)?.to_str().ok_or("Non-UTF8 fixture")?
                    .replace('\\', "/");
                rows.push((name, entry.metadata()?.len()));
            }
        }
    }
    rows.sort();
    let manifest: String = rows.iter().map(|(name, size)| format!("{name}\t{size}\n")).collect();
    Ok(json!({
        "files": rows.len(),
        "bytes": rows.iter().map(|(_, size)| size).sum::<u64>(),
        "disabled": rows.iter().filter(|(name, _)| name.ends_with(".disabled")).count(),
        "sha256": hex(Sha256::digest(manifest.as_bytes()))
    }))
}

fn hash_files(root: &Path) -> Result<Value> {
    let mut paths: Vec<PathBuf> = fs::read_dir(root)?
        .map(|entry| entry.map(|entry| entry.path())).collect::<std::io::Result<_>>()?;
    paths.sort();
    let mut manifest = String::new();
    let mut size = 0_u64;
    let mut buffer = vec![0_u8; 256 * 1024];
    for path in &paths {
        let mut file = File::open(path)?;
        size += file.metadata()?.len();
        let mut digest = Sha256::new();
        loop {
            let count = file.read(&mut buffer)?;
            if count == 0 { break; }
            digest.update(&buffer[..count]);
        }
        let name = path.file_name().and_then(|name| name.to_str()).ok_or("Non-UTF8 fixture")?;
        manifest.push_str(&format!("{name}\t{}\n", hex(digest.finalize())));
    }
    Ok(json!({"files": paths.len(), "bytes": size,
              "sha256": hex(Sha256::digest(manifest.as_bytes()))}))
}

fn catalog(root: &Path) -> Result<Value> {
    let data: Value = serde_json::from_slice(&fs::read(root.join("catalog.json"))?)?;
    let projects = data["projects"].as_array().ok_or("Missing projects")?;
    let mut selected = Vec::new();
    for row in projects {
        if row["project_type"] != "mod"
            || !row["game_versions"].as_array().ok_or("Missing versions")?
                .iter().any(|v| v == "1.21.1")
            || !row["loaders"].as_array().ok_or("Missing loaders")?
                .iter().any(|v| v == "neoforge") { continue; }
        selected.push(json!({"id": row["id"], "title": row["title"],
            "downloads": row["downloads"], "file": row["files"][0]["filename"]}));
    }
    selected.sort_by(|left, right| {
        right["downloads"].as_u64().cmp(&left["downloads"].as_u64())
            .then_with(|| left["id"].as_str().cmp(&right["id"].as_str()))
    });
    // serde_json's default map ordering and Python sort_keys produce the same bytes.
    let encoded = serde_json::to_vec(&selected)?;
    Ok(json!({"matches": selected.len(), "bytes": encoded.len(),
              "sha256": hex(Sha256::digest(encoded))}))
}

fn main() -> Result<()> {
    let stdout = io::stdout();
    let mut output = stdout.lock();
    writeln!(output, "{}", json!({"ready": true, "implementation": "rust"}))?;
    output.flush()?;
    for line in io::stdin().lock().lines() {
        let request: Value = serde_json::from_str(&line?)?;
        let operation = request["operation"].as_str().ok_or("Missing operation")?;
        if operation == "quit" { return Ok(()); }
        let root = Path::new(request["root"].as_str().ok_or("Missing fixture root")?);
        let started = Instant::now();
        let result = match operation {
            "inventory" => inventory(root)?,
            "sha256" => hash_files(root)?,
            "catalog" => catalog(root)?,
            _ => return Err("Unknown operation".into())
        };
        let elapsed = started.elapsed().as_nanos();
        writeln!(output, "{}", json!({"elapsed_ns": elapsed, "result": result}))?;
        output.flush()?;
    }
    Ok(())
}
