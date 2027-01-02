//! Single-threaded Steam matchmaking. Invitations are notifications only.
//! Every async operation is bound to the exact SteamAPICall handle that
//! started it. A late successful call after cancellation must leave its lobby.
mod dispatch;
mod metadata;
#[cfg(test)]
mod tests;

use crate::transport::{Event, Friend, HostInfo, Peer, Result, APP_ID};
use dispatch::Notice;
use metadata::{clean, parse_presence, presence, valid_lobby};
use std::collections::{BTreeMap, HashSet};
use std::ffi::{CStr, CString};
use std::time::{Duration, Instant};
use steamworks_sys as s;

const UNAVAILABLE: &str = "STEAM_UNAVAILABLE";
const DENIED: &str = "NOT_ALLOWED";
const TIMEOUT: &str = "TIMEOUT";
const VERSION: &str = "PROTO_MISMATCH";
const OPEN_TTL: Duration = Duration::from_secs(30);
const REFRESH: Duration = Duration::from_millis(250);
const JOIN_TTL: Duration = Duration::from_secs(6);
const INVITE_TTL: Duration = Duration::from_secs(10);
const OFFER_TTL: Duration = Duration::from_secs(180);
const MAX_INVITES: usize = 32;
const MAX_CALLS: usize = 8;
const MAX_MEMBERS: i32 = bh_tunnel::MAX_PLAYERS as i32;
const REFERRAL_KEY: &CStr = c"bh_guest_invite_v1";
const VERSION_KEY: &CStr = c"bh_protocol";
const INFO_KEY: &CStr = c"bh_session";
const SLOT_KEY: &CStr = c"bh_slot";
const FIRST_PORT: i32 = 431;

// Steam virtual ports are unrelated to the host's local Minecraft TCP port.
// R41 and earlier expose a single slot. A worker can never dial a Steam
// port outside this application's bounded pool or accept a network address.
fn session_port(raw: &str) -> Result<i32> {
    let slot = if raw.is_empty() {
        0
    } else {
        let slot = raw.parse::<u8>().map_err(|_| VERSION)?;
        if slot.to_string() != raw {
            return Err(VERSION.into());
        }
        slot
    };
    Ok(FIRST_PORT + i32::from(slot))
}
fn local_slot() -> String {
    std::env::var("BH_STEAM_SLOT")
        .ok()
        .and_then(|s| s.parse::<u8>().ok())
        .unwrap_or(0)
        .to_string()
}

enum Request {
    Host(HostInfo, bool),
    Join(u64, Option<Peer>),
}
struct Call {
    request: Request,
    issued: Instant,
    cancelled: bool,
}
struct AwaitingData {
    inviter: Option<Peer>,
    lobby: u64,
    owner: u64,
    since: Instant,
}
#[derive(Clone, Copy)]
struct Active {
    delegated: bool,
    lobby: u64,
    owner: u64,
    count: i32,
    virtual_port: i32,
}
struct Invite {
    accepted: bool,
    sender: u64,
    since: Instant,
    reported: bool,
    ambiguous: bool,
}

impl Invite {
    // GameLobbyJoinRequested can lack the inviter ID. Only bind such a click
    // to the single, still-live LobbyInvite for this exact lobby. No code,
    // lobby owner guess, stale notification or unrelated friend can stand in.
    fn notice(&mut self, sender: Peer, accepted: bool) {
        if self.accepted || self.since.elapsed() >= OFFER_TTL { return; }
        if !accepted {
            if sender != self.sender {
                self.ambiguous = true;
            } else if self.reported && self.since.elapsed() >= INVITE_TTL {
                // A new invitation after dismissal is a new notification.
                self.reported = false;
                self.since = Instant::now();
            }
            return;
        }
        if sender == 0 {
            if self.ambiguous { return; }
        } else {
            // The caller checked the explicitly named friend against Steam.
            self.sender = sender;
        }
        self.accepted = true;
        self.reported = false;
        self.since = Instant::now();
    }
}

pub(crate) struct Lobby {
    matchmaking: *mut s::ISteamMatchmaking,
    friends: *mut s::ISteamFriends,
    utils: *mut s::ISteamUtils,
    me: u64,
    active: Option<Active>,
    calls: BTreeMap<s::SteamAPICall_t, Call>,
    waiting: Option<AwaitingData>,
    invites: BTreeMap<u64, Invite>,
    refresh: Instant,
}

