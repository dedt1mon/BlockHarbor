// Test the same private invitation path for each launch profile. Only the
// Steam transport is a fixture. Open a real client and let the host relay data.
use super::*;

fn after_cooldown(pair: &mut Pair, peer: Peer) {
    let sent = pair
        .host
        .room
        .as_mut()
        .unwrap()
        .invitations
        .get_mut(&peer)
        .unwrap();
    *sent = Instant::now() - INVITE_COOLDOWN;
}

pub(super) fn accept(pair: &mut Pair, overlay: bool) -> u16 {
    let invite = Request::Invite {
        lobby: Some(LOBBY.to_string()),
        peer: (!overlay).then(|| GUEST.to_string()),
    };
    pair.host.request(invite).unwrap();
    pair.pump();
    if overlay {
        assert_eq!(pair.host.net.network.borrow().overlays, [LOBBY]);
        // Opening the overlay has not picked a friend yet.
        assert!(pair.guest.state()["invite"].is_null());
        pair.guest
            .event(Event::Invite {
                from: HOST,
                lobby: LOBBY,
                accepted: false,
            })
            .unwrap();
    }
    assert_eq!(pair.guest.state()["invite"]["lobby"], LOBBY.to_string());
    assert!(pair.guest.state()["port"].is_null());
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
    pair.guest
        .request(Request::Join {
            friend: None,
            inviter: None,
            game: pair.game.clone(),
            lobby: LOBBY.to_string(),
            skins: None,
            accepted: true,
        })
        .unwrap();
    pair.pump();
    let port = if pair.game.loader == "vanilla" {
        assert_eq!(pair.guest.state()["phase"], "ready");
        pair.guest.state()["port"].as_u64().unwrap() as u16
    } else {
        assert_eq!(pair.guest.state()["phase"], "compare");
        assert!(pair.guest.state()["port"].is_null());
        let check = pair.guest.request(Request::Activity).unwrap();
        assert_eq!(check["automatic"], true);
        assert!(check["guestPort"].is_null() && check["acceptedJoin"].is_null());
        assert_eq!(pair.host.request(reinvite()).unwrap_err(), DENY);
        pair.ready()
    };
    assert!(pair.guest.request(Request::Activity).unwrap()["accepted"].is_null());
    assert_eq!(pair.host.state()["guests"][0]["phase"], "ready");
    port
}

pub(super) fn client(port: u16) -> TcpStream {
    let c = TcpStream::connect_timeout(&(Ipv4Addr::LOCALHOST, port).into(), Duration::from_secs(3))
        .unwrap();
    c.set_nonblocking(true).unwrap();
    c
}

#[test]
fn all_loaders_overlay_and_direct_invites_reach_game_after_acceptance() {
    for loader in ["vanilla", "forge", "fabric", "neoforge"] {
        for overlay in [true, false] {
            let mut pair = Pair::new(loader);
            pair.host.request(Request::Leave).unwrap();
            pair.open_with_privacy(true);
            let c = client(accept(&mut pair, overlay));
            let (world, peer) = pair.until(TcpListener::accept);
            assert!(peer.ip().is_loopback());
            world.set_nonblocking(true).unwrap();
            for (mut from, mut to, byte) in [(&c, &world, 0x04), (&world, &c, 0x89)] {
                assert_eq!(pair.until(|_| from.write(&[byte])), 1);
                let mut b = [0];
                assert_eq!(pair.until(|_| to.read(&mut b)), 1);
                assert_eq!(b[0], byte);
            }
            pair.guest.request(Request::Leave).unwrap();
            pair.pump();
            assert!(pair.guest.state()["port"].is_null());
            assert_eq!(pair.host.state()["guests"], json!([]));
            println!("PASS {loader} overlay={overlay} invite, accept, bidirectional TCP, leave");
        }
    }
}

#[test]
#[ignore = "Requires BH_TEST_LAN_PORT of a local Vanilla 1.20.1 world open to LAN"]
fn published_vanilla_world_responds_through_accepted_invite() {
    let game_port: u16 = std::env::var("BH_TEST_LAN_PORT").unwrap().parse().unwrap();
    assert!(game_port >= 1024);
    let mut pair = Pair::new("vanilla");
    pair.host.request(Request::Leave).unwrap();
    pair.open_on(true, game_port);
    let mut c = client(accept(&mut pair, true));
    // Minecraft status handshake and request. Read only the version and player count.
    let mut status = b"\x10\x00\xfb\x05\x09127.0.0.1".to_vec();
    status.extend(game_port.to_be_bytes());
    status.extend([1, 1, 0]);
    c.write_all(&status).unwrap();
    let mut byte = || {
        let mut buf = [0; 1];
        assert_eq!(pair.until(|_| c.read(&mut buf)), 1);
        buf[0]
    };
    let mut read_len = || {
        let mut n = 0usize;
        for shift in (0..28).step_by(7) {
            let b = byte();
            n |= ((b & 127) as usize) << shift;
            if b < 128 {
                return n;
            }
        }
        panic!("Invalid status frame");
    };
    let len = read_len();
    assert!((1..=1_048_576).contains(&len));
    assert_eq!(read_len(), 0);
    let n = read_len();
    assert!((1..len).contains(&n));
    let mut body = vec![0; n];
    let mut offset = 0;
    while offset < n {
        let got = pair.until(|_| c.read(&mut body[offset..]));
        assert_ne!(got, 0);
        offset += got;
    }
    let state: serde_json::Value = serde_json::from_slice(&body).unwrap();
    assert_eq!(state["version"]["name"], "1.20.1");
    assert!(state["players"]["online"].as_u64().unwrap() > 0);
    pair.guest.request(Request::Leave).unwrap();
    pair.pump();
    assert!(pair.guest.state()["port"].is_null());
}

