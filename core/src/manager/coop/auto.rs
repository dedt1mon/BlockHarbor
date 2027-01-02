//! Steam callbacks and LAN publication continue while WebView2 is suspended.
//! A notification alone never joins a room. The Steam client must report that
//! the user accepted an invitation from a current friend.
use super::*;
mod direct;
type GuestChannel = (std::sync::Weak<chat::Channel>, String, Option<u16>);

// Guest invitations need an exact recipient. The host can use Steam's
// overlay, but a guest must open the targeted list for *this* room.
#[derive(Debug, PartialEq, Eq)]
struct GuestScope {
    token: String,
    lobby: String,
    pid: u32,
}

impl GuestScope {
    fn from_activity(activity: &Value, pid: Option<u32>) -> Option<Self> {
        if activity["host"] != false || activity["phase"] != "ready"
            || activity["canInvite"] != true || activity["guestPlaying"] != true
        {
            return None;
        }
        Some(Self {
            token: activity["token"].as_str().filter(|s| !s.is_empty())?.into(),
            lobby: lobby_id(activity)?.to_string(),
            pid: pid.filter(|p| *p != 0)?,
        })
    }
}

struct GuestPicker {
    scope: GuestScope,
    channel: Option<std::sync::Weak<chat::Channel>>,
    shortcut: shortcut::Shortcut,
}

impl Drop for GuestPicker {
    fn drop(&mut self) {
        if let Some(channel) = self.channel.as_ref().and_then(|weak| weak.upgrade()) {
            let _ = channel.poll_guest(None);
        }
    }
}

// Bind a one-shot menu request to the LAN endpoint that triggered Host.
// A slow Steam callback may still open the invitation panel, but should
// not interrupt a game that has moved on since the player shared a world.
#[derive(Debug, PartialEq)]
struct Publication {
    token: String,
    pid: u32,
    port: u16,
    started: Instant,
}

impl Publication {
    fn menu_pid(&self, endpoint: Endpoint) -> Option<u32> {
        (self.pid != 0
            && endpoint.tracked
            && endpoint.pid == Some(self.pid)
            && endpoint.port == self.port
            && self.started.elapsed() < Duration::from_secs(8))
        .then_some(self.pid)
    }
}

#[derive(Default)]
struct Observer {
    direct: direct::Direct,
    published: Option<(u32, u16)>,
    world_retry: Option<Instant>,
    checked: Option<(String, u64)>,
    last_click: Option<Instant>,
    pending_overlay: Option<String>,
    pending_host: Option<Publication>,
    guest: Option<GuestChannel>,
    guest_picker: Option<GuestPicker>,
    waiting: bool,
    armed_chat: Option<(std::sync::Weak<chat::Channel>, String)>,
}

fn lobby_id(activity: &Value) -> Option<u64> {
    activity["lobby"]
        .as_str()?
        .parse::<u64>()
        .ok()
        .filter(|id| *id != 0)
}

fn same_host(activity: &Value, profile: &str, ep: Endpoint, bridge: &Bridge) -> bool {
    !bridge.token.is_empty()
        && activity["token"] == bridge.token
        && bridge.profile == profile
        && bridge.host.is_some_and(|live| {
            live.tracked && live.pid.is_some() && live.pid == ep.pid && live.port == ep.port
        })
}

impl Observer {
    // The observer can outlive both Steam and the JVM. Only drain a pending
    // request from the exact channel that published it, never its successor.
    fn clear_guest(&mut self) {
        if let Some(previous) = self.guest.take().and_then(|(weak, _, _)| weak.upgrade()) {
            let _ = previous.set_lan(None);
            let _ = previous.revoke_entry();
        }
    }