// Copy borrowed Steam strings immediately. The next Steam API call may
// invalidate them. No raw pointer or account metadata leaves this module.
unsafe fn copied(ptr: *const std::ffi::c_char, limit: usize) -> String {
    if ptr.is_null() {
        return String::new();
    }
    // SAFETY: Steam returns NUL-terminated strings for these functions.
    let bytes = unsafe { CStr::from_ptr(ptr) }.to_bytes();
    if bytes.len() > limit {
        return String::new();
    }
    String::from_utf8_lossy(bytes).into_owned()
}

impl Lobby {
    pub(crate) fn new() -> Result<Self> {
        // SAFETY: created on the Steam dispatch thread after successful init.
        let (matchmaking, friends, utils, user) = unsafe {
            (
                s::SteamAPI_SteamMatchmaking_v009(),
                s::SteamAPI_SteamFriends_v018(),
                s::SteamAPI_SteamUtils_v010(),
                s::SteamAPI_SteamUser_v023(),
            )
        };
        if matchmaking.is_null() || friends.is_null() || utils.is_null() || user.is_null() {
            return Err(UNAVAILABLE.into());
        }
        // SAFETY: both interfaces are live and owned by this dispatch thread.
        let me = unsafe { s::SteamAPI_ISteamUser_GetSteamID(user) };
        if me == 0 || unsafe { s::SteamAPI_ISteamUtils_GetAppID(utils) } != APP_ID {
            return Err(UNAVAILABLE.into());
        }
        Ok(Self {
            matchmaking,
            friends,
            utils,
            me,
            active: None,
            waiting: None,
            calls: BTreeMap::new(),
            invites: BTreeMap::new(),
            refresh: Instant::now(),
        })
    }

    pub(crate) fn name(&self, peer: Peer) -> String {
        // SAFETY: pointer remains valid until SteamAPI_Shutdown. Copy persona
        // text before making a second API call, including on malformed UTF-8.
        let value = unsafe {
            if peer == self.me {
                copied(s::SteamAPI_ISteamFriends_GetPersonaName(self.friends), 512)
            } else {
                copied(
                    s::SteamAPI_ISteamFriends_GetFriendPersonaName(self.friends, peer),
                    512,
                )
            }
        };
        clean(&value, "Steam")
    }

    pub(crate) fn is_friend(&self, peer: Peer) -> bool {
        if peer == 0 || peer == self.me || peer >> 56 != self.me >> 56 {
            return false;
        }
        // SAFETY: this queries the Steam client, never data supplied by a peer.
        unsafe {
            s::SteamAPI_ISteamFriends_GetFriendRelationship(self.friends, peer)
                == s::EFriendRelationship::k_EFriendRelationshipFriend
        }
    }

    fn session(&self, peer: Peer) -> Option<u64> {
        // Only BlockHarbor advertises this connect format. App ID 480 alone
        // cannot distinguish other projects running the Spacewar SDK sample.
        // SAFETY: the key is a terminated literal. Do not retain the result.
        let value = unsafe {
            copied(
                s::SteamAPI_ISteamFriends_GetFriendRichPresence(
                    self.friends,
                    peer,
                    c"connect".as_ptr(),
                ),
                255,
            )
        };
        parse_presence(&value).filter(|id| self.valid(*id))
    }

