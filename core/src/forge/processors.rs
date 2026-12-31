use super::*;
use crate::{ensure_real, minecraft};
use std::collections::BTreeSet;
use std::fs;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

fn coordinate(s: &str) -> Result<String> {
    maven(
        s.strip_prefix('[')
            .and_then(|v| v.strip_suffix(']'))
            .ok_or("Некорректная ссылка на библиотеку.")?,
    )
}

pub(super) fn target(profile: &Value) -> Result<Option<String>> {
    profile["data"]
        .get("PATCHED")
        .map(|obj| coordinate(field(obj, "client")?))
        .transpose()
}

fn permitted_processor(name: &str) -> bool {
    let mut parts = name.split(':');
    matches!(
        (parts.next(), parts.next()),
        (
            Some("net.minecraftforge"),
            Some("installertools" | "jarsplitter" | "ForgeAutoRenamingTool" | "binarypatcher")
        ) | (
            Some("net.neoforged.installertools"),
            Some("installertools" | "jarsplitter" | "binarypatcher")
        ) | (Some("net.neoforged"), Some("AutoRenamingTool"))
            | (Some("net.minecraftforge.lex"), Some("vignette"))
            | (Some("net.md-5"), Some("SpecialSource"))
    )
}

fn main_class(jar: &Path) -> Result<String> {
    let mut zip = ZipArchive::new(File::open(jar).map_err(disk)?)
        .map_err(|_| "Повреждён архив обработчика.")?;
    let manifest = String::from_utf8(entry(&mut zip, "META-INF/MANIFEST.MF", MIB)?)
        .map_err(|_| "Некорректная кодировка манифеста.")?
        .replace("\r\n", "\n")
        .replace("\n ", "");
    let main = manifest
        .lines()
        .take_while(|s| !s.is_empty())
        .find_map(|s| s.strip_prefix("Main-Class: "))
        .filter(|s| {
            !s.is_empty()
                && s.bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"._$".contains(&c))
        })
        .ok_or("Не указан главный класс обработчика.")?;
    if zip
        .index_for_name(&format!("{}.class", main.replace('.', "/")))
        .is_none()
    {
        return Err("Не найден главный класс обработчика.".into());
    }
    Ok(main.to_string())
}

fn active(ctx: &Ctx, started: Instant) -> Result<()> {
    ctx.check()?;
    if started.elapsed() > Duration::from_secs(15 * 60) {
        return Err("Превышено время обработки клиента Java.".into());
    }
    Ok(())
}

fn execute(ctx: &Ctx, cmd: &mut Command, started: Instant, label: &str) -> Result<()> {
    active(ctx, started)?;
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    let mut child = cmd
        .spawn()
        .map_err(|_| format!("Не удалось запустить Java для {label}."))?;
    loop {
        let result = active(ctx, started).and_then(|()| child.try_wait().map_err(disk));
        match result {
            Ok(Some(s)) if s.success() => return Ok(()),
            Ok(Some(s)) => return Err(format!("Обработчик {label} завершился с ошибкой ({s}).")),
            Ok(None) => std::thread::sleep(Duration::from_millis(150)),
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(e);
            }
        }
    }
}

struct Processing<'a> {
    ctx: &'a Ctx,
    java: &'a Path,
    base: &'a Path,
    libs: &'a Libraries,
    profile: &'a Value,
    game: &'a str,
    started: Instant,
    files: BTreeMap<String, PathBuf>,
}

