use super::*;
use crate::manager::{Boot, Manager};
use base64::{engine::general_purpose::STANDARD, Engine};
use std::fs;

const TEST_KEY: &str = include_str!("fixture.pub");
thread_local! {
    pub(super) static TRIAL: std::cell::Cell<Option<&'static str>> = const { std::cell::Cell::new(None) };
}
fn example() -> Vec<u8> {
    STANDARD.decode(include_str!("fixture.b64").trim()).unwrap()
}

// Reuse the repository's two signed, inert payloads (archive + inventory).
// The only thing executed is the launcher code under test. Switching test
// identities models the base/child boundary on this thread and nowhere else.
const BASE: &str = "4.0.0-alpha.14";
const CHILD: &str = "4.0.0-alpha.14.1";
pub(super) fn uses_fixture_key() -> bool {
    matches!(TRIAL.get(), Some(BASE | CHILD))
}
pub(super) fn trial<T>(version: &'static str, work: impl FnOnce() -> T) -> T {
    struct Reset(Option<&'static str>);
    impl Drop for Reset {
        fn drop(&mut self) {
            TRIAL.set(self.0);
        }
    }
    let _reset = Reset(TRIAL.replace(Some(version)));
    work()
}

#[test]
fn release_history_is_numeric_unique_stable_and_excludes_pending() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("updates");
    let slot = |version: &str, digit: &str| Slot {
        version: version.into(),
        id: Some(digit.repeat(64)),
    };
    let mut ledger = Ledger::new("4.1.1");
    ledger.active = slot("4.1.13", "a");
    ledger.previous = Some(slot("4.1.8", "b"));
    ledger.record_update(slot("4.1.14", "c"));
    let archived = [
        "4.1.10", "4.1.10", "4.1.2", "4.1.8", "4.1.14", "4.1.15",
        "4.1.11-alpha.1", "4.1.9+dev", "3.1.0", "ignored",
    ].map(String::from);
    assert_eq!(
        ledger.history(&archived),
        ["4.1.13", "4.1.10", "4.1.8", "4.1.2", "4.1.1"]
    );
    ledger.save(&root).unwrap();
    let path = root.join("state-400-v1.json");
    let original = fs::read(&path).unwrap();
    trial("4.1.13", || {
        let mut runtime = Runtime::default();
        let reply = runtime.run(temp.path(), Op::Status {}, None).unwrap();
        assert_eq!(reply["history"], json!(["4.1.13", "4.1.8", "4.1.1"]));
        assert_eq!(reply["pending"]["version"], "4.1.14");
        assert_eq!(fs::read(path).unwrap(), original);
    });
}

#[test]
fn release_history_validates_signed_metadata_and_skips_redirects() {
    trial(BASE, || {
        let temp = tempfile::tempdir().unwrap();
        let versions = temp.path().join("versions");
        let bundle = Bundle::authenticated(&example()).unwrap();
        let slot = bundle.install(&versions).unwrap();
        let scan = || package::archived_versions(&versions);
        assert_eq!(scan(), [CHILD]);
        let outside = temp.path().join("other");
        fs::rename(&slot, &outside).unwrap();
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(&outside, &slot).unwrap();
            assert!(scan().is_empty());
            fs::remove_file(&slot).unwrap();
        }
        let wrong = versions.join("0".repeat(64));
        fs::rename(&outside, &wrong).unwrap();
        assert!(scan().is_empty());
        fs::rename(wrong, &slot).unwrap();
        let signature = slot.join("release.json.sig");
        #[cfg(unix)]
        {
            let redirected = temp.path().join("other.sig");
            fs::rename(&signature, &redirected).unwrap();
            std::os::unix::fs::symlink(&redirected, &signature).unwrap();
            assert!(scan().is_empty());
            fs::remove_file(&signature).unwrap();
        }
        fs::write(signature, b"tampered").unwrap();
        assert!(scan().is_empty());
    });
}