    fn online(&self, peer: Peer) -> bool {
        // SAFETY: resolved immediate friend on the Steam dispatch thread.
        let state = unsafe { s::SteamAPI_ISteamFriends_GetFriendPersonaState(self.friends, peer) };
        !matches!(
            state,
            s::EPersonaState::k_EPersonaStateOffline | s::EPersonaState::k_EPersonaStateInvisible
        )
    }
    pub(crate) fn friends(&self) -> Vec<Friend> {
        let hosting = self.active.is_some_and(|active| active.owner == self.me);
        // bindgen emits an unsigned flag on Linux and a signed one on Windows.
        let flag = s::EFriendFlags::k_EFriendFlagImmediate.0;
        let filter = i32::from_ne_bytes(flag.to_ne_bytes());
        // SAFETY: only enumerate immediate friends, with a bounded index and
        // the same filter as used for Count. Recheck if the list changed.
        let count = unsafe { s::SteamAPI_ISteamFriends_GetFriendCount(self.friends, filter) }
            .clamp(0, 5000);
        let mut rows = Vec::with_capacity(count as usize);
        for i in 0..count {
            let peer =
                unsafe { s::SteamAPI_ISteamFriends_GetFriendByIndex(self.friends, i, filter) };
            if !self.is_friend(peer) {
                continue;
            }
            let online = self.online(peer);
            // The boolean alone indicates game activity. Never inspect or
            // serialize game IDs, IPs, ports or another game's lobby ID.
            let mut info = std::mem::MaybeUninit::<s::FriendGameInfo_t>::uninit();
            // SAFETY: the SDK writes to live, properly aligned storage.
            // Do not query hidden or offline contacts for game activity.
            let playing = online
                && unsafe {
                    s::SteamAPI_ISteamFriends_GetFriendGamePlayed(
                        self.friends,
                        peer,
                        info.as_mut_ptr(),
                    )
                };
            // An invite needs only an immediate friend, never another game's lobby.
            let lobby = if online && !hosting {
                self.session(peer).map(|id| id.to_string())
            } else {
                None
            };
            rows.push(Friend {
                id: peer.to_string(),
                name: self.name(peer),
                online,
                playing,
                lobby,
            });
        }
        rows.sort_by_cached_key(|f| (f.lobby.is_none(), !f.online, f.name.to_lowercase()));
        rows
    }

    fn valid(&self, lobby: u64) -> bool {
        valid_lobby(lobby) && lobby >> 56 == self.me >> 56
    }
    fn count(&self, lobby: u64) -> i32 {
        if !self.valid(lobby) {
            return 0;
        }
        // SAFETY: fully typed lobby ID, live dispatch thread.
        unsafe { s::SteamAPI_ISteamMatchmaking_GetNumLobbyMembers(self.matchmaking, lobby) }
    }
    pub(crate) fn members(&self, lobby: u64) -> HashSet<Peer> {
        let count = self.count(lobby);
        if !(1..=MAX_MEMBERS).contains(&count) {
            return HashSet::new();
        }
        (0..count)
            .filter_map(|i| {
                // SAFETY: indices are bounded by the current lobby size. The SDK
                // may return a zero ID when a member leaves in the meantime.
                let id = unsafe {
                    s::SteamAPI_ISteamMatchmaking_GetLobbyMemberByIndex(self.matchmaking, lobby, i)
                };
                (id != 0).then_some(id)
            })
            .collect()
    }
    pub(crate) fn member(&self, lobby: u64, peer: Peer) -> bool {
        let count = self.count(lobby);
        if peer == 0 || !(1..=MAX_MEMBERS).contains(&count) {
            return false;
        }
        // SAFETY: each index is within the current member count. If the
        // lobby shrinks Steam returns a null ID, never treated as a match.
        (0..count).any(|i| {
            let member = unsafe {
                s::SteamAPI_ISteamMatchmaking_GetLobbyMemberByIndex(self.matchmaking, lobby, i)
            };
            member == peer
        })
    }
    pub(crate) fn owner(&self, lobby: u64) -> Peer {
        if !self.valid(lobby) {
            return 0;
        }
        // SAFETY: the lobby owner comes from Steam and not lobby user data.
        unsafe { s::SteamAPI_ISteamMatchmaking_GetLobbyOwner(self.matchmaking, lobby) }
    }
    fn read(&self, lobby: u64, key: &CStr) -> String {
        // SAFETY: key has a terminator. Read the returned lobby data before
        // another call can invalidate the client-owned pointer.
        unsafe {
            copied(
                s::SteamAPI_ISteamMatchmaking_GetLobbyData(self.matchmaking, lobby, key.as_ptr()),
                2048,
            )
        }
    }
    fn write(&self, lobby: u64, key: &CStr, value: &str) -> bool {
        if value.len() > 2048 {
            return false;
        }
        let Ok(value) = CString::new(value) else {
            return false;
        };
        // SAFETY: both key and value are bounded and live for this call.
        unsafe {
            s::SteamAPI_ISteamMatchmaking_SetLobbyData(
                self.matchmaking,
                lobby,
                key.as_ptr(),
                value.as_ptr(),
            )
        }
    }
    pub(crate) fn referral_epoch(&self, lobby: u64) -> u64 {
        if self.active.is_none_or(|a| a.lobby != lobby || self.owner(lobby) != a.owner) {
            return 0;
        }
        self.read(lobby, REFERRAL_KEY).parse::<u64>().unwrap_or_default()
    }

