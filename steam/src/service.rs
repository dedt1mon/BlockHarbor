//! Single owner of the social session. Only an authenticated transport peer
//! can be admitted. The port, policy and local player never come from the wire.
mod lan;
mod referrals;
mod skins;
use crate::transport::*;
use bh_sync::Game;
use bh_tunnel::{Link, Phase};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha512};
use std::collections::{BTreeMap, HashSet};
use std::net::{Ipv4Addr, TcpListener};
use std::sync::Arc;
use std::time::{Duration, Instant};

const INVITE_TTL: Duration = Duration::from_secs(180);
const INVITE_COOLDOWN: Duration = Duration::from_secs(12);
// A large modded game may still be loading after the invitation expires.
// Only the accepted intent retains this longer, room-scoped lifetime.
const ACCEPTED_JOIN_TTL: Duration = Duration::from_secs(300);
const JOIN_TTL: Duration = Duration::from_secs(30);
const DENY: &str = "NOT_ALLOWED";
const LOST: &str = "HOST_CLOSED";
const BAD: &str = "BAD_MANIFEST";

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Request {
    Status,
    Activity,
    Host {
        #[serde(default)]
        private: bool,
        game: Game,
        port: u16,
        pid: Option<u32>,
        limit: u32,
        manifest: String,
        skins: Option<skins::Config>,
    },
    Join {
        #[serde(default)]
        accepted: bool,
        inviter: Option<String>,
        friend: Option<String>,
        game: Game,
        lobby: String,
        skins: Option<skins::Config>,
    },
    Skins {
        skins: skins::Config,
    },
    SetInvitations {
        lobby: String,
        open: bool,
    },
    Invite {
        lobby: Option<String>,
        peer: Option<String>,
    },
    InviteGroup {
        lobby: String,
        owner: String,
        peers: Vec<String>,
    },
    Reinvite {
        lobby: String,
        peer: String,
    },
    Approve {
        peer: String,
        remember: bool,
    },
    Remove {
        peer: String,
        reason: String,
    },
    Manifest,
    Ready {
        hash: String,
        token: String,
        connection: u64,
    },
    AcceptAgain {
        lobby: String,
        peer: String,
        token: String,
    },
    Dismiss {
        lobby: String,
        peer: String,
    },
    Leave,
    Shutdown,
}
fn number(s: &str) -> Result<u64> {
    s.parse::<u64>()
        .ok()
        .filter(|n| *n != 0 && n.to_string() == s)
        .ok_or_else(|| DENY.into())
}
fn compatible(host: &Game, guest: &Game) -> bool {
    host.minecraft == guest.minecraft
        && host.loader == guest.loader
        && (host.loader_version.is_empty() || host.loader_version == guest.loader_version)
}

