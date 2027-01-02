//! The rendering adapter is a per-process client component. It is acquired
//! from a fixed release, never from a Steam peer, archive or update manifest.
use super::*;
use crate::{
    manager::Manager,
    mods::api::{Api, ModFile},
};
use std::path::PathBuf;

const FILE: &str = "BlockHarbor-Client-CustomSkinLoader-15.2.jar";
const MARK: &str = ".bh/skin-provider-15.2.sha256";
const SIZE: u64 = 224975;
const URL: &str =
    "https://cdn.modrinth.com/data/idMHQ4n2/versions/MIqTJrm5/CustomSkinLoader_Universal-15.2.jar";
const SHA512: &str = "4b542f088a8b2ffc94c1e890895c344afd46fe94f089c46884007c02e4e4444906334b6c65e29412939e299fcd00b8b28b0166803a6269019bec20b6c0b53ca3";
const CONFLICT:&str="В сборке другой или отключённый CustomSkinLoader. Для скинов BlockHarbor нужна одна активная копия Universal 15.2.";
const CORRUPT:&str="Не удалось проверить файл CustomSkinLoader 15.2. Перезапусти загрузку после проверки папки игры.";

// Never exclude a different JAR, even if a modpack chooses the reserved name.
// This test is also used by the mod index, exports, extra windows and Steam sync.
pub(crate) fn managed(path: &Path) -> bool {
    if crate::manager::coop::chat::managed(path) {
        return true;
    }
    if path.file_name().and_then(|n| n.to_str()) != Some(FILE) {
        return false;
    }
    let Some(root) = path.parent().and_then(Path::parent) else {
        return false;
    };
    files::read(&root.join(MARK), 64).ok().flatten().as_deref() == Some(HASH.as_bytes())
        && exact(path)
}

pub(in crate::manager) fn temporary(root: &Path) -> bool {
    managed(&local(root))
}
fn exact(path: &Path) -> bool {
    files::read(path, SIZE)
        .ok()
        .flatten()
        .is_some_and(|raw| raw.len() as u64 == SIZE && digest(&raw) == HASH)
}
fn local(root: &Path) -> PathBuf {
    root.join("mods").join(FILE)
}

pub(in crate::manager) fn provisioned(root: &Path) -> bool {
    status(root) == Ok(true) && files::provider(root).is_ok()
}

// Detect user installations before downloading. Respect disabled and renamed
// copies. Never load a plugin or unpack a class while examining the directory.
fn installed(root: &Path) -> Result<bool> {
    let dir = root.join("mods");
    ensure_real(&dir)?;
    if !dir.try_exists().map_err(disk)? {
        return Ok(false);
    }
    let mut found = false;
    for entry in fs::read_dir(&dir).map_err(disk)? {
        let path = entry.map_err(disk)?.path();
        let name = path
            .file_name()
            .ok_or(CHANGED)?
            .to_string_lossy()
            .to_ascii_lowercase();
        let disabled = name.ends_with(".jar.disabled");
        if !name.ends_with(".jar") && !disabled {
            continue;
        }
        let meta = fs::symlink_metadata(&path).map_err(disk)?;
        if crate::linked(&meta) || !meta.is_file() || !one_link(&path, &meta) {
            return Err(CHANGED.into());
        }
        let pinned = meta.len() == SIZE && exact(&path);
        let other = name.contains("customskinloader")
            || (meta.len() <= 1024 * 1024
                && crate::mods::jar::open_jar(&path).is_ok_and(|archive| {
                    archive.file_names().flatten().any(|name| {
                        matches!(
                            name.as_ref(),
                            "customskinloader/CustomSkinLoader.class"
                                | "META-INF/jar-jar/CustomSkinLoader-Common.jar"
                        )
                    })
                }));
        if !pinned && !other {
            continue;
        }
        if disabled || !pinned || found {
            return Err(CONFLICT.into());
        }
        found = true;
    }
    Ok(found)
}

// A mapped, local player can be drawn directly. Never supersede a user
// provider, a disabled display preference, or an unverified configuration.
pub(in crate::manager) fn direct_available(root: &Path) -> bool {
    if !matches!(installed(root), Ok(false)) { return false; }
    match State::load(root) {
        Ok(None) => files::empty(&root.join("CustomSkinLoader")).is_ok(),
        Ok(Some(state)) => state.enabled && files::check_config(root).is_ok(),
        Err(_) => false,
    }
}

fn download(m: &Manager) -> Result<Vec<u8>> {
    let base = m.data.join("game").join("blockharbor-client");
    ensure_real(&base)?;
    fs::create_dir_all(&base).map_err(disk)?;
    let path = base.join(format!("{HASH}.jar"));
    if let Some(raw) = files::read(&path, SIZE)? {
        if raw.len() as u64 == SIZE && digest(&raw) == HASH {
            return Ok(raw);
        }
        // An unknown file is left intact. Download a verified private copy.
    }
    let dir = tempfile::Builder::new()
        .prefix("skin-")
        .tempdir_in(&base)
        .map_err(disk)?;
    let incoming = dir.path().join(FILE);
    Api::new(&m.data, crate::auth::network(&m.data)?, m.stop.clone())?
        .with_history(&m.transfers)
        .download(
            &ModFile {
                url: URL.into(),
                filename: "CustomSkinLoader_Universal-15.2.jar".into(),
                sha512: SHA512.into(),
                size: SIZE,
                primary: true,
            },
            &incoming,
        )?;
    let bytes = files::read(&incoming, SIZE)?.ok_or(CORRUPT)?;
    if bytes.len() as u64 != SIZE || digest(&bytes) != HASH {
        return Err(CORRUPT.into());
    }
    if !path.try_exists().map_err(disk)? {
        files::create(&path, &bytes)?;
    }
    Ok(bytes)
}

