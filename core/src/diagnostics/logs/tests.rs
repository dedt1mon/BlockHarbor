use super::*;
use std::fs::{self, File};
use std::io::{Seek, SeekFrom, Write};

const LOG: &str = "blockharbor-one.log";
const JVM: &str = concat!(
    "#\n# A fatal error has been detected by the Java Runtime Environment:\n",
    "# EXCEPTION_ACCESS_VIOLATION, pid=42, tid=9\n"
);

fn fixture(f: impl FnOnce(&Path)) {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("Мой остров 🌲");
    fs::create_dir_all(root.join("logs")).unwrap();
    fs::create_dir_all(root.join("crash-reports")).unwrap();
    f(&root)
}
fn write(root: &Path, rel: &str, body: &str, mtime: SystemTime) {
    let mut file = File::create(root.join(rel)).unwrap();
    file.write_all(body.as_bytes()).unwrap();
    file.set_modified(mtime).unwrap();
}
fn set(root: &Path, marker: &str, age: u64) -> SystemTime {
    let path = root.join("logs").join(marker);
    let at = SystemTime::now() - Duration::from_secs(age);
    write(root, &format!("logs/{marker}"), "client", at);
    fs::metadata(path).unwrap().modified().unwrap()
}
fn sources(run: &Run) -> Vec<Source> {
    run.logs.iter().map(|l| l.source).collect()
}

#[test]
fn microsoft_marker_cannot_resurrect_stale_evidence() {
    fixture(|root| {
        let at = SystemTime::now() - Duration::from_secs(30);
        write(
            root,
            &format!("logs/{LOG}"),
            "Вход Microsoft. continued",
            at,
        );
        let old = at - Duration::from_secs(4);
        write(root, "logs/latest.log", "previous run", old);
        write(root, "crash-reports/crash-old.txt", "previous crash", old);
        write(root, "hs_err_pid42.log", JVM, old);
        let r = session(root, LOG, 42, 1);
        assert!(r.logs.is_empty());
        write(
            root,
            "logs/latest.log",
            "fresh",
            at + Duration::from_secs(2),
        );
        let r = session(root, LOG, 42, 1);
        assert_eq!(sources(&r), [Source::Latest]);
        assert_eq!(r.logs[0].text, "fresh");
        let manual = latest(root).unwrap().unwrap();
        assert_eq!(r.key, manual.key);
        assert_eq!(r.created, manual.created);
        assert_eq!(r.key.len(), 64);
        assert!(r.key.bytes().all(|b| b.is_ascii_hexdigit()));
    });
}

#[test]
fn newest_report_and_matching_jvm_only() {
    fixture(|root| {
        let at = set(root, LOG, 30);
        write(
            root,
            "logs/latest.log",
            "latest",
            at + Duration::from_secs(1),
        );
        write(
            root,
            "crash-reports/crash-a.txt",
            "new",
            at + Duration::from_secs(5),
        );
        write(
            root,
            "crash-reports/crash-z.txt",
            "old",
            at + Duration::from_secs(3),
        );
        write(
            root,
            "hs_err_pid7.log",
            &JVM.replace("pid=42", "pid=7"),
            at + Duration::from_secs(4),
        );
        write(root, "hs_err_pid42.log", JVM, at + Duration::from_secs(6));
        let r = session(root, LOG, 42, 1);
        assert_eq!(r.key, key(LOG));
        assert_eq!(
            sources(&r),
            [
                Source::Launcher,
                Source::Latest,
                Source::Report,
                Source::Jvm
            ]
        );
        assert_eq!(r.logs[2].text, "new");
        assert_eq!(r.logs[3].text, JVM);
        write(
            root,
            "hs_err_pid42.log",
            &JVM.replace("pid=42", "pid=101"),
            at + Duration::from_secs(7),
        );
        assert!(!sources(&session(root, LOG, 42, 1)).contains(&Source::Jvm));
        write(
            root,
            "hs_err_pid42.log",
            "plain unrelated notes",
            at + Duration::from_secs(8),
        );
        assert!(!sources(&session(root, LOG, 42, 1)).contains(&Source::Jvm));
    })
}

#[test]
fn later_session_and_its_report_are_never_mixed_into_a_restored_one() {
    fixture(|root| {
        let old = set(root, LOG, 50);
        let newer = "blockharbor-second.log";
        let new = set(root, newer, 10);
        write(
            root,
            "logs/latest.log",
            "latest",
            new + Duration::from_secs(2),
        );
        write(
            root,
            "crash-reports/crash-old.txt",
            "old",
            old + Duration::from_secs(1),
        );
        write(
            root,
            "crash-reports/crash-new.txt",
            "new",
            new + Duration::from_secs(1),
        );
        let previous = session(root, LOG, 42, 1);
        assert_eq!(sources(&previous), [Source::Launcher, Source::Report]);
        assert_eq!(previous.logs[1].text, "old");
        let last = latest(root).unwrap().unwrap();
        assert_eq!(last.key, key(newer));
        assert_eq!(last.logs[2].text, "new");
    })
}

