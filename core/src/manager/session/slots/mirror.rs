//! Refresh a fixed set of build inputs without sharing handles or hard
//! links. Saves, screenshots, logs and other durable per-window files never
//! enter the managed inventory, even if its on-disk contents are malformed.
use super::*;
use sha2::{Digest, Sha256};
use std::io::Write;

const STATIC: &[&str] = &[
    "mods",
    "resourcepacks",
    "shaderpacks",
    "defaultconfigs",
    "kubejs",
    "scripts",
    "datapacks",
    "resources",
    "patchouli_books",
    "openloader",
    "global_packs",
];
const SEED: &[&str] = &[
    "config",
    "options.txt",
    "optionsof.txt",
    "optionsshaders.txt",
];
const MARKER: &str = ".blockharbor-run.json";
const FORMAT: &str = "BlockHarborGameRun/4";
const BAD: &str = "Не удалось подтвердить папку дополнительного окна. Проверь «Папки окон».";
const CHANGED: &str = "Файлы сборки изменились при копировании. Повтори запуск.";
const MAX_MARKER: usize = 16 * 1024 * 1024;
const MAX_FILES: usize = 60_000;
const LIMIT: &str = "В сборке слишком много файлов для отдельного окна.";

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Marker {
    format: String,
    id: String,
    slot: u8,
    files: BTreeMap<String, String>,
}

fn ordinary(path: &Path) -> Result<Option<fs::Metadata>> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(meta)
            if !crate::linked(&meta)
                && (meta.is_dir() || (meta.is_file() && profiles::one_link(path, &meta))) =>
        {
            Ok(Some(meta))
        }
        Ok(_) => Err(BAD.into()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(disk(e)),
    }
}
fn regular(path: &Path) -> Result<Option<fs::Metadata>> {
    match ordinary(path)? {
        Some(m) if !m.is_file() => Err(BAD.into()),
        other => Ok(other),
    }
}
fn create(path: &Path) -> Result<()> {
    ensure_real(path)?;
    fs::create_dir_all(path).map_err(disk)?;
    ensure_real(path)
}
fn safe_static(name: &str) -> bool {
    name.split_once('/')
        .is_some_and(|(first, _)| STATIC.contains(&first))
        && safe_rel(name)
}
impl Marker {
    fn open(dest: &Path, id: &str, slot: u8) -> Result<Self> {
        if ordinary(dest)?.is_none() {
            create(dest.parent().ok_or(BAD)?)?;
            let marker = Self {
                format: FORMAT.into(),
                id: id.into(),
                slot,
                files: BTreeMap::new(),
            };
            fs::create_dir(dest).map_err(disk)?;
            if let Err(e) = marker.save(dest) {
                let _ = fs::remove_dir(dest);
                return Err(e);
            }
            return Ok(marker);
        }
        let path = dest.join(MARKER);
        regular(&path)?
            .filter(|m| m.len() <= MAX_MARKER as u64)
            .ok_or(BAD)?;
        let mut bytes = Vec::new();
        File::open(path)
            .map_err(disk)?
            .take(MAX_MARKER as u64 + 1)
            .read_to_end(&mut bytes)
            .map_err(disk)?;
        let old: Self = serde_json::from_slice(&bytes).map_err(|_| BAD)?;
        if old.format != FORMAT
            || old.id != id
            || old.slot != slot
            || old.files.len() > 2 * MAX_FILES
            || old.files.iter().any(|(name, hash)| {
                !safe_static(name)
                    || hash.len() != 64
                    || !hash.bytes().all(|c| c.is_ascii_hexdigit())
            })
        {
            return Err(BAD.into());
        }
        Ok(old)
    }
    fn save(&self, dest: &Path) -> Result<()> {
        let bytes = serde_json::to_vec(self).map_err(|_| BAD)?;
        if bytes.len() > MAX_MARKER {
            return Err(LIMIT.into());
        }
        atomic_write(&dest.join(MARKER), &bytes)
    }
}