    fn announce_invitations(&self, lobby: u64, open: bool) -> bool {
        // Only a capability marker changes on Steam. Recipients are never
        // listed in lobby or friend metadata. Rotate on every reopening.
        let epoch = if open { (uuid::Uuid::new_v4().as_u128() as u64).max(1) } else { 0 };
        self.write(lobby, REFERRAL_KEY, &epoch.to_string())
    }

    pub(crate) fn set_invitations(&mut self, lobby: u64, open: bool) -> Result<()> {
        if self.active.is_none_or(|a| a.lobby != lobby || a.owner != self.me)
            || self.owner(lobby) != self.me || !self.member(lobby, self.me) {
            return Err(DENIED.into());
        }
        // SAFETY: the live local owner changes admission on its own Steam
        // lobby. SetLobbyJoinable(false) includes outstanding invitations.
        if !unsafe { s::SteamAPI_ISteamMatchmaking_SetLobbyJoinable(self.matchmaking, lobby, open) } {
            return Err(UNAVAILABLE.into());
        }
        if !self.announce_invitations(lobby, open) && open {
            // SAFETY: fail closed if the fresh epoch could not be published.
            unsafe { s::SteamAPI_ISteamMatchmaking_SetLobbyJoinable(self.matchmaking, lobby, false); }
            return Err(UNAVAILABLE.into());
        }
        Ok(())
    }

    // Only candidates. The service must still authorize each specific peer
    // before ISteamNetworkingSockets::AcceptConnection and again at Hello.
    pub(crate) fn candidate(&self, peer: Peer) -> bool {
        self.is_friend(peer) || self.active.is_some_and(|a|
            (a.owner == self.me || (a.delegated && a.owner == peer))
                && self.owner(a.lobby) == a.owner && self.member(a.lobby, peer)
                && self.member(a.lobby, self.me))
    }

    // The local matchmaking cache and NetworkingSockets callbacks are not
    // synchronized. Refuse an unseen identity without accepting its socket,
    // but allow the existing bounded redial only while the host is open.
    pub(crate) fn awaiting_membership(&self, peer: Peer) -> bool {
        self.active.is_some_and(|a| a.owner == self.me && self.referral_epoch(a.lobby) != 0
            && self.member(a.lobby, self.me) && !self.member(a.lobby, peer))
    }

    fn request_data(&self, lobby: u64) {
        // SAFETY: only called for checked lobby IDs received from Steam.
        unsafe {
            s::SteamAPI_ISteamMatchmaking_RequestLobbyData(self.matchmaking, lobby);
        }
    }