impl Processing<'_> {
    fn verified_library(&self, path: &str) -> Result<PathBuf> {
        let file = self
            .libs
            .get(path)
            .ok_or_else(|| format!("Библиотека {path} не описана установщиком."))?;
        let location = self.ctx.resolve(&file.path)?;
        if !location.is_file() || target(self.profile)?.as_deref() == Some(path) {
            return Err(format!("Не найдена библиотека {path}."));
        }
        Ok(location)
    }

    fn output(&self, token: &str) -> Result<&PathBuf> {
        self.files
            .get(token)
            .ok_or_else(|| format!("Неизвестный параметр установщика {token}."))
    }

    fn argument(&self, s: &str) -> Result<String> {
        let path = match s {
            "{SIDE}" => return Ok("client".into()),
            "{ROOT}/libraries/" => self.base.join("libraries"),
            "{MINECRAFT_JAR}" => self
                .ctx
                .resolve(Path::new(&format!("versions/{0}/{0}.jar", self.game)))?,
            "{BINPATCH}" => self.base.join("client.lzma"),
            _ if s.starts_with('[') => self.verified_library(&coordinate(s)?)?,
            _ if s.starts_with('{') => self.output(s)?.clone(),
            _ if safe_part(s)
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b)) =>
            {
                return Ok(s.to_owned())
            }
            _ => return Err("Недопустимый параметр обработчика.".into()),
        };
        path.into_os_string()
            .into_string()
            .map_err(|_| "Некорректный путь установки.".into())
    }

    fn prepare(&mut self, zip: &mut Installer) -> Result<()> {
        let data = &self.profile["data"];
        if field(&data["BINPATCH"], "client")? != "/data/client.lzma" {
            return Err("Неизвестный формат патча клиента.".into());
        }
        fs::write(
            self.base.join("client.lzma"),
            entry(zip, "data/client.lzma", 64 * MIB)?,
        )
        .map_err(disk)?;
        fs::create_dir(self.base.join("libraries")).map_err(disk)?;
        for (key, entry) in data.as_object().ok_or("Нет данных обработчика.")? {
            let Some(name) = entry["client"].as_str().filter(|s| s.starts_with('[')) else {
                continue;
            };
            let path = coordinate(name)?;
            if !matches!(
                key.as_str(),
                "PATCHED"
                    | "MOJMAPS"
                    | "MAPPINGS"
                    | "MERGED_MAPPINGS"
                    | "MC_SLIM"
                    | "MC_EXTRA"
                    | "MC_SRG"
                    | "MC_OFF"
                    | "MC_UNPACKED"
            ) || ![
                "net/minecraft/client/",
                "net/minecraftforge/forge/",
                "net/neoforged/neoforge/",
                "net/neoforged/minecraft-client-patched/",
                "net/neoforged/neoform/",
                "de/oceanlabs/mcp/mcp_config/",
            ]
            .iter()
            .any(|p| path.starts_with(p))
                || (key != "PATCHED" && self.libs.contains_key(&path))
            {
                return Err(format!("Неподдерживаемый результат обработчика {key}."));
            }
            // Keep the staging paths short enough for older Windows JVMs.
            let stage = self.base.join(format!(
                "{}-{}",
                key,
                path.rsplit('/').next().ok_or("Пустое имя файла.")?
            ));
            self.files.insert(format!("{{{key}}}"), stage);
        }
        Ok(())
    }

    fn mappings(&self) -> Result<PathBuf> {
        let metadata = minecraft::metadata(self.ctx, self.game)?;
        let download = &metadata["downloads"]["client_mappings"];
        let item = Artifact {
            path: format!("mappings/{}.txt", self.game).into(),
            url: field(download, "url")?.to_owned(),
            sha1: Some(hash(field(download, "sha1")?)?),
            size: Some(
                download["size"]
                    .as_u64()
                    .ok_or("Нет размера таблицы имён Minecraft.")?,
            ),
        };
        self.ctx.fetch(&item)?;
        self.ctx.resolve(&item.path)
    }

    fn command(&self) -> Command {
        let mut cmd = Command::new(self.java);
        cmd.current_dir(self.base)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .env_remove("CLASSPATH")
            .env_remove("_JAVA_OPTIONS")
            .env_remove("JAVA_TOOL_OPTIONS")
            .env_remove("JDK_JAVA_OPTIONS")
            .env("APPDATA", self.base)
            .env("HOME", self.base)
            .env("USERPROFILE", self.base)
            .arg("-Djava.awt.headless=true")
            .arg("-Xmx2G")
            .arg(format!("-Duser.home={}", self.base.display()))
            .arg(format!("-Djava.io.tmpdir={}", self.base.display()));
        cmd
    }

    // Modern Forge transforms Mojang's mapping text into a sorted TSRG file. The
    // original tool downloads it independently, even when our cache is complete.
    // Use a reviewed adapter with the processor's own srgutils, then require
    // the exact same output hash as the normal processor.
    fn local_tsrg(&self, processor: &Value) -> Result<bool> {
        let data = &self.profile["data"];
        let expected = hash(field(&data["MOJMAPS_SHA"], "client")?.trim_matches('\''))?;
        let rel = coordinate(field(&data["MOJMAPS"], "client")?)?;
        let cached = self.ctx.resolve(&Path::new("libraries").join(rel))?;
        let output = self.output("{MOJMAPS}")?;
        if cached.is_file() {
            if let Ok(bytes) = read_file(&cached, 160 * MIB) {
                if hex::encode(Sha1::digest(&bytes)) == expected {
                    fs::write(output, bytes).map_err(disk)?;
                    return Ok(true);
                }
            }
        }
        // Source-file mode uses the module, not the javac command. Several
        // JRE distributions ship jdk.compiler without a javac launcher.
        let release = self
            .java
            .canonicalize()
            .ok()
            .and_then(|java| java.parent()?.parent().map(|root| root.join("release")));
        if release
            .and_then(|path| read_file(&path, 64 * 1024).ok())
            .is_none_or(|bytes| {
                !String::from_utf8_lossy(&bytes)
                    .split([' ', '"', '\n'])
                    .any(|s| s == "jdk.compiler")
            })
        {
            return Ok(false);
        }
        let srg = processor["classpath"].as_array().and_then(|cp| {
            cp.iter()
                .filter_map(Value::as_str)
                .find(|s| s.starts_with("net.minecraftforge:srgutils:"))
        });
        let Some(srg) = srg else { return Ok(false) };
        let rel = maven(srg)?;
        let library = self.verified_library(&rel)?;
        verify(
            &read_file(&library, 32 * MIB)?,
            self.libs.get(&rel).ok_or("Нет описания srgutils.")?,
        )?;
        let cp = std::env::join_paths([library])
            .map_err(|_| "Путь к игре содержит разделитель classpath Java.")?;
        let input = self.mappings()?;
        let source = self.base.join("BhMappings.java");
        fs::write(&source, include_str!("BhMappings.java")).map_err(disk)?;
        let mut command = self.command();
        command
            .arg("-cp")
            .arg(cp)
            .arg(source)
            .arg(input)
            .arg(output);
        execute(self.ctx, &mut command, self.started, "Forge srgutils")?;
        ensure_real(output)?;
        if hex::encode(Sha1::digest(read_file(output, 160 * MIB)?)) != expected {
            return Err("Контрольная сумма таблицы имён Forge не совпала.".into());
        }
        Ok(true)
    }

    fn run(&self, p: &Value) -> Result<()> {
        active(self.ctx, self.started)?;
        let name = field(p, "jar")?;
        if !permitted_processor(name) {
            return Err("Этот обработчик загрузчика не поддерживается.".into());
        }
        let args = p["args"]
            .as_array()
            .ok_or("Не заданы аргументы обработчика.")?;
        let task = args
            .windows(2)
            .find(|a| a[0] == "--task")
            .and_then(|a| a[1].as_str());
        // Newer Forge asks its own tool to convert Mojang mappings to TSRG.
        // That output is hash-pinned by the profile. For unmodified mappings
        // use the same verified Mojang cache as vanilla.
        if task == Some("DOWNLOAD_MOJMAPS") {
            if !args.iter().any(|v| v == "--sanitize") {
                fs::copy(self.mappings()?, self.output("{MOJMAPS}")?).map_err(disk)?;
                return Ok(());
            }
            if p["outputs"]["{MOJMAPS}"] != "{MOJMAPS_SHA}" {
                return Err("Не указана контрольная сумма таблицы имён.".into());
            }
            if !args.iter().any(|v| v == "--format") && self.local_tsrg(p)? {
                return Ok(());
            }
        } else if !matches!(
            task,
            None | Some("MCP_DATA" | "MERGE_MAPPING" | "PROCESS_MINECRAFT_JAR" | "CREATE_PARENTS")
        ) {
            return Err("Неизвестная задача обработчика.".into());
        }
        let jar = self.verified_library(&maven(name)?)?;
        let main = main_class(&jar)?;
        let mut paths = vec![jar];
        for lib in p["classpath"]
            .as_array()
            .ok_or("Не задан classpath обработчика.")?
        {
            let path =
                self.verified_library(&maven(lib.as_str().ok_or("Неверное имя библиотеки.")?)?)?;
            if !paths.contains(&path) {
                paths.push(path);
            }
        }
        let cp = std::env::join_paths(paths)
            .map_err(|_| "Путь к игре содержит разделитель classpath Java.")?;
        let args = args
            .iter()
            .map(|arg| self.argument(arg.as_str().ok_or("Неверный аргумент.")?))
            .collect::<Result<Vec<_>>>()?;
        let mut cmd = self.command();
        cmd.arg("-cp").arg(cp).arg(main).args(args);
        execute(self.ctx, &mut cmd, self.started, name)?;
        if let Some(outputs) = p.get("outputs") {
            for (file, sha) in outputs
                .as_object()
                .ok_or("Неверное описание результата обработчика.")?
            {
                let key = sha
                    .as_str()
                    .and_then(|s| s.strip_prefix('{'))
                    .and_then(|s| s.strip_suffix('}'))
                    .ok_or("Некорректная ссылка на контрольную сумму.")?;
                let expected =
                    hash(field(&self.profile["data"][key], "client")?.trim_matches('\''))?;
                ensure_real(self.output(file)?)?;
                if hex::encode(Sha1::digest(read_file(self.output(file)?, 160 * MIB)?)) != expected
                {
                    return Err(format!("Контрольная сумма результата {file} не совпала."));
                }
            }
        }
        Ok(())
    }

    fn finish(&self, patched: &str) -> Result<()> {
        let client = self.output("{PATCHED}")?;
        ensure_real(client)?;
        let archive = ZipArchive::new(File::open(client).map_err(disk)?)
            .map_err(|_| "Не создан корректный клиент загрузчика.")?;
        if !archive
            .file_names()
            .any(|s| s.is_ok_and(|s| s.ends_with(".class")))
        {
            return Err("Клиент загрузчика не содержит классов Java.".into());
        }
        // Some Forge versions publish PATCHED_SHA without referencing it in
        // the binary patcher's outputs. Check it before making any files visible.
        if let Some(sha) = self.profile["data"].get("PATCHED_SHA") {
            let expected = hash(field(sha, "client")?.trim_matches('\''))?;
            if expected != hex::encode(Sha1::digest(read_file(client, 160 * MIB)?)) {
                return Err("Контрольная сумма клиента Forge не совпала.".into());
            }
        }
        if let Some(item) = self.libs.get(patched) {
            verify(&read_file(client, 160 * MIB)?, item)?;
        }
        // Only publish files explicitly named in the authenticated profile.
        // MC_UNPACKED is server-only and need not exist on the client.
        let mut published = BTreeSet::new();
        for (token, path) in &self.files {
            self.ctx.check()?;
            ensure_real(path)?;
            if token == "{MC_UNPACKED}" && !path.exists() {
                continue;
            }
            let key = token.trim_matches(['{', '}']);
            let rel = coordinate(field(&self.profile["data"][key], "client")?)?;
            if !published.insert(rel.to_ascii_lowercase()) {
                return Err("Конфликт выходных файлов загрузчика.".into());
            }
            let bytes = read_file(path, 160 * MIB)?;
            self.ctx.write(&Path::new("libraries").join(rel), &bytes)?;
        }
        Ok(())
    }
}

