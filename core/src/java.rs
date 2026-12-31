//! Mojang Java runtimes for Windows x64, independent of JAVA_HOME and PATH.
//!
//! The publisher's Windows x64 index was inspected on 2026-12-20:
//! https://piston-meta.mojang.com/v1/products/java-runtime/2ec0cc96c44e5a76b9c8b7c39df7210883d12871/all.json
//! The index is mutable. Each supported manifest is pinned here so that neither
//! a local version JSON nor an untrusted cache can introduce an executable URL.
//! Refresh these pins together with the version matrix in a new build.
use crate::{safe_part, safe_rel, Artifact, Ctx, Result};
use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

#[derive(Clone, Copy, Debug)]
struct Build {
    major: u64,
    name: &'static str,
    sha1: &'static str,
    sha256: &'static str,
    size: u64,
}

const J8: Build = Build {
    major: 8,
    name: "8u51-cacert462b08",
    sha1: "03828bb8455f3cef94869286a0d941dd16933239",
    sha256: "5f5d38401ae3c0ceb945e34bfcd43dbdc85694f8447d6bb17c762f8149b7de55",
    size: 80031,
};
const J16: Build = Build {
    major: 16,
    name: "16.0.1.9.1",
    sha1: "5e91f68978e873ef3b4f533dc1dcb73c2e9efff7",
    sha256: "78ddb545c8daa5e8ce56eb763ef79c3870aa51fc90cea45ce656928ebbf0f9be",
    size: 147226,
};
const J17: Build = Build {
    major: 17,
    name: "17.0.21.1-1",
    sha1: "5d9c7ff216ad4caeb0da99fb306bc0195d594b6a",
    sha256: "0f37556b42992d131321bb30f7139307454127aa2865103ef3d98cc8cc926d9b",
    size: 148608,
};
const J21: Build = Build {
    major: 21,
    name: "21.0.13.1-1",
    sha1: "24da0f69072f1c2a97918923d89e78ff75e0d6d6",
    sha256: "35e132734be6c965cb43019e678bf634da142fdede8a1a6e06661c5171bcb7ea",
    size: 148566,
};
const J25: Build = Build {
    major: 25,
    name: "25.0.5.1-1",
    sha1: "d441e0e6d05f3cb87d3c522fa257734ea3c4260c",
    sha256: "a81a24a4b0a19faa8aee64bbec083bdd7a63345e40d8f3836215d6f55fc0887c",
    size: 152710,
};
const BUILDS: &[(&str, Build)] = &[
    ("jre-legacy", J8),
    ("java-runtime-alpha", J16),
    ("java-runtime-gamma", J17),
    ("java-runtime-beta", J17),
    ("java-runtime-gamma-snapshot", J17),
    ("java-runtime-delta", J21),
    ("java-runtime-epsilon", J25),
];

fn select(meta: &Value) -> Result<(&'static str, Build)> {
    let bad = "Версия Java в данных Minecraft неизвестна или не поддерживается.";
    let Some(j) = meta.as_object().ok_or(bad)?.get("javaVersion") else {
        // Original older versions (including 1.6.4) may omit javaVersion.
        return Ok(("jre-legacy", J8));
    };
    let obj = j.as_object().ok_or(bad)?;
    let major = obj
        .get("majorVersion")
        .map(|v| v.as_u64().ok_or(bad))
        .transpose()?;
    let component = obj
        .get("component")
        .map(|v| v.as_str().ok_or(bad))
        .transpose()?;
    if major.is_none() && component.is_none() {
        return Err(bad.into());
    }
    BUILDS
        .iter()
        .copied()
        .find(|&(key, build)| {
            component.is_none_or(|v| v == key) && major.is_none_or(|v| v == build.major)
        })
        .ok_or_else(|| bad.into())
}

#[derive(Deserialize)]
struct Manifest {
    files: BTreeMap<String, Entry>,
}
#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "lowercase")]
enum Entry {
    Directory,
    File { downloads: Downloads },
}
#[derive(Deserialize)]
struct Downloads {
    raw: Raw,
}
#[derive(Deserialize)]
struct Raw {
    url: String,
    sha1: String,
    size: u64,
}

