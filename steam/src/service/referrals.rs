//! An invitation from a guest needs two independent Steam paths. The
//! recipient must accept an actual invitation from an immediate friend.
//! The owner must see a matching grant from a ready, authenticated member
//! via its own Steam Networking Sockets channel. No public grants, arbitrary
//! connect strings, changed app IDs or new listening ports are involved.
use super::*;

pub(super) const PREFIX: &[u8; 4] = b"BHRI";
type Frame = [u8; 28];
const REDIAL: Duration = Duration::from_secs(35);
const OFFER_GRACE: Duration = Duration::from_secs(2);
const MAX_EARLY: usize = 8;

// Steam lobby membership can arrive before a reliable packet from an
// existing guest. Hold the unaccepted request only. No channel, player slot,
// manifest, player data or connection to the world is created here.
struct Early {
    peer: Peer,
    epoch: u64,
    deadline: Instant,
}

fn frame(lobby: u64, epoch: u64, target: Peer) -> Frame {
    let mut bytes = [0; 28];
    bytes[..4].copy_from_slice(PREFIX);
    bytes[4..12].copy_from_slice(&lobby.to_le_bytes());
    bytes[12..20].copy_from_slice(&epoch.to_le_bytes());
    bytes[20..].copy_from_slice(&target.to_le_bytes());
    bytes
}

struct Seat {
    delegated: bool,
    disconnected: Option<Instant>,
}

impl Seat {
    fn valid(&self) -> bool {
        self.disconnected.is_none_or(|t| t.elapsed() < REDIAL)
    }
}

pub(super) struct Admissions {
    pub(super) open: bool,
    pub(super) delegated: bool,
    pending: BTreeMap<Peer, (Conn, Instant)>,
    seats: BTreeMap<Peer, Seat>,
    outbox: BTreeMap<Peer, (Conn, Instant, u64)>,
    early: BTreeMap<Conn, Early>,
}

impl Admissions {
    pub(super) fn new() -> Self {
        Self { open: true, delegated: false, pending: BTreeMap::new(),
            seats: BTreeMap::new(), outbox: BTreeMap::new(), early: BTreeMap::new() }
    }

    pub(super) fn forget(&mut self, peer: Peer) {
        self.pending.remove(&peer);
        self.seats.remove(&peer);
    }

    pub(super) fn cancel_early(&mut self, conn: Conn) {
        self.early.remove(&conn);
    }

    pub(super) fn close_early(&mut self, net: &mut impl Transport, reason: &str) {
        for (conn, _) in std::mem::take(&mut self.early) {
            net.close(conn, reason);
        }
    }

    pub(super) fn admit(&mut self, peer: Peer, delegated: bool) {
        self.pending.remove(&peer);
        self.seats.insert(peer, Seat { delegated, disconnected: None });
    }

    pub(super) fn detach(&mut self, conn: Conn, ch: &Channel) {
        self.pending.retain(|_, (id, _)| *id != conn);
        self.outbox.retain(|_, (id, _, _)| *id != conn);
        if ch.link.phase() == Phase::Ready {
            if let Some(seat) = self.seats.get_mut(&ch.peer) {
                seat.disconnected = Some(Instant::now());
            }
        } else {
            self.forget(ch.peer);
        }
    }

    pub(super) fn expire(&mut self, net: &impl Transport, lobby: u64) {
        self.pending.retain(|_, (_, t)| t.elapsed() < INVITE_TTL);
        self.seats.retain(|&peer, seat| seat.valid() && net.member(lobby, peer));
    }

    pub(super) fn flush(&mut self, net: &mut impl Transport, lobby: u64) {
        self.outbox.retain(|&peer, (conn, start, epoch)| {
            start.elapsed() < Duration::from_secs(5)
                && net.referral_epoch(lobby) == *epoch && net.is_friend(peer)
                && matches!(net.send(*conn, &frame(lobby, *epoch, peer)), Ok(false))
        });
    }
}

impl Room {
    pub(super) fn offer(&mut self, net: &mut impl Transport, conn: Conn, peer: Peer) -> Result<()> {
        if self.host && !net.is_friend(peer) && !self.authorized(net, peer)
            && !self.revoked.contains(&peer) && !self.banned.contains(&peer)
            && peer != 0 && peer != self.owner && self.can_invite(net)
            && net.member(self.lobby, peer) && self.channels.len() < self.limit
            && self.admissions.early.len() < MAX_EARLY
            && !self.channels.contains_key(&conn) && !self.admissions.early.contains_key(&conn)
            && !self.admissions.early.values().any(|e| e.peer == peer)
            && self.channels.keys().any(|id| self.sponsor(net, *id).is_some()) {
            let epoch = net.referral_epoch(self.lobby);
            if epoch != 0 {
                self.admissions.early.insert(conn, Early { peer, epoch,
                    deadline: Instant::now() + OFFER_GRACE });
                return Ok(());
            }
        }
        self.incoming(net, conn, peer)
    }

    pub(super) fn resolve_offers(&mut self, net: &mut impl Transport, now: Instant) {
        if self.admissions.early.is_empty() { return; }
        let epoch = net.referral_epoch(self.lobby);
        for (id, offer) in std::mem::take(&mut self.admissions.early) {
            if now >= offer.deadline || !self.admissions.open || offer.epoch != epoch
                || !net.member(self.lobby, offer.peer) || self.revoked.contains(&offer.peer)
                || self.banned.contains(&offer.peer) {
                net.close(id, DENY);
            } else if self.admissions.pending.contains_key(&offer.peer) {
                // All real admission checks including active sponsor run
                // again at consumption. Merely waiting never grants access.
                if let Err(reason) = self.incoming(net, id, offer.peer) {
                    net.close(id, &reason);
                }
            } else {
                self.admissions.early.insert(id, offer);
            }
        }
    }