#[test]
#[ignore = "requires two exact signed stable releases"]
fn release_history_from_signed_packages() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path();
    let versions = data.join("updates/versions");
    let stage = |key| {
        let path = PathBuf::from(std::env::var_os(key).unwrap());
        let bundle = Bundle::from_path(&path).unwrap();
        let slot = bundle.install(&versions).unwrap();
        (bundle.version, slot)
    };
    let (old, prior_slot) = stage("BH_RESTART_PREVIOUS");
    let (new, _) = stage("BH_SETUP_FIXTURE");
    assert_eq!(new, CURRENT);
    assert!(newer(CURRENT, &old));
    // A reinstall resets the active/previous journal pair but retains
    // downloaded slots. Only signed metadata is needed to recover them.
    let mut runtime = Runtime::default();
    let status = runtime.run(data, Op::Status {}, None).unwrap();
    assert_eq!(status["history"], json!([new, old]));
    assert!(status["previous"].is_null());
    fs::remove_file(prior_slot.join("release.json.sig")).unwrap();
    let toggle = Op::Settings { channel: Channel::Development, automatic: false };
    let reply = runtime.run(data, toggle, None).unwrap();
    assert_eq!(reply["history"], status["history"]);
    assert_eq!(reply["automatic"], false);
    let fresh = Runtime::default().run(data, Op::Status {}, None).unwrap();
    assert_eq!(fresh["history"], json!([CURRENT]));
}

#[test]
fn signed_first_run_defers_for_game_then_acknowledges_and_rolls_back() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let root = data.join("updates");
    let inbox = root.join("inbox/development.bhupdate");
    fs::create_dir_all(inbox.parent().unwrap()).unwrap();
    fs::write(&inbox, example()).unwrap();
    assert_eq!(Bundle::from_path(&inbox).err().unwrap(), SIGNATURE);
    let boot = |busy| startup::select(&root, temp.path(), busy).unwrap();
    let state = || Ledger::read(&root).unwrap();
    let slot = trial(BASE, || {
        let journal = root.join("state-400-v1.json");
        assert!(boot(true).is_none());
        assert!(!journal.exists());
        assert!(boot(false).is_none());
        let s = state();
        assert!(matches!(s.notice, Some(Notice::Staged)));
        let target = s.pending.unwrap().target;
        assert_eq!(target.version, CHILD);
        let dir = root.join("versions").join(target.id.unwrap());
        assert_eq!(s.active, Slot::base(BASE));
        assert!(startup::select(&root, &dir, false).is_err());
        assert!(boot(true).is_none());
        assert!(matches!(state().notice, Some(Notice::Deferred)));
        assert_eq!(boot(false), Some(dir.join(package::EXE)));
        assert_eq!(state().attempts, 1);
        assert!(matches!(state().notice, Some(Notice::Applied)));
        trial(CHILD, || {
            assert!(startup::select(&root, &dir, false).unwrap().is_none());
            let mut app = Runtime::default();
            app.run(&data, Op::Ready {}, None).unwrap();
            assert_eq!(state().attempts, 0);
            // Leaving the already installed package in the inbox must not
            // schedule it again or touch the update journal on each poll.
            let old = std::time::UNIX_EPOCH + std::time::Duration::from_secs(1_600_000_000);
            fs::File::options()
                .write(true)
                .open(&journal)
                .unwrap()
                .set_modified(old)
                .unwrap();
            app.check_idle(&data).unwrap();
            assert_eq!(fs::metadata(&journal).unwrap().modified().unwrap(), old);
            assert!(state().pending.is_none());
            let reply = app.run(&data, Op::Rollback {}, None).unwrap();
            assert_eq!(reply["pending"], json!({"version":BASE,"rollback":true}));
            assert_eq!(reply["automatic"], false);
        });
        assert!(boot(false).is_none());
        assert!(matches!(state().notice, Some(Notice::Reverted)));
        assert_eq!(state().active, Slot::base(BASE));
        assert!(boot(false).is_none());
        assert!(state().pending.is_none() && !state().automatic);
        dir
    });
    assert_eq!(running_version(), CURRENT);
    assert_eq!(Bundle::from_path(&inbox).err().unwrap(), SIGNATURE);
    let id = slot.file_name().unwrap().to_str().unwrap();
    assert!(package::check_slot(&slot, CHILD, id).is_err());
}

