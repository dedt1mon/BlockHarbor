//! Build Windows x64 JVM arguments from the verified vanilla manifest and
//! (optionally) its verified loader profile. No command shell or user JVM flags.
use crate::{ensure_real, minecraft, safe_part, safe_rel, Ctx, Result};
use serde_json::Value;
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use zeroize::Zeroize;

mod jvm;

pub struct LaunchInput<'a> {
    pub base: &'a Value,
    pub child: Option<&'a Value>,
    pub game_dir: &'a Path,
    pub nickname: &'a str,
    pub uuid: &'a str,
    pub memory_mb: u32,
}

pub struct Plan {
    /// Pass each string intact to Command::args, without quoting it again.
    pub args: Vec<String>,
    /// Absolute class path, module path and logging inputs, without duplicates.
    pub files: Vec<PathBuf>,
}

impl Drop for Plan {
    fn drop(&mut self) {
        self.args.zeroize();
    }
}

fn field<'a>(obj: &'a Value, name: &str) -> Result<&'a str> {
    obj[name]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("В описании запуска нет поля {name}."))
}

fn part<'a>(obj: &'a Value, name: &str) -> Result<&'a str> {
    let s = field(obj, name)?;
    if !safe_part(s) || s.contains(';') {
        return Err(format!(
            "Недопустимый идентификатор {name} в описании запуска."
        ));
    }
    Ok(s)
}

fn path_str(path: &Path) -> Result<&str> {
    path.to_str()
        .filter(|s| !s.contains([';', '\n', '\r', '\0']))
        .ok_or_else(|| "Для запуска нужен путь без точки с запятой и управляющих символов.".into())
}

fn file(ctx: &Ctx, rel: &Path) -> Result<PathBuf> {
    let path = ctx.resolve(rel)?;
    if !path.is_file() {
        return Err(format!(
            "Нет файла {}. Выполни проверку сборки.",
            rel.display()
        ));
    }
    path_str(&path)?;
    Ok(path)
}

// Windows 10 and 11 both report NT 10.0. No quick-play, demo or custom
// resolution features are requested in this build. Last matching rule wins.
fn allowed(item: &Value) -> Result<bool> {
    let Some(rules) = item.get("rules") else {
        return Ok(true);
    };
    let mut result = false;
    for rule in rules.as_array().ok_or("Неверные правила запуска.")? {
        let os = &rule["os"];
        if os.get("name").is_some_and(|s| s != "windows")
            || os
                .get("arch")
                .is_some_and(|s| !matches!(s.as_str(), Some("x86_64" | "amd64" | "x64")))
            || os
                .get("version")
                .is_some_and(|s| !matches!(s.as_str(), Some("^10\\." | "10.0" | "^10\\.0$")))
        {
            continue;
        }
        if let Some(features) = rule.get("features") {
            if features
                .as_object()
                .ok_or("Некорректные условия запуска.")?
                .values()
                .any(|v| v != false)
            {
                continue;
            }
        }
        result = match field(rule, "action")? {
            "allow" => true,
            "disallow" => false,
            _ => return Err("Неизвестное правило запуска Minecraft.".into()),
        }
    }
    Ok(result)
}

/// Resolve the child first. A replacement applies only to the same group,
/// artifact and classifier. The vanilla client always comes last.
fn class_files(ctx: &Ctx, input: &LaunchInput<'_>, game: &str) -> Result<Vec<PathBuf>> {
    let mut seen = HashSet::new();
    let mut paths = Vec::new();
    for manifest in input.child.into_iter().chain([input.base]) {
        let libs = manifest["libraries"]
            .as_array()
            .ok_or("Нет списка библиотек клиента.")?;
        for lib in libs {
            ctx.check()?;
            if !allowed(lib)? {
                continue;
            }
            // Older native-only classifiers have no classpath artifact.
            if lib["natives"].is_object() && !lib["downloads"]["artifact"].is_object() {
                continue;
            }
            let name = field(lib, "name")?;
            let relative = minecraft::maven(name, None)?;
            let mut fields = name.split('@').next().unwrap_or("").split(':');
            let (group, artifact, _, classifier) =
                (fields.next(), fields.next(), fields.next(), fields.next());
            if classifier.is_some_and(|v| {
                v.starts_with("natives-")
                    && !matches!(
                        v,
                        "natives-windows"
                            | "natives-windows-64"
                            | "natives-windows-x86_64"
                            | "natives-windows-x64"
                    )
            }) {
                continue;
            }
            if !seen.insert((group, artifact, classifier)) {
                continue;
            }
            if !relative.ends_with(".jar")
                || lib["downloads"]["artifact"]
                    .get("path")
                    .is_some_and(|p| p != &relative)
            {
                return Err(format!("Неверный путь библиотеки {name}."));
            }
            paths.push(file(ctx, &Path::new("libraries").join(relative))?);
        }
    }
    paths.push(file(
        ctx,
        Path::new(&format!("versions/{game}/{game}.jar")),
    )?);
    Ok(paths)
}