    fn poll_guest_picker(
        &mut self,
        m: &Manager,
        profile: &str,
        activity: &Value,
        channel: Option<&Arc<chat::Channel>>,
        present: &impl Fn(u64),
    ) {
        let current_pid = || m.job().game_for(profile).filter(|g| g.id == profile).and_then(|g| g.pid);
        let Some(scope) = GuestScope::from_activity(activity, current_pid()) else {
            self.guest_picker = None;
            return;
        };
        if self.guest_picker.as_ref().is_some_and(|p| p.scope != scope ||
            match (&p.channel, channel) {
                (Some(old), Some(new)) => !old.ptr_eq(&Arc::downgrade(new)),
                (None,None) => false,
                _ => true,
            }) {
            self.guest_picker = None;
        }
        let picker = self.guest_picker.get_or_insert_with(|| GuestPicker {
            shortcut: shortcut::Shortcut::for_game(scope.pid),
            scope,
            channel: channel.map(Arc::downgrade),
        });
        let clicked = channel.is_some_and(|c| c.poll_guest(Some(&picker.scope.lobby)).unwrap_or(false));
        if !(picker.shortcut.take() || clicked)
            || self.last_click.is_some_and(|at| at.elapsed() < Duration::from_secs(2)) {
            return;
        }
        let pid = current_pid();
        let mut b = m.bridge_for(profile);
        if !b.using_profile(profile) || b.host.is_some() || b.token != picker.scope.token
            || b.lobby != picker.scope.lobby {
            return;
        }
        let Ok(current) = b.send(json!({"action":"activity"})) else { return };
        drop(b);
        if GuestScope::from_activity(&current, pid).as_ref() == Some(&picker.scope) {
            self.last_click = Some(Instant::now());
            if let Some(id) = lobby_id(&current) { present(id); }
        }
    }

    fn disarm_chat(&mut self) {
        self.guest_picker = None;
        self.clear_guest();
        self.pending_overlay = None;
        self.last_click = None;
        if let Some((weak, id)) = self.armed_chat.take() {
            if let Some(channel) = weak.upgrade() {
                let _ = channel.poll(Some(&id));
                let _ = channel.poll(None);
            }
        }
    }

    // Only an automatic, verified LAN publication can arm the invitation
    // panel. Creating the lobby is asynchronous. Never present the next
    // lobby (or a guest session) on behalf of a stale event.
    fn take_host(&mut self, activity: &Value) -> Option<(u64, Publication)> {
        let request = self.pending_host.as_ref()?;
        if activity["token"] != request.token || activity["host"] != true {
            self.pending_host = None;
            return None;
        }
        if activity["phase"] == "creating" {
            return None;
        }
        let request = self.pending_host.take()?;
        if activity["phase"] != "hosting" {
            return None;
        }
        Some((lobby_id(activity)?, request))
    }

    fn verify_once(
        &mut self,
        m: &Manager,
        profile: &str,
        token: &str,
        connection: u64,
    ) -> Result<()> {
        if self
            .checked
            .as_ref()
            .is_some_and(|(id, n)| id == token && *n == connection)
        {
            return Ok(());
        }
        // A concurrent install can claim the job slot before verification.
        // Retry only if we did not start. Real manifest failures still stop.
        match m.verify_guest(profile, token, connection) {
            Ok(None) => Ok(()),
            completed => {
                self.checked = Some((token.into(), connection));
                completed.map(drop)
            }
        }
    }

