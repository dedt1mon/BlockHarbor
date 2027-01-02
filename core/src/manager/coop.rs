//! BlockHarbor owns the selected profile, local endpoint and permission for
//! each repair. Steam only sees the public state and the host's bounded list.
mod auto;
pub(super) mod chat;
mod history;
mod pipe;
mod rooms;
pub(super) use rooms::Rooms;
mod shortcut;
use super::skins::{Projection, Wardrobe};
#[cfg(test)]
mod tests;
use super::{auth, port, previous, profiles, Manager, Profile, Progress, Result};
use crate::mods::{self, Work};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha512};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, MutexGuard,
};
use std::time::{Duration, Instant};
const UNAVAILABLE: &str = "STEAM_UNAVAILABLE";
const CLOSED: &str = "HOST_CLOSED";
const DENIED: &str = "NOT_ALLOWED";
const WORLD: &str = "WORLD_NOT_OPEN";
const BAD: &str = "BAD_MANIFEST";

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Status {},
    ServerHistory {},
    RecentPlayers {
        owner: String,
    },
    PinnedFriends {},
    PinFriend {
        owner: String,
        peer: String,
        pinned: bool,
    },
    InviteGroup {
        lobby: String,
        owner: String,
        peers: Vec<String>,
    },
    ClearHistory {
        keys: Vec<String>,
    },
    Connect {},
    Disconnect {},
    Test {},
    Detect {},
    Host {
        port: Option<u16>,
        limit: u32,
        online: bool,
        strict: bool,
    },
    Join {
        lobby: String,
    },
    JoinFriend {
        lobby: String,
        peer: String,
    },
    Leave {},
    SetInvitations {
        lobby: String,
        open: bool,
    },
    Reinvite {
        lobby: String,
        peer: String,
    },
    Invite {
        lobby: Option<String>,
        peer: Option<String>,
    },
    Approve {
        peer: String,
        remember: bool,
    },
    Reject {
        peer: String,
    },
    Kick {
        peer: String,
    },
    Ban {
        peer: String,
    },
    Accept {
        lobby: String,
        peer: String,
    },
    Dismiss {
        lobby: String,
        peer: String,
    },
    Compare {},
    Differences {
        token: String,
    },
    Ready {
        token: String,
    },
}
pub(super) struct Target {
    pub(super) port: u16,
    pub(super) lobby: String,
    pub(super) manifest: Option<bh_sync::Manifest>,
}
#[derive(Clone, Copy)]
struct Endpoint {
    tracked: bool,
    port: u16,
    pid: Option<u32>,
}
impl Endpoint {
    fn alive(self) -> bool {
        match self.pid {
            Some(pid) => port::check_owned(self.port, pid),
            None => port::check(self.port),
        }
    }
}