impl Raw {
    fn valid(&self) -> bool {
        const EMPTY_SHA1: &str = "da39a3ee5e6b4b0d3255bfef95601890afd80709";
        let prefix = format!("https://piston-data.mojang.com/v1/objects/{}/", self.sha1);
        self.sha1.len() == 40
            && self
                .sha1
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            && (self.size == 0) == (self.sha1 == EMPTY_SHA1)
            && self.size <= 128 * 1024 * 1024
            && self.url.strip_prefix(&prefix).is_some_and(|name| {
                safe_part(name)
                    && name
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"._-+@".contains(&b))
            })
    }
}

fn parse(data: &[u8], build: Build) -> Result<Manifest> {
    if data.len() as u64 != build.size || hex::encode(Sha256::digest(data)) != build.sha256 {
        return Err("Повреждён манифест Java. Повтори установку.".into());
    }
    let manifest: Manifest =
        serde_json::from_slice(data).map_err(|_| "Неверный формат манифеста Java.")?;
    validate(&manifest, build.major)?;
    Ok(manifest)
}

/// Read-only inventory for diagnostics. Never consult a URL, a local manifest
/// or the installer's mutable cache to decide which executable files to read.
pub(crate) struct OfflineRuntime {
    pub component: &'static str,
    pub major: u64,
    pub files: BTreeMap<String, (u64, String)>,
    pub directories: std::collections::BTreeSet<String>,
}

pub(crate) fn offline_runtime(meta: &Value) -> Result<OfflineRuntime> {
    let (component, build) = select(meta)?;
    let bytes = crate::bundled::lookup(&Artifact {
        path: PathBuf::new(),
        url: String::new(),
        sha1: Some(build.sha1.into()),
        size: Some(build.size),
    })
    .ok_or("Недоступен встроенный манифест Java.")?;
    inventory(component, build, &bytes)
}

/// Storage maintenance may only consider installations identified by an
/// exact Mojang component and the pinned manifest stored by our installer.
pub(crate) fn cached_runtime(component: &str, bytes: &[u8]) -> Option<OfflineRuntime> {
    let &(name, build) = BUILDS.iter().find(|&&(name, _)| name == component)?;
    inventory(name, build, bytes).ok()
}

fn inventory(component: &'static str, build: Build, bytes: &[u8]) -> Result<OfflineRuntime> {
    let mut runtime = OfflineRuntime {
        component,
        major: build.major,
        files: BTreeMap::new(),
        directories: std::collections::BTreeSet::from([String::new()]),
    };
    for (name, entry) in parse(bytes, build)?.files {
        match entry {
            Entry::Directory => {
                runtime.directories.insert(name);
            }
            Entry::File { downloads } => {
                let raw = downloads.raw;
                runtime.files.insert(name, (raw.size, raw.sha1));
            }
        }
    }
    Ok(runtime)
}

fn validate(m: &Manifest, major: u64) -> Result<()> {
    let bad = "Небезопасная или неполная запись в манифесте Java.";
    if m.files.len() > 2048 {
        return Err(bad.into());
    }
    let mut names = HashSet::new();
    let mut bytes = 0u64;
    for (name, entry) in &m.files {
        if !name.is_ascii() || !safe_rel(name) || !names.insert(name.to_ascii_lowercase()) {
            return Err(bad.into());
        }
        if let Some((parent, _)) = name.rsplit_once('/') {
            if !matches!(m.files.get(parent), Some(Entry::Directory)) {
                return Err(bad.into());
            }
        }
        if let Entry::File { downloads } = entry {
            if !downloads.raw.valid() {
                return Err(bad.into());
            }
            bytes += downloads.raw.size;
            if bytes > 512 * 1024 * 1024 {
                return Err(bad.into());
            }
        }
    }
    for key in [
        "bin/java.exe",
        "bin/javaw.exe",
        "bin/server/jvm.dll",
        "release",
        if major == 8 {
            "lib/rt.jar"
        } else {
            "lib/modules"
        },
    ] {
        if !matches!(m.files.get(key), Some(Entry::File { downloads }) if downloads.raw.size > 0) {
            return Err(bad.into());
        }
    }
    Ok(())
}

