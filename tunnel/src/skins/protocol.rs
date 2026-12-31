//! Reliable, ordered extension of the C1 channel. A subscription epoch
//! distinguishes stale responses in flight over a consent change. The peer
//! can only request a currently advertised slot and its exact digest.
use super::*;
use crate::wire::Outbox;
use serde::{Deserialize, Serialize};

const CONTROL: u8 = 255;
pub(super) const SUBSCRIPTION: u8 = 254;
const MAX_JSON: usize = 384;

#[derive(Serialize, Deserialize)]
#[serde(tag = "op", deny_unknown_fields)]
enum Message {
    #[serde(rename = "SkinHello")]
    Hello {
        // R60 rejects unknown fields, so only echo a capability advertised
        // in the guest hello. Older hosts always send a bare SkinHello.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        capes: Option<bool>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        hd: Option<bool>,
    },
    #[serde(rename = "SkinSubscribe")]
    Subscribe { epoch: u32, accept: bool },
    #[serde(rename = "SkinConflict")]
    Conflict { blocked: bool },
    #[serde(rename = "SkinOffer")]
    Offer {
        epoch: u32,
        nick: String,
        model: Model,
        sha256: String,
        size: usize,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        cape_size: Option<usize>,
    },
    #[serde(rename = "SkinRequest")]
    Request {
        epoch: u32,
        slot: u8,
        sha256: String,
    },
    #[serde(rename = "SkinRevoke")]
    Revoke { epoch: u32 },
}
fn control(out: &mut Outbox, slot: u8, msg: Message) -> Result<()> {
    let mut frame = vec![b'C', 1, 2, slot];
    serde_json::to_writer(&mut frame, &msg).map_err(|_| PROTO)?;
    if frame.len() > MAX_JSON + 4 {
        return Err(PROTO.into());
    }
    out.push(frame)
}
pub(super) fn allowed(host: bool, slot: u8) -> bool {
    slot == 0 || host && usize::from(slot) < SLOTS
}
pub(super) fn hash_valid(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
}
fn due(slot: u8, last: Option<Instant>, now: Instant) -> bool {
    // A relay slot may be reassigned to a new guest immediately. The host
    // enforces the cooldown on that guest's own authenticated link instead.
    slot != 0 || last.is_none_or(|t| now.saturating_duration_since(t) >= COOLDOWN)
}

impl Exchange {
    pub(crate) fn receive(
        &mut self,
        host: bool,
        bytes: &[u8],
        now: Instant,
        out: &mut Outbox,
    ) -> Result<()> {
        if bytes.get(2) == Some(&4) {
            return self.hd_receive(host, bytes, now);
        }
        // A guest can receive an offer and a binary frame for every slot.
        // Allow two full snapshots plus revocations and control traffic.
        // A host still accepts only the guest's own skin and relay requests.
        let limit = if host { 96 } else { 5 * SLOTS + 32 };
        let (start, n) = self.budget.get_or_insert((now, 0));
        if now.duration_since(*start) >= COOLDOWN {
            *start = now;
            *n = 0;
        }
        if *n >= limit {
            return Err(PROTO.into());
        }
        *n += 1;
        let (slot, msg) = match bytes {
            [b'C', 1, 2, slot, json @ ..] if json.len() <= MAX_JSON => (
                *slot,
                serde_json::from_slice::<Message>(json).map_err(|_| PROTO)?,
            ),
            [b'C', 1, 3, slot, a, b, c, d, png @ ..]
                if self.started && allowed(!host, *slot) && !png.is_empty() =>
            {
                let epoch = u32::from_be_bytes([*a, *b, *c, *d]);
                if self.accepts(epoch)? {
                    self.receiving[usize::from(*slot)].data(png, now)?;
                }
                return Ok(());
            }
            _ => return Err(PROTO.into()),
        };
        if !self.started {
            let Message::Hello { capes, hd } = msg else {
                return Err(PROTO.into());
            };
            if host || slot != CONTROL {
                return Err(PROTO.into());
            }
            self.capable = true;
            self.capes = capes.unwrap_or(false);
            self.hd.capable = self.capes && hd.unwrap_or(false);
            self.started = true;
            return Ok(());
        }
        match msg {
            Message::Subscribe { epoch, accept }
                if slot == SUBSCRIPTION && epoch > self.remote_epoch =>
            {
                self.remote_epoch = epoch;
                self.subscriber = accept;
                out.cancel_skin(None);
                self.hd.reset_tx(out);
                for tx in &mut self.sending {
                    // Re-enabling reception refreshes unchanged images too.
                    // Local room policy still limits changing the active skin.
                    tx.last = None;
                    tx.reset();
                }
            }
            Message::Conflict { blocked } if slot == CONTROL && !host => self.conflict = blocked,
            Message::Request {
                epoch,
                slot: id,
                sha256,
            } if slot == SUBSCRIPTION && allowed(host, id) && hash_valid(&sha256) => {
                if !self.subscriber || epoch != self.remote_epoch {
                    return Ok(());
                }
                let tx = &mut self.sending[usize::from(id)];
                // A request may cross a revoke or a replacement offer.
                if !tx.served
                    && tx
                        .shown
                        .as_ref()
                        .is_some_and(|s| s.wire_hash(self.capes) == sha256)
                {
                    tx.requested = true;
                }
            }
            Message::Revoke { epoch } if allowed(!host, slot) => {
                if self.accepts(epoch)? {
                    self.receiving[usize::from(slot)].clear();
                    self.hd.clear_rx(slot);
                }
            }
            Message::Offer {
                epoch,
                nick,
                model,
                sha256,
                size,
                cape_size,
            } if allowed(!host, slot) => {
                if cape_size.is_some_and(|n| !self.capes || n == 0 || n >= size) {
                    return Err(PROTO.into());
                }
                if !(1..=MAX_PNG).contains(&size) || !valid_nick(&nick) || !hash_valid(&sha256) {
                    return Err(PROTO.into());
                }
                if self.accepts(epoch)? {
                    self.hd.clear_rx(slot);
                    let rx = &mut self.receiving[usize::from(slot)];
                    rx.complete = None;
                    rx.offer = Some(Offer {
                        nick,
                        model,
                        hash: sha256,
                        size,
                        cape_size: cape_size.unwrap_or_default(),
                        requested: false,
                    });
                }
            }
            _ => return Err(PROTO.into()),
        }
        Ok(())
    }

