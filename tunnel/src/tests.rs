use super::*;
use std::net::{Ipv4Addr, TcpListener};

fn game() -> Game {
    Game {
        minecraft: "1.20.1".into(),
        loader: "vanilla".into(),
        loader_version: String::new(),
    }
}
fn host() -> Link {
    Link::host(480, 7, game(), Arc::default(), 25565).unwrap()
}
fn pair() -> (Link, Link) {
    let mut guest = Link::guest(480, 7, game(), None).unwrap();
    let mut host = host();
    transfer(&mut guest, &mut host);
    host.approve().unwrap();
    transfer(&mut host, &mut guest);
    guest.ready().unwrap();
    transfer(&mut guest, &mut host);
    (guest, host)
}
fn transfer(from: &mut Link, to: &mut Link) {
    while let Some(frame) = from.outgoing() {
        to.receive(frame).unwrap();
        from.sent();
    }
}
#[test]
fn keepalive_timeout_and_reject_do_not_require_sleeping() {
    let (mut guest, mut host) = pair();
    host.last_probe -= KEEPALIVE;
    host.tick().unwrap();
    transfer(&mut host, &mut guest);
    assert!(host.ping_ms().is_none());
    transfer(&mut guest, &mut host);
    assert!(host.ping_ms().is_some());
    host.last_rx -= TIMEOUT;
    assert_eq!(host.tick().unwrap_err(), "TIMEOUT");
    assert!(host.outgoing().is_none());
    assert_eq!(
        guest.receive(&Link::reject("HOST_CLOSED")).unwrap_err(),
        "HOST_CLOSED"
    );
}

#[test]
fn random_frames_truncation_and_mutated_hellos_cannot_skip_admission() {
    let guest = Link::guest(480, 7, game(), None).unwrap();
    let hello = guest.outgoing().unwrap();
    let mut seed = 0x75A3D887u32;
    let mut next = || {
        seed ^= seed.wrapping_shl(13);
        seed ^= seed >> 17;
        seed ^= seed.wrapping_shl(5);
        seed as usize
    };
    for n in 0..4096 {
        let mut host = host();
        let data = match n % 4 {
            0 => hello[..next() % hello.len()].to_vec(),
            1 => {
                let mut altered = hello.to_vec();
                altered[next() % hello.len()] = next() as u8;
                altered
            }
            2 => {
                let mut altered = b"C\x01\0".to_vec();
                altered.extend((0..next() % 128).map(|_| next() as u8));
                altered
            }
            _ => (0..next() % 256).map(|_| next() as u8).collect(),
        };
        let _ = host.receive(&data);
        assert!(host.outgoing().is_none());
        assert!(matches!(host.phase(), Phase::Connecting | Phase::Waiting));
        assert_eq!(host.streams(), 0);
    }
}

#[test]
fn a_nonce_for_another_invitation_is_never_accepted() {
    let mut guest = Link::guest(480, 7, game(), None).unwrap();
    let mut other = Link::guest(480, 7, game(), None).unwrap();
    let mut host = host();
    transfer(&mut guest, &mut host);
    host.approve().unwrap();
    assert_eq!(other.receive(host.outgoing().unwrap()).unwrap_err(), PROTO);
    assert!(other.manifest().is_none());
    assert!(other.ready().is_err());
}

#[test]
fn malformed_stream_and_control_flood_are_bounded() {
    let (mut guest, mut host) = pair();
    for seq in 0..600 {
        guest.out.control(Control::Ping { seq }).unwrap();
        let result = host.receive(guest.outgoing().unwrap());
        guest.sent();
        if let Err(reason) = result {
            assert_eq!(reason, PROTO);
            assert!(host.outgoing().is_none());
            return;
        }
    }
    panic!("control queue must shed a stalled peer");
}

#[test]
fn corrupt_gaming_credit_drops_the_peer_and_releases_the_socket() {
    let (mut guest, _) = pair();
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let _local = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
    guest.add_stream(listener.accept().unwrap().0).unwrap();
    guest.sent();
    guest.receive(&[b'G', 2, 0, 0, 0, 1]).unwrap();
    assert_eq!(
        guest
            .receive(&[b'G', 4, 0, 0, 0, 1, 255, 255, 255, 255])
            .unwrap_err(),
        PROTO
    );
    assert_eq!(guest.streams(), 0);
}