#[test]
fn launcher_actions_are_bound_to_the_current_friend_lobby_and_expiry() {
    let mut pair = Pair::new("forge");
    pair.host.request(Request::Leave).unwrap();
    pair.open_with_privacy(true);
    let offer = || Request::Invite {
        lobby: Some(LOBBY.to_string()),
        peer: Some(GUEST.to_string()),
    };
    let game = pair.game.clone();
    let accept = |id: u64, peer: Peer| Request::Join {
        friend: None,
        game: game.clone(),
        lobby: id.to_string(),
        skins: None,
        accepted: false,
        inviter: Some(peer.to_string()),
    };
    let decline = |id: u64, peer: Peer| Request::Dismiss {
        lobby: id.to_string(),
        peer: peer.to_string(),
    };
    pair.host.request(offer()).unwrap();
    pair.pump();
    for request in [
        decline(LOBBY + 1, HOST),
        decline(LOBBY, HOST + 1),
        accept(LOBBY + 1, HOST),
        accept(LOBBY, HOST + 1),
    ] {
        assert_eq!(pair.guest.request(request).unwrap_err(), DENY);
        assert_eq!(pair.guest.state()["invite"]["peer"], HOST.to_string());
    }
    let dismissed = pair.guest.request(decline(LOBBY, HOST)).unwrap();
    assert!(dismissed["invite"].is_null());
    assert_eq!(pair.guest.request(accept(LOBBY, HOST)).unwrap_err(), DENY);
    assert_eq!(pair.host.request(offer()).unwrap_err(), DENY);
    after_cooldown(&mut pair, GUEST);
    pair.host.request(offer()).unwrap();
    pair.pump();
    pair.guest.net.friend = false;
    assert_eq!(pair.guest.request(accept(LOBBY, HOST)).unwrap_err(), DENY);
    pair.guest.net.friend = true;
    pair.guest.invite.as_mut().unwrap().3 = Instant::now() - INVITE_TTL;
    assert!(pair.guest.state()["invite"].is_null());
    assert_eq!(pair.guest.request(accept(LOBBY, HOST)).unwrap_err(), DENY);
    after_cooldown(&mut pair, GUEST);
    pair.host.request(offer()).unwrap();
    pair.pump();
    assert!(pair.guest.request(Request::Activity).unwrap()["accepted"].is_null());
    assert!(pair.guest.room.is_none());
    pair.guest.request(accept(LOBBY, HOST)).unwrap();
    pair.pump();
    assert!(pair.guest.state()["invite"].is_null());
    assert_eq!(pair.guest.state()["phase"], "compare");
    assert!(pair.guest.state()["port"].is_null());
    pair.ready();
    pair.guest.request(Request::Leave).unwrap();
    assert_eq!(pair.guest.request(accept(LOBBY, HOST)).unwrap_err(), DENY);
}