#[test]
fn signed_slot_recovery_covers_bad_staging_failed_boot_and_modified_child() {
    trial(BASE, || {
        for scenario in ["staged", "extra", "crash", "active"] {
            let temp = tempfile::tempdir().unwrap();
            let root = temp.path().join("updates");
            let inbox = root.join("inbox/development.bhupdate");
            fs::create_dir_all(inbox.parent().unwrap()).unwrap();
            fs::write(&inbox, example()).unwrap();
            let mut app = Runtime::default();
            app.check_idle(temp.path()).unwrap();
            let state = || Ledger::read(&root).unwrap();
            let target = state().pending.unwrap().target;
            let slot = root.join("versions").join(target.id.unwrap());
            let boot = || startup::select(&root, temp.path(), false).unwrap();
            match scenario {
                "staged" => fs::write(slot.join("steam_appid.txt"), b"481").unwrap(),
                "extra" => fs::write(slot.join("extra.dll"), b"extra").unwrap(),
                "crash" => {
                    assert_eq!(boot(), Some(slot.join(package::EXE)));
                    assert_eq!(boot(), Some(slot.join(package::EXE)));
                    assert_eq!(state().attempts, 2);
                }
                "active" => {
                    assert_eq!(boot(), Some(slot.join(package::EXE)));
                    fs::write(slot.join("release.json.sig"), b"bad").unwrap();
                    trial(CHILD, || {
                        assert!(startup::select(&root, &slot, false).is_err())
                    });
                }
                _ => unreachable!(),
            }
            assert!(boot().is_none(), "{scenario}");
            let s = state();
            assert_eq!(s.active, Slot::base(BASE));
            assert!(s.pending.is_none() && !s.automatic && s.attempts == 0);
            if scenario == "crash" {
                assert!(matches!(s.notice, Some(Notice::Recovery)));
            } else {
                assert!(matches!(s.notice, Some(Notice::Invalid)));
            }
        }
    });
}

#[test]
fn signed_candidate_is_rechecked_before_install_and_can_be_cancelled() {
    trial(BASE, || {
        let temp = tempfile::tempdir().unwrap();
        let data = temp.path();
        let file = data.join("test.bhupdate");
        let root = data.join("updates");
        let original = example();
        fs::write(&file, &original).unwrap();
        let mut app = Runtime::default();
        let settings = |channel| Op::Settings {
            channel,
            automatic: true,
        };
        let stage = || Op::Stage {
            hash: package::digest(&original),
        };
        app.run(data, settings(Channel::Beta), None).unwrap();
        assert!(app.run(data, Op::Pick {}, Some(file.clone())).is_err());
        app.run(data, settings(Channel::Development), None).unwrap();
        app.run(data, Op::Pick {}, Some(file.clone())).unwrap();
        fs::write(&file, &original[..original.len() - 1]).unwrap();
        assert!(app.run(data, stage(), None).is_err());
        assert!(!root.join("versions").exists());
        fs::write(&file, &original).unwrap();
        assert_eq!(app.run(data, stage(), None).unwrap_err(), STALE);
        app.run(data, Op::Pick {}, Some(file)).unwrap();
        let staged = app.run(data, stage(), None).unwrap();
        assert_eq!(staged["pending"], json!({"version":CHILD,"rollback":false}));
        assert_eq!(
            app.run(data, settings(Channel::Beta), None).unwrap_err(),
            BUSY
        );
        let cancelled = app.run(data, Op::Cancel {}, None).unwrap();
        assert!(cancelled["pending"].is_null());
        assert_eq!(cancelled["automatic"], false);
        assert!(startup::select(&root, data, false).unwrap().is_none());
        assert_eq!(Ledger::read(&root).unwrap().active, Slot::base(BASE));
    });
}

#[test]
fn newer_base_keeps_the_previous_channel_and_opt_out_but_not_stale_slots() {
    let temp = tempfile::tempdir().unwrap();
    let root = temp.path().join("updates");
    let mut old = Ledger::new("4.0.0-alpha.1");
    old.channel = Channel::Beta;
    old.automatic = false;
    old.active = Slot {
        version: "4.0.0-beta.1".into(),
        id: Some("b".repeat(64)),
    };
    old.previous = Some(Slot::base(&old.base));
    old.attempts = 1;
    old.save(&root).unwrap();
    assert!(startup::select(&root, temp.path(), false)
        .unwrap()
        .is_none());
    let fresh = Ledger::read(&root).unwrap();
    assert_eq!(fresh.active, Slot::base(CURRENT));
    assert_eq!(fresh.channel, Channel::Beta);
    assert!(!fresh.automatic && fresh.previous.is_none() && fresh.attempts == 0);
}