    pub(super) fn accepts(&self, epoch: u32) -> Result<bool> {
        // Stale data after unsubscribe is discarded without decoding.
        if epoch == 0 || epoch > self.epoch {
            return Err(PROTO.into());
        }
        Ok(self.listening && epoch == self.epoch && !self.subscribe)
    }

    pub(crate) fn tick(&mut self, host: bool, out: &mut Outbox, now: Instant) -> Result<()> {
        if !self.capable || !out.room(MAX_JSON + 4) {
            return Ok(());
        }
        if !self.started {
            if !host {
                return Ok(());
            }
            control(
                out,
                CONTROL,
                Message::Hello {
                    capes: self.capes.then_some(true),
                    hd: self.hd.capable.then_some(true),
                },
            )?;
            self.started = true;
        }
        if self.subscribe && out.room(MAX_JSON + 4) {
            control(
                out,
                SUBSCRIPTION,
                Message::Subscribe {
                    epoch: self.epoch,
                    accept: self.listening,
                },
            )?;
            self.subscribe = false;
        }
        if host && self.notified != self.conflict && out.room(MAX_JSON + 4) {
            control(
                out,
                CONTROL,
                Message::Conflict {
                    blocked: self.conflict,
                },
            )?;
            self.notified = self.conflict;
        }
        // Keep snapshots out of the byte queue until both receiver consent
        // and a request have arrived. Backpressure delays work, never drops it.
        for slot in 0..SLOTS as u8 {
            // The room resolves a nickname collision before this tick.
            // A rejected offer must not cause a download or PNG decode.
            if host && self.conflict {
                break;
            }
            if !out.room(MAX_JSON + 4) {
                return Ok(());
            }
            let rx = &mut self.receiving[usize::from(slot)];
            if let Some(offer) = rx
                .offer
                .as_mut()
                .filter(|o| !o.requested && due(slot, rx.last, now))
            {
                control(
                    out,
                    SUBSCRIPTION,
                    Message::Request {
                        epoch: self.epoch,
                        slot,
                        sha256: offer.hash.clone(),
                    },
                )?;
                offer.requested = true;
            }
        }
        if !self.subscriber {
            return Ok(());
        }
        let mut sent = false;
        let epoch = self.remote_epoch;
        for (i, tx) in self.sending.iter_mut().enumerate() {
            let slot = i as u8;
            if !out.room(MAX_JSON + 4) {
                return Ok(());
            }
            if tx.revoke {
                control(out, slot, Message::Revoke { epoch })?;
                tx.revoke = false;
                continue;
            }
            let Some(skin) = &tx.desired else { continue };
            let cape = skin.cape().filter(|_| self.capes);
            let size = skin.png().len() + cape.map_or(0, <[u8]>::len);
            if tx.shown.as_ref() != Some(skin) {
                if !due(slot, tx.last, now) {
                    continue;
                }
                if tx.shown.is_some() {
                    out.cancel_skin(Some(slot));
                }
                control(
                    out,
                    slot,
                    Message::Offer {
                        epoch,
                        nick: skin.nick().into(),
                        model: skin.model(),
                        size,
                        cape_size: cape.map(<[u8]>::len),
                        sha256: skin.wire_hash(self.capes).into(),
                    },
                )?;
                tx.shown = Some(skin.clone());
                tx.served = false;
                tx.requested = false;
                tx.last = Some(now);
            } else if !sent && tx.requested && out.room(size + 8) {
                let mut frame = Vec::with_capacity(size + 8);
                frame.extend_from_slice(&[b'C', 1, 3, slot]);
                frame.extend_from_slice(&epoch.to_be_bytes());
                frame.extend_from_slice(skin.png());
                if let Some(cape) = cape {
                    frame.extend_from_slice(cape);
                }
                out.push(frame)?;
                tx.requested = false;
                tx.served = true;
                sent = true;
            }
        }
        Ok(())
    }
}

impl Receiver {
    fn data(&mut self, png: &[u8], now: Instant) -> Result<()> {
        let o = self
            .offer
            .take()
            .filter(|o| o.requested && o.size == png.len())
            .ok_or(PROTO)?;
        let (body, back) = png.split_at(o.size - o.cape_size);
        let cape = (!back.is_empty()).then_some(back);
        let skin = Skin::with_cape(o.nick, o.model, body, cape).map_err(|_| PROTO)?;
        if skin.wire_hash(true) != o.hash || skin.png() != body || skin.cape() != cape {
            return Err(PROTO.into());
        }
        self.complete = Some(skin);
        self.last = Some(now);
        Ok(())
    }
}