pub(super) fn process(
    ctx: &Ctx,
    game: &str,
    java: &Path,
    profile: &Value,
    libs: &Libraries,
    zip: &mut Installer,
    patched: &str,
) -> Result<()> {
    if !java.is_absolute() || !java.is_file() {
        return Err("Не найдена Java для установки загрузчика.".into());
    }
    let all = profile["processors"]
        .as_array()
        .filter(|s| s.len() <= 40)
        .ok_or("Некорректный список обработчиков.")?;
    let processors = all
        .iter()
        .filter(|p| {
            p.get("sides").is_none_or(|s| {
                s.as_array()
                    .is_some_and(|sides| sides.iter().any(|side| side == "client"))
            })
        })
        .collect::<Vec<_>>();
    if processors.is_empty() {
        return Err("В профиле не найдены обработчики клиента.".into());
    }
    let work = tempfile::Builder::new()
        .prefix("bh-")
        .tempdir_in(&ctx.root)
        .map_err(disk)?;
    let mut job = Processing {
        ctx,
        java,
        base: work.path(),
        libs,
        profile,
        game,
        started: Instant::now(),
        files: BTreeMap::new(),
    };
    job.prepare(zip)?;
    let count = processors.len() as u64;
    for (i, p) in processors.into_iter().enumerate() {
        ctx.progress("Обработка клиента Java", i as u64, count);
        job.run(p)?;
    }
    job.finish(patched)?;
    ctx.progress("Обработка клиента Java", count, count);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn restrict_processors_and_coordinates() {
        assert!(permitted_processor(
            "net.neoforged.installertools:installertools:2.1.2"
        ));
        assert!(!permitted_processor("other:installertools:1.0"));
        assert!(!permitted_processor(
            "net.minecraftforge.extra:binarypatcher:1.1.1"
        ));
        assert!(coordinate("[net.minecraftforge:x:../../../a]").is_err());
    }
    #[test]
    fn enforce_deadline() {
        let folder = tempfile::tempdir().unwrap();
        let ctx = Ctx::new(folder.path().into()).unwrap();
        assert!(active(&ctx, Instant::now() - Duration::from_secs(901)).is_err());
    }
    #[test]
    fn cancelled_job_does_not_spawn_java() {
        let folder = tempfile::tempdir().unwrap();
        let stop = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(true));
        let ctx = Ctx::with_progress(folder.path().into(), stop, |_, _, _| {}).unwrap();
        let mut cmd = Command::new(folder.path().join("unavailable.exe"));
        assert_eq!(
            execute(&ctx, &mut cmd, Instant::now(), "test").unwrap_err(),
            ctx.check().unwrap_err()
        );
    }
}
