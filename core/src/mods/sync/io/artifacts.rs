//! Use the same transport as pack installation, with stricter redirect rules.
//! Download into a private directory on the staging volume. The cache exists
//! for one operation, so publishing to staging never doubles the disk budget.
use super::{check, Work};
use crate::{
    disk, ensure_real,
    mods::{
        api::run_batch,
        journal::move_new,
        scan::{regular, MAX_BYTES},
    },
    packs::download::Downloader,
    Result,
};
use bh_sync::{validate_source, ModFile, Source};
use sha1::{Digest, Sha1};
use std::collections::BTreeSet;
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::atomic::AtomicBool;
use url::Url;

const BAD: &str = "Проверь размер, источник и контрольные суммы файла в манифесте.";
const CONFLICT: &str = "Временный файл уже существует. Проверь состав сборки и повтори сравнение.";

fn redirect(previous: &Url, next: &Url) -> bool {
    if next.scheme() != "https"
        || next.port().is_some()
        || !next.username().is_empty()
        || next.password().is_some()
        || next.fragment().is_some()
    {
        return false;
    }
    let kind = match (previous.host_str(), next.host_str()) {
        (Some("cdn.modrinth.com"), Some("cdn.modrinth.com")) => "modrinth",
        (Some("github.com"), Some("github.com")) => "github",
        (
            Some("github.com"),
            Some("release-assets.githubusercontent.com" | "objects.githubusercontent.com"),
        ) => {
            let Some((bucket, key)) = next
                .path()
                .strip_prefix("/github-production-release-asset")
                .and_then(|path| path.split_once('/'))
            else {
                return false;
            };
            return !key.is_empty()
                && (bucket.is_empty()
                    || bucket.strip_prefix('-').is_some_and(|suffix| {
                        !suffix.is_empty() && suffix.bytes().all(|c| c.is_ascii_hexdigit())
                    }));
        }
        _ => return false,
    };
    validate_source(&Source {
        kind: kind.into(),
        version_id: String::new(),
        url: next.as_str().into(),
    })
    .is_ok()
}

fn validate(jobs: &[(&ModFile, PathBuf)]) -> Result<()> {
    let mut paths = BTreeSet::new();
    let mut hashes = BTreeSet::new();
    let digest = |v: &str, n: usize| v.len() == n && v.bytes().all(|c| c.is_ascii_hexdigit());
    for (item, path) in jobs {
        if !(4..=MAX_BYTES).contains(&item.size)
            || !(1..=8).contains(&item.sources.len())
            || !digest(&item.hashes.sha512, 128)
            || !(item.hashes.sha1.is_empty() || digest(&item.hashes.sha1, 40))
        {
            return Err(BAD.into());
        }
        for source in &item.sources {
            validate_source(source)?;
        }
        ensure_real(path)?;
        if path.try_exists().map_err(disk)?
            || !paths.insert(path.to_string_lossy().to_lowercase())
            || !hashes.insert(item.hashes.sha512.to_ascii_lowercase())
        {
            return Err(CONFLICT.into());
        }
    }
    Ok(())
}

// The downloader already checked size and SHA-512 while writing the bytes.
// Check ZIP magic and, if supplied, the second digest before staging the JAR.
fn verify(path: &Path, item: &ModFile, stop: &AtomicBool) -> Result<()> {
    check(stop)?;
    if regular(path)?.len() != item.size {
        return Err(BAD.into());
    }
    let mut file = File::open(path).map_err(disk)?.take(item.size + 1);
    let mut prefix = [0; 4];
    file.read_exact(&mut prefix).map_err(disk)?;
    if &prefix != b"PK\x03\x04" {
        return Err("Полученный файл не является архивом мода.".into());
    }
    if !item.hashes.sha1.is_empty() {
        let mut hash = Sha1::new();
        hash.update(prefix);
        let mut chunk = vec![0; 64 * 1024];
        loop {
            check(stop)?;
            let n = file.read(&mut chunk).map_err(disk)?;
            if n == 0 {
                break;
            }
            hash.update(&chunk[..n]);
        }
        if file.limit() != 1
            || !hex::encode(hash.finalize()).eq_ignore_ascii_case(&item.hashes.sha1)
        {
            return Err("SHA-1 или размер файла не совпадает с манифестом.".into());
        }
    }
    check(stop)
}

