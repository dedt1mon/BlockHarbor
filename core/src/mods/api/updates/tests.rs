use super::*;
use crate::mods::api::FALLBACK_LIMIT;
use crate::{mods::api::ModFile, NetworkMode};
use serde_json::Value;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use tempfile::tempdir;

const GAME: &str = "1.20.1";
fn fixture(n: usize, month: usize, channel: &str) -> Version {
    let id = format!("v{n}-{month}");
    let filename = format!("private-file-{n}-{month}.jar");
    Version {
        project_id: format!("p{n}"),
        id: id.clone(),
        name: format!("PrivateName {n}"),
        version_number: format!("{month}"),
        version_type: channel.into(),
        date_published: format!("2025-{month:02}-01T00:00:00Z"),
        game_versions: vec![GAME.into()],
        loaders: vec!["fabric".into()],
        files: vec![ModFile {
            filename: filename.clone(),
            size: 123,
            primary: true,
            sha512: format!("{:0128x}", n * 100 + month),
            url: format!("https://cdn.modrinth.com/data/p{n}/versions/{id}/{filename}"),
        }],
        ..Default::default()
    }
}
fn digest(v: &Version) -> String {
    v.files[0].sha512.clone()
}
fn current(count: usize) -> Answers {
    (0..count)
        .map(|i| {
            let v = fixture(i, 2, "release");
            (digest(&v), v)
        })
        .collect()
}
fn no_get(_: &Url, _: Instant) -> Result<Vec<Version>> {
    panic!("unexpected GET")
}

#[test]
fn batches_only_use_sha512_and_public_filters() {
    let installed = current(201);
    let mut sizes = Vec::new();
    let offered=lookup(&installed,GAME,"fabric",Channel::Release,|url,body|{
        assert_eq!(url.as_str(),"https://api.modrinth.com/v2/version_files/update");
        let body:Value=serde_json::from_str(body).unwrap();
        let hashes:Vec<String>=serde_json::from_value(body["hashes"].clone()).unwrap();
        sizes.push(hashes.len());
        assert_eq!(body,json!({"hashes":hashes,"algorithm":"sha512","loaders":["fabric"],"game_versions":[GAME],"version_types":["release"]}));
        Ok(hashes.into_iter().map(|hash|{
            let installed=&installed[&hash];
            let n=installed.project_id[1..].parse().unwrap();
            (hash,fixture(n,3,"release"))
        }).collect())
    },no_get).unwrap();
    assert_eq!(sizes, [100, 100, 1]);
    assert_eq!(offered.len(), 201);
    for (hash, v) in offered {
        assert_ne!(digest(&v), hash);
        assert!(newer(&v, &installed[&hash]));
    }
}

#[test]
fn stable_preferred_beta_only_after_consent_and_no_fresh_release() {
    let installed = current(3);
    let hash = |n| digest(&fixture(n, 2, "release"));
    for beta in [true, false] {
        let mut calls = 0;
        let offered = lookup(
            &installed,
            GAME,
            "fabric",
            Channel::from_flags(beta, false),
            |_, body| {
                calls += 1;
                let body: Value = serde_json::from_str(body).unwrap();
                if calls == 1 {
                    assert_eq!(body["version_types"], json!(["release"]));
                    return Ok(HashMap::from([
                        (hash(0), fixture(0, 3, "release")),
                        (hash(1), fixture(1, 2, "release")),
                    ]));
                }
                assert!(beta);
                assert_eq!(body["hashes"], json!([hash(1), hash(2)]));
                assert_eq!(body["version_types"], json!(["beta"]));
                Ok(HashMap::from([
                    (hash(1), fixture(1, 5, "beta")),
                    (hash(2), fixture(2, 5, "beta")),
                ]))
            },
            no_get,
        )
        .unwrap();
        assert_eq!(calls, if beta { 2 } else { 1 });
        assert_eq!(offered[&hash(0)].id, "v0-3");
        assert_eq!(
            offered[&hash(1)].version_type,
            if beta { "beta" } else { "release" }
        );
        assert_eq!(offered.contains_key(&hash(2)), beta);
    }
}

#[test]
fn removed_loader_is_rejected_before_network() {
    assert!(lookup(
        &current(2),
        GAME,
        "quilt",
        Channel::Release,
        |_, _| panic!("unexpected request"),
        no_get
    )
    .is_err());
}

