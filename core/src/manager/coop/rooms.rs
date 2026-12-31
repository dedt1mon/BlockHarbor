//! Each live build keeps its own Steam worker, token, membership, tunnel,
//! invitation channel, mod plan, host endpoint and skin projection. Address
//! a room by its profile only. The webview never picks the helper or a port.
use super::*;

#[derive(Default)]
pub(in crate::manager) struct Rooms {
    pub(super) slots: Vec<Bridge>,
    pub(super) preferred: String,
}

impl Rooms {
    pub(in crate::manager) fn shutdown(&mut self) {
        self.slots.clear();
        self.preferred.clear();
    }
    pub(in crate::manager) fn connected(&self) -> bool {
        self.slots.iter().any(Bridge::connected)
    }
    pub(in crate::manager) fn in_room(&self) -> bool {
        self.slots.iter().any(Bridge::in_room)
    }
    pub(in crate::manager) fn using_profile(&self, id: &str) -> bool {
        self.slots.iter().any(|b| b.using_profile(id))
    }
    pub(in crate::manager) fn profiles(&self) -> Vec<String> {
        self.slots
            .iter()
            .filter(|b| b.in_room())
            .map(|b| b.profile.clone())
            .collect()
    }
    pub(super) fn index(&self) -> Value {
        Value::Array(self.slots.iter().filter(|b|b.in_room()).map(|b|
            json!({"profile":b.profile,"lobby":b.lobby,"role":if b.host.is_some() {"host"} else {"guest"}})
        ).collect())
    }
    fn select(&mut self, id: &str) -> usize {
        // Reuse the idle worker receiving Steam notifications, preserving
        // the exact pending invitation and its short-lived approval.
        if let Some(i) = self
            .slots
            .iter()
            .position(|s| s.using_profile(id))
            .or_else(|| {
                self.slots
                    .iter()
                    .position(|s| !s.in_room() && s.connected())
            })
            .or_else(|| self.slots.iter().position(|s| !s.in_room()))
        {
            return i;
        }
        let i = self.slots.len();
        self.slots.push(Bridge::default());
        i
    }
    pub(super) fn trim_idle(&mut self) {
        let mut spare = false;
        for slot in &mut self.slots {
            if !slot.in_room() && slot.connected() {
                if spare {
                    slot.shutdown()
                }
                spare = true;
            }
        }
    }
}

pub(in crate::manager) struct Selected<'a> {
    rooms: MutexGuard<'a, Rooms>,
    index: usize,
}
impl std::ops::Deref for Selected<'_> {
    type Target = Bridge;
    fn deref(&self) -> &Self::Target {
        &self.rooms.slots[self.index]
    }
}
impl std::ops::DerefMut for Selected<'_> {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.rooms.slots[self.index]
    }
}
impl Selected<'_> {
    pub(super) fn open(&mut self, explicit: bool) -> Result<()> {
        if self.connected() {
            return Ok(());
        }
        if !explicit && !self.rooms.connected() {
            return Err(UNAVAILABLE.into());
        }
        let slot = u8::try_from(self.index).map_err(|_| DENIED)?;
        self.error = None;
        self.pipe = Some(pipe::Pipe::spawn(slot)?);
        if let Err(e) = self.status() {
            self.shutdown();
            return Err(e);
        }
        Ok(())
    }
    pub(super) fn already_joined(&self, lobby: &str) -> bool {
        !lobby.is_empty()
            && self
                .rooms
                .slots
                .iter()
                .any(|b| b.in_room() && b.lobby == lobby)
    }
    pub(super) fn duplicate_endpoint(&self, endpoint: Endpoint) -> bool {
        self.rooms
            .slots
            .iter()
            .any(|b| b.in_room() && b.host.is_some_and(|ep| ep.port == endpoint.port))
    }
    pub(super) fn online(&self) -> bool {
        self.rooms.connected()
    }
}
impl Manager {
    /// Only read existing slots. This never creates, selects or joins a room.
    pub fn steam_connected(&self) -> bool {
        self.bridge().connected()
    }

    /// The desktop startup monitor is the sole initiator of the first pipe.
    /// The initial SDK handshake can take seconds. Do not hold the rooms or
    /// migration lock across it, or block the first view of Multiplayer.
    pub fn connect_steam_background(&self) -> Result<()> {
        if self.steam_connected() {
            return Ok(());
        }
        let mut idle = Bridge::default();
        idle.pipe = Some(pipe::Pipe::spawn(0)?);
        if idle.status()?["connected"] != true {
            return Err(UNAVAILABLE.into());
        }
        let _access = self.user_access()?;
        let mut rooms = self.bridge();
        if !rooms.connected() && !rooms.in_room() {
            let index = rooms.select("");
            rooms.slots[index] = idle;
        }
        Ok(())
    }

    pub(in crate::manager) fn bridge_for(&self, id: &str) -> Selected<'_> {
        let mut rooms = self.bridge();
        let index = rooms.select(id);
        Selected { rooms, index }
    }
    pub(in crate::manager) fn chat_for(&self, id: &str) -> Option<Arc<chat::Channel>> {
        self.invite_chat
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .get(id)?
            .upgrade()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rooms_never_route_a_foreign_claim_or_close_a_sibling() {
        let mut r = Rooms::default();
        for id in ["a", "b", "c"] {
            let index = r.select(id);
            let b = &mut r.slots[index];
            b.profile = id.to_string();
            b.token = format!("token-{id}");
            b.lobby = format!("room-{id}");
        }
        assert_eq!(r.index().as_array().unwrap().len(), 3);
        let b = r.select("b");
        assert!(r.slots[b].bound("a").is_err());
        r.slots[b].shutdown();
        assert!(!r.using_profile("b"));
        let a = r.select("a");
        let c = r.select("c");
        assert_eq!(r.slots[a].token, "token-a");
        assert_eq!(r.slots[c].lobby, "room-c");
        assert_eq!(r.select("d"), b);
        assert_eq!(r.profiles(), ["a", "c"]);
    }
}
