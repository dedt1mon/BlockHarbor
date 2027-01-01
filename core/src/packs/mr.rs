//! Modrinth pack format v1. Resolve the final client tree during preview.
//! A higher layer can replace exactly the same path, never a case alias.
//! Only the winners are written, always into a fresh staging directory.
use super::{
    archive::{self, Archive},
    download::{self, Downloader},
    Info, Work,
};
use crate::{disk, ensure_real, Result};
use serde::{de, Deserialize};
use std::collections::{BTreeMap, HashMap};
use std::path::Path;
use std::sync::Mutex;

#[cfg(test)]
mod tests;

const INDEX: &str = "modrinth.index.json";
const MAX_INDEX: u64 = 12 * 1024 * 1024;
const MAX_FILES: usize = 40_000;
const LIMIT: &str = "Сборка превышает лимит в 40 000 файлов, 8 ГиБ суммарно или 512 МиБ на файл.";
const DUPLICATE: &str = "В сборке повторяются пути или есть имена, отличающиеся регистром.";
const BAD_INDEX: &str =
    "Проверь modrinth.index.json. Нужен индекс Minecraft с поддерживаемым загрузчиком, размерами файлов и SHA-512.";

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Index {
    format_version: u32,
    game: String,
    version_id: String,
    name: String,
    dependencies: Dependencies,
    files: Vec<Remote>,
}

// An unknown dependency can denote a new loader. Don't silently turn the
// profile into a Vanilla installation. Typed fields reject duplicate keys.
#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "kebab-case")]
struct Dependencies {
    minecraft: String,
    forge: Option<String>,
    neoforge: Option<String>,
    fabric_loader: Option<String>,
}

impl Dependencies {
    fn profile(self) -> Result<(String, String, Option<String>)> {
        let mut target = ("vanilla", None);
        for (loader, pin) in [
            ("fabric", self.fabric_loader),
            ("forge", self.forge),
            ("neoforge", self.neoforge),
        ] {
            if let Some(value) = pin {
                if target.1.is_some() {
                    return Err("В сборке указано несколько загрузчиков Minecraft.".into());
                }
                if value.trim().is_empty() {
                    return Err(BAD_INDEX.into());
                }
                target = (loader, Some(value));
            }
        }
        Ok((self.minecraft, target.0.into(), target.1))
    }
}

#[derive(Deserialize, PartialEq, Eq, Default)]
#[serde(rename_all = "lowercase")]
enum Side {
    #[default]
    Required,
    Optional,
    Unsupported,
}

#[derive(Deserialize)]
struct Environment {
    client: Side,
}

#[derive(Deserialize)]
struct Hashes {
    sha512: String,
    sha1: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Remote {
    path: String,
    hashes: Hashes,
    env: Option<Environment>,
    #[serde(deserialize_with = "mirrors")]
    downloads: Vec<String>,
    file_size: u64,
}

// Do not allocate a Vec for millions of empty URL strings in a small index.
fn mirrors<'de, D: de::Deserializer<'de>>(d: D) -> std::result::Result<Vec<String>, D::Error> {
    struct Mirrors;
    impl<'de> de::Visitor<'de> for Mirrors {
        type Value = Vec<String>;
        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("at most 16 download URLs")
        }
        fn visit_seq<A: de::SeqAccess<'de>>(
            self,
            mut seq: A,
        ) -> std::result::Result<Self::Value, A::Error> {
            let mut list = Vec::new();
            while let Some(url) = seq.next_element()? {
                if list.len() == 16 {
                    return Err(de::Error::invalid_length(17, &self));
                }
                list.push(url);
            }
            Ok(list)
        }
    }
    d.deserialize_seq(Mirrors)
}

impl Remote {
    fn client(&self) -> &Side {
        self.env.as_ref().map_or(&Side::Required, |env| &env.client)
    }
}

enum Input {
    Download(Remote),
    Local { entry: String, size: u64 },
}

pub(super) struct Plan {
    pub info: Info,
    pub(super) manifest: download::Manifest,
    files: BTreeMap<String, Input>,
}

