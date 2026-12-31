use bh_sync::{diff, parse, Game, Item, Local, Manifest, ModFile, Plan, Role, Side, Source, State};

fn host() -> Manifest {
    parse(include_bytes!("vectors/host.json")).unwrap()
}

fn local(f: &ModFile, state: State) -> Local {
    Local {
        path: match state {
            State::Active => f.path.clone(),
            State::Disabled => format!("{}.disabled", f.path),
            State::Trash => "deleted-1".into(),
        },
        ids: vec![f.mod_id.clone()],
        embedded: vec![],
        version: f.version.clone(),
        side: f.side,
        size: f.size,
        sha512: f.hashes.sha512.clone(),
        state,
    }
}

fn extra(id: &str, side: Side, c: char) -> Local {
    Local {
        path: format!("mods/{id}.jar"),
        ids: vec![id.to_string()],
        embedded: vec![],
        version: "3.0".into(),
        side,
        size: 15,
        sha512: c.to_string().repeat(128),
        state: State::Active,
    }
}

fn plan(m: &Manifest, guest: &[Local]) -> Plan {
    diff(m, &m.game, guest).unwrap()
}

fn change(p: &Plan, i: usize) -> &Item {
    let rows: Vec<_> = p.items.iter().filter(|s| s.local == Some(i)).collect();
    assert_eq!(rows.len(), 1, "each live file must have exactly one action");
    rows[0]
}

fn source() -> Source {
    Source {
        kind: "modrinth".into(),
        version_id: "fakeV3".into(),
        url: "https://cdn.modrinth.com/data/fakeP7/versions/fakeV3/testbase.jar".into(),
    }
}

#[test]
fn loader_and_pin_precede_every_file_operation() {
    let mut m = host();
    let mut guest = m.game.clone();
    for incompatible in [
        Game {
            minecraft: "1.20.2".into(),
            ..guest.clone()
        },
        Game {
            loader: "forge".into(),
            ..guest.clone()
        },
        Game {
            loader_version: "0.15.0".into(),
            ..guest.clone()
        },
        Game {
            loader_version: String::new(),
            ..guest.clone()
        },
    ] {
        assert!(!bh_sync::compatible(&m, &incompatible));
        assert!(diff(&m, &incompatible, &[]).is_err());
    }
    m.game.loader_version.clear();
    assert!(bh_sync::compatible(&m, &guest));
    guest.loader_version.clear();
    assert!(diff(&m, &guest, &[]).is_ok());
}

#[test]
fn renamed_exact_is_retained_and_server_is_not_required() {
    let m = host();
    let mut file = local(&m.files[0], State::Active);
    file.path = "mods/папка/своё имя.jar".into();
    let p = plan(&m, &[file]);
    assert!(p.allowed && !p.can_fix);
    assert_eq!(change(&p, 0).status, "ok");
    assert_eq!(p.download_bytes, 0);
    assert!(p
        .items
        .iter()
        .any(|i| i.status == "server" && i.action == "none"));
    assert!(p
        .items
        .iter()
        .any(|i| i.status == "optional" && i.action == "none"));
}

#[test]
fn unknown_mod_warns_unless_strict_client_override_still_applies() {
    let mut m = host();
    let locals = [
        local(&m.files[0], State::Active),
        extra("clienthud", Side::Unknown, 'a'),
        extra("cosmetic", Side::Client, 'b'),
        extra("unsure", Side::Unknown, 'c'),
        extra("testmap", Side::Both, 'd'),
    ];
    let p = plan(&m, &locals);
    assert!(p.allowed);
    for (i, s) in ["ok", "client-only", "client-only", "unknown", "optional"]
        .iter()
        .enumerate()
    {
        assert_eq!(change(&p, i).status, *s);
    }
    m.policy.extra_mods = "strict".into();
    let p = plan(&m, &locals);
    assert!(!p.allowed && p.can_fix);
    assert_eq!(change(&p, 3).status, "extra");
    assert_eq!(change(&p, 3).action, "quarantine");
    assert_eq!(change(&p, 4).action, "quarantine");
    assert_eq!(p.items.iter().filter(|r| r.action != "none").count(), 2);
    let mut client = locals[4].clone();
    client.side = Side::Client;
    assert!(plan(&m, &[locals[0].clone(), client]).allowed);
    let mut identical = local(&m.files[1], State::Active);
    identical.side = Side::Unknown;
    assert!(plan(&m, &[locals[0].clone(), identical]).allowed);
}

#[test]
fn missing_manual_source_blocks_entire_repair() {
    let mut m = host();
    let extras = [extra("notneeded", Side::Both, '9')];
    let p = plan(&m, &extras);
    assert!(!p.allowed && !p.can_fix);
    assert!(p
        .items
        .iter()
        .any(|i| i.status == "missing" && i.action == "manual"));
    assert_eq!(p.download_bytes, 0);
    m.files[0].sources.push(source());
    let p = plan(&m, &extras);
    assert!(!p.allowed && p.can_fix);
    assert_eq!(p.download_bytes, 100);
    assert!(p
        .items
        .iter()
        .any(|i| i.status == "missing" && i.action == "download"));
}

