use super::*;

fn current() -> (Bridge, Profile, Value) {
    let p = Profile {
        id: "a".repeat(32),
        name: "Test".into(),
        version: "1.20.1".into(),
        loader: "vanilla".into(),
        loader_version: None,
        favorite: false,
    };
    let b = Bridge {
        profile: p.id.clone(),
        token: "room".into(),
        ..Default::default()
    };
    let v = json!({"phase":"ready","role":"guest","port":50851,"token":"room","lobby":"109775241012345678"});
    (b, p, v)
}
#[test]
fn ipc_never_accepts_an_external_target_or_transport_decision() {
    for v in [
        json!({"action":"status","pid":14}),
        json!({"action":"host","port":-1,"limit":1,"online":false,"strict":false}),
        json!({"action":"host","port":25565,"pid":1,"limit":1,"online":false,"strict":false}),
        json!({"action":"join","lobby":109775241012345678u64}),
        json!({"action":"join","lobby":"12","address":"localhost:25565"}),
        json!({"action":"ready","token":"ok","hash":"caller"}),
        json!({"action":"manifest"}),
        json!({"action":"shutdown"}),
    ] {
        assert!(serde_json::from_value::<Op>(v).is_err());
    }
}

#[test]
fn steam_is_off_until_user_connects() {
    let mut b = Bridge::default();
    let v = b.status().unwrap();
    assert_eq!(v["connected"], false);
    assert_eq!(v["phase"], "off");
    assert!(b.pipe.is_none() && !b.in_room());
    assert_eq!(
        b.send(json!({"action":"manifest"})).unwrap_err(),
        UNAVAILABLE
    );
}

#[test]
fn stale_or_unready_state_cannot_issue_a_target() {
    let (mut b, mut p, v) = current();
    assert_eq!(b.target(&p, "room", v.clone()).unwrap().port, 50851);
    assert!(b.target(&p, "stale", v.clone()).is_err());
    for (field, other) in [
        ("port", json!(80)),
        ("port", json!(65536)),
        ("role", json!("host")),
        ("lobby", json!("")),
        ("phase", json!("compare")),
        ("token", json!("expired")),
    ] {
        let mut bad = v.clone();
        bad[field] = other;
        assert!(b.target(&p, "room", bad).is_err());
    }
    p.id = "b".repeat(32);
    assert!(b.target(&p, "room", v.clone()).is_err());
    b.clear();
    assert!(!b.in_room() && b.target(&p, "room", v).is_err());
}

#[test]
fn manifest_is_bound_to_guest_session_and_cleared_on_exit() {
    let (mut b, mut p, v) = current();
    p.loader = "fabric".into();
    assert!(b.target(&p, "room", v.clone()).is_err());
    let list = json!({"format":"blockharbor.sync","formatVersion":1,"game":game(&p),"files":[]})
        .to_string();
    let hash = hex::encode(Sha512::digest(list.as_bytes()));
    let mut ack = json!({"token":"old","manifest":list,"hash":hash});
    assert!(b.accept_manifest(ack.clone()).is_err());
    ack["token"] = json!("room");
    ack["manifest"] = json!(format!("{list} "));
    assert!(b.accept_manifest(ack.clone()).is_err());
    ack["manifest"] = json!(list);
    assert!(b.accept_manifest(ack.clone()).is_err());
    ack["connection"] = json!(1);
    let local = b.accept_manifest(ack).unwrap();
    let checked = bh_sync::parse(local.as_bytes()).unwrap();
    assert_eq!(checked.policy.extra_mods, "strict");
    assert_eq!(b.manifest.as_ref(), Some(&checked));
    assert_eq!(b.digest, hash); // the Steam handshake still uses the original bytes
    b.differences.push(json!({"id":"minimap","guest":"2"}));
    assert_eq!(b.connection, 1);
    assert!(b.target(&p, "room", v).unwrap().manifest.is_some());
    b.shutdown();
    assert!(b.manifest.is_none() && b.digest.is_empty() && b.profile.is_empty());
    assert_eq!(b.connection, 0);
    assert!(b.differences.is_empty());
}

#[test]
fn launcher_invitation_decisions_require_both_ids_and_no_transport_flags() {
    for action in ["accept", "dismiss", "joinFriend"] {
        assert!(
            serde_json::from_value::<Op>(json!({"action":action,"lobby":"14","peer":"15"})).is_ok()
        );
        for invalid in [
            json!({"action":action,"lobby":"14"}),
            json!({"action":action,"peer":"15"}),
            json!({"action":action,"lobby":"14","peer":"15","accepted":true}),
            json!({"action":"join","lobby":"14","inviter":"15"}),
        ] {
            assert!(serde_json::from_value::<Op>(invalid).is_err());
        }
    }
}

#[test]
fn host_card_invites_keep_exact_lobby_and_peer_ids() {
    let cmd = json!({"action":"invite","lobby":"109775245000000011","peer":"76561198000000002"});
    let Op::Invite { lobby, peer } = serde_json::from_value(cmd).unwrap() else {
        panic!()
    };
    assert_eq!(lobby.as_deref(), Some("109775245000000011"));
    assert_eq!(peer.as_deref(), Some("76561198000000002"));
    for incorrect in [
        json!({"action":"invite","lobby":109775245000000011u64,"peer":"76561198000000002"}),
        json!({"action":"invite","lobby":"109775245000000011","peer":76561198000000002u64}),
        json!({"action":"invite","lobby":"109775245000000011","peer":"76561198000000002","accepted":true}),
    ] {
        assert!(serde_json::from_value::<Op>(incorrect).is_err());
    }
}

#[test]
fn steam_groups_and_pins_require_exact_accounts_and_explicit_fields() {
    let valid = json!({"action":"inviteGroup","lobby":"109775245000000011","owner":"76561198000000001","peers":["76561198000000002"]});
    assert!(serde_json::from_value::<Op>(valid).is_ok());
    for invalid in [
        json!({"action":"inviteGroup","lobby":"1","peers":["2"]}),
        json!({"action":"inviteGroup","lobby":"1","peers":[2],"owner":"3"}),
        json!({"action":"inviteGroup","lobby":"1","peers":["2"],"owner":"3","force":true}),
        json!({"action":"pinFriend","peer":"1","pinned":true}),
        json!({"action":"pinFriend","peer":"1","owner":"2","pinned":true,"name":"guess"}),
    ] {
        assert!(serde_json::from_value::<Op>(invalid).is_err());
    }
}
