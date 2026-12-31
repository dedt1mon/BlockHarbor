//! v2/v3 cache objects have two independent checks. The ZIP's hashes detect
//! transfer errors. Only compiled NeoForge pins and that installer's own
//! library list authorize a file in the launch cache. Paths never come from
//! the sender. Opaque source/notice documents are checked and discarded.
use super::*;
use crate::{forge, safe_rel, Artifact};
use sha1::{Digest as HashOps, Sha1};
use sha2::Sha256;
use std::collections::BTreeMap;

pub(super) const MANIFEST: &str = "loader-files/manifest.json";
const ERR: &str = "Некорректный комплект NeoForge в ZIP. Проверь версию и целостность архива.";
const MAX_OBJECTS: usize = 1024;
const MAX_SIZE: u64 = 1024 * MIB;

#[derive(Clone, Deserialize, Serialize, PartialEq, Eq)]
pub(super) struct Digest {
    sha1: String,
    sha256: String,
    size: u64,
}

#[derive(Default)]
pub(super) struct Hash {
    vendor: Sha1,
    object: Sha256,
    size: u64,
}

impl Hash {
    pub(super) fn update(&mut self, bytes: &[u8]) {
        self.vendor.update(bytes);
        self.object.update(bytes);
        self.size += bytes.len() as u64;
    }
    pub(super) fn finish(self) -> Digest {
        Digest {
            size: self.size,
            sha1: hex::encode(self.vendor.finalize()),
            sha256: hex::encode(self.object.finalize()),
        }
    }
}

