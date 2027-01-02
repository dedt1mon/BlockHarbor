//! Two independent service instances. Only the Steam callback queue is simulated.
//! Frames, manifests, the game listener and both directions of TCP are real.
use super::*;
use std::cell::RefCell;
use std::io::{ErrorKind, Read, Write};
use std::net::TcpStream;
use std::rc::Rc;

// Test-only solid RGBA image with no player data.
pub(super) const PNG: &str = "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAYAAACqaXHeAAAAmElEQVR4nO3QMREAIBDAsNeEFzzjCmRkoEP2Xmevc382OkBrgA7QGqADtAboAK0BOkBrgA7QGqADtAboAK0BOkBrgA7QGqADtAboAK0BOkBrgA7QGqADtAboAK0BOkBrgA7QGqADtAboAK0BOkBrgA7QGqADtAboAK0BOkBrgA7QGqADtAboAK0BOkBrgA7QGqADtAboAO0BDEPiHauipXUAAAAASUVORK5CYII=";

const HOST: Peer = 76_561_198_000_000_001;
const GUEST: Peer = HOST + 1;
const THIRD: Peer = HOST + 1_000;
const LOBBY: u64 = 109_775_245_000_000_011;

#[derive(Default)]
struct Network {
    epoch: u64,
    lobby: u64,
    info: Option<HostInfo>,
    listed: bool,
    listener: bool,
    members: HashSet<Peer>,
    mail: BTreeMap<Peer, Vec<Event>>,
    next: Conn,
    fail_next_connect: bool,
    clients: BTreeMap<Conn, Peer>,
    sent: Vec<Vec<u8>>,
    overlays: Vec<u64>,
    extra: Vec<Peer>,
    offline: HashSet<Peer>,
    playing: HashSet<Peer>,
    refuse: HashSet<Peer>,
}
struct Fake {
    id: Peer,
    other: Peer,
    friend: bool,
    blocked: bool,
    network: Rc<RefCell<Network>>,
}
impl Fake {
    fn endpoint(&self, conn: Conn) -> Peer {
        if self.id == HOST {
            self.network
                .borrow()
                .clients
                .get(&conn)
                .copied()
                .unwrap_or(self.other)
        } else {
            HOST
        }
    }

