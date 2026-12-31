//! Session policy. The room owns the optional local HD cache. No path or
//! image identifier is bound to an account. Only the authenticated
//! host can assign a nonzero relay slot, never a guest.
mod cache;
use super::{Channel, Conn, Result};
use std::{path::PathBuf, sync::Arc};
use base64::{engine::general_purpose::STANDARD, Engine};
use bh_skin::{valid_nick, Model, MAX_BYTES};
use bh_tunnel::{HdPair, Phase, Skin};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::time::{Duration, Instant};

const COOLDOWN: Duration = Duration::from_secs(10);
const BUSY: &str = "SKIN_NAME_BUSY";
const INVALID: &str = "SKIN_INVALID";
const SLOTS: usize = bh_tunnel::MAX_PLAYERS;

#[derive(Deserialize, Default)]
#[serde(deny_unknown_fields)]
pub struct Config {
    nick: String,
    receive: bool,
    skin: Option<Input>,
    #[serde(rename = "hdDir")]
    hd_dir: Option<PathBuf>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    model: Model,
    png: String,
    cape: Option<String>,
    #[serde(rename = "hdSkin")]
    hd_skin: Option<String>,
    #[serde(rename = "hdCape")]
    hd_cape: Option<String>,
}

impl Input {
    fn detail(&self) -> HdPair {
        let valid = |d: &String| cache::valid(d);
        HdPair {
            skin: self.hd_skin.clone().filter(valid),
            cape: self.cape.as_ref().and(self.hd_cape.clone()).filter(valid),
        }
    }

    fn validate(self, nick: &str) -> Result<Skin> {
        if !valid_nick(nick) || self.png.len() > MAX_BYTES.div_ceil(3) * 4 {
            return Err(INVALID.into());
        }
        let bytes = STANDARD.decode(self.png).map_err(|_| INVALID)?;
        if self
            .cape
            .as_ref()
            .is_some_and(|c| c.len() > MAX_BYTES.div_ceil(3) * 4)
        {
            return Err(INVALID.into());
        }
        let cape = self
            .cape
            .as_ref()
            .map(|encoded| STANDARD.decode(encoded))
            .transpose()
            .map_err(|_| INVALID)?;
        // The shared constructor enforces the same PNG and model rules
        // for local imports, outgoing images and completed wire transfers.
        Skin::with_cape(nick.to_owned(), self.model, &bytes, cape.as_deref())
            .map_err(|_| INVALID.into())
    }
}

#[derive(Default)]
struct Entry {
    name: String,
    conflict: bool,
    visible: Option<Skin>,
    hd: HdPair,
}

pub(super) struct Sharing {
    nick: String,
    receive: bool,
    local: Option<Skin>,
    detail: HdPair,
    cache: Option<Arc<cache::Room>>,
    last: Option<Instant>,
    pending: Option<Skin>,
    inbox: [Entry; SLOTS],
    failed: bool,
}
impl Default for Sharing {
    fn default() -> Self {
        Self {
            nick: String::new(),
            receive: false,
            local: None,
            detail: HdPair::default(),
            cache: None,
            last: None,
            pending: None,
            inbox: std::array::from_fn(|_| Entry::default()),
            failed: false,
        }
    }
}

