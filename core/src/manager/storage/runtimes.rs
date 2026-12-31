//! Reachability for the shared game tree. A launch index only *protects*
//! files. The only source of deletion candidates is pinned Mojang metadata.
//! In particular, a Maven-looking filename is never proof of ownership.
use crate::{
    ensure_real, java, linked,
    manager::{integrity::health, marker, weekly},
    minecraft,
    profiles::{self, Profile, State},
    safe_part, safe_rel, Artifact,
};
use serde::Deserialize;
use serde_json::Value;
use sha1::{Digest, Sha1};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::{self, Read},
    path::{Path, PathBuf},
    sync::OnceLock,
};

const LAN: &str = "blockharbor-lan-1.8.9";
type Pins = BTreeMap<String, String>;

fn pins() -> Option<&'static Pins> {
    #[derive(Deserialize)]
    struct Entry {
        id: String,
        sha1: String,
    }
    #[derive(Deserialize)]
    struct Catalog {
        versions: Vec<Entry>,
    }
    static PINS: OnceLock<Option<Pins>> = OnceLock::new();
    PINS.get_or_init(|| {
        let list: Catalog = serde_json::from_slice(include_bytes!("../../mojang.json")).ok()?;
        Some(list.versions.into_iter().map(|v| (v.id, v.sha1)).collect())
    })
    .as_ref()
}

fn regular(path: &Path) -> Option<u64> {
    ensure_real(path).ok()?;
    let m = fs::symlink_metadata(path).ok()?;
    (m.is_file() && !linked(&m) && profiles::one_link(path, &m)).then_some(m.len())
}

