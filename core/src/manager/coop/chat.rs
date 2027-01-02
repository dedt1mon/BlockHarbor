//! Optional client-side UI. Only the owning JVM gets the session's temporary
//! directory. It can request the invite picker, never specify a Steam peer.
use super::{Manager, Profile, Result};
use crate::manager::render::files;
use std::{
    fs,
    path::{Path, PathBuf},
    sync::Arc,
};
#[derive(Clone, Copy)]
struct Adapter {
    name: &'static str,
    raw: &'static [u8],
}
const FORGE: Adapter = Adapter {
    name: "BlockHarbor-Invite-Forge-1.20.1.jar",
    raw: include_bytes!("chat/forge-1.20.1.zip"),
};
const NEO: Adapter = Adapter {
    name: "BlockHarbor-Invite-NeoForge-1.21.1.jar",
    raw: include_bytes!("chat/neoforge-1.21.1.zip"),
};
const FABRIC: Adapter = Adapter {
    name: "BlockHarbor-Invite-Fabric.jar",
    raw: include_bytes!("chat/fabric.zip"),
};
const ADAPTERS: [Adapter; 3] = [FORGE, NEO, FABRIC];
const R13_SHA256: &str = "6afa80e0667212273f26342b62a2f6143564c535779494dba998adcfe48fb770";

fn adapter(loader: &str, version: &str) -> Option<Adapter> {
    match (loader, version) {
        ("forge", "1.20.1") => Some(FORGE),
        ("neoforge", "1.21.1") => Some(NEO),
        // Intermediary descriptors, including ClickEvent and handleTextClick,
        // are shared by these releases. 1.21.5 changed the click event API.
        (
            "fabric",
            "1.19.4" | "1.20" | "1.20.1" | "1.20.2" | "1.20.3" | "1.20.4" | "1.20.5" | "1.20.6"
            | "1.21" | "1.21.1" | "1.21.2" | "1.21.3" | "1.21.4",
        ) => Some(FABRIC),
        _ => None, // Try the game-native ChatScreen widget instead.
    }
}

const WIDGET: &[u8] = include_bytes!("chat/chat-button.zip");
const LEGACY: &str = include_str!("chat/legacy.tsv");
const LAYOUTS: &str = include_str!("chat/screen.tsv");
const ENTRY: &str = "org.blockharbor.widget.ChatButton";
const WIDGET_FILE: &str = "BlockHarbor-ChatButton.jar";

// Do not guess obfuscated symbols on snapshots. Older vanilla clients have
// exact bindings. The loader namespaces use the 1.19.3+ button builder.
// The 26.x clients have public names and a separate screen getter on newer GUI.
fn widget_binding<'a>(loader: &str, version: &'a str, entry: &str) -> Option<&'a str> {
    // Skin-only clients use the same launcher entry point. Their LAN
    // invitations are presented natively and require no GUI mappings.
    if loader == "vanilla"
        && entry == "net.minecraft.client.main.Main"
        && !version.starts_with("26.")
        && super::super::skins::widget_version(version)
    {
        return Some(version);
    }
    let named = matches!(
        version,
        "26.1" | "26.1.1" | "26.1.2" | "26.2" | "26.3" | "26.4" | "26.4.1"
    );
    let known = LAYOUTS
        .lines()
        .chain(LEGACY.lines())
        .any(|l| l.split_once('\t').is_some_and(|(v, _)| v == version));
    if !named && !known {
        return None;
    }
    if loader == "vanilla" && entry == "net.minecraft.client.main.Main" {
        return Some(if named { "named" } else { version });
    }
    if !named
        && !matches!(version, "1.19.3" | "1.19.4")
        && !version.starts_with("1.20")
        && !version.starts_with("1.21")
    {
        return None;
    }
    match (loader, entry) {
        (
            "fabric",
            "net.fabricmc.loader.impl.launch.knot.KnotClient"
            | "net.fabricmc.loader.launch.knot.KnotClient",
        )
        | (
            "forge" | "neoforge",
            "cpw.mods.modlauncher.Launcher" | "cpw.mods.bootstraplauncher.BootstrapLauncher",
        )
        | (
            "forge",
            "net.minecraftforge.bootstrap.ForgeBootstrap"
            | "net.minecraftforge.bootstrap.BootstrapLauncher",
        )
        | ("neoforge", "net.neoforged.fml.startup.Client") => Some("named"),
        _ => None,
    }
}

