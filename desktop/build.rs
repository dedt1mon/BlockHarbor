mod ui_bundle;

// The app ACL is separate from the Win32 executable manifest. A command also
// needs an explicit grant in capabilities/main.json to be callable from JS.
const COMMANDS: &[&str] = &[
    "desk",
    "state",
    "apply",
    "versions",
    "loaders",
    "mods",
    "coop",
    "skins",
    "file_drop",
    "packs",
    "worlds",
    "visual",
    "diagnostics",
    "maintenance",
    "storage",
    "migration",
    "compatibility",
    "sessions",
    "media",
    "hub",
    "downloads",
    "install",
    "preferences",
    "network",
    "launch",
    "close_game",
    "open_logs",
    "progress",
    "cancel",
];

fn main() {
    println!("cargo:rerun-if-changed=app.manifest");
    println!("cargo:rerun-if-changed=ui");
    println!("cargo:rerun-if-env-changed=BH_BUILD_SEASON");
    println!("cargo:rerun-if-env-changed=BH_ESBUILD");
    let assets = std::path::Path::new("../tools/build_setup/icons");
    let output = std::path::PathBuf::from(std::env::var_os("OUT_DIR").unwrap());
    // Tauri 2 keys the codegen cache by the input hash only. R37 stored
    // Brotli bytes under exactly the same names. Isolate that generated
    // directory once when reusing an incremental build across the switch.
    let direct = output.join("bh-direct-assets-v1");
    if !direct.exists() {
        let cache = output.join("tauri-codegen-assets");
        if cache.exists() {
            std::fs::rename(&cache, output.join("bh-before-direct-assets-v1"))
                .expect("isolate legacy compressed UI cache");
        }
        std::fs::write(direct, b"1").unwrap();
    }
    // WebView2 reads one deferred script and one stylesheet instead of
    // opening a custom-protocol request for every module. Preserve any
    // additional configuration passed in by the Tauri CLI.
    let packed = output.join("packed-ui");
    ui_bundle::pack(std::path::Path::new("ui"), &packed);
    let mut overrides: serde_json::Value =
        serde_json::from_str(&std::env::var("TAURI_CONFIG").unwrap_or_else(|_| "{}".into()))
            .expect("Tauri overrides");
    overrides["build"]["frontendDist"] = serde_json::json!(packed);
    println!("cargo:rustc-env=TAURI_CONFIG={overrides}");
    println!("cargo:rerun-if-changed=ui_bundle.rs");
    // Extract the uncompressed 32-bit DIB resources used by Win32. The
    // startup path has no dependency on image decoders or external files.
    let seasons = ["winter", "spring", "summer", "autumn"];
    for season in seasons {
        let path = assets.join(format!("{season}.ico"));
        println!("cargo:rerun-if-changed={}", path.display());
        let ico = std::fs::read(path).unwrap();
        assert_eq!(&ico[..4], &[0, 0, 1, 0]);
        let count = u16::from_le_bytes([ico[4], ico[5]]) as usize;
        let (frames, _) = ico[6..6 + count * 16].as_chunks::<16>();
        for edge in [16u8, 20, 24, 32, 40, 48, 64, 128] {
            let frame = frames
                .iter()
                .find(|f| f[0] == edge && f[1] == edge && f[6] == 32)
                .unwrap();
            let offset = u32::from_le_bytes(frame[12..16].try_into().unwrap()) as usize;
            let size = u32::from_le_bytes(frame[8..12].try_into().unwrap()) as usize;
            let resource = &ico[offset..offset + size];
            assert_eq!(&resource[..4], &[40, 0, 0, 0]);
            std::fs::write(output.join(format!("{season}-{edge}.dib")), resource).unwrap();
        }
    }
    let chosen = std::env::var("BH_BUILD_SEASON").unwrap_or_else(|_| "winter".into());
    assert!(seasons.contains(&chosen.as_str()));
    let mut windows = tauri_build::WindowsAttributes::new()
        .app_manifest(include_str!("app.manifest"))
        .window_icon_path(assets.join(format!("{chosen}.ico")));
    // Keep Tauri's default group (32512) first for ordinary EXE shortcuts.
    // An active taskbar group can refer to any season in this same executable
    // before the background shortcut writer has had a chance to run.
    let groups = [32520, 32521, 32522, 32523];
    for (season, group) in seasons.into_iter().zip(groups) {
        let path = assets.join(format!("{season}.ico")).canonicalize().unwrap();
        let path = path.to_str().expect("icon path");
        let path = path
            .strip_prefix(r"\\?\")
            .unwrap_or(path)
            .replace('\\', "/");
        assert!(!path.contains(['"', '\n', '\r']));
        windows = windows.append_rc_content(format!(r#"{group} ICON "{path}""#));
    }
    std::fs::write(output.join("season-groups.rs"), format!("{groups:?}")).unwrap();
    let acl = tauri_build::AppManifest::new().commands(COMMANDS);
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(acl)
            .windows_attributes(windows),
    )
    .expect("Desktop configuration");
}