pub(super) fn fetch(work: &Work, jobs: &[(&ModFile, PathBuf)]) -> Result<()> {
    validate(jobs)?;
    let parent = jobs.first().and_then(|(_, p)| p.parent()).ok_or(CONFLICT)?;
    let temp = tempfile::tempdir_in(parent).map_err(disk)?;
    let downloader =
        Downloader::new(temp.path(), work.mode, work.stop.clone())?.with_redirect_filter(redirect);
    let stop = work.stop.clone();
    let history = &work.history;
    let stage = &|_: &str, d, t| (work.stage)("Загружаем моды из манифеста", d, t);
    run_batch(jobs, stage, |(item, path)| {
        let urls = item
            .sources
            .iter()
            .map(|s| s.url.clone())
            .collect::<Vec<_>>();
        let stage_file = || {
            let cache = downloader.fetch_named(
                &urls,
                &item.hashes.sha512,
                item.size,
                history,
                Path::new(&item.path),
            )?;
            verify(&cache, item, &stop)?;
            ensure_real(path)?;
            move_new(&cache, path).map_err(disk)
        };
        stage_file().map_err(|e| format!("Мод «{}». {e}", item.mod_id))
    })?;
    check(&stop)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::NetworkMode;
    use bh_sync::{Hashes, Role, Side};
    use sha2::Sha512;
    use std::fs;
    use std::sync::Arc;

    const CDN:&str="https://cdn.modrinth.com/data/EsAfCjCV/versions/lH9KEmGA/appleskin-forge-mc1.20.1-2.5.0.jar";
    const GITHUB: &str = "https://github.com/account/repository/releases/download/v1/mod.jar";
    const ASSET:&str="https://release-assets.githubusercontent.com/github-production-release-asset/1/asset?signature=secret";

    fn item(data: &[u8]) -> ModFile {
        ModFile {
            path: "mods/file.jar".into(),
            mod_id: "appleskin".into(),
            version: "2.5.0".into(),
            side: Side::Both,
            role: Role::Required,
            size: data.len() as u64,
            hashes: Hashes {
                sha1: hex::encode(Sha1::digest(data)),
                sha512: hex::encode(Sha512::digest(data)),
            },
            sources: vec![Source {
                kind: "modrinth".into(),
                url: CDN.into(),
                version_id: "lH9KEmGA".into(),
            }],
        }
    }

    #[test]
    fn restrict_redirects_even_if_allowed_for_normal_packs() {
        let cdn = Url::parse(CDN).unwrap();
        let github = Url::parse(GITHUB).unwrap();
        let asset = Url::parse(ASSET).unwrap();
        assert!(redirect(&github, &asset));
        assert!(redirect(&github, &github));
        assert!(redirect(&cdn, &cdn));
        assert!(!redirect(&cdn, &github));
        assert!(!redirect(&cdn, &asset));
        assert!(!redirect(&asset, &asset));
        for url in [
            "https://gitlab.com/example/project/releases/download/v1/mod.jar",
            "https://github.com/account/repo/tree/mod.jar",
            "https://objects.githubusercontent.com/untrusted",
            "https://raw.githubusercontent.com/user/repo/file.jar",
            "http://release-assets.githubusercontent.com/github-production-release-asset",
            "https://cdn.modrinth.com/not-a-mod.jar",
        ] {
            let target = Url::parse(url).unwrap();
            assert!(!redirect(&cdn, &target));
            assert!(!redirect(&github, &target));
        }
    }

    #[test]
    fn validate_all_jobs_before_first_download() {
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("first.jar");
        let later = tmp.path().join("other.jar");
        let file = item(b"PK\x03\x04payload");
        assert!(validate(&[(&file, path.clone())]).is_ok());
        let mut other = item(b"PK\x03\x04payload2");
        assert!(validate(&[(&file, path.clone()), (&other, path.clone())]).is_err());
        other.sources[0].url = ASSET.into();
        assert!(validate(&[(&file, path.clone()), (&other, later.clone())]).is_err());
        assert!(!path.exists() && !later.exists());
        fs::write(&path, "player data").unwrap();
        assert!(validate(&[(&file, path.clone())]).is_err());
        assert_eq!(fs::read(path).unwrap(), b"player data");
    }

    #[test]
    fn reject_swapped_archive_wrong_digest_size_and_cancellation() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("file");
        let data = b"PK\x03\x04payload";
        fs::write(&path, data).unwrap();
        let mut file = item(data);
        let stop = AtomicBool::new(false);
        verify(&path, &file, &stop).unwrap();
        assert!(verify(&path, &file, &AtomicBool::new(true)).is_err());
        fs::write(&path, b"PK\x03\x04payload2").unwrap();
        assert!(verify(&path, &file, &stop).is_err());
        fs::write(&path, b"PK\x03\x04changed").unwrap();
        assert!(verify(&path, &file, &stop).is_err());
        file.hashes.sha1.clear();
        fs::write(&path, b"executable!").unwrap();
        assert!(verify(&path, &file, &stop).is_err());
    }

    #[test]
    #[ignore = "Uses a public AppleSkin release from Modrinth"]
    fn live_sync_download_and_digest_failure_leave_no_temporary_files() {
        let tmp = tempfile::tempdir().unwrap();
        let profile = crate::profiles::Profile {
            id: "test".into(),
            name: "Test".into(),
            version: "1.20.1".into(),
            loader: "forge".into(),
            loader_version: Some("47.4.32".into()),
            favorite: false,
        };
        let work = Work {
            history: Default::default(),
            data: tmp.path(),
            root: tmp.path().to_owned(),
            p: &profile,
            mode: NetworkMode::Auto,
            stop: Arc::default(),
            stage: &|_, _, _| {},
        };
        let mut file = item(&[]);
        file.size = 47447;
        file.hashes.sha512="0fd04f8d2e7a4d384fb9b3ae8f975dc3cd8cf41800c9e712e62f254ea5802c7831e1afef6a7579a7ebd0ae6a909958d35392e74e3b08de1a70c001884741d846".into();
        file.hashes.sha1 = "7688bc34a0b222d65c0d7e1e959cc78bcb6eb989".into();
        let path = tmp.path().join("download");
        fetch(&work, &[(&file, path.clone())]).unwrap();
        assert_eq!(fs::metadata(&path).unwrap().len(), file.size);
        fs::remove_file(&path).unwrap();
        file.hashes.sha512 = "0".repeat(128);
        assert!(fetch(&work, &[(&file, path.clone())]).is_err());
        assert!(fs::read_dir(tmp.path()).unwrap().next().is_none());
    }
}
