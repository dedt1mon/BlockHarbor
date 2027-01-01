//! Pack-specific recovery. This is enabled only for entries of an already
//! validated modrinth.index.json, never for map or arbitrary file downloads.
use super::*;
use serde::Serialize;

#[derive(Clone, Serialize)]
pub(in crate::packs) struct Manifest {
    pub(in crate::packs) version_id: String,
    pub(in crate::packs) archive_sha512: String,
    pub(in crate::packs) catalog: Option<(String, String)>,
}

impl Manifest {
    pub(in crate::packs) fn new(id: &str) -> Self {
        // Local pack metadata is untrusted. Never persist URLs or user paths.
        let version_id = id
            .chars()
            .take(120)
            .filter(|c| c.is_alphanumeric() || " ._-+".contains(*c))
            .collect();
        Self {
            version_id,
            archive_sha512: String::new(),
            catalog: None,
        }
    }
}

#[derive(Default, Serialize)]
pub(super) struct Attempt {
    pub mirror: usize,
    pub revalidated: bool,
    pub hops: Vec<(String, u16)>,
    pub content_length: Option<u64>,
    pub received: u64,
    pub sha512: Option<String>,
    pub html: bool,
    pub outcome: String,
}

impl Attempt {
    pub fn last_host(&self) -> &str {
        self.hops.last().map_or("Сервер", |(host, _)| host.as_str())
    }
}

pub(super) fn looks_like_html(bytes: &[u8]) -> bool {
    let bytes = bytes
        .strip_prefix(&[0xef, 0xbb, 0xbf])
        .unwrap_or(bytes)
        .trim_ascii_start();
    [b"<!doctype html".as_slice(), b"<html", b"<head>", b"<body>"]
        .iter()
        .any(|prefix| {
            bytes
                .get(..prefix.len())
                .is_some_and(|s| s.eq_ignore_ascii_case(prefix))
        })
}

impl Downloader {
    pub(in crate::packs) fn with_manifest(mut self, manifest: Manifest) -> Self {
        self.manifest = Some(manifest);
        self
    }

    // Caller holds the per-digest lock inside the exclusive import operation.
    // A wrong manifest size does NOT imply that the cached object is corrupt.
    pub(super) fn cache_status(&self, path: &Path, hash: &str, size: u64) -> Result<Cache> {
        if self.manifest.is_none() {
            return cached(path, hash, size, &self.stop, std::io::sink())
                .map(|ok| if ok { Cache::Hit } else { Cache::Miss });
        }
        check(&self.stop)?;
        ensure_real(path)?;
        let meta = match fs::symlink_metadata(path) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(Cache::Miss),
            Err(e) => return Err(disk(e)),
            Ok(m) if linked(&m) || !m.is_file() || !one_link(path, &m) => return Err(CACHE.into()),
            Ok(m) => m,
        };
        if meta.len() <= LIMIT && cached(path, hash, meta.len(), &self.stop, std::io::sink())? {
            if meta.len() != size {
                return Ok(Cache::SizeConflict(meta.len()));
            }
            return Ok(Cache::Hit);
        }
        check(&self.stop)?;
        // Keep a single inert file per rejected hash. Only the canonical digest
        // path is ever considered for installation. Never follow links.
        let rejected = self.root.join(format!("rejected-{hash}.bin"));
        ensure_real(&rejected)?;
        if let Ok(m) = fs::symlink_metadata(&rejected) {
            if !m.is_file() || linked(&m) || !one_link(&rejected, &m) {
                return Err(CACHE.into());
            }
        }
        fs::rename(path, rejected).map_err(disk)?;
        Ok(Cache::Rejected)
    }

    // Diagnostic is best-effort. Missing write permission must never hide
    // the original error. Only the first failing transfer of each import wins.
    pub(super) fn record_failure(
        &self,
        name: &Path,
        hash: &str,
        size: u64,
        cache: Cache,
        attempts: &[Attempt],
    ) {
        let (Some(manifest), Some(root)) = (&self.manifest, self.root.parent()) else {
            return;
        };
        if !self.logged.swap(true, Ordering::AcqRel) {
            let report = serde_json::json!({
                "unix_seconds": std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_secs(),
                "manifest": manifest,
                "filename": name.file_name().and_then(|s| s.to_str()),
                "expected_sha512": hash,
                "expected_size": size,
                "cache": cache,
                "attempts": attempts,
            });
            let _ = crate::atomic_write(
                &root.join("pack-install-last-error.json"),
                report.to_string().as_bytes(),
            );
        }
    }
}

#[derive(Clone, Copy, PartialEq, Serialize)]
pub(super) enum Cache {
    Hit,
    Miss,
    Rejected,
    SizeConflict(u64),
}