    fn queue(&self, id: Peer, event: Event) {
        self.network
            .borrow_mut()
            .mail
            .entry(id)
            .or_default()
            .push(event);
    }
}
impl Transport for Fake {
    fn poll(&mut self) -> Result<Vec<Event>> {
        Ok(self
            .network
            .borrow_mut()
            .mail
            .remove(&self.id)
            .unwrap_or_default())
    }
    fn me(&self) -> Peer {
        self.id
    }
    fn name(&self, peer: Peer) -> String {
        format!("Test {peer}")
    }
    fn friends(&self) -> Vec<Friend> {
        let net = self.network.borrow();
        std::iter::once(self.other)
            .chain(net.extra.iter().copied())
            .filter(|peer| self.is_friend(*peer))
            .map(|peer| Friend {
                id: peer.to_string(),
                name: self.name(peer),
                online: !net.offline.contains(&peer),
                playing: net.playing.contains(&peer),
                lobby: (self.id != HOST && net.listed).then(|| net.lobby.to_string()),
            })
            .collect()
    }
    fn members(&self, lobby: u64) -> HashSet<Peer> {
        if lobby == self.network.borrow().lobby {
            self.network.borrow().members.clone()
        } else {
            HashSet::new()
        }
    }
    fn is_friend(&self, peer: Peer) -> bool {
        self.friend
            && (self.other == peer || self.id == GUEST && peer == THIRD || self.id == HOST && (GUEST..GUEST + 64).contains(&peer))
    }
    fn member(&self, lobby: u64, peer: Peer) -> bool {
        lobby == self.network.borrow().lobby && self.network.borrow().members.contains(&peer)
    }
    fn owner(&self, lobby: u64) -> Peer {
        if self.member(lobby, HOST) {
            HOST
        } else {
            0
        }
    }
    fn host(&mut self, info: &HostInfo, private: bool) -> Result<()> {
        self.network.borrow_mut().listed = !private;
        self.network.borrow_mut().info = Some(info.clone());
        self.network.borrow_mut().members.insert(self.id);
        let lobby = self.network.borrow().lobby;
        self.queue(self.id, Event::Hosted(lobby));
        Ok(())
    }
    fn join(&mut self, lobby: u64) -> Result<()> {
        assert_eq!(lobby, self.network.borrow().lobby);
        let info = self.network.borrow().info.clone().unwrap();
        self.network.borrow_mut().members.insert(self.id);
        self.queue(
            self.id,
            Event::Joined {
                lobby,
                owner: if self.id == THIRD { HOST } else { self.other },
                info,
            },
        );
        Ok(())
    }
    fn referral_epoch(&self, lobby: u64) -> u64 {
        if self.member(lobby, self.id) { self.network.borrow().epoch } else { 0 }
    }
    fn set_invitations(&mut self, lobby: u64, open: bool) -> Result<()> {
        if self.owner(lobby) != self.id { return Err(DENY.into()); }
        self.network.borrow_mut().epoch = if open { 202 } else { 0 };
        Ok(())
    }
    fn leave(&mut self) {
        self.network.borrow_mut().members.remove(&self.id);
    }
    fn invite(&mut self, lobby: u64, peer: Option<Peer>, repeat: bool) -> Result<()> {
        let Some(peer) = peer else {
            self.network.borrow_mut().overlays.push(lobby);
            return Ok(());
        };
        let net = self.network.borrow();
        if net.offline.contains(&peer) || net.refuse.contains(&peer) {
            return Err(DENY.into());
        }
        drop(net);
        assert_eq!(self.member(lobby, peer), repeat);
        self.queue(
            peer,
            Event::Invite {
                lobby,
                from: self.id,
                accepted: false,
            },
        );
        Ok(())
    }
    fn listen(&mut self) -> Result<()> {
        self.network.borrow_mut().listener = true;
        Ok(())
    }
    fn unlisten(&mut self) {
        self.network.borrow_mut().listener = false;
    }
    fn connect(&mut self, peer: Peer) -> Result<Conn> {
        assert!(self.network.borrow().listener);
        if std::mem::take(&mut self.network.borrow_mut().fail_next_connect) {
            return Err("DISCONNECTED".into());
        }
        self.network.borrow_mut().next += 1;
        let conn = self.network.borrow().next;
        self.network.borrow_mut().clients.insert(conn, self.id);
        self.queue(
            peer,
            Event::Incoming {
                conn,
                peer: self.id,
            },
        );
        Ok(conn)
    }
    fn accept(&mut self, conn: Conn) -> Result<()> {
        self.queue(
            self.id,
            Event::Connected {
                conn,
                peer: self.endpoint(conn),
            },
        );
        self.queue(
            self.endpoint(conn),
            Event::Connected {
                conn,
                peer: self.id,
            },
        );
        Ok(())
    }
    fn close(&mut self, conn: Conn, reason: &str) {
        self.queue(
            self.endpoint(conn),
            Event::Closed {
                conn,
                reason: reason.into(),
            },
        );
    }
    fn send(&mut self, conn: Conn, data: &[u8]) -> Result<bool> {
        if std::mem::take(&mut self.blocked) {
            return Ok(false);
        }
        self.network.borrow_mut().sent.push(data.to_vec());
        self.queue(
            self.endpoint(conn),
            Event::Message {
                conn,
                data: data.to_vec(),
            },
        );
        Ok(true)
    }
    fn stats(&self, _: Conn) -> Stats {
        Stats::default()
    }
}

