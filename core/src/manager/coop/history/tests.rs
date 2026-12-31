use super::*;

const ME: &str = "76561198000000001";
const A: &str = "76561198000000002";
const B: &str = "76561198000000003";
const OTHER: &str = "76561198000000004";

fn profile(id: &str) -> Profile {
    Profile {
        id: id.to_owned(),
        version: "1.8".into(),
        loader: "vanilla".into(),
        name: "Demo".into(),
        loader_version: None,
        favorite: false,
    }
}

fn state(owner: &str, visits: Value) -> Value {
    json!({"role":"host","name":"Host","selfId":owner,
        "contacts":[{"id":A,"name":"Twin","status":"offline"},{"id":B,"name":"Twin","status":"playing"},{"id":owner,"name":"Self"}],
        "_visits":visits,"removed":[]})
}
fn friends(owner: &str) -> Directory {
    Directory::from_state(&state(owner, json!([])))
}
fn join(peer: &str, stream: &str) -> Value {
    json!({"stream":stream,"guest":"Twin","peer":peer,"name":"Twin"})
}
fn fixture() -> (tempfile::TempDir, PathBuf) {
    let tmp = tempfile::tempdir().unwrap();
    let path = tmp.path().join("BlockHarbor-4");
    (tmp, path)
}
fn revision_of(row: &Value) -> String {
    row["id"].as_str().unwrap().to_owned()
}

#[test]
fn play_creates_one_session_across_reconnects_and_clear_keeps_only_new_streams() {
    let (_tmp, path) = fixture();
    let directory = friends(ME);
    let mut tracker = Tracker::new(&path, &profile("one"));
    tracker.observe(&mut state(ME, json!([])));
    assert_eq!(list(&path, &directory).unwrap(), json!([]));
    let mut first = state(ME, json!([join(A, "private-key"), join(ME, "same-player")]));
    tracker.observe(&mut first);
    assert!(first.get("_visits").is_none());
    let rows = list(&path, &directory).unwrap();
    assert_eq!(rows[0]["host"], "Host");
    assert_eq!(rows[0]["guest"], "Twin");
    assert_eq!(rows[0]["version"], "1.8.9");
    assert_eq!(rows[0]["profileId"], "one");
    assert_eq!(rows[0]["peers"], json!([{"id":A,"name":"Twin"}]));
    tracker.observe(&mut state(ME, json!([join(A, "second"), join(B, "third")])));
    let retained = clear(&path, &directory, &[revision_of(&rows[0])]).unwrap();
    assert_eq!(retained.as_array().unwrap().len(), 1);
    assert_ne!(retained[0]["id"], rows[0]["id"]);
    assert_eq!(
        retained[0]["peers"],
        json!([{"id":A,"name":"Twin"},{"id":B,"name":"Twin"}])
    );
    assert_eq!(
        clear(&path, &directory, &[revision_of(&retained[0])]).unwrap(),
        json!([])
    );
    tracker.observe(&mut state(ME, json!([join(A, "second"), join(B, "third")])));
    assert_eq!(list(&path, &directory).unwrap(), json!([]));
    let db = db(&path).unwrap();
    let count = || {
        db.query_row("SELECT count(*) FROM steam_participants", [], |r| {
            r.get::<_, i64>(0)
        })
        .unwrap()
    };
    assert_eq!(count(), 0);
    tracker.observe(&mut state(
        ME,
        json!([join(A, "second"), join(B, "fourth")]),
    ));
    assert_eq!(count(), 1);
    assert_eq!(list(&path, &directory).unwrap()[0]["peers"][0]["id"], B);
}

#[test]
fn accounts_and_lobbies_are_isolated_and_no_raw_identifier_is_retained() {
    let (_tmp, path) = fixture();
    let directory = friends(ME);
    let outsider = friends(OTHER);
    let mut first = Tracker::new(&path, &profile("A"));
    let mut second = Tracker::new(&path, &profile("B"));
    first.observe(&mut state(ME, json!([join(A, "first-private")])));
    second.observe(&mut state(ME, json!([join(B, "second-private")])));
    let rows = list(&path, &directory).unwrap();
    assert_eq!(rows.as_array().unwrap().len(), 2);
    assert_eq!(rows[0]["profileId"], "B");
    assert_eq!(rows[1]["profileId"], "A");
    first.observe(&mut state(OTHER, json!([join(B, "third-private")])));
    assert_eq!(list(&path, &outsider).unwrap(), json!([]));
    assert_eq!(list(&path, &Directory::default()).unwrap(), json!([]));
    clear(&path, &outsider, &[revision_of(&rows[0])]).unwrap();
    assert_eq!(list(&path, &directory).unwrap(), rows);
    assert_eq!(
        pins(&path, &directory, Some((ME, A, true))).unwrap(),
        json!([A])
    );
    assert_eq!(
        pins(&path, &directory, Some((ME, A, true))).unwrap(),
        json!([A])
    );
    assert_eq!(pins(&path, &outsider, None).unwrap(), json!([]));
    assert!(pins(&path, &directory, Some((OTHER, A, true))).is_err());
    assert!(pins(&path, &directory, Some((ME, ME, true))).is_err());
    assert!(pins(&path, &directory, Some((ME, OTHER, true))).is_err());
    let bytes = std::fs::read(path.join("settings.sqlite3")).unwrap();
    for s in [A, B, ME, OTHER, "first-private", "second-private"] {
        assert!(!bytes.windows(s.len()).any(|w| w == s.as_bytes()));
    }
    clear(&path, &directory, &[revision_of(&rows[1])]).unwrap();
    assert_eq!(pins(&path, &friends(ME), None).unwrap(), json!([A]));
    assert_eq!(
        pins(&path, &directory, Some((ME, A, false))).unwrap(),
        json!([])
    );
}