#[test]
fn host_card_and_direct_invitation_admit_invitee_without_a_second_prompt() {
    for private in [true, false] {
        for loader in ["vanilla", "forge", "neoforge", "fabric"] {
            let mut pair = Pair::new(loader);
            if private {
                pair.host.request(Request::Leave).unwrap();
                pair.open_with_privacy(true);
            }
            let card = pair.host.request(Request::Status).unwrap();
            assert_eq!(card["private"], private);
            assert_eq!(card["full"], false);
            let code = card["lobby"].as_str().unwrap();
            assert_eq!(code, LOBBY.to_string());
            // A JavaScript Number cannot copy this ID exactly.
            assert_ne!(code.parse::<f64>().unwrap() as u64, LOBBY);
            assert_eq!(card["friends"][0]["id"], GUEST.to_string());
            assert!(card["friends"][0]["lobby"].is_null());
            // Repainting the host card or reading the code never sends anything.
            for _ in 0..3 {
                pair.host.request(Request::Status).unwrap();
            }
            pair.pump();
            assert!(pair.guest.state()["invite"].is_null());
            let invite = serde_json::from_value(json!({
                "action":"invite","lobby":code,"peer":card["friends"][0]["id"]
            }))
            .unwrap();
            pair.host.request(invite).unwrap();
            pair.pump();
            assert!(pair.host.net.network.borrow().overlays.is_empty());
            assert_eq!(pair.guest.state()["invite"]["lobby"], code);
            assert!(pair.guest.room.is_none());
            // Paste the copied code instead of pressing Accept.
            let join = serde_json::from_value(json!({
                "action":"join","game":pair.game,"lobby":code
            }))
            .unwrap();
            pair.guest.request(join).unwrap();
            pair.pump();
            if loader != "vanilla" {
                assert_eq!(pair.guest.state()["phase"], "compare");
                assert!(pair.guest.state()["port"].is_null());
                pair.ready();
            }
            assert_eq!(pair.guest.state()["phase"], "ready");
            assert_eq!(pair.host.state()["full"], true);
            assert_eq!(pair.host.state()["friends"], json!([]));
            assert_eq!(
                pair.host
                    .request(Request::Invite {
                        lobby: Some(code.to_owned()),
                        peer: Some((GUEST + 1).to_string())
                    })
                    .unwrap_err(),
                "FULL"
            );
            pair.guest.request(Request::Leave).unwrap();
            pair.pump();
            assert_eq!(pair.host.state()["full"], false);
            assert_eq!(pair.host.state()["friends"][0]["id"], GUEST.to_string());
            println!("PASS {loader} private={private} copy, direct invite, join via code, ready, capacity and leave");
        }
    }
}

#[test]
fn host_invites_ignore_stale_buttons_members_nonfriends_and_bans() {
    let mut pair = Pair::new("vanilla");
    pair.host.room.as_mut().unwrap().limit = 63;
    let req = |lobby: u64, peer: Peer| Request::Invite {
        lobby: Some(lobby.to_string()),
        peer: Some(peer.to_string()),
    };
    assert_eq!(pair.host.request(req(LOBBY + 1, GUEST)).unwrap_err(), DENY);
    assert_eq!(pair.host.request(req(LOBBY, HOST)).unwrap_err(), DENY);
    pair.host.net.friend = false;
    assert_eq!(pair.host.state()["friends"], json!([]));
    assert_eq!(pair.host.request(req(LOBBY, GUEST)).unwrap_err(), DENY);
    pair.host.net.friend = true;
    // A friend may already be in the Steam lobby before a tunnel exists.
    pair.host.net.network.borrow_mut().members.insert(GUEST);
    assert_eq!(pair.host.state()["friends"], json!([]));
    assert_eq!(pair.host.request(req(LOBBY, GUEST)).unwrap_err(), DENY);
    pair.host.net.network.borrow_mut().members.remove(&GUEST);
    pair.join();
    pair.remove("BANNED");
    assert_eq!(pair.host.state()["friends"], json!([]));
    assert_eq!(pair.host.request(req(LOBBY, GUEST)).unwrap_err(), DENY);
    pair.pump();
    assert!(pair.guest.state()["invite"].is_null());
    assert!(pair.host.net.network.borrow().overlays.is_empty());
}

#[test]
fn quick_reinvite_to_the_same_world_survives_late_callbacks_and_reopens_the_server() {
    for loader in ["vanilla", "forge", "fabric", "neoforge"] {
        let mut pair = Pair::new(loader);
        pair.host.request(Request::Leave).unwrap();
        if loader == "vanilla" {
            pair.game.minecraft = "1.8.9".into();
        }
        pair.open_with_privacy(true);
        let previous = accept(&mut pair, false);
        assert_eq!(
            pair.guest.request(Request::Activity).unwrap()["guestPort"],
            previous
        );
        assert!(pair.host.request(Request::Activity).unwrap()["guestPort"].is_null());
        let old_channel = pair.guest.net.network.borrow().next;
        let old_session = pair.guest.state()["token"].clone();
        let previous_intent = pair.guest.request(Request::Activity).unwrap()["acceptedJoin"]
            .as_u64()
            .unwrap();
        let _first = client(previous);
        let _world = pair.until(TcpListener::accept);
        // Late events for the first invite cannot silently put us back
        // in the lobby after a deliberate leave.
        pair.guest
            .event(Event::Invite {
                lobby: LOBBY,
                from: HOST,
                accepted: true,
            })
            .unwrap();
        pair.guest.request(Request::Leave).unwrap();
        pair.pump();
        assert!(pair.guest.request(Request::Activity).unwrap()["accepted"].is_null());
        assert!(pair.guest.state()["port"].is_null());
        assert!(pair.guest.request(Request::Activity).unwrap()["guestPort"].is_null());
        let next = accept(&mut pair, false);
        assert_eq!(
            pair.guest.request(Request::Activity).unwrap()["guestPort"],
            next
        );
        assert_ne!(old_session, pair.guest.state()["token"]);
        assert!(
            pair.guest.request(Request::Activity).unwrap()["acceptedJoin"]
                .as_u64()
                .unwrap()
                > previous_intent
        );
        pair.guest
            .event(Event::Connected {
                conn: old_channel,
                peer: HOST,
            })
            .unwrap();
        pair.pump();
        let second = client(next);
        let (world, _) = pair.until(TcpListener::accept);
        world.set_nonblocking(true).unwrap();
        let mut from = &second;
        assert_eq!(pair.until(|_| from.write(&[0x45])), 1);
        let mut data = [0u8];
        let mut to = &world;
        assert_eq!(pair.until(|_| to.read(&mut data)), 1);
        assert_eq!(data, [0x45]);
        println!(
            "PASS {loader} {} repeated invitation and new TCP connection",
            pair.game.minecraft
        );
    }
}

