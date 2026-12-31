//! After an opt-in migration, the old game cache can supply exact bytes for
//! an ordinary installation. No manifests, receipts or paths from 3.x are
//! trusted. The Rust installer still chooses every file and checks its pin.
use super::*;
use crate::{archives, profiles};

impl Ctx {
    /// Resolve once per installation. A database can enable the known sibling
    /// location, but cannot select arbitrary files or a remote cache.
    pub(crate) fn with_legacy_cache(mut self, data: &Path) -> Self {
        self.legacy_cache = None;
        #[cfg(windows)]
        if !matches!(
            data.components().next(),
            Some(Component::Prefix(prefix))
                if matches!(prefix.kind(), std::path::Prefix::Disk(_) | std::path::Prefix::VerbatimDisk(_))
        ) {
            return self;
        }
        if self.root == data.join("game")
            && data.file_name() == Some("BlockHarbor-4".as_ref())
            && matches!(profiles::load_key(data, "bh4:cache:3x"), Ok(Some(flag)) if flag == "1")
        {
            let root = data.with_file_name("BlockHarbor").join("game-cache");
            if ensure_real(&root).is_ok() && root.is_dir() {
                self.legacy_cache = Some(root);
            }
        }
        self
    }

    /// The caller has already checked the relative path and URL. Only use
    /// Mojang's pinned data. Broken, locked or absent cache files are misses.
    pub(super) fn reuse_legacy(&self, a: &Artifact, url: &Url, dest: &Path) -> Result<bool> {
        let (Some(root), Some(digest), Some(size)) = (&self.legacy_cache, &a.sha1, a.size) else {
            return Ok(false);
        };
        if !eligible(a, digest, url) || dest.try_exists().map_err(disk)? {
            return Ok(false);
        }
        let source = root.join(&a.path);
        let Ok((mut input, meta)) = archives::open_local(&source, "Кэш 3.x недоступен.")
        else {
            return Ok(false);
        };
        if meta.len() != size || size > MAX_FILE || !profiles::one_link(&source, &meta) {
            return Ok(false);
        }

        let mut file = tempfile::Builder::new()
            .suffix(".part")
            .tempfile_in(dest.parent().ok_or("Неверный путь.")?)
            .map_err(disk)?;
        let mut hash = Content::default();
        let mut buffer = [0; 65536];
        loop {
            self.check()?;
            let Ok(n) = input.read(&mut buffer) else {
                return Ok(false);
            };
            if n == 0 {
                break;
            }
            if hash.update(&buffer[..n], a).is_err() {
                return Ok(false);
            }
            file.write_all(&buffer[..n]).map_err(disk)?;
        }
        if hash.finish(a).is_err() {
            return Ok(false);
        }
        self.check()?;
        ensure_real(dest)?;
        file.flush().map_err(disk)?;
        file.persist_noclobber(dest).map_err(|e| disk(e.error))?;
        Ok(true)
    }
}

fn eligible(a: &Artifact, digest: &str, url: &Url) -> bool {
    if url.query().is_some()
        || a.path.iter().any(|part| {
            !part
                .to_str()
                .is_some_and(|s| safe_part(s) && !archives::reserved(s))
        })
    {
        return false;
    }
    if a.path.starts_with("runtime") {
        // Only individual members selected by the bundled Java descriptor.
        return url.host_str() == Some("piston-data.mojang.com")
            && url.path().starts_with(&format!("/v1/objects/{digest}/"));
    }
    let mojang = matches!(
        url.host_str(),
        Some(
            "piston-meta.mojang.com"
                | "piston-data.mojang.com"
                | "launcher.mojang.com"
                | "launchermeta.mojang.com"
                | "libraries.minecraft.net"
                | "resources.download.minecraft.net"
        )
    );
    mojang
        && [
            "assets/objects",
            "assets/indexes",
            "assets/log_configs",
            "versions",
            "libraries",
        ]
        .iter()
        .any(|prefix| a.path.starts_with(prefix))
}