#[test]
fn ignored_filters_cannot_offer_an_alpha_or_wrong_target() {
    let installed = current(1);
    let hash = installed.keys().next().unwrap();
    for beta in [true, false] {
        let offered = lookup(
            &installed,
            GAME,
            "fabric",
            Channel::from_flags(beta, false),
            |_, _| Ok(HashMap::from([(hash.clone(), fixture(0, 10, "alpha"))])),
            |url, _| {
                assert_eq!(url, &versions_url("p0", GAME, &["fabric"]).unwrap());
                let mut wrong_loader = fixture(0, 9, "release");
                wrong_loader.loaders = vec!["forge".into()];
                let mut wrong_game = fixture(0, 8, "release");
                wrong_game.game_versions = vec!["1.21".into()];
                let mut unsafe_cdn = fixture(0, 7, "release");
                unsafe_cdn.files[0].url = "https://invalid.example/data/unsafe.jar".into();
                Ok(vec![
                    wrong_loader,
                    wrong_game,
                    unsafe_cdn,
                    fixture(0, 10, "alpha"),
                    fixture(0, 3, "beta"),
                    fixture(0, 2, "release"),
                ])
            },
        )
        .unwrap();
        assert_eq!(offered[hash].id, if beta { "v0-3" } else { "v0-2" });
    }
}
#[test]
fn blocked_post_is_bounded_and_fails_closed_for_rate_limits() {
    for (status, loader) in [(403, "fabric"), (405, "fabric"), (501, "fabric")] {
        let mut count = 0;
        let mut deadline = None;
        let offered = lookup(
            &current(48),
            GAME,
            loader,
            Channel::Release,
            |_, _| Err(Problem::Status(status)),
            |url, until| {
                if let Some(first) = deadline {
                    assert_eq!(first, until)
                }
                deadline = Some(until);
                count += 1;
                let id = url.path_segments().unwrap().nth(2).unwrap();
                assert_eq!(url, &versions_url(id, GAME, &[loader]).unwrap());
                Ok(vec![fixture(id[1..].parse().unwrap(), 3, "release")])
            },
        )
        .unwrap();
        assert_eq!(count, 48);
        assert_eq!(offered.len(), 48);
    }
    assert_eq!(
        lookup(
            &current(65),
            GAME,
            "fabric",
            Channel::Release,
            |_, _| Err(Problem::Status(403)),
            no_get
        )
        .unwrap_err(),
        FALLBACK_LIMIT
    );
    assert!(lookup(
        &current(1),
        GAME,
        "fabric",
        Channel::Release,
        |_, _| Err(Problem::Status(429)),
        no_get
    )
    .is_err());
}
#[test]
fn foreign_keys_mismatched_projects_and_forged_current_mapping_fail() {
    let mut installed = current(1);
    let hash = digest(&fixture(0, 2, "release"));
    for (key, n) in [("f".repeat(128), 0), (hash.clone(), 1)] {
        assert!(lookup(
            &installed,
            GAME,
            "fabric",
            Channel::Release,
            |_, _| Ok(HashMap::from([(key.clone(), fixture(n, 3, "release"))])),
            no_get
        )
        .is_err());
    }
    installed.insert(hash, fixture(1, 2, "release"));
    assert!(lookup(
        &installed,
        GAME,
        "fabric",
        Channel::Release,
        |_, _| panic!("invalid source sent"),
        no_get
    )
    .is_err());
}

#[test]
fn update_check_ignores_cached_project_versions_and_honors_cancel() {
    let dir = tempdir().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let mut api = Api::new(dir.path(), NetworkMode::Auto, stop.clone()).unwrap();
    api.http.offline = true;
    let url = versions_url("p0", GAME, &["fabric"]).unwrap();
    api.cache
        .store(url.as_str(), &vec![fixture(0, 3, "release")]);
    assert_eq!(api.versions("p0", GAME, "fabric").unwrap().len(), 1);
    assert_eq!(
        api.updates(&current(1), GAME, "fabric", Channel::Release)
            .unwrap_err(),
        "offline"
    );
    assert!(api
        .updates(&Answers::new(), GAME, "fabric", Channel::Release)
        .unwrap()
        .is_empty());
    assert!(api
        .updates(&Answers::new(), GAME, "vanilla", Channel::Release)
        .is_err());
    stop.store(true, Ordering::Release);
    assert!(api
        .updates(&Answers::new(), GAME, "fabric", Channel::Release)
        .is_err());
}

