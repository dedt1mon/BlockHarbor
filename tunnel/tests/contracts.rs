//! Public protocol tests. The same calls are made by the Steam adapter.
//! All TCP sockets are local, all remote identities are fictitious.
use bh_sync::Game;
use bh_tunnel::{reject, Link, Phase, MAX_FRAME};
use std::io::{Read, Write};
use std::net::{Ipv4Addr, Shutdown, TcpListener, TcpStream};
use std::sync::Arc;
use std::time::{Duration, Instant};

const LOBBY: u64 = 19;
const APP: u32 = 480;

fn game(loader: &str) -> Game {
    Game {
        minecraft: "1.20.1".into(),
        loader: loader.into(),
        loader_version: String::new(),
    }
}
fn always_local() -> TcpListener {
    TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap()
}
fn socket_pair() -> (TcpStream, TcpStream) {
    let gate = always_local();
    let client = TcpStream::connect(gate.local_addr().unwrap()).unwrap();
    let server = gate.accept().unwrap().0;
    for socket in [&client, &server] {
        socket.set_nodelay(true).unwrap();
        socket
            .set_read_timeout(Some(Duration::from_secs(8)))
            .unwrap();
        socket
            .set_write_timeout(Some(Duration::from_secs(8)))
            .unwrap();
    }
    (server, client)
}

trait TestTransport {
    fn relay(&mut self, src: &mut Link, dst: &mut Link);
}

struct MemTransport;
impl TestTransport for MemTransport {
    fn relay(&mut self, src: &mut Link, dst: &mut Link) {
        while let Some(frame) = src.outgoing() {
            assert!(frame.len() <= MAX_FRAME);
            dst.receive(frame).unwrap();
            src.sent();
        }
    }
}

// Send messages over a second real TCP pair, preserving message boundaries.
// This is test-only and cannot be selected by the shipping launcher.
struct TcpTransport(TcpStream, TcpStream);
impl TestTransport for TcpTransport {
    fn relay(&mut self, src: &mut Link, dst: &mut Link) {
        while let Some(frame) = src.outgoing() {
            let len = frame.len() as u32;
            self.0.write_all(&len.to_be_bytes()).unwrap();
            self.0.write_all(frame).unwrap();
            let mut size = [0; 4];
            self.1.read_exact(&mut size).unwrap();
            let length = u32::from_be_bytes(size) as usize;
            assert!(length <= MAX_FRAME);
            let mut read = vec![0; length];
            self.1.read_exact(&mut read).unwrap();
            dst.receive(&read).unwrap();
            src.sent();
        }
        std::mem::swap(&mut self.0, &mut self.1);
    }
}

// Temporary backpressure on a reliable transport delays delivery until
// retry. Do not lose or re-order a message on a simulated refused send.
#[derive(Default)]
struct Faulty {
    n: usize,
    held: Option<Vec<u8>>,
}
impl TestTransport for Faulty {
    fn relay(&mut self, src: &mut Link, dst: &mut Link) {
        self.n += 1;
        if let Some(held) = self.held.take() {
            assert_eq!(src.outgoing(), Some(held.as_slice()));
        }
        if self.n.is_multiple_of(7) {
            self.held = src.outgoing().map(<[u8]>::to_vec);
        } else {
            for _ in 0..3 {
                let Some(frame) = src.outgoing() else {
                    break;
                };
                dst.receive(frame).unwrap();
                src.sent();
            }
        }
    }
}

fn handshake(
    loader: &str,
    port: u16,
    manifest: Arc<Vec<u8>>,
    cached: Option<Arc<Vec<u8>>>,
) -> (Link, Link) {
    let mut guest = Link::guest(APP, LOBBY, game(loader), cached).unwrap();
    let mut host = Link::host(APP, LOBBY, game(loader), manifest, port).unwrap();
    assert!(host.approve().is_err());
    assert!(guest.ready().is_err());
    MemTransport.relay(&mut guest, &mut host);
    assert_eq!(host.phase(), Phase::Waiting);
    host.tick().unwrap();
    assert!(host.outgoing().is_none(), "no host data before consent");
    host.approve().unwrap();
    MemTransport.relay(&mut host, &mut guest);
    (host, guest)
}

fn ready(port: u16) -> (Link, Link) {
    let (mut host, mut guest) = handshake("vanilla", port, Arc::new(vec![]), None);
    assert_eq!(guest.phase(), Phase::Matched);
    assert!(guest.manifest().unwrap().is_empty());
    assert!(guest.add_stream(socket_pair().0).is_err());
    guest.ready().unwrap();
    MemTransport.relay(&mut guest, &mut host);
    assert_eq!(host.phase(), Phase::Ready);
    (host, guest)
}