#[test]
fn reinvites_keep_one_lan_endpoint_when_free_and_fall_back_if_occupied() {
    for loader in ["vanilla", "forge", "fabric", "neoforge"] {
        let mut pair = Pair::new(loader);
        pair.host.request(Request::Leave).unwrap();
        pair.open_with_privacy(true);
        let first = accept(&mut pair, false);
        let token = pair.guest.state()["token"].clone();
        pair.guest.request(Request::Leave).unwrap();
        pair.pump();
        let next = accept(&mut pair, true);
        assert_ne!(pair.guest.state()["token"], token);
        assert_eq!(first, next);
        pair.guest.request(Request::Leave).unwrap();
        pair.pump();
        let blocker = TcpListener::bind((Ipv4Addr::LOCALHOST, first)).unwrap();
        let recovered = accept(&mut pair, false);
        assert_ne!(recovered, first);
        let c = client(recovered);
        let (world, _) = pair.until(TcpListener::accept);
        world.set_nonblocking(true).unwrap();
        for (mut from, mut to, byte) in [(&c, &world, 0x14), (&world, &c, 0x89)] {
            assert_eq!(pair.until(|_| from.write(&[byte])), 1);
            let mut data = [0];
            assert_eq!(pair.until(|_| to.read(&mut data)), 1);
            assert_eq!(data, [byte]);
        }
        drop(blocker);
        println!("PASS {loader} {} fresh direct and overlay invitations, same LAN endpoint, occupied port fallback, bidirectional TCP",pair.game.minecraft);
    }
}

#[test]
fn private_room_manual_approval_never_reused_without_consent() {
    for loader in ["vanilla", "forge", "fabric", "neoforge"] {
        let mut pair = Pair::private(loader);
        for _ in 0..2 {
            pair.join();
            assert_eq!(pair.guest.state()["phase"], "waiting");
            assert!(pair.guest.state()["port"].is_null());
            pair.approve(false);
            if loader != "vanilla" {
                pair.ready();
            }
            assert_eq!(pair.guest.state()["phase"], "ready");
            pair.guest.request(Request::Leave).unwrap();
            pair.pump();
        }
        println!("PASS {loader} private room without an invitation still requires approval");
    }
}

#[test]
fn friends_only_lobbies_admit_verified_friends_without_host_confirmation() {
    for loader in ["vanilla", "fabric", "forge", "neoforge"] {
        let mut pair = Pair::new(loader);
        for route in ["presence", "code", "accept", "overlay"] {
            let port = if route == "overlay" {
                accept(&mut pair, true)
            } else {
                let mut req = json!({"action":"join","game":pair.game,"lobby":LOBBY.to_string()});
                match route {
                    "presence" => req["friend"] = json!(HOST.to_string()),
                    "accept" => {
                        pair.host
                            .request(Request::Invite {
                                lobby: Some(LOBBY.to_string()),
                                peer: Some(GUEST.to_string()),
                            })
                            .unwrap();
                        pair.pump();
                        req["inviter"] = json!(HOST.to_string());
                    }
                    _ => {}
                }
                pair.guest
                    .request(serde_json::from_value(req).unwrap())
                    .unwrap();
                pair.pump();
                if loader == "vanilla" {
                    pair.guest.state()["port"].as_u64().unwrap() as u16
                } else {
                    assert_eq!(pair.guest.state()["phase"], "compare");
                    assert!(pair.guest.state()["port"].is_null());
                    pair.ready()
                }
            };
            assert_eq!(pair.guest.state()["phase"], "ready");
            let report = pair.guest.request(Request::Activity).unwrap();
            assert_eq!(
                report["acceptedJoin"].is_u64(),
                matches!(route, "accept" | "overlay")
            );
            let mut client = client(port);
            let (mut world, _) = pair.until(TcpListener::accept);
            world.set_nonblocking(true).unwrap();
            assert_eq!(pair.until(|_| client.write(&[0x13])), 1);
            let mut byte = [0];
            assert_eq!(pair.until(|_| world.read(&mut byte)), 1);
            assert_eq!(byte, [0x13]);
            assert_eq!(pair.until(|_| world.write(&[0x87])), 1);
            assert_eq!(pair.until(|_| client.read(&mut byte)), 1);
            assert_eq!(byte, [0x87]);
            pair.guest.request(Request::Leave).unwrap();
            pair.pump();
            println!("PASS {loader}: {route} to bidirectional TCP with no second prompt");
        }
    }
}

