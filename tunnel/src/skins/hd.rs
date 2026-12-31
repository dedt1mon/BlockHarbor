//! Optional high-resolution, content-addressed overlay for C1. A compact
//! skin is usable before the first HD request. Room storage and limits are
//! provided by the caller, never by a path supplied on the wire.
use super::*;
use crate::wire::Outbox;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

/// A room-local cache. size() is Some only for a verified HD PNG whose
/// normalized game texture hashes to compact. read()/begin() may return
/// None while storage or the room-wide transfer budget is busy.
pub trait HdStore: Send + Sync {
    fn size(&self, hash: &str, compact: &str) -> Option<usize>;
    fn read(&self, hash: &str, offset: usize, len: usize) -> Option<Vec<u8>>;
    fn begin(&self, hash: &str, compact: &str, size: usize) -> Option<Box<dyn HdWriter>>;
}

/// Dropping an unfinished writer aborts the partial transfer. finish()
/// starts PNG validation off the game pump after transport hash verification.
pub trait HdWriter: Send {
    fn write(&mut self, bytes: &[u8]) -> bool;
    fn finish(self: Box<Self>);
}

#[derive(Default, Clone, PartialEq, Eq, Debug)]
pub struct HdPair {
    pub skin: Option<String>,
    pub cape: Option<String>,
}
impl HdPair {
    fn get(&self, cape: bool) -> Option<&str> {
        (if cape { &self.cape } else { &self.skin }).as_deref()
    }
}

impl Link {
    pub fn hd_capable(&self) -> bool {
        self.skin_capable() && self.skins.hd.capable
    }
    pub fn hd_store(&mut self, store: Option<Arc<dyn HdStore>>) {
        let hd = &mut self.skins.hd;
        if match (&hd.store, &store) {
            (Some(a), Some(b)) => Arc::ptr_eq(a, b),
            (None, None) => true,
            _ => false,
        } {
            return;
        }
        if hd.store.is_some() {
            hd.reset_rx();
            hd.abort_tx(&mut self.out);
            for tx in &mut hd.tx {
                tx.wanted = HdPair::default();
                for offer in tx.items.iter_mut().flatten() {
                    offer.retired = true;
                }
            }
        }
        hd.store = store;
    }
    /// Call after skin_publish(). An HD identifier is not authority to
    /// request bytes of any other player or any compact texture.
    pub fn hd_publish(&mut self, slot: u8, pair: HdPair) -> Result<()> {
        self.hd_publish_ref(slot, &pair)
    }
    pub fn hd_publish_ref(&mut self, slot: u8, pair: &HdPair) -> Result<()> {
        self.healthy()?;
        if !self.host && slot != 0 {
            return Err(PROTO.into());
        }
        let i = usize::from(slot);
        let tx = self.skins.hd.tx.get_mut(i).ok_or(PROTO)?;
        if &tx.wanted == pair {
            return Ok(());
        }
        if pair.skin.iter().chain(&pair.cape).any(|s| !protocol::hash_valid(s)) {
            return Err(INVALID.into());
        }
        // Preserve an ongoing transfer of the other component.
        for cape in [false, true] {
            if tx.wanted.get(cape) != pair.get(cape) {
                if let Some(old) = &mut tx.items[cape as usize] {
                    // Retain the slot until a revoke/replacement can be queued.
                    // A -> B -> A before the next tick still needs a fresh
                    // revision because this transfer is being cancelled.
                    old.retired = true;
                    self.out.cancel_revision(old.rev);
                    if self.skins.hd.sending.as_ref().is_some_and(|s| s.rev == old.rev) {
                        self.skins.hd.sending = None;
                    }
                }
            }
        }
        tx.wanted = pair.clone();
        tx.check = None;
        Ok(())
    }
    /// Returns only verified items associated with this slot in this link.
    pub fn hd_at(&self, slot: u8) -> HdPair {
        self.skins.hd.rx.get(usize::from(slot)).map(|rx| rx.complete.clone()).unwrap_or_default()
    }
}

const CHUNK: usize = 16 * 1024;
const INTERVAL: Duration = Duration::from_millis(4);
const POLL: Duration = Duration::from_millis(100);
const TIMEOUT: Duration = Duration::from_secs(30);
const MAX_JSON: usize = 384;
const REQ: u8 = protocol::SUBSCRIPTION;