    pub(super) fn can_invite(&self, net: &impl Transport) -> bool {
        self.lobby != 0 && self.owner != 0 && net.owner(self.lobby) == self.owner
            && net.member(self.lobby, net.me())
            && if self.host {
                self.owner == net.me() && self.admissions.open
            } else {
                self.phase() == "ready" && net.referral_epoch(self.lobby) != 0
                    && self.permitted(net, self.owner).is_ok()
            }
    }

    // Only the owner may change the policy. Keep active guests and short
    // reconnects, but never let unconsumed grants survive closing admission.
    pub(super) fn set_invitations(&mut self, net: &mut impl Transport, lobby: u64, open: bool) -> Result<()> {
        if !self.host || self.lobby != lobby || self.owner != net.me()
            || net.owner(lobby) != self.owner || !net.member(lobby, self.owner) {
            return Err(DENY.into());
        }
        if open == self.admissions.open { return Ok(()); }
        net.set_invitations(lobby, open)?;
        self.admissions.open = open;
        if !open {
            self.overlay = None;
            self.overlay_opened = false;
            self.invitations.clear();
            self.admissions.pending.clear();
            self.admissions.close_early(net, DENY);
            let pending = self.channels.iter().filter(|(_, c)| !c.connected || c.link.phase() != Phase::Ready)
                .map(|(&id, _)| id).collect::<Vec<_>>();
            for id in pending { self.remove(net, id, DENY); }
            self.allowed.retain(|peer| self.admissions.seats.contains_key(peer));
        }
        Ok(())
    }

    pub(super) fn invite_friend(&mut self, net: &mut impl Transport, lobby: u64, peer: Peer) -> Result<()> {
        if self.host || self.lobby != lobby || !self.can_invite(net)
            || peer == net.me() || !net.is_friend(peer) || self.waiting_for_reply(peer) {
            return Err(DENY.into());
        }
        let members = net.members(lobby);
        if !self.eligible(peer, &members) { return Err(DENY.into()); }
        if self.full(&members) || self.admissions.outbox.len() >= 16 { return Err("FULL".into()); }
        let epoch = net.referral_epoch(lobby);
        let (&conn, _) = self.channels.iter().find(|(_, ch)| {
            ch.connected && ch.peer == self.owner && ch.link.phase() == Phase::Ready
        }).ok_or(DENY)?;
        if epoch == 0 { return Err(DENY.into()); }
        // Never create a grant on Steam refusal or for an overlay selection
        // whose exact recipient cannot be authenticated by this client.
        net.invite(lobby, Some(peer), false)?;
        if !net.send(conn, &frame(lobby, epoch, peer))? {
            self.admissions.outbox.insert(peer, (conn, Instant::now(), epoch));
        }
        self.sent(peer);
        Ok(())
    }

    fn sponsor(&self, net: &impl Transport, conn: Conn) -> Option<Peer> {
        let ch = self.channels.get(&conn)?;
        let peer = ch.peer;
        (ch.connected && ch.link.phase() == Phase::Ready && !self.banned.contains(&peer)
            && !self.revoked.contains(&peer) && net.member(self.lobby, peer)
            && (net.is_friend(peer) || self.admissions.seats.get(&peer).is_some_and(|s| s.delegated && s.valid())))
            .then_some(peer)
    }

    pub(super) fn receive_referral(&mut self, net: &impl Transport, conn: Conn, data: &[u8]) -> Result<()> {
        if !self.host || data.len() != 28 || !data.starts_with(PREFIX) { return Err(DENY.into()); }
        let sender = self.sponsor(net, conn).ok_or(DENY)?;
        let target = u64::from_le_bytes(data[20..].try_into().map_err(|_| DENY)?);
        if target >> 56 != 1 || (target >> 52) & 15 != 1 || target as u32 == 0
            || target == sender || target == self.owner { return Err(DENY.into()); }
        let epoch = net.referral_epoch(self.lobby);
        // A policy change can race a previously legitimate send. Reject just
        // the grant, never interrupt the sender's active game for a stale UI.
        if self.can_invite(net) && epoch != 0 && data == frame(self.lobby, epoch, target)
            && !self.banned.contains(&target) && !self.revoked.contains(&target)
            && !self.admissions.seats.contains_key(&target) && self.admissions.pending.len() < 128 {
            self.admissions.pending.insert(target, (conn, Instant::now()));
        }
        Ok(())
    }

    pub(super) fn authorized(&self, net: &impl Transport, peer: Peer) -> bool {
        if !self.host {
            return peer == self.owner && (net.is_friend(peer) || self.admissions.delegated);
        }
        if let Some(seat) = self.admissions.seats.get(&peer).filter(|s| s.valid()) {
            return seat.delegated || net.is_friend(peer);
        }
        self.admissions.open && (net.is_friend(peer)
            || self.admissions.pending.get(&peer).is_some_and(|&(id, sent)| {
                sent.elapsed() < INVITE_TTL && self.sponsor(net, id).is_some()
            }))
    }
}