#[test]
fn removal_revokes_old_invitations_while_display_names_are_never_matched() {
    let (_tmp, path) = fixture();
    let directory = friends(ME);
    let mut first = Tracker::new(&path, &profile("session"));
    first.observe(&mut state(ME, json!([join(A, "one"), join(B, "two")])));
    let mut partial = state(ME, json!([]));
    partial["contacts"] = json!([{"id":B,"name":"Twin"}]);
    let partial = Directory::from_state(&partial);
    assert_eq!(
        list(&path, &partial).unwrap()[0]["peers"],
        json!([{"id":B,"name":"Twin"}])
    );
    let mut later = Tracker::new(&path, &profile("another"));
    let mut kick = state(ME, json!([]));
    kick["removed"] = json!([A]);
    later.observe(&mut kick);
    drop(first);
    drop(later);
    let rows = list(&path, &directory).unwrap();
    assert_eq!(rows[0]["peers"], json!([{"id":B,"name":"Twin"}]));
    // A later explicit visit is a new session, not permission to re-use prior lists.
    let mut retry = Tracker::new(&path, &profile("third"));
    retry.observe(&mut state(ME, json!([join(A, "three")])));
    let rows = list(&path, &directory).unwrap();
    assert_eq!(rows[0]["peers"][0]["id"], A);
    assert_eq!(rows[1]["peers"][0]["id"], B);
}

#[test]
fn guest_history_invites_the_actual_host_and_legacy_rows_are_read_only_targets() {
    let (_tmp, path) = fixture();
    let directory = friends(ME);
    db(&path)
        .unwrap()
        .execute(
            "INSERT INTO server_visits(game,loader,profile,server,host,guest,visited)
        VALUES ('1.20.1','forge','Demo','Old','Twin','Me',12)",
            [],
        )
        .unwrap();
    let mut tracker = Tracker::new(&path, &profile("live"));
    let mut visit = state(
        ME,
        json!([{"stream":"guest","guest":"Me","name":"Twin","peer":A}]),
    );
    visit["role"] = json!("guest");
    visit["name"] = json!("Twin");
    tracker.observe(&mut visit);
    let rows = list(&path, &directory).unwrap();
    assert_eq!(rows[0]["guest"], "Me");
    assert_eq!(rows[0]["peers"], json!([{"id":A,"name":"Twin"}]));
    assert_eq!(rows[1]["guest"], "Me");
    assert_eq!(rows[1]["peers"], json!([]));
    assert_eq!(rows[1]["profileId"], "");
    assert_eq!(
        clear(
            &path,
            &directory,
            &[revision_of(&rows[0]), revision_of(&rows[1])]
        )
        .unwrap(),
        json!([])
    );
}

#[test]
fn bounds_and_identity_are_checked_before_dispatch() {
    let (_tmp, path) = fixture();
    let directory = friends(ME);
    assert!(!directory.accepts_group(OTHER, &[A.into()]));
    assert!(!directory.accepts_group(ME, &[]));
    assert!(!directory.accepts_group(ME, &["bad".into()]));
    assert!(!directory.accepts_group(ME, &vec![A.into(); GUESTS + 1]));
    assert!(directory.accepts_group(ME, &[A.into(), B.into()]));
    db(&path)
        .unwrap()
        .execute(
            "INSERT INTO server_visits(game,loader,profile,server,host,guest,visited)
         VALUES ('1.20.1','forge','Demo','Old','Twin','Me',12)",
            [],
        )
        .unwrap();
    for n in 0..64 {
        let mut tracker = Tracker::new(&path, &profile(&n.to_string()));
        tracker.observe(&mut state(ME, json!([join(A, "stream")])));
    }
    let recent = list(&path, &directory).unwrap();
    assert_eq!(recent.as_array().unwrap().len(), LIMIT);
    assert_eq!(recent[0]["profileId"], "63");
    assert_eq!(recent[LIMIT - 1]["profileId"], "14");
    assert_eq!(
        db(&path)
            .unwrap()
            .query_row("SELECT COUNT(*) FROM steam_participants", [], |row| row
                .get::<_, usize>(
                0
            ))
            .unwrap(),
        LIMIT
    );
    let all: Vec<String> = recent.as_array().unwrap().iter().map(revision_of).collect();
    assert_eq!(clear(&path, &directory, &all).unwrap(), json!([]));
}

