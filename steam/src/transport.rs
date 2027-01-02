use bh_sync::Game;
use serde::{Deserialize, Serialize};

pub type Result<T> = std::result::Result<T, String>;
pub type Peer = u64;
pub type Conn = u32;
pub const APP_ID: u32 = 480;

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct HostInfo {
    pub name: String,
    pub game: Game,
    pub limit: u32,
    pub hash: String,
}
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct Friend {
    pub id: String,
    pub name: String,
    pub online: bool,
    // Internal Steam presence. Keep the existing friends wire format.
    #[serde(skip)]
    pub playing: bool,
    pub lobby: Option<String>,
}
#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Stats {
    pub ping_ms: Option<u32>,
    pub loss_pct: Option<u32>,
    pub route: String,
}
#[derive(Debug)]
pub enum Event {
    OverlayOpened,
    Hosted(u64),
    Joined {
        lobby: u64,
        owner: Peer,
        info: HostInfo,
    },
    Invite {
        lobby: u64,
        from: Peer,
        accepted: bool,
    },
    Error(String),
    Incoming {
        conn: Conn,
        peer: Peer,
    },
    Connected {
        conn: Conn,
        peer: Peer,
    },
    Closed {
        conn: Conn,
        reason: String,
    },
    Message {
        conn: Conn,
        data: Vec<u8>,
    },
}
pub trait Transport {
    fn poll(&mut self) -> Result<Vec<Event>>;
    fn me(&self) -> Peer;
    fn name(&self, peer: Peer) -> String;
    fn friends(&self) -> Vec<Friend>;
    // Display only. Joining and inviting always check the live Steam state.
    fn contacts(&self, _hosting: bool) -> std::rc::Rc<[Friend]> {
        self.friends().into()
    }
    fn is_friend(&self, peer: Peer) -> bool;
    // Snapshot the small lobby once when rendering a potentially large friends list.
    fn members(&self, lobby: u64) -> std::collections::HashSet<Peer>;
    fn member(&self, lobby: u64, peer: Peer) -> bool;
    fn owner(&self, lobby: u64) -> Peer;
    fn host(&mut self, info: &HostInfo, private: bool) -> Result<()>;
    fn join(&mut self, lobby: u64) -> Result<()>;
    fn join_invited(&mut self, lobby: u64, _sender: Peer) -> Result<()> {
        self.join(lobby)
    }
    // Zero = no guest support (old host) or admissions closed.
    fn referral_epoch(&self, _lobby: u64) -> u64 { 0 }
    fn set_invitations(&mut self, _lobby: u64, _open: bool) -> Result<()> {
        Err("NOT_ALLOWED".into())
    }
    fn leave(&mut self);
    fn invite(&mut self, lobby: u64, peer: Option<Peer>, repeat: bool) -> Result<()>;
    fn listen(&mut self) -> Result<()>;
    fn unlisten(&mut self);
    fn connect(&mut self, peer: Peer) -> Result<Conn>;
    fn accept(&mut self, conn: Conn) -> Result<()>;
    fn close(&mut self, conn: Conn, reason: &str);
    // false signifies backpressure. Keep the current frame to retry.
    fn send(&mut self, conn: Conn, data: &[u8]) -> Result<bool>;
    fn stats(&self, conn: Conn) -> Stats;
}