#[test]
fn a_kick_blocks_codes_and_overlay_until_a_successful_targeted_reinvite() {
    for private in [true, false] {
        let mut pair = if private {
            Pair::private("vanilla")
        } else {
            Pair::new("vanilla")
        };
        accept(&mut pair, false);
        pair.remove("KICKED");
        assert_eq!(pair.host.state()["removed"], json!([GUEST.to_string()]));
        for click in [false, true] {
            if click {
                pair.host
                    .request(Request::Invite {
                        lobby: Some(LOBBY.to_string()),
                        peer: None,
                    })
                    .unwrap();
            }
            pair.join();
            assert_eq!(pair.guest.state()["error"], "KICKED");
            assert!(pair.guest.state()["port"].is_null());
            assert_eq!(pair.host.state()["guests"], json!([]));
        }
        let send = |lobby: u64| Request::Invite {
            lobby: Some(lobby.to_string()),
            peer: Some(GUEST.to_string()),
        };
        assert_eq!(pair.host.request(send(LOBBY + 1)).unwrap_err(), DENY);
        assert_eq!(pair.host.state()["removed"], json!([GUEST.to_string()]));
        accept(&mut pair, false);
        assert_eq!(pair.host.state()["removed"], json!([]));
        pair.remove("BANNED");
        assert_eq!(pair.host.request(send(LOBBY)).unwrap_err(), DENY);
        pair.join();
        assert_eq!(pair.guest.state()["error"], "BANNED");
    }
}

#[test]
fn stale_or_mixed_presence_cannot_select_a_different_steam_room() {
    let mut pair = Pair::new("vanilla");
    let mut req = json!({"action":"join","game":pair.game,"friend":HOST.to_string(),"lobby":LOBBY.to_string()});
    for (key, value) in [
        ("friend", json!((HOST + 1).to_string())),
        ("lobby", json!((LOBBY + 1).to_string())),
        ("accepted", json!(true)),
        ("inviter", json!(HOST.to_string())),
    ] {
        let mut bad = req.clone();
        bad[key] = value;
        assert_eq!(
            pair.guest
                .request(serde_json::from_value(bad).unwrap())
                .unwrap_err(),
            DENY
        );
    }
    pair.guest.net.friend = false;
    assert_eq!(
        pair.guest
            .request(serde_json::from_value(req.clone()).unwrap())
            .unwrap_err(),
        DENY
    );
    pair.guest.net.friend = true;
    pair.host.request(Request::Leave).unwrap();
    pair.open_with_privacy(true);
    assert_eq!(
        pair.guest
            .request(serde_json::from_value(req.take()).unwrap())
            .unwrap_err(),
        DENY
    );
    assert!(pair.guest.room.is_none());
    assert!(pair.host.net.network.borrow().clients.is_empty());
}

/// Optional end-to-end harness with a real published world and game client.
/// The caller controls both Minecraft processes. Only Steam itself is local
/// test transport. No saved Steam or Minecraft account is used by this test.
#[test]
#[ignore = "Requires a local Minecraft LAN server and an interactive guest test client"]
fn live_guest_direct_connects_twice() {
    let game_port: u16 = std::env::var("BH_TEST_LAN_PORT").unwrap().parse().unwrap();
    assert!(game_port >= 1024);
    let root = std::path::PathBuf::from(std::env::var_os("BH_TEST_ROOT").unwrap());
    let loader = std::env::var("BH_TEST_LOADER").unwrap().to_lowercase();
    let version = std::env::var("BH_TEST_VERSION").unwrap();
    let mut pair = Pair::new(&loader);
    pair.host.request(Request::Leave).unwrap();
    if loader == "vanilla" {
        pair.game.minecraft = version.clone();
    }
    assert_eq!(pair.game.minecraft, version);
    pair.open_on(true, game_port);
    let port = accept(&mut pair, true);
    let now = Instant::now();
    let mut serial = 0;
    let mut repeated = false;
    let mut last_stream = None;
    while now.elapsed() < Duration::from_secs(240) {
        pair.pump();
        if !repeated
            && root.join("reinvite").exists()
            && pair.guest.state()["_visits"] == json!([])
            && pair.host.state()["guests"][0]["canReinvite"] == true
        {
            pair.host.request(reinvite()).unwrap();
            pair.pump();
            pair.guest.event(clicked()).unwrap();
            repeated = true;
        }
        let snapshot = pair.guest.request(Request::Activity).unwrap();
        if let Some(next) = snapshot["acceptedJoin"].as_u64().filter(|&n| n > serial) {
            assert_eq!(snapshot["guestPort"], port);
            serial = next;
            println!("joined {port} {serial}");
            std::io::stdout().flush().unwrap();
        }
        let stream = pair
            .guest
            .room
            .as_ref()
            .and_then(|r| r.channels.values().next())
            .and_then(|c| c.link.play_stream());
        if stream != last_stream {
            println!("world {stream:?}");
            last_stream = stream;
        }
        // The fake network keeps a frame capture for other service tests.
        pair.guest.net.network.borrow_mut().sent.clear();
        if root.join("done").exists() {
            assert!(repeated && serial == 2);
            pair.guest.request(Request::Leave).unwrap();
            return;
        }
        std::thread::sleep(Duration::from_millis(4));
    }
    panic!("Guest test timed out");
}