struct Channel {
    slot: u8,
    peer: Peer,
    connected: bool,
    link: Link,
    started: Instant,
}
impl Channel {
    fn can_reinvite(&self) -> bool {
        self.connected && self.link.phase() == Phase::Ready && self.link.play_stream().is_none()
    }
}
struct Room {
    host: bool,
    private: bool,
    admissions: referrals::Admissions,
    inviter: Option<Peer>,
    // Positive serial from an explicit acceptance, stable across redials.
    // A Rich Presence listing, a code and an invitation alone never arm it.
    accepted_join: Option<(u64, Instant)>,
    game: Game,
    lobby: u64,
    owner: Peer,
    token: String,
    port: u16,
    pid: Option<u32>,
    limit: usize,
    listener: Option<TcpListener>,
    discovery: lan::Discovery,
    buffer: Arc<Vec<u8>>,
    digest: String,
    channels: BTreeMap<Conn, Channel>,
    skins: skins::Sharing,
    banned: HashSet<Peer>,
    revoked: HashSet<Peer>,
    invitations: BTreeMap<Peer, Instant>,
    overlay: Option<Instant>,
    overlay_opened: bool,
    allowed: HashSet<Peer>,
    retry: Option<Instant>,
    attempt: usize,
    // Unlike the room token, this changes on every successful redial.
    connection: u64,
    started: Instant,
    last_check: Instant,
}
impl Room {
    fn new(game: Game, host: bool, lobby: u64) -> Self {
        Self {
            host,
            private: false,
            admissions: referrals::Admissions::new(),
            inviter: None,
            accepted_join: None,
            game,
            lobby,
            owner: 0,
            port: 0,
            pid: None,
            limit: 1,
            token: uuid::Uuid::new_v4().simple().to_string(),
            listener: None,
            discovery: lan::Discovery::default(),
            buffer: Arc::default(),
            digest: String::new(),
            channels: BTreeMap::new(),
            skins: skins::Sharing::default(),
            banned: HashSet::new(),
            revoked: HashSet::new(),
            invitations: BTreeMap::new(),
            overlay: None,
            overlay_opened: false,
            allowed: HashSet::new(),
            retry: None,
            attempt: 0,
            connection: 0,
            started: Instant::now(),
            last_check: Instant::now(),
        }
    }
    // Count pending and reconnecting lobby members too, not only tunnels with
    // a visible row. The Steam member count includes the owner.
    fn full(&self, members: &HashSet<Peer>) -> bool {
        (self.host && self.channels.len() >= self.limit) || members.len() > self.limit
    }
    fn eligible(&self, peer: Peer, members: &HashSet<Peer>) -> bool {
        self.owner != 0
            && members.contains(&self.owner)
            && !members.contains(&peer)
            && !self.banned.contains(&peer)
            && !self.channels.values().any(|c| c.peer == peer)
    }
    fn waiting_for_reply(&self, peer: Peer) -> bool {
        self.invitations
            .get(&peer)
            .is_some_and(|at| at.elapsed() < INVITE_COOLDOWN)
    }
    fn sent(&mut self, peer: Peer) {
        self.invitations
            .retain(|_, at| at.elapsed() < INVITE_COOLDOWN);
        self.invitations.insert(peer, Instant::now());
        if self.private {
            self.allowed.insert(peer);
        }
    }
    fn phase(&self) -> &'static str {
        if self.host {
            return if self.lobby == 0 {
                "creating"
            } else {
                "hosting"
            };
        }
        if self.retry.is_some() {
            return "reconnecting";
        }
        self.channels
            .values()
            .next()
            .map_or("joining", |c| match c.link.phase() {
                Phase::Connecting | Phase::Waiting => {
                    if c.connected {
                        "waiting"
                    } else {
                        "joining"
                    }
                }
                Phase::Syncing => "syncing",
                Phase::Matched => "compare",
                Phase::Ready => "ready",
            })
    }
    fn permitted(&self, net: &impl Transport, peer: Peer) -> Result<()> {
        if self.banned.contains(&peer) {
            return Err("BANNED".into());
        }
        if self.revoked.contains(&peer) {
            return Err("KICKED".into());
        }
        if self.lobby == 0
            || peer == 0
            || peer == net.me()
            || !self.authorized(net, peer)
            || !net.member(self.lobby, peer)
            || net.owner(self.lobby) != self.owner
            || !net.member(self.lobby, net.me())
            || (!self.host && self.owner != peer)
        {
            return Err(DENY.into());
        }
        Ok(())
    }
    fn incoming(&mut self, net: &mut impl Transport, conn: Conn, peer: Peer) -> Result<()> {
        if !self.host || self.channels.contains_key(&conn) {
            return Err(DENY.into());
        }
        self.permitted(net, peer)?;
        // Steam can report a lost link to the guest before the host receives
        // its close callback. Keep the existing channel intact. A retryable
        // refusal lets the same peer redial after the old slot is released.
        if self.channels.values().any(|c| c.peer == peer) {
            return Err("DISCONNECTED".into());
        }
        if self.channels.len() >= self.limit {
            return Err("FULL".into());
        }
        let mut link = Link::host_with_digest(
            APP_ID,
            self.lobby,
            self.game.clone(),
            self.buffer.clone(),
            self.port,
            self.digest.clone(),
        )?;
        if let Some(pid) = self.pid {
            link.pin_server(pid)?;
        }
        let slot = (1..=bh_tunnel::MAX_GUESTS as u8)
            .find(|s| self.channels.values().all(|c| c.slot != *s))
            .ok_or("FULL")?;
        self.skins.attach(&mut link,slot);
        net.accept(conn)?;
        self.admissions.admit(peer, !net.is_friend(peer));
        // The invitation was consumed. Allow a new explicit invitation
        // if this player subsequently disconnects from the world.
        self.invitations.remove(&peer);
        self.channels.insert(
            conn,
            Channel {
                slot,
                peer,
                connected: false,
                link,
                started: Instant::now(),
            },
        );
        Ok(())
    }
    fn dial(&mut self, net: &mut impl Transport) -> Result<()> {
        self.permitted(net, self.owner)?;
        let cached = (!self.buffer.is_empty()).then(|| self.buffer.clone());
        let mut link = Link::guest(APP_ID, self.lobby, self.game.clone(), cached)?;
        self.skins.attach(&mut link,0);
        let conn = net.connect(self.owner)?;
        self.connection += 1;
        self.channels.insert(
            conn,
            Channel {
                slot: 0,
                peer: self.owner,
                connected: false,
                link,
                started: Instant::now(),
            },
        );
        self.retry = None;
        Ok(())
    }
    // ConnectP2P can fail synchronously before a connection handle exists.
    // Use the same bounded retry budget on the initial dial and on redials.
    fn dial_or_retry(&mut self, net: &mut impl Transport) -> Result<()> {
        match self.dial(net) {
            Err(reason) if self.reconnect(&reason) => Ok(()),
            result => result,
        }
    }
    fn reconnect(&mut self, reason: &str) -> bool {
        if self.host
            || self.attempt >= 4
            || !matches!(reason, "DISCONNECTED" | "CONNECTION_FAILED" | "TIMEOUT")
        {
            return false;
        }
        self.discovery.suspend();
        self.retry = Some(Instant::now() + Duration::from_secs(1 << self.attempt));
        self.attempt += 1;
        self.started = Instant::now();
        true
    }
    fn detach(&mut self, conn: Conn, reason: &str) -> Option<Channel> {
        let ch = self.channels.remove(&conn)?;
        self.admissions.detach(conn, &ch);
        // The tunnel's explicit Leave can reach us before the SDK close,
        // which will then have no channel to detach. Retain the short seat
        // only for the same transient failures that the guest can redial.
        if self.host && !matches!(reason, "DISCONNECTED" | "CONNECTION_FAILED" | "TIMEOUT") {
            self.admissions.forget(ch.peer);
        }
        self.skins.detach(ch.slot);
        Some(ch)
    }
    fn remove(&mut self, net: &mut impl Transport, conn: Conn, reason: &str) {
        if let Some(ch) = self.detach(conn, reason) {
            if ch.connected {
                let _ = net.send(conn, &bh_tunnel::reject(reason));
            }
            net.close(conn, reason);
        }
    }
    fn receive(&mut self, net: &impl Transport, conn: Conn, data: &[u8]) -> Result<()> {
        if data.starts_with(referrals::PREFIX) {
            return self.receive_referral(net, conn, data);
        }
        // Recheck the authenticated peer at Hello, not only at transport
        // acceptance. No Steam lookup on the hot path of game traffic.
        if self.host {
            let ch = self.channels.get(&conn).ok_or(DENY)?;
            if ch.link.phase() == Phase::Connecting {
                self.permitted(net, ch.peer)?;
            }
        }
        let ch = self.channels.get_mut(&conn).ok_or(DENY)?;
        if !ch.connected {
            return Err(DENY.into());
        }
        ch.link.receive(data)?;
        if self.host
            && ch.link.phase() == Phase::Waiting
            && (!self.private
                || self.allowed.contains(&ch.peer)
                || self.overlay.is_some_and(|at| at.elapsed() < INVITE_TTL) && net.is_friend(ch.peer))
        {
            ch.link.approve()?;
        }
        if !self.host && ch.link.phase() == Phase::Matched {
            if ch.link.manifest_hash().as_ref() != Some(&self.digest) {
                return Err(BAD.into());
            }
            let list = ch.link.manifest().ok_or(BAD)?;
            if self.game.loader == "vanilla" {
                if !list.is_empty() {
                    return Err(BAD.into());
                }
                ch.link.ready()?;
            } else if !Arc::ptr_eq(&list, &self.buffer) {
                let parsed = bh_sync::parse(list.as_slice()).map_err(|_| BAD)?;
                if !compatible(&parsed.game, &self.game) {
                    return Err("VERSION_MISMATCH".into());
                }
            }
            self.buffer = list;
        }
        Ok(())
    }
    fn tick(&mut self, net: &mut impl Transport) -> Result<()> {
        if self.owner == 0 || self.lobby == 0 {
            if self.started.elapsed() > Duration::from_secs(35) {
                return Err("TIMEOUT".into());
            }
            return Ok(());
        }
        if self.last_check.elapsed() >= Duration::from_millis(800) {
            self.last_check = Instant::now();
            if net.owner(self.lobby) != self.owner || !net.member(self.lobby, net.me()) {
                return Err(LOST.into());
            }
            self.admissions.expire(net, self.lobby);
            let gone: Vec<_> = self
                .channels
                .iter()
                .filter(|(_, ch)| self.permitted(net, ch.peer).is_err())
                .map(|(&id, _)| id)
                .collect();
            for conn in gone {
                self.remove(net, conn, DENY);
                if !self.host {
                    return Err(LOST.into());
                }
            }
        }
        if self.retry.is_some_and(|at| Instant::now() >= at) {
            self.dial_or_retry(net)?;
        }
        if let Some(listener) = &self.listener {
            // Only a guest who passed friend, lobby policy, version and
            // manifest checks may see a local LAN server. A reconnect drops
            // the ready link and must pass those checks again.
            if !self.host
                && self.retry.is_none()
                && self
                    .channels
                    .values()
                    .any(|c| c.peer == self.owner && c.connected && c.link.phase() == Phase::Ready)
            {
                self.discovery.announce(listener, Instant::now());
            }
            for _ in 0..8 {
                let (socket, addr) = match listener.accept() {
                    Ok(pair) => pair,
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                    Err(_) => return Err("CONNECTION_FAILED".into()),
                };
                if addr.ip().is_loopback() {
                    if let Some(ch) = self
                        .channels
                        .values_mut()
                        .next()
                        .filter(|c| c.link.phase() == Phase::Ready)
                    {
                        let _ = ch.link.add_stream(socket);
                    }
                }
            }
        }
        self.resolve_offers(net, Instant::now());
        self.admissions.flush(net, self.lobby);
        self.skins.sync(self.host, &mut self.channels);
        let mut failed = vec![];
        for (&conn, ch) in &mut self.channels {
            if !ch.connected {
                if ch.started.elapsed() > Duration::from_secs(20) {
                    failed.push((conn, "TIMEOUT".to_string()));
                }
                continue;
            }
            if ch.link.phase() == Phase::Ready && ch.started.elapsed() > Duration::from_secs(30) {
                self.attempt = 0;
            }
            if !self.invitations.is_empty() && ch.link.streams() != 0 {
                self.invitations.remove(&ch.peer);
            }
            let mut step = || -> Result<()> {
                ch.link.tick()?;
                for _ in 0..16 {
                    let Some(data) = ch.link.outgoing() else {
                        break;
                    };
                    if !net.send(conn, data)? {
                        break;
                    }
                    ch.link.sent();
                }
                Ok(())
            };
            if let Err(e) = step() {
                failed.push((conn, e));
            }
        }
        for (conn, error) in failed {
            self.remove(net, conn, &error);
            if !self.host && !self.reconnect(&error) {
                return Err(error);
            }
        }
        Ok(())
    }
}

