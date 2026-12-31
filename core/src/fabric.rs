//! Native Fabric profiles. No installer process or Java code runs here.
use crate::{minecraft, safe_part, safe_rel, Ctx, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{collections::HashSet, fs::File, io::Read, path::Path};

const FABRIC_MAVEN: &str = "https://maven.fabricmc.net/";

struct Project {
    api: &'static str,
    coordinate: &'static str,
    title: &'static str,
    client: &'static str,
    repository: &'static str,
}

pub(crate) fn token(s: &str) -> bool {
    s.len() <= 96
        && s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        && !s.contains("..")
        && safe_part(s)
        && s.bytes()
            .all(|c| c.is_ascii_alphanumeric() || b".+_-".contains(&c))
}

fn project(game: &str, loader: &str) -> Result<Project> {
    if !token(game) {
        return Err("Некорректная версия Minecraft.".into());
    }
    match loader {
        "fabric" => Ok(Project {
            api: "https://meta.fabricmc.net/v2/versions",
            coordinate: "net.fabricmc:fabric-loader",
            title: "Fabric",
            client: "net.fabricmc.loader.impl.launch.knot.KnotClient",
            repository: FABRIC_MAVEN,
        }),
        _ => Err("Неизвестный загрузчик.".into()),
    }
}

impl Project {
    // Older releases used this Fabric Knot entry point.
    fn client_allowed(&self, class: &str) -> bool {
        class == self.client || class == "net.fabricmc.loader.launch.knot.KnotClient"
    }

    fn supported(&self, meta: &Value) -> bool {
        // Skip LaunchWrapper and legacy profiles that still require plain HTTP.
        let main = &meta["mainClass"];
        let class = main.as_str().or_else(|| main["client"].as_str());
        if class.is_some_and(|s| !self.client_allowed(s)) {
            return false;
        }
        ["common", "client"].iter().all(|side| {
            meta["libraries"][*side]
                .as_array()
                .into_iter()
                .flatten()
                .all(|entry| entry["url"] == FABRIC_MAVEN || entry["url"] == self.repository)
        })
    }
}

fn release(version: &str) -> Option<Vec<u32>> {
    if !version.contains('.') || !version.bytes().all(|c| c == b'.' || c.is_ascii_digit()) {
        return None;
    }
    version.split('.').map(|s| s.parse().ok()).collect()
}

struct Catalog {
    versions: Vec<String>,
    recommended: Option<String>,
}

// Numeric releases are preferred. A pre-release can only be installed explicitly.
fn candidates(source: &Project, data: &Value) -> Result<Catalog> {
    let rows = data.as_array().ok_or("Некорректный каталог загрузчиков.")?;
    let mut builds = Vec::new();
    for row in rows {
        let item = &row["loader"];
        let Some(v) = item["version"].as_str().filter(|v| token(v)) else {
            continue;
        };
        if item["maven"] != format!("{}:{v}", source.coordinate)
            || !source.supported(&row["launcherMeta"])
        {
            continue;
        }
        let stable = match item.get("stable") {
            Some(Value::Bool(true)) | None => release(v),
            _ => None,
        };
        builds.push((stable, v.to_owned()));
    }
    builds.sort_unstable_by(|a, b| b.cmp(a));
    let mut seen = HashSet::new();
    let recommended = builds
        .first()
        .filter(|(n, _)| n.is_some())
        .map(|(_, v)| v.clone());
    let versions = builds
        .into_iter()
        .map(|(_, v)| v)
        .filter(|v| seen.insert(v.clone()))
        .collect();
    Ok(Catalog {
        versions,
        recommended,
    })
}

fn catalog(ctx: &Ctx, source: &Project, game: &str) -> Result<Catalog> {
    ctx.check()?;
    let games = ctx.json(&format!("{}/game", source.api))?;
    if !games
        .as_array()
        .ok_or("Некорректный каталог Minecraft.")?
        .iter()
        .any(|g| g["version"] == game)
    {
        return Err(format!(
            "{} пока не поддерживает Minecraft {game}.",
            source.title
        ));
    }
    let rows = ctx.json(&format!("{}/loader/{game}", source.api))?;
    candidates(source, &rows)
}

pub fn versions(ctx: &Ctx, game: &str, loader: &str) -> Result<Vec<String>> {
    let source = project(game, loader)?;
    Ok(catalog(ctx, &source, game)?.versions)
}

pub fn recommended(ctx: &Ctx, game: &str, loader: &str) -> Result<String> {
    ctx.check()?;
    let source = project(game, loader)?;
    catalog(ctx, &source, game)?.recommended.ok_or_else(|| {
        format!(
            "Нет стабильной версии {} для Minecraft {game}.",
            source.title
        )
    })
}

// Only preserve the fields actually needed for a client profile. In particular
// arbitrary downloads/artifact.path, Java agents and classpath overrides do not
// propagate from a remote or previously cached profile.
#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Profile {
    id: String,
    inherits_from: String,
    main_class: String,
    arguments: Arguments,
    libraries: Vec<Library>,
    #[serde(rename = "type", skip_serializing_if = "Option::is_none")]
    kind: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    release_time: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    time: Option<String>,
}

