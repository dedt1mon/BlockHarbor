//! BlockHarbor co-op protocol, major version 1.
//!
//! A Link is one authenticated peer and one ordered reliable message transport.
//! The caller owns identity, friendship, lobby membership, endpoint discovery,
//! the guest listener and the decision to approve. The Link never dials an
//! address furnished by a peer. Ready is cooperative synchronization, not
//! proof of the remote client's mod inventory.
#[cfg(windows)]
mod windows;
#[cfg(windows)]
pub use windows::{game_loopback_peers, lan_listeners, server_pid};
mod check;
pub use check::self_test;
mod skins;
pub use skins::{HdPair, HdStore, HdWriter, Skin};
mod streams;
mod wire;

use bh_sync::{Game, MAX_BYTES};
use sha2::{Digest, Sha512};
use std::net::TcpStream;
use std::sync::Arc;
use std::time::{Duration, Instant};
use streams::Pool;
pub use wire::{reject, MAX_FRAME};
use wire::{Control, Frame, Outbox, CHUNK};

/// The Steam seat count includes the owner. The IPC limit and the number
/// of remote channels count guests only. Slot zero is reserved for the owner.
pub const MAX_PLAYERS: usize = 64;
pub const MAX_GUESTS: u32 = (MAX_PLAYERS - 1) as u32;

pub type Result<T> = std::result::Result<T, String>;
const PROTO: &str = "PROTO_MISMATCH";
const BAD_LIST: &str = "BAD_MANIFEST";
const VERSION: &str = "VERSION_MISMATCH";
const KEEPALIVE: Duration = Duration::from_secs(15);
const TIMEOUT: Duration = Duration::from_secs(60);
const BASE: u8 = 1;
const SKINS: u8 = 2;
const CAPES: u8 = 4;
const HD: u8 = 8;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Phase {
    Connecting,
    Waiting,
    Syncing,
    Matched,
    Ready,
}

struct Transfer {
    size: usize,
    bytes: Vec<u8>,
    hash: Sha512,
}

pub struct Link {
    app: u32,
    lobby: u64,
    game: Game,
    host: bool,
    nonce: String,
    phase: Phase,
    manifest: Option<Arc<Vec<u8>>>,
    digest: Option<String>,
    cached: Option<Arc<Vec<u8>>>,
    requested: bool,
    send_offset: usize,
    incoming: Option<Transfer>,
    out: Outbox,
    pool: Pool,
    skins: Box<skins::Exchange>,
    last_rx: Instant,
    last_probe: Instant,
    last_pong: u32,
    probe_seq: u32,
    ping_ms: Option<u32>,
    // After any wire error the caller can still send reject(), but cannot
    // accidentally continue pumping an invalid connection.
    error: Option<String>,
}

fn valid_game(game: &Game) -> bool {
    let valid = |x: &str| {
        x.len() <= 150
            && x.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._+- ".contains(&c))
    };
    matches!(
        game.loader.as_str(),
        "vanilla" | "fabric" | "forge" | "neoforge"
    ) && !game.minecraft.trim().is_empty()
        && valid(&game.minecraft)
        && valid(&game.loader_version)
}

fn compatible(host: &Game, guest: &Game) -> bool {
    valid_game(host)
        && valid_game(guest)
        && host.minecraft == guest.minecraft
        && host.loader == guest.loader
        && (host.loader_version.is_empty() || host.loader_version == guest.loader_version)
}

fn digest(bytes: &[u8]) -> String {
    hex::encode(Sha512::digest(bytes))
}

impl Link {
    fn new(app: u32, lobby: u64, game: Game, port: Option<u16>) -> Result<Self> {
        if app == 0 || lobby == 0 {
            return Err("NOT_ALLOWED".into());
        }
        if !valid_game(&game) {
            return Err(VERSION.into());
        }
        let now = Instant::now();
        Ok(Self {
            app,
            lobby,
            game,
            host: port.is_some(),
            nonce: String::new(),
            phase: Phase::Connecting,
            manifest: None,
            digest: None,
            cached: None,
            requested: false,
            send_offset: 0,
            incoming: None,
            out: Outbox::default(),
            pool: Pool::new(port),
            skins: Box::default(),
            last_rx: now,
            last_probe: now,
            last_pong: 0,
            probe_seq: 0,
            ping_ms: None,
            error: None,
        })
    }