#[test]
fn without_marker_use_only_recent_evidence_and_no_stale_crash() {
    fixture(|root| {
        assert!(latest(root).unwrap().is_none());
        let at = SystemTime::now() - Duration::from_secs(90);
        write(root, "crash-reports/crash-on-disk.txt", "old", at);
        let standalone = latest(root).unwrap().unwrap();
        assert_eq!(sources(&standalone), [Source::Report]);
        write(
            root,
            "logs/latest.log",
            "clean shutdown",
            at + Duration::from_secs(50),
        );
        let newer = latest(root).unwrap().unwrap();
        assert_eq!(sources(&newer), [Source::Latest]);
        assert_ne!(standalone.key, newer.key);
        assert_eq!(newer.key, latest(root).unwrap().unwrap().key);
        write(root, "hs_err_pid42.log", JVM, at + Duration::from_secs(60));
        let current = latest(root).unwrap().unwrap();
        assert_eq!(sources(&current), [Source::Latest, Source::Jvm]);
    })
}

#[test]
fn malformed_jvm_cannot_hide_a_report_and_empty_latest_starts_a_new_run() {
    fixture(|root| {
        let at = SystemTime::now() - Duration::from_secs(30);
        write(root, "crash-reports/crash-on-disk.txt", "real", at);
        write(root, "hs_err_pid50.log", JVM, at + Duration::from_secs(1));
        assert_eq!(sources(&latest(root).unwrap().unwrap()), [Source::Report]);
        write(root, "logs/latest.log", "", at + Duration::from_secs(2));
        assert!(latest(root).unwrap().is_none());
    });
}

#[test]
fn removing_the_output_log_does_not_redirect_to_another_marker() {
    fixture(|root| {
        let at = set(root, "blockharbor-prior.log", 120);
        write(root, "crash-reports/crash-past.txt", "old", at);
        let start = SystemTime::now() - Duration::from_secs(5);
        write(
            root,
            "logs/latest.log",
            "new",
            start + Duration::from_secs(2),
        );
        #[cfg(windows)]
        let recorded = 116_444_736_000_000_000
            + (start.duration_since(UNIX_EPOCH).unwrap().as_nanos() / 100) as u64;
        #[cfg(not(windows))]
        let recorded = start.duration_since(UNIX_EPOCH).unwrap().as_micros() as u64;
        let r = session(root, LOG, 42, recorded);
        assert_eq!(sources(&r), [Source::Latest]);
        assert_eq!(r.key, key(LOG));
        assert!(session(root, LOG, 42, 1).logs.is_empty());
        for name in [
            "../logs/latest.log",
            "blockharbor-run.args",
            "blockharbor-../private.log",
            "latest.log",
        ] {
            assert!(session(root, name, 42, recorded).logs.is_empty())
        }
        // A filesystem can return the output file's last modification in
        // place of its creation time, after the game's own last log line.
        write(
            root,
            &format!("logs/{LOG}"),
            "client",
            start + Duration::from_secs(4),
        );
        assert_eq!(
            sources(&session(root, LOG, 42, recorded)),
            [Source::Launcher, Source::Latest]
        );
    })
}

#[test]
fn sample_keeps_exception_header_and_tail_but_drops_unbounded_middle() {
    fixture(|root| {
        let mut f = File::create(root.join("logs").join(LOG)).unwrap();
        f.write_all(b"first exception\n").unwrap();
        f.seek(SeekFrom::Start(2 * 1024 * 1024)).unwrap();
        f.write_all(b"unimportant middle").unwrap();
        f.seek(SeekFrom::Start(4 * 1024 * 1024)).unwrap();
        f.write_all(b"\nlast cause").unwrap();
        drop(f);
        let r = session(root, LOG, 42, 1);
        let text = &r.logs[0].text;
        assert!(text.starts_with("first exception") && text.ends_with("last cause"));
        assert!(!text.contains("unimportant middle"));
        assert!(text.len() < 300 * 1024);
    })
}

#[test]
fn ignores_hardlinks_launcher_arguments_and_future_reports() {
    fixture(|root| {
        fs::write(root.join("logs/blockharbor-abc.args"), "private").unwrap();
        let hidden = root.join("private.txt");
        fs::write(&hidden, JVM).unwrap();
        fs::hard_link(&hidden, root.join("logs/latest.log")).unwrap();
        fs::hard_link(&hidden, root.join("logs").join(LOG)).unwrap();
        fs::hard_link(&hidden, root.join("hs_err_pid42.log")).unwrap();
        write(
            root,
            "crash-reports/crash-future.txt",
            "not now",
            SystemTime::now() + Duration::from_secs(86400),
        );
        assert!(latest(root).unwrap().is_none());
        assert!(session(root, LOG, 42, 1).logs.is_empty());
    })
}

#[cfg(unix)]
#[test]
fn symlinked_files_and_directories_are_excluded() {
    use std::os::unix::fs::symlink;
    fixture(|root| {
        set(root, LOG, 20);
        let other = root.join("private");
        fs::create_dir(&other).unwrap();
        let file = other.join("crash-link.txt");
        fs::write(&file, JVM).unwrap();
        symlink(&file, root.join("logs/latest.log")).unwrap();
        symlink(&file, root.join("hs_err_pid42.log")).unwrap();
        fs::remove_dir(root.join("crash-reports")).unwrap();
        symlink(&other, root.join("crash-reports")).unwrap();
        assert_eq!(sources(&session(root, LOG, 42, 1)), [Source::Launcher]);
        assert_eq!(sources(&latest(root).unwrap().unwrap()), [Source::Launcher]);
    });
}