struct Pair {
    host: Service<Fake>,
    guest: Service<Fake>,
    game: Game,
    server: TcpListener,
    manifest: String,
}
impl Pair {
    fn new(loader: &str) -> Self {
        Self::at(loader, LOBBY)
    }
    fn at(loader: &str, lobby: u64) -> Self {
        let network = Rc::new(RefCell::new(Network {
            lobby,
            ..Network::default()
        }));
        let service = |id, other| {
            Service::new(Fake {
                id,
                other,
                friend: true,
                blocked: false,
                network: network.clone(),
            })
        };
        let (version, build) = match loader {
            "vanilla" => ("1.20.1", ""),
            "forge" => ("1.20.1", "47.3.0"),
            "neoforge" => ("1.21.1", "21.1.200"),
            _ => ("1.20.1", "0.16.0"),
        };
        let game = Game {
            minecraft: version.into(),
            loader: loader.into(),
            loader_version: build.into(),
        };
        let manifest = if loader == "vanilla" {
            String::new()
        } else {
            json!({
                "format":bh_sync::FORMAT, "formatVersion":1, "game":game,
                "files":[{"path":"mods/example.jar","modId":"example","version":"1.0",
                    "size":3, "side":"both", "hashes":{"sha512":hex::encode(Sha512::digest(b"mod"))}}]
            }).to_string()
        };
        let server = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        server.set_nonblocking(true).unwrap();
        let mut pair = Self {
            host: service(HOST, GUEST),
            guest: service(GUEST, HOST),
            game,
            server,
            manifest,
        };
        pair.open();
        pair
    }
    fn private(loader: &str) -> Self {
        let mut pair = Self::new(loader);
        pair.host.request(Request::Leave).unwrap();
        pair.open_with_privacy(true);
        pair
    }
    fn open(&mut self) {
        self.open_with_privacy(false);
    }
    fn open_with_privacy(&mut self, private: bool) {
        self.open_on(private, self.server.local_addr().unwrap().port());
    }
    fn open_on(&mut self, private: bool, port: u16) {
        let state = self
            .host
            .request(Request::Host {
                private,
                skins: None,
                game: self.game.clone(),
                pid: None,
                port,
                limit: 1,
                manifest: self.manifest.clone(),
            })
            .unwrap();
        assert_eq!(state["phase"], "creating");
        self.host.tick().unwrap();
        assert_eq!(
            self.host.state()["lobby"],
            self.host.net.network.borrow().lobby.to_string()
        );
    }
    fn pump(&mut self) {
        // Drain callbacks and all messages of the small fixture without sleeps.
        for _ in 0..10 {
            self.host.tick().unwrap();
            self.guest.tick().unwrap();
        }
    }
    fn join(&mut self) {
        self.guest
            .request(Request::Join {
                friend: None,
                inviter: None,
                accepted: false,
                skins: None,
                game: self.game.clone(),
                lobby: LOBBY.to_string(),
            })
            .unwrap();
        self.pump();
    }
    fn approve(&mut self, remember: bool) {
        assert_eq!(self.host.state()["guests"][0]["phase"], "waiting");
        self.host
            .request(Request::Approve {
                peer: GUEST.to_string(),
                remember,
            })
            .unwrap();
        self.pump();
    }
    fn ready(&mut self) -> u16 {
        let offer = self.guest.request(Request::Manifest).unwrap();
        assert_eq!(offer["manifest"], self.manifest);
        self.guest
            .request(Request::Ready {
                hash: offer["hash"].as_str().unwrap().into(),
                token: offer["token"].as_str().unwrap().into(),
                connection: offer["connection"].as_u64().unwrap(),
            })
            .unwrap();
        self.pump();
        assert_eq!(self.host.state()["guests"][0]["phase"], "ready");
        self.guest.state()["port"].as_u64().unwrap() as u16
    }
    fn remove(&mut self, reason: &str) {
        self.host
            .request(Request::Remove {
                peer: GUEST.to_string(),
                reason: reason.into(),
            })
            .unwrap();
        self.pump();
        assert_eq!(self.guest.state()["phase"], "idle");
        assert_eq!(self.guest.state()["error"], reason);
    }
    fn drop_link(&mut self) {
        let conn = self.guest.net.network.borrow().next;
        for net in [&mut self.host.net, &mut self.guest.net] {
            net.close(conn, "DISCONNECTED");
        }
        self.pump();
    }
    fn retry_now(&mut self) {
        let room = self.guest.room.as_mut().unwrap();
        assert!(room.retry.is_some());
        room.retry = Some(Instant::now());
        self.pump();
    }
    fn until<T>(&mut self, mut op: impl FnMut(&TcpListener) -> std::io::Result<T>) -> T {
        let start = Instant::now();
        loop {
            self.pump();
            match op(&self.server) {
                Ok(value) => return value,
                Err(e)
                    if e.kind() == ErrorKind::WouldBlock
                        && start.elapsed() < Duration::from_secs(5) =>
                {
                    std::thread::sleep(Duration::from_millis(1));
                }
                Err(e) => panic!("Loopback failed: {e}"),
            }
        }
    }
}

