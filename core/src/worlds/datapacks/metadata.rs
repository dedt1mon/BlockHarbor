//! Use the declared **data** format, never the resource pack format. Legacy
//! games read pack_format, 1.20.2–1.21.8 may also read supported_formats,
//! and modern versions use inclusive major/minor bounds.
use crate::Result;
use serde::de::{Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::Value;
use std::collections::BTreeSet;
use std::fmt;

const INVALID: &str = "В корне ZIP нужен корректный файл pack.mcmeta без повторяющихся полей.";
const DESCRIPTION: &str =
    "В pack.mcmeta нужно читаемое описание pack.description без интерактивных событий.";
const LEGACY: &str = "Проверь pack_format и диапазон supported_formats в pack.mcmeta.";
const MODERN: &str = "Нужны корректные границы min_format и max_format в pack.mcmeta.";

type Version = (u32, u32);

// BlockHarbor 3.x's release table, extended using version.json/pack_version
// inside the respective official client JARs. Do not extrapolate snapshots.
fn target(version: &str) -> Option<Version> {
    Some(match version {
        "1.13" | "1.13.1" | "1.13.2" | "1.14" | "1.14.1" | "1.14.2" | "1.14.3" | "1.14.4" => (4, 0),
        "1.15" | "1.15.1" | "1.15.2" | "1.16" | "1.16.1" => (5, 0),
        "1.16.2" | "1.16.3" | "1.16.4" | "1.16.5" => (6, 0),
        "1.17" | "1.17.1" => (7, 0),
        "1.18" | "1.18.1" => (8, 0),
        "1.18.2" => (9, 0),
        "1.19" | "1.19.1" | "1.19.2" | "1.19.3" => (10, 0),
        "1.19.4" => (12, 0),
        "1.20" | "1.20.1" => (15, 0),
        "1.20.2" => (18, 0),
        "1.20.3" | "1.20.4" => (26, 0),
        "1.20.5" | "1.20.6" => (41, 0),
        "1.21" | "1.21.1" => (48, 0),
        "1.21.2" | "1.21.3" => (57, 0),
        "1.21.4" => (61, 0),
        "1.21.5" => (71, 0),
        "1.21.6" => (80, 0),
        "1.21.7" | "1.21.8" => (81, 0),
        "1.21.9" | "1.21.10" => (88, 0),
        "1.21.11" => (94, 1),
        "26.1" | "26.1.1" | "26.1.2" => (101, 1),
        "26.2" => (107, 1),
        "26.3" => (121, 0),
        "26.4" | "26.4.1" => (129, 0),
        _ => return None,
    })
}

// serde_json::Value normally discards duplicate keys. Two parsers could
// consequently disagree about a pack's declared format. Reject them instead.
pub(crate) struct Unique(pub(crate) Value);
impl<'de> Deserialize<'de> for Unique {
    fn deserialize<D: Deserializer<'de>>(d: D) -> std::result::Result<Self, D::Error> {
        d.deserialize_any(UniqueVisitor).map(Unique)
    }
}
struct UniqueVisitor;
impl<'de> Visitor<'de> for UniqueVisitor {
    type Value = Value;
    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("valid JSON")
    }
    fn visit_map<A: MapAccess<'de>>(self, mut a: A) -> std::result::Result<Value, A::Error> {
        let mut map = serde_json::Map::new();
        while let Some(key) = a.next_key::<String>()? {
            if map.contains_key(&key) {
                return Err(serde::de::Error::custom("duplicate"));
            }
            map.insert(key, a.next_value::<Unique>()?.0);
        }
        Ok(Value::Object(map))
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut a: A) -> std::result::Result<Value, A::Error> {
        let mut items = Vec::new();
        while let Some(Unique(v)) = a.next_element::<Unique>()? {
            items.push(v)
        }
        Ok(Value::Array(items))
    }
    fn visit_str<E>(self, v: &str) -> std::result::Result<Value, E> {
        Ok(v.into())
    }
    fn visit_u64<E>(self, v: u64) -> std::result::Result<Value, E> {
        Ok(v.into())
    }
    fn visit_i64<E>(self, v: i64) -> std::result::Result<Value, E> {
        Ok(v.into())
    }
    fn visit_f64<E>(self, v: f64) -> std::result::Result<Value, E> {
        Ok(v.into())
    }
    fn visit_bool<E>(self, v: bool) -> std::result::Result<Value, E> {
        Ok(v.into())
    }
    fn visit_unit<E>(self) -> std::result::Result<Value, E> {
        Ok(Value::Null)
    }
}