#[test]
fn rotating_guests_retain_active_and_returning_players() {
    let (_tmp, path) = fixture();
    let mut tracker = Tracker::new(&path, &profile("long-running"));
    tracker.observe(&mut state(
        ME,
        json!([join(A, "first"), join(B, "earlier")]),
    ));
    let visitors = (0..GUESTS - 1)
        .map(|i| (76561198000100000u64 + i as u64).to_string())
        .collect::<Vec<_>>();
    let mut entries = vec![join(A, "first")];
    entries.extend(visitors.iter().map(|id| join(id, id)));
    tracker.observe(&mut state(ME, json!(entries)));
    let mut d = friends(ME);
    d.friends
        .extend(visitors.iter().map(|s| number(s).unwrap()));
    let roster = || {
        let data = list(&path, &d).unwrap();
        let peers = data[0]["peers"].as_array().unwrap();
        assert_eq!(peers.len(), GUESTS);
        peers
            .iter()
            .map(|p| p["id"].as_str().unwrap().to_owned())
            .collect::<HashSet<_>>()
    };
    assert!(roster().contains(A));
    assert!(!roster().contains(B));
    entries.remove(1);
    entries.push(join(B, "returned"));
    tracker.observe(&mut state(ME, json!(entries)));
    let ids = roster();
    assert!(ids.contains(A) && ids.contains(B));
    assert!(!ids.contains(&visitors[0]));
}

#[test]
fn recent_players_survive_clear_reconnect_and_expire_independently() {
    let (_tmp, path) = fixture();
    let directory = friends(ME);
    let mut tracker = Tracker::new(&path, &profile("one"));
    tracker.observe(&mut state(ME, json!([join(A, "first"), join(B, "second")])));
    tracker.observe(&mut state(ME, json!([])));
    let old = list(&path, &directory).unwrap();
    let revision = revision_of(&old[0]);
    pins(&path, &directory, Some((ME, A, true))).unwrap();
    assert_eq!(clear(&path, &directory, &[revision]).unwrap(), json!([]));
    drop(tracker);
    assert_eq!(list(&path, &directory).unwrap(), json!([]));
    let peers = recent(&path, &directory, ME).unwrap();
    assert_eq!(peers.as_array().unwrap().len(), 2);
    assert!(recent(&path, &directory, OTHER).is_err());
    assert_eq!(recent(&path, &friends(OTHER), OTHER).unwrap(), json!([]));
    let end = peers[0]["expires"].as_i64().unwrap();
    assert_eq!(recent_at(&path, &directory, end - 1).unwrap(), peers);
    assert_eq!(recent_at(&path, &directory, end).unwrap(), json!([]));
    assert_eq!(pins(&path, &directory, None).unwrap(), json!([A]));
    assert_eq!(recent(&path, &directory, ME).unwrap(), json!([]));
}

#[test]
fn recent_migration_deduplicates_and_does_not_renew_old_players() {
    let (_tmp, path) = fixture();
    let d = friends(ME);
    let mut old = Tracker::new(&path, &profile("old"));
    old.observe(&mut state(
        ME,
        json!([join(A, "stream"), join(B, "another")]),
    ));
    drop(old);
    let mut other = Tracker::new(&path, &profile("new"));
    other.observe(&mut state(ME, json!([join(A, "repeat")])));
    drop(other);
    let db = db(&path).unwrap();
    db.execute(
        "UPDATE steam_visits SET visited=?1 WHERE profile_id='old'",
        [now_ms() - RECENT_MS],
    )
    .unwrap();
    db.execute("DROP TABLE steam_recent", []).unwrap();
    let rows = list(&path, &d).unwrap();
    clear(&path, &d, &[revision_of(&rows[0]), revision_of(&rows[1])]).unwrap();
    let recent = recent(&path, &d, ME).unwrap();
    assert_eq!(recent.as_array().unwrap().len(), 1);
    assert_eq!(recent[0]["id"], A);
    assert_eq!(recent[0]["profileId"], "new");
    let mut tracker = Tracker::new(&path, &profile("last"));
    tracker.observe(&mut state(ME, json!([join(A, "return")])));
    assert_eq!(
        recent_at(&path, &d, now_ms()).unwrap()[0]["profileId"],
        "last"
    );
    let mut kick = state(ME, json!([]));
    kick["removed"] = json!([A]);
    tracker.observe(&mut kick);
    assert_eq!(recent_at(&path, &d, now_ms()).unwrap(), json!([]));
}