#[derive(Serialize, Deserialize)]
#[serde(tag = "op", deny_unknown_fields)]
enum Message {
    Offer { epoch: u32, rev: u64, cape: bool, compact: String, hash: String, size: usize },
    Request { epoch: u32, rev: u64, slot: u8, cape: bool },
}

fn control(out: &mut Outbox, slot: u8, message: Message) -> Result<()> {
    let mut frame = vec![b'C', 1, 4, slot, 0];
    serde_json::to_writer(&mut frame, &message).map_err(|_| PROTO)?;
    if frame.len() > MAX_JSON + 5 {
        return Err(PROTO.into());
    }
    out.push(frame)
}

#[derive(Default)]
struct Tx {
    wanted: HdPair,
    items: [Option<Offer>; 2],
    check: Option<Instant>,
}

struct Offer {
    rev: u64,
    hash: String,
    size: usize,
    requested: bool,
    retired: bool,
}

#[derive(Default)]
struct Rx {
    items: [Option<Need>; 2],
    complete: HdPair,
}
struct Need {
    rev: u64,
    hash: String,
    compact: String,
    size: usize,
    verifying: Option<Instant>,
    check: Option<Instant>,
}
struct Transfer {
    slot: u8,
    cape: bool,
    rev: u64,
    offset: usize,
    last: Instant,
}
struct Partial {
    state: Transfer,
    writer: Box<dyn HdWriter>,
    hash: Sha256,
}

pub(crate) struct Detail {
    pub(crate) capable: bool,
    store: Option<Arc<dyn HdStore>>,
    tx: Box<[Tx]>,
    rx: Box<[Rx]>,
    serial: u64,
    seen: u64,
    sending: Option<Transfer>,
    incoming: Option<Partial>,
    next_chunk: Option<Instant>,
    budget: Option<(Instant, usize)>,
}

impl Default for Detail {
    fn default() -> Self {
        Self {
            capable: false,
            store: None,
            tx: (0..SLOTS).map(|_| Tx::default()).collect(),
            rx: (0..SLOTS).map(|_| Rx::default()).collect(),
            serial: 0,
            seen: 0,
            sending: None,
            incoming: None,
            next_chunk: None,
            budget: None,
        }
    }
}

impl Detail {
    pub(super) fn reset_rx(&mut self) {
        self.incoming = None;
        self.rx.fill_with(Rx::default);
    }
    pub(super) fn clear_rx(&mut self, slot: u8) {
        if self.incoming.as_ref().is_some_and(|p| p.state.slot == slot) {
            self.incoming = None;
        }
        self.rx[slot as usize] = Rx::default();
    }
    fn abort_tx(&mut self, out: &mut Outbox) {
        self.sending = None;
        out.cancel_detail(None);
        for tx in &mut self.tx {
            tx.check = None;
        }
    }
    pub(super) fn reset_tx(&mut self, out: &mut Outbox) {
        self.abort_tx(out);
        for tx in &mut self.tx { tx.items = [None, None]; }
    }
    pub(super) fn clear_tx(&mut self, slot: u8, out: &mut Outbox) {
        self.cancel_send(slot, out);
        self.tx[slot as usize] = Tx::default();
    }
    fn cancel_send(&mut self, slot: u8, out: &mut Outbox) {
        if self.sending.as_ref().is_some_and(|s| s.slot == slot) {
            self.sending = None;
        }
        out.cancel_detail(Some(slot));
    }
    fn data(&mut self, slot: u8, rev: u64, offset: usize, chunk: &[u8], now: Instant) {
        let Some(mut pending) = self.incoming.take() else { return };
        let s = &mut pending.state;
        if s.slot != slot || s.rev != rev {
            self.incoming = Some(pending);
            return;
        }
        let item = &mut self.rx[slot as usize].items[s.cape as usize];
        let Some(need) = item.as_mut() else { return };
        if s.offset != offset || offset + chunk.len() > need.size || !pending.writer.write(chunk) {
            *item = None;
            return;
        }
        s.offset += chunk.len();
        s.last = now;
        pending.hash.update(chunk);
        if s.offset < need.size {
            self.incoming = Some(pending);
        } else if hex::encode(pending.hash.finalize()) == need.hash {
            pending.writer.finish();
            need.verifying = Some(now);
            need.check = None;
        } else {
            // A corrupt texture is a failed optional overlay, not a reason
            // to disconnect from the game or erase the compact skin.
            *item = None;
        }
    }
    fn request(&mut self, slot: u8, cape: bool, rev: u64, now: Instant) {
        let Some(offer) = self.tx[slot as usize].items[cape as usize].as_mut() else { return };
        if offer.rev != rev || offer.requested || offer.retired {
            return;
        }
        offer.requested = true;
        self.sending = Some(Transfer { slot, cape, rev, offset: 0, last: now });
    }
    fn send(&mut self, out: &mut Outbox, epoch: u32, now: Instant) -> Result<()> {
        if !out.detail_room() || self.next_chunk.is_some_and(|t| t > now) {
            return Ok(());
        }
        let Some(s) = self.sending.as_mut() else { return Ok(()) };
        let Some(offer) = self.tx[s.slot as usize].items[s.cape as usize].as_ref().filter(|o| o.rev == s.rev) else {
            self.sending = None;
            return Ok(());
        };
        if now.duration_since(s.last) >= TIMEOUT {
            self.sending = None;
            return Ok(());
        }
        let len = (offer.size - s.offset).min(CHUNK);
        let Some(bytes) = self.store.as_ref()
            .and_then(|store| store.read(&offer.hash, s.offset, len))
            .filter(|b| b.len() == len)
        else {
            return Ok(());
        };
        let mut frame = Vec::with_capacity(len + 21);
        frame.extend_from_slice(&[b'C', 1, 4, s.slot, 1]);
        frame.extend_from_slice(&epoch.to_be_bytes());
        frame.extend_from_slice(&s.rev.to_be_bytes());
        frame.extend_from_slice(&(s.offset as u32).to_be_bytes());
        frame.extend_from_slice(&bytes);
        out.detail(frame);
        self.next_chunk = Some(now + INTERVAL);
        s.offset += len;
        s.last = now;
        if s.offset == offer.size { self.sending = None; }
        Ok(())
    }

