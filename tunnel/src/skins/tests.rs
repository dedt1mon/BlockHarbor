use super::*;
use bh_sync::Game;
use serde_json::{json, Value};

fn raw(legacy: bool) -> Vec<u8> {
    // Solid blue RGB PNG, no external fixtures.
    hex::decode(if legacy{
        "89504e470d0a1a0a0000000d49484452000000400000002008020000002dffe9d3000000374944415478daedcf410900000804b08b6022fbb7d20c3e85c10a2cd5f35a0404040404040404040404040404040404040404040404ae167afa6897760e68ba0000000049454e44ae426082"
    }else{
        "89504e470d0a1a0a0000000d4948445200000040000000400802000000250be6890000004f4944415478daedcf410900000804b08b6022fbb7d208be85c10a2cd5f35a04040404040404040404040404040404040404040404040404040404040404040404040404040404040404040404042e0bac98d12d0c8966bc0000000049454e44ae426082"
    }).unwrap()
}
fn image(nick: &str) -> Skin {
    Skin::new(nick.into(), Model::Slim, &raw(false)).unwrap()
}
fn pair() -> (Link, Link) {
    let game = Game {
        minecraft: "1.20.1".into(),
        loader: "vanilla".into(),
        loader_version: String::new(),
    };
    let host = Link::host(480, 13, game.clone(), Arc::default(), 25565).unwrap();
    let guest = Link::guest(480, 13, game, None).unwrap();
    (host, guest)
}
fn deliver(from: &mut Link, to: &mut Link) -> usize {
    let mut n = 0;
    while let Some(bytes) = from.outgoing() {
        to.receive(bytes).unwrap();
        from.sent();
        n += 1;
    }
    n
}
fn spin(host: &mut Link, guest: &mut Link) -> usize {
    let mut sent = 0;
    for _ in 0..15 {
        host.tick().unwrap();
        sent += deliver(host, guest);
        guest.tick().unwrap();
        sent += deliver(guest, host);
    }
    sent
}
fn authorize(host: &mut Link, guest: &mut Link) {
    deliver(guest, host);
    host.approve().unwrap();
    deliver(host, guest);
    guest.ready().unwrap();
    deliver(guest, host);
}
fn subscribed() -> (Link, Link) {
    let (mut h, mut g) = pair();
    h.skin_receive(true);
    g.skin_receive(true);
    authorize(&mut h, &mut g);
    spin(&mut h, &mut g);
    assert!(g.skin_capable() && h.skin_capable());
    (h, g)
}
fn packet(slot: u8, msg: Value) -> Vec<u8> {
    let mut data = vec![b'C', 1, 2, slot];
    data.extend(serde_json::to_vec(&msg).unwrap());
    data
}

#[test]
fn legacy_layout_classic_only_and_nick_validation() {
    assert!(Skin::new("Blue".into(), Model::Classic, &raw(true)).is_ok());
    assert!(Skin::new("Blue".into(), Model::Slim, &raw(true)).is_err());
    assert!(Skin::new("bad name".into(), Model::Classic, &raw(false)).is_err());
    assert!(Skin::new("Blue".into(), Model::Classic, &[1; 32]).is_err());
}

#[test]
fn capability_is_optional_and_no_skin_frames_before_consent() {
    let (mut h, mut g) = pair();
    h.skin_publish(0, Some(image("Host"))).unwrap();
    g.skin_publish(0, Some(image("Guest"))).unwrap();
    h.skin_receive(true);
    g.skin_receive(true);
    // Dev12 knows only capability 1. Its ack is unchanged, so both new
    // endpoints stay quiet, mirroring both directions of mixed deployments.
    let mut hello: Value = serde_json::from_slice(&g.outgoing().unwrap()[3..]).unwrap();
    assert_eq!(hello["capabilities"], 15);
    hello["capabilities"] = json!(1);
    let mut old = b"C\x01\x00".to_vec();
    old.extend(serde_json::to_vec(&hello).unwrap());
    g.sent();
    h.receive(&old).unwrap();
    assert_eq!(spin(&mut h, &mut g), 0);
    h.approve().unwrap();
    assert_eq!(spin(&mut h, &mut g), 1);
    assert_eq!(g.phase(), Phase::Matched);
    g.ready().unwrap();
    assert_eq!(spin(&mut h, &mut g), 1);
    assert!(!g.skin_capable() && !h.skin_capable());
    let ask = packet(254, json!({"op":"SkinSubscribe","epoch":1,"accept":true}));
    assert_eq!(h.receive(&ask).unwrap_err(), PROTO);
    let (mut h, mut g) = pair();
    deliver(&mut g, &mut h);
    assert_eq!(h.receive(&ask).unwrap_err(), PROTO);
}