/// Select strings and string arrays after rule evaluation. Values like
/// "-Dos.name=Windows 10" must remain a single argument.
fn arguments<'a>(manifest: &'a Value, kind: &str) -> Result<Vec<&'a str>> {
    let Some(values) = manifest["arguments"].get(kind) else {
        return Ok(vec![]);
    };
    let mut result = Vec::new();
    for item in values.as_array().ok_or("Некорректный список параметров.")?
    {
        if !allowed(item)? {
            continue;
        }
        let value = if item.is_object() {
            &item["value"]
        } else {
            item
        };
        let strings = value
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_else(|| std::slice::from_ref(value));
        for v in strings {
            let s = v.as_str().ok_or("Ожидалась строка в описании запуска.")?;
            if s.contains(['\n', '\r', '\0']) || s.starts_with('@') {
                return Err("Недопустимый параметр запуска Minecraft.".into());
            }
            result.push(s);
        }
    }
    Ok(result)
}

// Legacy profiles have one string. Tokenize the template before substituting
// paths or nicknames. Do not interpret shell operators or environment variables.
fn legacy(template: &str) -> Result<Vec<String>> {
    let mut words = Vec::new();
    let mut word = String::new();
    let mut quote = None;
    let mut started = false;
    for c in template.chars() {
        if c == '\0' {
            return Err("Недопустимый аргумент игры.".into());
        }
        if quote == Some(c) {
            quote = None;
        } else if quote.is_none() && matches!(c, '"' | '\'') {
            quote = Some(c);
            started = true;
        } else if quote.is_none() && c.is_whitespace() {
            if started {
                words.push(std::mem::take(&mut word));
                started = false;
            }
        } else {
            word.push(c);
            started = true;
        }
    }
    if quote.is_some() {
        return Err("Незакрытые кавычки в аргументах игры.".into());
    }
    if started {
        words.push(word);
    }
    Ok(words)
}

fn game_args(input: &LaunchInput<'_>) -> Result<Vec<String>> {
    let mut args = Vec::new();
    for profile in std::iter::once(input.base).chain(input.child) {
        if profile.get("minecraftArguments").is_some() {
            // Legacy Forge supplies a complete replacement with its tweaker.
            args = legacy(field(profile, "minecraftArguments")?)?;
        } else {
            args.extend(arguments(profile, "game")?.into_iter().map(str::to_owned));
        }
    }
    if args.is_empty() {
        return Err("В профиле нет аргументов игры.".into());
    }
    Ok(args)
}

// Only substitute tokens that were present in the original template.
fn expand(mut s: &str, values: &[(&str, &str)]) -> Result<String> {
    let mut result = String::new();
    while let Some((before, rest)) = s.split_once("${") {
        result.push_str(before);
        let (key, after) = rest
            .split_once('}')
            .ok_or("Незакрытая подстановка запуска.")?;
        let (_, v) = values
            .iter()
            .find(|(k, _)| *k == key)
            .ok_or_else(|| format!("Неизвестный параметр запуска {key}."))?;
        result.push_str(v);
        s = after;
    }
    result.push_str(s);
    Ok(result)
}

