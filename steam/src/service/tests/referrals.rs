//! Steam identities, callbacks, invitation delivery and lobby membership are
//! simulated. Channel, manifest and loopback TCP code are the actual service.
use super::*;

fn group(private: bool, loader: &str) -> (Pair, Service<Fake>) {
    add_third(if private { Pair::private(loader) } else { Pair::new(loader) })
}
fn add_third(mut p: Pair) -> (Pair, Service<Fake>) {
    let network = p.host.net.network.clone();
    network.borrow_mut().epoch = 101;
    network.borrow_mut().extra.push(THIRD);
    network.borrow_mut().info.as_mut().unwrap().limit = 3;
    p.host.room.as_mut().unwrap().limit = 3;
    let c = Service::new(Fake { id: THIRD, other: GUEST, friend: true, blocked: false, network });
    assert!(!c.net.is_friend(HOST) && !p.host.net.is_friend(THIRD));
    p.host.request(invite(GUEST)).unwrap();
    p.pump();
    join(&mut p.guest, &p.game, HOST);
    p.pump();
    (p, c)
}
fn invite(peer: Peer) -> Request {
    Request::Invite{lobby:Some(LOBBY.to_string()),peer:Some(peer.to_string())}
}
fn policy(open: bool) -> Request {
    Request::SetInvitations { lobby: LOBBY.to_string(), open }
}
fn join(c: &mut Service<Fake>, game: &Game, sender: Peer) {
    c.request(Request::Join { game:game.clone(), accepted:false,
        inviter:Some(sender.to_string()),friend:None,lobby:LOBBY.to_string(),skins:None }).unwrap();
}
fn flow(p: &mut Pair, c: &mut Service<Fake>) {
    for _ in 0..15 {
        p.host.tick().unwrap();
        p.guest.tick().unwrap();
        c.tick().unwrap();
    }
}
fn expire_ungranted(p: &mut Pair, c: &mut Service<Fake>) {
    assert!(c.state()["port"].is_null());
    assert!(!p.host.room.as_ref().unwrap().channels.values().any(|ch| ch.peer == THIRD));
    p.host.room.as_mut().unwrap().resolve_offers(&mut p.host.net, Instant::now()+Duration::from_secs(3));
    flow(p, c);
    assert_eq!(c.state()["error"],DENY);
}
fn until<T>(p: &mut Pair, c: &mut Service<Fake>, mut op: impl FnMut(&TcpListener) -> std::io::Result<T>) -> T {
    let start = Instant::now();
    loop {
        flow(p, c);
        match op(&p.server) {
            Ok(value) => return value,
            Err(e) if e.kind() == ErrorKind::WouldBlock && start.elapsed() < Duration::from_secs(5) => {
                std::thread::sleep(Duration::from_millis(1));
            }
            Err(e) => panic!("loopback: {e}"),
        }
    }
}

fn send(p: &mut Pair, c: &mut Service<Fake>) {
    p.guest.request(invite(THIRD)).unwrap();
    flow(p,c);
    assert_eq!(c.state()["invite"]["peer"], GUEST.to_string());
}

#[test]
fn three_accounts_keep_the_original_owner_and_tunnel_then_kick_is_scoped() {
    let (mut p,mut c)=group(false,"vanilla");
    assert_eq!(p.guest.state()["canInvite"],true);
    p.guest.net.blocked=true;
    send(&mut p,&mut c);
    assert!(p.guest.request(invite(THIRD)).is_err());
    join(&mut c,&p.game,GUEST);
    flow(&mut p,&mut c);
    assert_eq!(c.state()["phase"],"ready");
    assert_eq!(c.room.as_ref().unwrap().owner,HOST);
    assert_eq!(c.state()["role"],"guest");
    assert_eq!(p.host.state()["guests"].as_array().unwrap().len(),2);
    assert!(c.request(policy(false)).is_err());
    assert!(c.request(Request::Remove{peer:GUEST.to_string(),reason:"KICKED".into()}).is_err());
    let port=c.state()["port"].as_u64().unwrap() as u16;
    let client=TcpStream::connect((Ipv4Addr::LOCALHOST,port)).unwrap();
    // Loopback connects on a worker thread. Keep pumping all three peers
    // while waiting for accept and each direction of traffic.
    let (server, _) = until(&mut p, &mut c, TcpListener::accept);
    server.set_nonblocking(true).unwrap();
    client.set_nonblocking(true).unwrap();
    for (mut out, mut input, byte) in [(&client, &server, 1_u8), (&server, &client, 2)] {
        assert_eq!(until(&mut p, &mut c, |_| out.write(&[byte])), 1);
        let mut buf = [0];
        assert_eq!(until(&mut p, &mut c, |_| input.read(&mut buf)), 1);
        assert_eq!(buf, [byte]);
    }
    p.host.request(policy(false)).unwrap();
    flow(&mut p,&mut c);
    assert_eq!(c.state()["phase"],"ready");
    p.host.request(Request::Remove{peer:THIRD.to_string(),reason:"KICKED".into()}).unwrap();
    flow(&mut p,&mut c);
    assert_eq!(c.state()["error"],"KICKED");
    assert_eq!(p.guest.state()["phase"],"ready");
    p.host.request(policy(true)).unwrap();
    p.guest.room.as_mut().unwrap().invitations.clear();
    send(&mut p,&mut c);
    join(&mut c,&p.game,GUEST);
    flow(&mut p,&mut c);
    assert_eq!(c.state()["error"],"KICKED");
    assert!(p.host.room.as_ref().unwrap().banned.is_empty());
    p.host.request(Request::Leave).unwrap();
    p.open();
    assert!(p.host.room.as_ref().unwrap().revoked.is_empty());
}