#[test]
fn exchange_requires_subscriptions_and_exact_offered_hash() {
    let (mut h, mut g) = pair();
    authorize(&mut h, &mut g);
    let a = image("Host");
    let b = image("Guest");
    h.skin_publish(0, Some(a.clone())).unwrap();
    g.skin_publish(0, Some(b.clone())).unwrap();
    assert_eq!(spin(&mut h, &mut g), 1);
    assert_eq!(h.skin_at(0), None);
    assert_eq!(g.skin_at(0), None);
    h.skin_receive(true);
    h.tick().unwrap();
    deliver(&mut h, &mut g);
    g.tick().unwrap();
    let ad = g.outgoing().unwrap();
    let msg: Value = serde_json::from_slice(&ad[4..]).unwrap();
    assert_eq!(msg["op"], "SkinOffer");
    assert_eq!(msg["sha256"], b.hash());
    assert_eq!(msg["nick"], b.nick());
    assert_eq!(msg["size"], b.png().len());
    assert_eq!(msg["model"], "slim");
    deliver(&mut g, &mut h);
    assert_eq!(h.skin_name(0), Some("Guest"));
    assert_eq!(h.skin_at(0), None);
    g.receive(&packet(
        254,
        json!({"op":"SkinRequest","slot":0,"epoch":1,"sha256":"0".repeat(64)}),
    ))
    .unwrap();
    g.tick().unwrap();
    assert!(g.outgoing().is_none());
    spin(&mut h, &mut g);
    assert_eq!(h.skin_at(0), Some(&b));
    assert_eq!(g.skin_at(0), None);
    g.skin_receive(true);
    spin(&mut h, &mut g);
    assert_eq!(g.skin_at(0), Some(&a));
    for _ in 0..24 {
        h.skin_publish(0, Some(a.clone())).unwrap();
        g.skin_publish(0, Some(b.clone())).unwrap();
    }
    assert_eq!(spin(&mut h, &mut g), 0);
    h.skin_receive(false);
    assert_eq!(h.skin_at(0), None);
    assert_eq!(h.skin_name(0), None);
    spin(&mut h, &mut g);
    h.skin_receive(true);
    spin(&mut h, &mut g);
    assert_eq!(h.skin_at(0), Some(&b));
    assert_eq!(g.skin_at(0), Some(&a));
}

#[test]
fn receiver_epochs_discard_stale_data_but_allow_fresh_requests() {
    let (mut h, mut g) = subscribed();
    let s = image("Guest");
    g.skin_publish(0, Some(s.clone())).unwrap();
    g.tick().unwrap();
    deliver(&mut g, &mut h);
    h.tick().unwrap();
    deliver(&mut h, &mut g);
    g.tick().unwrap();
    assert_eq!(&g.outgoing().unwrap()[..4], &[b'C', 1, 3, 0]);
    h.skin_receive(false);
    h.skin_receive(true);
    deliver(&mut g, &mut h);
    assert!(h.skin_at(0).is_none());
    spin(&mut h, &mut g);
    assert_eq!(h.skin_at(0), Some(&s));
}

#[test]
fn unsent_pixels_removed_on_revoke_and_changes_coalesce() {
    let (mut h, mut g) = subscribed();
    g.skin_publish(0, Some(image("Guest"))).unwrap();
    g.tick().unwrap();
    deliver(&mut g, &mut h);
    h.tick().unwrap();
    deliver(&mut h, &mut g);
    g.tick().unwrap();
    assert_eq!(g.outgoing().unwrap()[2], 3);
    g.skin_publish(0, None).unwrap();
    assert!(g.outgoing().is_none());
    assert_eq!(spin(&mut h, &mut g), 1);
    assert!(h.skin_at(0).is_none() && h.skin_name(0).is_none());
    g.skin_publish(0, Some(image("Older"))).unwrap();
    let s = image("Latest");
    g.skin_publish(0, Some(s.clone())).unwrap();
    assert_eq!(spin(&mut h, &mut g), 0);
    g.skins.sending[0].last = Some(Instant::now() - COOLDOWN);
    spin(&mut h, &mut g);
    assert_eq!(h.skin_at(0), Some(&s));
    // The host enforces the delay even if a modified peer skips its timer.
    g.skins.sending[0].last = None;
    let new = image("Changed");
    g.skin_publish(0, Some(new.clone())).unwrap();
    assert_eq!(spin(&mut h, &mut g), 1);
    assert!(h.skin_at(0).is_none());
    h.skins.receiving[0].last = Some(Instant::now() - COOLDOWN);
    spin(&mut h, &mut g);
    assert_eq!(h.skin_at(0), Some(&new));
    g.skin_publish(0, None).unwrap();
    assert_eq!(spin(&mut h, &mut g), 1);
    assert!(h.skin_at(0).is_none() && h.skin_name(0).is_none());
}