#[test]
fn desktop_boots_once_on_a_clean_database_and_releases_writer_lock() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    for _ in 0..2 {
        let Boot::Open(app, None) = Manager::desktop(data.clone()).unwrap() else {
            panic!("unexpected handoff")
        };
        assert!(Manager::desktop(data.clone()).is_err());
        let reply = app.maintenance(Op::Status {}).unwrap();
        assert_eq!(reply["version"], CURRENT);
        assert_eq!(reply["automatic"], true);
        assert_eq!(reply["online"], true);
        drop(app);
    }
}
#[test]
fn empty_database_before_first_completed_boot_is_recoverable() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    fs::create_dir(&data).unwrap();
    fs::File::create(data.join("settings.sqlite3")).unwrap();
    assert!(matches!(Manager::desktop(data), Ok(Boot::Open(_, None))));
}

#[test]
fn tauri_cli_fixture_uses_separate_trust_anchor_and_binds_the_release() {
    let raw = example();
    let b = Bundle::parse(TEST_KEY, &raw).unwrap();
    assert_eq!(b.version, "4.0.0-alpha.14.1");
    assert_eq!(b.size as usize, raw.len());
    assert_eq!(b.channel, Channel::Development);
    assert_eq!(b.hash, package::digest(&raw));
    assert!(package::hash_ok(&b.id));
    assert_eq!(
        Bundle::parse(include_str!("public.key"), &raw)
            .err()
            .unwrap(),
        SIGNATURE
    );
}
#[test]
fn truncated_envelopes_wrong_signature_lengths_and_tampering_are_rejected() {
    let input = example();
    for n in [0, 1, 7, 8, 11, 12, 16, 128, input.len() - 1] {
        assert!(Bundle::parse(TEST_KEY, &input[..n]).is_err());
    }
    for i in [0, 7, 8, 11, 20, 401, input.len() / 2, input.len() - 1] {
        let mut bad = input.clone();
        bad[i] ^= 7;
        assert!(Bundle::parse(TEST_KEY, &bad).is_err());
    }
    let mut bad = input.clone();
    bad.extend_from_slice(b"trailing");
    assert!(Bundle::parse(TEST_KEY, &bad).is_err());
}
#[test]
fn channel_semver_and_pending_checks_prevent_downgrades() {
    let b = Bundle::parse(TEST_KEY, &example()).unwrap();
    let mut l = Ledger::new("4.0.0-alpha.14");
    l.available(&b).unwrap();
    l.channel = Channel::Beta;
    assert!(l.available(&b).is_err());
    assert!(Channel::Beta.accepts("4.0.0-beta.2"));
    for v in [
        "4.0.0-beta.01",
        "5.0.0-beta.5",
        "4.0.0-beta.1+2",
        "4.0.0",
        "4.0.0-beta.a",
    ] {
        assert!(!Channel::Beta.accepts(v))
    }
    for v in ["4.0.0-alpha.14.1", "4.0.0-alpha.15", "4.0.0-beta.1"] {
        assert_eq!(Ledger::new(v).available(&b).unwrap_err(), NO_NEW);
    }
    assert!(newer("4.0.0-alpha.10", "4.0.0-alpha.9"));
}
#[test]
fn settings_persist_and_picker_only_accepts_native_selections() {
    let dir = tempfile::tempdir().unwrap();
    let d = dir.path();
    let mut r = Runtime::default();
    let st = r
        .run(
            d,
            Op::Settings {
                channel: Channel::Beta,
                automatic: true,
            },
            None,
        )
        .unwrap();
    assert_eq!(st["channel"], "beta");
    assert!(d.join("updates/inbox").is_dir());
    let mut r = Runtime::default();
    assert_eq!(r.run(d, Op::Status {}, None).unwrap()["automatic"], true);
    assert!(r.run(d, Op::Rollback {}, None).is_err());
    assert!(r
        .run(
            d,
            Op::Stage {
                hash: "a".repeat(64)
            },
            None
        )
        .is_err());
    assert!(serde_json::from_value::<Op>(json!({"action":"pick","path":"x"})).is_err());
    assert!(serde_json::from_value::<Op>(
        json!({"action":"settings","channel":"stable","automatic":true})
    )
    .is_err());
    let f = d.join("updates/inbox/beta.bhupdate");
    fs::write(&f, example()).unwrap();
    assert!(r.run(d, Op::Check {}, None).is_err());
    startup::select(&d.join("updates"), d, false).unwrap();
    assert!(Ledger::read(&d.join("updates")).unwrap().pending.is_none());
}
#[test]
fn no_linked_update_or_oversize_allocation() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("large.bhupdate");
    let file = fs::File::create(&path).unwrap();
    file.set_len(81 * 1024 * 1024).unwrap();
    drop(file);
    assert!(Bundle::from_path(&path).is_err());
    fs::write(&path, example()).unwrap();
    let link = dir.path().join("second.bhupdate");
    fs::hard_link(&path, &link).unwrap();
    assert!(package::read(&path, 1 << 20).is_err());
    #[cfg(unix)]
    {
        let symlink = dir.path().join("linked.bhupdate");
        std::os::unix::fs::symlink(&path, &symlink).unwrap();
        assert!(package::read(&symlink, 1 << 20).is_err());
    }
}

