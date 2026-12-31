//! End-to-end session tests use the same helper IPC and Link as production.
//! Only the Steam callback queue is replaced.
use super::*;
use base64::{engine::general_purpose::STANDARD, Engine};

fn config(nick: &str, send: bool, receive: bool) -> Value {
    json!({"nick":nick,"receive":receive,"skin":send.then(||json!({"model":"slim","png":PNG}))})
}
fn ipc(service: &mut Service<Fake>, req: Value) -> Result<Value> {
    service.request(serde_json::from_value(req).unwrap())
}
fn update(service: &mut Service<Fake>, cfg: Value) -> Value {
    ipc(service, json!({"action":"skins","skins":cfg})).unwrap()["skins"].take()
}
fn names(service: &Service<Fake>) -> Vec<String> {
    service.state()["skins"]["peers"]
        .as_array()
        .unwrap()
        .iter()
        .map(|peer| {
            let png = STANDARD.decode(peer["png"].as_str().unwrap()).unwrap();
            assert_eq!(bh_skin::normalize(&png).unwrap(), png);
            assert_eq!(peer["hash"], bh_skin::digest(&png));
            assert_eq!(peer["model"], "slim");
            peer["nick"].as_str().unwrap().to_string()
        })
        .collect()
}
fn configure(pair: &mut Pair, host: Value, guest: Value) {
    pair.host.request(Request::Leave).unwrap();
    ipc(
        &mut pair.host,
        json!({
            "action":"host","game":pair.game,"private":true,"limit":8,
            "port":pair.server.local_addr().unwrap().port(),
            "manifest":pair.manifest,"skins":host
        }),
    )
    .unwrap();
    pair.host.tick().unwrap();
    ipc(
        &mut pair.guest,
        json!({"action":"join","game":pair.game,"lobby":LOBBY.to_string(),"skins":guest}),
    )
    .unwrap();
    pair.pump();
}
fn extra(pair: &mut Pair, number: u64, cfg: Value) -> Service<Fake> {
    let id = GUEST + number;
    let mut guest = Service::new(Fake {
        id,
        other: HOST,
        friend: true,
        blocked: false,
        network: pair.host.net.network.clone(),
    });
    ipc(
        &mut guest,
        json!({"action":"join","game":pair.game,"lobby":LOBBY.to_string(),"skins":cfg}),
    )
    .unwrap();
    pump(pair, std::slice::from_mut(&mut guest));
    assert!(names(&guest).is_empty());
    assert_eq!(guest.state()["phase"], "waiting");
    pair.host
        .request(Request::Approve {
            peer: id.to_string(),
            remember: false,
        })
        .unwrap();
    pump(pair, std::slice::from_mut(&mut guest));
    guest
}
fn pump(pair: &mut Pair, guests: &mut [Service<Fake>]) {
    for _ in 0..24 {
        pair.host.tick().unwrap();
        pair.guest.tick().unwrap();
        for g in &mut *guests {
            g.tick().unwrap();
        }
    }
}

#[test]
fn no_skin_or_nick_before_ready_and_no_nick_for_receive_only() {
    let mut pair = Pair::new("fabric");
    configure(
        &mut pair,
        config("ServerOne", true, true),
        config("PrivateGuest", false, true),
    );
    pair.approve(false);
    assert_eq!(pair.guest.state()["phase"], "compare");
    assert_eq!(pair.guest.state()["skins"]["supported"], false);
    assert!(names(&pair.guest).is_empty());
    assert!(!pair
        .host
        .net
        .network
        .borrow()
        .sent
        .iter()
        .any(|p| p.starts_with(&[b'C', 1, 2]) || p.starts_with(&[b'C', 1, 3])));
    pair.ready();
    assert_eq!(pair.guest.state()["skins"]["supported"], true);
    assert_eq!(names(&pair.guest), ["ServerOne"]);
    assert!(names(&pair.host).is_empty());
    assert!(!pair
        .host
        .net
        .network
        .borrow()
        .sent
        .iter()
        .any(|p| String::from_utf8_lossy(p).contains("PrivateGuest")));
    update(&mut pair.guest, config("PrivateGuest", true, true));
    pair.pump();
    assert_eq!(names(&pair.host), ["PrivateGuest"]);
    pair.drop_link();
    assert!(names(&pair.host).is_empty() && names(&pair.guest).is_empty());
    pair.retry_now();
    assert!(names(&pair.host).is_empty() && names(&pair.guest).is_empty());
    pair.approve(false);
    pair.ready();
    assert_eq!(names(&pair.host), ["PrivateGuest"]);
    assert_eq!(names(&pair.guest), ["ServerOne"]);
    pair.remove("KICKED");
    assert!(names(&pair.host).is_empty() && names(&pair.guest).is_empty());
}

