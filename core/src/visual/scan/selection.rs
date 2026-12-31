//! Read local choices only. Never return arbitrary options, paths, or
//! metadata from the game configuration to the WebView.
use crate::{ensure_real, profiles, safe_part};
use std::collections::BTreeSet;
use std::fs::File;
use std::io::Read;
use std::path::Path;

fn config(path: &Path) -> Option<String> {
    ensure_real(path).ok()?;
    let meta = std::fs::symlink_metadata(path).ok()?;
    const MAX: u64 = 1024 * 1024;
    if !meta.is_file() || meta.len() > MAX || !profiles::one_link(path, &meta) {
        return None;
    }
    let mut raw = vec![];
    File::open(path)
        .ok()?
        .take(MAX + 1)
        .read_to_end(&mut raw)
        .ok()?;
    if raw.len() > MAX as usize {
        return None;
    }
    Some(
        String::from_utf8(raw)
            .unwrap_or_else(|e| e.into_bytes().into_iter().map(char::from).collect()),
    )
}

pub(super) fn resources(root: &Path) -> BTreeSet<String> {
    let Some(text) = config(&root.join("options.txt")) else {
        return BTreeSet::new();
    };
    text.trim_start_matches('\u{feff}')
        .lines()
        .rev()
        .find_map(|line| line.strip_prefix("resourcePacks:"))
        .and_then(|json| serde_json::from_str::<Vec<String>>(json).ok())
        .unwrap_or_default()
        .into_iter()
        .filter_map(|s| {
            let name = s.strip_prefix("file/").unwrap_or(&s);
            (s != "vanilla" && safe_part(name)).then(|| name.to_owned())
        })
        .collect()
}

// Java Properties.store writes non-ASCII characters as UTF-16 code units.
// Keep surrogate pairs together, including emoji in local archive names.
fn unescape(raw: &str) -> Option<String> {
    let mut chars = raw.chars();
    let mut text = Vec::<u16>::new();
    while let Some(c) = chars.next() {
        let c = if c == '\\' {
            match chars.next()? {
                'u' => {
                    let mut code = 0;
                    for _ in 0..4 {
                        code = code * 16 + chars.next()?.to_digit(16)? as u16;
                    }
                    text.push(code);
                    continue;
                }
                't' => '\t',
                'n' => '\n',
                'r' => '\r',
                'f' => '\x0c',
                other => other,
            }
        } else {
            c
        };
        text.extend_from_slice(c.encode_utf16(&mut [0u16; 2]));
    }
    String::from_utf16(&text).ok()
}

fn shader_choice(text: &str) -> Option<String> {
    let mut active = true;
    let mut pack = None;
    for line in text.trim_start_matches('\u{feff}').lines() {
        let Some((key, value)) = line.trim_start().split_once(['=', ':', ' ', '\t']) else {
            continue;
        };
        let raw = value
            .trim_start()
            .strip_prefix(['=', ':'])
            .unwrap_or(value)
            .trim_start();
        match key {
            "shaderPack" => {
                pack = unescape(raw).filter(|s| s != "OFF" && s != "(internal)" && safe_part(s))
            }
            "enableShaders" => active = raw.trim().eq_ignore_ascii_case("true"),
            _ => {}
        }
    }
    active.then_some(pack).flatten()
}

pub(super) fn shaders(root: &Path, provider: Option<&str>) -> BTreeSet<String> {
    let path = match provider {
        Some("Iris") => "config/iris.properties",
        Some("Oculus") => "config/oculus.properties",
        Some("OptiFine") => "optionsshaders.txt",
        _ => return BTreeSet::new(),
    };
    config(&root.join(path))
        .as_deref()
        .and_then(shader_choice)
        .into_iter()
        .collect()
}