// Point BH_UPDATE_FIXTURE at a signed, newer Development package.
// No executable is started. Exercise the real hashes and files in isolation.
#[test]
#[ignore = "runs against a signed follow-up build"]
fn signed_candidate_roundtrip() {
    let path = PathBuf::from(std::env::var_os("BH_UPDATE_FIXTURE").unwrap());
    let b = Bundle::from_path(&path).unwrap();
    let channel = b.channel;
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-4");
    let root = data.join("updates");
    let mut r = Runtime::default();
    r.run(
        &data,
        Op::Settings {
            channel,
            automatic: true,
        },
        None,
    )
    .unwrap();
    let incoming = root.join("inbox").join(channel.file());
    fs::copy(&path, &incoming).unwrap();
    let boot = |busy| startup::select(&root, tmp.path(), busy).unwrap();
    assert!(boot(true).is_none());
    assert!(Ledger::read(&root).unwrap().pending.is_none());
    assert!(boot(false).is_none());
    assert!(Ledger::read(&root).unwrap().pending.is_some());
    assert!(boot(true).is_none());
    let exe = boot(false).unwrap();
    assert_eq!(exe.file_name().unwrap(), package::EXE);
    let version = Ledger::read(&root).unwrap().active.version;
    verify_distribution(exe.parent().unwrap(), &path).unwrap_err(); // running the base
    assert_eq!(
        package::verify(exe.parent().unwrap(), &version).unwrap()["ok"],
        true
    );
    assert_eq!(boot(false), Some(exe.clone()));
    assert!(boot(false).is_none()); // third start, no UI acknowledgement
    let mut s = Ledger::read(&root).unwrap();
    assert_eq!(s.active.version, CURRENT);
    assert!(!s.automatic);
    let view = r.run(&data, Op::Pick {}, Some(incoming.clone())).unwrap();
    let hash = view["available"]["hash"].as_str().unwrap().to_owned();
    r.run(&data, Op::Stage { hash }, None).unwrap();
    assert_eq!(boot(false), Some(exe.clone()));
    s = Ledger::read(&root).unwrap();
    s.attempts = 0;
    s.save(&root).unwrap();
    let file = exe.parent().unwrap().join("steam_appid.txt");
    fs::write(file, b"481").unwrap();
    assert_eq!(
        package::verify(exe.parent().unwrap(), &version).unwrap()["changed"],
        json!(["steam_appid.txt"])
    );
    assert!(boot(false).is_none());
    assert_eq!(Ledger::read(&root).unwrap().active.version, CURRENT);
}