#[test]
fn host_can_relay_slots_and_report_conflicts_no_guest_spoofing() {
    let (mut h, mut g) = subscribed();
    for slot in 0..64 {
        h.skin_publish(slot, Some(image(&format!("Peer{slot}"))))
            .unwrap();
    }
    for _ in 0..5 {
        spin(&mut h, &mut g);
    }
    for slot in 0..64 {
        assert_eq!(g.skin_at(slot).unwrap().nick(), format!("Peer{slot}"));
    }
    h.skin_publish(63, None).unwrap();
    h.skin_conflict(true);
    spin(&mut h, &mut g);
    assert!(g.skin_at(63).is_none() && g.skin_at(62).is_some());
    assert!(g.skin_blocked());
    h.skin_conflict(false);
    h.skin_publish(63, Some(image("NewPeer"))).unwrap();
    spin(&mut h, &mut g);
    assert_eq!(g.skin_name(63), Some("NewPeer"));
    assert!(!g.skin_blocked());
    assert!(h.skin_publish(64, None).is_err());
    assert!(g.skin_publish(1, Some(image("Spoof"))).is_err());
    assert_eq!(
        h.receive(&packet(1, json!({"op":"SkinRevoke","epoch":1})))
            .unwrap_err(),
        PROTO
    );
}

#[test]
fn invalid_pixels_oversize_and_wrong_hash_cannot_enter_snapshots() {
    for wrong in 0..3 {
        let (mut h, mut g) = subscribed();
        let s = image("Blue");
        let mut png = s.png().to_vec();
        let mut hash = s.hash().to_owned();
        if wrong == 0 {
            png[0] = 0;
        }
        if wrong == 1 {
            hash = "0".repeat(64);
        }
        if wrong == 2 {
            png = raw(false);
        }
        let ad = packet(
            0,
            json!({"op":"SkinOffer","epoch":1,"nick":"Blue","size":png.len(),"model":"slim","sha256":hash}),
        );
        h.receive(&ad).unwrap();
        h.tick().unwrap();
        deliver(&mut h, &mut g);
        let mut data = vec![b'C', 1, 3, 0, 0, 0, 0, 1];
        data.extend(png);
        assert_eq!(h.receive(&data).unwrap_err(), PROTO);
        assert!(h.skin_at(0).is_none() && h.skin_name(0).is_none());
    }
    for payload in [
        packet(
            0,
            json!({"op":"SkinOffer","nick":"bad\nname","size":7,"sha256":"0".repeat(64),"model":"classic","epoch":1}),
        ),
        packet(
            0,
            json!({"op":"SkinOffer","nick":"Blue","size":65536,"sha256":"0".repeat(64),"model":"classic","epoch":1}),
        ),
        packet(
            0,
            json!({"op":"SkinOffer","nick":"Blue","size":6,"sha256":"0".repeat(64),"model":"classic","epoch":1,"url":"invalid"}),
        ),
        packet(255, json!({"op":"SkinHello"})),
        vec![b'C', 1, 3, 0, 0, 0, 0, 1, 7],
    ] {
        let (mut h, _) = subscribed();
        assert_eq!(h.receive(&payload).unwrap_err(), PROTO);
    }
}

#[test]
fn hostile_replays_and_truncated_frames_remain_bounded() {
    let (mut h, _) = subscribed();
    let revoke = packet(0, json!({"op":"SkinRevoke","epoch":1}));
    for _ in 0..100 {
        if h.receive(&revoke).is_err() {
            break;
        }
    }
    assert!(h.tick().is_err() && h.outgoing().is_none());
    let ad = packet(
        0,
        json!({"op":"SkinOffer","nick":"Blue","size":7,"sha256":"0".repeat(64),"model":"classic","epoch":1}),
    );
    for last in 0..ad.len() {
        let (mut h, _) = subscribed();
        assert_eq!(h.receive(&ad[..last]).unwrap_err(), PROTO);
    }
}