#[test]
fn guest_lan_advertises_only_an_approved_local_tunnel_then_stops() {
    use std::net::UdpSocket;
    let receiver = UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    receiver
        .set_read_timeout(Some(Duration::from_millis(120)))
        .unwrap();
    let mut buffer = [0; 128];
    let mut pair = Pair::new("fabric");
    pair.join();
    let target = receiver.local_addr().unwrap().port();
    // Freeze only the LAN advertisement clock. TCP acceptance under CPU
    // load can take longer than a full 75 ms advertisement period.
    let start = Instant::now();
    let discovery = &mut pair.guest.room.as_mut().unwrap().discovery;
    discovery.target = Some(target);
    discovery.test_time = Some(start);
    pair.pump();
    assert_eq!(pair.guest.state()["phase"], "compare");
    assert!(receiver.recv_from(&mut buffer).is_err());
    let local = pair.ready();
    let (len, from) = receiver.recv_from(&mut buffer).unwrap();
    assert_eq!(from.ip(), Ipv4Addr::LOCALHOST);
    assert_eq!(
        &buffer[..len],
        format!("[MOTD]BlockHarbor · Steam[/MOTD][AD]{local}[/AD]").as_bytes()
    );
    let _game = TcpStream::connect((from.ip(), local)).unwrap();
    let (_, address) = pair.until(TcpListener::accept);
    assert!(address.ip().is_loopback());
    // Ticks within the same interval cannot produce more datagrams.
    pair.guest.room.as_mut().unwrap().discovery.test_time = Some(start + Duration::from_millis(74));
    pair.pump();
    assert!(receiver.recv_from(&mut buffer).is_err());
    pair.guest.room.as_mut().unwrap().discovery.test_time = Some(start + Duration::from_millis(75));
    pair.pump();
    let (next_len, next_from) = receiver.recv_from(&mut buffer).unwrap();
    assert_eq!(next_from, from);
    assert_eq!(next_len, len);
    assert_eq!(
        &buffer[..next_len],
        format!("[MOTD]BlockHarbor · Steam[/MOTD][AD]{local}[/AD]").as_bytes()
    );
    assert!(receiver.recv_from(&mut buffer).is_err());
    pair.drop_link();
    // Force the cooldown to expire without sleeping.
    pair.guest.room.as_mut().unwrap().discovery = lan::Discovery::default();
    pair.guest.room.as_mut().unwrap().discovery.target = Some(target);
    pair.pump();
    assert!(receiver.recv_from(&mut buffer).is_err());
    pair.guest.request(Request::Leave).unwrap();
    pair.pump();
    assert!(TcpStream::connect((from.ip(), local)).is_err());
}