pub struct Service<T: Transport> {
    net: T,
    room: Option<Room>,
    invite: Option<(u64, Peer, bool, Instant)>,
    accepted_serial: u64,
    error: Option<String>,
    cache: Option<(String, Arc<Vec<u8>>)>,
    // A closed room retains no listener or authorization. Remember only
    // a local port hint so a legacy LAN list can reuse its existing row.
    last_endpoint: Option<(u64, Peer, u16)>,
}
impl<T: Transport> Service<T> {
    pub fn new(net: T) -> Self {
        Self {
            net,
            room: None,
            invite: None,
            accepted_serial: 0,
            error: None,
            cache: None,
            last_endpoint: None,
        }
    }
    fn leave(&mut self, reason: &str) {
        if let Some(mut room) = self.room.take() {
            if self.invite.is_some_and(|(id, ..)| id == room.lobby) {
                self.invite = None;
            }
            if !room.host && !room.buffer.is_empty() {
                self.cache = Some((room.digest.clone(), room.buffer.clone()));
            }
            let conns: Vec<_> = room.channels.keys().copied().collect();
            for c in conns {
                room.remove(&mut self.net, c, reason);
            }
            if room.host {
                room.admissions.close_early(&mut self.net, reason);
                self.net.unlisten();
            }
            self.net.leave();
        }
    }
    fn fail(&mut self, e: String) {
        self.leave(&e);
        self.error = Some(e);
    }
    pub fn tick(&mut self) -> Result<()> {
        let mut events = self.net.poll()?;
        // Steam dispatches incoming connections before draining the existing
        // peers' reliable messages. Process a simultaneous sponsor grant
        // before evaluating that request. Cross-poll arrivals use the bounded
        // unaccepted queue in referrals, never an implicit authorization.
        if self.room.as_ref().is_some_and(|r| r.host)
            && events.iter().any(|e| matches!(e, Event::Incoming { .. }))
            && events.iter().any(|e| matches!(e, Event::Message {data, ..} if data.starts_with(referrals::PREFIX)))
        {
            events.sort_by_key(|event| matches!(event, Event::Incoming { .. }));
        }
        for event in events {
            if let Err(e) = self.event(event) {
                self.fail(e);
            }
        }
        if let Some(r) = &mut self.room {
            if let Err(e) = r.tick(&mut self.net) {
                self.fail(e);
            }
        }
        Ok(())
    }
    fn event(&mut self, event: Event) -> Result<()> {
        let net = &mut self.net;
        if let Event::OverlayOpened = event {
            if let Some(room) = self.room.as_mut().filter(|r| r.host && r.admissions.open) {
                room.overlay_opened = true;
            }
            return Ok(());
        }
        if let Event::Invite {
            lobby,
            from,
            accepted,
        } = event
        {
            if let Some(room) = self.room.as_ref().filter(|r| r.lobby == lobby) {
                // A repeat requires a fresh notification *then* a decision.
                // Ignore duplicate click callbacks and never break a live
                // tunnel or rejoin a room on a stale event.
                if !room.host && room.owner == from && room.permitted(net, from).is_ok() {
                    if accepted {
                        let _ = self.accept_again(lobby, from, None);
                    } else {
                        self.invite = Some((lobby, from, false, Instant::now()));
                    }
                }
                return Ok(());
            }
            // Steam can notify more than one helper for the same account.
            // An occupied helper must never replay its sibling's click when
            // the current game closes. The selected idle worker handles it.
            if self.room.is_some() {
                return Ok(());
            }
            let pending = self
                .invite
                .is_some_and(|(_, _, yes, at)| yes && at.elapsed() < JOIN_TTL);
            if lobby != 0 && net.is_friend(from) && (accepted || !pending) {
                self.invite = Some((lobby, from, accepted, Instant::now()));
            }
            return Ok(());
        }
        if let Event::Incoming { conn, peer } = event {
            let result = self
                .room
                .as_mut()
                .ok_or_else(|| DENY.to_string())
                .and_then(|r| r.offer(net, conn, peer));
            if let Err(e) = result {
                net.close(conn, &e);
            }
            return Ok(());
        }
        if let Event::Error(e) = event {
            return Err(e);
        }
        let Some(r) = &mut self.room else {
            return Ok(());
        };
        match event {
            Event::Hosted(lobby) if r.host && r.lobby == 0 && lobby != 0 => {
                r.lobby = lobby;
                r.owner = net.me();
                if net.owner(lobby) != r.owner {
                    return Err(DENY.into());
                }
                net.listen()?;
            }
            Event::Joined { lobby, owner, info } if !r.host && r.lobby == lobby && r.owner == 0 => {
                if let Some(sender) = r.inviter.filter(|&sender| sender != owner) {
                    // Neither a code nor Rich Presence is a delegated invitation.
                    if r.accepted_join.is_none() || !net.is_friend(sender)
                        || !net.member(lobby, sender) || net.referral_epoch(lobby) == 0
                    {
                        return Err(DENY.into());
                    }
                    r.admissions.delegated = true;
                }
                r.limit = info.limit as usize;
                r.owner = owner;
                if !compatible(&info.game, &r.game) {
                    return Err("VERSION_MISMATCH".into());
                }
                r.digest = info.hash;
                if let Some((_, cached)) = self.cache.as_ref().filter(|(hash, _)| hash == &r.digest)
                {
                    r.buffer = cached.clone();
                }
                // 1.8 and several modded LAN lists retain old rows until
                // their screen closes. Rebind only for the same owner and
                // lobby. Never force reuse or take over an occupied port.
                let preferred = self
                    .last_endpoint
                    .filter(|&(id, host, port)| id == lobby && host == owner && port >= 1024)
                    .and_then(|(_, _, port)| TcpListener::bind((Ipv4Addr::LOCALHOST, port)).ok());
                let socket = match preferred {
                    Some(socket) => socket,
                    None => TcpListener::bind((Ipv4Addr::LOCALHOST, 0))
                        .map_err(|_| "CONNECTION_FAILED")?,
                };
                socket
                    .set_nonblocking(true)
                    .map_err(|_| "CONNECTION_FAILED")?;
                r.port = socket.local_addr().map_err(|_| "CONNECTION_FAILED")?.port();
                self.last_endpoint = Some((lobby, owner, r.port));
                r.listener = Some(socket);
                r.dial_or_retry(net)?;
            }
            Event::Connected { conn, peer } => {
                // A late event from a closed channel must not tear down
                // a different, newly authenticated session.
                let Some(channel) = r.channels.get(&conn) else {
                    net.close(conn, DENY);
                    return Ok(());
                };
                if channel.peer != peer || r.permitted(net, peer).is_err() {
                    net.close(conn, DENY);
                    r.detach(conn, DENY);
                    if !r.host {
                        return Err(DENY.into());
                    }
                } else if let Some(ch) = r.channels.get_mut(&conn) {
                    ch.connected = true;
                }
            }
            Event::Message { conn, data } if r.channels.contains_key(&conn) => {
                if let Err(e) = r.receive(net, conn, &data) {
                    r.remove(net, conn, &e);
                    if !r.host {
                        return Err(e);
                    }
                }
            }
            Event::Closed { conn, reason } => {
                r.admissions.cancel_early(conn);
                if r.detach(conn, &reason).is_some() && !r.host && !r.reconnect(&reason) {
                    return Err(reason);
                }
            }
            _ => {}
        }
        Ok(())
    }
    // Bind an explicit launcher decision to the same room AND immediate
    // friend that the user saw. An overlay join has a shorter lifetime and
    // must additionally have been confirmed in Steam itself.
    fn invite_sender(&self, lobby: u64, peer: Option<&str>) -> Result<Peer> {
        let (id, sender, confirmed, at) = self.invite.ok_or(DENY)?;
        let fresh = match peer {
            Some(peer) => number(peer)? == sender && at.elapsed() < INVITE_TTL,
            None => confirmed && at.elapsed() < JOIN_TTL,
        };
        if fresh && lobby == id && self.net.is_friend(sender) {
            Ok(sender)
        } else {
            Err(DENY.into())
        }
    }
    fn invite_group(&mut self, lobby: u64, owner: Peer, peers: Vec<String>) -> Result<Value> {
        let room = self
            .room
            .as_mut()
            .filter(|r| r.host && r.admissions.open && r.lobby == lobby && r.owner == owner)
            .ok_or(DENY)?;
        if peers.is_empty()
            || peers.len() > bh_tunnel::MAX_GUESTS as usize
            || owner != self.net.me()
            || self.net.owner(lobby) != owner
        {
            return Err(DENY.into());
        }
        // Parse the entire selection before sending anything. IDs always
        // travel as strings; neither display names nor JS numbers identify a user.
        let targets = peers
            .iter()
            .map(|id| number(id))
            .collect::<Result<Vec<_>>>()?;
        let mut members = self.net.members(lobby);
        if !members.contains(&owner) {
            return Err(DENY.into());
        }
        members.extend(room.channels.values().map(|channel| channel.peer));
        let vacancies = room.limit.saturating_sub(members.len() - 1);
        let mut seen = HashSet::new();
        let mut sent = vec![];
        let mut skipped = vec![];
        for (id, peer) in peers.into_iter().zip(targets) {
            if !seen.insert(peer) {
                continue;
            }
            // The SDK rechecks current ownership, friendship, presence and
            // membership immediately before InviteUserToLobby. A failed send
            // consumes neither a seat, a private grant nor a cooldown.
            if sent.len() >= vacancies
                || room.revoked.contains(&peer)
                || !room.eligible(peer, &members)
                || room.waiting_for_reply(peer)
                || room.private && room.allowed.len() >= 256 && !room.allowed.contains(&peer)
                || !self.net.is_friend(peer)
                || self.net.invite(lobby, Some(peer), false).is_err()
            {
                skipped.push(id);
            } else {
                room.sent(peer);
                sent.push(id);
            }
        }
        let mut state = self.state();
        state["inviteResult"] = json!({"sent":sent,"skipped":skipped});
        Ok(state)
    }
    fn accept_again(&mut self, lobby: u64, peer: Peer, token: Option<&str>) -> Result<()> {
        let (id, sender, clicked, since) = self.invite.ok_or(DENY)?;
        let room = self.room.as_mut().ok_or(DENY)?;
        if clicked
            || id != lobby
            || sender != peer
            || since.elapsed() >= INVITE_TTL
            || room.host
            || room.lobby != lobby
            || room.owner != peer
            || token.is_some_and(|key| key != room.token)
        {
            return Err(DENY.into());
        }
        room.permitted(&self.net, peer)?;
        self.invite = None;
        if room
            .channels
            .values()
            .any(|c| c.link.play_stream().is_some())
        {
            // Already in the world. Do not retain a new intent for later.
            return Ok(());
        }
        self.accepted_serial = self.accepted_serial.checked_add(1).ok_or(DENY)?;
        room.inviter = Some(peer);
        room.accepted_join = Some((self.accepted_serial, Instant::now()));
        Ok(())
    }
    pub fn request(&mut self, req: Request) -> Result<Value> {
        match req {
            Request::Status => {}
            Request::Activity => {
                // A minimized launcher needs no friends list or skin data.
                let room = self.room.as_ref();
                let accepted = self
                    .invite
                    .filter(|(_, peer, yes, time)| {
                        *yes && time.elapsed() < JOIN_TTL && self.net.is_friend(*peer)
                    })
                    .map(|(l, _, _, _)| l.to_string());
                // Only the ready guest side of the current room owns a
                // loopback listener. Never expose the host Minecraft port.
                let guest_port = room
                    .filter(|r| !r.host && r.phase() == "ready" && r.port >= 1024)
                    .map(|r| r.port);
                let join = room
                    .filter(|_| guest_port.is_some())
                    .and_then(|r| r.accepted_join)
                    .filter(|(_, at)| at.elapsed() < ACCEPTED_JOIN_TTL)
                    .map(|(n, _)| n);
                return Ok(
                    json!({"accepted":accepted,"guestPort":guest_port,"acceptedJoin":join,
                    "canInvite":room.is_some_and(|r| r.can_invite(&self.net)),
                    "guestPlaying":guest_port.is_some() && room.is_some_and(|r|
                        r.channels.values().any(|ch| ch.connected && ch.link.play_stream().is_some())),
                    "lobby":room.filter(|r|r.lobby!=0).map(|r|r.lobby.to_string()),
                    "overlay":room.is_some_and(|r|r.overlay_opened),"automatic":room.is_some_and(|r|r.inviter.is_some()),"phase":room.map(|r|r.phase()),"host":room.is_some_and(|r|r.host),
                    "connection":room.map(|r|r.connection),"token":room.map(|r|r.token.as_str())}),
                );
            }
            Request::Leave | Request::Shutdown => {
                self.leave(LOST);
                self.error = None;
            }
            Request::AcceptAgain { lobby, peer, token } => {
                self.accept_again(number(&lobby)?, number(&peer)?, Some(&token))?;
            }
            Request::Dismiss { lobby, peer } => {
                self.invite_sender(number(&lobby)?, Some(&peer))?;
                self.invite = None;
            }
            Request::Host {
                game,
                private,
                port,
                pid,
                limit,
                manifest,
                skins,
            } => {
                if self.room.is_some()
                    || !(1..=bh_tunnel::MAX_GUESTS).contains(&limit)
                    || port < 1024
                {
                    return Err(DENY.into());
                }
                if game.loader == "vanilla" {
                    if !manifest.is_empty() {
                        return Err(BAD.into());
                    }
                } else if bh_sync::parse(manifest.as_bytes()).map_err(|_| BAD)?.game != game {
                    return Err(BAD.into());
                }
                let mut r = Room::new(game, true, 0);
                r.skins.configure(skins.unwrap_or_default())?;
                r.port = port;
                r.pid = pid;
                r.limit = limit as usize;
                r.buffer = Arc::new(manifest.into_bytes());
                r.digest = hex::encode(Sha512::digest(r.buffer.as_slice()));
                let info = HostInfo {
                    name: "BlockHarbor".into(),
                    game: r.game.clone(),
                    limit,
                    hash: r.digest.clone(),
                };
                r.private = private;
                self.net.host(&info, private)?;
                self.invite = None;
                self.error = None;
                self.room = Some(r);
            }
            Request::Join {
                game,
                lobby,
                skins,
                accepted,
                inviter,
                friend,
            } => {
                if self.room.is_some() {
                    return Err(DENY.into());
                }
                let lobby = number(&lobby)?;
                let mut room = Room::new(game, false, lobby);
                if let Some(id) = friend {
                    // Never follow a stale or spoofed Rich Presence entry.
                    // Joined checks Steam's actual lobby owner again.
                    let peer = number(&id)?;
                    if accepted
                        || inviter.is_some()
                        || !self.net.is_friend(peer)
                        || !self.net.friends().iter().any(|row| {
                            row.online
                                && row.id == id
                                && row.lobby.as_deref() == Some(&lobby.to_string())
                        })
                    {
                        return Err(DENY.into());
                    }
                    room.inviter = Some(peer);
                } else if accepted && inviter.is_some() {
                    return Err(DENY.into());
                } else if accepted || inviter.is_some() {
                    room.inviter = Some(self.invite_sender(lobby, inviter.as_deref())?);
                    self.accepted_serial = self.accepted_serial.checked_add(1).ok_or(DENY)?;
                    room.accepted_join = Some((self.accepted_serial, Instant::now()));
                }
                room.skins.configure(skins.unwrap_or_default())?;
                if let Some(sender) = room.inviter.filter(|_| room.accepted_join.is_some()) {
                    self.net.join_invited(lobby, sender)?;
                } else {
                    self.net.join(lobby)?;
                }
                self.room = Some(room);
                self.error = None;
                self.invite = None;
            }
            Request::Skins { skins } => {
                let room = self.room.as_mut().ok_or(DENY)?;
                room.skins.configure(skins)?;
                room.skins.sync(room.host, &mut room.channels);
            }
            Request::SetInvitations { lobby, open } => {
                let room = self.room.as_mut().ok_or(DENY)?;
                room.set_invitations(&mut self.net, number(&lobby)?, open)?;
            }
            Request::Invite { lobby: Some(lobby), peer: Some(peer) }
                if self.room.as_ref().is_some_and(|r| !r.host) =>
            {
                let room = self.room.as_mut().ok_or(DENY)?;
                room.invite_friend(&mut self.net, number(&lobby)?, number(&peer)?)?;
            }
            Request::Reinvite { lobby, peer } => {
                let lobby = number(&lobby)?;
                let peer = number(&peer)?;
                // No new seat, connection or permission. An existing guest
                // can get a new invite even when the lobby is at capacity.
                let room = self
                    .room
                    .as_mut()
                    .filter(|r| r.host && r.admissions.open && r.lobby == lobby)
                    .ok_or(DENY)?;
                room.permitted(&self.net, peer)?;
                if !self.net.is_friend(peer) || room.waiting_for_reply(peer)
                    || !room
                        .channels
                        .values()
                        .any(|c| c.peer == peer && c.can_reinvite())
                {
                    return Err(DENY.into());
                }
                self.net.invite(lobby, Some(peer), true)?;
                // Repeating an invitation to a current guest never extends
                // permission to enter the room again after they leave.
                room.invitations.insert(peer, Instant::now());
            }
            Request::InviteGroup {
                lobby,
                owner,
                peers,
            } => {
                return self.invite_group(number(&lobby)?, number(&owner)?, peers);
            }
            Request::Invite {
                lobby: expected,
                peer,
            } => {
                let room = self
                    .room
                    .as_ref()
                    .filter(|r| r.host && r.admissions.open && r.lobby != 0)
                    .ok_or(DENY)?;
                let lobby = room.lobby;
                // The host may have switched worlds while a button was visible.
                if expected
                    .as_deref()
                    .map(number)
                    .transpose()?
                    .is_some_and(|n| n != lobby)
                {
                    return Err(DENY.into());
                }
                let members = self.net.members(lobby);
                if room.full(&members) {
                    return Err("FULL".into());
                }
                let id = peer.as_deref().map(number).transpose()?;
                if id.is_some_and(|p| {
                    !room.eligible(p, &members)
                        || !self.net.is_friend(p)
                        || room.waiting_for_reply(p)
                }) {
                    return Err(DENY.into());
                }
                if room.private
                    && id.is_some_and(|p| !room.allowed.contains(&p) && room.allowed.len() >= 256)
                {
                    return Err("FULL".into());
                }
                self.net.invite(lobby, id, false)?;
                // Friends-only lobbies accept all verified, non-revoked
                // members. Only a successful targeted invite undoes a kick.
                // A private Steam lobby still admits invitees only.
                let room = self.room.as_mut().ok_or(DENY)?;
                if let Some(peer) = id {
                    room.revoked.remove(&peer);
                    room.sent(peer);
                } else {
                    room.overlay_opened = false;
                    if room.private {
                        room.overlay = Some(Instant::now());
                    }
                }
            }
            Request::Approve { peer, remember } => {
                let peer = number(&peer)?;
                let room = self.room.as_mut().filter(|r| r.host).ok_or(DENY)?;
                room.permitted(&self.net, peer)?;
                let ch = room
                    .channels
                    .values_mut()
                    .find(|c| c.peer == peer)
                    .ok_or(DENY)?;
                ch.link.approve()?;
                if remember && room.allowed.len() < 256 {
                    room.allowed.insert(peer);
                }
            }
            Request::Remove { peer, reason } => {
                let peer = number(&peer)?;
                if !matches!(reason.as_str(), "KICKED" | "NOT_ALLOWED" | "BANNED") {
                    return Err(DENY.into());
                }
                let r = self.room.as_mut().filter(|r| r.host).ok_or(DENY)?;
                let conn = r
                    .channels
                    .iter()
                    .find(|(_, c)| c.peer == peer)
                    .map(|(&id, _)| id)
                    .ok_or(DENY)?;
                r.allowed.remove(&peer);
                r.admissions.forget(peer);
                if reason == "BANNED" {
                    if r.banned.len() >= 1024 {
                        return Err("FULL".into());
                    }
                    r.banned.insert(peer);
                } else {
                    // Only an explicit local host action adds an entry.
                    // The room owns these IDs and drops them when closed.
                    r.revoked.insert(peer);
                }
                r.remove(&mut self.net, conn, &reason);
            }
            Request::Manifest => {
                let room = self
                    .room
                    .as_ref()
                    .filter(|r| !r.host && r.phase() == "compare")
                    .ok_or(DENY)?;
                let bytes = std::str::from_utf8(&room.buffer).map_err(|_| BAD)?;
                return Ok(
                    json!({"manifest":bytes,"token":room.token,"hash":room.digest,"connection":room.connection}),
                );
            }
            Request::Ready {
                hash,
                token,
                connection,
            } => {
                let r = self
                    .room
                    .as_mut()
                    .filter(|r| {
                        !r.host
                            && r.token == token
                            && r.digest == hash
                            && r.connection == connection
                    })
                    .ok_or(DENY)?;
                r.channels.values_mut().next().ok_or(DENY)?.link.ready()?;
            }
        }
        Ok(self.state())
    }
    fn state(&self) -> Value {
        let r = self.room.as_ref();
        let phase = r.map_or("idle", Room::phase);
        let role = r.map_or("idle", |r| if r.host { "host" } else { "guest" });
        let skins = r.map_or_else(
            || json!({"peers":[],"error":null,"supported":false}),
            |r| r.skins.state(&r.channels),
        );
        let mut stats = Stats::default();
        let mut guests = vec![];
        let mut visits = vec![];
        if let Some(room) = r {
            for (&conn, ch) in &room.channels {
                if let Some(stream) = ch.link.play_stream() {
                    let guest = if room.host { ch.peer } else { self.net.me() };
                    visits.push(
                        json!({"stream":format!("{conn:?}/{stream}"), "guest":self.net.name(guest),
                        "peer":ch.peer.to_string(),"name":self.net.name(ch.peer)}),
                    );
                }
                let mut metrics = self.net.stats(conn);
                metrics.ping_ms = metrics.ping_ms.or(ch.link.ping_ms());
                if !room.host {
                    stats = metrics;
                    continue;
                }
                let stage = match ch.link.phase() {
                    Phase::Connecting => continue,
                    Phase::Waiting => "waiting",
                    Phase::Syncing | Phase::Matched => "syncing",
                    Phase::Ready => "ready",
                };
                guests.push(json!({"id":ch.peer.to_string(),"name":self.net.name(ch.peer),"phase":stage,"stats":metrics,"streams":ch.link.streams(),"canReinvite":room.admissions.open && ch.can_reinvite() && self.net.is_friend(ch.peer)}));
            }
        }
        let invite = self
            .invite
            .filter(|(_,p,_,at)|self.net.is_friend(*p)&&at.elapsed()<INVITE_TTL)
            .map(|(l,p,accepted,at)| json!({"lobby":l.to_string(),"name":self.net.name(p),"peer":p.to_string(),"accepted":accepted&&at.elapsed()<JOIN_TTL}));
        let members = r
            .filter(|room| room.lobby != 0)
            .map(|room| self.net.members(room.lobby))
            .unwrap_or_default();
        let host = r.filter(|r| r.host);
        let inviting = r.filter(|room| room.can_invite(&self.net));
        let full = r.is_some_and(|room| room.full(&members));
        let roster = self.net.contacts(inviting.is_some());
        let mut friends = Vec::with_capacity(roster.len());
        let mut contacts = Vec::with_capacity(roster.len());
        for friend in roster.iter() {
            let Ok(peer) = number(&friend.id) else {
                continue;
            };
            let status = if !friend.online {
                "offline"
            } else if friend.playing {
                "playing"
            } else {
                "online"
            };
            contacts.push(json!({"id":friend.id,"name":friend.name,"status":status,
                "member":members.contains(&peer)}));
            if inviting.is_none_or(|room| {
                !full && room.lobby != 0 && friend.online && room.eligible(peer, &members)
            }) {
                friends.push(friend);
            }
        }
        let owner = r
            .map(|r| r.owner)
            .filter(|p| *p > 0)
            .unwrap_or_else(|| self.net.me());
        json!({"connected":true,"phase":phase,"role":role,"name":self.net.name(owner),
        "canInvite":inviting.is_some(),"invitationsOpen":host.is_some_and(|room|room.admissions.open),
        "private":r.is_some_and(|r|r.private),"token":r.map_or("",|r|r.token.as_str()),"lobby":r.filter(|r|r.lobby!=0).map(|r|r.lobby.to_string()).unwrap_or_default(),
        "port":r.filter(|r|r.host || phase=="ready").map(|r|r.port),"stats":stats,"invite":invite,
        "removed":host.map(|room|room.revoked.iter().chain(room.banned.iter()).map(u64::to_string).collect::<Vec<_>>()).unwrap_or_default(),
        "selfId": self.net.me().to_string(),"contacts":contacts,
        "_visits":visits,"error":self.error,"friends":friends,"full":full,"guests":guests,"skins":skins})
    }
}
impl<T: Transport> Drop for Service<T> {
    fn drop(&mut self) {
        self.leave(LOST);
    }
}
#[cfg(test)]
mod tests;
