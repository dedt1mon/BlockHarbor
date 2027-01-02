//! This is the only bridge between a Steam room and the optional client
//! texture provider. No remote skin is ever imported into the wardrobe.
use super::{hd, render, Manager, Model, Profile, Result, Value, Wardrobe};
use crate::manager::coop::chat::Channel;
use bh_skin::{digest, legacy, normalize_base64, valid_nick};
use serde::Deserialize;
use serde_json::json;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Weak};

#[derive(Deserialize)]
struct Matrix<'a> {
    #[serde(borrow)]
    loaders: Vec<&'a str>,
    #[serde(borrow)]
    game_versions: Vec<&'a str>,
    project_id: &'a str,
    id: &'a str,
}

fn supports(loader: &str, version: &str) -> bool {
    // Exact release metadata from the pinned Modrinth artifact. A modpack,
    // a room and a newer online catalog cannot expand its support matrix.
    static SUPPORTED: std::sync::OnceLock<Option<Matrix<'static>>> = std::sync::OnceLock::new();
    SUPPORTED
        .get_or_init(|| serde_json::from_str(include_str!("skins-b-supported.json")).ok())
        .as_ref()
        .is_some_and(|m| {
            m.project_id == "idMHQ4n2"
                && m.id == "MIqTJrm5"
                && matches!(loader, "forge" | "neoforge" | "fabric")
                && m.loaders.contains(&loader)
                && m.game_versions.contains(&version)
        })
}
pub(super) fn widget(p: &Profile) -> bool {
    p.loader == "vanilla" && super::widget_version(&p.version)
}
pub(in crate::manager) fn mapped_player(p: &Profile) -> bool {
    matches!(p.loader.as_str(), "forge" | "fabric" | "neoforge")
        && matches!(p.version.as_str(), "1.19.3" | "1.19.4" | "1.20" | "1.20.1"
            | "26.1" | "26.1.1" | "26.1.2" | "26.2" | "26.3" | "26.4" | "26.4.1")
        && super::menu_version(p)
}

pub(super) fn allowed(p: &Profile) -> bool {
    supports(&p.loader, &p.version)
}

#[test]
fn pinned_universal_loader_support_excludes_vanilla_and_unknown_clients() {
    for (loader, version) in [
        ("fabric", "1.20.1"),
        ("forge", "1.20.1"),
        ("neoforge", "26.1.2"),
    ] {
        assert!(supports(loader, version));
    }
    assert!(!supports("vanilla", "1.20.1"));
    assert!(!supports("forge", "1.7.10"));
    assert!(!supports("neoforge", "99.1"));
}
struct Local {
    details: hd::Details,
    nick: String,
    png: Arc<[u8]>,
    cape: Option<Arc<[u8]>>,
    hash: String,
    model: Model,
}
impl Local {
    fn texture(&self) -> render::Texture<'_> {
        render::Texture {
            nick: &self.nick,
            png: &self.png,
            hd_skin: self.details.get(0),
            hd_cape: self.details.get(1),
            cape: self.cape.as_deref(),
            model: self.model,
        }
    }
}
#[derive(Deserialize)]
struct Peer<'a> {
    nick: &'a str,
    png: &'a str,
    model: Model,
    hash: &'a str,
    #[serde(borrow)]
    cape: Option<&'a str>,
    #[serde(rename = "capeHash", borrow)]
    cape_hash: Option<&'a str>,
}
// Reuse only byte-for-byte identical, already validated encodings. The
// digest advertised by the sender alone is never sufficient for a cache hit.
// Entries belong to a single room and are discarded when a player leaves.
type Cache = std::collections::HashMap<String, (String, Arc<[u8]>)>;
fn validated(hash: &str, encoded: &str, cache: &mut Cache, old: &mut Cache) -> Result<Arc<[u8]>> {
    if !cache.contains_key(hash) {
        let record = if let Some(hit) = old.remove(hash).filter(|(raw, _)| raw == encoded) {
            hit
        } else {
            let png = normalize_base64(encoded)?;
            if digest(&png) != hash {
                return Err("SKIN_INVALID".into());
            }
            (encoded.to_owned(), Arc::from(png))
        };
        cache.insert(hash.to_owned(), record);
    }
    let (raw, png) = cache.get(hash).ok_or("SKIN_INVALID")?;
    if raw != encoded {
        return Err("SKIN_INVALID".into());
    }
    Ok(Arc::clone(png))
}
fn validate_peers(v: &mut Value, received: bool, old_cache: &mut Cache) -> Result<Vec<Local>> {
    let mut cache = Cache::new();
    let mut list = vec![];
    let Some(peers) = v["peers"].as_array_mut() else {
        old_cache.clear();
        return Ok(list);
    };
    if !received {
        peers.clear();
    }
    if peers.len() > bh_tunnel::MAX_GUESTS as usize {
        return Err("SKIN_INVALID".into());
    }
    for peer in peers {
        let p = Peer::deserialize(&*peer).map_err(|_| "SKIN_INVALID")?;
        if !valid_nick(p.nick) {
            return Err("SKIN_INVALID".into());
        }
        let png = validated(p.hash, p.png, &mut cache, old_cache)?;
        let cape = match (p.cape_hash, p.cape) {
            (None, None) => None,
            (Some(hash), Some(image)) => {
                let texture = validated(hash, image, &mut cache, old_cache)?;
                if !legacy(&texture) {
                    return Err("SKIN_INVALID".into());
                }
                Some(texture)
            }
            _ => return Err("SKIN_INVALID".into()),
        };
        let old = legacy(&png);
        if old && p.model != Model::Classic {
            return Err("SKIN_INVALID".into());
        }
        let keys = [
            hd::Key::remote(&peer["hdSkin"], p.hash),
            p.cape_hash.and_then(|hash| hd::Key::remote(&peer["hdCape"], hash)),
        ];
        list.push(Local {
            details: hd::Details::remote(keys),
            nick: p.nick.into(),
            png,
            cape,
            // A cape may change while the skin, nickname and model stay identical.
            hash: format!("{}:{}", p.hash, p.cape_hash.unwrap_or_default()),
            model: p.model,
        });
        peer["legacy"] = json!(old);
    }
    *old_cache = cache;
    Ok(list)
}