#[test]
fn three_services_relay_without_echo_revoke_and_stop_on_ban() {
    let mut pair = Pair::new("vanilla");
    configure(
        &mut pair,
        config("HostOne", true, true),
        config("GuestOne", true, true),
    );
    pair.approve(false);
    let mut second = extra(&mut pair, 1, config("GuestTwo", true, true));
    assert_eq!(names(&pair.host), ["GuestOne", "GuestTwo"]);
    assert_eq!(names(&pair.guest), ["HostOne", "GuestTwo"]);
    assert_eq!(names(&second), ["HostOne", "GuestOne"]);
    assert_eq!(pair.guest.state()["skins"]["peers"][1]["slot"], 2);
    assert_eq!(second.state()["skins"]["peers"][1]["slot"], 1);
    let snapshot = update(&mut second, config("GuestTwo", true, false));
    assert_eq!(snapshot["peers"], json!([]));
    pump(&mut pair, std::slice::from_mut(&mut second));
    assert!(names(&second).is_empty());
    assert_eq!(names(&pair.guest), ["HostOne", "GuestTwo"]);
    update(&mut pair.guest, config("GuestOne", false, true));
    pump(&mut pair, std::slice::from_mut(&mut second));
    assert_eq!(names(&pair.host), ["GuestTwo"]);
    pair.host
        .request(Request::Remove {
            peer: (GUEST + 1).to_string(),
            reason: "BANNED".into(),
        })
        .unwrap();
    assert!(names(&pair.host).is_empty());
    pump(&mut pair, std::slice::from_mut(&mut second));
    assert_eq!(names(&pair.guest), ["HostOne"]);
    assert!(names(&second).is_empty());
    pair.host.request(Request::Leave).unwrap();
    pair.pump();
    assert!(names(&pair.guest).is_empty() && names(&pair.host).is_empty());
}

#[test]
fn host_does_not_store_or_forward_after_opt_out() {
    let mut pair = Pair::new("vanilla");
    configure(
        &mut pair,
        config("Harbor", false, true),
        config("First", true, true),
    );
    pair.approve(false);
    let mut other = extra(&mut pair, 1, config("Second", true, true));
    assert_eq!(names(&other), ["First"]);
    assert_eq!(names(&pair.guest), ["Second"]);
    update(&mut pair.host, config("Harbor", false, false));
    assert!(names(&pair.host).is_empty());
    pump(&mut pair, std::slice::from_mut(&mut other));
    assert!(names(&other).is_empty() && names(&pair.guest).is_empty());
    assert!(pair
        .host
        .room
        .as_ref()
        .unwrap()
        .channels
        .values()
        .all(|c| c.link.skin_at(0).is_none()));
}

#[test]
fn duplicate_names_are_reported_and_cannot_replace_the_host_or_owner() {
    let mut pair = Pair::new("vanilla");
    configure(
        &mut pair,
        config("Harbor", false, true),
        config("First", true, true),
    );
    pair.approve(false);
    let mut other = extra(&mut pair, 1, config("fIrSt", true, false));
    assert_eq!(names(&pair.host), ["First"]);
    assert!(names(&pair.guest).is_empty());
    assert_eq!(other.state()["skins"]["error"], "SKIN_NAME_BUSY");
    assert_eq!(other.state()["phase"], "ready");
    assert_eq!(pair.host.state()["skins"]["error"], "SKIN_NAME_BUSY");
    assert_eq!(
        ipc(
            &mut other,
            json!({"action":"skins","skins":config("harbor",true,false)})
        )
        .unwrap_err(),
        "SKIN_INVALID"
    );
    pair.remove("KICKED");
    pump(&mut pair, std::slice::from_mut(&mut other));
    assert!(names(&pair.host).is_empty());
    other.request(Request::Leave).unwrap();
    pair.pump();
    let attempt = extra(&mut pair, 2, config("HARBOR", true, false));
    assert_eq!(attempt.state()["skins"]["error"], "SKIN_NAME_BUSY");
    assert!(names(&pair.host).is_empty());
}