// Run this half against the package matching this build. It verifies the real
// child-slot layout and permission to acknowledge launch and request rollback.
#[test]
#[ignore = "configure BH_UPDATE_FIXTURE and run from the trial source tree"]
fn child_ack_and_rollback() {
    let path = PathBuf::from(std::env::var_os("BH_UPDATE_FIXTURE").unwrap());
    let tmp = tempfile::tempdir().unwrap();
    let data = tmp.path().join("BlockHarbor-4");
    let root = data.join("updates");
    let b = Bundle::from_path(&path).unwrap();
    assert_eq!(b.version, CURRENT);
    let mut l = Ledger::new("4.0.0-alpha.1");
    l.prepare(&root, &b).unwrap();
    l.save(&root).unwrap();
    let child = root.join("versions").join(&b.id);
    assert!(startup::select(&root, &child, false).is_err());
    l.active = l.pending.take().unwrap().target;
    l.previous = Some(Slot::base(&l.base));
    l.attempts = 1;
    l.save(&root).unwrap();
    assert!(startup::select(&root, &child, false).unwrap().is_none());
    verify_distribution(&child, &path).unwrap();
    let mut r = Runtime::default();
    r.run(&data, Op::Ready {}, None).unwrap();
    assert_eq!(Ledger::read(&root).unwrap().attempts, 0);
    let st = r.run(&data, Op::Rollback {}, None).unwrap();
    assert_eq!(
        st["pending"],
        json!({"version":"4.0.0-alpha.1","rollback":true})
    );
    assert_eq!(st["automatic"], false);
    fs::write(child.join("other.dll"), b"extra file").unwrap();
    assert!(startup::select(&root, &child, false).is_err());
    fs::remove_file(child.join("other.dll")).unwrap();
    verify_distribution(&child, &path).unwrap();

    // A reinstall of this same version must not redirect to that older
    // signed copy even if it is valid and marked active in the ledger.
    for busy in [true, false] {
        let mut old = Ledger::new(CURRENT);
        old.active = l.active.clone();
        old.attempts = 1;
        old.channel = Channel::Beta;
        old.automatic = true;
        old.save(&root).unwrap();
        assert!(startup::select(&root, &child, busy).is_err());
        assert!(startup::select(&root, tmp.path(), busy).unwrap().is_none());
        let saved = Ledger::read(&root).unwrap();
        assert_eq!(saved.active, Slot::base(CURRENT));
        assert_eq!(saved.attempts, 0);
        assert!(saved.automatic && saved.channel == Channel::Beta);
    }
}

#[test]
fn four_series_release_versions_remain_bound_to_their_channel_and_major() {
    for version in ["4.0.0", "4.0.1", "4.1.0", "4.10.11"] {
        assert!(Channel::Development.accepts(version), "{version}");
        assert!(!Channel::Beta.accepts(version), "{version}");
    }
    for version in [
        "4", "4.0", "4.0.00", "4.0.1+build", "4.0.1-rc.2",
        "4.0.1-alpha", "4.0.1-alpha.01", "5.0.0",
    ] {
        assert!(!Channel::Development.accepts(version), "{version}");
        assert!(!Channel::Beta.accepts(version), "{version}");
    }
    assert!(Channel::Beta.accepts("4.0.1-beta.1"));
    assert!(!Channel::Development.accepts("4.0.1-beta.1"));
    assert!(!Channel::Beta.accepts("4.0.1-alpha.1"));
    assert!(newer("4.0.0", "4.0.0-beta.1"));
    assert!(newer("4.0.1", "4.0.0"));
    assert!(!newer("4.0.0", "4.0.0"));
    assert!(!newer("4.0.0", "4.0.1"));
    assert!(!newer("4.0.0", "3.1.0"));
    assert!(!newer("5.0.0", "4.0.0"));
    let signed = Bundle::parse(TEST_KEY, &example()).unwrap();
    for version in ["3.1.0", "4.0.0"] {
        assert_eq!(Ledger::new(version).available(&signed).unwrap_err(), NO_NEW);
    }
}