#[test]
#[ignore = "uses the official Modrinth API with a public Sodium file digest"]
fn live_sodium_update_is_bound_to_the_old_hash() {
    let dir = tempdir().unwrap();
    let api = Api::new(
        dir.path(),
        NetworkMode::Auto,
        Arc::new(AtomicBool::new(false)),
    )
    .unwrap();
    let sha="e6906b77e709c17bfe445d065353010853cad58a65252f70f9e7e06113156f21c85e91a71e5ccebb4ea0f0168280737bb12ae407e115a9f1df3b5e8d21b87ec5".to_string();
    let known = api.hashes(std::slice::from_ref(&sha)).unwrap();
    assert_eq!(known[&sha].id, "ryOMVRuG");
    let rows = api
        .updates(&known, GAME, "fabric", Channel::Release)
        .unwrap();
    let next = &rows[&sha];
    assert!(newer(next, &known[&sha]));
    assert_eq!(next.project_id, "AANobbMI");
    assert_eq!(next.version_type, "release");
    assert!(!next.files.iter().any(|f| f.sha512 == sha));
    assert_eq!(
        api.hashes(std::slice::from_ref(&sha)).unwrap()[&sha].id,
        "ryOMVRuG"
    );
    let jobs = [&known[&sha], next].map(|v| {
        (
            resolve::primary(v).unwrap().clone(),
            dir.path().join(format!("{}.part", v.id)),
        )
    });
    api.download_batch(&jobs, &|_, _, _| {}).unwrap();
    use sha2::{Digest, Sha512};
    for (file, path) in jobs {
        let bytes = std::fs::read(path).unwrap();
        assert_eq!(bytes.len() as u64, file.size);
        assert_eq!(hex::encode(Sha512::digest(bytes)), file.sha512);
    }
    println!(
        "Modrinth SHA-512 update {} -> {}",
        known[&sha].version_number, next.version_number
    );
}

