//! Steam is initialized only in the opt-in worker. No SDK context, callback
//! pointer or raw diagnostic crosses the worker boundary.
mod client;
mod net;

use crate::lobby::Lobby;
use crate::transport::{Conn, Event, Friend, HostInfo, Peer, Result, Stats, Transport, APP_ID};
use client::{Client, OFFLINE};
use net::Net;
use std::cell::RefCell;
use std::collections::BTreeMap;
use std::rc::Rc;
use std::time::{Duration, Instant};
use steamworks_sys::{self as ffi, ESteamNetworkingConnectionState::*};

// Leave a small bounded allowance for connections pending admission or
// disconnect. Room::incoming separately enforces the published guest count.
const MAX_CONNECTIONS: usize = bh_tunnel::MAX_GUESTS as usize + 8;
const MAX_BATCH: usize = 256 * 1024;

// Keep these stable. Steam's 1000..=1999 domain is reserved for application
// close codes. Never trust a remote debug string as a local error or UI text.
const REASONS: [&str; 12] = [
    "DISCONNECTED",
    "NOT_ALLOWED",
    "BANNED",
    "FULL",
    "WORLD_NOT_OPEN",
    "VERSION_MISMATCH",
    "PROTO_MISMATCH",
    "HOST_CLOSED",
    "TIMEOUT",
    "KICKED",
    "BAD_MANIFEST",
    "RELAY_UNAVAILABLE",
];

fn reason_code(reason: &str) -> i32 {
    1000 + REASONS
        .iter()
        .position(|&s| s == reason)
        .unwrap_or_default() as i32
}

fn reason_name(code: i32) -> &'static str {
    match code {
        1000..=1999 => REASONS
            .get((code - 1000) as usize)
            .copied()
            .unwrap_or(REASONS[0]),
        3002..=3004 | 5006 => "RELAY_UNAVAILABLE",
        4001 | 5003 => "TIMEOUT",
        3005 | 4002 | 4003 => "NOT_ALLOWED",
        4006 => "PROTO_MISMATCH",
        _ => REASONS[0],
    }
}

fn loss_pct(quality: f32) -> Option<u32> {
    (0.0..=1.0)
        .contains(&quality)
        .then(|| ((1.0 - quality) * 100.0).round() as u32)
}

type Change = ffi::SteamNetConnectionStatusChangedCallback_t;

// SAFETY: raw must be the current result from GetNextCallback. Its payload
// can be unaligned, and must be copied before the next dispatch.
unsafe fn read_change(raw: &ffi::CallbackMsg_t) -> Result<Change> {
    if raw.m_iCallback != ffi::SteamNetConnectionStatusChangedCallback_t_k_iCallback as i32
        || raw.m_cubParam as usize != std::mem::size_of::<Change>()
        || raw.m_pubParam.is_null()
    {
        return Err(OFFLINE.into());
    }
    // SAFETY: callback type, byte count and pointer were validated above.
    Ok(unsafe { raw.m_pubParam.cast::<Change>().read_unaligned() })
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    Incoming,
    Connecting,
    Connected,
}

struct Link {
    peer: Peer,
    inbound: bool,
    phase: Phase,
}

impl Link {
    fn accepts_connected(&self, info: &ffi::SteamNetConnectionInfo_t) -> bool {
        self.phase == Phase::Connecting
            && net::peer(info.m_identityRemote) == Some(self.peer)
            && net::secure(info.m_nFlags)
    }
}

struct Sockets {
    net: Net,
    listener: Option<ffi::HSteamListenSocket>,
    links: BTreeMap<Conn, Link>,
}

impl Sockets {
    fn close(&mut self, conn: Conn, reason: &str) {
        if self.links.remove(&conn).is_some() {
            self.net.close(conn, reason_code(reason));
        }
    }

    fn fail(&mut self, conn: Conn, reason: &str, events: &mut Vec<Event>) {
        if self.links.contains_key(&conn) {
            self.close(conn, reason);
            events.push(Event::Closed {
                conn,
                reason: reason.into(),
            });
        }
    }

    fn stop_listening(&mut self) {
        if let Some(listener) = self.listener.take() {
            // Close children first to ensure the explicit reason is sent.
            self.links.retain(|&conn, link| {
                if link.inbound {
                    self.net.close(conn, reason_code("HOST_CLOSED"));
                }
                !link.inbound
            });
            self.net.close_listener(listener);
        }
    }