    /// The socket destination is fixed by the local host before authorization.
    pub fn host(
        app: u32,
        lobby: u64,
        game: Game,
        manifest: Arc<Vec<u8>>,
        port: u16,
    ) -> Result<Self> {
        if manifest.len() > MAX_BYTES {
            return Err(BAD_LIST.into());
        }
        let hash = digest(&manifest);
        Self::host_with_digest(app, lobby, game, manifest, port, hash)
    }

    /// Reuse the SHA-512 of the local host's immutable manifest already
    /// computed for the lobby. The guest still hashes every received byte.
    pub fn host_with_digest(
        app: u32,
        lobby: u64,
        game: Game,
        manifest: Arc<Vec<u8>>,
        port: u16,
        hash: String,
    ) -> Result<Self> {
        if port == 0 {
            return Err("WORLD_NOT_OPEN".into());
        }
        if manifest.len() > MAX_BYTES
            || manifest.is_empty() != (game.loader == "vanilla")
            || hash.len() != 128
            || !hash.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return Err(BAD_LIST.into());
        }
        let mut link = Self::new(app, lobby, game, Some(port))?;
        link.digest = Some(hash.to_ascii_lowercase());
        link.manifest = Some(manifest);
        Ok(link)
    }

    /// Supplying the last verified manifest avoids downloading it a second
    /// time. A stale digest always falls back to the full bounded transfer.
    pub fn guest(app: u32, lobby: u64, game: Game, cached: Option<Arc<Vec<u8>>>) -> Result<Self> {
        let mut link = Self::new(app, lobby, game, None)?;
        link.cached = cached.filter(|m| m.len() <= MAX_BYTES);
        link.nonce = uuid::Uuid::new_v4().simple().to_string();
        link.out.control(Control::Hello {
            app,
            lobby,
            launcher: env!("CARGO_PKG_VERSION").into(),
            game: link.game.clone(),
            capabilities: BASE | SKINS | CAPES | HD,
            nonce: link.nonce.clone(),
        })?;
        Ok(link)
    }
    /// Optional host-only process identity from the launcher's local status probe.
    /// No remote control frame carries a PID or can change it.
    pub fn pin_server(&mut self, pid: u32) -> Result<()> {
        if !self.host || self.phase != Phase::Connecting || pid == 0 {
            return Err(PROTO.into());
        }
        self.pool.pid = Some(pid);
        Ok(())
    }
    pub fn phase(&self) -> Phase {
        self.phase
    }
    pub fn streams(&self) -> usize {
        self.pool.len()
    }
    /// Local visit signal only. Does not inspect or retain game packets.
    pub fn play_stream(&self) -> Option<u32> {
        if self.phase == Phase::Ready {
            self.pool.play_stream()
        } else {
            None
        }
    }
    pub fn manifest(&self) -> Option<Arc<Vec<u8>>> {
        self.manifest.clone()
    }
    pub fn manifest_hash(&self) -> Option<String> {
        self.digest.clone()
    }
    pub fn ping_ms(&self) -> Option<u32> {
        self.ping_ms
    }
    pub fn reject(code: &str) -> Vec<u8> {
        reject(code)
    }
    pub fn outgoing(&self) -> Option<&[u8]> {
        self.out.first()
    }
    /// Call only after the reliable transport actually accepted outgoing().
    pub fn sent(&mut self) {
        self.out.sent();
    }

    pub fn approve(&mut self) -> Result<()> {
        self.healthy()?;
        if !self.host || self.phase != Phase::Waiting {
            return Err("NOT_ALLOWED".into());
        }
        self.out.control(Control::HelloAck {
            nonce: self.nonce.clone(),
            game: self.game.clone(),
            sha512: self.digest.clone().ok_or(BAD_LIST)?,
            size: self.manifest.as_ref().ok_or(BAD_LIST)?.len() as u32,
        })?;
        self.phase = Phase::Syncing;
        self.last_probe = Instant::now();
        Ok(())
    }

    /// Explicit local consent after parsing, comparing and, where needed,
    /// transactionally fixing the received manifest via bh-sync.
    pub fn ready(&mut self) -> Result<()> {
        self.healthy()?;
        if self.host || self.phase != Phase::Matched {
            return Err("NOT_ALLOWED".into());
        }
        self.out.control(Control::Ready {
            sha512: self.digest.clone().ok_or(BAD_LIST)?,
        })?;
        self.phase = Phase::Ready;
        Ok(())
    }

    /// Only accepted streams of the caller's own loopback listener are valid.
    pub fn add_stream(&mut self, socket: TcpStream) -> Result<()> {
        self.healthy()?;
        if self.host || self.phase != Phase::Ready {
            return Err("NOT_ALLOWED".into());
        }
        self.pool.add(socket, &mut self.out, Instant::now())
    }

    fn healthy(&self) -> Result<()> {
        if let Some(err) = &self.error {
            return Err(err.clone());
        }
        if self.last_rx.elapsed() >= TIMEOUT {
            return Err("TIMEOUT".into());
        }
        Ok(())
    }

    fn fail(&mut self, code: String) -> String {
        self.pool.clear();
        *self.skins = Default::default();
        self.incoming = None;
        self.out = Outbox::default();
        self.error = Some(code.clone());
        code
    }

    pub fn receive(&mut self, bytes: &[u8]) -> Result<()> {
        let result =
            self.healthy()
                .and_then(|_| wire::decode(bytes))
                .and_then(|frame| match frame {
                    Frame::Control(ctrl) => self.control(ctrl),
                    Frame::Skin(frame) if self.phase == Phase::Ready => {
                        self.skins
                            .receive(self.host, frame, Instant::now(), &mut self.out)
                    }
                    Frame::Chunk(offset, body) => self.chunk(offset, body),
                    Frame::Game(kind, id, body) if self.phase == Phase::Ready => {
                        self.pool
                            .receive(kind, id, body, &mut self.out, Instant::now())
                    }
                    _ => Err(PROTO.into()),
                });
        result.map_err(|e| self.fail(e))?;
        self.last_rx = Instant::now();
        Ok(())
    }

    fn control(&mut self, ctrl: Control) -> Result<()> {
        match ctrl {
            Control::Reject { code } => return Err(wire::known(&code).into()),
            Control::Hello {
                app,
                lobby,
                launcher,
                game,
                capabilities,
                nonce,
            } if self.host && self.phase == Phase::Connecting => {
                if app != self.app
                    || capabilities & BASE == 0
                    || nonce.len() != 32
                    || !nonce.bytes().all(|c| c.is_ascii_hexdigit())
                    || launcher.is_empty()
                    || launcher.len() > 64
                    || !launcher
                        .bytes()
                        .all(|c| c.is_ascii_alphanumeric() || b"._+-".contains(&c))
                {
                    return Err(PROTO.into());
                }
                if lobby != self.lobby {
                    return Err("NOT_ALLOWED".into());
                }
                if !compatible(&self.game, &game) {
                    return Err(VERSION.into());
                }
                self.nonce = nonce;
                self.skins.capable = capabilities & SKINS != 0;
                self.skins.capes = self.skins.capable && capabilities & CAPES != 0;
                self.skins.hd.capable = self.skins.capes && capabilities & HD != 0;
                self.phase = Phase::Waiting;
            }
            Control::HelloAck {
                nonce,
                game,
                sha512,
                size,
            } if !self.host && self.phase == Phase::Connecting => {
                if nonce != self.nonce {
                    return Err(PROTO.into());
                }
                if !compatible(&game, &self.game) {
                    return Err(VERSION.into());
                }
                self.offer(sha512, size as usize)?;
            }
            Control::Request if self.host && self.phase == Phase::Syncing && !self.requested => {
                if self.game.loader == "vanilla" {
                    return Err(PROTO.into());
                }
                self.requested = true;
            }
            Control::Ready { sha512 } if self.host && self.phase == Phase::Syncing => {
                if self.digest.as_ref() != Some(&sha512)
                    || self.requested
                        && self.send_offset != self.manifest.as_ref().ok_or(BAD_LIST)?.len()
                {
                    return Err(BAD_LIST.into());
                }
                self.phase = Phase::Ready;
            }
            Control::Ping { seq } if self.authorized() => {
                self.out.control(Control::Pong { seq })?;
            }
            Control::Pong { seq } if self.authorized() => {
                // Replies must follow the probes in order on this reliable
                // link. A late reply is valid, but cannot update the RTT of
                // a newer probe. An unsolicited reply cannot extend liveness.
                if self.last_pong == self.probe_seq || seq != self.last_pong.wrapping_add(1).max(1)
                {
                    return Err(PROTO.into());
                }
                self.last_pong = seq;
                if seq == self.probe_seq {
                    self.ping_ms =
                        Some(self.last_probe.elapsed().as_millis().min(u32::MAX as u128) as u32);
                }
            }
            _ => return Err(PROTO.into()),
        }
        Ok(())
    }

    fn authorized(&self) -> bool {
        matches!(self.phase, Phase::Syncing | Phase::Matched | Phase::Ready)
    }

    fn offer(&mut self, sha: String, size: usize) -> Result<()> {
        if size > MAX_BYTES
            || (size == 0) != (self.game.loader == "vanilla")
            || sha.len() != 128
            || !sha.bytes().all(|c| c.is_ascii_hexdigit())
        {
            return Err(BAD_LIST.into());
        }
        self.last_probe = Instant::now();
        self.digest = Some(sha.clone());
        if size == 0 {
            if sha != digest(&[]) {
                return Err(BAD_LIST.into());
            }
            self.cached = None;
            self.manifest = Some(Arc::new(vec![]));
            self.phase = Phase::Matched;
        } else if let Some(cache) = self
            .cached
            .take()
            .filter(|m| m.len() == size && digest(m) == sha)
        {
            self.manifest = Some(cache);
            self.phase = Phase::Matched;
        } else {
            self.incoming = Some(Transfer {
                size,
                bytes: Vec::with_capacity(size),
                hash: Sha512::new(),
            });
            self.out.control(Control::Request)?;
            self.phase = Phase::Syncing;
        }
        Ok(())
    }

    fn chunk(&mut self, offset: usize, body: &[u8]) -> Result<()> {
        let transfer = self.incoming.as_mut().ok_or(PROTO)?;
        if offset != transfer.bytes.len() || body.len() != (transfer.size - offset).min(CHUNK) {
            return Err(BAD_LIST.into());
        }
        transfer.hash.update(body);
        transfer.bytes.extend_from_slice(body);
        if transfer.bytes.len() == transfer.size {
            let complete = self.incoming.take().ok_or(BAD_LIST)?;
            if self.digest.as_ref() != Some(&hex::encode(complete.hash.finalize())) {
                return Err(BAD_LIST.into());
            }
            self.manifest = Some(Arc::new(complete.bytes));
            self.phase = Phase::Matched;
        }
        Ok(())
    }

    pub fn tick(&mut self) -> Result<()> {
        let result = self.pump();
        result.map_err(|e| self.fail(e))
    }
    fn pump(&mut self) -> Result<()> {
        self.healthy()?;
        let now = Instant::now();
        if self.authorized() && self.last_probe.elapsed() >= KEEPALIVE {
            self.last_probe = now;
            self.probe_seq = self.probe_seq.wrapping_add(1).max(1);
            self.out.control(Control::Ping {
                seq: self.probe_seq,
            })?;
        }
        if self.host && self.phase == Phase::Syncing && self.requested {
            let m = self.manifest.as_ref().ok_or(BAD_LIST)?;
            while self.send_offset < m.len() {
                let end = (self.send_offset + CHUNK).min(m.len());
                if !self.out.room(7 + end - self.send_offset) {
                    break;
                }
                self.out
                    .chunk(self.send_offset, &m[self.send_offset..end])?;
                self.send_offset = end;
            }
        }
        if self.phase == Phase::Ready {
            self.pool.tick(&mut self.out, now)?;
            self.skins.tick(self.host, &mut self.out, now)?;
            self.skins.hd_tick(self.host, &mut self.out, now)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests;