#[test]
fn three_one_is_a_separate_development_line() {
    for version in ["3.1.0", "3.1.1", "3.10.0"] {
        assert!(Channel::Development.accepts(version));
        assert!(!Channel::Beta.accepts(version));
    }
    for version in ["3.0.1", "3.1.0+build", "3.1.1-beta.1", "3.1.1-rc.2"] {
        assert!(!Channel::Development.accepts(version));
    }
    assert!(Channel::Beta.accepts("3.1.1-beta.1"));
    assert!(newer("3.1.1-beta.1", "3.1.0"));
    assert!(!newer("4.0.0-alpha.19", "3.1.0"));
    assert!(!newer("3.1.0", "4.0.0-alpha.19"));
    let tmp = tempfile::tempdir().unwrap();
    let legacy = tmp.path().join("state-v1.json");
    let bytes = serde_json::to_vec(&Ledger::new("4.0.0-alpha.19")).unwrap();
    fs::write(&legacy, &bytes).unwrap();
    let fresh = Ledger::read(tmp.path()).unwrap();
    assert_eq!(fresh.base, CURRENT);
    assert!(fresh.automatic);
    fresh.save(tmp.path()).unwrap();
    assert_eq!(fs::read(legacy).unwrap(), bytes);
}

#[test]
#[ignore = "requires signed production bundle plus prior setup-only fixture"]
fn release_key_validates_distribution_and_update_and_rejects_prior_setup_key() {
    let path = PathBuf::from(std::env::var_os("BH_SETUP_FIXTURE").unwrap());
    let bundle = Bundle::from_path(&path).unwrap();
    assert_eq!(bundle.version, CURRENT);
    let old = PathBuf::from(std::env::var_os("BH_PREVIOUS_SETUP_BUNDLE").unwrap());
    assert_eq!(Bundle::from_path(&old).err().unwrap(), SIGNATURE);
    let dir = tempfile::tempdir().unwrap();
    let staged = stage_setup(dir.path(), &path).unwrap();
    verify_distribution(&staged, &path).unwrap();
    package::check_slot(&staged, CURRENT, &bundle.id).unwrap();
    let mut bytes = fs::read(&path).unwrap();
    *bytes.last_mut().unwrap() ^= 1;
    assert!(Bundle::authenticated(&bytes).is_err());
}

#[test]
#[ignore = "requires two exact signed stable releases"]
fn automatic_restart_checks_every_file_and_recovers_failed_handoff() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let root = data.join("updates");
    let from = |key| Bundle::from_path(&PathBuf::from(std::env::var_os(key).unwrap())).unwrap();
    let old = from("BH_RESTART_PREVIOUS");
    let new = from("BH_SETUP_FIXTURE");
    assert_eq!(old.version, "4.0.8");
    assert_eq!(new.version, CURRENT);
    let runtime = Runtime::default();
    let mut s = Ledger::new("4.0.7");
    s.prepare(&root, &old).unwrap();
    s.save(&root).unwrap();
    trial("4.0.7", || {
        assert!(startup::select(&root, temp.path(), false).unwrap().is_some());
    });
    trial("4.0.8", || {
        Runtime::default().run(&data, Op::Ready {}, None).unwrap();
    });
    s = Ledger::read(&root).unwrap();
    s.prepare(&root, &new).unwrap();
    let target = s.pending.as_ref().unwrap().target.clone();
    let dir = root.join("versions").join(target.id.as_ref().unwrap());
    trial("4.0.8", || {
        let refuse = || assert!(runtime.restart_staged(&data, |_| panic!("invalid launch")).is_err());
        s.save(&root).unwrap();
        refuse(); // picked manually, not automatic
        s.automatic = false;
        s.notice = Some(Notice::Staged);
        s.save(&root).unwrap();
        refuse();
        s.automatic = true;
        s.save(&root).unwrap();
        let file = dir.join("steam_appid.txt");
        let orig = fs::read(&file).unwrap();
        fs::write(&file, b"bad").unwrap();
        refuse();
        fs::write(&file, orig).unwrap();
        let worker = Manager::open(data.clone()).unwrap();
        let read = worker.user_access().unwrap();
        assert!(worker.restart_update(|_| panic!("busy")).is_err());
        drop(read);
        let failure = worker.restart_update(|path| {
            assert_eq!(path, dir);
            assert_eq!(Ledger::read(&root)?.active, target);
            Err("no child".into())
        });
        assert_eq!(failure.unwrap_err(), "no child");
        assert!(Ledger::read(&root).unwrap() == s);
        worker.restart_update(|path| {
            assert_eq!(path, dir);
            Ok(())
        }).unwrap();
        assert!(worker.user_access().is_err());
        assert!(worker.restart_update(|_| panic!("duplicate")).is_err());
    });
    let after = Ledger::read(&root).unwrap();
    assert_eq!(after.active, target);
    assert_eq!(after.attempts, 1);
    assert!(after.pending.is_none());
    assert_eq!(after.previous, Some(s.active));
    assert!(startup::select(&root, &dir, false).unwrap().is_none());
    Runtime::default().run(&data, Op::Ready {}, None).unwrap();
    assert_eq!(Ledger::read(&root).unwrap().attempts, 0);
}

