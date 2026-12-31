use super::*;
use serde_json::json;

fn fixture() -> (tempfile::TempDir, Ctx, Value) {
    let dir = tempfile::tempdir().unwrap();
    let ctx = Ctx::new(dir.path().join("Новая сборка")).unwrap();
    for path in [
        "versions/1.20.1/1.20.1.jar",
        "assets/log_configs/client-1.12.xml",
        "libraries/org/abc/1/abc-1.jar",
    ] {
        ctx.write(Path::new(path), b"test").unwrap();
    }
    let base = json!({
        "id":"1.20.1","type":"release","mainClass":"net.minecraft.client.main.Main",
        "assetIndex":{"id":"5"},"javaVersion":{"majorVersion":17},
        "logging":{"client":{"argument":"-Dlog4j.configurationFile=${path}","file":{"id":"client-1.12.xml"}}},
        "libraries":[{"name":"org:abc:1"}],
        "arguments":{
            "jvm":["-cp","${classpath}","-Dminecraft.launcher.brand=${launcher_name}",
                {"rules":[{"action":"allow","os":{"name":"windows","version":"^10\\."}}],"value":["-Dos.name=Windows 10","-Dos.version=10.0"]},
                {"rules":[{"action":"allow","os":{"arch":"x86"}}],"value":"-Xss1M"}],
            "game":["--username","${auth_player_name}","--uuid","${auth_uuid}","--gameDir","${game_directory}","--version","${version_name}","--assetIndex","${assets_index_name}",
                {"rules":[{"action":"allow","features":{"has_custom_resolution":true}}],"value":["--width","${resolution_width}"]}]
        }
    });
    (dir, ctx, base)
}

fn input<'a>(ctx: &'a Ctx, base: &'a Value, child: Option<&'a Value>) -> LaunchInput<'a> {
    LaunchInput {
        base,
        child,
        game_dir: &ctx.root,
        nickname: "DedTimon",
        uuid: "11111111111111111111111111111111",
        memory_mb: 3072,
    }
}

fn value<'a>(args: &'a [String], key: &str) -> &'a str {
    &args[args.iter().position(|v| v == key).unwrap() + 1]
}

#[test]
fn vanilla_preserves_spaces_and_filters_features() {
    let (_dir, ctx, base) = fixture();
    let p = build(&ctx, input(&ctx, &base, None)).unwrap();
    assert_eq!(p.files.len(), 3);
    assert!(p.files.iter().all(|f| f.is_absolute()));
    assert_eq!(value(&p.args, "--gameDir"), ctx.root.to_str().unwrap());
    assert_eq!(value(&p.args, "--username"), "DedTimon");
    assert_eq!(value(&p.args, "--assetIndex"), "5");
    assert!(p.args.contains(&"-Dos.name=Windows 10".into()));
    assert!(p.args.contains(&"-Xmx3072M".into()));
    assert!(!p
        .args
        .iter()
        .any(|a| matches!(a.as_str(), "-Xss1M" | "--width") || a.contains("${")));
    assert_eq!(value(&p.args, "-cp").split(';').count(), 2);
    assert!(value(&p.args, "-cp").ends_with("1.20.1.jar"));
    assert!(p
        .args
        .iter()
        .any(|a| a.starts_with("-Dlog4j.configurationFile=") && a.ends_with("client-1.12.xml")));
    assert_eq!(p.args.iter().filter(|a| *a == "-cp").count(), 1);
}