#[derive(Default)]
struct Tree {
    names: BTreeSet<String>,
    bytes: u64,
    count: usize,
}
impl Tree {
    fn walk(&mut self, root: &Path, name: String, ctx: &Ctx) -> Result<()> {
        ctx.check()?;
        if !safe_rel(&name) || name.split('/').count() > 64 {
            return Err(BAD.into());
        }
        let current = root.join(&name);
        let Some(info) = ordinary(&current)? else {
            return Ok(());
        };
        self.count += 1;
        if self.count > MAX_FILES {
            return Err(LIMIT.into());
        }
        if info.is_dir() {
            for entry in fs::read_dir(current).map_err(disk)? {
                let file = entry
                    .map_err(disk)?
                    .file_name()
                    .into_string()
                    .map_err(|_| BAD)?;
                self.walk(root, format!("{name}/{file}"), ctx)?;
            }
        } else {
            if !safe_static(&name) && !SEED.contains(&name.as_str()) && !name.starts_with("config/")
            {
                return Err(BAD.into());
            }
            if name
                .strip_prefix("resourcepacks/")
                .is_some_and(crate::manager::render::private_pack)
                || name.starts_with("mods/") && crate::manager::render::managed(&current)
            {
                return Ok(());
            }
            self.bytes = self.bytes.saturating_add(info.len());
            if self.bytes > 16 * 1024u64.pow(3) {
                return Err(LIMIT.into());
            }
            self.names.insert(name);
        }
        Ok(())
    }
}
fn digest(path: &Path, ctx: &Ctx, mut out: Option<&mut File>) -> Result<String> {
    let meta = regular(path)?.ok_or(CHANGED)?;
    if meta.len() > 16 * 1024u64.pow(3) {
        return Err(LIMIT.into());
    }
    let mut input = File::open(path).map_err(disk)?;
    let mut hash = Sha256::new();
    let mut buf = vec![0u8; 128 * 1024];
    let mut count = 0u64;
    let before = crate::file_identity(path, &meta);
    loop {
        ctx.check()?;
        let n = input.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        count += n as u64;
        if count > meta.len() {
            return Err(CHANGED.into());
        }
        hash.update(&buf[..n]);
        if let Some(output) = out.as_mut() {
            output.write_all(&buf[..n]).map_err(disk)?;
        }
    }
    let after = regular(path)?.ok_or(CHANGED)?;
    if count != meta.len()
        || meta.len() != after.len()
        || before != crate::file_identity(path, &after)
    {
        return Err(CHANGED.into());
    }
    Ok(hex::encode(hash.finalize()))
}

fn check_idle(dest: &Path) -> Result<()> {
    let worlds = dest.join("saves");
    if ordinary(&worlds)?.is_none() {
        return Ok(());
    }
    for entry in fs::read_dir(worlds).map_err(disk)? {
        let world = entry.map_err(disk)?.path();
        if !ordinary(&world)?.is_some_and(|m| m.is_dir()) {
            continue;
        }
        let lock = world.join("session.lock");
        if regular(&lock)?.is_some() {
            let file = File::open(lock).map_err(disk)?;
            file.try_lock()
                .map_err(|_| "Мир из дополнительного окна уже открыт.")?;
        }
    }
    Ok(())
}