#[derive(Serialize, Deserialize)]
struct Arguments {
    game: Vec<String>,
    #[serde(default)]
    jvm: Vec<String>,
}

#[derive(Serialize, Deserialize)]
struct Library {
    name: String,
    url: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    size: Option<u64>,
    sha1: Option<String>,
}

fn checksum(hash: &str) -> bool {
    hash.len() == 40 && hash.bytes().all(|c| c.is_ascii_hexdigit())
}

impl Library {
    fn jar(&self, game: &str, source: &Project) -> Result<String> {
        let error = "Некорректная библиотека загрузчика.";
        let fields: Vec<_> = self.name.splitn(3, ':').collect();
        let [group, artifact, version] = fields[..] else {
            return Err(error.into());
        };
        let base = source.repository;
        if self.url != base
            || !group.split('.').all(token)
            || !token(artifact)
            || !token(version)
            || (matches!(artifact, "hashed" | "intermediary") && version != game)
            || self.sha1.as_deref().is_some_and(|s| !checksum(s))
            || self.size == Some(0)
        {
            return Err(error.into());
        }
        let path = minecraft::maven(&self.name, None)?;
        Ok(format!("{base}{path}"))
    }
}

fn profile(data: Value, source: &Project, game: &str, pin: &str, id: &str) -> Result<Profile> {
    let mut p: Profile =
        serde_json::from_value(data).map_err(|_| "Повреждён профиль загрузчика.")?;
    if p.id != id
        || p.inherits_from != game
        || !source.client_allowed(&p.main_class)
        || p.libraries.len() > 128
    {
        return Err("Профиль не соответствует выбранной версии загрузчика и Minecraft.".into());
    }
    if !p.arguments.game.is_empty()
        || p.arguments.jvm.iter().any(|arg| {
            !matches!(
                arg.as_str(),
                "-XX:+UnlockDiagnosticVMOptions"
                    | "-XX:-UseBASE64Intrinsics"
                    | "-DFabricMcEmu= net.minecraft.client.main.Main "
            )
        })
    {
        return Err("Неизвестные параметры запуска в профиле загрузчика.".into());
    }
    let expected = format!("{}:{pin}", source.coordinate);
    let mut seen = HashSet::new();
    let mut has_loader = false;
    for lib in &mut p.libraries {
        let jar = lib.jar(game, source)?;
        if !seen.insert(jar.to_ascii_lowercase()) {
            return Err("Повторяющаяся библиотека загрузчика.".into());
        }
        if lib.name.starts_with("net.fabricmc:fabric-loader:")
            || lib.name.starts_with("org.quiltmc:quilt-loader:")
        {
            if lib.name != expected {
                return Err("Профиль содержит другую версию загрузчика.".into());
            }
            has_loader = true;
        }
        if let Some(hash) = &mut lib.sha1 {
            hash.make_ascii_lowercase();
        }
    }
    if !has_loader {
        return Err("В профиле отсутствует библиотека загрузчика.".into());
    }
    Ok(p)
}

fn read_cache(ctx: &Ctx, path: &Path) -> Option<Value> {
    let full = ctx.resolve(path).ok()?;
    if !full.is_file() {
        return None;
    }
    let file = File::open(full).ok()?;
    let mut buf = Vec::new();
    file.take(512 * 1024 + 1).read_to_end(&mut buf).ok()?;
    if buf.len() > 512 * 1024 {
        return None;
    }
    serde_json::from_slice(&buf).ok()
}