#[derive(Deserialize, Serialize)]
struct Library {
    path: String,
    #[serde(flatten)]
    file: Digest,
}
#[derive(Deserialize)]
struct Document {
    name: String,
    kind: String,
    #[serde(flatten)]
    file: Digest,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct Manifest {
    format: u8,
    minecraft: String,
    loader: String,
    loader_version: String,
    installer: Digest,
    libraries: Vec<Library>,
    #[serde(default, skip_serializing)]
    documents: Vec<Document>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    notices: BTreeMap<String, String>,
}

pub(super) struct Bundle {
    metadata: Manifest,
    objects: BTreeMap<String, Digest>,
}

fn alnum(name: &str) -> bool {
    name.bytes()
        .all(|c| c.is_ascii_alphanumeric() || b"-_.+".contains(&c))
}

fn valid_document(doc: &Document) -> bool {
    let name = &doc.name;
    crate::safe_part(name)
        && alnum(name)
        && name
            .as_bytes()
            .first()
            .is_some_and(u8::is_ascii_alphanumeric)
        && matches!(doc.kind.as_str(), "source" | "notice")
        && [
            ".zip", ".jar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".txt", ".md",
        ]
        .iter()
        .any(|e| name.to_ascii_lowercase().ends_with(e))
}

fn digest(work: &Work<'_>, path: &Path, size: u64, mut copy: Option<&mut File>) -> Result<Digest> {
    let mut f = open(path, size)?;
    let mut hash = Hash::default();
    let mut buf = vec![0; 128 * 1024];
    loop {
        work.check()?;
        let n = f.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        hash.update(&buf[..n]);
        if hash.size > size {
            return Err(CHANGED.into());
        }
        if let Some(out) = copy.as_mut() {
            out.write_all(&buf[..n]).map_err(disk)?;
        }
    }
    if hash.size != size {
        return Err(CHANGED.into());
    }
    Ok(hash.finish())
}

fn redistributable(path: &str, item: &Artifact) -> bool {
    (path.ends_with(".jar") || path.ends_with(".zip"))
        && !path.starts_with("com/mojang/")
        && !path.starts_with("net/minecraft/")
        && !path.starts_with("net/neoforged/minecraft-client-patched/")
        && (!path.starts_with("net/neoforged/neoform/")
            || path.starts_with("net/neoforged/neoform/1."))
        && url::Url::parse(&item.url).ok().is_some_and(|u| {
            u.scheme() == "https"
                && u.host_str().is_some_and(|h| {
                    matches!(
                        h,
                        "maven.neoforged.net"
                            | "maven.minecraftforge.net"
                            | "repo.maven.apache.org"
                            | "repo1.maven.org"
                    )
                })
        })
}

fn matches_item(item: &Artifact, file: &Digest) -> bool {
    item.size == Some(file.size) && item.sha1.as_deref() == Some(&file.sha1)
}

fn cache_digest(work: &Work<'_>, item: &Artifact) -> Result<Option<(PathBuf, Digest)>> {
    let Some(size) = item.size.filter(|n| *n > 0 && *n <= 512 * MIB) else {
        return Ok(None);
    };
    let path = work.data.join("game").join(&item.path);
    match digest(work, &path, size, None) {
        Ok(d) if matches_item(item, &d) => Ok(Some((path, d))),
        _ => {
            work.check()?;
            Ok(None)
        }
    }
}

fn object(key: &str) -> String {
    format!("loader-files/objects/{key}")
}

pub(super) fn prepare(
    work: &Work<'_>,
    p: &Profile,
    rows: &mut Vec<Row>,
) -> Result<Option<Vec<u8>>> {
    let Some(pin) = p
        .loader_version
        .as_deref()
        .filter(|pin| privacy::valid_pin(pin))
    else {
        return Ok(None);
    };
    let src = work
        .data
        .join("game/installers")
        .join(format!("neoforge-{pin}.jar"));
    if !forge::pinned(&p.version, "neoforge", pin)
        || ensure_real(&src).is_err()
        || fs::symlink_metadata(&src)
            .ok()
            .is_none_or(|m| !m.is_file() || !one_link(&src, &m))
    {
        return Ok(None);
    }
    let Ok((installer, libraries)) = forge::neoforge_inputs(&p.version, pin, &src) else {
        return Ok(None);
    };
    let Some((path, file)) = cache_digest(work, &installer)? else {
        return Ok(None);
    };
    let mut metadata = Manifest {
        format: 1,
        minecraft: p.version.clone(),
        loader: p.loader.clone(),
        loader_version: pin.into(),
        installer: file.clone(),
        libraries: vec![],
        documents: vec![],
        notices: BTreeMap::new(),
    };
    let mut total = file.size;
    let mut seen = BTreeSet::from([file.sha256.clone()]);
    rows.push(Row {
        name: object(&file.sha256),
        size: file.size,
        path,
        expected: Some(file),
    });
    for (name, item) in libraries {
        work.check()?;
        if metadata.libraries.len() >= MAX_OBJECTS {
            break;
        }
        if !redistributable(&name, &item) {
            continue;
        }
        let Some((path, file)) = cache_digest(work, &item)? else {
            continue;
        };
        if !seen.contains(&file.sha256) {
            if seen.len() >= MAX_OBJECTS || total + file.size > MAX_SIZE {
                break;
            }
            seen.insert(file.sha256.clone());
            total += file.size;
            rows.push(Row {
                name: object(&file.sha256),
                size: file.size,
                path,
                expected: Some(file.clone()),
            });
        }
        if name.starts_with("net/neoforged/neoform/") {
            metadata
                .notices
                .insert("NeoForm".to_owned(), NEOFORM_NOTICE.into());
        }
        metadata.libraries.push(Library { path: name, file });
    }
    let raw = serde_json::to_vec(&metadata).map_err(|_| ERR)?;
    if raw.len() > MIB as usize {
        return Err(ERR.into());
    }
    Ok(Some(raw))
}

impl Bundle {
    pub(super) fn len(&self) -> usize {
        self.objects.len()
    }
    pub(super) fn parse(ar: &mut Archive, game: &str, pin: &str, format: u8) -> Result<Self> {
        let metadata: Manifest =
            serde_json::from_slice(&ar.read(MANIFEST, MIB)?).map_err(|_| ERR)?;
        if metadata.format != 1
            || metadata.minecraft != game
            || metadata.loader != "neoforge"
            || metadata.loader_version != pin
            || metadata.libraries.len() > MAX_OBJECTS
            || metadata.documents.len() > MAX_OBJECTS
            || (format == 3) == metadata.documents.is_empty()
        {
            return Err(ERR.into());
        }
        let mut paths = BTreeSet::new();
        for lib in &metadata.libraries {
            let path = &lib.path;
            if !safe_rel(path)
                || path.len() > 512
                || path.split('/').count() > 16
                || !path.split('/').all(alnum)
                || !(path.ends_with(".jar") || path.ends_with(".zip"))
                || !paths.insert(path.to_ascii_lowercase())
            {
                return Err(ERR.into());
            }
        }
        paths.clear();
        for doc in &metadata.documents {
            if !valid_document(doc) || !paths.insert(doc.name.to_ascii_lowercase()) {
                return Err(ERR.into());
            }
        }
        let mut objects = BTreeMap::new();
        let lowerhex = |s: &str, n: usize| {
            s.len() == n
                && s.bytes()
                    .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
        };
        for d in std::iter::once(&metadata.installer)
            .chain(metadata.libraries.iter().map(|l| &l.file))
            .chain(metadata.documents.iter().map(|d| &d.file))
        {
            if !lowerhex(&d.sha1, 40)
                || !lowerhex(&d.sha256, 64)
                || d.size == 0
                || d.size > 512 * MIB
                || objects
                    .insert(d.sha256.clone(), d.clone())
                    .is_some_and(|old| &old != d)
            {
                return Err(ERR.into());
            }
        }
        if objects.len() > MAX_OBJECTS || objects.values().map(|o| o.size).sum::<u64>() > MAX_SIZE {
            return Err(ERR.into());
        }
        let mut actual = 0;
        for entry in ar
            .entries()
            .iter()
            .filter(|e| e.name.starts_with("loader-files/") && e.name != MANIFEST)
        {
            let hash = entry
                .name
                .strip_prefix("loader-files/objects/")
                .ok_or(ERR)?;
            if objects.get(hash).is_none_or(|d| d.size != entry.size) {
                return Err(ERR.into());
            }
            actual += 1;
        }
        if actual != objects.len() {
            return Err(ERR.into());
        }
        Ok(Self { metadata, objects })
    }

