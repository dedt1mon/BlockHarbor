//! Apply launcher preferences to the exact instance about to start.
use super::Options;
use crate::profiles;
use crate::{manager::render::files, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::path::Path;

#[derive(Debug, Copy, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct WindowSize {
    width: u16,
    height: u16,
}

impl WindowSize {
    pub(super) fn valid(self) -> bool {
        (self.width == 0 && self.height == 0)
            || ((640..=16384).contains(&self.width) && (360..=8640).contains(&self.height))
    }
}

fn locale(language: &str, version: &str) -> String {
    let code = match language {
        "en" => "en_US",
        "de" => "de_DE",
        "es" => "es_ES",
        "fr" => "fr_FR",
        "pt-BR" => "pt_BR",
        "pl" => "pl_PL",
        "zh-Hans" => "zh_CN",
        "ja" => "ja_JP",
        "ar" => "ar_SA",
        _ => "ru_RU",
    };
    let legacy = version
        .strip_prefix("1.")
        .and_then(|v| v.split('.').next()?.parse::<u16>().ok())
        .is_some_and(|v| v < 11);
    if legacy {
        code.into()
    } else {
        code.to_ascii_lowercase()
    }
}

// Older clients can write options.txt in the platform encoding. Never
// transcode the whole file or drop mod-specific entries and resource packs.
fn update(raw: &[u8], locale: Option<&str>, windowed: bool) -> Vec<u8> {
    let mut out = Vec::with_capacity(raw.len() + 16);
    let newline: &[u8] = if raw.windows(2).any(|p| p == b"\r\n") {
        b"\r\n"
    } else {
        b"\n"
    };
    let mut found = false;
    for line in raw.split_inclusive(|&b| b == b'\n') {
        let key = line.split(|&b| b == b':').next().unwrap_or_default();
        let setting = match key {
            b"lang" if locale.is_none() => {
                out.extend_from_slice(line);
                continue;
            }
            b"lang" if found => continue,
            b"lang" => {
                found = true;
                out.extend_from_slice(b"lang:");
                locale.unwrap_or_default().as_bytes()
            }
            // Legacy overrides otherwise take precedence over --width/--height.
            b"overrideWidth" if windowed => b"overrideWidth:0",
            b"overrideHeight" if windowed => b"overrideHeight:0",
            b"fullscreen" if windowed => b"fullscreen:false",
            _ => {
                out.extend_from_slice(line);
                continue;
            }
        };
        out.extend_from_slice(setting);
        if line.ends_with(b"\n") {
            out.extend_from_slice(newline);
        }
    }
    if !found && locale.is_some() {
        if !out.is_empty() && !out.ends_with(b"\n") {
            out.extend_from_slice(newline);
        }
        out.extend_from_slice(b"lang:");
        out.extend_from_slice(locale.unwrap_or_default().as_bytes());
        out.extend_from_slice(newline);
    }
    out
}

pub(in crate::manager) fn apply(
    data: &Path,
    dir: &Path,
    version: &str,
    args: &mut Vec<String>,
) -> Result<()> {
    let prefs = Options::read(data)?.unwrap_or_default();
    let size = prefs.window_size.filter(|s| s.width != 0);
    let path = dir.join("options.txt");
    const LIMIT: u64 = 2 * 1024 * 1024;
    let old = files::read(&path, LIMIT)?;
    // Store the last *launcher* preference per game directory, never the
    // player's settings file. An existing installation has no receipt on
    // upgrade. Adopt its options as-is until a preference actually changes.
    let relative = dir.strip_prefix(data).unwrap_or(dir);
    let digest = hex::encode(Sha256::digest(relative.as_os_str().as_encoded_bytes()));
    let key = format!("bh42:launchPrefs:{digest}");
    let desired = (locale(&prefs.language, version), size);
    let previous = profiles::load_key(data, &key)?
        .and_then(|s| serde_json::from_str::<(String, Option<WindowSize>)>(&s).ok());
    let raw = old.as_deref().unwrap_or_default();
    let has_lang = raw
        .split(|&b| b == b'\n')
        .any(|line| line.starts_with(b"lang:"));
    let change_language = !has_lang || previous.as_ref().is_some_and(|last| last.0 != desired.0);
    let change_size =
        size.is_some() && (raw.is_empty() || previous.as_ref().is_some_and(|last| last.1 != size));
    let new = update(
        raw,
        change_language.then_some(desired.0.as_str()),
        change_size,
    );
    match old {
        None => files::create(&path, &new)?,
        Some(old) if old != new => {
            if files::read(&path, LIMIT)?.as_ref() != Some(&old) {
                return Err("Файл options.txt изменился. Повтори запуск.".into());
            }
            crate::atomic_write(&path, &new)?;
        }
        _ => {}
    }
    if previous.as_ref() != Some(&desired) {
        profiles::save_key(
            data,
            &key,
            &serde_json::to_string(&desired)
                .map_err(|_| "Не удалось сохранить параметры запуска.")?,
        )?;
    }
    if let Some(s) = size {
        args.extend([
            "--width".into(),
            s.width.to_string(),
            "--height".into(),
            s.height.to_string(),
        ]);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn localized_options_keep_mods_and_game_settings() {
        assert_eq!(locale("pt-BR", "1.8.9"), "pt_BR");
        assert_eq!(locale("zh-Hans", "1.10.2"), "zh_CN");
        assert_eq!(locale("de", "1.11"), "de_de");
        assert_eq!(locale("", "1.21.5"), "ru_ru");
        let old = b"resourcePacks:[\"\xff\"]\r\nlang:ru_RU\r\nfullscreen:true\r\noverrideWidth:400\r\nlang:de_DE";
        let new = update(old, Some("ja_jp"), true);
        assert_eq!(
            new,
            b"resourcePacks:[\"\xff\"]\r\nlang:ja_jp\r\nfullscreen:false\r\noverrideWidth:0\r\n"
        );
        assert_eq!(new, update(&new, Some("ja_jp"), true));
        assert_eq!(
            update(b"fullscreen:true", Some("en_US"), false),
            b"fullscreen:true\nlang:en_US\n"
        );
    }

    #[test]
    fn upgrade_keeps_player_options_in_each_instance_and_manual_edits_after_launch() {
        let base = tempfile::tempdir().unwrap();
        let data = base.path().join("BlockHarbor-4");
        profiles::state(&data).unwrap();
        for (name, lang) in [("a", "pl_pl"), ("b", "de_de")] {
            let root = data.join("instances").join(name);
            std::fs::create_dir_all(root.join("config")).unwrap();
            let options = root.join("options.txt");
            let config = root.join("config/mod.toml");
            let original = format!("lang:{lang}\r\nfullscreen:true\r\noverrideWidth:1664\r\nkey_key.jump:key.keyboard.p\r\nresourcePacks:[\"custom.zip\"]");
            std::fs::write(&options, &original).unwrap();
            std::fs::write(&config, b"user-setting=3").unwrap();
            apply(&data, &root, "1.19", &mut vec![]).unwrap();
            assert_eq!(std::fs::read_to_string(&options).unwrap(), original);
            std::fs::write(&options, b"lang:en_us\nfullscreen:true\ncustom:\xff").unwrap();
            apply(&data, &root, "1.19", &mut vec![]).unwrap();
            assert_eq!(
                std::fs::read(&options).unwrap(),
                b"lang:en_us\nfullscreen:true\ncustom:\xff"
            );
            assert_eq!(std::fs::read(&config).unwrap(), b"user-setting=3");
        }
    }
}
