use crate::{Game, Manifest, Role, Side, Source, FORMAT, MAX_BYTES, MAX_FILES};
use percent_encoding::percent_decode_str;
use std::collections::HashSet;
use url::Url;

const PATH_ERROR: &str = "В манифесте есть недопустимый путь к моду.";
const SOURCE_ERROR: &str =
    "Для модов допустимы только HTTPS-ссылки на файлы Modrinth или релизы GitHub.";
const BAD_JSON: &str = "Не удалось прочитать манифест. Проверь структуру файла .bhsync.json.";
const TOO_LARGE: &str = "Манифест больше 4 МиБ.";
const CONFLICT: &str = "В манифесте повторяется мод или имя файла.";
const BAD_POLICY: &str = "Проверь правила разрешённых и запрещённых модов.";
const BAD_FILE: &str = "Проверь идентификатор, версию, размер и контрольные суммы мода.";

pub fn parse(input: &[u8]) -> Result<Manifest, String> {
    if input.len() > MAX_BYTES {
        return Err(TOO_LARGE.into());
    }
    let bytes = input.strip_prefix(b"\xef\xbb\xbf").unwrap_or(input);
    let mut m: Manifest = serde_json::from_slice(bytes).map_err(|_| BAD_JSON)?;
    validate_fields(&m)?;
    for file in &mut m.files {
        file.hashes.sha512.make_ascii_lowercase();
        file.hashes.sha1.make_ascii_lowercase();
    }
    for banned in &mut m.forbidden {
        banned.sha512.make_ascii_lowercase();
    }
    Ok(m)
}

fn control(c: char) -> bool {
    c.is_control()
        || matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}' | '\u{200e}' | '\u{200f}' | '\u{feff}')
}

fn safe_part(part: &str) -> bool {
    if part.is_empty()
        || part.len() > 255
        || part.ends_with(['.', ' '])
        || part
            .chars()
            .any(|c| control(c) || "<>:\"/\\|?*".contains(c))
    {
        return false;
    }
    let stem = part
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end()
        .to_ascii_uppercase();
    let port = stem
        .strip_prefix("COM")
        .or_else(|| stem.strip_prefix("LPT"));
    !(matches!(
        stem.as_str(),
        "CON" | "NUL" | "PRN" | "AUX" | "CLOCK$" | "CONIN$" | "CONOUT$"
    ) || port.is_some_and(|p| p.chars().count() == 1 && "0123456789¹²³".contains(p))
        || stem.len() <= 8
            && stem.rsplit_once('~').is_some_and(|(_, digits)| {
                !digits.is_empty() && digits.bytes().all(|n| n.is_ascii_digit())
            }))
}

fn archive_name(name: &str) -> bool {
    name.rsplit_once('.').is_some_and(|(stem, ext)| {
        !stem.trim_matches([' ', '.']).is_empty()
            && (ext.eq_ignore_ascii_case("jar") || ext.eq_ignore_ascii_case("zip"))
    })
}

/// Only enabled paths under mods/ can be shared. Validate against Windows
/// device and short names even if the manifest was generated on another OS.
pub fn valid_path(path: &str) -> bool {
    path.starts_with("mods/")
        && path.len() <= 1024
        && path.chars().count() <= 512
        && path.split('/').count() <= 24
        && path.split('/').all(safe_part)
        && path.rsplit('/').next().is_some_and(archive_name)
}

pub fn validate_path(path: &str) -> Result<(), String> {
    if valid_path(path) {
        Ok(())
    } else {
        Err(PATH_ERROR.into())
    }
}

fn id(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 128
        && value
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-_.$+".contains(&c))
}

fn hash(value: &str, len: usize) -> bool {
    value.len() == len && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn valid_game(game: &Game) -> bool {
    let v = &game.loader_version;
    matches!(game.loader.as_str(), "forge" | "neoforge" | "fabric")
        && !game.minecraft.trim().is_empty()
        && game.minecraft.len() <= 150
        && game
            .minecraft
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._+ -".contains(&c))
        && (v.is_empty()
            || (v.len() <= 150
                && !v.contains("..")
                && v.as_bytes()[0].is_ascii_alphanumeric()
                && v.bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"._+-".contains(&c))))
}