#[test]
fn sync_four_mib_with_stale_cache_then_reuse_the_verified_offer() {
    let file = |name: &str| {
        serde_json::json!({
            "path": format!("mods/{name}.jar"), "modId": name, "version": "1.0", "size": 1,
            "hashes": { "sha512": name.repeat(128) }
        })
    };
    let mut bytes = serde_json::to_vec(&serde_json::json!({
        "format": bh_sync::FORMAT, "formatVersion": 1, "game": game("forge"),
        "files": [file("a"),file("b")]
    }))
    .unwrap();
    bytes.resize(bh_sync::MAX_BYTES, b' ');
    let list = Arc::new(bytes);
    let stale = Arc::new(vec![b'x'; list.len()]);
    let (mut host, mut guest) = handshake("forge", 25565, list.clone(), Some(stale));
    assert_eq!(guest.phase(), Phase::Syncing);
    assert!(guest.ready().is_err());
    let mut inbound = Faulty::default();
    let mut outbound = Faulty::default();
    for _ in 0..150 {
        guest.tick().unwrap();
        inbound.relay(&mut guest, &mut host);
        host.tick().unwrap();
        outbound.relay(&mut host, &mut guest);
        if guest.phase() == Phase::Matched {
            break;
        }
    }
    let downloaded = guest.manifest().unwrap();
    assert_eq!(*list, *downloaded);
    assert_eq!(bh_sync::parse(&downloaded).unwrap().files.len(), 2);
    assert_eq!(host.manifest_hash(), guest.manifest_hash());
    guest.ready().unwrap();
    MemTransport.relay(&mut guest, &mut host);
    assert_eq!(host.phase(), Phase::Ready);
    let (host, guest) = handshake("forge", 25565, list, Some(downloaded.clone()));
    assert_eq!(guest.phase(), Phase::Matched);
    assert!(guest.outgoing().is_none() && host.outgoing().is_none());
    assert!(Arc::ptr_eq(&downloaded, &guest.manifest().unwrap()));
}

#[test]
fn changed_payload_wrong_offset_and_premature_ready_are_rejected() {
    let list = Arc::new(vec![b'a'; MAX_FRAME + 4]);
    for position in [6, 7] {
        let (mut host, mut guest) = handshake("fabric", 25565, list.clone(), None);
        MemTransport.relay(&mut guest, &mut host);
        assert!(guest.ready().is_err());
        host.tick().unwrap();
        let mut frame = host.outgoing().unwrap().to_vec();
        host.sent();
        frame[position] ^= 1;
        let result = guest
            .receive(&frame)
            .and_then(|_| guest.receive(host.outgoing().unwrap()));
        assert_eq!(result.unwrap_err(), "BAD_MANIFEST");
        assert!(guest.manifest().is_none());
        assert!(guest.tick().is_err());
    }
}

#[test]
fn unknown_protocol_wrong_scope_and_invalid_open_do_not_leak_a_host_response() {
    for (app, lobby, loader, want) in [
        (7, LOBBY, "forge", "PROTO_MISMATCH"),
        (APP, 9, "forge", "NOT_ALLOWED"),
        (APP, LOBBY, "fabric", "VERSION_MISMATCH"),
    ] {
        let guest = Link::guest(app, lobby, game(loader), None).unwrap();
        let mut host = Link::host(APP, LOBBY, game("forge"), Arc::new(vec![1]), 25565).unwrap();
        assert_eq!(host.receive(guest.outgoing().unwrap()).unwrap_err(), want);
        assert!(host.outgoing().is_none());
    }
    let listener = always_local();
    listener.set_nonblocking(true).unwrap();
    let port = listener.local_addr().unwrap().port();
    for packet in [
        vec![b'C', 2, 0],
        vec![b'G', 1, 0, 0, 0, 1],
        vec![0; MAX_FRAME + 1],
        vec![],
    ] {
        let mut host = Link::host(APP, LOBBY, game("vanilla"), Arc::new(vec![]), port).unwrap();
        assert!(host.receive(&packet).is_err());
        assert!(host.outgoing().is_none());
        assert_eq!(host.streams(), 0);
    }
    let (mut host, _) = ready(port);
    let invalid = [b'G', 1, 0, 0, 0, 1, 1];
    assert!(host.receive(&invalid).is_err());
    assert!(listener.accept().is_err());
}