#[derive(Default)]
pub(super) struct Bridge {
    shortcut: shortcut::Shortcut,
    projection: Projection,
    history: Option<history::Tracker>,
    directory: history::Directory,
    pipe: Option<pipe::Pipe>,
    profile: String,
    lobby: String,
    token: String,
    host: Option<Endpoint>,
    manifest: Option<bh_sync::Manifest>,
    digest: String,
    differences: Vec<Value>,
    connection: u64,
    error: Option<String>,
}
impl Bridge {
    pub(super) fn shutdown(&mut self) {
        *self = Self::default();
    }
    pub(super) fn connected(&self) -> bool {
        self.pipe.is_some()
    }
    pub(super) fn refresh_skins(&mut self, id: &str, projection: Projection) -> Result<()> {
        self.bound(id)?;
        let mut projection = projection;
        projection.attach_to(&mut self.projection);
        self.projection = projection;
        let v = self.status()?;
        if let Some(error) = v["skins"]["renderError"].as_str() {
            return Err(error.into());
        }
        Ok(())
    }
    pub(super) fn using_profile(&self, id: &str) -> bool {
        self.in_room() && self.profile == id
    }
    pub(super) fn in_room(&self) -> bool {
        !self.token.is_empty()
    }
    pub(super) fn update_skins(&mut self, w: &Wardrobe, cfg: Value) -> Result<()> {
        self.projection.change(w);
        let cfg = self.projection.configure(cfg);
        self.state(json!({"action":"skins","skins":cfg}))?;
        Ok(())
    }
    fn clear(&mut self) {
        self.projection = Projection::default();
        self.history = None;
        self.profile.clear();
        self.lobby.clear();
        self.token.clear();
        self.manifest = None;
        self.differences.clear();
        self.digest.clear();
        self.connection = 0;
        self.host = None;
        self.shortcut = shortcut::Shortcut::default();
    }
    fn bound(&self, id: &str) -> Result<()> {
        if self.in_room() && self.profile == id {
            Ok(())
        } else {
            Err(CLOSED.into())
        }
    }
    fn send(&mut self, req: Value) -> Result<Value> {
        let res = self.pipe.as_mut().ok_or(UNAVAILABLE)?.request(req);
        if res.as_ref().is_err_and(|e| e == UNAVAILABLE) {
            self.shutdown();
            self.error = Some(UNAVAILABLE.into());
        }
        res
    }
    fn state(&mut self, req: Value) -> Result<Value> {
        let mut v = self.send(req)?;
        if let Some(lobby) = v["lobby"].as_str().filter(|s| !s.is_empty()) {
            self.lobby = lobby.into();
        }
        if v["role"] == "idle" {
            self.clear();
        }
        if self.in_room() {
            self.projection.apply(&mut v);
        }
        if let Some(history) = &mut self.history {
            history.observe(&mut v);
        }
        self.directory = history::Directory::from_state(&v);
        v["visitRevision"] = json!(history::revision());
        v["profile"] = json!(self.profile);
        // Avoid serializing thousands of names during the normal polling loop.
        if !self.differences.is_empty() && v["phase"] == "ready" && v["role"] == "guest" {
            v["differenceRevision"] = json!(self.connection);
        }
        if let Some(err) = &self.error {
            v["error"] = json!(err);
        }
        Ok(v)
    }
    fn status(&mut self) -> Result<Value> {
        if self.pipe.is_none() {
            return Ok(
                json!({"connected":false,"role":"idle","phase":"off","profile":"","name":"","token":"","lobby":"","port":null,"friends":[],"guests":[],"invite":null,"error":self.error,"stats":{"pingMs":null,"lossPct":null,"route":"unknown"}}),
            );
        }
        // Deliver validated HD upgrades from the tray watcher too, even
        // when the webview is suspended. The initial join never waits here.
        if self.in_room() {
            if let Some(cfg) = self.projection.pending_config() {
                return self.state(json!({"action":"skins","skins":cfg}));
            }
        }
        self.state(json!({"action":"status"}))
    }
    fn begin(
        &mut self,
        id: &str,
        req: Value,
        host: Option<Endpoint>,
        projection: Projection,
    ) -> Result<Value> {
        if self.in_room() {
            return Err(DENIED.into());
        }
        let requested = req["lobby"].as_str().unwrap_or_default().to_string();
        let mut value = self.send(req)?;
        let token = value["token"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or(CLOSED)?;
        self.clear();
        self.error = None;
        self.token = token.into();
        self.profile = id.into();
        self.lobby = value["lobby"]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
            .unwrap_or(requested);
        self.host = host;
        self.shortcut = shortcut::Shortcut::for_host(host);
        self.projection = projection;
        self.projection.apply(&mut value);
        self.directory = history::Directory::from_state(&value);
        value["visitRevision"] = json!(history::revision());
        value["profile"] = json!(id);
        Ok(value)
    }
    fn end_world(&mut self) {
        if self.send(json!({"action":"leave"})).is_err() {
            self.shutdown();
        }
        self.clear();
        self.error = Some(WORLD.into());
    }
    fn accept_manifest(&mut self, v: Value) -> Result<String> {
        let list = v["manifest"].as_str().ok_or(BAD)?;
        let connection = v["connection"].as_u64().filter(|&n| n > 0).ok_or(BAD)?;
        let hash = hex::encode(Sha512::digest(list.as_bytes()));
        if !self.in_room() || v["token"] != self.token || v["hash"] != hash {
            return Err(BAD.into());
        }
        // Backward-compatible wire digest, stricter local admission. A legacy
        // host cannot whitelist an unknown or shared guest mod as client-only.
        let mut manifest = bh_sync::parse(list.as_bytes())?;
        manifest.policy.extra_mods = "strict".into();
        manifest.policy.allowed_client_mods.clear();
        let checked = serde_json::to_string(&manifest).map_err(|_| BAD)?;
        self.differences.clear();
        self.manifest = Some(manifest);
        self.digest = hash;
        self.connection = connection;
        Ok(checked)
    }
    fn target(&self, p: &Profile, token: &str, v: Value) -> Result<Target> {
        self.bound(&p.id)?;
        if token != self.token
            || v["token"] != token
            || v["role"] != "guest"
            || v["phase"] != "ready"
        {
            return Err(CLOSED.into());
        }
        let port = v["port"]
            .as_u64()
            .filter(|p| (1024..=65535).contains(p))
            .ok_or(CLOSED)? as u16;
        let lobby = v["lobby"]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or(CLOSED)?
            .to_owned();
        if self.manifest.is_some() == (p.loader == "vanilla") {
            return Err(BAD.into());
        }
        Ok(Target {
            port,
            lobby,
            manifest: self.manifest.clone(),
        })
    }
}
fn game(p: &Profile) -> bh_sync::Game {
    bh_sync::Game {
        minecraft: p.version.clone(),
        loader: p.loader.clone(),
        loader_version: p.loader_version.clone().unwrap_or_default(),
    }
}
impl Manager {
    pub(super) fn bridge(&self) -> MutexGuard<'_, Rooms> {
        self.coop.lock().unwrap_or_else(|e| e.into_inner())
    }
    pub(super) fn coop_target(&self, p: &Profile, token: &str) -> Result<Target> {
        let mut b = self.bridge_for(&p.id);
        let state = b.status()?;
        b.target(p, token, state)
    }
    /// Read against the selected build, even if its own JVM is running.
    /// No other profile or active job may race it. A repair still requires
    /// the regular exclusive mods command with the game closed.
    fn coop_work<T>(
        &self,
        id: &str,
        run: impl FnOnce(&Work<'_>, Option<u32>) -> Result<T>,
    ) -> Result<T> {
        self.try_coop_work(id, run)?
            .ok_or_else(|| "Дождись завершения операции этой сборки.".into())
    }

    // None means the job slot was busy and this operation never started.
    // Test and reserve it under the same lock, without a prior status probe.
    fn try_coop_work<T>(
        &self,
        id: &str,
        run: impl FnOnce(&Work<'_>, Option<u32>) -> Result<T>,
    ) -> Result<Option<T>> {
        let mut job = self.job();
        if !job.coop_available(id) {
            return Ok(None);
        }
        let mut p = profiles::get(&self.data, id)?;
        let root = self.data.join("instances").join(id);
        if let Some(r) = previous(&root.join("bh-install.json"), &p).filter(|r| r.complete) {
            p.loader_version = r.pin;
        }
        let mode = auth::network(&self.data)?;
        let pid = job.game_for(id).and_then(|g| g.pid);
        let old = if job.uses(id) {
            None
        } else {
            self.stop.store(false, Ordering::Release);
            // A cold join for B serializes writes to B without releasing
            // the running JVM(s) of A while the manifest is being prepared.
            Some(job.begin_work(Progress {
                running: true,
                kind: "coop".into(),
                id: id.into(),
                stage: "Совместная игра".into(),
                ..Default::default()
            }))
        };
        drop(job);
        let work = Work {
            history: self.transfers.clone(),
            data: &self.data,
            root,
            p: &p,
            mode,
            stop: if old.is_some() {
                self.stop.clone()
            } else {
                Arc::new(AtomicBool::new(false))
            },
            stage: &|_, _, _| {},
        };
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| run(&work, pid)))
            .unwrap_or_else(|_| Err("Не удалось проверить сборку для совместной игры.".into()));
        if let Some(old) = old {
            self.finish_work(old);
        }
        result.map(Some)
    }
    fn watch(self: &Arc<Self>, id: &str, endpoint: Endpoint, token: String) -> Result<()> {
        let id = id.to_owned();
        let weak = Arc::downgrade(self);
        std::thread::Builder::new()
            .name("steam-world".into())
            .spawn(move || {
                let mut failed = false;
                loop {
                    std::thread::sleep(Duration::from_secs(if failed { 2 } else { 5 }));
                    let Some(m) = weak.upgrade() else { break };
                    if m.bridge_for(&id).token != token {
                        break;
                    }
                    let gone = endpoint.tracked
                        && endpoint.pid.is_some_and(|p| !m.owns_lan_process(&id, p));
                    if gone || !endpoint.alive() {
                        if !failed && !gone {
                            failed = true;
                            continue;
                        }
                        let mut b = m.bridge_for(&id);
                        if b.token == token {
                            b.end_world();
                        }
                        break;
                    }
                    failed = false;
                }
            })
            .map_err(crate::disk)?;
        Ok(())
    }
    // A hidden WebView can suspend JavaScript entirely. Keep the local-only
    // projection current while the room is alive. Never carry it to a new lobby.
    fn watch_skins(self: &Arc<Self>, id: &str, token: String) -> Result<()> {
        let id = id.to_owned();
        let weak = Arc::downgrade(self);
        std::thread::Builder::new()
            .name("steam-skins".into())
            .spawn(move || loop {
                std::thread::sleep(Duration::from_millis(750));
                let Some(m) = weak.upgrade() else { break };
                let mut b = m.bridge_for(&id);
                if b.token != token || !b.in_room() {
                    break;
                }
                if b.history.is_some() || b.projection.attached() {
                    let _ = b.status();
                }
            })
            .map_err(crate::disk)?;
        Ok(())
    }
    pub fn coop(self: &Arc<Self>, id: &str, op: Op) -> Result<Value> {
        if matches!(op, Op::Connect {} | Op::Status {})
            && id.len() == 32
            && id.bytes().all(|c| c.is_ascii_hexdigit())
        {
            self.bridge().preferred = id.to_owned();
        }
        let mut result = self.dispatch_coop(id, op, false)?;
        if result.get("role").is_some() {
            result["rooms"] = self.bridge().index();
        }
        Ok(result)
    }
    fn join_room(
        self: &Arc<Self>,
        id: &str,
        lobby: String,
        steam_accepted: bool,
        inviter: Option<String>,
        friend: Option<String>,
    ) -> Result<Value> {
        self.coop_work(id, |w, _| {
            let _gate = self.wardrobe_lock();
            let (skins, projection) = self.room_skins(w.p);
            let mut b = self.bridge_for(id);
            if b.already_joined(&lobby) {
                return Err(DENIED.into());
            }
            b.open(false)?;
            let state = b.begin(
                id,
                json!({"action":"join","accepted":steam_accepted,"inviter":inviter,"friend":friend,
                       "game":game(w.p),"lobby":lobby,"skins":skins}),
                None,
                projection,
            )?;
            b.history = Some(history::Tracker::new(w.data, w.p));
            if let Err(e) = self.watch_skins(id, b.token.clone()) {
                b.end_world();
                return Err(e);
            }
            Ok(state)
        })
    }
    fn dispatch_coop(self: &Arc<Self>, id: &str, op: Op, private: bool) -> Result<Value> {
        match op {
            Op::Status {} => {
                let mut b=self.bridge_for(id);
                if !b.connected() && b.online(){
                    // A newly selected profile gets the next idle worker.
                    // Only a locally known build may trigger this.
                    if !id.is_empty() {profiles::get(&self.data,id)?;}
                    b.open(false)?;
                }
                b.status()
            },
            Op::ServerHistory {} => {
                let directory = self.bridge_for(id).directory.clone();
                history::list(&self.data, &directory)
            }
            Op::ClearHistory { keys } => {
                let directory = self.bridge_for(id).directory.clone();
                history::clear(&self.data, &directory, &keys)
            }
            Op::RecentPlayers { owner } => {
                let directory = self.bridge_for(id).directory.clone();
                history::recent(&self.data, &directory, &owner)
            }
            Op::PinnedFriends {} => {
                let directory = self.bridge_for(id).directory.clone();
                history::pins(&self.data, &directory, None)
            }
            Op::PinFriend { owner, peer, pinned } => {
                let directory = self.bridge_for(id).directory.clone();
                history::pins(&self.data, &directory, Some((&owner, &peer, pinned)))
            }
            Op::InviteGroup { lobby, owner, peers } => {
                let mut b = self.bridge_for(id);
                b.bound(id)?;
                if b.lobby != lobby || !b.directory.accepts_group(&owner, &peers) {
                    return Err(DENIED.into());
                }
                if !b.host.ok_or(DENIED)?.alive() {
                    b.end_world();
                    return Err(WORLD.into());
                }
                b.state(json!({"action":"inviteGroup","lobby":lobby,"owner":owner,"peers":peers}))
            }
            Op::Connect {} => {
                let mut b = self.bridge_for(id);
                b.open(true)?;
                b.status()
            }
            Op::Disconnect {} => {
                let mut b = self.bridge_for(id);
                b.shutdown();
                b.status()
            }
            Op::Test {} => {
                let start = Instant::now();
                let bytes = bh_tunnel::self_test()?;
                Ok(json!({"passed":true,"bytes":bytes,"ms":start.elapsed().as_millis()}))
            }
            Op::Detect {} => self.coop_work(id, |_, _| {
                Ok(json!({"port":self.detect_lan(id)?.1}))
            }),
            Op::Host {
                port: manual,
                limit,
                online,
                strict,
            } => self.coop_work(id, |w, _| {
                if !(1..=bh_tunnel::MAX_GUESTS).contains(&limit) {
                    return Err(DENIED.into());
                }
                if !self.bridge().connected() {
                    return Err(UNAVAILABLE.into());
                }
                let endpoint = match manual{
                    Some(port)=>Endpoint{port,pid:port::manual_host(port)?,tracked:false},
                    None=>{
                        let (pid, port) = self.detect_lan(id)?;
                        Endpoint{port,pid:Some(pid),tracked:true}
                    },
                };
                let list = mods::coop_host(w, online, strict)?;
                // Building the manifest can take longer than a window lives.
                if endpoint.tracked && !endpoint.pid.is_some_and(|p| self.owns_lan_process(id,p)) {
                    return Err(WORLD.into());
                }
                let game = game(w.p);
                let _gate=self.wardrobe_lock();
                let (skins,projection)=self.room_skins(w.p);
                let mut b = self.bridge_for(id);
                if b.duplicate_endpoint(endpoint){return Err(DENIED.into())}
                b.open(false)?;
                let value = b.begin(
                    id,
                    json!({"action":"host","private":private,"skins":skins,"game":game,"port":endpoint.port,"pid":endpoint.pid,"manifest":list,"limit":limit}),
                    Some(endpoint),projection,
                )?;
                b.history = Some(history::Tracker::new(w.data,w.p));
                if let Err(e) = self.watch(id, endpoint, b.token.clone()).and_then(|_|self.watch_skins(id,b.token.clone())) {
                    b.end_world();
                    return Err(e);
                }
                Ok(value)
            }),
            Op::Join { lobby } => self.join_room(id, lobby, private, None, None),
            Op::JoinFriend { lobby, peer } => self.join_room(id, lobby, false, None, Some(peer)),
            Op::Accept { lobby, peer } => {
                let mut b = self.bridge_for(id);
                if b.in_room() {
                    b.bound(id)?;
                    let token = b.token.clone();
                    return b.state(json!({"action":"acceptAgain","lobby":lobby,"peer":peer,"token":token}))
                }
                drop(b);
                self.join_room(id, lobby, false, Some(peer), None)
            },
            Op::Differences { token } => {
                let b = self.bridge_for(id);
                b.bound(id)?;
                if b.token != token {
                    return Err(CLOSED.into());
                }
                Ok(Value::Array(b.differences.clone()))
            }
            Op::Compare {} => self.coop_work(id, |w, _| {
                let mut b = self.bridge_for(id);
                b.bound(id)?;
                let response = b.send(json!({"action":"manifest"}))?;
                let list = b.accept_manifest(response)?;
                drop(b);
                let mut pending = self.mod_pending.lock().unwrap_or_else(|e| e.into_inner());
                mods::coop_guest(w, pending.get_or_insert_with(Default::default), list)
            }),
            Op::Ready { token } => self.coop_work(id, |w, _| {
                let mut b = self.bridge_for(id);
                b.bound(id)?;
                let session = b.token.clone();
                let connection = b.connection;
                let hash = b.digest.clone();
                if b.manifest.is_none() {
                    return Err(BAD.into());
                }
                drop(b);
                let mut pending = self.mod_pending.lock().unwrap_or_else(|e| e.into_inner());
                let (verified, differences) = mods::join_report(w, pending.as_mut().ok_or(BAD)?, &token)?;
                drop(pending);
                b = self.bridge_for(id);
                b.bound(id)?;
                if b.token != session || b.connection != connection || b.digest != hash || b.manifest.as_ref() != Some(&verified)
                {
                    return Err(BAD.into());
                }
                b.differences = differences;
                b.state(json!({"action":"ready","hash":hash,"token":session,"connection":connection}))
            }),
            Op::Leave {} => {
                let mut b = self.bridge_for(id);
                b.bound(id)?;
                b.error = None;
                b.state(json!({"action":"leave"}))
            }
            Op::Dismiss {lobby,peer} => self.bridge_for(id).state(json!({"action":"dismiss","lobby":lobby,"peer":peer})),
            Op::Approve { peer, remember } => {
                let mut b = self.bridge_for(id);
                b.bound(id)?;
                if !b.host.ok_or(DENIED)?.alive() {
                    b.end_world();
                    return Err(WORLD.into());
                }
                b.state(json!({"action":"approve","peer":peer,"remember":remember}))
            }
            action => {
                let req = match action {
                    Op::SetInvitations { lobby,open } => json!({"action":"setInvitations","lobby":lobby,"open":open}),
                    Op::Reinvite { lobby,peer } => json!({"action":"reinvite","lobby":lobby,"peer":peer}),
                    Op::Invite { lobby,peer } => json!({"action":"invite","lobby":lobby,"peer":peer}),
                    Op::Reject { peer } => {
                        json!({"action":"remove","peer":peer,"reason":"NOT_ALLOWED"})
                    }
                    Op::Kick { peer } => json!({"action":"remove","peer":peer,"reason":"KICKED"}),
                    Op::Ban { peer } => json!({"action":"remove","peer":peer,"reason":"BANNED"}),
                    _ => return Err(DENIED.into()),
                };
                let mut b = self.bridge_for(id);
                b.bound(id)?;
                b.state(req)
            }
        }
    }
}