impl Sharing {
    /// The local account is bound once per room. A disabled sender keeps
    /// its own name reserved without publishing it over the wire.
    pub(super) fn configure(&mut self, cfg: Config) -> Result<()> {
        if (!cfg.nick.is_empty() && !valid_nick(&cfg.nick))
            || (!self.nick.is_empty() && !cfg.nick.is_empty() && self.nick != cfg.nick)
        {
            return Err(INVALID.into());
        }
        let detail = cfg.skin.as_ref().map(Input::detail).unwrap_or_default();
        let selected = cfg.skin.map(|s| s.validate(&cfg.nick)).transpose()?;
        // Directory ownership is private IPC only. Missing or unavailable
        // storage degrades to the original compact protocol for this room.
        if self.cache.as_ref().map(|cache| cache.root.as_path()) != cfg.hd_dir.as_deref() {
            self.cache = cfg.hd_dir.and_then(cache::Room::open);
            for entry in &mut self.inbox {
                entry.hd = HdPair::default();
            }
        }
        self.detail = if let Some(cache) = &self.cache {
            cache.local(&detail);
            detail
        } else {
            HdPair::default()
        };
        if self.nick.is_empty() {
            self.nick = cfg.nick;
        }
        self.receive = cfg.receive;
        if !self.receive {
            self.inbox = std::array::from_fn(|_| Entry::default());
        }
        if self.local != selected {
            self.pending = selected;
            // Do not keep advertising the previous image during cooldown.
            self.local = None;
            self.advance(Instant::now());
        } else {
            // A revoke cancels a pending change, even if no image was
            // published on this link yet.
            self.pending = None;
        }
        Ok(())
    }

    fn advance(&mut self, now: Instant) {
        if self.pending.is_some()
            && self
                .last
                .is_none_or(|t| now.saturating_duration_since(t) >= COOLDOWN)
        {
            self.local = self.pending.take();
            self.last = Some(now);
        }
    }

    pub(super) fn detach(&mut self, slot: u8) {
        if slot == 0 {
            // The guest lost its one connection. Reconnection starts fresh.
            self.inbox = std::array::from_fn(|_| Entry::default());
        } else {
            self.inbox[usize::from(slot)] = Entry::default();
        }
    }

    /// Keep a claim while a replacement PNG is in flight. A duplicate
    /// cannot shadow the incumbent by using a different case or arriving
    /// while that player is downloading a new skin.
    fn claims(&mut self, offers: [Option<(&str, Option<&Skin>)>; SLOTS]) {
        for (entry, offer) in self.inbox.iter_mut().zip(offers) {
            if offer.is_none_or(|(nick, _)| entry.name != nick) {
                *entry = Entry::default();
            }
        }
        for (slot, offer) in offers.iter().enumerate() {
            let Some((nick, skin)) = *offer else { continue };
            let taken =
                self.nick.eq_ignore_ascii_case(nick)
                    || self.inbox.iter().enumerate().any(|(i, e)| {
                        i != slot && !e.conflict && e.name.eq_ignore_ascii_case(nick)
                    });
            let entry = &mut self.inbox[slot];
            if entry.name.is_empty() {
                entry.name = nick.into();
            }
            // The sender must withdraw a conflicting offer before retrying.
            entry.conflict |= taken;
            entry.visible = skin
                .filter(|s| !entry.conflict && s.nick() == nick)
                .cloned();
        }
    }

    pub(super) fn attach(&self, link: &mut bh_tunnel::Link,slot:u8) {
        link.hd_store(self.cache.as_ref().map(|c| c.endpoint(slot)));
    }