fn complete_hashes(ctx: &Ctx, profile: &mut Profile, source: &Project) -> Result<()> {
    // When the profile omits a digest, require the official Maven checksum.
    // Persist it in the installed profile for offline checks and repair.
    let total = profile.libraries.len() as u64;
    for (i, lib) in profile.libraries.iter_mut().enumerate() {
        ctx.check()?;
        if lib.sha1.is_none() {
            let jar = lib.jar(&profile.inherits_from, source)?;
            let raw = ctx.bytes(&format!("{jar}.sha1"), 1024)?;
            let hash = std::str::from_utf8(&raw)
                .ok()
                .and_then(|s| s.split_ascii_whitespace().next())
                .filter(|h| checksum(h))
                .ok_or_else(|| format!("Некорректная контрольная сумма {}.", lib.name))?;
            lib.sha1 = Some(hash.to_ascii_lowercase());
        }
        ctx.progress("Контрольные суммы загрузчика", i as u64 + 1, total);
    }
    Ok(())
}

pub fn install(ctx: &Ctx, game: &str, loader: &str, version: Option<&str>) -> Result<String> {
    ctx.check()?;
    let source = project(game, loader)?;
    let auto_path = format!("metadata/{loader}-{game}-auto.json");
    let pin = match version {
        Some(pin) if token(pin) => pin.to_owned(),
        Some(_) => return Err("Некорректная версия загрузчика.".into()),
        None => {
            ctx.progress("Подбор версии загрузчика", 0, 1);
            let resolved = match recommended(ctx, game, loader) {
                Ok(pin) => pin,
                Err(error) => {
                    ctx.check()?;
                    read_cache(ctx, Path::new(&auto_path))
                        .and_then(|v| {
                            v.as_str()
                                .filter(|s| token(s) && release(s).is_some())
                                .map(str::to_owned)
                        })
                        .ok_or(error)?
                }
            };
            ctx.progress("Подбор версии загрузчика", 1, 1);
            resolved
        }
    };
    let id = format!("{loader}-loader-{pin}-{game}");
    let dest = format!("versions/{id}/{id}.json");
    if !safe_rel(&dest) {
        return Err("Недопустимое имя профиля загрузчика.".into());
    }
    let path = Path::new(&dest);
    let cached = read_cache(ctx, path);
    let local = cached
        .clone()
        .and_then(|data| profile(data, &source, game, &pin, &id).ok())
        .filter(|p| p.libraries.iter().all(|lib| lib.sha1.is_some()));
    let p = if let Some(p) = local {
        p
    } else {
        ctx.progress("Профиль загрузчика", 0, 1);
        let url = format!("{}/loader/{game}/{pin}/profile/json", source.api);
        let remote = ctx
            .json(&url)
            .map_err(|e| format!("{} {pin} для Minecraft {game}. {e}", source.title))?;
        let mut p = profile(remote, &source, game, &pin, &id)?;
        ctx.progress("Профиль загрузчика", 1, 1);
        complete_hashes(ctx, &mut p, &source)?;
        p
    };
    let meta = serde_json::to_value(p).map_err(|_| "Не удалось подготовить профиль.")?;
    minecraft::libraries(ctx, &meta, FABRIC_MAVEN)?;
    ctx.check()?;
    if cached.as_ref() != Some(&meta) {
        let bytes =
            serde_json::to_vec_pretty(&meta).map_err(|_| "Не удалось сохранить профиль.")?;
        ctx.write(path, &bytes)?;
    }
    if version.is_none() {
        let cached =
            serde_json::to_vec(&pin).map_err(|_| "Не удалось сохранить версию загрузчика.")?;
        ctx.write(Path::new(&auto_path), &cached)?;
    }
    Ok(id)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const GAME: &str = "1.20.1";
    const ID: &str = "fabric-loader-0.20.1-1.20.1";
    const PIN: &str = "0.20.1";

    #[test]
    fn auto_picks_newest_numeric_release_and_preserves_manual_previews() {
        let q = project(GAME, "fabric").unwrap();
        let data = json!([
            {"loader":{"version":"0.32.0-beta.1","maven":"net.fabricmc:fabric-loader:0.32.0-beta.1"}},
            {"loader":{"version":"0.30.9","maven":"net.fabricmc:fabric-loader:0.30.9"}},
            {"loader":{"version":"0.31.0","maven":"net.fabricmc:fabric-loader:0.31.0","stable":false}},
            {"loader":{"version":"0.30.10","maven":"net.fabricmc:fabric-loader:0.30.10"}},
            {"loader":{"version":"0.30.10","maven":"net.fabricmc:fabric-loader:0.30.10"}},
            {"loader":{"version":"1.0.0","maven":"other:loader:1.0.0"}},
            {"loader":{"version":"1.1.0","maven":"net.fabricmc:fabric-loader:1.1.0"},
             "launcherMeta":{"mainClass":{"client":"net.minecraft.launchwrapper.Launch"}}},
            {"loader":{"version":"1.2.0","maven":"net.fabricmc:fabric-loader:1.2.0"},
             "launcherMeta":{"libraries":{"common":[{"url":"http://maven.fabricmc.net/"}]}}}
        ]);
        let entries = candidates(&q, &data).unwrap();
        assert_eq!(entries.recommended.as_deref(), Some("0.30.10"));
        assert_eq!(entries.versions.len(), 4);
        assert!(entries.versions.contains(&"0.32.0-beta.1".into()));
        let no_stable = json!([data[0], data[2]]);
        assert!(candidates(&q, &no_stable).unwrap().recommended.is_none());
    }

    fn fabric_data() -> Value {
        json!({
            "id": ID, "inheritsFrom": GAME,
            "mainClass":"net.fabricmc.loader.impl.launch.knot.KnotClient",
            "arguments": {"game":[], "jvm":["-DFabricMcEmu= net.minecraft.client.main.Main "]},
            "libraries":[
                {"name":"net.fabricmc:sponge-mixin:0.17.5+mixin.0.8.7", "url":FABRIC_MAVEN},
                {"name":"net.fabricmc:fabric-loader:0.20.1", "url":FABRIC_MAVEN}
            ]
        })
    }

    #[test]
    fn profile_uses_project_maven_paths_and_discards_download_overrides() {
        let f = project(GAME, "fabric").unwrap();
        let mut data = fabric_data();
        data["libraries"][0]["downloads"] = json!({"artifact":{"path":"../other.jar"}});
        let p = profile(data, &f, GAME, PIN, ID).unwrap();
        assert_eq!(p.libraries[0].jar(GAME, &f).unwrap(),
            "https://maven.fabricmc.net/net/fabricmc/sponge-mixin/0.17.5+mixin.0.8.7/sponge-mixin-0.17.5+mixin.0.8.7.jar");
        assert!(serde_json::to_value(p).unwrap()["libraries"][0]
            .get("downloads")
            .is_none());
    }

    #[test]
    fn rejects_wrong_versions_commands_and_unsafe_paths() {
        let f = project(GAME, "fabric").unwrap();
        for (field, invalid) in [
            ("/id", "different"),
            ("/inheritsFrom", "1.21"),
            ("/mainClass", "example.Other"),
            ("/arguments/jvm/0", "-javaagent:other.jar"),
            ("/libraries/0/name", "net.fabricmc:../bad:0.1"),
            ("/libraries/0/name", "net.fabricmc:intermediary:1.21"),
            ("/libraries/0/url", "https://maven.fabricmc.net/other/"),
            ("/libraries/1/name", "net.fabricmc:fabric-loader:0.19.0"),
        ] {
            let mut data = fabric_data();
            *data.pointer_mut(field).unwrap() = invalid.into();
            assert!(profile(data, &f, GAME, PIN, ID).is_err(), "{field}");
        }
        let mut broken = fabric_data();
        broken["libraries"][0]["sha1"] = "invalid".into();
        assert!(profile(broken, &f, GAME, PIN, ID).is_err());
        for v in ["..", "CON", "a\\b", "1.20?x", "1.20%2F", "a:b"] {
            assert!(project(v, "fabric").is_err());
            assert!(!token(v));
        }
    }

    #[test]
    fn pinned_reinstall_verifies_existing_jars_without_network() {
        use sha1::{Digest, Sha1};
        let root = tempfile::tempdir().unwrap();
        let ctx = Ctx::new(root.path().to_owned()).unwrap();
        let mut data = fabric_data();
        for item in data["libraries"].as_array_mut().unwrap() {
            let name = item["name"].as_str().unwrap();
            let jar = minecraft::maven(name, None).unwrap();
            let bytes = name.as_bytes();
            ctx.write(&Path::new("libraries").join(jar), bytes).unwrap();
            item["sha1"] = hex::encode(Sha1::digest(bytes)).into();
        }
        let dest = format!("versions/{ID}/{ID}.json");
        ctx.write(Path::new(&dest), &serde_json::to_vec(&data).unwrap())
            .unwrap();
        assert_eq!(install(&ctx, GAME, "fabric", Some(PIN)).unwrap(), ID);
    }
}