// Validate original segments before URL parsing can remove dot segments,
// decode spaces or rewrite a backslash into a forward slash.
fn release_source(source: &Source) -> bool {
    let input = source.url.as_str();
    if input.len() > 4096
        || input
            .chars()
            .any(|c| c.is_whitespace() || control(c) || matches!(c, '\\' | '?' | '#'))
    {
        return false;
    }
    let Some((authority, path)) = input
        .strip_prefix("https://")
        .and_then(|s| s.split_once('/'))
    else {
        return false;
    };
    if authority.contains('@') || authority.contains('%') || authority.ends_with(':') {
        return false;
    }
    let Ok(url) = Url::parse(input) else {
        return false;
    };
    if url.scheme() != "https"
        || url.port().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return false;
    }
    let pieces: Vec<_> = path.split('/').collect();
    if pieces.iter().any(|raw| {
        let Ok(value) = percent_decode_str(raw).decode_utf8() else {
            return true;
        };
        value.is_empty()
            || matches!(value.as_ref(), "." | "..")
            || value
                .chars()
                .any(|c| control(c) || matches!(c, '/' | '\\' | '%'))
    }) || !pieces.last().is_some_and(|name| archive_name(name))
    {
        return false;
    }
    let tag = source.version_id.as_str();
    match (source.kind.as_str(), url.host_str(), pieces.as_slice()) {
        ("modrinth", Some("cdn.modrinth.com"), ["data", project, "versions", version, _]) => {
            id(project) && id(version) && (tag.is_empty() || *version == tag)
        }
        ("github", Some("github.com"), [org, repo, "releases", "download", _, _]) => {
            id(org) && id(repo) && (tag.is_empty() || id(tag))
        }
        _ => false,
    }
}

/// Validate the initial download location. The HTTP transport also checks
/// every redirect and pins byte count and hash before publishing anything.
pub fn validate_source(source: &Source) -> Result<(), String> {
    if release_source(source) {
        Ok(())
    } else {
        Err(SOURCE_ERROR.into())
    }
}

pub fn validate(m: &Manifest) -> Result<(), String> {
    validate_fields(m)?;
    if serde_json::to_vec(m).map_err(|_| BAD_JSON)?.len() > MAX_BYTES {
        return Err(TOO_LARGE.into());
    }
    Ok(())
}

pub(crate) fn validate_fields(m: &Manifest) -> Result<(), String> {
    if m.format != FORMAT || m.format_version != 1 {
        return Err("Нужен манифест BlockHarbor Sync версии 1.".into());
    }
    if !valid_game(&m.game) {
        return Err("Проверь версию Minecraft и загрузчик в манифесте.".into());
    }
    if m.files.len() > MAX_FILES {
        return Err("В манифесте больше 2000 файлов.".into());
    }
    if !matches!(
        m.policy.extra_mods.as_str(),
        "warn-unless-client-only" | "strict"
    ) || m.forbidden.len() > MAX_FILES
        || m.policy.allowed_client_mods.len() > MAX_FILES
        || !m.policy.allowed_client_mods.iter().all(|s| id(s))
    {
        return Err(BAD_POLICY.into());
    }
    let mut bans = HashSet::new();
    let mut blocked_hashes = HashSet::new();
    for ban in &m.forbidden {
        match (ban.mod_id.is_empty(), ban.sha512.is_empty()) {
            (false, true) if id(&ban.mod_id) => {
                bans.insert(ban.mod_id.to_ascii_lowercase());
            }
            (true, false) if hash(&ban.sha512, 128) => {
                blocked_hashes.insert(ban.sha512.to_ascii_lowercase());
            }
            _ => return Err(BAD_POLICY.into()),
        }
    }

    let mut ids = HashSet::new();
    let mut hashes = HashSet::new();
    let mut paths = Vec::new();
    let nfc = icu_normalizer::ComposingNormalizer::new_nfc();
    for f in &m.files {
        validate_path(&f.path)?;
        if !id(&f.mod_id)
            || f.version.trim().is_empty()
            || f.version.len() > 512
            || f.version
                .chars()
                .any(|c| control(c) || matches!(c, '/' | '\\'))
            || !(1..=256 * 1024 * 1024).contains(&f.size)
            || !hash(&f.hashes.sha512, 128)
            || !(f.hashes.sha1.is_empty() || hash(&f.hashes.sha1, 40))
            || f.sources.len() > 8
        {
            return Err(BAD_FILE.into());
        }
        let mod_id = f.mod_id.to_ascii_lowercase();
        let sha = f.hashes.sha512.to_ascii_lowercase();
        if f.role == Role::Required
            && f.side != Side::Server
            && (bans.contains(&mod_id) || blocked_hashes.contains(&sha))
        {
            return Err("Один и тот же мод указан как обязательный и запрещённый.".into());
        }
        if !ids.insert(mod_id) || !hashes.insert(sha) {
            return Err(CONFLICT.into());
        }
        for source in &f.sources {
            validate_source(source)?;
        }
        paths.push((
            nfc.normalize(&f.path).to_uppercase().to_lowercase(),
            &f.path,
        ));
    }
    // Sort by components so file/directory conflicts are adjacent, even in
    // the presence of unrelated files sharing only a partial name prefix.
    paths.sort_unstable_by(|a, b| a.0.split('/').cmp(b.0.split('/')));
    for pair in paths.windows(2) {
        let (left, a) = &pair[0];
        let (right, b) = &pair[1];
        let shared = left
            .split('/')
            .zip(right.split('/'))
            .take_while(|(l, r)| l == r)
            .count();
        if left == right
            || right
                .strip_prefix(left)
                .is_some_and(|tail| tail.starts_with('/'))
            || !a.split('/').take(shared).eq(b.split('/').take(shared))
        {
            return Err(CONFLICT.into());
        }
    }
    Ok(())
}
