// Four real service state machines, two account identities and two Steam
// callback queues. Both transports can reuse the same numeric channel. Each
// local TCP stream and UDP advertisement runs on a real loopback socket.
use super::*;
use std::net::UdpSocket;

pub(super) fn join(pair: &mut Pair, lobby: u64, receiver: &UdpSocket) -> (u16, TcpStream, TcpStream) {
    pair.host.request(Request::Leave).unwrap();
    pair.open_with_privacy(true);
    pair.host
        .request(Request::Invite {
            lobby: Some(lobby.to_string()),
            peer: Some(GUEST.to_string()),
        })
        .unwrap();
    pair.pump();
    assert_eq!(pair.guest.state()["invite"]["lobby"], lobby.to_string());
    pair.guest
        .request(Request::Join {
            inviter: Some(HOST.to_string()),
            friend: None,
            accepted: false,
            skins: None,
            game: pair.game.clone(),
            lobby: lobby.to_string(),
        })
        .unwrap();
    pair.guest.room.as_mut().unwrap().discovery.target =
        Some(receiver.local_addr().unwrap().port());
    pair.pump();
    let port = if pair.game.loader == "vanilla" {
        assert_eq!(pair.guest.state()["phase"], "ready");
        pair.guest.state()["port"].as_u64().unwrap() as u16
    } else {
        assert_eq!(pair.guest.state()["phase"], "compare");
        pair.ready()
    };
    let client = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).unwrap();
    client.set_nonblocking(true).unwrap();
    let (game, addr) = pair.until(TcpListener::accept);
    assert!(addr.ip().is_loopback());
    game.set_nonblocking(true).unwrap();
    (port, client, game)
}

fn announcement(socket: &UdpSocket) -> String {
    let mut buf = [0; 512];
    let (n, from) = socket.recv_from(&mut buf).unwrap();
    assert!(from.ip().is_loopback());
    String::from_utf8(buf[..n].to_vec()).unwrap()
}

#[test]
fn two_rooms_same_peers_keep_their_streams_and_discovery_when_one_host_leaves() {
    for (first, second) in [
        ("fabric", "fabric"),
        ("forge", "neoforge"),
        ("vanilla", "vanilla"),
    ] {
        let mut a = Pair::at(first, LOBBY);
        let mut b = Pair::at(second, LOBBY + 1);
        let receiver = UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        receiver
            .set_read_timeout(Some(Duration::from_secs(1)))
            .unwrap();
        let (pa, ca, wa) = join(&mut a, LOBBY, &receiver);
        let ad = |port: u16| format!("[MOTD]BlockHarbor · Steam[/MOTD][AD]{port}[/AD]");
        assert_eq!(announcement(&receiver), ad(pa));
        let (pb, cb, wb) = join(&mut b, LOBBY + 1, &receiver);
        assert_ne!(pa, pb);
        assert_eq!(announcement(&receiver), ad(pb));
        let token = b.guest.state()["token"].clone();
        assert_ne!(a.guest.state()["token"], token);
        assert_eq!(
            a.guest.net.network.borrow().next,
            b.guest.net.network.borrow().next
        );
        for step in 0..3 {
            parked::exchange(&mut a, &ca, &wa, step);
            parked::exchange(&mut b, &cb, &wb, step + 31);
        }
        // A duplicate account-wide click for B must not be retained by A.
        a.guest
            .event(Event::Invite {
                lobby: LOBBY + 1,
                from: HOST,
                accepted: true,
            })
            .unwrap();
        assert!(a.guest.state()["invite"].is_null());
        a.host.request(Request::Leave).unwrap();
        a.pump();
        assert!(a.guest.request(Request::Activity).unwrap()["accepted"].is_null());
        assert!(TcpStream::connect((Ipv4Addr::LOCALHOST, pa)).is_err());
        parked::exchange(&mut b, &cb, &wb, 99);
        assert_eq!(b.guest.state()["token"], token);
        assert_eq!(b.guest.state()["port"], pb);
        assert_eq!(b.host.state()["guests"][0]["streams"], 1);
        println!("PASS {first}/{second}: two private invites, distinct guest ports, loopback UDP and live TCP after closing A");
    }
}

#[test]
fn transient_first_dial_keeps_the_accepted_invitation() {
    for loader in ["vanilla", "fabric", "forge", "neoforge"] {
        let mut pair = Pair::private(loader);
        pair.host.request(Request::Invite {
            lobby: Some(LOBBY.to_string()),
            peer: Some(GUEST.to_string()),
        }).unwrap();
        pair.pump();
        pair.guest.net.network.borrow_mut().fail_next_connect = true;
        pair.guest.request(Request::Join {
            friend: None,
            inviter: Some(HOST.to_string()),
            game: pair.game.clone(),
            lobby: LOBBY.to_string(),
            skins: None,
            accepted: false,
        }).unwrap();
        pair.pump();
        let pending = pair.guest.request(Request::Activity).unwrap();
        assert_eq!(pending["phase"], "reconnecting");
        assert_eq!(pending["connection"], 0);
        assert!(pending["guestPort"].is_null() && pending["acceptedJoin"].is_null());
        pair.retry_now();
        if loader != "vanilla" {
            assert_eq!(pair.guest.state()["phase"], "compare");
            assert!(pair.guest.state()["port"].is_null());
            pair.ready();
        }
        let ready = pair.guest.request(Request::Activity).unwrap();
        assert_eq!(ready["phase"], "ready");
        assert_eq!(ready["connection"], 1);
        assert_eq!(ready["token"], pending["token"]);
        assert!(ready["guestPort"].is_number() && ready["acceptedJoin"].is_number());
    }
}

#[test]
fn delayed_host_close_allows_retry_without_replacing_live_channels() {
    for loader in ["vanilla", "fabric", "forge", "neoforge"] {
        let mut a = Pair::private(loader);
        let mut b = Pair::at(loader, LOBBY + 1);
        let receiver = UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let (_, cb, wb) = join(&mut b, LOBBY + 1, &receiver);
        let port = invitations::accept(&mut a, false);
        let token = a.guest.state()["token"].clone();
        let old = a.guest.net.network.borrow().next;
        // Guest detects the transport loss before Steam notifies the host.
        a.host.net.close(old, "DISCONNECTED");
        a.pump();
        a.retry_now();
        assert_eq!(a.guest.state()["phase"], "reconnecting");
        assert!(a.guest.state()["port"].is_null());
        let held = &a.host.room.as_ref().unwrap().channels;
        assert!(held.len() == 1 && held.contains_key(&old));
        parked::exchange(&mut b, &cb, &wb, 10);
        // Only the real close callback frees the host slot.
        a.guest.net.close(old, "DISCONNECTED");
        a.pump();
        a.retry_now();
        if loader != "vanilla" {
            assert_eq!(a.guest.state()["phase"], "compare");
            assert!(a.guest.state()["port"].is_null());
            a.ready();
        }
        assert_eq!(a.guest.state()["token"], token);
        assert_eq!(a.guest.state()["port"], port);
        let ca = invitations::client(port);
        let (wa, _) = a.until(TcpListener::accept);
        wa.set_nonblocking(true).unwrap();
        parked::exchange(&mut a, &ca, &wa, 11);
        parked::exchange(&mut b, &cb, &wb, 12);
    }
}
