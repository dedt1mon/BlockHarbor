use super::*;
use bh_sync::Game;

fn sample() -> HostInfo {
    HostInfo {
        name: "Игровой мир".into(),
        game: Game {
            minecraft: "1.20.1".into(),
            loader: "forge".into(),
            loader_version: "47.4.32".into(),
        },
        limit: 63,
        hash: "ab".repeat(64),
    }
}
const LOBBY: u64 = 109775241012345678;
#[test]
fn rich_presence_roundtrip_only_accepts_lobbies_and_no_extra_arguments() {
    assert_eq!(parse_presence(&presence(LOBBY)), Some(LOBBY));
    for raw in [
        0,
        1,
        u64::MAX,
        1234567,
        76561198012345678,
        LOBBY & !(1 << 50),
    ] {
        assert_eq!(parse_presence(&presence(raw)), None);
    }
    for value in [
        format!("+connect_lobby {LOBBY}"),
        format!("+connect_lobby 0{LOBBY} +bh 1"),
        format!("+connect_lobby {LOBBY} +bh 2"),
        format!("+connect_lobby {LOBBY} +bh 1 -server example.org"),
        format!("+connect_lobby {LOBBY} +bh 1\0"),
        "+connect_lobby 18446744073709551616 +bh 1".into(),
        "steam://joinlobby/480/109775241012345678".into(),
    ] {
        assert_eq!(parse_presence(&value), None);
    }
}
#[test]
fn metadata_cleaning_preserves_utf8_and_rejects_bad_fields() {
    let info = sample();
    let encoded = serde_json::to_string(&info).unwrap();
    assert_eq!(metadata::parse(&encoded).unwrap(), info);
    assert_eq!(clean("\0 \u{202e}\n\t ", "Steam"), "Steam");
    assert_eq!(clean("  Друзья \u{202e}🎮\0  ", ""), "Друзья 🎮");
    assert_eq!(clean(&"😄".repeat(200), "").chars().count(), 64);
    assert!(metadata::parse(&"a".repeat(3000)).is_err());
    for bad in [
        encoded.replace("1.20.1", "1.20/1"),
        encoded.replace("forge", "unsupported"),
        encoded.replace("47.4.32", "47\\u0000inject"),
        encoded.replace(&info.hash, "not-a-digest"),
        encoded.replace("\"limit\":63", "\"limit\":64"),
        encoded.replace("\"limit\":63", "\"limit\":0"),
    ] {
        assert!(metadata::parse(&bad).is_err());
    }
}
#[test]
fn sanitizer_handles_empty_and_embedded_nuls_without_panicking() {
    let mut dirty = sample();
    dirty.name = "\0\u{2069}\u{2067}\u{202a}".into();
    let result = metadata::validated(dirty).unwrap();
    assert_eq!(result.name, "BlockHarbor");
    assert!(CString::new(result.name).is_ok());
}

#[test]
fn consumed_invite_no_longer_blocks_a_fresh_invitation_to_the_same_lobby() {
    // Exercise only the local call bookkeeping. No Steam client or SDK calls.
    let mut state = Lobby {
        matchmaking: std::ptr::null_mut(),
        friends: std::ptr::null_mut(),
        utils: std::ptr::null_mut(),
        me: 76561198000000001,
        active: None,
        calls: BTreeMap::new(),
        waiting: None,
        invites: BTreeMap::new(),
        refresh: Instant::now(),
    };
    let sender = 76561198000000002;
    for id in [LOBBY, LOBBY + 1] {
        state.invites.insert(
            id,
            Invite {
                sender,
                accepted: true,
                since: Instant::now(),
                reported: true,
                ambiguous: false,
            },
        );
    }
    assert!(state.track(0, Request::Join(LOBBY, None)).is_err());
    assert!(state.invites.contains_key(&LOBBY));
    state.track(42, Request::Join(LOBBY, None)).unwrap();
    assert!(!state.invites.contains_key(&LOBBY));
    assert!(state.invites.contains_key(&(LOBBY + 1)));
    assert!(state.joining(LOBBY));
    state.calls.remove(&42);
    state.waiting = Some(AwaitingData {
        inviter: None,
        lobby: LOBBY,
        owner: sender,
        since: Instant::now(),
    });
    assert!(state.joining(LOBBY));
    state.waiting = None;
    state.active = Some(Active {
        delegated: false,
        lobby: LOBBY,
        owner: sender,
        count: 2,
        virtual_port: 432,
    });
    assert!(state.joining(LOBBY));
    state.active = None;
    assert!(!state.joining(LOBBY));
    assert!(!state.invites.contains_key(&LOBBY));
}