fn reinvite() -> Request {
    Request::Reinvite {
        lobby: LOBBY.to_string(),
        peer: GUEST.to_string(),
    }
}
fn clicked() -> Event {
    Event::Invite {
        lobby: LOBBY,
        from: HOST,
        accepted: true,
    }
}
fn again(token: &str) -> Request {
    Request::AcceptAgain {
        lobby: LOBBY.to_string(),
        peer: HOST.to_string(),
        token: token.into(),
    }
}

fn roundtrip(pair: &mut Pair, port: u16) {
    let guest = client(port);
    let (world, _) = pair.until(TcpListener::accept);
    world.set_nonblocking(true).unwrap();
    for (mut from, mut to, b) in [(&guest, &world, 0xc3), (&world, &guest, 0x92)] {
        assert_eq!(pair.until(|_| from.write(&[b])), 1);
        let mut byte = [0];
        assert_eq!(pair.until(|_| to.read(&mut byte)), 1);
        assert_eq!(byte, [b]);
    }
}

#[test]
fn same_room_reinvite_binds_one_new_play_intent_after_a_real_stream_closes() {
    for loader in ["vanilla", "forge", "fabric", "neoforge"] {
        let mut pair = Pair::private(loader);
        let port = accept(&mut pair, false);
        let first = pair.guest.request(Request::Activity).unwrap();
        let token = first["token"].as_str().unwrap();
        let mut serial = first["acceptedJoin"].as_u64().unwrap();
        assert!(serial > 0);
        assert!(pair.host.request(Request::Activity).unwrap()["acceptedJoin"].is_null());
        roundtrip(&mut pair, port);
        pair.pump();
        assert_eq!(pair.host.state()["full"], true);
        for steam in [true, false] {
            assert_eq!(pair.host.state()["guests"][0]["canReinvite"], true);
            pair.guest.event(clicked()).unwrap();
            assert_eq!(
                pair.guest.request(Request::Activity).unwrap()["acceptedJoin"],
                serial
            );
            pair.host.request(reinvite()).unwrap();
            pair.pump();
            assert_eq!(pair.guest.state()["invite"]["accepted"], false);
            assert_eq!(
                pair.guest.request(Request::Activity).unwrap()["acceptedJoin"],
                serial
            );
            assert_eq!(pair.guest.request(again("stale")).unwrap_err(), DENY);
            if steam {
                pair.guest.event(clicked()).unwrap();
            } else {
                pair.guest.request(again(token)).unwrap();
            }
            serial += 1;
            assert!(pair.guest.state()["invite"].is_null());
            assert_eq!(pair.guest.request(again(token)).unwrap_err(), DENY);
            // Late delivery of the other callback must not dispatch twice.
            pair.guest.event(clicked()).unwrap();
            for _ in 0..3 {
                let active = pair.guest.request(Request::Activity).unwrap();
                assert_eq!(active["acceptedJoin"], serial);
                assert_eq!(active["token"], token);
                assert_eq!(active["connection"], first["connection"]);
                assert_eq!(active["guestPort"], port);
                assert_eq!(pair.host.state()["guests"].as_array().unwrap().len(), 1);
            }
            roundtrip(&mut pair, port);
            pair.pump();
            println!("PASS {loader} repeat Steam={steam} serial {serial}, original lobby, original channel, new TCP");
        }
        pair.drop_link();
        assert!(pair.guest.request(Request::Activity).unwrap()["acceptedJoin"].is_null());
        pair.retry_now();
        if loader != "vanilla" {
            assert!(pair.guest.request(Request::Activity).unwrap()["acceptedJoin"].is_null());
            pair.ready();
        }
        let recovered = pair.guest.request(Request::Activity).unwrap();
        assert_eq!(recovered["acceptedJoin"], serial);
        assert_ne!(recovered["connection"], first["connection"]);
    }
}