#[test]
fn no_requests_for_name_conflicts_or_withdrawn_receive_consent() {
    let (mut h, mut g) = subscribed();
    let blue = image("Blue");
    g.skin_publish(0, Some(blue.clone())).unwrap();
    g.tick().unwrap();
    deliver(&mut g, &mut h);
    assert_eq!(h.skin_name(0), Some("Blue"));
    h.skin_conflict(true);
    assert_eq!(spin(&mut h, &mut g), 1);
    assert!(g.skin_blocked() && h.skin_at(0).is_none());
    h.skin_conflict(false);
    h.tick().unwrap();
    assert!(h.outgoing().is_some());
    h.skin_receive(false);
    h.tick().unwrap();
    // Only the conflict resolution and unsubscription remain. In particular
    // the queued request must not be sent despite transport backpressure.
    assert_eq!(deliver(&mut h, &mut g), 2);
    assert_eq!(spin(&mut h, &mut g), 0);
    h.skin_receive(true);
    spin(&mut h, &mut g);
    assert_eq!(h.skin_at(0), Some(&blue));
}

#[test]
fn combined_frame_requires_negotiation_valid_layout_and_exact_digest() {
    let cape = raw(true);
    let skin = Skin::with_cape("Harbor".into(), Model::Slim, &raw(false), Some(&cape)).unwrap();
    assert!(Skin::with_cape("Harbor".into(), Model::Slim, &raw(false), Some(&raw(false))).is_err());
    let (mut h, mut g) = subscribed();
    assert!(h.skins.capes && g.skins.capes);
    h.skin_publish(0, Some(skin.clone())).unwrap();
    g.skin_publish(0, Some(skin.clone())).unwrap();
    spin(&mut h, &mut g);
    assert_eq!(g.skin_at(0), Some(&skin));
    assert_eq!(h.skin_at(0), Some(&skin));
    g.skin_publish(0, None).unwrap();
    spin(&mut h, &mut g);
    assert!(h.skin_at(0).is_none());
    assert_eq!(g.skin_at(0), Some(&skin));

    // Model a guest advertising the R60 skin-only capability. Neither end
    // should receive an extended hello or any cape bytes.
    let (mut h, mut g) = pair();
    h.skin_receive(true);
    g.skin_receive(true);
    let mut hello: Value = serde_json::from_slice(&g.outgoing().unwrap()[3..]).unwrap();
    hello["capabilities"] = json!(3);
    let mut old = b"C\x01\x00".to_vec();
    old.extend(serde_json::to_vec(&hello).unwrap());
    g.sent();
    h.receive(&old).unwrap();
    h.approve().unwrap();
    deliver(&mut h, &mut g);
    g.ready().unwrap();
    h.skin_publish(0, Some(skin.clone())).unwrap();
    g.skin_publish(0, Some(skin)).unwrap();
    spin(&mut h, &mut g);
    assert!(!h.skins.capes && !g.skins.capes);
    assert_eq!(h.skin_at(0), Some(&image("Harbor")));
    assert_eq!(g.skin_at(0), Some(&image("Harbor")));
    let offer = packet(
        0,
        json!({"op":"SkinOffer","epoch":1,"nick":"Harbor",
        "model":"slim","size":1024,"cape_size":16,"sha256":"1".repeat(64)}),
    );
    assert_eq!(g.receive(&offer).unwrap_err(), PROTO);
}

#[test]
fn a_changed_cape_payload_cannot_reuse_the_skin_offer() {
    let (mut h, mut g) = subscribed();
    let both =
        Skin::with_cape("Jane".into(), Model::Classic, &raw(false), Some(&raw(true))).unwrap();
    h.skin_publish(0, Some(both)).unwrap();
    h.tick().unwrap();
    deliver(&mut h, &mut g);
    g.tick().unwrap();
    deliver(&mut g, &mut h);
    h.tick().unwrap();
    let mut wire = h.outgoing().unwrap().to_vec();
    assert_eq!(&wire[..4], b"C\x01\x03\x00");
    *wire.last_mut().unwrap() ^= 1;
    assert_eq!(g.receive(&wire).unwrap_err(), PROTO);
    assert!(g.skin_at(0).is_none());
}

mod hd_wire;