fn read_limited(file: &Path, limit: u64) -> Result<Vec<u8>> {
    let bad = "Не удалось прочитать проверяемый файл Java.";
    let mut bytes = Vec::new();
    fs::File::open(file)
        .map_err(|_| bad)?
        .take(limit + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| bad)?;
    if bytes.len() as u64 > limit {
        return Err(bad.into());
    }
    Ok(bytes)
}

fn win64_exe(data: &[u8]) -> bool {
    if !data.starts_with(b"MZ") {
        return false;
    }
    let Some(raw) = data.get(60..64).and_then(|b| b.try_into().ok()) else {
        return false;
    };
    let offset = u32::from_le_bytes(raw) as usize;
    offset >= 64
        && data.get(offset..).is_some_and(|pe| {
            pe.starts_with(b"PE\0\0\x64\x86") && pe.get(24..26) == Some(&[0x0b, 0x02])
        })
}

fn release_matches(data: &[u8], major: u64) -> bool {
    let Some(v) = std::str::from_utf8(data).ok().and_then(|s| {
        s.lines().find_map(|line| {
            line.strip_prefix("JAVA_VERSION=\"")
                .and_then(|v| v.strip_suffix('"'))
        })
    }) else {
        return false;
    };
    let v = v.strip_prefix("1.").unwrap_or(v);
    v.split('.').next().and_then(|s| s.parse::<u64>().ok()) == Some(major)
}

// Do not run a verified java.exe from a cache containing unexpected libraries.
// Leave unrelated files untouched. A legitimate interrupted download is retried
// by Ctx before this check, with no pending marker treated as proof of success.
fn check_directory(ctx: &Ctx, root: &Path, directory: &str, manifest: &Manifest) -> Result<()> {
    let bad = "В каталоге Java есть посторонний файл или ссылка. Проверь папку runtime.";
    let folder = if directory.is_empty() {
        root.to_owned()
    } else {
        root.join(directory)
    };
    let path = ctx.resolve(&folder)?;
    for item in fs::read_dir(path).map_err(|_| "Не удалось проверить содержимое папки Java.")?
    {
        let item = item.map_err(|_| bad)?;
        let name = item.file_name().into_string().map_err(|_| bad)?;
        let key = if directory.is_empty() {
            name
        } else {
            format!("{directory}/{name}")
        };
        let meta = item.metadata().map_err(|_| bad)?;
        if crate::linked(&meta) {
            return Err(bad.into());
        }
        match manifest.files.get(&key) {
            Some(Entry::Directory) if meta.is_dir() => {}
            Some(Entry::File { .. }) if meta.is_file() => {}
            // Tempfiles left by interrupted downloads never supply a runtime file.
            None if meta.is_file() && key.ends_with(".part") => {}
            _ => return Err(bad.into()),
        }
    }
    Ok(())
}