#[test]
fn rejects_local_tampering_coalesces_updates_and_cancels_pending_on_revoke() {
    let mut pair = Pair::new("vanilla");
    configure(
        &mut pair,
        config("Harbor", true, true),
        config("Scout", true, true),
    );
    pair.approve(false);
    for value in [
        config("../path", true, true),
        config("", true, true),
        json!({"nick":"Scout","receive":true,"skin":{"model":"classic","png":"YWJjZA=="}}),
    ] {
        assert_eq!(
            ipc(&mut pair.guest, json!({"action":"skins","skins":value})).unwrap_err(),
            "SKIN_INVALID"
        );
    }
    let mut next = config("Scout", true, true);
    next["skin"]["model"] = json!("classic");
    assert_eq!(update(&mut pair.guest, next)["error"], "SKIN_COOLDOWN");
    pair.pump();
    assert!(names(&pair.host).is_empty());
    assert!(update(&mut pair.guest, config("Scout", false, true))["error"].is_null());
    pair.pump();
    assert!(names(&pair.host).is_empty());
    assert_eq!(names(&pair.guest), ["Harbor"]);
    assert!(serde_json::from_value::<Request>(
        json!({"action":"skins","skins":{"nick":"Bad","receive":true,"skin":null,"peer":123}})
    )
    .is_err());
}

#[test]
fn full_room_of_nine_never_echoes_the_senders_own_image() {
    let mut pair = Pair::new("vanilla");
    configure(
        &mut pair,
        config("User0", true, true),
        config("User1", true, true),
    );
    pair.approve(false);
    let mut others: Vec<_> = (1..8)
        .map(|id| {
            extra(
                &mut pair,
                id,
                config(&format!("User{}", id + 1), true, true),
            )
        })
        .collect();
    pump(&mut pair, &mut others);
    let all = [&pair.host, &pair.guest].into_iter().chain(&others);
    for (mine, user) in all.enumerate() {
        let expected: Vec<_> = (0..9)
            .filter(|i| *i != mine)
            .map(|i| format!("User{i}"))
            .collect();
        assert_eq!(names(user), expected);
        assert!(user.state()["skins"]["error"].is_null());
        assert_eq!(user.state()["skins"]["supported"], true);
    }
    pair.host.request(Request::Leave).unwrap();
    pump(&mut pair, &mut others);
    assert!(others.iter().all(|u| names(u).is_empty()));
}

#[test]
fn old_helper_commands_never_require_or_enable_sharing() {
    let mut pair = Pair::new("vanilla");
    pair.host.request(Request::Leave).unwrap();
    ipc(&mut pair.host,json!({"action":"host","game":pair.game,"limit":8,"port":pair.server.local_addr().unwrap().port(),"manifest":pair.manifest})).unwrap();
    pair.host.tick().unwrap();
    ipc(
        &mut pair.guest,
        json!({"action":"join","game":pair.game,"lobby":LOBBY.to_string()}),
    )
    .unwrap();
    pair.pump();
    assert_eq!(pair.guest.state()["phase"], "ready");
    update(&mut pair.host, config("Harbor", true, false));
    pair.pump();
    assert!(names(&pair.guest).is_empty());
    assert!(!pair
        .host
        .net
        .network
        .borrow()
        .sent
        .iter()
        .any(|p| String::from_utf8_lossy(p).contains("Harbor") && p.starts_with(&[b'C', 1, 2])));
}