#[test]
fn windows_rules_and_native_classifiers() {
    assert!(!allowed(&json!({"rules":[]})).unwrap());
    assert!(allowed(
        &json!({"rules":[{"action":"allow"},{"action":"disallow","os":{"name":"osx"}}]})
    )
    .unwrap());
    assert!(!allowed(&json!({"rules":[{"action":"allow"},{"action":"disallow","os":{"name":"windows","arch":"amd64"}}]})).unwrap());
    let (_dir, ctx, mut base) = fixture();
    ctx.write(
        Path::new("libraries/org/abc/1/abc-1-natives-windows.jar"),
        b"test",
    )
    .unwrap();
    base["libraries"] = json!([
        {"name":"old:native:1","natives":{"windows":"natives-windows-${arch}"}},
        {"name":"org:abc:1:natives-windows-arm64"},{"name":"org:abc:1:natives-windows-x86"},
        {"name":"org:abc:1:natives-windows"},{"name":"org:abc:1:natives-linux"},
        {"name":"org:other:1","rules":[{"action":"allow","os":{"name":"linux"}}]}
    ]);
    let p = build(&ctx, input(&ctx, &base, None)).unwrap();
    assert_eq!(p.files.len(), 3);
    assert!(p.files[0].ends_with("abc-1-natives-windows.jar"));
}

#[test]
fn legacy_forge_replaces_the_complete_argument_string() {
    let (_dir, ctx, mut base) = fixture();
    base["minecraftArguments"] = json!("--username ${auth_player_name} --old");
    let child = json!({"id":"forge-legacy","inheritsFrom":"1.20.1","libraries":[],
        "mainClass":"net.minecraft.launchwrapper.Launch",
        "minecraftArguments":"--username ${auth_player_name} --tweakClass net.minecraftforge.fml.common.launcher.FMLTweaker --gameDir \"${game_directory}\" --userProperties ${user_properties} --versionType 'Forge Client'"});
    let p = build(&ctx, input(&ctx, &base, Some(&child))).unwrap();
    assert!(!p.args.contains(&"--old".into()));
    assert_eq!(value(&p.args, "--gameDir"), ctx.root.to_str().unwrap());
    assert_eq!(value(&p.args, "--versionType"), "Forge Client");
    assert_eq!(value(&p.args, "--userProperties"), "{}");
    assert!(value(&p.args, "--tweakClass").ends_with("FMLTweaker"));
    assert!(legacy("a 'b").is_err());
}

#[test]
fn fabric_overrides_the_parent_library_but_keeps_its_classifier() {
    let (_dir, ctx, mut base) = fixture();
    for f in [
        "libraries/org/abc/2/abc-2.jar",
        "libraries/org/abc/1/abc-1-api.jar",
    ] {
        ctx.write(Path::new(f), b"x").unwrap();
    }
    base["libraries"] = json!([{"name":"org:abc:1"},{"name":"org:abc:1:api"}]);
    {
        let group = "net.fabricmc";
        let class = format!("{group}.loader.impl.launch.knot.KnotClient");
        let child = json!({"id":"custom","mainClass":class,"inheritsFrom":"1.20.1",
            "libraries":[{"name":"org:abc:2"},{"name":"org:abc:2"}],
            "arguments":{"game":[],"jvm":["-XX:+UnlockDiagnosticVMOptions","-XX:-UseBASE64Intrinsics"]}});
        let p = build(&ctx, input(&ctx, &base, Some(&child))).unwrap();
        assert_eq!(p.files.len(), 4);
        assert!(p.files[0].ends_with("abc-2.jar") && p.files[1].ends_with("abc-1-api.jar"));
        assert!(p.args.contains(&class));
        assert_eq!(value(&p.args, "--version"), "custom");
        assert_eq!(value(&p.args, "--username"), "DedTimon");
    }
}

#[test]
fn boot_launcher_uses_only_declared_modules_and_excludes_shared_client() {
    let (_dir, ctx, base) = fixture();
    let mut child = json!({"id":"forge","inheritsFrom":"1.20.1","mainClass":"cpw.mods.bootstraplauncher.BootstrapLauncher","libraries":[],
        "arguments":{"game":["--launchTarget","forgeclient"],"jvm":["-DlibraryDirectory=${library_directory}",
            "-DignoreList=client-extra,${version_name}.jar","-p","${library_directory}/org/abc/1/abc-1.jar","--add-modules","ALL-MODULE-PATH"]}});
    let p = build(&ctx, input(&ctx, &base, Some(&child))).unwrap();
    assert_eq!(value(&p.args, "-p"), p.files[0].to_str().unwrap());
    assert_eq!(value(&p.args, "--launchTarget"), "forgeclient");
    assert!(p
        .args
        .contains(&"-DignoreList=client-extra,forge.jar,1.20.1.jar".into()));
    child["arguments"]["jvm"][3] = json!("${library_directory}/org/other.jar");
    assert!(build(&ctx, input(&ctx, &base, Some(&child))).is_err());
}

