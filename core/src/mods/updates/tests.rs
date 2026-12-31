use super::*;
use crate::{
    manager::Manager,
    mods::{api::ModFile, jar::Meta, Op, Session},
    profiles, NetworkMode,
};
use std::{
    fs,
    io::Write,
    path::Path,
    sync::{atomic::AtomicBool, Arc},
};

fn profile() -> Profile {
    Profile {
        id: "a".repeat(32),
        name: "Profile".into(),
        version: "1.20.1".into(),
        loader: "fabric".into(),
        loader_version: None,
        favorite: false,
    }
}
fn version(project: &str, new: bool) -> Version {
    let id = format!("{project}{}", if new { "New" } else { "Old" });
    let filename = format!("{id}.jar");
    Version {
        id: id.clone(),
        project_id: project.into(),
        version_number: if new { "1.10" } else { "1.9" }.into(),
        name: project.into(),
        version_type: "release".into(),
        date_published: if new {
            "2024-08-03T11:00:00Z"
        } else {
            "2024-08-03T12:00:00+02:00"
        }
        .into(),
        game_versions: vec!["1.20.1".into()],
        loaders: vec!["fabric".into()],
        files: vec![ModFile {
            url: format!("https://cdn.modrinth.com/data/{project}/versions/{id}/{filename}"),
            filename,
            sha512: if new { "b" } else { "a" }.repeat(128),
            size: 30,
            primary: true,
        }],
        ..Default::default()
    }
}
fn entry(id: &str) -> Entry {
    let v = version(id, false);
    Entry {
        file: format!("Переименованный {id}.jar"),
        size: 30,
        sha: v.files[0].sha512.clone(),
        meta: vec![Meta {
            id: id.into(),
            name: id.into(),
            loader: "fabric".into(),
            ..Default::default()
        }],
        error: None,
        icon: None,
        origin: Some(v),
    }
}
#[test]
fn newer_requires_a_later_instant_and_no_identifiable_downgrade() {
    let p = profile();
    let old = version("tool", false);
    let next = version("tool", true);
    let compare = |v: &Version| newer(&old, v, &p, Channel::Release);
    assert_eq!(compare(&next), Ok(true));
    assert_eq!(compare(&old), Ok(false));
    let mut bad = next.clone();
    bad.date_published = "2024-08-03T10:00:00Z".into();
    assert_eq!(compare(&bad), Err(UNCERTAIN));
    bad.date_published = "not-a-date".into();
    assert_eq!(compare(&bad), Err(UNCERTAIN));
    bad.date_published = "2024-08-03T09:00:00Z".into();
    assert_eq!(compare(&bad), Ok(false));
    let mut bad = next.clone();
    bad.version_number = "v1.8.9".into();
    assert_eq!(compare(&bad), Err(UNCERTAIN));
    bad.version_number = "1.9".into();
    assert_eq!(compare(&bad), Err(UNCERTAIN));
    bad.version_number = "2025a".into();
    assert_eq!(compare(&bad), Ok(true));
    bad.files[0].sha512 = old.files[0].sha512.clone();
    assert_eq!(compare(&bad), Ok(false));
}

#[test]
fn channel_game_loader_origin_and_primary_are_enforced_locally() {
    let p = profile();
    let old = version("tool", false);
    let next = version("tool", true);
    let mut candidate = next.clone();
    candidate.version_type = "beta".into();
    assert_eq!(newer(&old, &candidate, &p, Channel::Release), Err(MISSING));
    assert_eq!(newer(&old, &candidate, &p, Channel::Beta), Ok(true));
    candidate.version_type = "alpha".into();
    assert_eq!(newer(&old, &candidate, &p, Channel::Beta), Err(MISSING));
    assert_eq!(newer(&old, &candidate, &p, Channel::Alpha), Ok(true));
    for edit in 0..5 {
        let mut bad = next.clone();
        match edit {
            0 => bad.project_id = "unrelated".into(),
            1 => bad.game_versions = vec!["1.21".into()],
            2 => bad.loaders = vec!["forge".into()],
            3 => bad.files[0].url = "https://invalid.example/file.jar".into(),
            _ => bad.files.push(bad.files[0].clone()),
        }
        assert!(newer(&old, &bad, &p, Channel::Beta).is_err());
    }
}

