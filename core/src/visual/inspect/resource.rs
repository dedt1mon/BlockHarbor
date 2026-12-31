//! Interpret resource format independently of the data format. Versions
//! after 1.21.8 can specify inclusive major/minor bounds in pack.mcmeta.
use super::Info;
use crate::worlds::datapacks::metadata::{bound, number, supported, Unique};
use crate::Result;
use serde_json::Value;

type Version = (u32, u32);
const MODERN: u32 = 65;
const META: &str =
    "В корне ресурс-пака нужен корректный pack.mcmeta с разделом pack и без повторяющихся полей.";
const DESCRIPTION: &str = "В pack.mcmeta нет читаемого описания pack.description.";
const FORMATS: &str = "Проверь pack_format и диапазоны совместимости в pack.mcmeta.";

// Explicit releases only. The client JAR's version.json uses
// pack_version.resource or resource_major/resource_minor in modern versions.
pub(crate) fn target(game: &str) -> Option<Version> {
    Some(match game {
        "1.6.1" | "1.6.2" | "1.6.4" | "1.7.2" | "1.7.3" | "1.7.4" | "1.7.5" | "1.7.6" | "1.7.7"
        | "1.7.8" | "1.7.9" | "1.7.10" | "1.8" | "1.8.1" | "1.8.2" | "1.8.3" | "1.8.4"
        | "1.8.5" | "1.8.6" | "1.8.7" | "1.8.8" | "1.8.9" => (1, 0),
        "1.9" | "1.9.1" | "1.9.2" | "1.9.3" | "1.9.4" | "1.10" | "1.10.1" | "1.10.2" => (2, 0),
        "1.11" | "1.11.1" | "1.11.2" | "1.12" | "1.12.1" | "1.12.2" => (3, 0),
        "1.13" | "1.13.1" | "1.13.2" | "1.14" | "1.14.1" | "1.14.2" | "1.14.3" | "1.14.4" => (4, 0),
        "1.15" | "1.15.1" | "1.15.2" | "1.16" | "1.16.1" => (5, 0),
        "1.16.2" | "1.16.3" | "1.16.4" | "1.16.5" => (6, 0),
        "1.17" | "1.17.1" => (7, 0),
        "1.18" | "1.18.1" | "1.18.2" => (8, 0),
        "1.19" | "1.19.1" | "1.19.2" => (9, 0),
        "1.19.3" => (12, 0),
        "1.19.4" => (13, 0),
        "1.20" | "1.20.1" => (15, 0),
        "1.20.2" => (18, 0),
        "1.20.3" | "1.20.4" => (22, 0),
        "1.20.5" | "1.20.6" => (32, 0),
        "1.21" | "1.21.1" => (34, 0),
        "1.21.2" | "1.21.3" => (42, 0),
        "1.21.4" => (46, 0),
        "1.21.5" => (55, 0),
        "1.21.6" => (63, 0),
        "1.21.7" | "1.21.8" => (64, 0),
        "1.21.9" | "1.21.10" => (69, 0),
        "1.21.11" => (75, 0),
        "26.1" | "26.1.1" | "26.1.2" => (84, 0),
        "26.2" => (88, 0),
        "26.3" => (97, 1),
        "26.4" | "26.4.1" => (104, 0),
        _ => return None,
    })
}

fn label((major, minor): Version) -> String {
    match minor {
        0 if major < MODERN => major.to_string(),
        n if n == i32::MAX as u32 => format!("{major}.*"),
        _ => format!("{major}.{minor}"),
    }
}

// Flatten text components into strings for textContent. Do not fetch
// translations, resolve selectors or carry click/hover/formatting events.
fn component(value: &Value, depth: usize, text: &mut String) -> Result<()> {
    if depth > 16 {
        return Err(DESCRIPTION.into());
    }
    if text.len() >= 4096 {
        return Ok(());
    }
    match value {
        Value::String(s) => text.extend(s.chars().take(4096)),
        Value::Array(values) if !values.is_empty() => {
            for v in values {
                component(v, depth + 1, text)?;
            }
        }
        Value::Object(o) => {
            if let Some(content) = o
                .get("text")
                .or_else(|| o.get("fallback"))
                .or_else(|| o.get("translate"))
            {
                component(content, depth + 1, text)?;
            } else if !["extra", "selector", "nbt", "keybind", "score"]
                .iter()
                .any(|k| o.contains_key(*k))
            {
                return Err(DESCRIPTION.into());
            }
            if let Some(extra) = o.get("extra").and_then(Value::as_array) {
                for v in extra {
                    component(v, depth + 1, text)?;
                }
            }
        }
        _ => return Err(DESCRIPTION.into()),
    }
    Ok(())
}