    fn changed(&mut self, change: Change, me: Peer, lobby: &Lobby, out: &mut Vec<Event>) {
        let conn = change.m_hConn;
        let info = change.m_info;
        if conn == ffi::k_HSteamNetConnection_Invalid {
            return;
        }
        match info.m_eState {
            k_ESteamNetworkingConnectionState_Connecting
                if info.m_hListenSocket != ffi::k_HSteamListenSocket_Invalid
                    && change.m_eOldState == k_ESteamNetworkingConnectionState_None
                    && !self.links.contains_key(&conn) =>
            {
                // A callback for another listener is not ours to accept
                // or close. Reject invalid peers only on our own listener.
                if self.listener != Some(info.m_hListenSocket) {
                    return;
                }
                let Some(peer) =
                    net::peer(info.m_identityRemote).filter(|&p| p != me)
                else {
                    self.net.close(conn, reason_code("NOT_ALLOWED"));
                    return;
                };
                if !lobby.candidate(peer) {
                    let reason = if lobby.awaiting_membership(peer) {
                        "DISCONNECTED"
                    } else { "NOT_ALLOWED" };
                    self.net.close(conn, reason_code(reason));
                    return;
                }
                if self.links.len() >= MAX_CONNECTIONS {
                    self.net.close(conn, reason_code("FULL"));
                    return;
                }
                self.links.insert(
                    conn,
                    Link {
                        peer,
                        inbound: true,
                        phase: Phase::Incoming,
                    },
                );
                // Session logic verifies active lobby membership, bans and slots
                // before accepting or sending any game data.
                out.push(Event::Incoming { conn, peer });
            }
            k_ESteamNetworkingConnectionState_Connected => {
                let Some(link) = self.links.get_mut(&conn) else {
                    return;
                };
                if !link.accepts_connected(&info) || !lobby.candidate(link.peer) {
                    self.fail(conn, "NOT_ALLOWED", out);
                    return;
                }
                link.phase = Phase::Connected;
                out.push(Event::Connected {
                    conn,
                    peer: link.peer,
                });
            }
            k_ESteamNetworkingConnectionState_ClosedByPeer
            | k_ESteamNetworkingConnectionState_ProblemDetectedLocally
            | k_ESteamNetworkingConnectionState_None => {
                // Even remotely closed handles require local CloseConnection.
                self.fail(conn, reason_name(info.m_eEndReason), out);
            }
            _ => {}
        }
    }

    fn receive(&mut self, out: &mut Vec<Event>) {
        let active: Vec<_> = self
            .links
            .iter()
            .filter_map(|(&conn, link)| (link.phase == Phase::Connected).then_some(conn))
            .collect();
        for conn in active {
            let mut bytes = 0;
            for _ in 0..32 {
                match self.net.recv(conn) {
                    Ok(Some(data)) => {
                        bytes += data.len();
                        out.push(Event::Message { conn, data });
                        if bytes >= MAX_BATCH {
                            break;
                        }
                    }
                    Ok(None) => break,
                    Err(reason) => {
                        self.fail(conn, reason, out);
                        break;
                    }
                }
            }
        }
    }
}

pub(crate) struct Sdk {
    sockets: Sockets,
    lobby: Lobby,
    checked: Instant,
    contacts: RefCell<Option<(Instant, bool, Rc<[Friend]>)>>,
    // Last field so all dependent objects drop before SteamAPI_Shutdown.
    client: Client,
}

impl Sdk {
    pub(crate) fn new() -> Result<Self> {
        let client = Client::start()?;
        // SAFETY: initialized client stays alive on the same thread for all calls.
        let net = unsafe { Net::new()? };
        let lobby = Lobby::new()?;
        Ok(Self {
            sockets: Sockets {
                net,
                listener: None,
                links: BTreeMap::new(),
            },
            lobby,
            checked: Instant::now(),
            contacts: RefCell::default(),
            client,
        })
    }
}

impl Drop for Sdk {
    fn drop(&mut self) {
        self.sockets.stop_listening();
        for conn in std::mem::take(&mut self.sockets.links).into_keys() {
            self.sockets.net.close(conn, reason_code("DISCONNECTED"));
        }
        self.lobby.leave();
    }
}