    fn fetch(&mut self, out: &mut Outbox, epoch: u32, now: Instant) -> Result<()> {
        let Some(store) = &self.store else { return Ok(()) };
        if self.incoming.as_ref().is_some_and(|d| now.duration_since(d.state.last) >= TIMEOUT) {
            let Some(d) = self.incoming.take() else { return Ok(()) };
            self.rx[d.state.slot as usize].items[d.state.cape as usize] = None;
        }
        // One active writer per link, regardless of the number of relayed
        // players. The room store imposes its own aggregate writer limit.
        for (i, rx) in self.rx.iter_mut().enumerate() {
            for cape in [false, true] {
                let item = &mut rx.items[cape as usize];
                let Some(need) = item.as_mut() else { continue };
                if need.check.is_some_and(|t| t > now) || self.incoming.as_ref().is_some_and(|p| p.state.rev == need.rev) {
                    continue;
                }
                need.check = Some(now + POLL);
                if store.size(&need.hash, &need.compact) == Some(need.size) {
                    let target = if cape { &mut rx.complete.cape } else { &mut rx.complete.skin };
                    *target = Some(need.hash.clone());
                    *item = None;
                } else if let Some(start) = need.verifying {
                    if now.duration_since(start) >= TIMEOUT { *item = None; }
                } else if self.incoming.is_none() && out.room(MAX_JSON + 5) {
                    let Some(writer) = store.begin(&need.hash, &need.compact, need.size) else { continue };
                    let slot = i as u8;
                    control(out, REQ, Message::Request { epoch, rev: need.rev, slot, cape })?;
                    self.incoming = Some(Partial {
                        state: Transfer { slot, cape, rev: need.rev, offset: 0, last: now },
                        hash: Sha256::new(), writer,
                    });
                }
            }
        }
        Ok(())
    }
}

