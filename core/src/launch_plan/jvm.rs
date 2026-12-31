use super::*;

// A module-path must reference jars already declared in the selected libraries.
// Resolve the manifest's slash-separated Maven paths using native path components.
fn modules(ctx: &Ctx, template: &str, files: &[PathBuf]) -> Result<String> {
    let mut paths = Vec::new();
    for token in template.split("${classpath_separator}") {
        let rel = token
            .strip_prefix("${library_directory}/")
            .filter(|s| safe_rel(s) && s.ends_with(".jar"))
            .ok_or("Недопустимый путь модуля Java.")?;
        let path = ctx.resolve(&Path::new("libraries").join(rel))?;
        if !files.contains(&path) {
            return Err(format!(
                "Модуль {rel} отсутствует в списке библиотек загрузчика."
            ));
        }
        paths.push(path_str(&path)?.to_string());
    }
    Ok(paths.join(";"))
}

fn simple_flag(flag: &str) -> bool {
    const FLAGS: &[&str] = &[
        "-XX:+UnlockDiagnosticVMOptions",
        "-XX:-UseBASE64Intrinsics",
        "-XX:+IgnoreUnrecognizedVMOptions",
        "-XX:HeapDumpPath=MojangTricksIntelDriversForPerformance_javaw.exe_minecraft.exe.heapdump",
        "-XX:StackShadowPages=32",
        "-XX:+UseCompactObjectHeaders",
        "--sun-misc-unsafe-memory-access=allow",
        "--enable-native-access=ALL-UNNAMED",
        "-Dos.name=Windows 10",
        "-Dos.version=10.0",
        "-Djava.net.preferIPv6Addresses=system",
        "-DlibraryDirectory=${library_directory}",
        "-Dio.netty.native.workdir=${natives_directory}",
        "-Djna.tmpdir=${natives_directory}",
        "-Dorg.lwjgl.system.SharedLibraryExtractPath=${natives_directory}",
        "-Dminecraft.launcher.brand=${launcher_name}",
        "-Dminecraft.launcher.version=${launcher_version}",
        "-DFabricMcEmu= net.minecraft.client.main.Main ",
    ];
    const FILE_LISTS: &[&str] = &[
        "-DignoreList=",
        "-DmergeModules=",
        "-Dfml.pluginLayerLibraries=",
        "-Dfml.gameLayerLibraries=",
    ];
    FLAGS.contains(&flag)
        || FILE_LISTS.iter().any(|prefix| {
            flag.strip_prefix(prefix).is_some_and(|v| {
                v.replace("${version_name}", "")
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"._-+,;".contains(&c))
            })
        })
}

fn native_path_flag(flag: &str) -> &str {
    match flag {
        "-Djna.tmpdir=${natives_directory}/jna" => "-Djna.tmpdir=${natives_directory}",
        "-Dorg.lwjgl.system.SharedLibraryExtractPath=${natives_directory}/lwjgl" => {
            "-Dorg.lwjgl.system.SharedLibraryExtractPath=${natives_directory}"
        }
        "-Dio.netty.native.workdir=${natives_directory}/netty" => {
            "-Dio.netty.native.workdir=${natives_directory}"
        }
        other => other,
    }
}

pub(super) fn options(
    ctx: &Ctx,
    input: &LaunchInput<'_>,
    substitutions: &[(&str, &str)],
    files: &[PathBuf],
) -> Result<Vec<String>> {
    let mut out = vec![
        format!("-Xmx{}M", input.memory_mb),
        "-Dlog4j2.formatMsgNoLookups=true".into(),
    ];
    // Dev 02 extracts all x64 DLLs directly to the natives root, also when the
    // latest Mojang manifests request separate /java, /jna or /lwjgl directories.
    out.push(expand(
        "-Djava.library.path=${natives_directory}",
        substitutions,
    )?);
    let java = input.base["javaVersion"]["majorVersion"]
        .as_u64()
        .unwrap_or(8);
    let game = part(input.base, "id")?;
    for profile in std::iter::once(input.base).chain(input.child) {
        let flags = arguments(profile, "jvm")?;
        let mut flags = flags.into_iter();
        while let Some(flag) = flags.next() {
            match flag {
                "-cp" | "-classpath" | "--class-path" => {
                    if flags.next() != Some("${classpath}") {
                        return Err("Профиль подменяет список библиотек Java.".into());
                    }
                    // We always provide exactly one -cp, including for legacy versions.
                }
                "-Djava.library.path=${natives_directory}"
                | "-Djava.library.path=${natives_directory}/java" => {}
                "-p" | "--module-path" => {
                    let value = flags.next().ok_or("Не указан список модулей Java.")?;
                    out.push("-p".into());
                    out.push(modules(ctx, value, files)?);
                }
                _ if matches!(
                    flag.split('=').next(),
                    Some("--add-exports" | "--add-opens" | "--add-modules")
                ) =>
                {
                    let (key, value) = match flag.split_once('=') {
                        Some(pair) => pair,
                        None => (flag, flags.next().ok_or("Нет параметра модуля Java.")?),
                    };
                    if value.is_empty()
                        || value.starts_with('-')
                        || !value
                            .bytes()
                            .all(|c| c.is_ascii_alphanumeric() || b"./=_-,".contains(&c))
                    {
                        return Err("Неизвестный параметр модуля Java.".into());
                    }
                    // Older Forge profiles also include flags for running on newer JREs.
                    if java >= 9 {
                        out.extend([key.to_string(), value.to_string()]);
                    }
                }
                _ => {
                    let normalized = native_path_flag(flag);
                    if !simple_flag(normalized) {
                        return Err("Неподдерживаемый параметр JVM в профиле игры.".into());
                    }
                    let mut arg = expand(normalized, substitutions)?;
                    // BootstrapLauncher filters by filename prefix. We share the
                    // vanilla JAR across inherited profiles, so its real name differs.
                    if flag.starts_with("-DignoreList=") && input.child.is_some() {
                        arg.push_str(&format!(",{game}.jar"));
                    }
                    if !out.contains(&arg) {
                        out.push(arg);
                    }
                }
            }
        }
    }
    out.push("-cp".into());
    out.push(expand("${classpath}", substitutions)?);
    Ok(out)
}