pub fn build(ctx: &Ctx, input: LaunchInput<'_>) -> Result<Plan> {
    ctx.check()?;
    if !(3..=16).contains(&input.nickname.len())
        || !input
            .nickname
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || c == b'_')
        || input.uuid.len() != 32
        || !input.uuid.bytes().all(|c| c.is_ascii_hexdigit())
    {
        return Err("Проверь ник и идентификатор игрока.".into());
    }
    if !(1024..=crate::manager::maximum_memory_mb()).contains(&input.memory_mb) {
        return Err("Проверь объём оперативной памяти для игры.".into());
    }
    if !input.game_dir.is_absolute() {
        return Err("Нужен абсолютный путь к папке сборки.".into());
    }
    ensure_real(input.game_dir)?;
    let base = input.base;
    let game = part(base, "id")?;
    let profile = input.child.unwrap_or(base);
    let version = part(profile, "id")?;
    if base.get("inheritsFrom").is_some()
        || input.child.is_some_and(|p| {
            p["inheritsFrom"] != game || version == game || p.get("jar").is_some_and(|v| v != game)
        })
    {
        return Err("Загрузчик и версия Minecraft несовместимы.".into());
    }
    let class = field(profile, "mainClass")?;
    if !matches!(
        class,
        "net.minecraft.client.main.Main"
            | "net.minecraft.launchwrapper.Launch"
            | "net.fabricmc.loader.impl.launch.knot.KnotClient"
            | "net.fabricmc.loader.launch.knot.KnotClient"
            | "cpw.mods.modlauncher.Launcher"
            | "cpw.mods.bootstraplauncher.BootstrapLauncher"
            | "net.minecraftforge.bootstrap.ForgeBootstrap"
            | "net.minecraftforge.bootstrap.BootstrapLauncher"
            | "net.neoforged.fml.startup.Client"
    ) {
        return Err("Неизвестный главный класс клиента Minecraft.".into());
    }
    let index = part(&base["assetIndex"], "id")?;
    let assets = ctx.resolve(Path::new("assets"))?;
    let old_assets = match index {
        "legacy" => ctx.resolve(Path::new("assets/virtual/legacy"))?,
        "pre-1.6" => input.game_dir.join("resources"),
        _ => assets.clone(),
    };
    let natives = ctx.resolve(Path::new(&format!("versions/{game}/natives")))?;
    let libs = ctx.resolve(Path::new("libraries"))?;
    let mut files = class_files(ctx, &input, game)?;
    let classpath = files
        .iter()
        .map(|p| path_str(p))
        .collect::<Result<Vec<_>>>()?
        .join(";");
    let substitutions = [
        ("version_name", version),
        ("version_type", base["type"].as_str().unwrap_or("release")),
        ("game_directory", path_str(input.game_dir)?),
        ("assets_root", path_str(&assets)?),
        ("assets_index_name", index),
        ("game_assets", path_str(&old_assets)?),
        ("auth_player_name", input.nickname),
        ("auth_uuid", input.uuid),
        ("auth_session", "0"),
        ("auth_access_token", "0"),
        ("user_type", "legacy"),
        ("auth_xuid", "0"),
        ("clientid", "00000000-0000-0000-0000-000000000000"),
        ("user_properties", "{}"),
        ("profile_properties", "{}"),
        ("classpath", &classpath),
        ("classpath_separator", ";"),
        ("library_directory", path_str(&libs)?),
        ("natives_directory", path_str(&natives)?),
        ("launcher_name", "BlockHarbor"),
        ("launcher_version", env!("CARGO_PKG_VERSION")),
    ];
    let mut args = jvm::options(ctx, &input, &substitutions, &files)?;
    if let Some(log) = base["logging"].get("client") {
        let name = part(&log["file"], "id")?;
        if log["argument"] != "-Dlog4j.configurationFile=${path}" || !name.ends_with(".xml") {
            return Err("Неизвестная настройка журнала Minecraft.".into());
        }
        let xml = file(ctx, &Path::new("assets/log_configs").join(name))?;
        args.push(format!("-Dlog4j.configurationFile={}", path_str(&xml)?));
        files.push(xml);
    }
    args.push(class.into());
    for arg in game_args(&input)? {
        if arg.starts_with('@') {
            return Err("Ссылка на файл в аргументах игры.".into());
        }
        args.push(expand(&arg, &substitutions)?);
    }
    Ok(Plan { args, files })
}

#[cfg(test)]
mod tests;