#[test]
fn sixty_four_seats_include_the_owner_and_support_all_peer_skins() {
    let mut pair = Pair::new("vanilla");
    pair.host.request(Request::Leave).unwrap();
    let start = |limit| {
        json!({
            "action":"host","game":pair.game,"private":true,"limit":limit,
            "port":pair.server.local_addr().unwrap().port(),
            "manifest":"","skins":config("User0",true,true)
        })
    };
    for bad in [0, 64] {
        assert_eq!(ipc(&mut pair.host, start(bad)).unwrap_err(), DENY);
    }
    ipc(&mut pair.host, start(63)).unwrap();
    pair.host.tick().unwrap();
    let network = pair.host.net.network.clone();
    assert_eq!(network.borrow().info.as_ref().unwrap().limit, 63);
    let mut guests = Vec::new();
    for n in 1..=63 {
        let id = HOST + n;
        let mut guest = Service::new(Fake {
            id,
            other: HOST,
            friend: true,
            blocked: false,
            network: network.clone(),
        });
        ipc(
            &mut pair.host,
            json!({"action":"invite","peer":id.to_string()}),
        )
        .unwrap();
        guest.tick().unwrap();
        assert_eq!(guest.state()["invite"]["peer"], HOST.to_string());
        assert!(guest.room.is_none());
        ipc(
            &mut guest,
            json!({
                "action":"join","lobby":LOBBY.to_string(),"game":pair.game,
                "inviter":HOST.to_string(),"skins":config(&format!("User{n}"),true,true)
            }),
        )
        .unwrap();
        guests.push(guest);
    }
    // The independent guest services above own all 63 callback queues.
    // Pump through the serialized skin data frames, one per tick and link.
    for _ in 0..90 {
        pair.host.tick().unwrap();
        for guest in &mut guests {
            guest.tick().unwrap();
        }
    }
    assert_eq!(network.borrow().members.len(), 64);
    assert_eq!(pair.host.state()["guests"].as_array().unwrap().len(), 63);
    let room = pair.host.room.as_mut().unwrap();
    let extra = HOST + 64;
    // Even if the transport races one more member into the room, the
    // tunnel must not assign another guest socket or reuse another slot.
    network.borrow_mut().members.insert(extra);
    assert_eq!(
        room.incoming(&mut pair.host.net, 100, extra).unwrap_err(),
        "FULL"
    );
    network.borrow_mut().members.remove(&extra);
    for (mine, user) in std::iter::once(&pair.host).chain(&guests).enumerate() {
        let state = user.state();
        if mine != 0 {
            assert_eq!(state["phase"], "ready");
        }
        let peers = state["skins"]["peers"].as_array().unwrap();
        assert_eq!(peers.len(), 63);
        for (entry, n) in peers.iter().zip((0..64).filter(|&n| n != mine)) {
            assert_eq!(entry["slot"], n);
            assert_eq!(entry["nick"], format!("User{n}"));
        }
    }
    pair.host.request(Request::Leave).unwrap();
    for guest in &mut guests {
        guest.tick().unwrap();
    }
    assert!(guests.iter().all(|user| user.room.is_none()));
}

#[test]
fn cape_follows_its_owner_across_host_relay_and_disappears_on_revoke() {
    const CAPE:&str="iVBORw0KGgoAAAANSUhEUgAAAEAAAAAgCAIAAAAt/+nTAAAAN0lEQVR42u3PQQkAAAgEsItgIvu30gw+hcEKLNXzWgQEBAQEBAQEBAQEBAQEBAQEBAQEBAQErhZ6+miXdg5ougAAAABJRU5ErkJggg==";
    let canonical = bh_skin::normalize(&STANDARD.decode(CAPE).unwrap()).unwrap();
    let mut pair = Pair::new("vanilla");
    let mut guest = config("Bobby", true, true);
    guest["skin"]["cape"] = json!(CAPE);
    configure(&mut pair, config("Harbor", true, true), guest);
    assert!(names(&pair.host).is_empty());
    pair.approve(false);
    let mut second = extra(&mut pair, 1, config("Sailor", true, true));
    for service in [&pair.host, &pair.guest, &second] {
        for entry in service.state()["skins"]["peers"].as_array().unwrap() {
            if entry["nick"] == "Bobby" {
                assert_eq!(entry["cape"], STANDARD.encode(&canonical));
                assert_eq!(entry["capeHash"], bh_skin::digest(&canonical));
            } else {
                assert!(entry.get("cape").is_none());
            }
        }
    }
    assert_eq!(names(&second), ["Harbor", "Bobby"]);
    update(&mut pair.guest, config("Bobby", false, true));
    pump(&mut pair, std::slice::from_mut(&mut second));
    assert_eq!(names(&second), ["Harbor"]);
    assert_eq!(names(&pair.host), ["Sailor"]);
}