#[test]
fn skip_duplicate_ids_or_projects_unverified_artifacts_and_unrecognised_files() {
    let p = profile();
    let target = entry("first");
    let mut duplicate = entry("second");
    duplicate.meta[0].id = "first".into();
    let mut same_project = entry("third");
    same_project.origin = target.origin.clone();
    let mut unknown = entry("unknown");
    unknown.origin = None;
    let mut alternate = entry("alternate");
    alternate.origin.as_mut().unwrap().files[0].sha512 = "d".repeat(128);
    let mut disabled = target.clone();
    disabled.file.push_str(".disabled");
    let (offer, r) = build(
        &p,
        Snapshot::new(),
        &[
            target,
            duplicate,
            same_project,
            unknown,
            alternate,
            disabled,
        ],
        HashMap::new(),
        Channel::Release,
    );
    assert!(offer.is_none());
    assert_eq!(r["checked"], 5);
    assert_eq!(r["disabled"], 1);
    assert_eq!(r["current"], 0);
    for i in 0..3 {
        assert_eq!(r["skipped"][i]["code"], "duplicate")
    }
    assert_eq!(r["skipped"][3]["code"], "unknown");
    assert_eq!(r["skipped"][4]["code"], "ambiguous");
}
#[test]
fn an_offer_binds_the_original_hash_profile_timestamp_and_release() {
    let p = profile();
    let mut entries = vec![entry("first")];
    let releases = HashMap::from([(entries[0].sha.clone(), version("first", true))]);
    let snapshot = Snapshot::new();
    let (offer, r) = build(&p, snapshot.clone(), &entries, releases, Channel::Release);
    let mut offer = offer.unwrap();
    let files = vec![entries[0].file.clone()];
    let token = r["token"].as_str().unwrap();
    let select = |s: &Offer, p: &Profile, snap: &Snapshot, entries: &[Entry]| {
        s.select(p, token, snap, entries, files.clone())
    };
    assert_eq!(
        select(&offer, &p, &snapshot, &entries).unwrap()[0].id,
        "firstNew"
    );
    assert!(offer
        .select(&p, "forged", &snapshot, &entries, files.clone())
        .is_err());
    assert!(offer
        .select(&p, token, &snapshot, &entries, vec![files[0].clone(); 2])
        .is_err());
    let mut other = p.clone();
    other.loader_version = Some("changed".into());
    assert!(select(&offer, &other, &snapshot, &entries).is_err());
    assert!(select(
        &offer,
        &p,
        &Snapshot::from([("added".into(), "new".into())]),
        &entries
    )
    .is_err());
    entries[0].sha = "f".repeat(128);
    assert!(select(&offer, &p, &snapshot, &entries).is_err());
    entries[0] = entry("first");
    offer.expires = Instant::now();
    assert!(select(&offer, &p, &snapshot, &entries).is_err());
    for key in ["sha512", "url", "https://", "dependencies"] {
        assert!(!r.to_string().contains(key))
    }
}

fn write_jar(path: &Path, id: &str, label: &str) {
    let mut zip = zip::ZipWriter::new(fs::File::create(path).unwrap());
    zip.start_file("fabric.mod.json", zip::write::SimpleFileOptions::default())
        .unwrap();
    zip.write_all(
        json!({"schemaVersion":1,"id":id,"version":label,"name":"Test"})
            .to_string()
            .as_bytes(),
    )
    .unwrap();
    zip.finish().unwrap();
}

fn reuse_disabled(new_id: &str, channel: Channel) {
    exercise_update(new_id, channel, false);
}

#[test]
fn unsafe_world_aborts_update_before_any_live_mod_move() {
    exercise_update("tool", Channel::Release, true);
}