    fn tick(
        &mut self,
        m: &Arc<Manager>,
        route: &str,
        preferred: bool,
        present: &impl Fn(u64),
        launched: &impl Fn(String),
    ) -> Result<()> {
        self.waiting = false;
        let (activity, profile, shortcut, ready) = {
            let mut bridge = m.bridge_for(route);
            if !bridge.online() {
                self.pending_host = None;
                drop(bridge);
                self.disarm_chat();
                return Ok(());
            }
            // Only the selected idle build can consume an accepted Steam
            // notification. Other idle games still monitor their LAN ports.
            let activity = if !bridge.in_room() && (!preferred || !bridge.connected()) {
                Ok(json!({"host":false,"token":null}))
            } else {
                bridge.send(json!({"action":"activity"}))
            };
            let v = match activity {
                Ok(activity) => activity,
                Err(error) => {
                    self.pending_host = None;
                    drop(bridge);
                    self.disarm_chat();
                    return Err(error);
                }
            };
            if v["token"].is_null() && bridge.in_room() {
                bridge.clear();
            }
            if v["token"].as_str().unwrap_or_default() != bridge.token {
                self.pending_host = None;
                drop(bridge);
                self.disarm_chat();
                return Ok(());
            }
            if let Some(lobby) = v["lobby"].as_str().filter(|s| !s.is_empty()) {
                bridge.lobby = lobby.into();
            }
            // Remember an explicitly created room as well. Once a player
            // closes it, do not auto-publish the very same world again.
            if let Some(endpoint) = bridge.host.filter(|_| v["host"] == true) {
                self.published = endpoint.pid.map(|pid| (pid, endpoint.port));
            }
            let ready = self.take_host(&v).and_then(|(id, publication)| {
                let ep = bridge
                    .host
                    .filter(|ep| ep.tracked && ep.pid.is_some() && ep.alive())?;
                Some((id, ep, publication.menu_pid(ep)))
            });
            (v, bridge.profile.clone(), bridge.shortcut.take(), ready)
        };
        // Do not touch the desktop while holding the Steam bridge lock.
        if let Some((id, ep, _game)) = ready {
            // A foreground transition is not sufficient for shared LAN worlds.
            // Let the game release the mouse before raising the friends panel.
            // Manual invitations, overlay fallbacks and guests never do this.
            #[cfg(windows)]
            if let Some(pid) = _game {
                m.open_lan_menu(&profile, pid);
            }
            // A manual leave or a replacement host can race the handoff.
            let current = {
                let bridge = m.bridge_for(route);
                same_host(&activity, &profile, ep, &bridge)
            };
            if !current {
                return Ok(());
            }
            present(id);
        }
        let host = activity["host"] == true;
        // An enabled overlay can still lack a rendering context in the
        // isolated helper. Wait for the real "opened" Steam callback.
        if let Some(token) = &self.pending_overlay {
            if !host || token != &activity["token"] || activity["overlay"] == true {
                self.pending_overlay = None;
            } else if self
                .last_click
                .is_some_and(|at| at.elapsed() >= Duration::from_secs(3))
            {
                self.pending_overlay = None;
                if let Some(id) = lobby_id(&activity) {
                    present(id);
                }
            }
        }
        let channel = m.chat_for(route);
        let room = activity["lobby"]
            .as_str()
            .filter(|_| host && activity["canInvite"] == true
                && channel.as_ref().is_some_and(|c| c.profile == profile));
        if self
            .armed_chat
            .as_ref()
            .is_some_and(|(weak, id)| room != Some(id.as_str()) || weak.strong_count() == 0)
        {
            self.disarm_chat();
        }
        let guest = channel.as_ref().filter(|c| {
            c.profile == profile
                && !host
                && activity["phase"] == "ready"
                && activity["token"].as_str().is_some_and(|s| !s.is_empty())
        });
        self.waiting = !host
            && activity["automatic"] == true
            && matches!(
                activity["phase"].as_str(),
                Some("syncing" | "waiting" | "compare")
            );
        self.waiting |= self.pending_host.is_some();
        if let Some(c) = guest {
            let token = activity["token"].as_str().unwrap_or_default();
            let port = activity["guestPort"]
                .as_u64()
                .and_then(|n| u16::try_from(n).ok());
            if self.guest.as_ref().is_some_and(|(weak, old, previous)| {
                old != token || *previous != port || !weak.ptr_eq(&Arc::downgrade(c))
            }) {
                self.clear_guest();
            }
            if self.guest.is_none() {
                self.guest = Some((Arc::downgrade(c), token.into(), port));
            }
            c.set_lan(port)?;
        } else {
            self.clear_guest();
        }
        self.direct.drive(m, &activity, &profile, guest, launched)?;
        // A ready tunnel with no game traffic is enough for the launcher's
        // friends list, but must not inject a button into an unrelated game.
        if !host && activity["guestPlaying"] == true && profile == route {
            self.poll_guest_picker(m, &profile, &activity, guest, present);
        } else {
            self.guest_picker = None;
        }
        self.waiting |= activity["acceptedJoin"].is_u64() && self.direct.waiting();
        let clicked = channel.zip(room).is_some_and(|(c, id)| {
            if self.armed_chat.is_none() {
                self.armed_chat = Some((Arc::downgrade(&c), id.to_owned()));
            }
            c.poll(Some(id)).unwrap_or(false)
        });
        if host
            && activity["canInvite"] == true
            && (clicked || shortcut)
            && self
                .last_click
                .is_none_or(|at| at.elapsed() >= Duration::from_secs(2))
        {
            self.last_click = Some(Instant::now());
            let mut b = m.bridge_for(route);
            // Never forward a click to a newer world or a stale LAN port.
            if b.token == activity["token"] && b.host.is_some_and(Endpoint::alive) {
                let result = b.state(json!({"action":"invite","peer":null}));
                if result.is_ok() {
                    self.pending_overlay = Some(b.token.clone());
                }
                drop(b);
                if result.is_err_and(|e| e == "OVERLAY_UNAVAILABLE") {
                    self.pending_overlay = None;
                    if let Some(id) = lobby_id(&activity) {
                        present(id);
                    }
                }
            }
        }
        if let Some(token) = activity["token"].as_str() {
            // The helper retains the room token and TCP port on redial,
            // but each channel has to reach Ready independently. This also
            // works if WebView2 slept through the whole reconnect.
            let connection = activity["connection"].as_u64().unwrap_or_default();
            if !host
                && activity["automatic"] == true
                && activity["phase"] == "compare"
                && connection > 0
            {
                // Compare without modifying the user's pending install or
                // downloading anything. Mismatch remains in the normal UI.
                self.verify_once(m, &profile, token, connection)?;
            }
            return Ok(());
        }
        let playing = {
            let job = m.job();
            let game = job.game_for(route);
            if !job.coop_available(route) {
                return Ok(());
            }
            game.and_then(|g| g.pid.map(|pid| (g.id.clone(), pid)))
        };
        if let Some(lobby) = activity["accepted"].as_str() {
            let id = match playing {
                Some((id, _)) => id,
                None if !route.is_empty() => route.to_owned(),
                None => profiles::state(&m.data)?.active,
            };
            if id.is_empty() {
                return Ok(());
            }
            self.waiting = true;
            return m
                .dispatch_coop(
                    &id,
                    Op::Join {
                        lobby: lobby.into(),
                    },
                    true,
                )
                .map(drop);
        }
        let Some((id, _)) = playing else {
            self.published = None;
            self.world_retry = None;
            return Ok(());
        };
        if self
            .world_retry
            .is_some_and(|at| at.elapsed() < Duration::from_secs(4))
        {
            return Ok(());
        }
        let Some((pid, port)) = m.lan_candidate(&id) else {
            self.published = None;
            return Ok(());
        };
        if self.published == Some((pid, port)) {
            return Ok(());
        }
        let started = Instant::now();
        self.world_retry = Some(started);
        // Host re-resolves the candidate and checks JVM identity, socket
        // ownership and Minecraft status before opening a lobby.
        let value = m.dispatch_coop(
            &id,
            Op::Host {
                port: None,
                limit: bh_tunnel::MAX_GUESTS,
                online: false,
                strict: true,
            },
            true,
        )?;
        if value["role"] == "host" {
            self.pending_host = value["token"]
                .as_str()
                .filter(|s| !s.is_empty())
                .map(|token| Publication {
                    token: token.into(),
                    pid,
                    port,
                    started,
                });
            self.waiting = self.pending_host.is_some();
            self.published = Some((pid, port));
            self.world_retry = None;
        }
        Ok(())
    }
}

