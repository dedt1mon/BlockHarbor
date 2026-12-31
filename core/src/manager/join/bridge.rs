//! Tunnel launches accept only the coordinator's current authenticated binding.
//! No address from IPC or a manifest can redirect the game to another service.
use super::{coop::Target, *};

const GONE: &str = "Сессия Steam изменилась или закрылась. Повтори вход через «Совместную игру».";
const LOOPBACK: &str = "127.0.0.1";

pub(super) struct Tunnel {
    /// This capability stays in memory. A receipt alone never authorizes launch.
    pub token: String,
    pub lobby: String,
    pub port: u16,
    verified: bool,
}

impl Tunnel {
    pub fn bind(token: String, p: &Profile, remote: &Target) -> Result<Self> {
        if token.is_empty()
            || token.len() > 256
            || remote.port == 0
            || remote.lobby.is_empty()
            || remote.lobby.len() > 64
            || !remote.lobby.bytes().all(|c| c.is_ascii_digit())
            || remote
                .lobby
                .parse::<u64>()
                .ok()
                .filter(|n| *n > 0)
                .is_none()
            || (p.loader == "vanilla") != remote.manifest.is_none()
        {
            return Err(GONE.into());
        }
        Ok(Self {
            token,
            lobby: remote.lobby.clone(),
            port: remote.port,
            verified: false,
        })
    }

    pub fn address(&self) -> String {
        format!("{LOOPBACK}:{}", self.port)
    }

    /// Called after backups, launch preparation and the final
    /// on-disk comparison. No network or coordinator access under the job lock.
    pub fn recheck(&mut self, remote: &Target, original: Option<&Manifest>) -> Result<()> {
        self.verified = false;
        if self.lobby != remote.lobby
            || self.port != remote.port
            || remote.manifest.as_ref() != original
        {
            return Err(GONE.into());
        }
        self.verified = true;
        Ok(())
    }

    /// A local profile starts at the menu and discovers the world via LAN.
    /// Steam membership does not authorize a direct server login.
    pub fn require_verified(&self) -> Result<()> {
        self.verified.then_some(()).ok_or_else(|| GONE.into())
    }
}