pub(in crate::manager) enum Lease {
    Provider { root: PathBuf, temporary: bool },
    Vanilla(PathBuf),
}
impl Drop for Lease {
    fn drop(&mut self) {
        let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
        match self {
            Self::Vanilla(root) => {
                let _ = vanilla::detach(root);
            }
            Self::Provider { root, temporary } => {
                let _ = refresh(root, &[], files::provider);
                // End the launch-scoped cape capability even in a solo session
                // where no player texture was ever published.
                let _ = files::cape_config(root, false);
                if *temporary {
                    let _ = detach(root);
                }
            }
        }
    }
}

fn detach(root: &Path) -> Result<()> {
    let mark = root.join(MARK);
    if files::read(&mark, 64)?.is_none() {
        return Ok(());
    }
    let path = local(root);
    if files::read(&mark, 64)?.as_deref() != Some(HASH.as_bytes()) {
        return Err(CHANGED.into());
    }
    if path.try_exists().map_err(disk)? {
        if !exact(&path) {
            return Err(CHANGED.into());
        }
        fs::remove_file(path).map_err(disk)?;
    }
    fs::remove_file(mark).map_err(disk)
}
/// Only called for an idle game directory. A terminated launcher may have
/// left its private component behind while Java was still using it.
pub(in crate::manager) fn remove_stale(root: &Path) -> Result<()> {
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    vanilla::detach(root)?;
    if root.join(MARK).try_exists().map_err(disk)? {
        detach(root)?;
        refresh(root, &[], files::provider)?;
    }
    Ok(())
}

pub(in crate::manager) fn begin(root: &Path, manager: &Manager) -> Result<Lease> {
    acquire(root, || download(manager))
}
fn acquire(root: &Path, fetch: impl FnOnce() -> Result<Vec<u8>>) -> Result<Lease> {
    // Don't hold a render, wardrobe, progress or Steam lock across HTTP.
    let present = installed(root)?;
    let current = State::load(root)?;
    if current.is_none() {
        files::empty(&root.join("CustomSkinLoader"))?
    }
    if current.as_ref().is_some_and(|state| !state.enabled) {
        return Err("Показ скинов отключён для этой сборки.".into());
    }
    let raw = if present { None } else { Some(fetch()?) };
    let guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    if present != installed(root)? {
        return Err(CHANGED.into());
    }
    if let Some(data) = &raw {
        if data.len() as u64 != SIZE || digest(data) != HASH {
            return Err(CORRUPT.into());
        }
    }
    configure_local(root, true)?;
    if let Some(data) = &raw {
        // Write the local-only configuration before publishing a mod file.
        // On failed publication, don't remove anyone else's copy.
        files::create(&root.join(MARK), HASH.as_bytes())?;
        if let Err(e) = files::create(&local(root), data) {
            let _ = fs::remove_file(root.join(MARK));
            return Err(e);
        }
    }
    let lease = Lease::Provider {
        root: root.to_owned(),
        temporary: !present,
    };
    // A guest can equip a cape after the JVM has already read its config.
    // Enable the local-only source before spawning, even without a local
    // wearer. Do not rewrite unrelated user configurations.
    let capes = files::cape_config(root, true);
    drop(guard);
    capes?;
    preflight(root)?;
    Ok(lease)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn automatic_activation_never_clobbers_disabled_providers_configs_or_bad_content() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        assert!(acquire(root, || Ok(vec![0; SIZE as usize])).is_err());
        assert!(!local(root).exists());
        assert!(!root.join(CONF).exists());
        let mod_path = root.join("mods/CustomSkinLoader_Universal-15.2.jar.disabled");
        files::create(&mod_path, b"disabled").unwrap();
        assert!(acquire(root, || panic!("disabled")).is_err());
        assert_eq!(fs::read(&mod_path).unwrap(), b"disabled");
        fs::remove_file(mod_path).unwrap();
        files::create(&root.join(CONF), b"user config").unwrap();
        assert!(acquire(root, || panic!("custom config")).is_err());
        assert_eq!(fs::read(root.join(CONF)).unwrap(), b"user config");
        files::create(&local(root), b"unknown bytes").unwrap();
        files::create(&root.join(MARK), HASH.as_bytes()).unwrap();
        assert!(!managed(&local(root)));
        assert!(remove_stale(root).is_err());
        assert_eq!(fs::read(local(root)).unwrap(), b"unknown bytes");
    }
    #[test]
    fn private_runtime_is_removed_and_user_owned_provider_is_retained() {
        let Some(file) = std::env::var_os("BH_CSL_JAR") else {
            return;
        };
        let raw = fs::read(file).unwrap();
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        assert_eq!(
            hex::encode(<sha2::Sha512 as sha2::Digest>::digest(&raw)),
            SHA512
        );
        let lease = acquire(root, || Ok(raw.clone())).unwrap();
        assert!(managed(&local(root)));
        assert!(provisioned(root));
        drop(lease);
        assert!(!local(root).exists());
        assert!(!root.join(MARK).exists());
        let lease = acquire(root, || Ok(raw.clone())).unwrap();
        remove_stale(root).unwrap();
        assert!(!local(root).exists());
        drop(lease);
        let path = root.join("mods/user-renamed.jar");
        fs::write(&path, &raw).unwrap();
        drop(acquire(root, || panic!("redownload")).unwrap());
        assert_eq!(fs::read(path).unwrap(), raw);
        assert!(!local(root).exists());
    }
}