    pub(super) fn sync(&mut self, host: bool, channels: &mut BTreeMap<Conn, Channel>) {
        self.advance(Instant::now());
        self.failed = false;
        for ch in channels.values_mut() {
            ch.link.skin_receive(self.receive);
            self.attach(&mut ch.link,ch.slot);
        }
        if self.receive {
            let mut offers = [None; SLOTS];
            for ch in channels.values().filter(|ch| capable(ch)) {
                let offer = |slot| {
                    ch.link
                        .skin_name(slot)
                        .map(|name| (name, ch.link.skin_at(slot)))
                };
                if host {
                    offers[usize::from(ch.slot)] = offer(0);
                } else {
                    offers = std::array::from_fn(|i| offer(i as u8));
                }
            }
            self.claims(offers);
            // A guest has a single authenticated channel and receives host
            // slots directly. A host maps guest slot zero into its assigned
            // room slot. Never relay an unclaimed or conflicted texture.
            if self.cache.is_some() {
                for ch in channels.values().filter(|ch| capable(ch)) {
                    let slots = if host { ch.slot..=ch.slot } else { 0..=SLOTS as u8 - 1 };
                    for slot in slots {
                        let entry = &mut self.inbox[usize::from(slot)];
                        entry.hd = if entry.visible.is_some() {
                            ch.link.hd_at(if host { 0 } else { slot })
                        } else {
                            HdPair::default()
                        };
                    }
                }
            }
        }
        if let Some(cache) = &self.cache {
            cache.retain(std::iter::once(&self.detail).chain(self.inbox.iter().map(|e| &e.hd)));
        }
        for ch in channels.values_mut().filter(|ch| capable(ch)) {
            let link = &mut ch.link;
            self.failed |= link.skin_publish(0, self.local.clone()).is_err();
            if self.cache.is_some() {
                let empty = HdPair::default();
                let current = if self.local.is_some() { &self.detail } else { &empty };
                self.failed |= link.hd_publish_ref(0, current).is_err();
            }
            if !host {
                continue;
            }
            link.skin_conflict(self.inbox[usize::from(ch.slot)].conflict);
            // Do not echo a guest's PNG back to that guest. A host that
            // declines incoming skins neither stores nor relays them.
            for (slot, entry) in self.inbox.iter().enumerate().skip(1) {
                if slot != usize::from(ch.slot) {
                    self.failed |= link
                        .skin_publish(slot as u8, entry.visible.clone())
                        .is_err();
                    if self.cache.is_some() {
                        self.failed |= link.hd_publish_ref(slot as u8, &entry.hd).is_err();
                    }
                }
            }
        }
    }

    pub(super) fn state(&self, channels: &BTreeMap<Conn, Channel>) -> Value {
        let peers: Vec<_> = self
            .inbox
            .iter()
            .enumerate()
            .filter_map(|(slot, entry)| {
                let s = entry.visible.as_ref()?;
                let hd = &entry.hd;
                let mut entry = json!({
                    "slot":slot,"nick":s.nick(),"model":s.model(),
                    "hash":s.hash(),"png":STANDARD.encode(s.png())
                });
                if let Some(cape) = s.cape() {
                    entry["cape"] = json!(STANDARD.encode(cape));
                    entry["capeHash"] = json!(bh_skin::digest(cape));
                }
                if let Some(hash) = &hd.skin {
                    entry["hdSkin"] = json!(hash);
                }
                if let Some(hash) = hd.cape.as_ref().filter(|_| s.cape().is_some()) {
                    entry["hdCape"] = json!(hash);
                }
                Some(entry)
            })
            .collect();
        let error = if self.failed {
            Some(INVALID)
        } else if self.inbox.iter().any(|e| e.conflict)
            || (self.local.is_some() && channels.values().any(|ch| ch.link.skin_blocked()))
        {
            Some(BUSY)
        } else if self.pending.is_some() {
            Some("SKIN_COOLDOWN")
        } else {
            None
        };
        json!({"peers":peers,"error":error,"supported":channels.values().any(capable)})
    }
}
fn capable(ch: &Channel) -> bool {
    ch.connected && ch.link.phase() == Phase::Ready && ch.link.skin_capable()
}

#[test]
fn rapid_changes_publish_only_the_latest_selection_at_the_ten_second_boundary() {
    let mut room = Sharing::default();
    let choose = |model| Config {
        nick: "Scout".into(),
        hd_dir: None,
        receive: false,
        skin: Some(Input {
            model,
            png: super::tests::PNG.into(),
            cape: None,
            hd_skin: None,
            hd_cape: None,
        }),
    };
    room.configure(choose(Model::Slim)).unwrap();
    let start = room.last.unwrap();
    room.configure(choose(Model::Classic)).unwrap();
    room.configure(choose(Model::Slim)).unwrap();
    room.advance(start + Duration::from_millis(9999));
    assert!(room.local.is_none() && room.pending.is_some());
    room.advance(start + Duration::from_secs(10));
    assert_eq!(room.local.as_ref().unwrap().model(), Model::Slim);
    assert!(room.pending.is_none());
}