/// Resolve the *vanilla* version's Java and return a verified absolute executable.
/// No registry lookup, PATH fallback, script, archive extraction or child process.
pub fn install(ctx: &Ctx, meta: &Value) -> Result<PathBuf> {
    let (component, build) = select(meta)?;
    let platform = PathBuf::from("runtime").join(component).join("windows-x64");
    let root = platform.join(component);
    let descriptor = Artifact {
        path: platform.join(format!("{component}.manifest.json")),
        url: format!(
            "https://piston-meta.mojang.com/v1/packages/{}/manifest.json",
            build.sha1
        ),
        sha1: Some(build.sha1.into()),
        size: Some(build.size),
    };
    ctx.check()?;
    ctx.progress(&format!("Проверяем Java {}", build.major), 0, 1);
    crate::bundled::fetch(ctx, &descriptor)?;
    let data = read_limited(&ctx.resolve(&descriptor.path)?, build.size)?;
    let manifest = parse(&data, build)?;
    let mut artifacts = Vec::new();
    let mut dirs = vec![""];
    for (name, entry) in &manifest.files {
        ctx.check()?;
        let path = root.join(name);
        match entry {
            Entry::Directory => dirs.push(name.as_str()),
            Entry::File { downloads } => {
                let raw = &downloads.raw;
                if raw.size == 0 {
                    // Java 8's empty trusted.libraries has a valid empty-file hash.
                    // It need not round trip through a downloader that rejects 0 bytes.
                    let full = ctx.resolve(&path)?;
                    if !fs::metadata(full).is_ok_and(|m| m.is_file() && m.len() == 0) {
                        ctx.write(&path, &[])?;
                    }
                } else {
                    artifacts.push(Artifact {
                        path,
                        url: raw.url.clone(),
                        sha1: Some(raw.sha1.clone()),
                        size: Some(raw.size),
                    });
                }
            }
        }
    }
    for directory in &dirs {
        ctx.check()?;
        let folder = if directory.is_empty() {
            root.clone()
        } else {
            root.join(directory)
        };
        let path = ctx.resolve(&folder)?;
        fs::create_dir_all(path).map_err(|_| "Не удалось создать каталог Java.")?;
    }
    ctx.batch(&format!("Устанавливаем Java {}", build.major), artifacts)?;
    ctx.check()?;
    for directory in dirs {
        ctx.check()?;
        check_directory(ctx, &root, directory, &manifest)?;
    }
    let mut inventory = String::new();
    for (name, entry) in &manifest.files {
        let Entry::File { downloads } = entry else {
            continue;
        };
        ctx.check()?;
        let path = ctx.resolve(&root.join(name))?;
        let raw = &downloads.raw;
        let info = fs::symlink_metadata(&path).map_err(|_| "Установка Java не завершена.")?;
        if !info.is_file() || info.len() != raw.size {
            return Err("Файл Java отсутствует или изменился.".into());
        }
        let created = info
            .created()
            .or_else(|_| info.modified())
            .ok()
            .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
            .map_or(0, |t| t.as_nanos());
        inventory.push_str(&format!("{name} /#// {} {created}\n", raw.sha1));
    }
    for name in ["bin/java.exe", "bin/javaw.exe"] {
        if !win64_exe(&read_limited(&ctx.resolve(&root.join(name))?, 1024 * 1024)?) {
            return Err("Получен неподходящий исполняемый файл Java для Windows x64.".into());
        }
    }
    if !release_matches(
        &read_limited(&ctx.resolve(&root.join("release"))?, 65536)?,
        build.major,
    ) {
        return Err("Версия установленной Java не совпала с требованиями Minecraft.".into());
    }
    ctx.check()?;
    ctx.write(
        &platform.join(format!("{component}.sha1")),
        inventory.as_bytes(),
    )?;
    ctx.write(&platform.join(".version"), build.name.as_bytes())?;
    ctx.resolve(&root.join("bin/java.exe"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn bundled_java_manifests_match_windows_x64_builds() {
        for build in [J8, J16, J17, J21, J25] {
            let descriptor = Artifact {
                path: "runtime/manifest.json".into(),
                url: String::new(),
                sha1: Some(build.sha1.into()),
                size: Some(build.size),
            };
            let data = crate::bundled::lookup(&descriptor).unwrap();
            parse(&data, build).unwrap();
        }
    }

    #[test]
    fn supported_versions_and_aliases() {
        assert_eq!(select(&json!({"id":"1.6.4"})).unwrap().1.major, 8);
        for &(name, build) in BUILDS {
            let (component, version) = select(&json!({"javaVersion":{
                "component":name, "majorVersion":build.major
            }}))
            .unwrap();
            assert_eq!(component, name);
            assert_eq!(version.sha256, build.sha256);
            assert_eq!(
                select(&json!({"javaVersion":{"component":name}}))
                    .unwrap()
                    .1
                    .major,
                build.major
            );
        }
        assert_eq!(
            select(&json!({"javaVersion":{"majorVersion":17}}))
                .unwrap()
                .0,
            "java-runtime-gamma"
        );
    }

    #[test]
    fn malformed_or_unsupported_version_never_silently_downgrades() {
        assert!(select(&Value::Null).is_err());
        for v in [
            json!(null),
            json!({}),
            json!({"component":"../bin"}),
            json!({"majorVersion":11}),
            json!({"majorVersion":"8"}),
            json!({"component":"java-runtime-delta","majorVersion":17}),
        ] {
            assert!(select(&json!({"javaVersion":v})).is_err());
        }
    }

    fn file(sha1: &str, size: u64) -> Raw {
        Raw {
            url: format!("https://piston-data.mojang.com/v1/objects/{sha1}/splash@2x.gif"),
            sha1: sha1.to_string(),
            size,
        }
    }

    #[test]
    fn accepts_the_legacy_empty_file_and_only_matching_object_urls() {
        let empty = "da39a3ee5e6b4b0d3255bfef95601890afd80709";
        assert!(file(empty, 0).valid());
        assert!(!file(empty, 1).valid());
        assert!(!file(J17.sha1, 0).valid());
        let mut raw = file(J17.sha1, 1);
        assert!(raw.valid());
        raw.sha1 = J21.sha1.into();
        assert!(!raw.valid());
        raw.sha1 = J17.sha1.into();
        raw.url.push_str("/other");
        assert!(!raw.valid());
        assert!(!file(J17.sha1, 129 * 1024 * 1024).valid());
    }

    fn sample() -> Manifest {
        let mut files = BTreeMap::new();
        for directory in ["bin", "bin/server", "lib"] {
            files.insert(directory.into(), Entry::Directory);
        }
        for name in [
            "bin/java.exe",
            "bin/javaw.exe",
            "bin/server/jvm.dll",
            "lib/modules",
            "release",
        ] {
            files.insert(
                name.into(),
                Entry::File {
                    downloads: Downloads {
                        raw: file(J17.sha1, 1),
                    },
                },
            );
        }
        Manifest { files }
    }

    #[test]
    fn reject_modified_incomplete_or_unsafe_manifests() {
        assert!(parse(&vec![0; J17.size as usize], J17).is_err());
        assert!(serde_json::from_value::<Manifest>(
            json!({"files":{"alias":{"type":"link","target":"../etc"}}})
        )
        .is_err());
        let mut m = sample();
        assert!(validate(&m, 17).is_ok());
        assert!(validate(&m, 8).is_err());
        for name in [
            "Bin",
            "../bin",
            "C:evil",
            r"bin\x",
            "bin/nul.sys",
            "unknown/subdir",
        ] {
            m.files.insert(name.into(), Entry::Directory);
            assert!(validate(&m, 17).is_err(), "{name}");
            m.files.remove(name);
        }
        m.files.remove("bin/java.exe");
        assert!(validate(&m, 17).is_err());
    }

    #[test]
    fn windows_x64_header_and_release_must_match() {
        let mut p = [0u8; 100];
        p[..2].copy_from_slice(b"MZ");
        p[60] = 64;
        p[64..70].copy_from_slice(b"PE\0\0\x64\x86");
        p[88..90].copy_from_slice(&[0x0b, 0x02]);
        assert!(win64_exe(&p));
        assert!(!win64_exe(&p[..75]));
        p[68] = 0x4c;
        assert!(!win64_exe(&p));
        p[60..64].fill(255);
        assert!(!win64_exe(&p));
        assert!(release_matches(b"JAVA_VERSION=\"1.8.0_51\"\r\n", 8));
        assert!(release_matches(b"JAVA_VERSION=\"25.0.5\"\n", 25));
        assert!(!release_matches(b"JAVA_VERSION=\"21.0.13\"", 17));
        assert!(!release_matches(b"JAVA_VERSION=\"170.2\"", 17));
    }

    #[test]
    fn cache_does_not_load_unexpected_files_or_follow_links() {
        let temp = tempfile::tempdir().unwrap();
        let ctx = Ctx::new(temp.path().into()).unwrap();
        let path = Path::new("runtime");
        let m = sample();
        ctx.write(&path.join("retry.part"), b"x").unwrap();
        assert!(check_directory(&ctx, path, "", &m).is_ok());
        ctx.write(&path.join("x.dll"), b"x").unwrap();
        assert!(check_directory(&ctx, path, "", &m).is_err());
        #[cfg(unix)]
        {
            let dir = temp.path().join(path);
            fs::remove_file(dir.join("x.dll")).unwrap();
            std::os::unix::fs::symlink(temp.path(), dir.join("bin")).unwrap();
            assert!(check_directory(&ctx, path, "", &m).is_err());
        }
    }
}
