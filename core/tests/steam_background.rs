//! Exercise the real framed IPC with a controlled helper beside an isolated
//! copy of this test. Never place test workers in a launcher installation.
#![cfg(target_os = "linux")]
use bh_core::manager::{coop::Op, Manager};
use std::os::unix::fs::PermissionsExt;
use std::time::{Duration, Instant};
use std::{env, fs, process::Command, thread};

const HELPER: &str = r#"#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
assert sys.argv[1:] == ["--blockharbor-steam-v1"]
assert os.environ["BH_STEAM_SLOT"] == "0"
with open("starts","a") as out: print("start",file=out)
reader, writer = sys.stdin.buffer, sys.stdout.buffer
while True:
    header = reader.read(4)
    if not header: break
    action = json.loads(reader.read(int.from_bytes(header, "little")))["action"]
    if action == "shutdown": break
    assert action == "status"
    if Path("reject").exists():
        reply = {"Err":"STEAM_UNAVAILABLE"}
    else:
        Path("waiting").touch()
        until = time.monotonic() + 6
        while not Path("ready").exists():
            assert time.monotonic() < until
            time.sleep(.01)
        reply = {"Ok":{"connected":True,"role":"idle","phase":"idle","friends":[]}}
    data = json.dumps(reply).encode()
    writer.write(len(data).to_bytes(4,"little") + data)
    writer.flush()
"#;

#[test]
fn silent_handshake_does_not_lock_rooms() {
    let exe = env::current_exe().unwrap();
    if env::var_os("BH_ISOLATED_START_TEST").is_none() {
        let temp = tempfile::tempdir().unwrap();
        let copy = temp.path().join("startup-check");
        fs::copy(exe, &copy).unwrap();
        let worker = temp.path().join("bh-steam");
        fs::write(&worker, HELPER).unwrap();
        fs::set_permissions(&worker, fs::Permissions::from_mode(0o700)).unwrap();
        assert!(Command::new(copy)
            .current_dir(temp.path())
            .env("BH_ISOLATED_START_TEST", "1")
            .status().unwrap().success());
        return;
    }
    assert_eq!(exe.file_name().unwrap(), "startup-check");
    let base = exe.parent().unwrap();
    let m = Manager::open(base.join("BlockHarbor-Dev4")).unwrap();
    let status = || m.coop("", Op::Status {}).unwrap()["connected"].as_bool().unwrap();
    assert!(!status());
    assert!(!base.join("starts").exists());
    fs::write(base.join("reject"), "").unwrap();
    assert!(m.connect_steam_background().is_err());
    assert!(!m.steam_connected() && !status());
    fs::remove_file(base.join("reject")).unwrap();
    let worker = m.clone();
    let start = thread::spawn(move || worker.connect_steam_background());
    let deadline = Instant::now() + Duration::from_secs(5);
    while !base.join("waiting").exists() {
        assert!(Instant::now() < deadline);
        thread::sleep(Duration::from_millis(10));
    }
    // A held rooms lock would deadlock this sequence until the helper exits.
    assert!(!status());
    assert!(!start.is_finished());
    fs::write(base.join("ready"), "").unwrap();
    start.join().unwrap().unwrap();
    assert!(status());
    m.connect_steam_background().unwrap();
    assert!(status());
    assert_eq!(fs::read_to_string(base.join("starts")).unwrap(), "start\nstart\n");
    m.coop("", Op::Disconnect {}).unwrap();
    assert!(!status());
}