    fn free(&self) -> Result<()> {
        if self.active.is_some()
            || self.waiting.is_some()
            || self.calls.values().any(|c| !c.cancelled)
            || self.calls.len() >= MAX_CALLS
        {
            Err(DENIED.into())
        } else {
            Ok(())
        }
    }
    fn track(&mut self, handle: u64, request: Request) -> Result<()> {
        if handle == 0 || self.calls.contains_key(&handle) {
            return Err(UNAVAILABLE.into());
        }
        // The pending notification is now consumed. Keeping a reported
        // entry here used to suppress a second invitation to the same world
        // for up to 10 s after the player had already left it.
        if let Request::Join(lobby, _) = &request {
            self.invites.remove(lobby);
        }
        self.calls.insert(
            handle,
            Call {
                request,
                issued: Instant::now(),
                cancelled: false,
            },
        );
        Ok(())
    }
    pub(crate) fn host(&mut self, info: &HostInfo, private: bool) -> Result<()> {
        self.free()?;
        let info = metadata::validated(info.clone())?;
        // SAFETY: metadata validates the guest count. Add one seat for the owner.
        let handle = unsafe {
            s::SteamAPI_ISteamMatchmaking_CreateLobby(
                self.matchmaking,
                if private {
                    s::ELobbyType::k_ELobbyTypePrivate
                } else {
                    s::ELobbyType::k_ELobbyTypeFriendsOnly
                },
                info.limit as i32 + 1,
            )
        };
        self.track(handle, Request::Host(info, private))
    }
    pub(crate) fn join(&mut self, lobby: u64, inviter: Option<Peer>) -> Result<()> {
        self.free()?;
        if inviter.is_some_and(|sender| !self.is_friend(sender)) {
            return Err(DENIED.into());
        }
        if !self.valid(lobby) {
            return Err(DENIED.into());
        }
        // SAFETY: only the explicit launcher join command takes this path.
        // The real owner and authenticated inviter are checked before P2P.
        let handle = unsafe { s::SteamAPI_ISteamMatchmaking_JoinLobby(self.matchmaking, lobby) };
        self.track(handle, Request::Join(lobby, inviter))
    }
    pub(crate) fn invite(&mut self, lobby: u64, peer: Option<Peer>, repeat: bool) -> Result<()> {
        let active = self.active.ok_or(DENIED)?;
        if active.lobby != lobby || self.owner(lobby) != active.owner
            || !self.member(lobby, self.me)
            || (active.owner != self.me && (repeat || peer.is_none() || self.referral_epoch(lobby) == 0))
        {
            return Err(DENIED.into());
        }
        match peer {
            Some(peer) => {
                if !self.is_friend(peer) || !self.online(peer) || self.member(lobby, peer) != repeat
                {
                    return Err(DENIED.into());
                }
                // A repeat targets a still-connected guest. Both decisions
                // use Steam's LobbyInvite notification and JoinRequested
                // callbacks. No additional P2P connection is requested.
                // SAFETY: one explicit invitation addressed to an immediate friend.
                if !unsafe {
                    s::SteamAPI_ISteamMatchmaking_InviteUserToLobby(self.matchmaking, lobby, peer)
                } {
                    return Err(UNAVAILABLE.into());
                }
            }
            None if repeat => return Err(DENIED.into()),
            None => {
                // SAFETY: do not advertise success if the client has disabled
                // its overlay. Direct invitations above do not need an overlay.
                unsafe {
                    if !s::SteamAPI_ISteamUtils_IsOverlayEnabled(self.utils) {
                        return Err("OVERLAY_UNAVAILABLE".into());
                    }
                    s::SteamAPI_ISteamFriends_ActivateGameOverlayInviteDialog(self.friends, lobby);
                }
            }
        }
        Ok(())
    }

    fn depart(&self, lobby: u64) {
        if !self.valid(lobby) {
            return;
        }
        let owner = self.owner(lobby) == self.me;
        // SAFETY: close a hosted lobby to new members before ownership
        // migrates, then leave only this specific local membership.
        unsafe {
            if owner {
                s::SteamAPI_ISteamMatchmaking_SetLobbyJoinable(self.matchmaking, lobby, false);
            }
            s::SteamAPI_ISteamMatchmaking_LeaveLobby(self.matchmaking, lobby);
        }
    }
    pub(crate) fn virtual_port(&self) -> Result<i32> {
        // Never re-resolve a route from a temporarily empty Steam cache
        // when reconnecting to one of two worlds on the same account.
        Ok(self.active.ok_or(DENIED)?.virtual_port)
    }
    pub(crate) fn leave(&mut self) {
        for call in self.calls.values_mut() {
            call.cancelled = true;
        }
        if let Some(wait) = self.waiting.take() {
            self.depart(wait.lobby)
        }
        if let Some(active) = self.active.take() {
            if active.owner == self.me && self.session(self.me) == Some(active.lobby) {
                // SAFETY: clear only the value set by this process for this app.
                unsafe {
                    s::SteamAPI_ISteamFriends_SetRichPresence(
                        self.friends,
                        c"connect".as_ptr(),
                        std::ptr::null(),
                    );
                }
            }
            self.depart(active.lobby)
        }
    }