#[test]
fn manual_old_version_is_kept_until_complete_plan_exists() {
    let mut m = host();
    let mut old = local(&m.files[0], State::Active);
    old.sha512 = "4".repeat(128);
    // Keep the display version unchanged. The hash alone must trigger repair.
    let p = plan(&m, &[old.clone()]);
    assert!(!p.can_fix && !p.allowed);
    assert_eq!(change(&p, 0).action, "quarantine");
    assert!(p
        .items
        .iter()
        .any(|i| i.status == "mismatch" && i.action == "manual"));
    m.files[0].sources.push(source());
    let p = plan(&m, &[old]);
    assert!(p.can_fix && !p.allowed);
    assert_eq!(change(&p, 0).status, "mismatch");
    assert_eq!(p.download_bytes, 100);
}

#[test]
fn exact_hash_prefers_active_then_disabled_then_history() {
    let m = host();
    let f = &m.files[0];
    let inventory = [
        local(f, State::Trash),
        local(f, State::Disabled),
        local(f, State::Active),
    ];
    for (len, action) in [(1, "restore"), (2, "enable"), (3, "none")] {
        let p = plan(&m, &inventory[..len]);
        assert_eq!(change(&p, len - 1).action, action);
        assert_eq!(p.allowed, len == 3);
        assert_eq!(p.download_bytes, 0);
        assert_eq!(p.items.iter().filter(|i| i.local.is_some()).count(), 1);
    }
}

#[test]
fn duplicates_never_displace_correct_copy_even_when_scanned_first() {
    let m = host();
    let good = local(&m.files[0], State::Active);
    let mut another = good.clone();
    another.path = "mods/alias.jar".into();
    let old = extra("testbase", Side::Client, '7');
    let guest = [old, good, another];
    let p = plan(&m, &guest);
    assert!(!p.allowed && p.can_fix);
    assert_eq!(change(&p, 1).status, "ok");
    for i in [0, 2] {
        assert_eq!(change(&p, i).status, "duplicate");
        assert_eq!(change(&p, i).action, "quarantine");
    }
}

#[test]
fn optional_exact_copy_wins_before_older_filename_and_overlapping_client_ids() {
    let m = host();
    let mut old = extra("testmap", Side::Client, '7');
    old.path = "mods/a-old.jar".into();
    old.ids.push("firstaddon".into());
    let mut new = local(&m.files[1], State::Active);
    new.path = "mods/z-new.jar".into();
    new.ids.push("secondaddon".into());
    let inventory = [
        old,
        extra("firstaddon", Side::Client, '8'),
        extra("secondaddon", Side::Client, '9'),
        local(&m.files[0], State::Active),
        new,
    ];
    for reversed in [false, true] {
        let mut files = inventory.clone();
        if reversed {
            files.reverse();
        }
        let p = plan(&m, &files);
        assert!(p.can_fix && !p.allowed);
        assert_eq!(p.download_bytes, 0);
        for (i, file) in files.iter_mut().enumerate() {
            let row = change(&p, i);
            match file.path.as_str() {
                "mods/a-old.jar" | "mods/secondaddon.jar" => {
                    assert_eq!(
                        (row.status.as_str(), row.action.as_str()),
                        ("duplicate", "quarantine")
                    );
                    file.state = State::Trash;
                }
                "mods/z-new.jar" => {
                    assert_eq!(
                        (row.status.as_str(), row.action.as_str()),
                        ("optional", "none")
                    );
                    assert_eq!(row.target, Some(1));
                }
                _ => assert_eq!(row.action, "none"),
            }
        }
        assert!(plan(&m, &files).allowed);
    }
}

#[test]
fn rejected_optional_hash_does_not_displace_an_allowed_older_copy() {
    let m = host();
    for rejection in ["duplicate", "forbidden"] {
        let mut exact = local(&m.files[1], State::Active);
        if rejection == "duplicate" {
            exact.ids.push(m.files[0].mod_id.clone());
        } else {
            exact.embedded.push("banned".into());
        }
        let mut files = [
            extra("testmap", Side::Client, '7'),
            local(&m.files[0], State::Active),
            exact,
        ];
        let p = plan(&m, &files);
        assert_eq!(change(&p, 2).status, rejection);
        assert_eq!(change(&p, 2).action, "quarantine");
        assert_eq!(change(&p, 0).status, "optional");
        assert_eq!(change(&p, 0).action, "none");
        assert_eq!(change(&p, 1).status, "ok");
        files[2].state = State::Trash;
        assert!(plan(&m, &files).allowed);
    }
}