fn exercise_update(new_id: &str, channel: Channel, unsafe_world: bool) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let manager = Manager::open(data.clone()).unwrap();
    let id = manager
        .library(Some(profiles::Op::Create {
            optimize: true,
            name: "Test".into(),
            version: "1.20.1".into(),
            loader: "fabric".into(),
            loader_version: None,
        }))
        .unwrap()
        .active;
    let p = profiles::get(&data, &id).unwrap();
    let root = data.join("instances").join(&id);
    let mods = root.join("mods");
    let old = mods.join("ручное имя.jar");
    let new = mods.join("next.jar.disabled");
    write_jar(&old, "tool", "1.9");
    write_jar(&new, new_id, "1.10");
    let work = Work {
        history: Default::default(),
        root,
        p: &p,
        data: &data,
        mode: NetworkMode::Auto,
        stop: Arc::new(AtomicBool::new(false)),
        stage: &|_, _, _| {},
    };
    let mut cache = Cache::open(&data).unwrap();
    let make = |path: &Path, new: bool| {
        let mut v = version("tool", new);
        v.files[0].sha512 = scan::digest(path, &work.stop).unwrap();
        v.files[0].size = fs::metadata(path).unwrap().len();
        v
    };
    let a = make(&old, false);
    let mut b = make(&new, true);
    b.version_type = channel.kinds().last().unwrap().to_string();
    cache.remember(&a.files[0].sha512, &a).unwrap();
    let (snapshot, entries) = cache.scan(&work.root, &p, &work.stop).unwrap();
    let (offer, r) = build(
        &p,
        snapshot,
        &entries,
        HashMap::from([(a.files[0].sha512.clone(), b.clone())]),
        channel,
    );
    let mut session = Session {
        offer,
        ..Default::default()
    };
    let world = work.root.join("saves/Before");
    fs::create_dir_all(&world).unwrap();
    fs::write(world.join("level.dat"), b"old world").unwrap();
    let copies = || manager.worlds(&id, crate::worlds::Op::List {}).unwrap()["backups"].clone();
    let plan = work.execute_session(
        Op::PlanUpdates {
            token: r["token"].as_str().unwrap().into(),
            files: vec!["ручное имя.jar".into()],
        },
        &mut session,
    );
    assert!(old.exists() && new.exists());
    assert_eq!(copies(), json!([]));
    if new_id != "tool" {
        assert!(plan.unwrap_err().contains("идентификатор"));
        assert!(session.preview.is_none());
        return;
    }
    let plan = plan.unwrap();
    assert_eq!(plan["updates"][0]["to"], "next.jar");
    if unsafe_world {
        fs::hard_link(world.join("level.dat"), world.join("alias")).unwrap();
        let result = work.execute_session(
            Op::Confirm {
                token: plan["token"].as_str().unwrap().into(),
            },
            &mut session,
        );
        assert!(result.is_err());
        assert!(session.preview.is_none());
        assert!(!mods.join("next.jar").exists());
        assert_eq!(scan::digest(&old, &work.stop).unwrap(), a.files[0].sha512);
        assert_eq!(scan::digest(&new, &work.stop).unwrap(), b.files[0].sha512);
        assert_eq!(copies(), json!([]));
        return;
    }
    let list = work
        .execute_session(
            Op::Confirm {
                token: plan["token"].as_str().unwrap().into(),
            },
            &mut session,
        )
        .unwrap();
    assert!(!old.exists() && !new.exists());
    let archived = copies();
    assert_eq!(archived.as_array().unwrap().len(), 1);
    assert_eq!(archived[0]["kind"], "mods");
    fs::write(world.join("level.dat"), b"new world").unwrap();
    assert_eq!(list["rollback"]["reenabled"], json!(["next.jar"]));
    assert_eq!(
        scan::digest(&mods.join("next.jar"), &work.stop).unwrap(),
        b.files[0].sha512
    );
    work.execute_session(
        Op::Rollback {
            token: list["rollback"]["token"].as_str().unwrap().into(),
        },
        &mut session,
    )
    .unwrap();
    assert_eq!(scan::digest(&old, &work.stop).unwrap(), a.files[0].sha512);
    assert_eq!(scan::digest(&new, &work.stop).unwrap(), b.files[0].sha512);
    assert_eq!(copies(), archived);
    assert_eq!(fs::read(world.join("level.dat")).unwrap(), b"new world");
    manager
        .worlds(
            &id,
            crate::worlds::Op::Restore {
                backup: archived[0]["id"].as_str().unwrap().into(),
            },
        )
        .unwrap();
    assert_eq!(fs::read(world.join("level.dat")).unwrap(), b"old world");
}
#[test]
fn local_disabled_copy_is_reused_and_restored_with_no_download() {
    reuse_disabled("tool", Channel::Release)
}
#[test]
fn opted_in_alpha_reaches_apply_and_rollback() {
    reuse_disabled("tool", Channel::Alpha)
}

#[test]
fn optional_channel_flags_are_per_request() {
    for (request, expected) in [
        (json!({"action":"updates"}), Channel::Release),
        (json!({"action":"updates","beta":true}), Channel::Beta),
        (json!({"action":"updates","alpha":true}), Channel::Alpha),
        (
            json!({"action":"updates","beta":true,"alpha":true}),
            Channel::Alpha,
        ),
    ] {
        let Op::Updates { beta, alpha } = serde_json::from_value::<Op>(request).unwrap() else {
            panic!("expected updates")
        };
        assert_eq!(Channel::from_flags(beta, alpha), expected);
    }
}

#[test]
fn same_project_with_an_unrelated_mod_id_cannot_be_enabled() {
    reuse_disabled("other", Channel::Release)
}