#[test]
#[ignore="uses the actual signed 4.2.0 Stable package under a simulated earlier version identity"]
fn stable_420_idle_inbox_preserves_data_and_reports_bytes(){
    let tmp=tempfile::tempdir().unwrap();
    let data=tmp.path().join("BlockHarbor-4");
    let root=data.join("updates");
    let inbox=root.join("inbox").join(Channel::Development.file());
    let path=PathBuf::from(std::env::var_os("BH_SETUP_FIXTURE").unwrap());
    let size=fs::metadata(&path).unwrap().len();
    fs::create_dir_all(inbox.parent().unwrap()).unwrap();
    let markers=["profiles/test/saves/temp/level.dat","skins/test/skin.png","prefs-test.json","profiles/other/config/mock"];
    for name in markers {
        let file=data.join(name);
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(file,name.as_bytes()).unwrap();
    }
    let events=std::rc::Rc::new(std::cell::RefCell::new(Vec::new()));
    let record=events.clone();
    reporting(move|stage,n,max,_|record.borrow_mut().push((stage.to_string(),n,max)));
    let dir = trial("4.0.8",||{
        let mut runtime=Runtime::default();
        let mut ledger=Ledger::new("4.0.8");
        ledger.automatic=false;
        ledger.save(&root).unwrap();
        fs::write(&inbox,b"broken signature").unwrap();
        runtime.check_idle(&data).unwrap();
        assert!(events.borrow().is_empty());
        ledger.automatic=true;
        ledger.save(&root).unwrap();
        assert!(startup::launch_target(&root,tmp.path(),false).unwrap().is_none());
        assert!(events.borrow().is_empty());
        runtime.check_idle(&data).unwrap();
        assert_eq!(events.borrow().last().unwrap().0,"error");
        assert!(Ledger::read(&root).unwrap().pending.is_none());
        events.borrow_mut().clear();
        fs::copy(&path,&inbox).unwrap();
        runtime.check_idle(&data).unwrap();
        assert_eq!(runtime.online_pending(&data).unwrap().as_deref(),Some(CURRENT));
        let e=events.borrow();
        assert_eq!(e.first().unwrap(),&("read".to_owned(),0,size));
        assert!(e.len()>=4 && e[e.len()-3]==("read".to_owned(),size,size));
        assert_eq!(e[e.len()-2].0,"verify");
        assert_eq!(e.last().unwrap().0,"install");
        let s=Ledger::read(&root).unwrap();
        let dir=root.join("versions").join(s.pending.as_ref().unwrap().target.id.as_ref().unwrap());
        runtime.restart_staged(&data,|_|Err("no child".into())).unwrap_err();
        assert!(Ledger::read(&root).unwrap()==s);
        let m=Manager::open(data.clone()).unwrap();
        let guard=m.user_access().unwrap();
        assert!(m.restart_update(|_|panic!("busy")).is_err());
        drop(guard);
        m.restart_update(|slot|{assert_eq!(slot,dir);Ok(())}).unwrap();
        assert!(m.restart_update(|_|panic!("duplicate")).is_err());
        dir
    });
    assert!(startup::launch_target(&root,&dir,false).unwrap().is_none());
    Runtime::default().run(&data,Op::Ready{},None).unwrap();
    let s=Ledger::read(&root).unwrap();
    assert_eq!(s.active.version,CURRENT);
    assert_eq!(s.previous.unwrap().version,"4.0.8");
    assert_eq!(s.attempts,0);
    for marker in markers {assert_eq!(fs::read(data.join(marker)).unwrap(),marker.as_bytes());}
}