pub(crate) fn number(val: &Value) -> Option<u32> {
    val.as_u64()
        .filter(|n| *n <= i32::MAX as u64)
        .map(|n| n as u32)
}
pub(crate) fn supported(val: &Value) -> Result<(u32, u32)> {
    if let Some(n) = number(val) {
        return Ok((n, n));
    }
    let pair = match val {
        Value::Array(a) if a.len() == 2 => (&a[0], &a[1]),
        Value::Object(o) if o.len() == 2 => (&val["min_inclusive"], &val["max_inclusive"]),
        _ => return Err(LEGACY.into()),
    };
    Ok((number(pair.0).ok_or(LEGACY)?, number(pair.1).ok_or(LEGACY)?))
}
pub(crate) fn bound(val: &Value, upper: bool) -> Result<Version> {
    let default_minor = if upper { i32::MAX as u32 } else { 0 };
    match val {
        Value::Array(v) if v.len() == 1 => Ok((number(&v[0]).ok_or(MODERN)?, default_minor)),
        Value::Array(v) if v.len() == 2 => {
            Ok((number(&v[0]).ok_or(MODERN)?, number(&v[1]).ok_or(MODERN)?))
        }
        _ => Ok((number(val).ok_or(MODERN)?, default_minor)),
    }
}
fn label(v: Version) -> String {
    match v {
        (n, 0) if n < 82 => n.to_string(),
        (major, n) if n == i32::MAX as u32 => format!("{major}.*"),
        (major, minor) => format!("{major}.{minor}"),
    }
}

fn description(v: &Value, depth: u8, text: &mut String) -> Result<()> {
    if depth > 16 {
        return Err(DESCRIPTION.into());
    }
    match v {
        Value::String(s) if s.chars().count() <= 32768 => {
            if text.len() < 4096 {
                text.push_str(s)
            }
        }
        Value::Array(items) if (1..=256).contains(&items.len()) => {
            for item in items {
                description(item, depth + 1, text)?;
            }
        }
        Value::Object(obj) if obj.len() <= 32 => {
            if ["clickEvent", "hoverEvent", "click_event", "hover_event"]
                .iter()
                .any(|k| obj.contains_key(*k))
                || [
                    "bold",
                    "italic",
                    "strikethrough",
                    "obfuscated",
                    "underlined",
                    "interpret",
                ]
                .iter()
                .any(|k| obj.get(*k).is_some_and(|x| !x.is_boolean()))
                || ["color", "font", "fallback", "insertion"]
                    .iter()
                    .any(|k| obj.get(*k).is_some_and(|x| !x.is_string()))
            {
                return Err(DESCRIPTION.into());
            }
            let mut keys = ["text", "translate", "keybind", "selector", "nbt", "score"]
                .into_iter()
                .filter(|k| obj.contains_key(*k));
            let key = keys.next().ok_or(DESCRIPTION)?;
            if keys.next().is_some() {
                return Err(DESCRIPTION.into());
            }
            if key == "score" {
                if !v["score"]["name"].is_string() || !v["score"]["objective"].is_string() {
                    return Err(DESCRIPTION.into());
                }
            } else {
                if !v[key].is_string() {
                    return Err(DESCRIPTION.into());
                }
                if key == "nbt"
                    && ["block", "entity", "storage"]
                        .into_iter()
                        .filter(|&k| v[k].is_string())
                        .count()
                        != 1
                {
                    return Err(DESCRIPTION.into());
                }
                if matches!(key, "text" | "translate") {
                    description(&v[key], depth + 1, text)?;
                }
            }
            for key in ["extra", "with"] {
                if let Some(items) = obj.get(key) {
                    let seq = items.as_array().ok_or(DESCRIPTION)?;
                    if seq.is_empty() && key == "with" {
                        continue;
                    }
                    description(items, depth + 1, text)?;
                }
            }
        }
        _ => return Err(DESCRIPTION.into()),
    }
    Ok(())
}