#[test]
#[ignore = "Runs an offline Java 11+ LAN receiver against the guest tunnel"]
fn java_lan_receiver_discovers_and_dials_the_steam_guest_tunnel() {
    use std::io::{BufRead, BufReader};
    use std::process::{Command, Stdio};
    let mut pair = Pair::new("vanilla");
    pair.join();
    assert_eq!(pair.guest.state()["phase"], "ready");
    let mut child = Command::new("java")
        .args([
            "-Dfile.encoding=UTF-8",
            "src/service/tests/LanReceiver.java",
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut line = String::new();
    let mut stdout = BufReader::new(child.stdout.take().unwrap());
    stdout.read_line(&mut line).unwrap();
    let target: u16 = line.trim().parse().expect("Java did not bind a UDP port");
    let room = pair.guest.room.as_mut().unwrap();
    room.discovery.target = Some(target);
    let expected = room.port;
    let (mut game, _) = pair.until(TcpListener::accept);
    let mut byte = [0];
    game.set_nonblocking(true).unwrap();
    assert_eq!(pair.until(|_| game.read(&mut byte)), 1);
    assert_eq!(byte, [73]);
    line.clear();
    stdout.read_line(&mut line).unwrap();
    assert_eq!(line.trim(), format!("127.0.0.1:{expected}"));
    assert!(child.wait().unwrap().success());
}

#[test]
fn friend_invite_auto_admission_and_manifest_gate_real_bidirectional_tcp() {
    let mut pair = Pair::new("fabric");
    pair.host
        .request(Request::Invite {
            lobby: Some(LOBBY.to_string()),
            peer: Some(GUEST.to_string()),
        })
        .unwrap();
    pair.pump();
    assert_eq!(pair.guest.state()["invite"]["lobby"], LOBBY.to_string());
    pair.host.net.blocked = true;
    pair.guest.net.blocked = true;
    pair.join();
    assert!(pair.guest.state()["invite"].is_null());
    assert!(pair.guest.state()["port"].is_null());
    assert!(pair.server.accept().is_err());
    assert_eq!(pair.guest.state()["phase"], "compare");
    let offer = pair.guest.request(Request::Manifest).unwrap();
    let token = offer["token"].as_str().unwrap().to_owned();
    let hash = hex::encode(Sha512::digest(&pair.manifest));
    assert_eq!(offer["hash"], hash);
    assert_eq!(
        bh_sync::parse(offer["manifest"].as_str().unwrap().as_bytes())
            .unwrap()
            .game,
        pair.game
    );
    for (hash, token) in [(hash, String::new()), ("0".repeat(128), token)] {
        assert_eq!(
            pair.guest
                .request(Request::Ready {
                    hash,
                    token,
                    connection: offer["connection"].as_u64().unwrap()
                })
                .unwrap_err(),
            DENY
        );
    }
    assert!(pair.guest.state()["port"].is_null());
    let port = pair.ready();
    let client =
        TcpStream::connect_timeout(&(Ipv4Addr::LOCALHOST, port).into(), Duration::from_secs(2))
            .unwrap();
    client.set_nonblocking(true).unwrap();
    let (game, addr) = pair.until(TcpListener::accept);
    assert!(addr.ip().is_loopback());
    game.set_nonblocking(true).unwrap();
    assert_eq!(pair.host.state()["guests"][0]["streams"], 1);
    // Single bytes make every nonblocking operation atomic.
    for (mut out, mut input, byte) in [(&client, &game, 0x01), (&game, &client, 0xfe)] {
        assert_eq!(pair.until(|_| out.write(&[byte])), 1);
        let mut buf = [0];
        assert_eq!(pair.until(|_| input.read(&mut buf)), 1);
        assert_eq!(buf, [byte]);
    }
    pair.guest.request(Request::Leave).unwrap();
    pair.pump();
    assert_eq!(pair.host.state()["guests"], json!([]));
    assert_eq!(pair.guest.state()["phase"], "idle");
}

#[test]
fn visit_reports_agree_on_host_and_guest_only_after_game_traffic() {
    let mut pair = Pair::new("fabric");
    pair.host.net.network.borrow_mut().epoch = 101;
    pair.join();
    let port = pair.ready();
    let mut client =
        TcpStream::connect_timeout(&(Ipv4Addr::LOCALHOST, port).into(), Duration::from_secs(2))
            .unwrap();
    let (mut world, _) = pair.until(TcpListener::accept);
    client.write_all(&[1; 50]).unwrap();
    world.write_all(&[2; 1000]).unwrap();
    pair.pump();
    std::thread::sleep(Duration::from_millis(2050));
    assert_eq!(pair.guest.request(Request::Activity).unwrap()["guestPlaying"], false);
    for snapshot in [pair.host.state(), pair.guest.state()] {
        assert_eq!(snapshot["_visits"], json!([]));
    }
    client.write_all(&[3; 1024]).unwrap();
    world.write_all(&[4; 20_000]).unwrap();
    world.set_nonblocking(true).unwrap();
    client.set_nonblocking(true).unwrap();
    for (mut reader, expected) in [(&world, 1074), (&client, 21_000)] {
        let mut count = 0;
        while count < expected {
            let n = pair.until(|_| reader.read(&mut [0; 4096]));
            assert!(n > 0);
            count += n;
        }
    }
    for (snapshot, remote) in [(pair.host.state(), GUEST), (pair.guest.state(), HOST)] {
        assert_eq!(snapshot["name"], format!("Test {HOST}"));
        assert_eq!(snapshot["_visits"].as_array().unwrap().len(), 1);
        assert_eq!(snapshot["_visits"][0]["guest"], format!("Test {GUEST}"));
        assert_eq!(snapshot["_visits"][0]["peer"], remote.to_string());
        assert_eq!(snapshot["_visits"][0]["name"], format!("Test {remote}"));
    }
    assert_eq!(pair.host.state()["guests"][0]["canReinvite"], false);
    let activity = pair.guest.request(Request::Activity).unwrap();
    assert_eq!(activity["guestPlaying"], true);
    assert_eq!(activity["canInvite"], true);
    assert_eq!(pair.host.request(Request::Activity).unwrap()["guestPlaying"], false);
    let again = || Request::Reinvite {
        lobby: LOBBY.to_string(),
        peer: GUEST.to_string(),
    };
    assert_eq!(pair.host.request(again()).unwrap_err(), DENY);
    drop(client);
    drop(world);
    pair.pump();
    assert_eq!(pair.host.state()["guests"][0]["canReinvite"], true);
    assert_eq!(pair.guest.request(Request::Activity).unwrap()["guestPlaying"], false);
    pair.host.request(again()).unwrap();
    pair.pump();
    assert_eq!(pair.guest.state()["invite"]["accepted"], false);
    pair.guest.request(Request::Leave).unwrap();
    pair.pump();
    assert_eq!(pair.host.state()["_visits"], json!([]));
    assert_eq!(pair.guest.state()["_visits"], json!([]));
}

#[test]
fn remembered_guest_reconnects_with_cached_manifest_but_must_recheck_mods() {
    let mut pair = Pair::private("fabric");
    pair.join();
    pair.approve(true);
    let prior = pair.guest.request(Request::Manifest).unwrap();
    let port = pair.ready();
    let verified = pair.guest.room.as_ref().unwrap().buffer.clone();
    pair.drop_link();
    assert_eq!(pair.guest.state()["phase"], "reconnecting");
    assert!(pair.guest.state()["port"].is_null());
    pair.retry_now();
    assert_eq!(pair.guest.state()["phase"], "compare");
    assert!(Arc::ptr_eq(
        &verified,
        &pair.guest.room.as_ref().unwrap().buffer
    ));
    let next = pair.guest.request(Request::Activity).unwrap();
    assert_eq!(next["token"], prior["token"]);
    assert_ne!(next["connection"], prior["connection"]);
    assert_eq!(
        pair.guest
            .request(Request::Ready {
                hash: prior["hash"].as_str().unwrap().to_owned(),
                token: prior["token"].as_str().unwrap().to_owned(),
                connection: prior["connection"].as_u64().unwrap(),
            })
            .unwrap_err(),
        DENY
    );
    assert!(pair.guest.state()["port"].is_null());
    assert_eq!(pair.ready(), port);
    let old = pair.guest.state()["token"].clone();
    pair.remove("KICKED");
    pair.join();
    assert_eq!(pair.guest.state()["error"], "KICKED");
    pair.host
        .request(Request::Invite {
            lobby: Some(LOBBY.to_string()),
            peer: Some(GUEST.to_string()),
        })
        .unwrap();
    pair.join();
    assert_ne!(pair.guest.state()["token"], old);
    let hash = hex::encode(Sha512::digest(&pair.manifest));
    assert!(pair
        .guest
        .request(Request::Ready {
            hash,
            token: old.as_str().unwrap().into(),
            connection: 1,
        })
        .is_err());
    pair.ready();
}

#[test]
fn vanilla_skips_manifest_and_session_ban_expires_on_host_leave() {
    let mut pair = Pair::new("vanilla");
    pair.join();
    assert_eq!(pair.guest.state()["phase"], "ready");
    assert!(pair.guest.request(Request::Manifest).is_err());
    pair.remove("BANNED");
    pair.join();
    assert_eq!(pair.guest.state()["error"], "BANNED");
    assert_eq!(pair.host.state()["guests"], json!([]));
    pair.host.request(Request::Leave).unwrap();
    assert!(!pair.host.net.network.borrow().listener);
    pair.open();
    pair.join();
    assert_eq!(pair.guest.state()["phase"], "ready");
    pair.host.request(Request::Shutdown).unwrap();
    pair.pump();
    assert_eq!(pair.guest.state()["error"], LOST);
}

#[test]
fn rejects_unverified_friendship_and_membership_before_and_after_approval() {
    let mut pair = Pair::private("vanilla");
    pair.host.net.friend = false;
    assert!(pair
        .host
        .request(Request::Invite {
            lobby: Some(LOBBY.to_string()),
            peer: Some(GUEST.to_string())
        })
        .is_err());
    pair.join();
    assert_eq!(pair.guest.state()["error"], DENY);
    assert_eq!(pair.host.state()["guests"], json!([]));
    pair.host.net.friend = true;
    pair.guest.net.friend = false;
    pair.host
        .request(Request::Invite {
            lobby: Some(LOBBY.to_string()),
            peer: Some(GUEST.to_string()),
        })
        .unwrap();
    pair.pump();
    assert!(pair.guest.state()["invite"].is_null());
    pair.join();
    assert_eq!(pair.guest.state()["error"], DENY);
    pair.guest.net.friend = true;
    // Start a new private room without the direct grant sent earlier.
    pair.host.request(Request::Leave).unwrap();
    pair.open_with_privacy(true);
    // A real friend still needs verified membership of this exact lobby.
    pair.host.net.queue(
        HOST,
        Event::Incoming {
            conn: 100,
            peer: GUEST,
        },
    );
    pair.host.tick().unwrap();
    assert!(pair.host.room.as_ref().unwrap().channels.is_empty());
    pair.join();
    pair.host.net.network.borrow_mut().members.remove(&GUEST);
    assert!(pair
        .host
        .request(Request::Approve {
            peer: GUEST.to_string(),
            remember: true
        })
        .is_err());
    pair.host.net.network.borrow_mut().members.insert(GUEST);
    pair.approve(false);
    pair.host.net.friend = false;
    pair.host.room.as_mut().unwrap().last_check = Instant::now() - Duration::from_secs(1);
    pair.pump();
    assert_eq!(pair.host.state()["guests"], json!([]));
    assert_eq!(pair.guest.state()["error"], DENY);
    assert!(pair.guest.state()["port"].is_null());
}

#[test]
fn stale_lobby_game_or_hash_cannot_reach_ready() {
    let mut pair = Pair::new("fabric");
    let game = pair.game.clone();
    pair.game.loader_version = "0.15.0".into();
    pair.join();
    assert_eq!(pair.guest.state()["error"], "VERSION_MISMATCH");
    assert_eq!(pair.host.net.network.borrow().next, 0);
    pair.game = game;
    pair.host
        .net
        .network
        .borrow_mut()
        .info
        .as_mut()
        .unwrap()
        .hash = "a".repeat(128);
    pair.join();
    assert_eq!(pair.guest.state()["error"], BAD);
    assert!(pair.guest.state()["port"].is_null());
    assert!(pair.guest.request(Request::Manifest).is_err());
    assert_eq!(pair.host.state()["phase"], "hosting");
}

#[test]
fn explicit_refusal_does_not_retry_and_repeated_disconnects_stop() {
    let mut pair = Pair::private("vanilla");
    pair.join();
    pair.remove(DENY);
    pair.join();
    assert_eq!(pair.guest.state()["error"], "KICKED");
    pair.host
        .request(Request::Invite {
            lobby: Some(LOBBY.to_string()),
            peer: Some(GUEST.to_string()),
        })
        .unwrap();
    pair.join();
    for _ in 0..4 {
        pair.drop_link();
        pair.retry_now();
        assert_eq!(pair.guest.state()["phase"], "ready");
    }
    pair.drop_link();
    assert_eq!(pair.guest.state()["phase"], "idle");
    assert_eq!(pair.guest.state()["error"], "DISCONNECTED");
}

mod invitations;
mod referrals;
mod parked;
mod sharing;
mod simultaneous;

#[test]
fn accepted_private_invite_is_single_use_and_keeps_mod_checks() {
    let mut pair = Pair::new("forge");
    pair.host.request(Request::Leave).unwrap();
    pair.open_with_privacy(true);
    pair.host
        .request(Request::Invite {
            lobby: Some(LOBBY.to_string()),
            peer: Some(GUEST.to_string()),
        })
        .unwrap();
    pair.pump();
    let game = pair.game.clone();
    let request = || Request::Join {
        friend: None,
        inviter: None,
        game: game.clone(),
        lobby: LOBBY.to_string(),
        skins: None,
        accepted: true,
    };
    assert!(pair.guest.request(Request::Activity).unwrap()["accepted"].is_null());
    assert!(pair.guest.request(request()).is_err());
    pair.guest
        .event(Event::Invite {
            from: HOST,
            lobby: LOBBY,
            accepted: true,
        })
        .unwrap();
    assert_eq!(
        pair.guest.request(Request::Activity).unwrap()["accepted"],
        LOBBY.to_string()
    );
    pair.guest.request(request()).unwrap();
    pair.pump();
    assert_eq!(pair.guest.state()["phase"], "compare");
    assert!(pair.guest.state()["port"].is_null());
    assert!(pair.guest.request(Request::Activity).unwrap()["accepted"].is_null());
    assert!(pair.ready() >= 1024);
    pair.guest.request(Request::Leave).unwrap();
    assert!(pair.guest.request(request()).is_err());
}
#[test]
fn membership_without_private_invite_still_requires_host_approval() {
    let mut pair = Pair::new("vanilla");
    pair.host.request(Request::Leave).unwrap();
    pair.open_with_privacy(true);
    pair.join();
    assert_eq!(pair.guest.state()["phase"], "waiting");
    pair.approve(false);
    assert_eq!(pair.guest.state()["phase"], "ready");
}
