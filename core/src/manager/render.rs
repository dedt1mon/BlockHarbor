//! Per-instance adapters for local profiles: temporary Vanilla resources or
//! the local-only CustomSkinAPI provider of CustomSkinLoader 15.2.
pub(super) mod files;
mod runtime;
mod vanilla;
pub(crate) use runtime::managed;
pub(super) use runtime::{begin, direct_available, provisioned, remove_stale, temporary, Lease};
pub(super) use vanilla::{
    begin as begin_vanilla, legacy_skins, outfit_pixels, prewarm, project, supported as supports_vanilla, Prepared,
};
pub(crate) use vanilla::{clean_seed, private_pack};
const HASH: &str = "043d0828483746391209f948d36bed8d14b86b7aece87dca83e60fec6d802a6c";
#[cfg(test)]
mod tests;

use crate::{disk, ensure_real, profiles::one_link, safe_part, Result};
use bh_skin::{digest, legacy, normalize, valid_nick, Model};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;
use std::sync::Mutex;

const INVALID: &str = "Некорректные данные локального скина.";
const CONFIG: &str = "Для показа скинов нужна отдельная сборка без прежних настроек CustomSkinLoader. Проверь сборку и её файлы.";
const CHANGED: &str =
    "Файлы для показа скинов изменены извне. Посторонние файлы оставлены на месте.";
const PROVIDER: &str = "Сначала установи в эту сборку CustomSkinLoader 15.2 Universal из Modrinth. Включи показ до первого запуска игры с модом.";
const STATE_BYTES: u64 = 256 + 256 * bh_tunnel::MAX_PLAYERS as u64;
const STATE: &str = ".bh/skin-render-v1.json";
const SITE: &str = "CustomSkinLoader/BlockHarbor";
const CONF: &str = "CustomSkinLoader/CustomSkinLoader.json";

// Serializes cleanup, mirror updates and configuration. No callback to Manager.
static LOCK: Mutex<()> = Mutex::new(());

pub(super) struct Texture<'a> {
    pub nick: &'a str,
    pub png: &'a [u8],
    pub cape: Option<&'a [u8]>,
    pub model: Model,
    pub hd_skin: Option<&'a Prepared>,
    pub hd_cape: Option<&'a Prepared>,
}

#[derive(Default, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct State {
    enabled: bool,
    players: Vec<Entry>,
}

#[derive(Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Entry {
    nick: String,
    model: Model,
    hash: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    cape: Option<String>,
}

impl Entry {
    fn json(&self) -> Vec<u8> {
        let model = match self.model {
            Model::Slim => "slim",
            Model::Classic => "default",
        };
        let mut profile =
            json!({"username":self.nick,"skins":{(model):format!("{}.png",self.hash)}});
        if let Some(cape) = &self.cape {
            profile["cape"] = json!(format!("{cape}.png"));
        }
        profile.to_string().into_bytes()
    }

    fn texture(&self) -> String {
        format!("textures/{}.png", self.hash)
    }
    fn profile(&self) -> String {
        format!("{}.json", self.nick)
    }
}

impl State {
    fn load(root: &Path) -> Result<Option<Self>> {
        let Some(raw) = files::read(&root.join(STATE), STATE_BYTES)? else {
            return Ok(None);
        };
        let state: Self = serde_json::from_slice(&raw).map_err(|_| CHANGED)?;
        state.check()?;
        Ok(Some(state))
    }

    fn check(&self) -> Result<()> {
        let mut names = BTreeSet::new();
        if self.players.len() > bh_tunnel::MAX_PLAYERS
            || self.players.iter().any(|e| {
                let invalid_cape = e.cape.as_ref().is_some_and(|s| {
                    s.len() != 64
                        || !s
                            .bytes()
                            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                });
                invalid_cape
                    || !valid_nick(&e.nick)
                    || !safe_part(&e.nick)
                    || !names.insert(e.nick.to_ascii_lowercase())
                    || e.hash.len() != 64
                    || !e
                        .hash
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            })
        {
            return Err(INVALID.into());
        }
        Ok(())
    }

    fn files(&self) -> BTreeMap<String, String> {
        self.players
            .iter()
            .flat_map(|e| {
                [
                    (e.profile(), digest(&e.json())),
                    (e.texture(), e.hash.clone()),
                ]
                .into_iter()
                .chain(
                    e.cape
                        .iter()
                        .map(|sha| (format!("textures/{sha}.png"), sha.clone())),
                )
            })
            .collect()
    }

    fn save(&self, root: &Path) -> Result<()> {
        let path = root.join(STATE);
        let raw = serde_json::to_vec(self).map_err(|_| INVALID)?;
        if files::read(&path, STATE_BYTES)?.is_some() {
            crate::atomic_write(&path, &raw)
        } else {
            files::create(&path, &raw)
        }
    }
}