impl Manager {
    pub fn observe_steam(
        self: &Arc<Self>,
        present: impl Fn(u64) + Send + 'static,
        launched: impl Fn(String) + Send + 'static,
    ) {
        let weak = Arc::downgrade(self);
        let _ = std::thread::Builder::new()
            .name("steam-lan".into())
            .spawn(move || {
                use std::collections::{BTreeMap, BTreeSet};
                let mut observers: BTreeMap<String, Observer> = BTreeMap::new();
                loop {
                    let delay = if observers.values().any(|o| o.waiting) {
                        160
                    } else {
                        900
                    };
                    std::thread::sleep(Duration::from_millis(delay));
                    let Some(m) = weak.upgrade() else {
                        break;
                    };
                    let mut ids: BTreeSet<String> = m.job().games().map(|g| g.id.clone()).collect();
                    let preferred = {
                        let mut rooms = m.bridge();
                        rooms.trim_idle();
                        ids.extend(rooms.profiles());
                        rooms.preferred.clone()
                    };
                    ids.insert(preferred.clone());
                    observers.retain(|id, o| {
                        if ids.contains(id) {
                            true
                        } else {
                            o.disarm_chat();
                            false
                        }
                    });
                    for id in ids {
                        let observer = observers.entry(id.clone()).or_default();
                        let _ = observer.tick(&m, &id, id == preferred, &present, &launched);
                    }
                }
            });
    }
    fn verify_guest(&self, id: &str, token: &str, connection: u64) -> Result<Option<()>> {
        self.try_coop_work(id, |w, _| {
            let mut b = self.bridge_for(id);
            b.bound(id)?;
            if token != b.token {
                return Err(CLOSED.into());
            }
            let response = b.send(json!({"action":"manifest"}))?;
            if response["connection"] != connection {
                return Err(CLOSED.into());
            }
            b.accept_manifest(response)?;
            let manifest = b.manifest.clone().ok_or(BAD)?;
            let hash = b.digest.clone();
            drop(b);
            let differences = mods::guest_report(w, &manifest)?;
            let mut b = self.bridge_for(id);
            b.bound(id)?;
            if token != b.token
                || connection != b.connection
                || hash != b.digest
                || b.manifest.as_ref() != Some(&manifest)
            {
                return Err(CLOSED.into());
            }
            b.differences = differences;
            b.state(json!({"action":"ready","hash":hash,"token":token,"connection":connection}))
                .map(drop)
        })
    }
}