impl Skin {
    fn compact(&self, cape: bool) -> Option<&str> {
        if cape { self.0.cape_hash.as_deref() } else { Some(self.hash()) }
    }
}
impl Exchange {
    pub(super) fn hd_receive(&mut self, host: bool, frame: &[u8], now: Instant) -> Result<()> {
        if !(self.started && self.hd.capable) {
            return Err(PROTO.into());
        }
        // Count HD separately. A multi-megabyte file must not consume
        // the revocation/compact subscription budget.
        let (start, n) = self.hd.budget.get_or_insert((now, 0));
        if now.duration_since(*start) >= Duration::from_secs(1) { *start = now; *n = 0; }
        if *n >= 1024 {
            return Err(PROTO.into());
        }
        *n += 1;
        let [b'C', 1, 4, slot, kind, body @ ..] = frame else { return Err(PROTO.into()) };
        let slot = *slot;
        if *kind == 1 && protocol::allowed(!host, slot) && (17..=16 + CHUNK).contains(&body.len()) {
            let epoch = u32::from_be_bytes(body[0..4].try_into().unwrap());
            if self.accepts(epoch)? {
                let rev = u64::from_be_bytes(body[4..12].try_into().unwrap());
                let offset = u32::from_be_bytes(body[12..16].try_into().unwrap()) as usize;
                self.hd.data(slot, rev, offset, &body[16..], now);
            }
            return Ok(());
        }
        if *kind != 0 || body.len() > MAX_JSON {
            return Err(PROTO.into());
        }
        match serde_json::from_slice::<Message>(body).map_err(|_| PROTO)? {
            Message::Request { epoch, rev, slot: id, cape } if slot == REQ && protocol::allowed(host, id) => {
                if self.subscriber && epoch == self.remote_epoch { self.hd.request(id, cape, rev, now); }
            }
            Message::Offer { epoch, rev, cape, compact, hash, size } if protocol::allowed(!host, slot) => {
                if !self.accepts(epoch)? || rev <= self.hd.seen {
                    return Ok(());
                }
                let i = slot as usize;
                let valid = if size == 0 {
                    hash.is_empty()
                } else {
                    size <= bh_skin::MAX_IMPORT && protocol::hash_valid(&hash)
                };
                let expected = self.receiving[i].complete.as_ref().and_then(|s| s.compact(cape));
                if !valid || expected != Some(&compact) {
                    return Err(PROTO.into());
                }
                self.hd.seen = rev;
                if self.hd.incoming.as_ref().is_some_and(|p| p.state.slot == slot && p.state.cape == cape) {
                    self.hd.incoming = None;
                }
                let rx = &mut self.hd.rx[i];
                if cape { rx.complete.cape = None; } else { rx.complete.skin = None; }
                rx.items[cape as usize] = (size != 0).then_some(Need { rev, compact, hash, size, verifying: None, check: None });
            }
            _ => return Err(PROTO.into())
        }
        Ok(())
    }

    pub(crate) fn hd_tick(&mut self, host: bool, out: &mut Outbox, now: Instant) -> Result<()> {
        if !self.hd.capable || !self.started {
            return Ok(());
        }
        if self.listening && !self.subscribe && !(host && self.conflict) {
            self.hd.fetch(out, self.epoch, now)?;
        }
        if !self.subscriber {
            return Ok(());
        }
        let epoch = self.remote_epoch;
        // An offer follows the compact pixels on the same ordered channel.
        // Each component has an independent revision, including changes
        // that are invisible after reduction to the same 64-pixel PNG.
        for (i, sender) in self.sending.iter().enumerate() {
            if !sender.served || sender.desired != sender.shown {
                continue;
            }
            let Some(skin) = &sender.shown else { continue };
            let tx = &mut self.hd.tx[i];
            if tx.check.is_some_and(|t| t > now) {
                continue;
            }
            for cape in [false, true] {
                let Some(compact) = skin.compact(cape) else { continue };
                let item = &mut tx.items[cape as usize];
                let wanted = tx.wanted.get(cape);
                if item.is_none() && wanted.is_none() {
                    continue;
                }
                if self.hd.store.is_some()
                    && item.as_ref().is_some_and(|o| !o.retired && Some(o.hash.as_str()) == wanted)
                {
                    continue;
                }
                let valid = wanted.and_then(|hash| {
                    let size = self.hd.store.as_ref()?.size(hash, compact)?;
                    (1..=bh_skin::MAX_IMPORT).contains(&size).then_some((hash.to_owned(), size))
                });
                if item.is_none() && valid.is_none() {
                    continue;
                }
                if !out.room(MAX_JSON + 5) {
                    return Ok(());
                }
                let (hash, size) = valid.unwrap_or_default();
                self.hd.serial = self.hd.serial.checked_add(1).ok_or(PROTO)?;
                let rev = self.hd.serial;
                control(out, i as u8, Message::Offer {
                    epoch,
                    rev,
                    cape,
                    compact: compact.into(),
                    hash: hash.clone(),
                    size,
                })?;
                *item = (size != 0).then_some(Offer { rev, hash, size, requested: false, retired: false });
            }
            tx.check = Some(now + POLL);
        }
        self.hd.send(out, epoch, now)
    }
}