fn description(v: &Value) -> Result<String> {
    let mut buffer = String::new();
    component(v, 0, &mut buffer)?;
    let mut chars = buffer.chars().peekable();
    let mut text = String::new();
    while let Some(c) = chars.next() {
        if c == '§'
            && chars
                .peek()
                .is_some_and(|x| "0123456789abcdefklmnorx".contains(x.to_ascii_lowercase()))
        {
            chars.next();
            continue;
        }
        if (!c.is_control() || matches!(c, '\n' | '\t'))
            && !matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}')
        {
            text.push(c);
        }
    }
    Ok(text.trim().chars().take(700).collect())
}

pub(super) fn parse(raw: &[u8], game: &str) -> Result<Info> {
    let raw = raw.strip_prefix(&[0xef, 0xbb, 0xbf]).unwrap_or(raw);
    let Unique(doc) = serde_json::from_slice(raw).map_err(|_| META)?;
    let pack = doc.get("pack").and_then(Value::as_object).ok_or(META)?;
    let text = description(pack.get("description").ok_or(DESCRIPTION)?)?;
    let single = pack
        .get("pack_format")
        .map(|v| number(v).filter(|n| *n > 0).ok_or(FORMATS))
        .transpose()?;
    let range = pack.get("supported_formats").map(supported).transpose()?;
    let modern = match (pack.get("min_format"), pack.get("max_format")) {
        (None, None) => None,
        (Some(lo), Some(hi)) => {
            let pair = (bound(lo, false)?, bound(hi, true)?);
            if pair.0 .0 == 0 || pair.0 > pair.1 {
                return Err(FORMATS.into());
            }
            Some(pair)
        }
        _ => return Err(FORMATS.into()),
    };
    if single.is_none() && modern.is_none() {
        return Err(FORMATS.into());
    }
    let mut warnings = vec![];
    if let Some((lo, hi)) = range {
        if lo > hi || single.is_none() {
            return Err(FORMATS.into());
        }
        if single.is_some_and(|n| !(lo..=hi).contains(&n)) {
            warnings.push("Поле pack_format выходит за пределы supported_formats. Игра может проигнорировать диапазон.".into());
        }
    }
    let target = target(game);
    let want_modern = target.is_none_or(|t| t.0 >= MODERN);
    let (lo, hi) = if let Some(bounds) = modern.filter(|_| want_modern || single.is_none()) {
        if bounds.0 .0 < MODERN && (range.is_none() || single.is_none()) {
            warnings.push(
                "Для заявленных старых версий в pack.mcmeta нужны pack_format и supported_formats."
                    .into(),
            );
        }
        if bounds.0 .0 >= MODERN && range.is_some() {
            warnings.push(
                "В этом формате Minecraft может отклонить устаревшее поле supported_formats."
                    .into(),
            );
        }
        if !want_modern {
            warnings.push(format!(
                "Minecraft {game} не читает новый формат без pack_format."
            ));
        }
        bounds
    } else {
        let n = single.ok_or(FORMATS)?;
        let (lo, hi) = if target.is_none_or(|v| v.0 >= 18) {
            range.unwrap_or((n, n))
        } else {
            (n, n)
        };
        if want_modern && target.is_some() {
            warnings.push(format!("Для Minecraft {game} не указаны поля min_format и max_format. Пак может не загрузиться."));
        }
        ((lo, 0), (hi, 0))
    };
    let format = if lo == hi {
        label(lo)
    } else if lo.0 == hi.0 && lo.1 == 0 && hi.1 == i32::MAX as u32 {
        label(hi)
    } else {
        format!("{}–{}", label(lo), label(hi))
    };
    match target {
        Some(needed) if !(lo..=hi).contains(&needed) => {
            warnings.push(format!(
                "Ресурс-пак рассчитан на формат {format}. Для Minecraft {game} нужен формат {}. Часть ресурсов может не работать.",
                label(needed)
            ));
        }
        None => warnings.push(format!(
            "Совместимость ресурс-пака с Minecraft {game} не проверена."
        )),
        _ => {}
    }
    Ok(Info {
        description: text,
        format,
        warnings,
        icon: None,
    })
}
