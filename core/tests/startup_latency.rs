//! Local timings only. Uses real startup and profile APIs, no game or network.
//! Run with cargo test -p bh_core --test startup_latency -- --ignored --nocapture
use bh_core::{
    manager::{Boot, Manager},
    profiles::Op,
};
use std::time::{Duration, Instant};

fn report(label: &str, data: &mut [Duration]) {
    data.sort_unstable();
    println!(
        "{label} ({} samples): median {:.2?}, p95 {:.2?}, max {:.2?}",
        data.len(),
        data[data.len() / 2],
        data[(data.len() * 95).div_ceil(100) - 1],
        data.last().unwrap()
    );
}

#[test]
#[ignore = "opt-in local timings with an isolated development tree"]
fn open_and_refresh() {
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("BlockHarbor-Dev4");
    let new = Instant::now();
    let Boot::Open(m, None) = Manager::desktop(data.clone()).unwrap() else {
        panic!("unexpected updater state")
    };
    let initial = m.library(None).unwrap();
    println!("Blank profile, core + library: {:.2?}", new.elapsed());
    for i in initial.profiles.len()..20 {
        m.library(Some(Op::Create {
            optimize: true,
            name: format!("Build {i}"),
            version: "1.20.1".into(),
            loader: "forge".into(),
            loader_version: None,
        }))
        .unwrap();
    }
    drop(m);
    let (mut boot, mut read, mut write) = (vec![], vec![], vec![]);
    for i in 0..40 {
        let start = Instant::now();
        let Boot::Open(m, None) = Manager::desktop(data.clone()).unwrap() else {
            panic!("unexpected updater state")
        };
        boot.push(start.elapsed());
        let start = Instant::now();
        let library = m.library(None).unwrap();
        read.push(start.elapsed());
        assert_eq!(library.profiles.len(), 20);
        let id = library.active;
        let change = i % 2 == 0;
        let start = Instant::now();
        let updated = m
            .library(Some(Op::Favorite {
                id: id.clone(),
                favorite: change,
            }))
            .unwrap();
        write.push(start.elapsed());
        assert_eq!(updated.active, id);
        assert_eq!(
            updated
                .profiles
                .iter()
                .find(|p| p.profile.id == id)
                .unwrap()
                .profile
                .favorite,
            change
        );
    }
    report("Rust services, 20 profiles", &mut boot);
    report("UI state, 20 profiles", &mut read);
    report("Favorite write + UI state, 20 profiles", &mut write);
}