// An ordinary Java entry point, never an agent. Only the embedded helper can
// be prepended to the validated launch plan. No changes to Minecraft jars,
// save files, downloaded manifests, authentication or the original arguments.
fn widget(folder: &Path, loader: &str, version: &str, args: &mut Vec<String>) -> Option<PathBuf> {
    let cp = args.iter().position(|s| s == "-cp")? + 1;
    let class = args
        .get(cp + 1..)?
        .iter()
        .position(|v| !v.starts_with('-'))?
        + cp
        + 1;
    let binding = widget_binding(loader, version, &args[class])?;
    let file = folder.join(WIDGET_FILE);
    let path = file.to_str()?;
    if !folder.is_absolute() || path.contains([';', '\n', '\r', '\0']) || args[cp].is_empty() {
        return None;
    }
    files::create(&file, WIDGET).ok()?;
    // Existing Forge bootstrap ignore lists filter helper jars by filename.
    if let Some(arg) = args[..cp]
        .iter_mut()
        .find(|s| s.starts_with("-DignoreList="))
    {
        arg.push(',');
        arg.push_str(WIDGET_FILE);
    }
    args[cp].insert_str(0, &format!("{path};"));
    args.insert(class, ENTRY.into());
    args.insert(class + 2, binding.into());
    Some(file)
}

pub(in crate::manager) struct Channel {
    pub(in crate::manager) profile: String,
    pub(super) legacy_lan: bool,
    temp: tempfile::TempDir,
}

impl Channel {
    pub(in crate::manager) fn dir(&self) -> &Path {
        self.temp.path()
    }

    pub(in crate::manager) fn direct_player(&self) -> bool {
        matches!(files::read(&self.dir().join("local-player"), 0), Ok(Some(_)))
    }

    pub(in crate::manager) fn enable_direct_player(&self) -> Result<()> {
        if files::read(&self.dir().join(WIDGET_FILE), WIDGET.len() as u64)?.as_deref() != Some(WIDGET) {
            return Err("Не удалось проверить адаптер игрока.".into());
        }
        files::create(&self.dir().join("local-player"), &[])
    }

    pub(super) fn menu_ready(&self) -> Result<bool> {
        Ok(files::read(&self.dir().join("join-ready"), 0)?.is_some())
    }
    pub(super) fn revoke_entry(&self) -> Result<()> {
        let path = self.dir().join("join");
        if files::read(&path, 38)?.is_some() {
            fs::remove_file(path).map_err(crate::disk)?;
        }
        Ok(())
    }
    // The UUID is a single-use sequence marker. No lobby credentials,
    // usernames, commands, IPs or remote addresses enter this channel.
    pub(super) fn enter(&self, port: u16) -> Result<()> {
        if port < 1024 {
            return Err(super::DENIED.into());
        }
        self.revoke_entry()?;
        let signal = format!("{}:{port}", uuid::Uuid::new_v4().simple());
        files::create(&self.dir().join("join"), signal.as_bytes())
    }

    // Guest discovery fallback for the official 1.8.9 client when the OS
    // has no multicast interface. Only a decimal loopback port crosses this
    // boundary, never an address, session token, file path or JVM argument.
    pub(super) fn set_lan(&self, port: Option<u16>) -> Result<()> {
        if !self.legacy_lan {
            return Ok(());
        }
        let file = self.dir().join("lan");
        let value = port.filter(|p| *p >= 1024).map(|n| n.to_string());
        let old = files::read(&file, 5)?;
        if old.as_deref() == value.as_deref().map(str::as_bytes) {
            return Ok(());
        }
        if old.is_some() {
            fs::remove_file(&file).map_err(crate::disk)?;
        }
        if let Some(text) = value {
            files::create(&file, text.as_bytes())?;
        }
        Ok(())
    }