    fn publish(&mut self, lobby: u64, info: HostInfo, private: bool) -> Result<Event> {
        if self.owner(lobby) != self.me || !self.member(lobby, self.me) {
            return Err(DENIED.into());
        }
        let slot = local_slot();
        let virtual_port = session_port(&slot)?;
        let json = metadata::routed(&info, &slot)?;
        if !self.write(lobby, SLOT_KEY, &slot)
            || !self.write(lobby, INFO_KEY, &json)
            || !self.write(lobby, VERSION_KEY, "1")
        {
            return Err(UNAVAILABLE.into());
        }
        // Opening a LAN world never publishes a private lobby as rich presence.
        if !private {
            let connect = CString::new(presence(lobby)).map_err(|_| VERSION)?;
            // SAFETY: string contains only the lobby ID and fixed protocol tokens.
            // If rich presence is unavailable direct lobby invitations still work.
            unsafe {
                s::SteamAPI_ISteamFriends_SetRichPresence(
                    self.friends,
                    c"connect".as_ptr(),
                    connect.as_ptr(),
                );
            }
        }
        // Old clients ignore this key. If Steam refuses it, direct friend
        // invitations and ordinary play remain available.
        self.announce_invitations(lobby, true);
        self.active = Some(Active {
            delegated: false,
            lobby,
            owner: self.me,
            count: 0,
            virtual_port,
        });
        Ok(Event::Hosted(lobby))
    }

    fn joining(&self, lobby: u64) -> bool {
        self.active.is_some_and(|room| room.lobby == lobby)
            || self
                .waiting
                .as_ref()
                .is_some_and(|wait| wait.lobby == lobby)
            || self
                .calls
                .values()
                .any(|c| !c.cancelled && matches!(c.request, Request::Join(id, _) if id == lobby))
    }

    fn incoming(&mut self, lobby: u64, sender: u64, accepted: bool) {
        if self.joining(lobby) {
            return;
        }
        // An unsolicited LobbyInvite is notification only. The user's later
        // join click upgrades a previously reported notification exactly once.
        if !self.valid(lobby) || (sender != 0 && !self.is_friend(sender)) { return; }
        if let Some(old) = self.invites.get_mut(&lobby) {
            old.notice(sender, accepted);
            return;
        }
        if sender == 0 || self.invites.len() >= MAX_INVITES {
            return;
        }
        self.request_data(lobby);
        self.invites.insert(
            lobby,
            Invite {
                sender,
                accepted,
                since: Instant::now(),
                reported: false,
                ambiguous: false,
            },
        );
    }

    /// # Safety
    /// The caller holds a callback from GetNextCallback on this pipe and must
    /// not free it or shut down the SDK until this method returns.
    pub(crate) unsafe fn callback(
        &mut self,
        raw: &s::CallbackMsg_t,
        pipe: s::HSteamPipe,
        out: &mut Vec<Event>,
    ) {
        // SAFETY: the dispatch loop guarantees callback lifetime until return.
        let Some(notice) = (unsafe { dispatch::notice(raw, APP_ID) }) else {
            return;
        };
        let complete = match notice {
            Notice::OverlayOpened => return out.push(Event::OverlayOpened),
            Notice::Invite {
                sender,
                lobby,
                accepted,
            } => {
                // A guest can leave Minecraft's world without leaving Steam.
                // Forward only the active owner’s notifications and clicks
                // directly. Service pairs them and rechecks membership. Do
                // not queue this in invites or let it survive Leave.
                if self.active.is_some_and(|room| {
                    room.lobby == lobby && room.owner == sender && sender != self.me
                }) {
                    out.push(Event::Invite {
                        lobby,
                        from: sender,
                        accepted,
                    });
                    return;
                }
                return self.incoming(lobby, sender, accepted);
            }
            Notice::Complete(c) => c,
        };
        let Some(pending) = self.calls.remove(&complete.handle) else {
            return;
        };
        let result = complete.result(pipe, matches!(pending.request, Request::Host(..)));
        if pending.cancelled {
            if let Ok(id) = result {
                if !self.joining(id) {
                    self.depart(id);
                }
            }
            return;
        }
        let lobby = match result {
            Ok(lobby) if self.valid(lobby) => lobby,
            Ok(_) => {
                out.push(Event::Error(DENIED.into()));
                return;
            }
            Err(code) => {
                out.push(Event::Error(code.into()));
                return;
            }
        };
        match pending.request {
            Request::Host(info, private) => match self.publish(lobby, info, private) {
                Ok(event) => out.push(event),
                Err(code) => {
                    self.depart(lobby);
                    out.push(Event::Error(code))
                }
            },
            Request::Join(expected, inviter) => {
                let owner = self.owner(lobby);
                if expected != lobby
                    || !self.valid_inviter(lobby, owner, inviter)
                    || !self.member(lobby, owner)
                    || !self.member(lobby, self.me)
                {
                    self.depart(lobby);
                    out.push(Event::Error(DENIED.into()));
                    return;
                }
                self.invites.remove(&lobby);
                self.waiting = Some(AwaitingData {
                    inviter,
                    lobby,
                    owner,
                    since: Instant::now(),
                });
                self.request_data(lobby);
            }
        }
    }