#[test]
fn repeat_cannot_create_a_seat_or_reuse_a_refused_or_stale_invitation() {
    let mut pair = Pair::private("vanilla");
    assert_eq!(pair.host.request(reinvite()).unwrap_err(), DENY);
    accept(&mut pair, false);
    let token = pair.guest.state()["token"].as_str().unwrap().to_owned();
    assert_eq!(
        pair.host
            .request(Request::Reinvite {
                lobby: (LOBBY + 1).to_string(),
                peer: GUEST.to_string()
            })
            .unwrap_err(),
        DENY
    );
    assert_eq!(pair.guest.request(reinvite()).unwrap_err(), DENY);
    pair.host.net.friend = false;
    assert_eq!(pair.host.request(reinvite()).unwrap_err(), DENY);
    pair.host.net.friend = true;
    pair.host.request(reinvite()).unwrap();
    pair.pump();
    pair.guest
        .request(Request::Dismiss {
            lobby: LOBBY.to_string(),
            peer: HOST.to_string(),
        })
        .unwrap();
    pair.guest.event(clicked()).unwrap();
    assert_eq!(pair.guest.request(again(&token)).unwrap_err(), DENY);
    assert_eq!(pair.host.request(reinvite()).unwrap_err(), DENY);
    after_cooldown(&mut pair, GUEST);
    pair.host.request(reinvite()).unwrap();
    pair.pump();
    pair.guest.invite.as_mut().unwrap().3 = Instant::now() - INVITE_TTL;
    assert_eq!(pair.guest.request(again(&token)).unwrap_err(), DENY);
    pair.guest.event(clicked()).unwrap();
    assert_eq!(
        pair.guest.request(Request::Activity).unwrap()["acceptedJoin"],
        1
    );
    pair.guest
        .room
        .as_mut()
        .unwrap()
        .accepted_join
        .as_mut()
        .unwrap()
        .1 = Instant::now() - INVITE_TTL;
    assert_eq!(
        pair.guest.request(Request::Activity).unwrap()["acceptedJoin"],
        1
    );
    pair.guest
        .room
        .as_mut()
        .unwrap()
        .accepted_join
        .as_mut()
        .unwrap()
        .1 = Instant::now() - ACCEPTED_JOIN_TTL;
    assert!(pair.guest.request(Request::Activity).unwrap()["acceptedJoin"].is_null());
    after_cooldown(&mut pair, GUEST);
    pair.host.request(reinvite()).unwrap();
    pair.pump();
    pair.guest.request(Request::Leave).unwrap();
    assert!(pair.guest.state()["invite"].is_null());
    assert!(pair.guest.request(Request::Activity).unwrap()["acceptedJoin"].is_null());
}

fn group(peers: &[Peer]) -> Request {
    serde_json::from_value(json!({
        "action":"inviteGroup",
        "lobby":LOBBY.to_string(),
        "owner":HOST.to_string(),
        "peers":peers.iter().map(Peer::to_string).collect::<Vec<_>>(),
    }))
    .unwrap()
}

#[test]
fn contact_presence_is_separate_from_invite_eligibility_and_missing_in_activity() {
    let mut pair = Pair::new("vanilla");
    {
        let mut n = pair.host.net.network.borrow_mut();
        n.extra = vec![GUEST + 1, GUEST + 2];
        n.offline.insert(GUEST + 1);
        n.playing.extend([GUEST, GUEST + 1]);
    }
    let card = pair.host.request(Request::Status).unwrap();
    assert_eq!(card["selfId"], HOST.to_string());
    for (i, status) in ["playing", "offline", "online"].into_iter().enumerate() {
        let id = GUEST + i as u64;
        assert_eq!(
            card["contacts"][i],
            json!({
                "id":id.to_string(),"name":format!("Test {id}"),
                "status":status,"member":false
            })
        );
    }
    assert_eq!(card["friends"].as_array().unwrap().len(), 2);
    assert!(card["friends"][0].get("playing").is_none());
    assert!(pair
        .host
        .request(Request::Activity)
        .unwrap()
        .get("contacts")
        .is_none());
    pair.join();
    let full = pair.host.state();
    assert_eq!(full["full"], true);
    assert_eq!(full["friends"], json!([]));
    assert_eq!(full["contacts"][0]["member"], true);
    assert_eq!(full["contacts"][1]["member"], false);
}

#[test]
fn history_group_validates_scope_and_whole_selection_before_first_send() {
    let mut pair = Pair::new("fabric");
    let invalid = |lobby: u64, owner: Peer, peers: Vec<String>| Request::InviteGroup {
        lobby: lobby.to_string(),
        owner: owner.to_string(),
        peers,
    };
    for req in [
        invalid(LOBBY + 1, HOST, vec![GUEST.to_string()]),
        invalid(LOBBY, HOST + 1, vec![GUEST.to_string()]),
        invalid(LOBBY, HOST, vec![GUEST.to_string(), "00012".into()]),
        group(&[]),
        group(&[GUEST; 64]),
    ] {
        assert_eq!(pair.host.request(req).unwrap_err(), DENY);
    }
    assert_eq!(pair.guest.request(group(&[GUEST])).unwrap_err(), DENY);
    pair.host.net.network.borrow_mut().members.remove(&HOST);
    assert_eq!(pair.host.request(group(&[GUEST])).unwrap_err(), DENY);
    assert!(pair.host.net.network.borrow().mail.get(&GUEST).is_none());
}

