//! Exclude account-specific trees and serialize only recognized pack selections.
//! Quick export applies the privacy filter to configuration and script text.
use super::*;

pub(super) fn valid_pin(s: &str) -> bool {
    s.len() <= 150
        && s.as_bytes().first().is_some_and(u8::is_ascii_alphanumeric)
        && s.bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"+._-".contains(&c))
        && !s.contains("..")
}

fn squash(s: &str) -> String {
    s.chars()
        .filter(char::is_ascii_alphanumeric)
        .map(|c| c.to_ascii_lowercase())
        .collect()
}

fn sensitive(s: &str) -> bool {
    [
        "password",
        "pwd",
        "passwd",
        "passcode",
        "passphrase",
        "token",
        "apikey",
        "privatekey",
        "secret",
        "credential",
        "authkey",
        "authcode",
        "webhook",
        "authorization",
        "authentication",
        "username",
        "realname",
        "bearer",
        "sessionid",
        "lastserver",
        "serverip",
        "serveraddress",
        "proxyuser",
        "cookie",
        "discordrpcid",
        "clientid",
        "oauth",
        "refreshkey",
    ]
    .iter()
    .any(|needle| s.contains(needle))
}

pub(super) fn private_name(path: &str) -> bool {
    path.split('/').skip(1).any(|s| {
        let key = squash(s);
        let stem = s.split('.').next().unwrap_or_default().to_ascii_lowercase();
        s.starts_with('.')
            || sensitive(&key)
            || matches!(
                stem.as_str(),
                "user"
                    | "users"
                    | "usercache"
                    | "playerdata"
                    | "profiles"
                    | "skins"
                    | "skin"
                    | "logs"
                    | "log"
                    | "cache"
                    | "servers"
                    | "steam"
                    | "key"
                    | "secrets"
                    | "private"
                    | "auth"
                    | "passwords"
                    | "savedservers"
            )
            || [
                "account",
                "authentication",
                "authenticator",
                "authme",
                "authlib",
                "nickname",
                "nameprotect",
                "quickskin",
                "skinpreferences",
                "skinss",
                "skinloader",
                "skinrestorer",
                "e4steam",
                "playerprofile",
                "playerskin",
                "session",
                "private",
            ]
            .iter()
            .any(|p| key.contains(p))
    })
}

pub(super) fn script(name: &str) -> bool {
    (name.starts_with("scripts/") && name.ends_with(".zs"))
        || ([
            "kubejs/startup_scripts/",
            "kubejs/server_scripts/",
            "kubejs/client_scripts/",
        ]
        .iter()
        .any(|base| name.starts_with(base))
            && name.ends_with(".js"))
}

pub(super) fn config(name: &str) -> bool {
    script(name)
        || name.starts_with("kubejs/config/")
        || (name.starts_with("config/") && !name.starts_with("config/paxi/datapacks/"))
        || name.starts_with("defaultconfigs/")
        || name.to_ascii_lowercase().ends_with(".zip.txt")
}

pub(super) fn allowed(name: &str, settings: bool) -> bool {
    compatible(name, settings) && (name.starts_with("mods/") || !private_name(name))
}

pub(super) fn compatible(name: &str, settings: bool) -> bool {
    let Some((section, rest)) = name.split_once('/') else {
        return false;
    };
    let ext = rest
        .rsplit_once('.')
        .map(|(_, e)| e.to_ascii_lowercase())
        .unwrap_or_default();
    if section == "mods" {
        return !rest.contains('/') && !rest.starts_with('.') && {
            let lower = rest.to_ascii_lowercase();
            lower.ends_with(".jar") || lower.ends_with(".jar.disabled")
        };
    }
    let leaf = rest.rsplit('/').next().unwrap_or_default();
    if leaf.eq_ignore_ascii_case("desktop.ini") || leaf.eq_ignore_ascii_case("autorun.inf") {
        return false;
    }
    if !settings && config(name) {
        return false;
    }
    let payload = match section {
        "resourcepacks" | "shaderpacks" => rest,
        "scripts" | "kubejs" if settings && script(name) => return true,
        "kubejs" if settings && rest.starts_with("config/") => {
            return matches!(
                ext.as_str(),
                "json" | "json5" | "properties" | "toml" | "cfg" | "snbt" | "txt"
            )
        }
        "kubejs" if settings && (rest.starts_with("assets/") || rest.starts_with("data/")) => rest,
        "resources" | "global_packs" | "datapacks" if settings => rest,
        "config" if settings && rest.starts_with("paxi/datapacks/") => {
            &rest["paxi/datapacks/".len()..]
        }
        "config" | "defaultconfigs" if settings => {
            return matches!(
                ext.as_str(),
                "ini"
                    | "toml"
                    | "cfg"
                    | "conf"
                    | "json"
                    | "json5"
                    | "properties"
                    | "yml"
                    | "yaml"
                    | "txt"
                    | "snbt"
                    | "xml"
            )
        }
        _ => return false,
    };
    if payload.contains('/') {
        // Unpacked resources and shader programs are game data. Exclude native
        // executables, shortcuts, scripts and nested Java classes.
        return !matches!(
            ext.as_str(),
            "exe"
                | "com"
                | "scr"
                | "msi"
                | "dll"
                | "ps1"
                | "psm1"
                | "cpl"
                | "vbs"
                | "vbe"
                | "scf"
                | "wsf"
                | "wsh"
                | "bat"
                | "cmd"
                | "pif"
                | "sys"
                | "jar"
                | "class"
                | "lnk"
                | "url"
                | "hta"
                | "reg"
                | "sh"
                | "py"
                | "js"
                | "so"
                | "dylib"
                | "log"
                | "db"
                | "sqlite"
                | "pem"
                | "key"
                | "pfx"
                | "kdbx"
        );
    }
    let lower = payload.to_ascii_lowercase();
    lower.ends_with(".zip")
        || lower.ends_with(".zip.disabled")
        || (settings
            && matches!(section, "resourcepacks" | "shaderpacks")
            && lower.ends_with(".zip.txt"))
}