    pub(super) fn poll(&self, lobby: Option<&str>) -> Result<bool> {
        self.poll_file("ready", lobby)
    }

    pub(super) fn poll_guest(&self, lobby: Option<&str>) -> Result<bool> {
        self.poll_file("guest-invite", lobby)
    }

    fn poll_file(&self, signal: &str, lobby: Option<&str>) -> Result<bool> {
        let path = self.dir().join(signal);
        let id = lobby.filter(|l| {
            l.parse::<u64>().is_ok_and(|id| id > 0)
                && l.len() <= 20
                && l.bytes().all(|b| b.is_ascii_digit())
        });
        let old = files::read(&path, 20)?;
        if old.as_deref() != id.map(str::as_bytes) {
            if old.is_some() {
                fs::remove_file(&path).map_err(crate::disk)?;
            }
            if let Some(id) = id {
                // Discard any delayed click left between disarm and rearm,
                // including a reconnect to the very same lobby.
                let stale = self.dir().join(format!("invite.{id}"));
                if files::read(&stale, 0)?.is_some() {
                    fs::remove_file(stale).map_err(crate::disk)?;
                }
                files::create(&path, id.as_bytes())?;
            }
            return Ok(false);
        }
        let Some(id) = id else { return Ok(false) };
        let click = self.dir().join(format!("invite.{id}"));
        if files::read(&click, 0)?.is_none() {
            return Ok(false);
        }
        fs::remove_file(click).map_err(crate::disk)?;
        Ok(true)
    }
}

pub(in crate::manager) struct Lease {
    file: PathBuf,
    _channel: Arc<Channel>,
}
pub(in crate::manager) fn managed(file: &Path) -> bool {
    let Some(a) = ADAPTERS
        .iter()
        .find(|a| file.file_name().and_then(|n| n.to_str()) == Some(a.name))
    else {
        return false;
    };
    files::read(file, a.raw.len().max(7896) as u64)
        .ok()
        .flatten()
        .is_some_and(|data| {
            data == a.raw
                || (a.name == FORGE.name
                    && data.len() == 7896
                    && bh_skin::digest(&data) == R13_SHA256)
        })
}

// A force-quit can leave a known adapter in mods. Only remove an exact
// launcher payload. Never overwrite a mod by its filename alone.
fn prepare(root: &Path, requested: Option<Adapter>) -> Option<PathBuf> {
    for old in ADAPTERS {
        let path = root.join("mods").join(old.name);
        if managed(&path) && fs::remove_file(&path).is_err() {
            return None;
        }
    }
    let a = requested?;
    let path = root.join("mods").join(a.name);
    files::create(&path, a.raw).ok()?;
    Some(path)
}

impl Drop for Lease {
    fn drop(&mut self) {
        if managed(&self.file) {
            let _ = fs::remove_file(&self.file);
        }
    }
}

impl Lease {
    pub(in crate::manager) fn outfit_channel(&self) -> Option<std::sync::Weak<Channel>> {
        (self.file.file_name()? == WIDGET_FILE).then(|| Arc::downgrade(&self._channel))
    }
    pub(in crate::manager) fn skin_dir(&self) -> &Path {
        self._channel.dir()
    }
}

// This channel is private to a secondary JVM. Do not advertise a second
// invite endpoint or change which game owns the Steam lobby.
pub(in crate::manager) fn isolated_skin(p: &Profile, args: &mut Vec<String>) -> Option<Lease> {
    if !super::super::skins::menu_version(p) && (p.loader != "vanilla" || !super::super::skins::widget_version(&p.version)) {
        return None;
    }
    let temp = tempfile::Builder::new().prefix("bh-skin-").tempdir().ok()?;
    let arg = format!("-Dblockharbor.steam.chat={}", temp.path().to_str()?);
    let file = widget(temp.path(), &p.loader, &p.version, args)?;
    args.insert(0, arg);
    Some(Lease {
        file,
        _channel: Arc::new(Channel {
            profile: p.id.clone(),
            legacy_lan: false,
            temp,
        }),
    })
}

