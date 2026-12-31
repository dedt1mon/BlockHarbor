//! Validate the small subset of Steam lobby data used for peer discovery.
//! No command parsing, filesystem paths, server addresses or access tokens.
use super::{HostInfo, Result, VERSION};

pub(super) fn clean(input: &str, fallback: &str) -> String {
    let name: String = input
        .chars()
        .filter(|c| {
            !c.is_control()
                && !matches!(
                    c, '\u{061c}' | '\u{200b}'..='\u{200f}' | '\u{2028}'..='\u{202e}'
                        | '\u{2060}'..='\u{206f}' | '\u{feff}'
                )
        })
        .take(64)
        .collect();
    let value = name.trim();
    if value.is_empty() {
        fallback.into()
    } else {
        value.into()
    }
}

pub(super) fn valid_lobby(id: u64) -> bool {
    // CSteamID::IsLobby checks Chat type and k_EChatInstanceFlagLobby.
    // Also require a nonzero account and a valid Steam universe.
    id as u32 != 0 && (1..=4).contains(&(id >> 56)) && (id >> 52) & 0xf == 8 && id & (1 << 50) != 0
}
pub(super) fn presence(lobby: u64) -> String {
    format!("+connect_lobby {lobby} +bh 1")
}
pub(super) fn parse_presence(value: &str) -> Option<u64> {
    let digits = value
        .strip_prefix("+connect_lobby ")?
        .strip_suffix(" +bh 1")?;
    if !(1..=20).contains(&digits.len())
        || digits.starts_with('0')
        || !digits.bytes().all(|b| b.is_ascii_digit())
    {
        return None;
    }
    digits.parse::<u64>().ok().filter(|n| valid_lobby(*n))
}

pub(super) fn validated(mut info: HostInfo) -> Result<HostInfo> {
    let valid = |text: &str| {
        text.len() <= 150
            && text
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._+- ".contains(&b))
    };
    if !(1..=bh_tunnel::MAX_GUESTS).contains(&info.limit)
        || info.hash.len() != 128
        || !info
            .hash
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        || info.game.minecraft.trim().is_empty()
        || !valid(&info.game.minecraft)
        || !valid(&info.game.loader_version)
        || !matches!(
            info.game.loader.as_str(),
            "vanilla" | "fabric" | "forge" | "neoforge"
        )
    {
        return Err(VERSION.into());
    }
    info.name = clean(&info.name, "BlockHarbor");
    Ok(info)
}

pub(super) fn parse(json: &str) -> Result<HostInfo> {
    if json.len() > 2048 {
        return Err(VERSION.into());
    }
    validated(serde_json::from_str(json).map_err(|_| VERSION)?)
}

// R43 carries a redundant route in the same atomic value as the game.
// Older helpers ignore the field and can still use bh_slot. R42 sessions
// only supply bh_slot; pre-R42 sessions use the original single port.
pub(super) fn routed(info: &HostInfo, slot: &str) -> Result<String> {
    let mut value = serde_json::to_value(info).map_err(|_| VERSION)?;
    value["bhSlot"] = slot.into();
    serde_json::to_string(&value).map_err(|_| VERSION.into())
}

pub(super) fn session(json: &str, legacy: &str) -> Result<(HostInfo, i32)> {
    let info = parse(json)?;
    #[derive(serde::Deserialize)]
    struct Route {
        #[serde(rename = "bhSlot", default)]
        slot: String,
    }
    let row: Route = serde_json::from_str(json).map_err(|_| VERSION)?;
    if !legacy.is_empty() && !row.slot.is_empty() && row.slot != legacy {
        return Err(VERSION.into());
    }
    let raw = if row.slot.is_empty() {
        legacy
    } else {
        &row.slot
    };
    Ok((info, super::session_port(raw)?))
}