pub(super) fn secret(data: &[u8]) -> bool {
    let Ok(s) = std::str::from_utf8(data) else {
        return true;
    };
    if data.contains(&0) {
        return true;
    }
    s.lines().any(|line| {
        let lower = line.to_lowercase();
        if lower.contains("парол")
            || lower.contains("токен")
            || lower.contains("секрет")
            || lower.contains("discord.com/api/webhooks/")
            || lower.contains("discordapp.com/api/webhooks/")
            || lower.contains("-----begin ")
            || lower.contains("ghp_")
            || lower.contains("github_pat_")
            || lower.contains("eyj") && lower.matches('.').count() >= 2
            || lower.contains("@") && lower.contains(':') && lower.contains("://")
            || lower.contains("\\users\\")
            || lower.contains("/users/")
            || lower.contains("/home/")
        {
            return true;
        }
        let line = squash(&lower);
        sensitive(&line)
    })
}

pub(super) fn options<'a>(
    lines: &[String],
    files: impl Iterator<Item = &'a str>,
) -> Result<Vec<u8>> {
    if lines.len() > 2 {
        return Err(INVALID.into());
    }
    let mut allowed = BTreeSet::from(["vanilla".to_string()]);
    for name in files.filter_map(|s| s.strip_prefix("resourcepacks/")) {
        let pack = name.split('/').next().ok_or(INVALID)?;
        allowed.insert(pack.to_string());
        allowed.insert(format!("file/{pack}"));
    }
    let mut output = String::new();
    let mut seen = BTreeSet::new();
    for line in lines {
        let (key, values) = line.split_once(':').ok_or(INVALID)?;
        if !matches!(key, "resourcePacks" | "incompatibleResourcePacks")
            || line.contains(['\r', '\n'])
            || !seen.insert(key)
        {
            return Err(INVALID.into());
        }
        // Old Minecraft may have emitted a non-JSON options line. Discard that
        // preference only. Never copy unparsed text from a manifest.
        if let Ok(mut names) = serde_json::from_str::<Vec<String>>(values) {
            names.retain(|name| allowed.contains(name));
            output.push_str(key);
            output.push(':');
            output.push_str(&serde_json::to_string(&names).map_err(|_| INVALID)?);
            output.push('\n');
        }
    }
    Ok(output.into_bytes())
}

pub(super) fn from_profile(root: &Path, rows: &[Row]) -> Result<String> {
    let path = root.join("options.txt");
    let Ok(m) = fs::symlink_metadata(&path) else {
        return Ok(String::new());
    };
    if linked(&m) || !m.is_file() || m.len() > MIB || !one_link(&path, &m) {
        return Ok(String::new());
    }
    let data = read_exact(open(&path, m.len())?, m.len())?;
    let lines = String::from_utf8_lossy(&data)
        .lines()
        .filter(|s| s.starts_with("resourcePacks:") || s.starts_with("incompatibleResourcePacks:"))
        .take(2)
        .map(str::to_owned)
        .collect::<Vec<_>>();
    String::from_utf8(options(&lines, rows.iter().map(|r| r.name.as_str()))?)
        .map_err(|_| INVALID.into())
}