fn local_config() -> Value {
    json!({
        "version":"15.2","buildNumber":42,
        "loadlist":[{"name":"BlockHarbor","type":"CustomSkinAPI","root":"BlockHarbor/"}],
        "enableTransparentSkin":false,"forceLoadAllTextures":false,"enableCape":false,
        "threadPoolSize":2,"enableLogStdOut":false,"cacheExpiry":1,
        "forceUpdateSkull":false,"enableLocalProfileCache":false,
        "enableCacheAutoClean":false,"forceDisableCache":true
    })
}

pub(super) fn status(root: &Path) -> Result<bool> {
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    Ok(State::load(root)?.is_some_and(|s| s.enabled))
}

/// Called after mod preparation and before spawning the client. A game or
/// modpack may have replaced the local-only provider since the previous run.
pub(super) fn preflight(root: &Path) -> Result<()> {
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let Some(mut state) = State::load(root)?.filter(|s| s.enabled) else {
        return Ok(());
    };
    let checked = files::check_config(root)
        .and_then(|_| files::provider(root))
        .and_then(|_| files::verify_site(root, &state));
    if let Err(e) = checked {
        files::clear(root, &state)?;
        if !state.players.is_empty() {
            state.players.clear();
            state.save(root)?;
        }
        return Err(e);
    }
    Ok(())
}

pub(super) fn configure(root: &Path, enable: bool) -> Result<()> {
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    if enable {
        files::provider(root)?;
    }
    configure_local(root, enable)
}

fn configure_local(root: &Path, enable: bool) -> Result<()> {
    let current = State::load(root)?;
    if enable {
        if current.is_none() {
            // The very first setup is only allowed in a clean instance.
            files::empty(&root.join("CustomSkinLoader"))?;
            State::default().save(root)?;
        }
        if files::read(&root.join(CONF), 8192)?.is_none() {
            files::empty(&root.join("CustomSkinLoader"))?;
            files::create(&root.join(CONF), local_config().to_string().as_bytes())?;
        }
        files::check_config(root)?;
        if let Some(state) = &current {
            files::verify_site(root, state)?;
        }
    }
    let Some(mut state) = State::load(root)? else {
        return Ok(());
    };
    if !enable {
        // Keep the local-only provider in place. Removing its config would
        // implicitly restore the mod's default third-party network providers.
        files::clear(root, &state)?;
        state.players.clear();
    }
    state.enabled = enable;
    state.save(root)
}

pub(super) fn update(root: &Path, players: &[Texture<'_>]) -> Result<()> {
    let _guard = LOCK.lock().unwrap_or_else(|e| e.into_inner());
    refresh(root, players, files::provider)
}

fn refresh(root: &Path, players: &[Texture<'_>], provider: fn(&Path) -> Result<()>) -> Result<()> {
    let Some(mut state) = State::load(root)? else {
        return Ok(());
    };
    if players.is_empty() || !state.enabled {
        if state.players.is_empty() {
            return Ok(());
        }
        files::clear(root, &state)?;
        if state.players.iter().any(|p| p.cape.is_some()) {
            // Restore the recognized pre-R58 configuration after game exit.
            // Never rewrite a provider modified by the user.
            let _ = files::cape_config(root, false);
        }
        state.players.clear();
        return state.save(root);
    }
    if let Err(e) = files::check_config(root).and_then(|_| files::verify_site(root, &state)) {
        files::clear(root, &state)?;
        state.players.clear();
        state.save(root)?;
        return Err(e);
    }
    let mut next = State {
        enabled: true,
        players: vec![],
    };
    if players.len() > bh_tunnel::MAX_PLAYERS {
        return Err(INVALID.into());
    }
    for player in players {
        if player.png.len() > bh_skin::MAX_IMPORT
            || player.cape.is_some_and(|v| v.len() > bh_skin::MAX_IMPORT)
        {
            return Err(INVALID.into());
        }
        next.players.push(Entry {
            nick: player.nick.into(),
            model: player.model,
            hash: digest(player.png),
            cape: player.cape.map(digest),
        });
    }
    next.check()?;
    // The launcher supplies canonical PNGs. Recheck new bytes at this final
    // boundary, but avoid decoding textures on unchanged status polls.
    if state.players != next.players {
        provider(root)?;
        for p in players {
            if p.cape
                .is_some_and(|c| !p.hd_cape.is_some_and(|h| h.provider_bytes(c, None))
                    && (!legacy(c) || normalize(c).as_deref() != Ok(c)))
                || !p.hd_skin.is_some_and(|h| h.provider_bytes(p.png, Some(p.model)))
                    && normalize(p.png).as_deref() != Ok(p.png)
                || legacy(p.png) && p.model != Model::Classic
            {
                return Err(INVALID.into());
            }
        }
    }
    // Only upgrade a recognized, local-only R57 configuration. Do not
    // alter unrelated providers or the default configuration without a cape.
    let has_cape = next.players.iter().any(|p| p.cape.is_some());
    if has_cape || state.players.iter().any(|p| p.cape.is_some()) {
        files::cape_config(root, has_cape)?;
    }
    files::publish(root, &state, &next, players)
}