#[test]
fn only_ready_friends_can_refer_and_private_host_still_approves() {
    let (mut p,mut c)=group(true,"fabric");
    assert_eq!(p.guest.state()["phase"],"compare");
    assert!(p.guest.request(invite(THIRD)).is_err());
    p.ready();
    assert!(p.guest.request(invite(THIRD+1)).is_err());
    assert!(p.guest.request(Request::Invite{lobby:None,peer:Some(THIRD.to_string())}).is_err());
    assert!(p.guest.request(Request::Invite{lobby:Some(LOBBY.to_string()),peer:None}).is_err());
    assert!(p.guest.request(Request::Invite{lobby:Some((LOBBY+1).to_string()),peer:Some(THIRD.to_string())}).is_err());
    p.host.request(Request::Invite{lobby:Some(LOBBY.to_string()),peer:None}).unwrap();
    send(&mut p,&mut c);
    join(&mut c,&p.game,GUEST);
    flow(&mut p,&mut c);
    assert_eq!(c.state()["phase"],"waiting");
    p.host.request(Request::Approve{peer:THIRD.to_string(),remember:false}).unwrap();
    flow(&mut p,&mut c);
    assert_eq!(c.state()["phase"],"compare");
    assert!(c.state()["port"].is_null());
    let m=c.request(Request::Manifest).unwrap();
    assert_eq!(m["manifest"],p.manifest);
    c.request(Request::Ready {hash:m["hash"].as_str().unwrap().into(),token:m["token"].as_str().unwrap().into(),
        connection:m["connection"].as_u64().unwrap()}).unwrap();
    flow(&mut p,&mut c);
    assert_eq!(c.state()["phase"],"ready");
}

#[test]
fn closure_revokes_pending_and_rejects_replayed_referral_across_reopening() {
    let (mut p,mut c)=group(false,"vanilla");
    send(&mut p,&mut c);
    let frame=p.host.net.network.borrow().sent.iter().find(|f| f.starts_with(b"BHRI")).unwrap().clone();
    assert!(p.guest.request(policy(false)).is_err());
    p.host.request(policy(false)).unwrap();
    assert_eq!(p.guest.state()["canInvite"],false);
    assert!(p.host.request(invite(GUEST+2)).is_err());
    assert!(p.guest.request(invite(THIRD)).is_err());
    assert!(p.host.request(Request::InviteGroup{lobby:LOBBY.to_string(),owner:HOST.to_string(),peers:vec![(GUEST+2).to_string()]}).is_err());
    p.host.request(policy(true)).unwrap();
    let id=*p.guest.room.as_ref().unwrap().channels.keys().next().unwrap();
    p.guest.net.send(id,&frame).unwrap();
    flow(&mut p,&mut c);
    join(&mut c,&p.game,GUEST);
    flow(&mut p,&mut c);
    expire_ungranted(&mut p, &mut c);
    assert_eq!(p.guest.state()["phase"],"ready");
}

#[test]
fn forged_notification_code_absent_sponsor_and_incompatible_game_do_not_grant_entry() {
    let (mut p,mut c)=group(false,"vanilla");
    c.net.queue(THIRD,Event::Invite{lobby:LOBBY,from:GUEST,accepted:false});
    c.tick().unwrap();
    join(&mut c,&p.game,GUEST);
    flow(&mut p,&mut c);
    expire_ungranted(&mut p, &mut c);
    send(&mut p,&mut c);
    let mut game=p.game.clone();
    game.minecraft="1.11.1".into();
    join(&mut c,&game,GUEST);
    flow(&mut p,&mut c);
    assert_eq!(c.state()["error"],"VERSION_MISMATCH");
    c.request(Request::Join{game:p.game.clone(),lobby:LOBBY.to_string(),accepted:false,
        inviter:None,friend:None,skins:None}).unwrap();
    flow(&mut p,&mut c);
    assert_eq!(c.state()["error"],DENY);
    p.guest.room.as_mut().unwrap().invitations.clear();
    send(&mut p,&mut c);
    p.guest.request(Request::Leave).unwrap();
    join(&mut c,&p.game,GUEST);
    flow(&mut p,&mut c);
    assert_eq!(c.state()["error"],DENY);
}