#[test]
fn rejects_broken_inheritance_arguments_and_missing_files() {
    let (_dir, ctx, mut base) = fixture();
    let mut child = json!({"id":"x","inheritsFrom":"1.20.2","mainClass":"cpw.mods.modlauncher.Launcher","libraries":[]});
    assert!(build(&ctx, input(&ctx, &base, Some(&child))).is_err());
    child["inheritsFrom"] = json!("1.20.1");
    for flag in [
        "@file",
        "-javaagent:some.jar",
        "-cp",
        "--module-path=other",
        "-Djava.library.path=external",
    ] {
        child["arguments"]["jvm"] = json!([flag]);
        assert!(build(&ctx, input(&ctx, &base, Some(&child))).is_err());
    }
    base["arguments"]["game"] = json!(["${unsupported}"]);
    assert!(build(&ctx, input(&ctx, &base, None)).is_err());
    base["arguments"]["game"] = json!(["--username", "${auth_player_name}"]);
    std::fs::remove_file(ctx.root.join("assets/log_configs/client-1.12.xml")).unwrap();
    let error = build(&ctx, input(&ctx, &base, None)).err().unwrap();
    assert!(error.contains("client-1.12.xml"));
}

#[test]
fn local_launch_uses_only_offline_placeholders_and_checks_memory() {
    let (_tmp, ctx, mut base) = fixture();
    base["arguments"]["game"] = serde_json::json!([
        "--username",
        "${auth_player_name}",
        "--uuid",
        "${auth_uuid}",
        "--accessToken",
        "${auth_access_token}",
        "--userType",
        "${user_type}",
        "--xuid",
        "${auth_xuid}",
        "--clientId",
        "${clientid}"
    ]);
    let mut request = input(&ctx, &base, None);
    let limit = crate::manager::maximum_memory_mb();
    request.memory_mb = limit;
    let args = &build(&ctx, request).unwrap().args;
    assert_eq!(value(args, "--userType"), "legacy");
    assert_eq!(value(args, "--username"), "DedTimon");
    assert_eq!(value(args, "--accessToken"), "0");
    assert_eq!(value(args, "--xuid"), "0");
    assert_eq!(
        value(args, "--clientId"),
        "00000000-0000-0000-0000-000000000000"
    );
    assert!(args.contains(&format!("-Xmx{limit}M")));
    let mut request = input(&ctx, &base, None);
    request.memory_mb = limit + 1024;
    assert!(build(&ctx, request).is_err());
    let mut request = input(&ctx, &base, None);
    request.nickname = "a";
    assert!(build(&ctx, request).is_err());
}

