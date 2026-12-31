//! Optional, versioned skin channel. There is one public slot from guest
//! to host (0). The host can additionally send slots 1..=63 as a relay. Slots
//! carry no Steam identity, file path, URL, account token or game command.
mod hd;
mod protocol;
pub use hd::{HdPair, HdStore, HdWriter};
#[cfg(test)]
mod tests;

use super::{Link, Phase, Result, MAX_FRAME, PROTO};
use bh_skin::{digest, legacy, normalize, valid_nick, Model};
use std::sync::Arc;
use std::time::{Duration, Instant};

const COOLDOWN: Duration = Duration::from_secs(10);
const SLOTS: usize = super::MAX_PLAYERS;
const MAX_PNG: usize = MAX_FRAME - 8;
const INVALID: &str = "INVALID_SKIN";

/// Cheap immutable reference to validated bytes. The cached digest is always
/// derived from the canonical image, never accepted from a remote player.
#[derive(Clone, PartialEq, Eq)]
pub struct Skin(Arc<Image>);

#[derive(PartialEq, Eq)]
struct Image {
    nick: String,
    model: Model,
    hash: String,
    png: Vec<u8>,
    cape: Option<Vec<u8>>,
    combined_hash: Option<String>,
    cape_hash: Option<String>,
}
impl std::fmt::Debug for Skin {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Skin")
            .field("model", &self.model())
            .field("bytes", &self.png().len())
            .finish_non_exhaustive()
    }
}
impl Skin {
    pub fn new(nick: String, model: Model, png: &[u8]) -> Result<Self> {
        Self::with_cape(nick, model, png, None)
    }
    /// Both PNGs are normalized before entering the room. One request grants
    /// only the advertised pair. Its combined length must fit one C1 frame.
    pub fn with_cape(nick: String, model: Model, png: &[u8], cape: Option<&[u8]>) -> Result<Self> {
        if !valid_nick(&nick) {
            return Err(INVALID.into());
        }
        let png = normalize(png)?;
        if png.len() > MAX_PNG || legacy(&png) && model == Model::Slim {
            return Err(INVALID.into());
        }
        let cape = cape.map(normalize).transpose()?;
        if cape
            .as_ref()
            .is_some_and(|c| !legacy(c) || png.len() + c.len() > MAX_PNG)
        {
            return Err(INVALID.into());
        }
        let combined_hash = cape
            .as_ref()
            .map(|c| digest(&[png.as_slice(), c.as_slice()].concat()));
        Ok(Self(Arc::new(Image {
            cape_hash: cape.as_deref().map(digest),
            cape,
            combined_hash,
            nick,
            model,
            hash: digest(&png),
            png,
        })))
    }
    pub fn nick(&self) -> &str {
        &self.0.nick
    }
    pub fn model(&self) -> Model {
        self.0.model
    }
    pub fn hash(&self) -> &str {
        &self.0.hash
    }
    pub fn cape(&self) -> Option<&[u8]> {
        self.0.cape.as_deref()
    }
    fn wire_hash(&self, capes: bool) -> &str {
        if capes {
            self.0.combined_hash.as_deref().unwrap_or(self.hash())
        } else {
            self.hash()
        }
    }
    pub fn png(&self) -> &[u8] {
        &self.0.png
    }
}

#[derive(Default)]
struct Sender {
    desired: Option<Skin>,
    shown: Option<Skin>,
    last: Option<Instant>,
    requested: bool,
    served: bool,
    revoke: bool,
}
impl Sender {
    fn reset(&mut self) {
        self.shown = None;
        self.requested = false;
        self.served = false;
        self.revoke = false;
    }
}
struct Offer {
    nick: String,
    model: Model,
    hash: String,
    size: usize,
    cape_size: usize,
    requested: bool,
}
#[derive(Default)]
struct Receiver {
    offer: Option<Offer>,
    complete: Option<Skin>,
    last: Option<Instant>,
}
impl Receiver {
    fn clear(&mut self) {
        self.offer = None;
        self.complete = None;
    }
}
pub(super) struct Exchange {
    pub(super) capable: bool,
    pub(super) capes: bool,
    pub(super) hd: hd::Detail,
    started: bool,
    listening: bool,
    subscribe: bool,
    epoch: u32,
    remote_epoch: u32,
    subscriber: bool,
    sending: [Sender; SLOTS],
    receiving: [Receiver; SLOTS],
    conflict: bool,
    notified: bool,
    budget: Option<(Instant, usize)>,
}

impl Default for Exchange {
    fn default() -> Self {
        Self {
            capable: false,
            capes: false,
            hd: hd::Detail::default(),
            started: false,
            listening: false,
            subscribe: false,
            epoch: 0,
            remote_epoch: 0,
            subscriber: false,
            sending: std::array::from_fn(|_| Sender::default()),
            receiving: std::array::from_fn(|_| Receiver::default()),
            conflict: false,
            notified: false,
            budget: None,
        }
    }
}
impl Link {
    /// Guest waits for host confirmation. A legacy guest never receives this
    /// extension, and a legacy host never sends the confirmation.
    pub fn skin_capable(&self) -> bool {
        self.phase == Phase::Ready && self.skins.capable && self.error.is_none()
    }
    /// Opt in per link. On opt-out the local snapshots are erased synchronously.
    pub fn skin_receive(&mut self, enabled: bool) {
        let s = &mut self.skins;
        if s.listening == enabled {
            return;
        }
        s.listening = enabled;
        s.epoch = s.epoch.wrapping_add(1).max(1);
        s.subscribe = true;
        if !enabled {
            self.out.cancel_skin(Some(protocol::SUBSCRIPTION));
            s.receiving = std::array::from_fn(|_| Receiver::default());
            s.hd.reset_rx();
        }
    }
    /// Repeated publication of the same value is a no-op. Rapid changes to
    /// slot zero coalesce to the latest image. Removal is never rate-limited.
    pub fn skin_publish(&mut self, slot: u8, skin: Option<Skin>) -> Result<()> {
        self.healthy()?;
        if !self.host && slot != 0 {
            return Err(PROTO.into());
        }
        let tx = self.skins.sending.get_mut(usize::from(slot)).ok_or(PROTO)?;
        if tx.desired != skin {
            self.skins.hd.clear_tx(slot, &mut self.out);
        }
        if skin.is_none() && tx.shown.is_some() {
            self.out.cancel_skin(Some(slot));
            tx.reset();
            tx.revoke = true;
        }
        tx.desired = skin;
        Ok(())
    }
    /// No remote PNG is visible to the caller until it passed all checks.
    pub fn skin_at(&self, slot: u8) -> Option<&Skin> {
        self.skins
            .receiving
            .get(usize::from(slot))?
            .complete
            .as_ref()
    }
    /// Validated nickname, including an advertised skin in transit. The room
    /// owner uses it to prevent a second guest claiming an incumbent's name.
    pub fn skin_name(&self, slot: u8) -> Option<&str> {
        let rx = self.skins.receiving.get(usize::from(slot))?;
        rx.complete
            .as_ref()
            .map(Skin::nick)
            .or_else(|| rx.offer.as_ref().map(|o| o.nick.as_str()))
    }
    pub fn skin_conflict(&mut self, blocked: bool) {
        if self.host {
            self.skins.conflict = blocked;
        }
    }
    pub fn skin_blocked(&self) -> bool {
        !self.host && self.skins.conflict
    }
}