impl Transport for Sdk {
    fn poll(&mut self) -> Result<Vec<Event>> {
        if self.checked.elapsed() >= Duration::from_secs(1) {
            self.client.check()?;
            self.checked = Instant::now();
        }
        let mut events = Vec::new();
        let me = self.client.me;
        self.client.dispatch(|raw, pipe| {
            if raw.m_iCallback == ffi::SteamNetConnectionStatusChangedCallback_t_k_iCallback as i32
            {
                // SAFETY: dispatch owns this live callback until this closure returns.
                let change = unsafe { read_change(raw)? };
                self.sockets.changed(change, me, &self.lobby, &mut events);
            } else {
                // SAFETY: callback parameters are live for this call and the
                // same pipe can retrieve its API result before release.
                unsafe { self.lobby.callback(raw, pipe, &mut events) };
            }
            Ok(())
        })?;
        self.lobby.tick(&mut events);
        self.sockets.receive(&mut events);
        Ok(events)
    }

    fn me(&self) -> Peer {
        self.client.me
    }
    fn name(&self, peer: Peer) -> String {
        self.lobby.name(peer)
    }
    fn friends(&self) -> Vec<Friend> {
        self.lobby.friends()
    }
    fn contacts(&self, hosting: bool) -> Rc<[Friend]> {
        // Several UI requests can land during one Steam dispatch. Reuse
        // one list for display only, never as an invitation permission.
        let mut cache = self.contacts.borrow_mut();
        if let Some((at, mode, entries)) = cache.as_ref() {
            if *mode == hosting && at.elapsed() < Duration::from_secs(1) {
                return entries.clone();
            }
        }
        let entries: Rc<[Friend]> = self.friends().into();
        *cache = Some((Instant::now(), hosting, entries.clone()));
        entries
    }
    fn is_friend(&self, peer: Peer) -> bool {
        self.lobby.is_friend(peer)
    }
    fn members(&self, lobby: u64) -> std::collections::HashSet<Peer> {
        self.lobby.members(lobby)
    }
    fn member(&self, lobby: u64, peer: Peer) -> bool {
        self.lobby.member(lobby, peer)
    }
    fn owner(&self, lobby: u64) -> Peer {
        self.lobby.owner(lobby)
    }
    fn host(&mut self, info: &HostInfo, private: bool) -> Result<()> {
        self.lobby.host(info, private)
    }
    fn join(&mut self, lobby: u64) -> Result<()> {
        self.lobby.join(lobby, None)
    }
    fn join_invited(&mut self, lobby: u64, sender: Peer) -> Result<()> {
        self.lobby.join(lobby, Some(sender))
    }
    fn referral_epoch(&self, lobby: u64) -> u64 {
        self.lobby.referral_epoch(lobby)
    }
    fn set_invitations(&mut self, lobby: u64, open: bool) -> Result<()> {
        self.lobby.set_invitations(lobby, open)
    }
    fn leave(&mut self) {
        self.contacts.get_mut().take();
        self.lobby.leave()
    }
    fn invite(&mut self, lobby: u64, peer: Option<Peer>, repeat: bool) -> Result<()> {
        self.lobby.invite(lobby, peer, repeat)
    }

    fn listen(&mut self) -> Result<()> {
        if self.sockets.listener.is_none() {
            self.sockets.listener = Some(self.sockets.net.listen(self.lobby.virtual_port()?)?);
        }
        Ok(())
    }

    fn unlisten(&mut self) {
        self.sockets.stop_listening();
    }

    fn connect(&mut self, peer: Peer) -> Result<Conn> {
        if !net::is_player(peer) || peer == self.me() || !self.lobby.candidate(peer) {
            return Err("NOT_ALLOWED".into());
        }
        if self.sockets.links.len() >= MAX_CONNECTIONS {
            return Err("FULL".into());
        }
        let conn = self.sockets.net.connect(peer, self.lobby.virtual_port()?)?;
        self.sockets.links.insert(
            conn,
            Link {
                peer,
                inbound: false,
                phase: Phase::Connecting,
            },
        );
        Ok(conn)
    }

    fn accept(&mut self, conn: Conn) -> Result<()> {
        let Some(link) = self.sockets.links.get_mut(&conn) else {
            return Err("DISCONNECTED".into());
        };
        if link.phase != Phase::Incoming {
            return Err("NOT_ALLOWED".into());
        }
        if !self.lobby.candidate(link.peer) {
            self.sockets.close(conn, "NOT_ALLOWED");
            return Err("NOT_ALLOWED".into());
        }
        if let Err(reason) = self.sockets.net.accept(conn) {
            self.sockets.close(conn, reason);
            return Err(reason.into());
        }
        link.phase = Phase::Connecting;
        Ok(())
    }