    fn valid_inviter(&self, lobby: u64, owner: Peer, inviter: Option<Peer>) -> bool {
        if owner == 0 || owner == self.me { return false; }
        match inviter {
            Some(peer) if peer != owner => self.is_friend(peer) && self.member(lobby, peer),
            _ => self.is_friend(owner),
        }
    }

    fn verify_join(&mut self, waiting: &AwaitingData) -> Result<Option<Event>> {
        let AwaitingData {
            inviter,
            lobby,
            owner,
            since,
        } = *waiting;
        if self.owner(lobby) != owner
            || !self.valid_inviter(lobby, owner, inviter)
            || !self.member(lobby, owner)
            || !self.member(lobby, self.me)
        {
            return Err(DENIED.into());
        }
        let marker = self.read(lobby, VERSION_KEY);
        let json = self.read(lobby, INFO_KEY);
        if (marker.is_empty() || json.is_empty()) && since.elapsed() < JOIN_TTL {
            return Ok(None);
        }
        if marker != "1" {
            return Err(VERSION.into());
        }
        let (info, virtual_port) = metadata::session(&json, &self.read(lobby, SLOT_KEY))?;
        let delegated = inviter.is_some_and(|p| p != owner);
        if delegated {
            let policy = self.read(lobby, REFERRAL_KEY);
            // Steam may deliver the owner's session and permissions in
            // separate updates. Only a *missing* value can still be in flight.
            if policy.is_empty() && since.elapsed() < JOIN_TTL { return Ok(None); }
            if policy.parse::<u64>().unwrap_or_default() == 0 { return Err(DENIED.into()); }
        }
        self.active = Some(Active {
            delegated,
            lobby,
            owner,
            virtual_port,
            count: self.count(lobby),
        });
        Ok(Some(Event::Joined { lobby, owner, info }))
    }
    pub(crate) fn tick(&mut self, out: &mut Vec<Event>) {
        if self.refresh.elapsed() < REFRESH {
            return;
        }
        self.refresh = Instant::now();
        for pending in self.calls.values_mut() {
            if !pending.cancelled && pending.issued.elapsed() >= OPEN_TTL {
                pending.cancelled = true;
                out.push(Event::Error(TIMEOUT.into()));
            }
        }
        if let Some(wait) = self.waiting.take() {
            match self.verify_join(&wait) {
                Ok(Some(event)) => out.push(event),
                Ok(None) => self.waiting = Some(wait),
                Err(code) => {
                    self.depart(wait.lobby);
                    out.push(Event::Error(code))
                }
            }
        }
        if let Some(active) = self.active {
            let lobby = active.lobby;
            if self.owner(lobby) != active.owner
                || !self.member(lobby, self.me)
                || (active.owner != self.me && !self.candidate(active.owner))
            {
                self.leave();
                out.push(Event::Error("HOST_CLOSED".into()));
            } else if active.owner == self.me {
                let count = self.count(lobby);
                if count != active.count && self.write(lobby, c"bh_members", &count.to_string()) {
                    self.active = Some(Active { count, ..active });
                }
            }
        }
        let mut invites = std::mem::take(&mut self.invites);
        invites.retain(|&lobby, item| {
            let ttl = if item.reported && !item.accepted { OFFER_TTL } else { INVITE_TTL };
            if item.since.elapsed() >= ttl {
                return false;
            }
            if !item.reported
                && self.is_friend(item.sender)
                && (self.session(item.sender) == Some(lobby)
                    || self.read(lobby, VERSION_KEY) == "1"
                        && metadata::parse(&self.read(lobby, INFO_KEY)).is_ok())
            {
                out.push(Event::Invite {
                    lobby,
                    from: item.sender,
                    accepted: item.accepted,
                });
                item.reported = true;
            }
            true
        });
        self.invites = invites;
    }
}