pub(super) fn prepare(data: &Path, p: &Profile, slot: u8, ctx: &Ctx) -> Result<()> {
    if !(1..=MAX).contains(&slot) || !safe_part(&p.id) {
        return Err(INVALID.into());
    }
    let source = directory(data, &p.id, 0);
    let dest = directory(data, &p.id, slot);
    let mut marker = Marker::open(&dest, &p.id, slot)?;
    check_idle(&dest)?;
    for folder in ["screenshots", "logs", "crash-reports", "saves", "config"] {
        ensure_real(&dest.join(folder))?;
    }
    // Only copy settings on the first successful creation, then leave
    // every slot's preferences and user-specific mod configs independent.
    let mut tree = Tree::default();
    let mut existing = Tree::default();
    for folder in STATIC {
        tree.walk(&source, folder.to_string(), ctx)?;
        existing.walk(&dest, folder.to_string(), ctx)?;
    }
    for file in SEED {
        if ordinary(&dest.join(file))?.is_none() {
            tree.walk(&source, file.to_string(), ctx)?;
        }
    }
    let mut names = BTreeMap::new();
    for name in tree
        .names
        .iter()
        .chain(existing.names.iter())
        .chain(marker.files.keys())
    {
        if names
            .insert(name.to_lowercase(), name)
            .is_some_and(|other| other != name)
        {
            return Err("Два файла в папке окна отличаются только регистром имён.".into());
        }
    }
    // Refuse to silently launch a user-added JAR or modify an unmanaged file.
    if existing
        .names
        .iter()
        .any(|name| !marker.files.contains_key(name))
    {
        return Err("В папке окна есть файлы, не входящие в сборку. Перенеси их через «Папки окон» и повтори запуск.".into());
    }
    let stage = tempfile::Builder::new()
        .prefix("prepare-")
        .tempdir_in(dest.parent().ok_or(BAD)?)
        .map_err(disk)?;
    let mut current = BTreeMap::new();
    let mut updates = vec![];
    let mut backup = BTreeSet::new();
    let mut stale = BTreeSet::new();
    for (i, name) in tree.names.iter().enumerate() {
        ctx.progress("Проверяем файлы окна", i as u64, tree.names.len() as u64);
        let src = source.join(name);
        let dst = dest.join(name);
        let expected = digest(&src, ctx, None)?;
        if safe_static(name) {
            current.insert(name.clone(), expected.clone());
        }
        if regular(&dst)?.is_some() {
            let hash = digest(&dst, ctx, None)?;
            if hash == expected {
                continue;
            }
            if marker.files.get(name) != Some(&hash) {
                backup.insert(name.clone());
            }
        }
        let mut tmp = tempfile::NamedTempFile::new_in(stage.path()).map_err(disk)?;
        if digest(&src, ctx, Some(tmp.as_file_mut()))? != expected {
            return Err(CHANGED.into());
        }
        if name == "options.txt" {
            crate::manager::render::clean_seed(&source, tmp.path())?;
        }
        tmp.as_file().sync_all().map_err(disk)?;
        updates.push((name, tmp));
    }
    for name in existing.names.difference(&tree.names) {
        if marker.files.get(name) == Some(&digest(&dest.join(name), ctx, None)?) {
            stale.insert(name);
        } else {
            backup.insert(name.clone());
        }
    }
    ctx.check()?;
    // Record the union first. If interrupted after any rename, a later
    // attempt can still classify both old and newly published files.
    marker.files.extend(current.clone());
    marker.save(&dest)?;
    let recovery = dest
        .join(".blockharbor-config-backups")
        .join(uuid::Uuid::new_v4().simple().to_string());
    for name in backup {
        ctx.check()?;
        let from = dest.join(&name);
        let path = recovery.join(name);
        create(path.parent().ok_or(BAD)?)?;
        regular(&from)?.ok_or(CHANGED)?;
        fs::rename(from, path).map_err(disk)?;
    }
    for name in stale {
        ctx.check()?;
        let old = dest.join(name);
        regular(&old)?.ok_or(CHANGED)?;
        fs::remove_file(old).map_err(disk)?;
    }
    for (name, tmp) in updates {
        ctx.check()?;
        let path = dest.join(name);
        create(path.parent().ok_or(BAD)?)?;
        regular(&path)?;
        crate::publish(tmp, &path)?;
    }
    marker.files = current;
    marker.save(&dest)?;
    ctx.check()
}