    pub(super) fn install(&self, ar: &mut Archive, work: &Work<'_>, root: &Path) -> Result<()> {
        let staging = tempfile::Builder::new()
            .prefix(".bh-neo-")
            .tempdir_in(root)
            .map_err(disk)?;
        let folder = staging.path();
        for (i, (key, file)) in self.objects.iter().enumerate() {
            work.check()?;
            (work.stage)("Проверка комплекта NeoForge", i as u64, self.len() as u64);
            ar.extract(&object(key), folder, key, &work.stop)?;
            if &digest(work, &folder.join(key), file.size, None)? != file {
                return Err(ERR.into());
            }
        }
        let m = &self.metadata;
        if forge::pinned(&m.minecraft, "neoforge", &m.loader_version) {
            let path = folder.join(&m.installer.sha256);
            let (installer, official) =
                forge::neoforge_inputs(&m.minecraft, &m.loader_version, &path)?;
            if !matches_item(&installer, &m.installer) {
                return Err(ERR.into());
            }
            let mut verified = vec![(&installer, &m.installer)];
            for library in &m.libraries {
                let item = official.get(&library.path).ok_or(ERR)?;
                if !matches_item(item, &library.file) {
                    return Err(ERR.into());
                }
                if redistributable(&library.path, item) {
                    verified.push((item, &library.file));
                }
            }
            for (item, file) in verified {
                work.check()?;
                let target = work.data.join("game").join(&item.path);
                ensure_real(&target)?;
                if fs::symlink_metadata(&target).is_ok() {
                    continue;
                }
                let parent = target.parent().ok_or(ERR)?;
                fs::create_dir_all(parent).map_err(disk)?;
                ensure_real(parent)?;
                let mut temp = tempfile::NamedTempFile::new_in(parent).map_err(disk)?;
                if &digest(
                    work,
                    &folder.join(&file.sha256),
                    file.size,
                    Some(temp.as_file_mut()),
                )? != file
                {
                    return Err(ERR.into());
                }
                work.check()?;
                if let Err(e) = temp.persist_noclobber(target) {
                    if e.error.kind() != std::io::ErrorKind::AlreadyExists {
                        return Err(disk(e.error));
                    }
                }
            }
        }
        staging.close().map_err(disk)
    }
}

// Included verbatim with the original, unmodified NeoForm archive, as in 3.x.
const NEOFORM_NOTICE: &str = r#"Copyright (c) 2018 Forge Development LLC

This software is provided 'as-is', without any express or implied warranty. In no event will the authors be held liable for any damages arising from the use of this software or data.

Permission is granted to anyone to use this software and data for any purpose, including commercial applications, and to alter it and redistribute it freely, subject to the following restrictions:

1. The origin of this software and data must not be misrepresented; you must not claim that you wrote the original software or data. If you use this software or data in a product, an acknowledgment in the product documentation would be appreciated but is not required.

2. Altered versions must be plainly marked as such, and must not be misrepresented as being the original.

3. This notice may not be removed or altered from any distribution."#;