#[test]
fn legacy_lobbies_and_failed_steam_invites_issue_no_grant() {
    let (mut p,_c)=group(false,"vanilla");
    p.host.net.network.borrow_mut().epoch=0;
    assert!(!p.guest.state()["canInvite"].as_bool().unwrap());
    assert!(p.guest.request(invite(THIRD)).is_err());
    p.host.net.network.borrow_mut().epoch=101;
    p.host.net.network.borrow_mut().refuse.insert(THIRD);
    assert!(p.guest.request(invite(THIRD)).is_err());
    p.pump();
    assert!(!p.host.net.network.borrow().sent.iter().any(|f| f.starts_with(b"BHRI")));
    assert_eq!(p.guest.state()["phase"],"ready");
}

#[test]
fn same_poll_steam_connection_before_reliable_sponsor_message() {
    let (mut pair, mut third) = group(false, "vanilla");
    pair.guest.request(invite(THIRD)).unwrap();
    third.tick().unwrap();
    join(&mut third, &pair.game, GUEST);
    third.tick().unwrap();
    {
        let mut net = pair.host.net.network.borrow_mut();
        let batch = net.mail.get_mut(&HOST).unwrap();
        batch.sort_by_key(|e| !matches!(e, Event::Incoming { .. }));
        assert!(matches!(batch.first(), Some(Event::Incoming { peer: THIRD, .. })));
        assert!(batch.iter().any(|e| matches!(e, Event::Message { data, .. } if data.starts_with(b"BHRI"))));
    }
    flow(&mut pair, &mut third);
    assert_eq!(third.state()["phase"], "ready");
    assert_eq!(third.room.as_ref().unwrap().owner, HOST);
}

// Intentionally separate the two Steam callback batches. A receives C's
// new connection first, the actual reliable grant from B a few ticks later.
fn early(p: &mut Pair, c: &mut Service<Fake>) -> Event {
    p.guest.request(invite(THIRD)).unwrap();
    c.tick().unwrap();
    assert_eq!(c.state()["invite"]["peer"], GUEST.to_string());
    c.event(Event::Invite { lobby: LOBBY, from: GUEST, accepted: true }).unwrap();
    let clicked = c.request(Request::Activity).unwrap();
    assert_eq!(clicked["accepted"], LOBBY.to_string());
    c.request(Request::Join { game: p.game.clone(), lobby: LOBBY.to_string(),
        friend: None, inviter: None, accepted: true, skins: None }).unwrap();
    c.tick().unwrap();
    let held = {
        let mut network = p.host.net.network.borrow_mut();
        let events = network.mail.get_mut(&HOST).unwrap();
        let at = events.iter().position(|event|
            matches!(event, Event::Message{data, ..} if data.starts_with(b"BHRI"))).unwrap();
        events.remove(at)
    };
    flow(p, c);
    assert_eq!(c.state()["phase"], "joining");
    assert!(c.state()["port"].is_null());
    assert_eq!(p.host.room.as_ref().unwrap().channels.len(), 1);
    assert!(p.server.accept().is_err());
    held
}

#[test]
fn closing_admissions_before_the_delayed_grant_cancels_the_unaccepted_socket() {
    let (mut pair, mut c) = group(false, "vanilla");
    let held = early(&mut pair, &mut c);
    pair.host.request(policy(false)).unwrap();
    pair.host.request(policy(true)).unwrap();
    pair.host.net.queue(HOST, held);
    flow(&mut pair, &mut c);
    assert_eq!(c.state()["error"], DENY);
    assert_eq!(pair.guest.state()["phase"], "ready");
    assert_eq!(pair.host.room.as_ref().unwrap().channels.len(), 1);
    assert!(pair.server.accept().is_err());
}