#[cfg(test)]
mod presentation_tests {
    use super::*;

    #[test]
    fn picker_is_scoped_to_ready_guest_playing_with_admission_open() {
        let ready = json!({"token":"r","host":false,"phase":"ready","canInvite":true,
            "guestPlaying":true,"lobby":"109775245000000011"});
        let valid = GuestScope::from_activity(&ready, Some(101)).unwrap();
        assert_eq!(valid.lobby, "109775245000000011");
        assert!(GuestScope::from_activity(&ready,None).is_none());
        assert!(GuestScope::from_activity(&ready,Some(0)).is_none());
        assert_ne!(GuestScope::from_activity(&ready,Some(102)).unwrap(),valid);
        for (key,bad) in [("canInvite",json!(false)),("guestPlaying",json!(false)),
                          ("host",json!(true)),("token",json!("")),("phase",json!("compare")),
                          ("lobby",json!("0")),("lobby",json!("wrong"))] {
            let mut changed = ready.clone();
            changed[key] = bad;
            assert!(GuestScope::from_activity(&changed,Some(101)).is_none());
        }
    }

    #[test]
    fn busy_job_does_not_consume_guest_verification() {
        let dir = tempfile::tempdir().unwrap();
        let m = Manager::open(dir.path().join("BlockHarbor-4")).unwrap();
        let id = m.library(None).unwrap().active;
        let mut observer = Observer::default();
        m.job().running = true;
        assert!(observer.verify_once(&m, &id, "guest", 1).is_ok());
        assert!(observer.checked.is_none());
        assert!(m.job().running);
        assert!(m.coop_work(&id, |_, _| Ok(())).is_err());
        m.job().running = false;
        // The fake room has no peer. Reaching this error demonstrates that the
        // same invite really is retried once the busy window ends.
        assert_eq!(observer.verify_once(&m, &id, "guest", 1).unwrap_err(), CLOSED);
        assert_eq!(observer.checked, Some(("guest".into(), 1)));
        assert!(observer.verify_once(&m, &id, "guest", 1).is_ok());
        assert_eq!(observer.verify_once(&m, &id, "guest", 2).unwrap_err(), CLOSED);
        assert_eq!(observer.checked, Some(("guest".into(), 2)));
        assert!(!m.job().running);
    }