fn read(path: &Path, limit: u64) -> Option<Vec<u8>> {
    let size = regular(path)?;
    if size > limit {
        return None;
    }
    let mut bytes = Vec::with_capacity(size as usize);
    File::open(path)
        .ok()?
        .take(size + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    (bytes.len() as u64 == size).then_some(bytes)
}

#[derive(Debug)]
pub(super) struct Candidate {
    pub(super) path: PathBuf,
    size: u64,
    modified: std::time::SystemTime,
    identity: String,
}

impl Candidate {
    pub(super) fn valid(&self, m: &fs::Metadata) -> bool {
        m.is_file()
            && !linked(m)
            && self.size == m.len()
            && m.modified().ok() == Some(self.modified)
            && crate::file_identity(&self.path, m).as_ref() == Some(&self.identity)
    }

    fn verified(path: PathBuf, size: u64, expected: &str) -> Option<Self> {
        if size > 512 * 1024 * 1024 || regular(&path) != Some(size) {
            return None;
        }
        let file = File::open(&path).ok()?;
        let info = file.metadata().ok()?;
        let candidate = Self {
            size,
            modified: info.modified().ok()?,
            identity: crate::file_identity(&path, &info)?,
            path,
        };
        let mut hash = Sha1::new();
        if io::copy(&mut file.take(size + 1), &mut hash).ok()? != size
            || hex::encode(hash.finalize()) != expected
        {
            return None;
        }
        ensure_real(&candidate.path).ok()?;
        candidate
            .valid(&fs::symlink_metadata(&candidate.path).ok()?)
            .then_some(candidate)
    }
}

// Local descriptions are never used without checking the exact parsed bytes.
// The weekly list can only extend what is protected, not nominate files.
fn base(game: &Path, id: &str, protecting: bool) -> Option<Value> {
    if !safe_part(id) {
        return None;
    }
    let sha = pins()?.get(id).cloned().or_else(|| {
        if !protecting {
            return None;
        }
        Some(weekly::entry(id)?["sha1"].as_str()?.to_owned())
    })?;
    let path = game.join("versions").join(id).join(format!("{id}.json"));
    let bytes = read(&path, 16 * 1024 * 1024)
        .filter(|v| hex::encode(Sha1::digest(v)) == sha)
        .or_else(|| {
            if !protecting {
                return None;
            }
            crate::bundled::lookup(&Artifact {
                path,
                url: String::new(),
                size: None,
                sha1: Some(sha),
            })
        })?;
    let meta: Value = serde_json::from_slice(&bytes).ok()?;
    (meta["id"] == id).then_some(meta)
}

fn libs(meta: &Value) -> Option<Vec<Artifact>> {
    minecraft::loader_files(meta, "https://libraries.minecraft.net").ok()
}
fn key(path: &Path) -> String {
    path.to_string_lossy()
        .replace('\\', "/")
        .to_ascii_lowercase()
}

#[derive(Default)]
struct Keep {
    versions: BTreeSet<String>,
    components: BTreeSet<String>,
    libraries: BTreeSet<String>,
}

impl Keep {
    fn reserve(&mut self, data: &Path, p: &Profile, path: &Path) -> Option<()> {
        let installed = health::retained_launch(data, p, path).ok()?;
        if let Some((java, libraries)) = installed {
            let component = java.split('/').nth(1)?;
            if java != format!("runtime/{component}/windows-x64/{component}/bin/java.exe") {
                return None;
            }
            self.components.insert(component.to_ascii_lowercase());
            self.libraries
                .extend(libraries.into_iter().map(|p| p.to_ascii_lowercase()));
        } else if p.id == LAN {
            return Some(());
        }
        // A new profile can already share the downloads of a removed one.
        // Reserve its vanilla dependencies even before the first launch.
        if self.versions.insert(p.version.clone()) {
            let meta = base(&data.join("game"), &p.version, true)?;
            let runtime = java::offline_runtime(&meta).ok()?;
            self.components.insert(runtime.component.to_owned());
            self.libraries
                .extend(libs(&meta)?.into_iter().map(|a| key(&a.path)));
        }
        Some(())
    }

    fn collect(data: &Path, state: &State) -> Option<Self> {
        let mut keep = Self::default();
        for (deleted, profiles, folder) in [
            (false, &state.profiles, "instances"),
            (true, &state.deleted, "deleted-instances"),
        ] {
            let ids: BTreeSet<_> = profiles.iter().map(|p| p.id.as_str()).collect();
            let root = data.join(folder);
            ensure_real(&root).ok()?;
            if root.try_exists().ok()? {
                for entry in fs::read_dir(&root).ok()? {
                    let item = entry.ok()?;
                    if linked(&item.metadata().ok()?) {
                        return None;
                    }
                    if item.file_type().ok()?.is_dir()
                        && !ids.contains(item.file_name().to_str()?)
                        && item.path().join("bh-install.json").try_exists().ok()?
                    {
                        return None;
                    }
                }
            }
            for p in profiles {
                if !safe_part(&p.id) || !root.join(&p.id).is_dir() {
                    return None;
                }
                keep.reserve(data, p, &marker(data, p, deleted))?;
            }
        }
        // A reserved non-UUID installation lives outside instances/.
        let lan = Profile {
            id: LAN.into(),
            name: String::new(),
            version: "1.8.9".into(),
            loader: "vanilla".into(),
            loader_version: None,
            favorite: false,
        };
        keep.reserve(
            data,
            &lan,
            &data.join("game/versions/1.8.9/bh-lan-client.json"),
        )?;
        Some(keep)
    }
}

fn runtime_files(game: &Path, keep: &Keep, result: &mut Vec<Candidate>) -> Option<()> {
    let tree = game.join("runtime");
    ensure_real(&tree).ok()?;
    if !tree.try_exists().ok()? {
        return Some(());
    }
    for item in fs::read_dir(&tree).ok()? {
        let item = item.ok()?;
        let Ok(name) = item.file_name().into_string() else {
            continue;
        };
        if !safe_part(&name) || keep.components.contains(&name.to_ascii_lowercase()) {
            continue;
        }
        let platform = item.path().join("windows-x64");
        let Some(raw) = read(&platform.join(format!("{name}.manifest.json")), 512 * 1024) else {
            continue;
        };
        let Some(runtime) = java::cached_runtime(&name, &raw) else {
            continue;
        };
        // Keep the small descriptor and installation records. They support
        // clean retries if the OS has a lock on part of a runtime.
        let body = platform.join(runtime.component);
        for (relative, (size, hash)) in runtime.files {
            let path = body.join(relative);
            if let Some(file) = Candidate::verified(path, size, &hash) {
                result.push(file);
            }
        }
    }
    Some(())
}

fn library_files(game: &Path, keep: &Keep, result: &mut Vec<Candidate>) -> Option<()> {
    let root = game.join("versions");
    ensure_real(&root).ok()?;
    if !root.try_exists().ok()? {
        return Some(());
    }
    let mut checked = BTreeSet::new();
    for item in fs::read_dir(&root).ok()? {
        let Ok(id) = item.ok()?.file_name().into_string() else {
            continue;
        };
        if keep.versions.contains(&id) {
            continue;
        }
        let Some(files) = base(game, &id, false).as_ref().and_then(libs) else {
            continue;
        };
        for file in files {
            let (Some(size), Some(sha)) = (file.size, file.sha1) else {
                continue;
            };
            let k = key(&file.path);
            if !k.starts_with("libraries/")
                || !safe_rel(&k)
                || !k.ends_with(".jar")
                || keep.libraries.contains(&k)
                || !checked.insert(k)
            {
                continue;
            }
            let path = game.join(file.path);
            if let Some(file) = Candidate::verified(path, size, &sha) {
                result.push(file);
            }
        }
    }
    Some(())
}

/// Absolute paths to individual files, never roots. None means an uncertain
/// installation snapshot; unrelated cleanup categories can still be offered.
pub(super) fn candidates(data: &Path, state: &State) -> Option<Vec<Candidate>> {
    let game = data.join("game");
    ensure_real(&game).ok()?;
    if !game.try_exists().ok()? {
        return Some(Vec::new());
    }
    let keep = Keep::collect(data, state)?;
    let mut files = Vec::new();
    runtime_files(&game, &keep, &mut files)?;
    library_files(&game, &keep, &mut files)?;
    files.sort_unstable_by(|a, b| a.path.cmp(&b.path));
    files.dedup_by(|a, b| a.path == b.path);
    Some(files)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::profiles::Op;
    use serde_json::json;

    fn fixture() -> (tempfile::TempDir, PathBuf, State) {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("BlockHarbor-4");
        let state = profiles::state(&data).unwrap();
        fs::create_dir_all(data.join("game")).unwrap();
        (tmp, data, state)
    }
    fn put(path: &Path, bytes: &[u8]) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, bytes).unwrap();
    }
    fn profile(data: &Path) -> State {
        profiles::apply(
            data,
            Op::Create {
                name: "Local".into(),
                version: "1.8".into(),
                loader: "vanilla".into(),
                loader_version: None,
                optimize: false,
            },
        )
        .unwrap()
    }

    // Mojang Java 8 includes a legitimate empty file. No fake runtime pins,
    // network access, executable or extra fixture archive required.
    fn legacy(data: &Path) -> (PathBuf, PathBuf) {
        let folder = data.join("game/runtime/jre-legacy/windows-x64");
        let manifest = folder.join("jre-legacy.manifest.json");
        let a = Artifact {
            path: PathBuf::new(),
            url: String::new(),
            size: None,
            sha1: Some("03828bb8455f3cef94869286a0d941dd16933239".into()),
        };
        put(&manifest, &crate::bundled::lookup(&a).unwrap());
        let empty = folder.join("jre-legacy/lib/security/trusted.libraries");
        put(&empty, b"");
        (manifest, empty)
    }

    #[test]
    fn only_pinned_unchanged_java_files_no_untrusted_manifest() {
        let (_tmp, data, state) = fixture();
        let (manifest, empty) = legacy(&data);
        let list = || candidates(&data, &state).unwrap();
        let mut first = list();
        assert_eq!(first.len(), 1);
        let before = first.pop().unwrap();
        assert_eq!(before.path, empty);
        assert!(empty.exists());
        put(&empty, b"custom configuration");
        assert!(!before.valid(&fs::metadata(&empty).unwrap()));
        assert!(list().is_empty());
        put(&empty, b"");
        let second = data.join("second");
        fs::hard_link(&empty, &second).unwrap();
        assert!(list().is_empty());
        fs::remove_file(second).unwrap();
        put(&manifest, br#"{"files":{}}"#);
        assert!(list().is_empty());
    }

    #[test]
    fn active_and_trashed_uninstalled_profiles_reserve_java_and_libraries() {
        let (_tmp, data, _) = fixture();
        let _ = legacy(&data);
        let state = profile(&data);
        let ids = Keep::collect(&data, &state).unwrap();
        assert!(ids.components.contains("jre-legacy") && !ids.libraries.is_empty());
        assert!(candidates(&data, &state).unwrap().is_empty());
        let state = profiles::apply(&data, Op::Delete { id: state.active }).unwrap();
        assert_eq!(state.deleted.len(), 1);
        assert!(candidates(&data, &state).unwrap().is_empty());
    }

    #[test]
    fn index_is_authoritative_for_loader_libraries_and_lan_helper() {
        let (_tmp, data, _) = fixture();
        let state = profile(&data);
        let p = state
            .profiles
            .iter()
            .find(|p| p.id == state.active)
            .unwrap();
        let save = |id: &str, v: &str, marker: PathBuf| {
            let receipt = json!({"id":id,"game":v,"loader":"vanilla","target":v,"complete":true,
                "java":"runtime/jre-legacy/windows-x64/jre-legacy/bin/java.exe","javaMajor":8});
            put(&marker, &serde_json::to_vec(&receipt).unwrap());
            let file = format!("libraries/Shared/{id}.jar");
            let index = json!({"receipt":receipt,"files":{
                format!("versions/{v}/{v}.json"):"a".repeat(64),
                format!("versions/{v}/{v}.jar"):"b".repeat(64),
                file:"c".repeat(64)}});
            profiles::save_key(
                &data,
                &format!("bh4:launch-index:1:{id}"),
                &index.to_string(),
            )
            .unwrap();
        };
        save(&p.id, &p.version, marker(&data, p, false));
        save(
            LAN,
            "1.8.9",
            data.join("game/versions/1.8.9/bh-lan-client.json"),
        );
        let keep = Keep::collect(&data, &state).unwrap();
        for id in [LAN, p.id.as_str()] {
            assert!(keep
                .libraries
                .contains(&format!("libraries/shared/{id}.jar")));
        }
        profiles::save_key(&data, &format!("bh4:launch-index:1:{}", p.id), "{}").unwrap();
        assert!(candidates(&data, &state).is_none());
    }

    #[test]
    fn no_reachability_guesses_for_unregistered_installs_or_fake_descriptors() {
        let (_tmp, data, state) = fixture();
        let game = data.join("game");
        let jar = game.join("libraries/a/b/1/b-1.jar");
        put(&jar, b"custom");
        let meta = json!({"id":"1.8","libraries":[{"name":"a:b:1","downloads":{
            "artifact":{"path":"a/b/1/b-1.jar","url":"https://libraries.minecraft.net/a/b/1/b-1.jar",
                "size":6,"sha1":hex::encode(Sha1::digest(b"custom"))}}}]});
        put(
            &game.join("versions/1.8/1.8.json"),
            &serde_json::to_vec(&meta).unwrap(),
        );
        assert!(base(&game, "1.8", false).is_none());
        assert!(candidates(&data, &state).unwrap().is_empty());
        let before =
            Candidate::verified(jar.clone(), 6, &hex::encode(Sha1::digest(b"custom"))).unwrap();
        assert!(before.valid(&fs::metadata(&jar).unwrap()));
        assert!(
            Candidate::verified(jar.clone(), 6, &hex::encode(Sha1::digest(b"edited"))).is_none()
        );
        let changed = jar.with_extension("new");
        put(&changed, b"edited");
        fs::remove_file(&jar).unwrap();
        fs::rename(&changed, &jar).unwrap();
        assert!(!before.valid(&fs::metadata(&jar).unwrap()));
        put(&data.join("instances/unknown/bh-install.json"), b"{}");
        assert!(candidates(&data, &state).is_none());
    }

    #[cfg(unix)]
    #[test]
    fn runtime_redirect_cannot_supply_candidates() {
        let (_tmp, data, state) = fixture();
        let (manifest, _) = legacy(&data);
        let dir = manifest.parent().unwrap();
        let elsewhere = data.join("outside");
        fs::rename(dir, &elsewhere).unwrap();
        std::os::unix::fs::symlink(&elsewhere, dir).unwrap();
        assert!(candidates(&data, &state).unwrap().is_empty());
    }
}