/// Optional offline check against an isolated, already prepared fixture.
/// Never use the player's launch arguments. This builds only a local demo plan.
#[test]
#[ignore = "BH_NEO_12110_FIXTURE points to a prepared client and NeoForge manifests"]
fn real_windows_neoforge_12110_plan() {
    let root = PathBuf::from(std::env::var_os("BH_NEO_12110_FIXTURE").unwrap());
    let ctx = Ctx::new(root.clone()).unwrap();
    let read = |path: &str| {
        serde_json::from_slice::<Value>(&std::fs::read(root.join(path)).unwrap()).unwrap()
    };
    let base = read("versions/1.21.10/1.21.10.json");
    let child = read("neo.json");
    let mut req = input(&ctx, &base, Some(&child));
    let dir = ctx.root.join("full");
    req.game_dir = &dir;
    req.nickname = "BH_Dev_Test";
    req.memory_mb = 1856;
    let plan = build(&ctx, req).unwrap();
    assert_eq!(value(&plan.args, "--fml.neoForgeVersion"), "21.10.64");
    assert_eq!(value(&plan.args, "--fml.mcVersion"), "1.21.10");
    assert_eq!(value(&plan.args, "--version"), "neoforge-21.10.64");
    assert!(plan
        .args
        .iter()
        .any(|a| a == "net.neoforged.fml.startup.Client"));
    assert!(!plan.args.iter().any(|a| a.contains("${")));
    let cp = value(&plan.args, "-cp");
    assert_eq!(
        cp.split(';').count(),
        cp.split(';').collect::<HashSet<_>>().len()
    );
    assert!(cp.contains("natives-windows.jar"));
    for other in [
        "natives-linux",
        "natives-macos",
        "natives-windows-x86.jar",
        "natives-windows-arm64",
    ] {
        assert!(!cp.contains(other));
    }
    assert!(plan.files.iter().all(|p| p.is_file()));
    eprintln!(
        "Windows x64 1.21.10 NeoForge 21.10.64: {} inputs, {} JVM and game arguments",
        plan.files.len(),
        plan.args.len()
    );
    if std::env::var_os("BH_DUMP_DEMO_ARGS").is_some() {
        eprintln!("DEMO_ARGS {}", serde_json::to_string(&plan.args).unwrap());
    }
}

