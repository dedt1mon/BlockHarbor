//! The on-disk format is deliberately separate from Options and the IPC model.
//! Unset colours remain inherited, even when Auto resolves to another season.
use super::{
    profiles, supplied, theme_file, valid_font, valid_scale, valid_tone, write_options,
    ControlColors, Options, CONTROL_TONES, TONES,
};
use crate::Result;
use serde::de::{Error, MapAccess, Visitor};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::{json, Value};
use std::{fmt, path::Path};

const INVALID: &str = "themeStructure";
const COMMIT: &str = "themeApply";

#[derive(Serialize, Deserialize, Debug)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Theme {
    format: String,
    version: u32,
    season: String,
    font_family: String,
    scale: u16,
    sidebar_art: bool,
    harbor_motion: bool,
    #[serde(deserialize_with = "unique_colors")]
    detail_colors: ControlColors,
    // Older profiles may still have a base palette under the swatches.
    #[serde(default, deserialize_with = "supplied", skip_serializing_if = "Option::is_none")]
    theme_color: Option<String>,
    #[serde(default, deserialize_with = "supplied", skip_serializing_if = "Option::is_none")]
    surface_color: Option<String>,
    #[serde(default, deserialize_with = "supplied", skip_serializing_if = "Option::is_none")]
    accent_color: Option<String>,
    #[serde(default, deserialize_with = "supplied", skip_serializing_if = "Option::is_none")]
    text_color: Option<String>,
}

// A regular BTreeMap silently keeps the last value of a duplicate key.
// Reject ambiguous files before even returning a preview to the renderer.
fn unique_colors<'de, D: Deserializer<'de>>(d: D) -> std::result::Result<ControlColors, D::Error> {
    struct Colors;
    impl<'de> Visitor<'de> for Colors {
        type Value = ControlColors;
        fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
            f.write_str("a map of unique colour keys")
        }
        fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> std::result::Result<Self::Value, A::Error> {
            let mut values = serde_json::Map::new();
            while let Some((key, value)) = map.next_entry::<String, Value>()? {
                if values.insert(key, value).is_some() {
                    return Err(A::Error::custom("duplicate colour"));
                }
            }
            // Migrate only after rejecting duplicates, including retired keys.
            let mut colors = Value::Object(values);
            super::migrate_colors(&mut colors);
            serde_json::from_value(colors).map_err(A::Error::custom)
        }
    }
    d.deserialize_map(Colors)
}

impl Theme {
    fn validate(&self) -> Result<()> {
        if self.format != "BlockHarbor.theme" {
            return Err(INVALID.into());
        }
        if self.version != 1 {
            return Err("themeVersion".into());
        }
        profiles::check_season(&self.season).map_err(|_| INVALID)?;
        if !valid_scale(self.scale) {
            return Err("themeScale".into());
        }
        let font = &self.font_family;
        if !valid_font(font)
            || font.trim() != font
            || font.contains(['/', ':'])
            || font.chars().any(|c| matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}'))
        {
            return Err("themeFont".into());
        }
        let base = [&self.theme_color, &self.surface_color, &self.accent_color, &self.text_color];
        if base.into_iter().flatten().any(|v| !valid_tone(v))
            || self.detail_colors.iter().any(|(key, v)| {
                !(TONES.contains(&key.as_str()) || CONTROL_TONES.contains(&key.as_str()))
                    || !valid_tone(v)
            })
        {
            return Err("themeColors".into());
        }
        Ok(())
    }

    pub fn encode(&self) -> Result<Vec<u8>> {
        self.validate()?;
        let mut bytes = serde_json::to_vec_pretty(self).map_err(|_| INVALID)?;
        bytes.push(b'\n');
        if bytes.len() > theme_file::MAX_BYTES {
            return Err("themeSize".into());
        }
        Ok(bytes)
    }

    pub fn decode(bytes: &[u8]) -> Result<Self> {
        if bytes.len() > theme_file::MAX_BYTES {
            return Err("themeSize".into());
        }
        let data = bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes);
        // Serde structs also have a positional sequence representation.
        // The public format requires a named JSON object.
        if let Some(byte) = data.iter().find(|b| !b.is_ascii_whitespace()) {
            if *byte != b'{' {
                return Err(if matches!(*byte, b'[' | b'"') { INVALID } else { "themeJson" }.into());
            }
        }
        let theme: Self = serde_json::from_slice(data).map_err(|err| {
            if err.is_data() { INVALID } else { "themeJson" }
        })?;
        theme.validate()?;
        Ok(theme)
    }

    pub(super) fn apply(self, path: &Path, language: String) -> Result<Value> {
        // Validate again after local font resolution. All unrelated settings
        // come from the recipient's own database, never from the theme file.
        self.validate()?;
        let mut db = profiles::open(path).map_err(|_| COMMIT)?;
        let tx = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
            .map_err(|_| COMMIT)?;
        let mut local = Options::read_tx(&tx).map_err(|_| COMMIT)?.unwrap_or_else(|| Options {
            language,
            layout: Some("classic".into()),
            minimize: true,
            ..Default::default()
        });
        local.detail_colors = Some(self.detail_colors);
        local.theme_color = self.theme_color;
        local.surface_color = self.surface_color;
        local.accent_color = self.accent_color;
        local.text_color = self.text_color;
        local.scale = self.scale;
        local.sidebar_art = Some(self.sidebar_art);
        local.font_family = Some(self.font_family);
        local.harbor_motion = Some(self.harbor_motion);
        // Do not rewrite the receiver's game window dimensions.
        local.window_size = None;
        write_options(&tx, local).map_err(|_| COMMIT)?;
        profiles::set(&tx, "uiSeason", &self.season).map_err(|_| COMMIT)?;
        tx.commit().map_err(|_| COMMIT)?;
        Ok(json!(true))
    }
}

#[cfg(test)]
mod tests;