    fn close(&mut self, conn: Conn, reason: &str) {
        self.sockets.close(conn, reason);
    }

    fn send(&mut self, conn: Conn, data: &[u8]) -> Result<bool> {
        if self
            .sockets
            .links
            .get(&conn)
            .is_none_or(|link| link.phase != Phase::Connected)
        {
            return Err("DISCONNECTED".into());
        }
        Ok(self.sockets.net.send(conn, data)?)
    }

    fn stats(&self, conn: Conn) -> Stats {
        let mut stats = Stats {
            route: "unknown".into(),
            ..Stats::default()
        };
        if !self.sockets.links.contains_key(&conn) {
            return stats;
        }
        if let Some(s) = self.sockets.net.status(conn) {
            stats.ping_ms = u32::try_from(s.m_nPing).ok();
            stats.loss_pct = loss_pct(s.m_flConnectionQualityLocal);
        }
        if self
            .sockets
            .net
            .info(conn)
            .is_some_and(|s| s.m_nFlags & ffi::k_nSteamNetworkConnectionInfoFlags_Relayed != 0)
        {
            stats.route = "relay".into();
        }
        stats
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn close_codes_are_bounded_and_round_trip() {
        for reason in REASONS {
            let code = reason_code(reason);
            assert!((1000..=1999).contains(&code));
            assert_eq!(reason_name(code), reason);
        }
        for unknown in [-1, 0, 1999, 5001, i32::MAX] {
            assert_eq!(reason_name(unknown), "DISCONNECTED");
        }
        assert_eq!(reason_name(4001), "TIMEOUT");
        assert_eq!(reason_name(5006), "RELAY_UNAVAILABLE");
        assert_eq!(reason_name(4003), "NOT_ALLOWED");
        assert_eq!(reason_name(reason_code("untrusted detail")), "DISCONNECTED");
    }

    #[test]
    fn unknown_quality_is_not_zero_loss() {
        for unavailable in [-1.0, 1.1, f32::NAN, f32::INFINITY] {
            assert_eq!(loss_pct(unavailable), None);
        }
        assert_eq!(loss_pct(0.0), Some(100));
        assert_eq!(loss_pct(1.0), Some(0));
        assert_eq!(loss_pct(0.963), Some(4));
    }

    #[test]
    fn callback_copy_checks_the_abi_and_accepted_peer() {
        const ID: u64 = 0x0110_0001_0000_0001;
        // SAFETY: the two state fields and remote identity type have valid
        // zero variants. All other fields are numeric arrays or scalars.
        let mut change: Change = unsafe { std::mem::zeroed() };
        change.m_hConn = 9;
        change.m_info.m_eState = k_ESteamNetworkingConnectionState_Connected;
        change.m_info.m_identityRemote.m_eType =
            ffi::ESteamNetworkingIdentityType::k_ESteamNetworkingIdentityType_SteamID;
        change.m_info.m_identityRemote.m_cbSize = 8;
        change.m_info.m_identityRemote.__bindgen_anon_1.m_steamID64 = ID;
        let mut raw = ffi::CallbackMsg_t {
            m_hSteamUser: 1,
            m_iCallback: ffi::SteamNetConnectionStatusChangedCallback_t_k_iCallback as i32,
            m_pubParam: std::ptr::addr_of_mut!(change).cast(),
            m_cubParam: std::mem::size_of::<Change>() as i32,
        };
        // SAFETY: change owns the properly initialized payload throughout.
        let mut copy = unsafe { read_change(&raw) }.unwrap();
        let mut link = Link {
            peer: ID,
            inbound: true,
            phase: Phase::Incoming,
        };
        assert!(!link.accepts_connected(&copy.m_info));
        link.phase = Phase::Connecting;
        assert!(link.accepts_connected(&copy.m_info));
        link.peer += 1;
        assert!(!link.accepts_connected(&copy.m_info));
        link.peer = ID;
        copy.m_info.m_nFlags = ffi::k_nSteamNetworkConnectionInfoFlags_Unauthenticated;
        assert!(!link.accepts_connected(&copy.m_info));
        // SAFETY: shortened and null payloads are rejected before dereference.
        unsafe {
            raw.m_cubParam -= 1;
            assert!(read_change(&raw).is_err());
            raw.m_cubParam += 1;
            raw.m_pubParam = std::ptr::null_mut();
            assert!(read_change(&raw).is_err());
        }
    }
}