#[derive(Default)]
pub(in crate::manager) struct Projection {
    room: Option<hd::Room>,
    is_widget: bool,
    root: Option<PathBuf>,
    channel: Weak<Channel>,
    nick: String,
    checked: Cache,
    own: Option<Local>,
    receive: bool,
    last: Option<String>,
    applied: bool,
    last_error: Option<String>,
}
impl Projection {
    pub(in crate::manager) fn attached(&self) -> bool {
        self.root.is_some() || self.channel.strong_count() > 0
    }
    fn publish(&self, rows: &[render::Texture<'_>]) -> Result<()> {
        if let Some(channel) = self.channel.upgrade() {
            render::legacy_skins(channel.dir(), rows)
        } else if let Some(root) = &self.root {
            render::project(root, rows)
        } else {
            Ok(())
        }
    }
    pub(in crate::manager) fn new(manager: &Manager, p: &Profile, w: &Wardrobe) -> Self {
        Self::init(manager, p, w, None)
    }
    pub(super) fn room(manager:&Manager, p:&Profile, w:&Wardrobe) -> (Value, Self) {
        let mut display = Self::init(manager, p, w, hd::Room::open());
        let cfg = display.configure(w.sharing());
        (cfg,display)
    }
    pub(in crate::manager) fn configure(&mut self, cfg:Value)->Value {
        match self.room.as_mut() {
            Some(room)=>room.configure(cfg),
            None=>cfg,
        }
    }
    pub(in crate::manager) fn pending_config(&mut self)->Option<Value> {
        self.room.as_mut()?.take_update()
    }
    // The launcher can start a JVM after joining a lobby. Swap only the
    // projection target. Room identity and any in-flight work stay intact.
    pub(in crate::manager) fn attach_to(&mut self, previous:&mut Self) {
        self.room = previous.room.take();
        if self.room.is_some() {
            if previous.own.is_some() { self.own = previous.own.take(); }
            self.receive = previous.receive;
            self.nick = previous.nick.clone();
            previous.applied = false;
        }
    }
    fn init(manager: &Manager, p: &Profile, w: &Wardrobe, room:Option<hd::Room>) -> Self {
        let mut s = Self::default();
        s.room = room;
        s.is_widget = widget(p);
        let root = manager.data.join("instances").join(&p.id);
        if valid_nick(&w.key.name) {
            if allowed(p) && render::provisioned(&root) {
                s.root = Some(root);
            } else if let Some(ch) = manager.chat_for(&p.id).filter(|c| c.profile == p.id) {
                if widget(p) || (mapped_player(p) && ch.direct_player()) {
                    s.is_widget = true;
                    s.channel = Arc::downgrade(&ch);
                }
            }
        }
        s.change(w);
        s
    }
    pub(in crate::manager) fn change(&mut self, w: &Wardrobe) {
        self.last = None;
        self.receive = w.in_room();
        self.nick = w.key.name.clone();
        let share = self.room.is_some() && w.may_share();
        self.own = (self.attached() || share).then_some(()).and_then(|_| {
            let (png,model) = w.active().ok()??;
            let cape = w.cape().ok().flatten();
            let mut details = hd::Details::selected(w, &png, cape.as_deref(), share);
            details.target(model,self.is_widget);
            if self.room.is_none() {
                details.solo();
            }
            Some(Local {
                nick: w.key.name.clone(),
                hash: digest(&png),
                png: Arc::from(png),
                cape: cape.map(Arc::from),
                model,
                details,
            })
        });
    }
    pub(in crate::manager) fn apply(&mut self, state: &mut Value) {
        if !state["skins"].is_object() {
            state["skins"] = json!({"peers":[],"supported":false,"error":null});
        }
        let out = &mut state["skins"];
        let mut peers = match validate_peers(out, self.receive, &mut self.checked) {
            Ok(list) => list,
            Err(_) => {
                self.checked.clear();
                out["peers"] = json!([]);
                out["error"] = json!("SKIN_INVALID");
                vec![]
            }
        };
        let attached = self.attached();
        for p in &mut peers { p.details.target(p.model,self.is_widget); }
        if let Some(room) = &mut self.room {
            room.refresh(self.own.as_mut().map(|p|&mut p.details),
                peers.iter_mut().filter(|_| attached).map(|p| &mut p.details));
        }
        if !attached {
            return;
        }
        self.applied = true;
        let stamp = self.own.iter().chain(peers.iter())
            .map(|p| format!("{}:{:?}:{}:{}:{}", p.nick, p.model, p.hash,
                p.details.id(0), p.details.id(1)))
            .collect::<Vec<_>>()
            .join("|");
        if self.last.as_deref() != Some(&stamp) {
            let mut rows: Vec<_> = self.own.iter().map(Local::texture).collect();
            for peer in &peers {
                if self.nick.eq_ignore_ascii_case(&peer.nick)
                    || (self.root.is_some() && !crate::safe_part(&peer.nick))
                    || rows.iter().any(|r| r.nick.eq_ignore_ascii_case(&peer.nick))
                {
                    continue;
                }
                rows.push(peer.texture());
            }
            self.last_error = self.publish(&rows).err();
            if self.last_error.is_some() {
                self.last = None;
                if self.publish(&[]).is_err() {
                    self.last_error = Some(super::CLEANUP.into());
                }
            } else {
                self.last = Some(stamp);
            }
        }
        out["renderError"] = json!(self.last_error);
    }
    pub(super) fn solo(w: &Wardrobe, root: &Path) -> Result<()> {
        let own = w.active()?;
        let cape = w.cape().ok().flatten();
        let mut hd = own.as_ref().map(|(png,_)|hd::Details::selected(
            w, png, cape.as_deref(), false)).unwrap_or_default();
        if let Some((_,model)) = &own { hd.target(*model,false); }
        hd.solo();
        let rows: Vec<_> = own
            .iter()
            .map(|(png, model)| render::Texture {
                nick: &w.key.name,
                png,
                model: *model,
                cape: cape.as_deref(),
                hd_skin: hd.get(0),
                hd_cape: hd.get(1),
            })
            .collect();
        render::project(root, &rows)
    }
    pub(super) fn prepare(&self) -> Result<()> {
        let textures: Vec<_> = self.own.iter().map(Local::texture).collect();
        self.publish(&textures)
    }
}
impl Drop for Projection {
    fn drop(&mut self) {
        // A failed attempt to start a second room owns no files.
        if !self.applied {
            return;
        }
        if self.channel.strong_count() > 0 {
            let _ = self.prepare();
        }
        if let Some(root) = self.root.take() {
            for delay in [0, 40, 120, 200] {
                std::thread::sleep(std::time::Duration::from_millis(delay));
                // Leaving a lobby must not remove the local player's skin if
                // the same process continues playing a solo world.
                let owned: Vec<_> = self
                    .own
                    .iter()
                    .filter(|_| render::temporary(&root))
                    .map(Local::texture)
                    .collect();
                if render::project(&root, &owned).is_ok() {
                    break;
                }
            }
        }
    }
}