/// Offline launch-plan integration with pinned, independently installed clients.
/// The fixture is never distributed. See docs/testing/R50/windows-matrix.md.
#[test]
#[ignore = "BH_WINDOWS_MATRIX_FIXTURE points to five isolated, prepared demo profiles"]
fn real_windows_optimizer_matrix() {
    use sha2::{Digest, Sha512};
    use std::fs;
    use std::io::{Cursor, Read};

    fn verify_dlls(path: &Path) -> usize {
        let mut jar = zip::ZipArchive::new(Cursor::new(fs::read(path).unwrap())).unwrap();
        let mut count = 0;
        for i in 0..jar.len() {
            let mut entry = jar.by_index(i).unwrap();
            if !entry.name().unwrap().to_ascii_lowercase().ends_with(".dll") {
                continue;
            }
            assert!(entry.size() <= 32 * 1024 * 1024);
            let mut dll = vec![];
            entry.read_to_end(&mut dll).unwrap();
            assert_eq!(&dll[..2], b"MZ");
            let pe = u32::from_le_bytes(dll[60..64].try_into().unwrap()) as usize;
            // PE signature, AMD64 machine field, PE32+ optional header.
            assert_eq!(&dll[pe..pe + 6], b"PE\0\0\x64\x86");
            assert_eq!(&dll[pe + 24..pe + 26], &[0x0b, 0x02]);
            count += 1;
        }
        assert!(count > 0, "missing DLL in {}", path.display());
        count
    }
    let root = PathBuf::from(std::env::var_os("BH_WINDOWS_MATRIX_FIXTURE").unwrap());
    let ctx = Ctx::new(root.clone()).unwrap();
    let read = |path: &str| -> Value {
        serde_json::from_slice(&fs::read(root.join(path)).unwrap()).unwrap()
    };
    let pinned = include_str!("../../../docs/testing/R50/modrinth.tsv");
    for (name, manifest, mc, engine, release, java, jars, natives) in [
        (
            "rustfull", "neo", "1.21.10", "neoforge", "21.10.64", 21, 97, 9,
        ),
        (
            "neo1211", "oldneo", "1.21.1", "neoforge", "21.1.268", 21, 91, 8,
        ),
        (
            "fab1211",
            "fabric20b",
            "1.21.1",
            "fabric",
            "0.20.1",
            21,
            63,
            8,
        ),
        (
            "fab1214",
            "fabric20c",
            "1.21.4",
            "fabric",
            "0.20.1",
            21,
            76,
            9,
        ),
        (
            "fab201",
            "fabric20a",
            "1.20.1",
            "fabric",
            "0.20.1",
            17,
            59,
            7,
        ),
        (
            "fab1201", "fabric", "1.20.1", "fabric", "0.16.14", 17, 59, 7,
        ),
    ] {
        let base = read(&format!("versions/{mc}/{mc}.json"));
        let child = read(&format!("{manifest}.json"));
        assert_eq!(base["javaVersion"]["majorVersion"], java);
        let dir = root.join(name);
        let mut req = input(&ctx, &base, Some(&child));
        req.game_dir = &dir;
        req.nickname = "BH_Dev_Test";
        req.memory_mb = 1856;
        let plan = build(&ctx, req).unwrap_or_else(|e| panic!("{name}: {e}"));
        let args = &plan.args;
        assert_eq!(value(args, "--gameDir"), dir.to_str().unwrap());
        let version = if engine == "neoforge" {
            assert_eq!(value(args, "--fml.neoForgeVersion"), release);
            assert_eq!(value(args, "--fml.mcVersion"), mc);
            format!("neoforge-{release}")
        } else {
            assert!(args
                .iter()
                .any(|s| s == "net.fabricmc.loader.impl.launch.knot.KnotClient"));
            format!("fabric-loader-{release}-{mc}")
        };
        assert_eq!(value(args, "--version"), version);
        assert!(!args.iter().any(|a| a.contains("${")));
        assert_eq!(args.iter().filter(|s| *s == "-cp").count(), 1);
        let cp: Vec<_> = value(args, "-cp").split(';').map(Path::new).collect();
        assert_eq!(cp.len(), jars, "{name}");
        assert_eq!(cp.iter().collect::<HashSet<_>>().len(), jars);
        assert!(plan.files.iter().all(|p| p.is_file()));
        assert_eq!(plan.files.len(), jars + 1);
        assert!(cp
            .last()
            .unwrap()
            .ends_with(format!("versions/{mc}/{mc}.jar")));
        let mut dlls = 0;
        for path in &cp {
            let file = path.file_name().unwrap().to_str().unwrap();
            assert!(!file.contains("-linux-") && !file.contains("-osx-"));
            if file.contains("-natives-") {
                assert!(file.ends_with("-natives-windows.jar"), "{file}");
                dlls += verify_dlls(path);
            }
        }
        assert_eq!(dlls, natives, "{name}");
        let mods = dir.join("mods");
        let mut ids = HashSet::new();
        for row in pinned.lines().skip(1) {
            let fields: Vec<_> = row.split('\t').collect();
            assert_eq!(fields.len(), 7);
            if fields[..3] != [mc, engine, release] {
                continue;
            }
            assert!(ids.insert(fields[3]));
            let artifact = fs::read(mods.join(fields[5])).unwrap();
            assert_eq!(
                hex::encode(Sha512::digest(&artifact)),
                fields[6],
                "{}",
                fields[5]
            );
        }
        let mut projects = HashSet::from(["AANobbMI", "YL57xq9U", "gvQqBUqZ"]);
        if engine == "fabric" {
            projects.insert("P7dR8mSH");
        }
        assert_eq!(ids, projects);
        let count = mods
            .read_dir()
            .unwrap()
            .filter(|f| {
                f.as_ref()
                    .unwrap()
                    .path()
                    .extension()
                    .is_some_and(|e| e.eq_ignore_ascii_case("jar"))
            })
            .count();
        assert_eq!(count, ids.len());
        eprintln!("Windows x64 plan {mc} {engine} {release} Java {java} | {jars} JAR, {dlls} DLL, {count} mods verified");
        if std::env::var_os("BH_DUMP_DEMO_ARGS").is_some() {
            eprintln!(
                "MATRIX_ARGS {name} {}",
                serde_json::to_string(args).unwrap()
            );
        }
    }
}