    fn pending(token: &str) -> Publication {
        Publication {
            token: token.into(),
            pid: 314,
            port: 51234,
            started: Instant::now(),
        }
    }

    #[test]
    fn only_a_recent_publication_from_the_original_host_can_open_the_menu() {
        let host = Endpoint {
            tracked: true,
            pid: Some(314),
            port: 51234,
        };
        let mut request = pending("one");
        assert_eq!(request.menu_pid(host), Some(314));
        assert_eq!(
            request.menu_pid(Endpoint {
                tracked: false,
                ..host
            }),
            None
        );
        assert_eq!(
            request.menu_pid(Endpoint {
                pid: Some(123),
                ..host
            }),
            None
        );
        assert_eq!(
            request.menu_pid(Endpoint {
                port: 61234,
                ..host
            }),
            None
        );
        request.started -= Duration::from_secs(9);
        assert_eq!(request.menu_pid(host), None);
    }

    #[test]
    fn switching_window_or_leaving_during_the_menu_handoff_cancels_presentation() {
        let activity = json!({"token":"first"});
        let ep = Endpoint {
            tracked: true,
            pid: Some(314),
            port: 51234,
        };
        let mut bridge = Bridge {
            host: Some(ep),
            token: "first".into(),
            profile: "home".into(),
            ..Default::default()
        };
        assert!(same_host(&activity, "home", ep, &bridge));
        assert!(!same_host(&activity, "other", ep, &bridge));
        for replacement in [
            None,
            Some(Endpoint {
                pid: Some(315),
                ..ep
            }),
            Some(Endpoint { port: 51235, ..ep }),
            Some(Endpoint {
                tracked: false,
                ..ep
            }),
        ] {
            bridge.host = replacement;
            assert!(!same_host(&activity, "home", ep, &bridge));
        }
        bridge.host = Some(ep);
        bridge.token = "replacement".into();
        assert!(!same_host(&activity, "home", ep, &bridge));
    }

    #[test]
    fn present_a_ready_auto_lobby_once_even_after_reconnect() {
        let mut observer = Observer {
            pending_host: Some(pending("first")),
            ..Default::default()
        };
        let mut state = json!({"host":true,"token":"first","phase":"creating","lobby":null});
        assert_eq!(observer.take_host(&state), None);
        state["phase"] = json!("hosting");
        state["lobby"] = json!("145527239090120901");
        assert_eq!(
            observer.take_host(&state).map(|(id, _)| id),
            Some(145527239090120901)
        );
        assert_eq!(observer.take_host(&state), None);
        state["token"] = json!("second");
        assert_eq!(observer.take_host(&state), None);
        observer.pending_host = Some(pending("second"));
        assert!(observer.take_host(&state).is_some());
        assert_eq!(observer.take_host(&state), None);
    }

    #[test]
    fn no_present_for_guest_closed_invalid_or_replaced_lobby() {
        let ready = json!({"host":true,"token":"one","phase":"hosting","lobby":"123"});
        for (key, bad) in [
            ("token", json!("two")),
            ("phase", json!("idle")),
            ("host", json!(false)),
            ("lobby", json!("0")),
            ("lobby", json!("foo")),
            ("lobby", Value::Null),
        ] {
            let mut observer = Observer {
                pending_host: Some(pending("one")),
                ..Default::default()
            };
            let mut stale = ready.clone();
            stale[key] = bad;
            assert_eq!(observer.take_host(&stale), None);
            assert_eq!(observer.take_host(&ready), None);
        }
    }
}