#[test]
fn eight_live_streams_are_the_ceiling_across_rate_windows() {
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let mut pool = Pool::new(None);
    let mut out = Outbox::default();
    let epoch = Instant::now();
    for i in 0..9 {
        let _local = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        let now = epoch + Duration::from_secs(i / 5);
        let result = pool.add(listener.accept().unwrap().0, &mut out, now);
        if i < 8 {
            assert!(result.is_ok());
        } else {
            assert_eq!(result.unwrap_err(), "FULL");
        }
    }
    assert_eq!(pool.len(), 8);
}

#[test]
fn an_unread_socket_cannot_accumulate_more_than_its_credit() {
    let (mut guest, _) = pair();
    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let _local = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
    guest.add_stream(listener.accept().unwrap().0).unwrap();
    guest.sent();
    guest.receive(&[b'G', 2, 0, 0, 0, 1]).unwrap();
    let mut frame = vec![b'G', 3, 0, 0, 0, 1];
    frame.resize(frame.len() + 32768, 5);
    for _ in 0..8 {
        guest.receive(&frame).unwrap();
    }
    assert_eq!(guest.receive(&frame).unwrap_err(), PROTO);
    assert_eq!(guest.streams(), 0);
}

#[test]
fn eight_idle_links_exchange_thirty_minutes_of_simulated_keepalives() {
    let mut links = (0..8).map(|_| pair()).collect::<Vec<_>>();
    for _ in 0..(30 * 60 / KEEPALIVE.as_secs()) {
        for (guest, host) in &mut links {
            // Advance the virtual idle clocks, without a wall-clock sleep.
            for link in [&mut *host, &mut *guest] {
                link.last_rx -= KEEPALIVE;
                link.last_probe -= KEEPALIVE;
                link.tick().unwrap();
            }
            transfer(host, guest);
            transfer(guest, host);
            transfer(host, guest);
            for link in [host, guest] {
                assert!(link.ping_ms().is_some());
                assert_eq!(link.phase(), Phase::Ready);
                assert!(link.outgoing().is_none());
                assert_eq!(link.streams(), 0);
            }
        }
    }
}

#[test]
fn delayed_pongs_are_processed_once_in_order() {
    let (mut guest, mut host) = pair();
    for _ in 0..2 {
        guest.last_probe -= KEEPALIVE;
        guest.tick().unwrap();
        transfer(&mut guest, &mut host);
    }
    guest.receive(host.outgoing().unwrap()).unwrap();
    host.sent();
    assert!(guest.ping_ms().is_none());
    guest.receive(host.outgoing().unwrap()).unwrap();
    assert!(guest.ping_ms().is_some());
    assert_eq!(guest.receive(host.outgoing().unwrap()).unwrap_err(), PROTO);
}

#[test]
fn opened_by_guest_only_and_dial_rate_is_limited_on_the_host() {
    let (mut guest, _) = pair();
    let open = [b'G', 1, 0, 0, 0, 1];
    assert_eq!(guest.receive(&open).unwrap_err(), PROTO);

    let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let mut pool = Pool::new(Some(listener.local_addr().unwrap().port()));
    let mut out = Outbox::default();
    let now = Instant::now();
    for id in 1..=6 {
        pool.receive(1, id, &[], &mut out, now).unwrap();
    }
    assert_eq!(pool.len(), 5);
    assert_eq!(out.first().unwrap(), [b'G', 6, 0, 0, 0, 6]);
    assert!(pool.receive(1, 6, &[], &mut out, now).is_err());
    pool.clear();
    assert_eq!(pool.len(), 0);
}

#[test]
fn only_fresh_host_links_can_pin_a_nonzero_local_process() {
    let mut h = host();
    let mut g = Link::guest(480, 7, game(), None).unwrap();
    assert!(h.pin_server(0).is_err());
    assert!(g.pin_server(5).is_err());
    h.pin_server(55).unwrap();
    transfer(&mut g, &mut h);
    assert_eq!(h.pool.pid, Some(55));
    assert!(h.pin_server(44).is_err());
    assert_eq!(h.pool.pid, Some(55));
}