/// Scripts and custom data directories (KubeJS, CraftTweaker, etc.) are
/// legitimate pack content. Account data, launcher state and platform
/// executables have no place in this instance. Never import game libraries
/// even if an archive tries to provide a ready-to-run installation.
fn include(rel: &str) -> Result<bool> {
    archive::validate(rel)?;
    let path = archive::key(rel);
    let top = path.split('/').next().unwrap_or_default();
    let name = path.rsplit('/').next().unwrap_or_default();
    let suffix = name.rsplit_once('.').map(|(_, ext)| ext);
    if top.starts_with(".bh")
        || top.starts_with("bh-")
        || top.starts_with(".blockharbor")
        || matches!(
            top,
            "blockharbor"
                | "blockharbor.json"
                | "instances"
                | "deleted-instances"
                | "development.lock"
                | "settings.sqlite3"
                | "launcher_profiles.json"
                | "java"
                | "jre"
                | "jdk"
                | "runtime"
                | "libraries"
                | "versions"
                | "assets"
                | "natives"
                | ".minecraft"
                | ".fabric"
                | ".quilt"
                | ".forge"
                | ".neoforge"
                | "minecraft.jar"
                | "modrinth.index.json"
        )
        || (top == path && matches!(top, "mods" | "resourcepacks" | "shaderpacks" | "config"))
        || matches!(name, "desktop.ini" | "autorun.inf")
        || matches!(
            suffix,
            Some(
                "exe"
                    | "dll"
                    | "bat"
                    | "cmd"
                    | "com"
                    | "pif"
                    | "scr"
                    | "ps1"
                    | "psm1"
                    | "cpl"
                    | "hta"
                    | "msi"
                    | "lnk"
                    | "url"
                    | "reg"
                    | "vbs"
                    | "vbe"
                    | "scf"
                    | "wsf"
                    | "wsh"
                    | "sys"
            )
        )
    {
        return Err(format!(
            "Сборка содержит запрещённый путь или исполняемый файл Windows — {rel}."
        ));
    }
    Ok(!matches!(
        top,
        "saves"
            | "world"
            | "worlds"
            | "backups"
            | "logs"
            | "crash-reports"
            | "screenshots"
            | "servers.dat"
            | "servers.dat_old"
            | "usercache.json"
            | "accounts"
            | "auth"
    ) && !matches!(
        name,
        "accounts.json"
            | "launcher_accounts.json"
            | "access_token"
            | "tokens.json"
            | "token.json"
            | "credentials.json"
            | ".env"
            | "session.lock"
    ) && suffix != Some("log"))
}

pub(super) fn parse(ar: &mut Archive) -> Result<Plan> {
    let raw = ar.read(INDEX, MAX_INDEX)?;
    let text = std::str::from_utf8(&raw).map_err(|_| BAD_INDEX)?;
    let idx: Index = serde_json::from_str(text).map_err(|_| BAD_INDEX)?;
    if idx.game != "minecraft" || idx.format_version != 1 {
        return Err("Поддерживаются сборки Minecraft в формате Modrinth версии 1.".into());
    }
    if idx.files.len() > MAX_FILES {
        return Err(LIMIT.into());
    }
    if idx.name.trim().is_empty() || idx.version_id.trim().is_empty() || idx.name.len() > 1024 {
        return Err(BAD_INDEX.into());
    }
    let (version, loader, pin) = idx.dependencies.profile()?;
    let mut files = BTreeMap::new();
    let mut skipped = 0;
    for mut item in idx.files {
        if item.client() == &Side::Unsupported {
            continue;
        }
        if !include(&item.path)? {
            skipped += 1;
            continue;
        }
        item.hashes.sha512.make_ascii_lowercase();
        download::validate(&item.downloads, &item.hashes.sha512, item.file_size)?;
        if item
            .hashes
            .sha1
            .as_deref()
            .is_some_and(|s| s.len() != 40 || !s.bytes().all(|b| b.is_ascii_hexdigit()))
        {
            return Err(BAD_INDEX.into());
        }
        if files
            .insert(item.path.clone(), Input::Download(item))
            .is_some()
        {
            return Err(DUPLICATE.into());
        }
    }

    // Consume independent layers in specification order regardless of ZIP order.
    // server-overrides/ and any other archive metadata are deliberately ignored.
    for prefix in ["overrides/", "client-overrides/"] {
        for entry in ar.entries() {
            if let Some(rel) = entry.name.strip_prefix(prefix) {
                if include(rel)? {
                    files.insert(
                        rel.into(),
                        Input::Local {
                            entry: entry.name.clone(),
                            size: entry.size,
                        },
                    );
                } else {
                    skipped += 1;
                }
            }
        }
    }
    if files.len() > MAX_FILES {
        return Err(LIMIT.into());
    }
    archive::validate_files(files.keys().map(String::as_str))?;
    let mut info = Info {
        name: idx.name.trim().into(),
        version,
        loader,
        pin,
        files: files.len(),
        bytes: 0,
        optional: 0,
        warnings: Vec::new(),
    };
    let mut external = false;
    let mut sizes = HashMap::new();
    for input in files.values() {
        let size = match input {
            Input::Download(r) => {
                if sizes
                    .insert(&r.hashes.sha512, r.file_size)
                    .is_some_and(|n| n != r.file_size)
                {
                    return Err("В индексе указан разный размер для одного и того же файла.".into());
                }
                external |= r
                    .downloads
                    .iter()
                    .any(|url| !url.starts_with("https://cdn.modrinth.com/"));
                info.optional += usize::from(r.client() == &Side::Optional);
                r.file_size
            }
            Input::Local { size, .. } => *size,
        };
        if size > 512 * 1024 * 1024 || info.bytes + size > 8 * 1024 * 1024 * 1024 {
            return Err(LIMIT.into());
        }
        info.bytes += size;
    }
    if skipped > 0 {
        info.warnings.push(format!(
            "Пропущено личных файлов, миров и журналов — {skipped}."
        ));
    }
    if external {
        info.warnings
            .push("Часть файлов может загружаться с GitHub или GitLab.".into());
    }
    Ok(Plan { info, files, manifest: download::Manifest::new(&idx.version_id) })
}