#[test]
fn delegated_redial_reuses_an_active_seat_but_an_explicit_leave_drops_it() {
    let (mut pair, mut c) = group(false, "vanilla");
    send(&mut pair, &mut c);
    join(&mut c, &pair.game, GUEST);
    flow(&mut pair, &mut c);
    assert_eq!(c.state()["phase"], "ready");
    let conn = *c.room.as_ref().unwrap().channels.keys().next().unwrap();
    pair.host.net.close(conn, "DISCONNECTED");
    c.net.close(conn, "DISCONNECTED");
    flow(&mut pair, &mut c);
    assert_eq!(c.state()["phase"], "reconnecting");
    c.room.as_mut().unwrap().retry = Some(Instant::now());
    flow(&mut pair, &mut c);
    assert_eq!(c.state()["phase"], "ready");
    assert_eq!(c.room.as_ref().unwrap().connection, 2);
    c.request(Request::Leave).unwrap();
    flow(&mut pair, &mut c);
    c.net.queue(THIRD, Event::Invite {lobby: LOBBY, from: GUEST, accepted: false});
    c.tick().unwrap();
    join(&mut c, &pair.game, GUEST);
    flow(&mut pair, &mut c);
    expire_ungranted(&mut pair, &mut c);
}

fn delayed_game(version: &str, loader: &str, pin: &str) {
    let mut profile = Pair::new(loader);
    profile.host.request(Request::Leave).unwrap();
    profile.game.minecraft = version.into();
    profile.game.loader_version = pin.into();
    if loader != "vanilla" {
        let mut manifest: Value = serde_json::from_str(&profile.manifest).unwrap();
        manifest["game"] = json!(profile.game);
        profile.manifest = manifest.to_string();
    }
    profile.open_with_privacy(true);
    let (mut p, mut c) = add_third(profile);
    if loader != "vanilla" { p.ready(); }
    let status = p.guest.request(Request::Activity).unwrap();
    assert_eq!(status["canInvite"], true);
    assert_eq!(status["guestPlaying"], false);
    let held = early(&mut p, &mut c);
    p.host.net.queue(HOST, held);
    flow(&mut p, &mut c);
    assert_eq!(c.state()["phase"], "waiting");
    assert_eq!(c.room.as_ref().unwrap().owner, HOST);
    assert!(c.state()["port"].is_null());
    p.host.request(Request::Approve {peer: THIRD.to_string(), remember:false}).unwrap();
    flow(&mut p, &mut c);
    if loader != "vanilla" {
        assert_eq!(c.state()["phase"], "compare");
        assert!(c.state()["port"].is_null());
        let meta = c.request(Request::Manifest).unwrap();
        assert_eq!(meta["manifest"], p.manifest);
        c.request(Request::Ready {
            hash: meta["hash"].as_str().unwrap().into(),
            token: meta["token"].as_str().unwrap().into(),
            connection: meta["connection"].as_u64().unwrap(),
        }).unwrap();
        flow(&mut p, &mut c);
    }
    assert_eq!(c.state()["phase"], "ready");
    assert_eq!(c.state()["canInvite"], true);
    assert_eq!(c.state()["role"], "guest");
    assert!(c.request(Request::Activity).unwrap()["acceptedJoin"].is_u64());
    let client = invitations::client(c.state()["port"].as_u64().unwrap() as u16);
    let (server, _) = until(&mut p, &mut c, TcpListener::accept);
    server.set_nonblocking(true).unwrap();
    for (mut out, mut input, byte) in [(&client, &server, 1_u8), (&server, &client, 2)] {
        assert_eq!(until(&mut p, &mut c, |_| out.write(&[byte])), 1);
        let mut buf = [0];
        assert_eq!(until(&mut p, &mut c, |_| input.read(&mut buf)), 1);
        assert_eq!(buf, [byte]);
    }
    p.host.request(Request::Leave).unwrap();
    flow(&mut p, &mut c);
    assert!(c.state()["port"].is_null());
    assert!(p.guest.state()["port"].is_null());
    println!("transport-pass\t{version}\t{loader}\t{pin}");
}

#[test]
fn separate_polls_steam_click_owner_approval_and_loopback_tcp_all_loaders() {
    for (version, loader, pin) in [
        ("1.8.9", "vanilla", ""),
        ("1.11.1", "vanilla", ""),
        ("1.20.1", "forge", "47.4.32"),
        ("1.20.1", "fabric", "0.16.0"),
        ("1.21.1", "neoforge", "21.1.200"),
        ("26.1.2", "neoforge", "26.1.2.127"),
        ("26.4.1", "vanilla", ""),
    ] {
        delayed_game(version, loader, pin);
    }
}

#[test]
#[ignore = "Set BH_REFERRAL_MATRIX to a TSV of MC version, loader, pin"]
fn delegated_transport_matrix() {
    let data = std::fs::read_to_string(std::env::var("BH_REFERRAL_MATRIX").unwrap()).unwrap();
    assert!(!data.is_empty());
    for line in data.lines() {
        let mut fields = line.split('\t');
        let version = fields.next().unwrap();
        let loader = fields.next().unwrap();
        let pin = fields.next().unwrap_or_default();
        assert!(matches!(loader, "vanilla"|"forge"|"fabric"|"neoforge"));
        delayed_game(version, loader, pin);
    }
}