pub(super) struct Metadata {
    pub description: String,
    pub format: String,
    pub overlays: BTreeSet<String>,
}

pub(super) fn parse(raw: &[u8], game: &str) -> Result<Metadata> {
    let raw = raw.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(raw);
    let Unique(doc) = serde_json::from_slice(raw).map_err(|_| INVALID)?;
    let pack = doc.get("pack").and_then(Value::as_object).ok_or(INVALID)?;
    let mut text = String::new();
    description(pack.get("description").ok_or(DESCRIPTION)?, 0, &mut text)?;
    let text = text
        .chars()
        .filter(|c| !c.is_control() || matches!(c, '\n' | '\t'))
        .take(1000)
        .collect();
    let single = pack
        .get("pack_format")
        .map(|v| number(v).filter(|n| *n > 0).ok_or(LEGACY))
        .transpose()?;
    let range = pack.get("supported_formats").map(supported).transpose()?;
    if let Some((lo, hi)) = range {
        if single.is_none_or(|v| !(lo..=hi).contains(&v)) {
            return Err(LEGACY.into());
        }
    }
    let modern = match (pack.get("min_format"), pack.get("max_format")) {
        (None, None) => None,
        (Some(lo), Some(hi)) => {
            let pair = (bound(lo, false)?, bound(hi, true)?);
            if pair.0 > pair.1 {
                return Err(MODERN.into());
            }
            Some(pair)
        }
        _ => return Err(MODERN.into()),
    };
    let target = target(game).ok_or_else(|| {
        format!("Для Minecraft {game} формат датапаков не подтверждён. Установка недоступна.")
    })?;
    let (lo, hi) = if target.0 >= 82 {
        let bounds = modern.ok_or_else(|| {
            format!("Для Minecraft {game} нужны min_format и max_format в pack.mcmeta.")
        })?;
        if bounds.0 .0 < 82 && (single.is_none() || range.is_none()) {
            return Err(
                "Для поддержки старых версий нужны pack_format и supported_formats.".into(),
            );
        }
        if bounds.0 .0 >= 82 && range.is_some() {
            return Err(
                "Если min_format не ниже 82, убери supported_formats из pack.mcmeta.".into(),
            );
        }
        bounds
    } else {
        let n = single
            .ok_or_else(|| format!("Для Minecraft {game} нужен pack_format в pack.mcmeta."))?;
        let (lo, hi) = if target.0 >= 18 {
            range.unwrap_or((n, n))
        } else {
            (n, n)
        };
        ((lo, 0), (hi, 0))
    };
    let format = if lo == hi {
        label(lo)
    } else {
        format!("{}–{}", label(lo), label(hi))
    };
    if !(lo..=hi).contains(&target) {
        return Err(format!(
            "Датапак рассчитан на формат {format}. Для Minecraft {game} нужен формат {}.",
            label(target)
        ));
    }
    // A data/ directory inside an arbitrary wrapper, assets, or a second
    // nested pack is not visible to Minecraft. Only count declared overlays.
    let overlays = doc["overlays"]["entries"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|entry| entry["directory"].as_str().map(str::to_owned))
        .collect();
    Ok(Metadata {
        description: text,
        format,
        overlays,
    })
}