impl Plan {
    pub(super) fn install(
        &self,
        ar: &mut Archive,
        work: &Work<'_>,
        root: &Path,
        optional: bool,
    ) -> Result<()> {
        work.check()?;
        ensure_real(root)?;
        let mut groups = BTreeMap::<&str, Vec<&Remote>>::new();
        let mut local = Vec::new();
        let mut total = 0;
        for (path, input) in &self.files {
            match input {
                Input::Download(r) if optional || r.client() == &Side::Required => {
                    groups.entry(&r.hashes.sha512).or_default().push(r);
                    total += 1;
                }
                Input::Download(_) => {}
                Input::Local { entry, .. } => local.push((entry, path)),
            }
        }
        if !groups.is_empty() {
            (work.stage)("Загружаем файлы сборки", 0, total);
            let net = Downloader::new(work.data, work.mode, work.stop.clone())?.with_manifest(self.manifest.clone());
            // One fetch per SHA-512. Materialize independent copies, never links
            // to shared cache entries or to files in another profile.
            let parallel = groups.len().min(4);
            let queue = Mutex::new(groups.into_values());
            let state = Mutex::new((0, None));
            std::thread::scope(|scope| {
                for _ in 0..parallel {
                    scope.spawn(|| loop {
                        if state.lock().unwrap().1.is_some() {
                            break;
                        }
                        let Some(group) = queue.lock().unwrap().next() else {
                            break;
                        };
                        match fetch_group(&net, work, root, &group) {
                            Ok(()) => {
                                let mut status = state.lock().unwrap();
                                status.0 += group.len() as u64;
                                (work.stage)("Загружаем файлы сборки", status.0, total);
                            }
                            Err(error) => {
                                state.lock().unwrap().1.get_or_insert(error);
                                break;
                            }
                        }
                    });
                }
            });
            if let Some(error) = state.into_inner().unwrap().1 {
                return Err(error);
            }
        }
        let count = local.len() as u64;
        for (n, (entry, rel)) in local.into_iter().enumerate() {
            work.check()?;
            (work.stage)("Распаковываем файлы сборки", n as u64, count);
            ar.extract(entry, root, rel, &work.stop)?;
        }
        if count > 0 {
            (work.stage)("Распаковываем файлы сборки", count, count);
        }
        work.check()
    }
}

// Parsing validated all URLs and rejected inconsistent sizes per digest.
// Keep the same bound as a single entry, even for many aliases of one file.
fn mirrors_for_digest(items: &[&Remote]) -> Vec<String> {
    let mut urls = Vec::new();
    for url in items.iter().flat_map(|item| &item.downloads) {
        if !urls.contains(url) {
            urls.push(url.clone());
            if urls.len() == 16 {
                break;
            }
        }
    }
    urls
}

fn fetch_group(net: &Downloader, work: &Work<'_>, root: &Path, items: &[&Remote]) -> Result<()> {
    work.check()?;
    let first = items[0];
    let hash = &first.hashes.sha512;
    let src = net
        .fetch_named(
            &mirrors_for_digest(items),
            hash,
            first.file_size,
            &work.history,
            Path::new(&first.path),
        )
        .map_err(|err| format!("{} — {err}", first.path))?;
    for item in items {
        work.check()?;
        let dest = root.join(&item.path);
        let parent = dest.parent().ok_or(BAD_INDEX)?;
        ensure_real(&dest)?;
        std::fs::create_dir_all(parent).map_err(disk)?;
        ensure_real(&dest)?;
        download::materialize(&src, &dest, hash, item.file_size, &work.stop)?;
    }
    Ok(())
}