#[path = "../../../../core/examples/steam_dual/appearance.rs"]
mod appearance;

#[test]
fn r62_two_peer_outfits_and_independent_resets_on_all_loaders() {
    for loader in ["vanilla", "forge", "neoforge", "fabric"] {
        let mut pair = Pair::new(loader);
        configure(&mut pair, Value::Null, Value::Null);
        pair.approve(false);
        if loader != "vanilla" {
            pair.ready();
        }
        update(&mut pair.host, appearance::outfit(true, true));
        update(&mut pair.guest, appearance::outfit(false, true));
        pump(&mut pair, &mut []);
        assert!(
            appearance::matches(&pair.host.state(), false, true),
            "{loader} host"
        );
        assert!(
            appearance::matches(&pair.guest.state(), true, true),
            "{loader} guest"
        );
        assert!(!appearance::matches(&pair.host.state(), true, true));
        let mut swapped = pair.host.state();
        swapped["skins"]["peers"][0]["cape"] =
            pair.guest.state()["skins"]["peers"][0]["cape"].take();
        assert!(!appearance::matches(&swapped, false, true));
        update(&mut pair.host, appearance::outfit(true, false));
        pump(&mut pair, &mut []);
        assert!(appearance::matches(&pair.host.state(), false, true));
        assert!(appearance::matches(&pair.guest.state(), true, false));
        update(&mut pair.guest, appearance::outfit(false, false));
        pump(&mut pair, &mut []);
        for service in [&pair.host, &pair.guest] {
            assert!(appearance::matches(&service.state(), false, false));
        }
    }
}

#[test]
fn r62_reinvite_preserves_host_and_discards_departed_guest_cape() {
    for (loader, version) in [
        ("vanilla", "1.8.9"),
        ("vanilla", "1.12.2"),
        ("vanilla", "1.19"),
        ("vanilla", "26.4.1"),
        ("fabric", "1.20.1"),
        ("forge", "1.20.1"),
        ("neoforge", "1.21.1"),
    ] {
        let mut pair = Pair::new(loader);
        pair.host.request(Request::Leave).unwrap();
        pair.game.minecraft = version.into();
        pair.open_with_privacy(true);
        update(&mut pair.host, appearance::outfit(true, true));
        let first = super::invitations::accept(&mut pair, false);
        let previous = pair.guest.state()["token"].clone();
        let c = super::invitations::client(first);
        let (_connection, _) = pair.until(TcpListener::accept);
        update(&mut pair.guest, appearance::outfit(false, true));
        pump(&mut pair, &mut []);
        assert!(appearance::matches(&pair.host.state(), false, true));
        assert!(appearance::matches(&pair.guest.state(), true, true));
        pair.guest.request(Request::Leave).unwrap();
        pair.pump();
        drop(c);
        assert_eq!(pair.host.state()["skins"]["peers"], json!([]));

        let next = super::invitations::accept(&mut pair, false);
        assert_ne!(previous, pair.guest.state()["token"]);
        let _second = super::invitations::client(next);
        let (_new_connection, _) = pair.until(TcpListener::accept);
        let mut without_cape = appearance::outfit(false, true);
        without_cape["skin"]["cape"] = Value::Null;
        update(&mut pair.guest, without_cape.clone());
        pump(&mut pair, &mut []);
        let state = pair.host.state();
        let guest = &state["skins"]["peers"][0];
        assert_eq!(state["skins"]["peers"].as_array().unwrap().len(), 1);
        assert_eq!(guest["nick"], without_cape["nick"]);
        assert_eq!(
            guest["hash"],
            bh_skin::digest(
                &bh_skin::normalize_base64(without_cape["skin"]["png"].as_str().unwrap()).unwrap()
            )
        );
        assert!(guest.get("cape").is_none() && guest.get("capeHash").is_none());
        assert!(appearance::matches(&pair.guest.state(), true, true));
        eprintln!("PASS {loader} {version} guest rejoined without cape, host unchanged");
    }
}

mod hd;