#[test]
fn missing_click_sender_requires_one_fresh_unambiguous_offer() {
    let sender = 76561198000000002;
    let offer = || Invite { sender, reported: true, accepted: false,
                            ambiguous: false, since: Instant::now() };
    let mut same = offer();
    same.notice(0, true);
    assert!(same.accepted && !same.reported && same.sender == sender);
    same.reported = true;
    same.notice(0, true);
    assert!(same.reported); // No repeat on duplicate Steam callbacks.
    let mut multiple = offer();
    multiple.notice(sender+1, false);
    multiple.notice(0, true);
    assert!(!multiple.accepted);
    multiple.notice(sender+1, true);
    assert!(multiple.accepted && multiple.sender == sender+1);
    let mut expired = offer();
    expired.since = Instant::now()-OFFER_TTL;
    expired.notice(0, true);
    assert!(!expired.accepted);
}

#[test]
fn active_guest_receives_the_owners_new_notification_and_click_without_a_second_join() {
    use s::{GameLobbyJoinRequested_t as Click, LobbyInvite_t as Offer};
    use std::mem::{offset_of, size_of};
    let owner = 76561198000000002_u64;
    let mut state = Lobby {
        matchmaking: std::ptr::null_mut(),
        friends: std::ptr::null_mut(),
        utils: std::ptr::null_mut(),
        me: owner - 1,
        active: Some(Active {
            delegated: false,
            lobby: LOBBY,
            owner,
            count: 2,
            virtual_port: 432,
        }),
        calls: BTreeMap::new(),
        waiting: None,
        invites: BTreeMap::new(),
        refresh: Instant::now(),
    };
    let mut events = vec![];
    let mut send = |kind, body: &mut [u8]| {
        let raw = s::CallbackMsg_t {
            m_hSteamUser: 1,
            m_iCallback: kind,
            m_pubParam: body.as_mut_ptr(),
            m_cubParam: body.len() as i32,
        };
        // SAFETY: test owns these initialized packed callback fields until
        // return. This active-room branch makes no calls to the Steam SDK.
        unsafe {
            state.callback(&raw, 1, &mut events);
        }
    };
    let mut offer = [0u8; size_of::<Offer>()];
    for (field, value) in [
        (offset_of!(Offer, m_ulGameID), u64::from(APP_ID)),
        (offset_of!(Offer, m_ulSteamIDLobby), LOBBY),
        (offset_of!(Offer, m_ulSteamIDUser), owner),
    ] {
        offer[field..field + 8].copy_from_slice(&value.to_ne_bytes());
    }
    send(s::LobbyInvite_t_k_iCallback as i32, &mut offer);
    let mut click = [0u8; size_of::<Click>()];
    let lobby_idx = offset_of!(Click, m_steamIDLobby);
    click[lobby_idx..lobby_idx + 8].copy_from_slice(&LOBBY.to_ne_bytes());
    let sender_idx = offset_of!(Click, m_steamIDFriend);
    for sender in [owner + 1, owner] {
        click[sender_idx..sender_idx + 8].copy_from_slice(&sender.to_ne_bytes());
        send(s::GameLobbyJoinRequested_t_k_iCallback as i32, &mut click);
    }
    assert_eq!(events.len(), 2);
    for (event, yes) in events.into_iter().zip([false, true]) {
        assert!(
            matches!(event,Event::Invite{lobby:LOBBY,from,accepted} if from == owner && accepted==yes)
        );
    }
    assert!(state.invites.is_empty() && state.calls.is_empty() && state.waiting.is_none());
}

#[test]
fn virtual_ports_are_distinct_bounded_and_backward_compatible() {
    let slots: HashSet<_> = (0..=u8::MAX)
        .map(|s| session_port(&s.to_string()).unwrap())
        .collect();
    assert_eq!(slots.len(), 256);
    assert_eq!(session_port("").unwrap(), 431);
    assert_eq!(session_port("0").unwrap(), 431);
    assert_eq!(session_port("1").unwrap(), 432);
    for malformed in ["256", "-1", " 1", "01", "+2", "localhost:5000", "1.0"] {
        assert!(session_port(malformed).is_err());
    }
}

#[test]
fn second_lobby_keeps_its_atomic_route_with_partial_or_legacy_steam_metadata() {
    let info = sample();
    let old = serde_json::to_string(&info).unwrap();
    let routed = metadata::routed(&info, "1").unwrap();
    assert_eq!(metadata::parse(&routed).unwrap(), info); // legacy clients
    for (raw, legacy, expected) in [
        (&routed, "", 432),
        (&routed, "1", 432),
        (&old, "1", 432),
        (&old, "", 431),
    ] {
        assert_eq!(
            metadata::session(raw, legacy).unwrap(),
            (info.clone(), expected)
        );
    }
    assert!(metadata::session(&routed, "0").is_err());
    assert!(metadata::session(&metadata::routed(&info, "256").unwrap(), "").is_err());
}