#[test]
fn batches_bound_workers_and_publish_progress_on_owner_even_for_short_tail() {
    use std::{cell::RefCell, sync::Mutex};
    let owner = thread::current().id();
    let progress = RefCell::new(Vec::new());
    let completed = Mutex::new(Vec::new());
    run_batch(
        &(0..10).collect::<Vec<_>>(),
        &|_, done, total| {
            assert_eq!(thread::current().id(), owner);
            assert_eq!(total, 10);
            let mut batch = completed.lock().unwrap();
            batch.sort_unstable();
            assert_eq!(*batch, (0..done).collect::<Vec<_>>());
            progress.borrow_mut().push(done);
        },
        |&id| {
            assert_ne!(thread::current().id(), owner);
            completed.lock().unwrap().push(id);
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(*progress.borrow(), [0, 4, 8, 10]);
}
#[test]
fn batch_error_joins_siblings_and_never_starts_the_next_group() {
    use std::sync::Mutex;
    let completed = Mutex::new(Vec::new());
    let report = run_batch(
        &[0, 1, 2, 3, 4, 5],
        &|_, done, _| assert_eq!(done, 0),
        |&id| {
            if id == 0 {
                return Err("bad digest".into());
            }
            thread::sleep(std::time::Duration::from_millis(5));
            completed.lock().unwrap().push(id);
            Ok(())
        },
    );
    assert_eq!(report.unwrap_err(), "bad digest");
    let mut ids = completed.into_inner().unwrap();
    ids.sort_unstable();
    assert_eq!(ids, [1, 2, 3]);
}
#[test]
fn staged_batch_preflights_every_url_and_destination_before_starting_any_io() {
    let dir = tempdir().unwrap();
    let stop = Arc::new(AtomicBool::new(false));
    let mut api = Api::new(dir.path(), NetworkMode::Auto, stop.clone()).unwrap();
    api.http.offline = true;
    let file = fixture(0, 1, "release").files.remove(0);
    let path = dir.path().join("a.part");
    let mut jobs = vec![(file.clone(), path.clone()), (file, path.clone())];
    let no_progress = |_: &str, _: u64, _: u64| panic!("download began before validation");
    assert!(api.download_batch(&jobs, &no_progress).is_err());
    jobs[1].1 = dir.path().join("b.part");
    jobs[1].0.url = "https://invalid.example/data/unsafe.jar".into();
    assert!(api.download_batch(&jobs, &no_progress).is_err());
    jobs.pop();
    std::fs::write(&path, b"unchanged").unwrap();
    assert!(api.download_batch(&jobs, &no_progress).is_err());
    assert_eq!(std::fs::read(&path).unwrap(), b"unchanged");
    std::fs::remove_file(&path).unwrap();
    assert_eq!(
        api.download_batch(&jobs, &|_, _, _| {}).unwrap_err(),
        "offline"
    );
    assert!(!path.exists());
    assert!(!stop.load(Ordering::Acquire));
    stop.store(true, Ordering::Release);
    assert!(api.download_batch(&jobs, &no_progress).is_err());
}

#[test]
fn updates_recheck_asset_identity_and_conflicting_requirements_across_loaders() {
    for loader in ["forge", "neoforge", "fabric"] {
        let release = |month| {
            let mut row = fixture(0, month, "release");
            row.loaders = vec![loader.to_owned()];
            row
        };
        let old = release(1);
        let hash = digest(&old);
        let known = HashMap::from([(hash.clone(), old)]);
        let mut wrong = release(4);
        wrong.files[0].url = wrong.files[0].url.replace("/p0/", "/p1/");
        let mut conflict = release(3);
        conflict.dependencies = ["required", "incompatible"]
            .map(|kind| crate::mods::api::Dependency {
                project_id: Some("Library".into()),
                version_id: None,
                dependency_type: kind.into(),
            })
            .to_vec();
        let offered = lookup(
            &known,
            GAME,
            loader,
            Channel::Release,
            |_, _| Ok(HashMap::from([(hash.clone(), wrong.clone())])),
            |_, _| Ok(vec![wrong.clone(), conflict.clone(), release(2)]),
        )
        .unwrap();
        assert_eq!(offered[&hash].id, "v0-2");
    }
}

#[test]
fn alpha_queries_only_remaining_hashes_and_validates_fallback_metadata() {
    let installed = current(3);
    let hash = |n| digest(&fixture(n, 2, "release"));
    let channel = Channel::from_flags(false, true);
    let mut calls = 0;
    let offered = lookup(
        &installed,
        GAME,
        "fabric",
        channel,
        |_, body| {
            let request: Value = serde_json::from_str(body).unwrap();
            let kind = channel.kinds()[calls];
            assert_eq!(request["version_types"], json!([kind]));
            assert_eq!(
                request["hashes"],
                json!((calls..3).map(hash).collect::<Vec<_>>())
            );
            let result = HashMap::from([(hash(calls), fixture(calls, 3, kind))]);
            calls += 1;
            Ok(result)
        },
        no_get,
    )
    .unwrap();
    assert_eq!(calls, 3);
    for (i, kind) in channel.kinds().iter().enumerate() {
        assert_eq!(offered[&hash(i)].version_type, *kind);
    }
    let known = current(1);
    let mut foreign = fixture(0, 10, "alpha");
    foreign.loaders = vec!["forge".into()];
    let found = lookup(
        &known,
        GAME,
        "fabric",
        channel,
        |_, _| Err(Problem::Status(405)),
        |_, _| Ok(vec![foreign.clone(), fixture(0, 6, "alpha")]),
    )
    .unwrap();
    assert_eq!(found[&hash(0)].id, "v0-6");
}

#[test]
fn publisher_hash_absent_from_modrinth_still_checks_shared_project() {
    let row = crate::mods::api::authors::versions("TQTTVgYE", "1.18", "fabric").remove(0);
    let sha = row.files[0].sha512.clone();
    let current = Answers::from([(sha.clone(), row.clone())]);
    let mut requests = 0;
    let found = lookup(&current, "1.18", "fabric", Channel::Release,
        |_, _| Ok(Answers::new()),
        |url, _| {
            requests += 1;
            assert!(url.path().ends_with("/project/TQTTVgYE/version"));
            Ok(vec![])
        },
    ).unwrap();
    assert_eq!(requests, 1);
    assert_eq!(found[&sha].id, row.id);
}