#[test]
fn ping_then_login_are_separate_concurrent_streams_with_half_close() {
    let listener = always_local();
    let (mut host, mut guest) = ready(listener.local_addr().unwrap().port());
    let (one, two) = socket_pair();
    let mut tcp = TcpTransport(one, two);
    let requests: [&[u8]; 2] = [
        b"\x10\x00\xfd\x05\x09localhost\x63\xdd\x01\x01\x00",
        b"\x10\x00\xfd\x05\x09localhost\x63\xdd\x02\x05\x00\x03Bob",
    ];
    let mut clients = vec![];
    for request in requests {
        let (edge, mut client) = socket_pair();
        guest.add_stream(edge).unwrap();
        client.write_all(request).unwrap();
        client.shutdown(Shutdown::Write).unwrap();
        clients.push(client);
    }
    let server = std::thread::spawn(move || {
        let mut received = vec![];
        for _ in 0..2 {
            let mut connection = listener.accept().unwrap().0;
            connection
                .set_read_timeout(Some(Duration::from_secs(5)))
                .unwrap();
            let mut received_bytes = vec![];
            connection.read_to_end(&mut received_bytes).unwrap();
            connection.write_all(&received_bytes).unwrap();
            connection.shutdown(Shutdown::Write).unwrap();
            received.push(received_bytes);
        }
        received
    });
    let deadline = Instant::now() + Duration::from_secs(8);
    while guest.streams() + host.streams() > 0
        || host.outgoing().is_some()
        || guest.outgoing().is_some()
    {
        guest.tick().unwrap();
        tcp.relay(&mut guest, &mut host);
        host.tick().unwrap();
        tcp.relay(&mut host, &mut guest);
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(1));
    }
    let received = server.join().unwrap();
    for (client, request) in clients.iter_mut().zip(requests) {
        let mut body = vec![];
        client.read_to_end(&mut body).unwrap();
        assert_eq!(body, request);
        assert!(received.iter().any(|b| b == request));
    }
}

#[test]
fn drop_kick_ban_and_rate_limit_close_only_the_expected_connections() {
    let listener = always_local();
    let (mut host, mut guest) = ready(listener.local_addr().unwrap().port());
    let mut clients = vec![];
    for _ in 0..5 {
        let (edge, client) = socket_pair();
        clients.push(client);
        guest.add_stream(edge).unwrap();
    }
    assert_eq!(guest.add_stream(socket_pair().0).unwrap_err(), "FULL");
    assert_eq!(guest.streams(), 5);
    assert!(host.add_stream(socket_pair().0).is_err());
    assert_eq!(guest.receive(&reject("KICKED")).unwrap_err(), "KICKED");
    assert_eq!(guest.streams(), 0);
    for mut c in clients {
        assert_eq!(c.read(&mut [0]).unwrap(), 0);
    }
    let mut guest = Link::guest(APP, LOBBY, game("vanilla"), None).unwrap();
    assert_eq!(guest.receive(&reject("BANNED")).unwrap_err(), "BANNED");
    assert_eq!(guest.receive(&reject("FULL")).unwrap_err(), "BANNED");
    assert_eq!(reject("unknown private text"), reject("NOT_ALLOWED"));
}

#[test]
fn eight_peers_with_backpressure_and_large_bidirectional_transfers() {
    // All eight sessions share one pump thread, as in the actual launcher.
    // The TCP endpoints block independently. Each direction carries more
    // than four full stream credit windows and a final partial block.
    let mut peers = Vec::new();
    let mut workers = Vec::new();
    for peer in 0_u8..8 {
        let listener = always_local();
        let (host, mut guest) = ready(listener.local_addr().unwrap().port());
        let (edge, mut client) = socket_pair();
        guest.add_stream(edge).unwrap();
        peers.push((host, guest, Faulty::default(), Faulty::default()));

        let len = 1024 * 1024 + usize::from(peer) * 97 + 1;
        let payload = move || {
            (0..len)
                .map(|n| (n as u8).wrapping_mul(31) ^ peer ^ ((n >> 9) as u8))
                .collect::<Vec<_>>()
        };
        workers.push(std::thread::spawn(move || {
            let bytes = payload();
            client.write_all(&bytes).unwrap();
            client.shutdown(Shutdown::Write).unwrap();
            let mut answer = Vec::new();
            client.read_to_end(&mut answer).unwrap();
            assert!(answer == bytes, "reply corrupted for peer {peer}");
        }));
        workers.push(std::thread::spawn(move || {
            let mut service = listener.accept().unwrap().0;
            service
                .set_read_timeout(Some(Duration::from_secs(8)))
                .unwrap();
            service
                .set_write_timeout(Some(Duration::from_secs(8)))
                .unwrap();
            let mut bytes = Vec::new();
            service.read_to_end(&mut bytes).unwrap();
            assert!(bytes == payload(), "request corrupted for peer {peer}");
            service.write_all(&bytes).unwrap();
            service.shutdown(Shutdown::Write).unwrap();
        }));
    }
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        let mut active = false;
        for (host, guest, to_host, to_guest) in &mut peers {
            guest.tick().unwrap();
            to_host.relay(guest, host);
            host.tick().unwrap();
            to_guest.relay(host, guest);
            active |= host.streams() + guest.streams() > 0
                || guest.outgoing().is_some()
                || host.outgoing().is_some();
        }
        if !active {
            break;
        }
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(1));
    }
    for worker in workers {
        worker.join().unwrap();
    }
}