#[test]
fn group_skips_removed_offline_nonfriends_members_and_failed_sends_without_regranting() {
    let mut pair = Pair::private("forge");
    let [kick, ban, off, member, error, next, nonfriend] = [
        GUEST + 1,
        GUEST + 2,
        GUEST + 3,
        GUEST + 4,
        GUEST + 5,
        GUEST + 6,
        GUEST + 64,
    ];
    {
        let r = pair.host.room.as_mut().unwrap();
        r.limit = 3;
        r.revoked.insert(kick);
        r.banned.insert(ban);
        let mut net = pair.host.net.network.borrow_mut();
        net.extra = (GUEST + 1..=next).collect();
        net.offline.insert(off);
        net.refuse.insert(error);
        net.members.insert(member);
    }
    let chosen = [
        GUEST, GUEST, HOST, kick, ban, off, member, error, nonfriend, next,
    ];
    let report = pair.host.request(group(&chosen)).unwrap();
    assert_eq!(
        report["inviteResult"]["sent"],
        json!([GUEST.to_string(), next.to_string()])
    );
    assert_eq!(
        report["inviteResult"]["skipped"],
        json!([HOST, kick, ban, off, member, error, nonfriend].map(|p| p.to_string()))
    );
    let r = pair.host.room.as_ref().unwrap();
    assert_eq!(r.allowed, HashSet::from([GUEST, next]));
    assert_eq!(r.revoked, HashSet::from([kick]));
    assert!(r.banned.contains(&ban));
    assert_eq!(r.invitations.len(), 2);
    assert_eq!(pair.host.net.network.borrow().mail[&GUEST].len(), 1);
    assert_eq!(pair.host.net.network.borrow().mail[&next].len(), 1);
    assert!(pair
        .host
        .request(Request::Status)
        .unwrap()
        .get("inviteResult")
        .is_none());
    pair.host.net.network.borrow_mut().refuse.clear();
    let retry = pair.host.request(group(&[error])).unwrap();
    assert_eq!(retry["inviteResult"]["sent"], json!([error.to_string()]));
}

#[test]
fn group_respects_vacancies_and_shares_twelve_second_debounce_with_single_invites() {
    let mut pair = Pair::new("vanilla");
    let second = GUEST + 1;
    pair.host.net.network.borrow_mut().extra.push(second);
    let first = pair.host.request(group(&[GUEST, second])).unwrap();
    assert_eq!(
        first["inviteResult"],
        json!({"sent":[GUEST.to_string()],"skipped":[second.to_string()]})
    );
    let single = || Request::Invite {
        lobby: Some(LOBBY.to_string()),
        peer: Some(GUEST.to_string()),
    };
    assert_eq!(pair.host.request(single()).unwrap_err(), DENY);
    after_cooldown(&mut pair, GUEST);
    pair.host.request(single()).unwrap();
    assert_eq!(
        pair.host.request(group(&[GUEST])).unwrap()["inviteResult"]["sent"],
        json!([])
    );
    assert_eq!(pair.host.net.network.borrow().mail[&GUEST].len(), 2);
    assert_eq!(INVITE_COOLDOWN, Duration::from_secs(12));
    pair.host.net.network.borrow_mut().members.insert(GUEST);
    assert_eq!(
        pair.host.request(group(&[second])).unwrap()["inviteResult"]["sent"],
        json!([])
    );
}

#[test]
fn private_group_admits_only_accepted_invitee_and_keeps_mod_gate_for_all_loaders() {
    for loader in ["vanilla", "forge", "neoforge", "fabric"] {
        let mut pair = Pair::private(loader);
        let view = pair.host.request(group(&[GUEST])).unwrap();
        assert_eq!(view["inviteResult"]["sent"], json!([GUEST.to_string()]));
        pair.pump();
        assert!(pair.guest.room.is_none());
        pair.guest
            .request(Request::Join {
                accepted: false,
                inviter: Some(HOST.to_string()),
                friend: None,
                game: pair.game.clone(),
                lobby: LOBBY.to_string(),
                skins: None,
            })
            .unwrap();
        pair.pump();
        let port = if loader == "vanilla" {
            pair.guest.state()["port"].as_u64().unwrap() as u16
        } else {
            assert_eq!(pair.guest.state()["phase"], "compare");
            assert!(pair.guest.state()["port"].is_null());
            pair.ready()
        };
        roundtrip(&mut pair, port);
    }
}
