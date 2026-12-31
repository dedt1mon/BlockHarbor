//! The bundled example and the optional local replacement share one schema.
//! Untrusted files may select pairs and version bounds, never UI copy or actions.
use crate::{ensure_real, linked, profiles::one_link};
use serde::Deserialize;
use std::{
    collections::BTreeSet,
    fs::{self, File},
    io::{ErrorKind, Read},
    path::Path,
    sync::LazyLock,
};

const MAX_BYTES: u64 = 64 * 1024;
const MAX_RULES: usize = 128;
// Indium's published compatibility note (Sodium >=0.6 implements FRAPI),
// and primary descriptors from Modrinth versions 4ew9whL8, HG1UaV1y,
// UTbfe5d1, VKligEsm, npJ9iftz, J7b96IEd, OihdIimA, P6SEPTir and s5eFLITc.
const EXAMPLE: &[u8] = include_bytes!("../../../../docs/conflicts.json");
pub(super) static BUILTIN: LazyLock<Config> =
    LazyLock::new(|| parse(EXAMPLE).expect("invalid bundled conflict rules"));

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Config {
    schema: u32,
    pub rules: Vec<Rule>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
pub(super) struct Rule {
    pub left: String,
    pub right: String,
    pub loaders: Vec<String>,
    pub minecraft: String,
    pub left_version: String,
    pub right_version: String,
    pub reason: Reason,
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
pub(super) enum Reason {
    Renderer,
    Lighting,
    Shaders,
    Other,
}

impl Reason {
    pub fn code(&self) -> &'static str {
        match self {
            Self::Renderer => "renderer",
            Self::Lighting => "lighting",
            Self::Shaders => "shaders",
            Self::Other => "other",
        }
    }

    pub fn title(&self) -> &'static str {
        match self {
            Self::Renderer => "Возможен конфликт модов рендеринга",
            Self::Lighting => "Возможен конфликт модов освещения",
            Self::Shaders => "Возможен конфликт при работе с шейдерами",
            Self::Other => "Возможен конфликт модов",
        }
    }
}

fn valid_id(id: &str) -> bool {
    (2..=64).contains(&id.len())
        && id.as_bytes()[0].is_ascii_lowercase()
        && id
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"-_".contains(&b))
}

// Keep the rule language narrower than the loader predicates in jar::matches.
// Each term is a numeric release with an optional comparison operator.
fn bound(term: &str) -> Option<(&str, [u64; 12])> {
    let op = ["<=", ">=", "<", ">", "="]
        .into_iter()
        .find(|op| term.starts_with(op))
        .unwrap_or("");
    let mut parts = [0; 12];
    for (n, part) in term[op.len()..].split('.').enumerate() {
        if !part.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        *parts.get_mut(n)? = part.parse().ok()?;
    }
    Some((op, parts))
}

fn valid_range(range: &str) -> bool {
    if range.len() > 64 {
        return false;
    }
    let Some((lo, hi)) = range.split_once(' ') else {
        return range == "*" || bound(range).is_some();
    };
    match (bound(lo), bound(hi)) {
        (Some((">=", a)), Some(("<=", b))) => a <= b,
        (Some((">" | ">=", a)), Some(("<" | "<=", b))) => a < b,
        _ => false,
    }
}

pub(super) fn parse(bytes: &[u8]) -> Option<Config> {
    if bytes.len() > MAX_BYTES as usize {
        return None;
    }
    let data = bytes.strip_prefix(&[0xEF, 0xBB, 0xBF]).unwrap_or(bytes);
    // Serde also accepts positional arrays for structs and objects for unit
    // enum variants. Require the documented object form and string reason.
    // Deserialize directly from bytes below to keep duplicate-key checks.
    let shape: serde_json::Value = serde_json::from_slice(data).ok()?;
    let rules = shape.get("rules")?.as_array()?;
    if !(1..=MAX_RULES).contains(&rules.len())
        || rules
            .iter()
            .any(|r| r.get("reason").is_none_or(|v| !v.is_string()))
    {
        return None;
    }
    let config: Config = serde_json::from_slice(data).ok()?;
    if config.schema != 1 {
        return None;
    }
    let mut seen = BTreeSet::new();
    for rule in &config.rules {
        if !valid_id(&rule.left)
            || !valid_id(&rule.right)
            || rule.left == rule.right
            || !(1..=4).contains(&rule.loaders.len())
            || !valid_range(&rule.minecraft)
            || !valid_range(&rule.left_version)
            || !valid_range(&rule.right_version)
        {
            return None;
        }
        let pair = if rule.left < rule.right {
            (&rule.left, &rule.right)
        } else {
            (&rule.right, &rule.left)
        };
        for loader in &rule.loaders {
            if !matches!(loader.as_str(), "forge" | "neoforge" | "fabric" | "quilt")
                || !seen.insert((pair, loader))
            {
                return None;
            }
        }
    }
    Some(config)
}

pub(super) fn load(data: &Path) -> Result<Option<Config>, ()> {
    let path = data.join("diagnostics").join("conflicts.json");
    ensure_real(&path).map_err(|_| ())?;
    let meta = match fs::symlink_metadata(&path) {
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Ok(meta) if meta.is_file() && !linked(&meta) && meta.len() <= MAX_BYTES => meta,
        _ => return Err(()),
    };
    let mut options = File::options();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::{
            FILE_FLAG_OPEN_REPARSE_POINT, FILE_SHARE_READ,
        };
        options
            .share_mode(FILE_SHARE_READ)
            .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    let file = options.open(&path).map_err(|_| ())?;
    let opened = file.metadata().map_err(|_| ())?;
    if !opened.is_file()
        || linked(&opened)
        || opened.len() != meta.len()
        || !one_link(&path, &opened)
    {
        return Err(());
    }
    let mut bytes = Vec::new();
    (&file)
        .take(MAX_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| ())?;
    ensure_real(&path).map_err(|_| ())?;
    let after = file.metadata().map_err(|_| ())?;
    if bytes.len() as u64 != opened.len()
        || opened.len() != after.len()
        || opened.modified().ok() != after.modified().ok()
        || !one_link(&path, &after)
    {
        return Err(());
    }
    parse(&bytes).map(Some).ok_or(())
}