pub(in crate::manager) fn attach(
    m: &Manager,
    p: &Profile,
    root: &Path,
    args: &mut Vec<String>,
) -> Option<Lease> {
    let requested = adapter(&p.loader, &p.version).filter(|_| m.bridge().connected());
    let temp = tempfile::Builder::new()
        .prefix("bh-invite-")
        .tempdir()
        .ok()?;
    let arg = format!("-Dblockharbor.steam.chat={}", temp.path().to_str()?);
    // Use the same compact ChatScreen control for supported entry points,
    // including when Steam connects after Minecraft starts. Keep the original
    // loader-specific text adapter for launchers with a different main class.
    let file = if let Some(widget) = widget(temp.path(), &p.loader, &p.version, args) {
        prepare(root, None);
        widget
    } else {
        prepare(root, requested)?
    };
    let channel = Arc::new(Channel {
        profile: p.id.clone(),
        legacy_lan: p.loader == "vanilla" && p.version == "1.8.9",
        temp,
    });
    {
        let mut chats = m.invite_chat.lock().unwrap_or_else(|e| e.into_inner());
        chats.retain(|_, v| v.strong_count() != 0);
        chats.insert(p.id.clone(), Arc::downgrade(&channel));
    }
    args.insert(0, arg);
    Some(Lease {
        file,
        _channel: channel,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn direct_entry_is_private_atomic_and_revocable() {
        let c = Channel {
            profile: "p".into(),
            legacy_lan: false,
            temp: tempfile::tempdir().unwrap(),
        };
        assert!(!c.menu_ready().unwrap());
        files::create(&c.dir().join("join-ready"), &[]).unwrap();
        assert!(c.menu_ready().unwrap());
        assert!(c.enter(1023).is_err());
        let path = c.dir().join("join");
        assert!(!path.exists());
        let mut last = String::new();
        for port in [1024, 55551, 55551, 65535] {
            c.enter(port).unwrap();
            let s = fs::read_to_string(&path).unwrap();
            let (id, value) = s.split_once(':').unwrap();
            assert_eq!(id.len(), 32);
            assert!(id
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()));
            assert_ne!(id, last);
            assert_eq!(value, port.to_string());
            last = id.into();
        }
        c.revoke_entry().unwrap();
        c.revoke_entry().unwrap();
        assert!(!path.exists());
        fs::write(&path, [1u8; 39]).unwrap();
        assert!(c.enter(50000).is_err());
        assert_eq!(fs::read(&path).unwrap(), [1u8; 39]);
    }
    #[test]
    fn lan_fallback_is_local_bounded_and_independent_of_the_invite_button() {
        let mut channel = Channel {
            profile: "p".into(),
            legacy_lan: false,
            temp: tempfile::tempdir().unwrap(),
        };
        let file = channel.dir().join("lan");
        channel.set_lan(Some(42123)).unwrap();
        assert!(!file.exists());
        channel.legacy_lan = true;
        for port in [42123, 42123, 65535, 1024] {
            channel.set_lan(Some(port)).unwrap();
            assert_eq!(fs::read_to_string(&file).unwrap(), port.to_string());
            assert!(!channel.dir().join("ready").exists());
        }
        channel.set_lan(Some(443)).unwrap();
        assert!(!file.exists());
        channel.set_lan(Some(4567)).unwrap();
        channel.set_lan(None).unwrap();
        assert!(!file.exists());
    }

    #[test]
    fn only_the_current_world_can_open_the_picker_once() {
        let c = Channel {
            profile: "p".into(),
            legacy_lan: false,
            temp: tempfile::tempdir().unwrap(),
        };
        assert!(!c.poll(Some("../bad")).unwrap());
        assert!(!c.poll(Some("123")).unwrap());
        fs::write(c.dir().join("invite.123"), []).unwrap();
        assert!(!c.poll(Some("456")).unwrap());
        assert!(!c.poll(Some("456")).unwrap());
        fs::write(c.dir().join("invite.456"), []).unwrap();
        assert!(c.poll(Some("456")).unwrap());
        assert!(!c.poll(Some("456")).unwrap());
        assert!(!c.poll(None).unwrap());
        assert!(!c.dir().join("ready").exists());
    }
    #[test]
    fn guest_picker_is_distinct_from_host_and_preserves_entry_and_lan() {
        let c = Channel {
            profile: "p".into(),
            legacy_lan: true,
            temp: tempfile::tempdir().unwrap(),
        };
        c.set_lan(Some(40123)).unwrap();
        c.enter(40123).unwrap();
        let slot = c.dir().join("guest-invite");
        let click = c.dir().join("invite.109775245000000011");
        let id = Some("109775245000000011");
        assert!(!c.poll_guest(id).unwrap());
        assert_eq!(fs::read_to_string(&slot).unwrap(), id.unwrap());
        assert!(!c.dir().join("ready").exists());
        fs::write(&click, []).unwrap();
        assert!(c.poll_guest(id).unwrap());
        assert!(!c.poll_guest(id).unwrap());
        assert!(!c.poll_guest(None).unwrap());
        assert!(!slot.exists());
        fs::write(&click, []).unwrap();
        assert!(!c.poll_guest(id).unwrap());
        assert!(!c.poll_guest(id).unwrap());
        assert!(!click.exists());
        assert!(c.dir().join("join").exists());
        assert_eq!(fs::read_to_string(c.dir().join("lan")).unwrap(), "40123");
    }
    #[test]
    fn never_hide_or_remove_user_files_by_name_alone() {
        let temp = tempfile::tempdir().unwrap();
        let file = temp.path().join(FORGE.name);
        files::create(&file, FORGE.raw).unwrap();
        assert!(managed(&file));
        fs::write(&file, "replacement").unwrap();
        drop(Lease {
            file: file.clone(),
            _channel: Arc::new(Channel {
                profile: "p".into(),
                legacy_lan: false,
                temp: tempfile::tempdir().unwrap(),
            }),
        });
        assert_eq!(fs::read(&file).unwrap(), b"replacement");
    }

    #[test]
    fn only_verified_combinations_get_a_temporary_loader_mod() {
        for (loader, version, expected) in [
            ("vanilla", "1.20.1", None),
            ("forge", "1.20.1", Some(FORGE.name)),
            ("forge", "1.21.1", None),
            ("neoforge", "1.21.1", Some(NEO.name)),
            ("neoforge", "1.20.1", None),
            ("fabric", "1.20.1", Some(FABRIC.name)),
        ] {
            assert_eq!(adapter(loader, version).map(|a| a.name), expected);
        }
    }

    #[test]
    fn chat_widget_keeps_the_original_game_arguments_and_classpath_on_all_loaders() {
        const VANILLA: &str = "net.minecraft.client.main.Main";
        for (loader, version, entry, binding) in [
            ("vanilla", "1.12.2", VANILLA, "1.12.2"),
            ("vanilla", "1.8", VANILLA, "1.8"),
            ("vanilla", "1.8.9", VANILLA, "1.8.9"),
            ("vanilla", "1.14.4", VANILLA, "1.14.4"),
            ("vanilla", "1.20.1", VANILLA, "1.20.1"),
            ("vanilla", "1.21.11", VANILLA, "1.21.11"),
            ("vanilla", "26.4.1", VANILLA, "named"),
            (
                "forge",
                "1.21",
                "cpw.mods.bootstraplauncher.BootstrapLauncher",
                "named",
            ),
            (
                "neoforge",
                "26.1.2",
                "net.neoforged.fml.startup.Client",
                "named",
            ),
            (
                "fabric",
                "1.21.5",
                "net.fabricmc.loader.impl.launch.knot.KnotClient",
                "named",
            ),
        ] {
            let temp = tempfile::tempdir().unwrap();
            let original = [
                "-DignoreList=x.jar",
                "-cp",
                "game.jar;extra.jar",
                "-Dlog=a b",
                entry,
                "--username",
                "Player_1",
                "--gameDir",
                "C:\\Моя игра",
            ];
            let mut args = original.iter().map(|s| s.to_string()).collect();
            let file = widget(temp.path(), loader, version, &mut args).unwrap();
            assert_eq!(fs::read(&file).unwrap(), WIDGET);
            assert_eq!(args[0], format!("-DignoreList=x.jar,{WIDGET_FILE}"));
            assert_eq!(args[2], format!("{};{}", file.display(), original[2]));
            assert_eq!(&args[3..7], ["-Dlog=a b", ENTRY, entry, binding]);
            assert_eq!(&args[7..], &original[5..]);
            assert!(widget(temp.path(), loader, version, &mut args).is_none());
        }
        assert_eq!(LAYOUTS.lines().count(), 39);
        let mut zip = zip::ZipArchive::new(std::io::Cursor::new(WIDGET)).unwrap();
        assert_eq!(LEGACY.lines().count(), 10);
        let mut old = String::new();
        std::io::Read::read_to_string(
            &mut zip.by_name("org/blockharbor/widget/legacy.tsv").unwrap(),
            &mut old,
        )
        .unwrap();
        assert_eq!(old, LEGACY);
        for line in old.lines() {
            let mut fields = line.split('\t');
            let version = fields.next().unwrap();
            let class = fields.next().unwrap();
            assert_eq!(widget_binding("vanilla", version, VANILLA), Some(version));
            assert!(widget_binding("forge", version, VANILLA).is_none());
            assert!(zip
                .by_name(&format!(
                    "org/blockharbor/widget/LegacyButton_{class}.class"
                ))
                .is_ok());
        }
        let expected = [
            "META-INF/MANIFEST.MF",
            "org/blockharbor/widget/screen.tsv",
            "org/blockharbor/widget/legacy.tsv",
            "org/blockharbor/widget/ChatButton.class",
            "org/blockharbor/widget/LiveJoin.class",
            "org/blockharbor/widget/join.tsv",
            "org/blockharbor/widget/LegacyButton_ave.class",
            "org/blockharbor/widget/LegacyButton_avf.class",
            "org/blockharbor/widget/LegacyButton_bss.class",
            "org/blockharbor/widget/LegacyButton_bsu.class",
            "org/blockharbor/widget/LegacyChat.class",
            "org/blockharbor/widget/LegacySkins$Binding.class",
            "org/blockharbor/widget/LegacySkins$Pixels.class",
            "org/blockharbor/widget/LegacySkins.class",
            "org/blockharbor/widget/Skins1201$Binding.class",
            "org/blockharbor/widget/Skins1201.class",
            "org/blockharbor/widget/NamedSkins$Entry.class",
            "org/blockharbor/widget/NamedSkins.class",
            "org/blockharbor/widget/skins.tsv",
            "org/blockharbor/widget/wardrobe.tsv",
            "org/blockharbor/widget/OutfitModel.class",
            "org/blockharbor/widget/OutfitCanvas.class",
            "org/blockharbor/widget/WardrobeMenu.class",
            "org/blockharbor/widget/WardrobeMenu$Outfit.class",
        ];
        assert_eq!(zip.len(), expected.len());
        for path in expected {
            assert!(zip.by_name(path).is_ok(), "Missing widget resource {path}");
        }
        let mut wardrobe = String::new();
        std::io::Read::read_to_string(
            &mut zip.by_name("org/blockharbor/widget/wardrobe.tsv").unwrap(), &mut wardrobe,
        ).unwrap();
        assert_eq!(wardrobe, include_str!("chat/wardrobe.tsv"));
        assert!(wardrobe.lines().all(|line| line.split('\t').count() == 16));
        let mut layout = String::new();
        std::io::Read::read_to_string(
            &mut zip.by_name("org/blockharbor/widget/screen.tsv").unwrap(),
            &mut layout,
        )
        .unwrap();
        assert_eq!(layout, LAYOUTS);
        let mut skins = String::new();
        std::io::Read::read_to_string(
            &mut zip.by_name("org/blockharbor/widget/skins.tsv").unwrap(),
            &mut skins,
        )
        .unwrap();
        assert_eq!(skins, include_str!("chat/skins.tsv"));
        for row in skins.lines() {
            let cols: Vec<_> = row.split('\t').collect();
            assert!(matches!(cols.len(), 13 | 19));
            assert_eq!(widget_binding("vanilla", cols[0], VANILLA), Some(cols[0]));
            assert!(LAYOUTS
                .lines()
                .any(|l| l.split('\t').take(3).eq(cols.iter().copied().take(3))));
        }
    }

    #[test]
    fn unsupported_chat_clients_do_not_change_the_launch_plan() {
        let temp = tempfile::tempdir().unwrap();
        for original in [
            vec![],
            vec!["-cp"],
            vec!["-cp", "game.jar"],
            vec!["-cp", "game.jar", "x.Main"],
        ] {
            let mut args: Vec<String> = original.iter().map(|s| s.to_string()).collect();
            assert!(widget(temp.path(), "vanilla", "1.20.1", &mut args).is_none());
            assert_eq!(args, original);
        }
        for v in [
            "",
            "1.8.10",
            "1.8-pre1",
            "1.20.1\t",
            "1.20.1-pre2",
            "26.5-preview",
            "unknown",
        ] {
            assert!(widget_binding("vanilla", v, "net.minecraft.client.main.Main").is_none());
        }
        assert_eq!(fs::read_dir(temp.path()).unwrap().count(), 0);
    }

    #[test]
    fn all_chat_jars_include_valid_root_metadata_and_only_local_classes() {
        use std::io::{Cursor, Read};
        for (a, manifest, format) in [
            (FORGE, "META-INF/mods.toml", 15),
            (NEO, "META-INF/neoforge.mods.toml", 34),
            (FABRIC, "fabric.mod.json", 15),
        ] {
            let mut zip = zip::ZipArchive::new(Cursor::new(a.raw)).unwrap();
            let mut text = String::new();
            zip.by_name("pack.mcmeta")
                .unwrap()
                .read_to_string(&mut text)
                .unwrap();
            let meta: serde_json::Value = serde_json::from_str(&text).unwrap();
            assert_eq!(meta["pack"]["pack_format"], format);
            assert!(meta["pack"]["description"]
                .as_str()
                .is_some_and(|s| !s.is_empty()));
            assert!(zip.by_name(manifest).is_ok());
            assert!(zip
                .file_names()
                .map(|n| n.unwrap())
                .any(|name| name.ends_with(".class")));
            assert!(zip
                .file_names()
                .map(|n| n.unwrap())
                .filter(|name| name.ends_with(".class"))
                .all(|name| name.starts_with("org/blockharbor/chat/")));
        }
    }

    #[test]
    fn interrupted_launch_cleanup_is_loader_scoped_and_preserves_user_files() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path();
        let first = prepare(root, Some(FORGE)).unwrap();
        assert!(managed(&first));
        let next = prepare(root, Some(FABRIC)).unwrap();
        assert!(!first.exists() && managed(&next));
        let neo = prepare(root, Some(NEO)).unwrap();
        assert!(!next.exists() && managed(&neo));
        fs::write(&first, vec![42u8; 7896]).unwrap();
        assert!(!managed(&first));
        assert!(prepare(root, Some(FORGE)).is_none());
        assert_eq!(fs::read(&first).unwrap(), vec![42u8; 7896]);
        assert!(!neo.exists());
        if let Some(fixture) = std::env::var_os("BH_R13_CHAT_FIXTURE") {
            fs::copy(fixture, &first).unwrap();
            assert!(managed(&first));
            prepare(root, Some(FORGE)).unwrap();
            assert_eq!(fs::read(&first).unwrap(), FORGE.raw);
            prepare(root, None);
            assert!(!first.exists());
        }
    }
}