#[test]
fn forbidden_by_role_id_hash_and_embedded_id_precedes_exemption() {
    let mut m = host();
    m.files[1].role = Role::Forbidden;
    let mut bundled = extra("addon", Side::Client, '6');
    bundled.embedded.push("banned".into());
    let p = plan(
        &m,
        &[
            local(&m.files[0], State::Active),
            extra("Banned", Side::Client, '5'),
            extra("clienthud", Side::Unknown, 'f'),
            extra("testmap", Side::Client, '7'),
            bundled,
        ],
    );
    assert!(p.can_fix && !p.allowed);
    for i in 1..5 {
        assert_eq!(change(&p, i).status, "forbidden");
        assert_eq!(change(&p, i).action, "quarantine");
    }
}

#[test]
fn server_jar_is_an_extra_for_guest_even_if_installed_as_client_only() {
    let m = host();
    let p = plan(
        &m,
        &[
            local(&m.files[0], State::Active),
            extra("testserver", Side::Client, '5'),
            extra("clienthud", Side::Server, '6'),
            extra("regular", Side::Both, '7'),
        ],
    );
    for i in 1..4 {
        assert_eq!(change(&p, i).status, "extra");
    }
}

#[test]
fn claimed_hash_with_wrong_descriptor_or_embedded_ban_never_passes() {
    let m = host();
    let good = local(&m.files[0], State::Active);
    for bad in [
        Local {
            ids: vec!["other".into()],
            ..good.clone()
        },
        Local {
            version: "not-this-version".into(),
            ..good.clone()
        },
        Local {
            size: 101,
            ..good.clone()
        },
        Local {
            embedded: vec!["banned".into()],
            ..good.clone()
        },
        Local {
            side: Side::Server,
            ..good.clone()
        },
    ] {
        assert!(diff(&m, &m.game, &[bad]).is_err());
    }
}

#[test]
fn secondary_primary_module_detects_duplicate_shared_embedded_library_is_ok() {
    let m = host();
    let mut base = local(&m.files[0], State::Active);
    base.ids.push("second".into());
    base.embedded.push("shared".into());
    let mut allowed = extra("cosmetic", Side::Client, '6');
    allowed.embedded.push("shared".into());
    let p = plan(&m, &[base, allowed, extra("second", Side::Client, '5')]);
    assert_eq!(change(&p, 1).action, "none");
    assert_eq!(change(&p, 2).status, "duplicate");
}

#[test]
fn simulated_apply_converges_over_mixed_inventory_and_is_idempotent() {
    let mut m = host();
    m.files[0].sources.push(source());
    let mut second = m.files[0].clone();
    second.mod_id = "another".into();
    second.path = "mods/other.jar".into();
    second.hashes.sha512 = "7".repeat(128);
    m.files.push(second);
    for state_a in [
        None,
        Some(State::Active),
        Some(State::Disabled),
        Some(State::Trash),
    ] {
        for state_b in [
            None,
            Some(State::Active),
            Some(State::Disabled),
            Some(State::Trash),
        ] {
            for mask in 0..16 {
                let mut guest = Vec::new();
                if let Some(state) = state_a {
                    guest.push(local(&m.files[0], state));
                }
                if let Some(state) = state_b {
                    guest.push(local(&m.files[3], state));
                }
                if mask & 1 != 0 {
                    guest.push(extra("testbase", Side::Unknown, '5'));
                }
                if mask & 2 != 0 {
                    guest.push(extra("banned", Side::Client, 'd'));
                }
                if mask & 4 != 0 {
                    guest.push(extra("unknown", Side::Unknown, '6'));
                }
                m.policy.extra_mods = if mask & 8 != 0 {
                    "strict"
                } else {
                    "warn-unless-client-only"
                }
                .into();
                let p = plan(&m, &guest);
                assert!(p.can_fix || p.allowed);
                for i in p.items {
                    match i.action.as_str() {
                        "quarantine" => guest[i.local.unwrap()].state = State::Trash,
                        "enable" | "restore" => guest[i.local.unwrap()].state = State::Active,
                        "download" => guest.push(local(&m.files[i.target.unwrap()], State::Active)),
                        "none" => (),
                        other => panic!("unexpected action {other}"),
                    }
                }
                let after = plan(&m, &guest);
                assert!(after.allowed && !after.can_fix);
                assert_eq!(after.download_bytes, 0);
                assert_eq!(after, plan(&m, &guest));
            }
        }
    }
}

#[test]
fn warm_inventory_three_hundred_files() {
    let mut m = host();
    let template = m.files.remove(0);
    let mut files = vec![];
    m.files.clear();
    m.forbidden.clear();
    for n in 0..300 {
        let mut f = template.clone();
        f.path = format!("mods/mod{n}.jar");
        f.mod_id = format!("mod{n}");
        f.hashes.sha512 = format!("{n:0128x}");
        f.sources.push(source());
        files.push(local(&f, State::Active));
        m.files.push(f);
    }
    let start = std::time::Instant::now();
    for _ in 0..10 {
        assert!(plan(&m, &files).allowed);
    }
    eprintln!(
        "300 indexed archives, mean pure diff: {:?}",
        start.elapsed() / 10
    );
}
