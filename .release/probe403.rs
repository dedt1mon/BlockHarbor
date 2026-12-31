//! Post-release smoke test. This is the NEW update client with a lower
//! comparison version, not the public 4.0.2 executable. The child is the
//! unmodified desktop executable received from the public stable channel.
use bh_core::maintenance::Op;
use bh_core::manager::{Boot, Manager};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};
use std::process::{Child, Command};
use std::time::{Duration, Instant};
use std::{env, fs, thread};

type Check<T> = Result<T, Box<dyn std::error::Error>>;
const BASE: &str = "4.0.2";
const TARGET: &str = "4.0.3";

fn ledger(data: &Path) -> Check<Value> {
    let path = data.join("updates/state-400-v1.json");
    Ok(serde_json::from_slice(&fs::read(path)?)?)
}

fn check_common(state: &Value) {
    assert_eq!(state["schema"], 1);
    assert_eq!(state["base"], BASE);
    assert_eq!(state["channel"], "development");
    assert_eq!(state["automatic"], true);
}

fn stage(data: &Path) -> Check<()> {
    assert!(!data.try_exists()?, "The launcher's data directory must be fresh");
    let Boot::Open(manager, None) = Manager::desktop(data.into())? else {
        return Err("Unexpected warning or redirect on clean startup".into());
    };
    let initial = manager.maintenance(Op::Status {})?;
    assert_eq!(initial["version"], BASE);
    assert_eq!(initial["automatic"], true);
    assert_eq!(initial["online"], true);
    assert!(initial["pending"].is_null());
    assert!(!data.join("updates/inbox/development.bhupdate").try_exists()?);
    println!("Checking public stable feed with the 4.0.3 updater and simulated base {BASE}");
    manager.maintenance(Op::Ready {})?;
    manager.observe_desktop();
    // Do not invoke Check, Pick, or Stage, feed a URL, copy a package
    // into the inbox, or take the updater's locks while it is doing work.
    let start = Instant::now();
    for second in 0..360 {
        if let Ok(state) = ledger(data) {
            if !state["pending"].is_null() {
                check_common(&state);
                assert_eq!(state["active"]["version"], BASE);
                assert!(state["active"]["id"].is_null());
                assert_eq!(state["attempts"], 0);
                assert_eq!(state["pending"]["rollback"], false);
                assert_eq!(state["pending"]["target"]["version"], TARGET);
                assert_eq!(state["notice"], "Staged");
                assert!(!data.join("updates/inbox/development.bhupdate").try_exists()?);
                println!("PASS automatic signed staging of {TARGET} in {:?}", start.elapsed());
                return Ok(());
            }
        }
        if second > 0 && second % 30 == 0 {
            println!("Waiting for automatic staging, {second}s elapsed");
        }
        thread::sleep(Duration::from_secs(1));
    }
    Err("No signed pending update from the stable channel within six minutes".into())
}

fn active(data: &Path, target: &Value) -> Check<u64> {
    let state = ledger(data)?;
    check_common(&state);
    assert!(state["pending"].is_null());
    assert_eq!(&state["active"], target);
    assert_eq!(state["previous"]["version"], BASE);
    assert!(state["previous"]["id"].is_null());
    assert_eq!(state["notice"], "Applied");
    state["attempts"].as_u64().ok_or_else(|| "Missing attempt counter".into())
}

struct Launched(Child);
impl Drop for Launched {
    fn drop(&mut self) {
        // Only this disposable runner's verified child. Never search by name.
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn restart(data: &Path) -> Check<()> {
    let state = ledger(data)?;
    check_common(&state);
    let target = &state["pending"]["target"];
    assert_eq!(target["version"], TARGET);
    let id = target["id"].as_str().ok_or("Missing staged slot ID")?;
    assert!(id.len() == 64 && id.bytes().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()));
    let dir = data.join("updates/versions").join(id);
    // The production bootstrap verifies the signature and the entire slot
    // before promoting it and releasing the single-writer lock.
    let Boot::Redirect(exe) = Manager::desktop(data.into())? else {
        return Err("No automatic redirect on second process launch".into());
    };
    assert_eq!(exe, dir.join("BlockHarbor.exe"));
    assert_eq!(active(data, target)?, 1);
    let raw = fs::read(dir.join("release.json"))?;
    assert_eq!(hex::encode(Sha256::digest(&raw)), id);
    let inventory: Value = serde_json::from_slice(&raw)?;
    assert_eq!(inventory["version"], TARGET);
    assert_eq!(inventory["target"], "windows-x86_64");
    let entry = &inventory["files"][0];
    assert_eq!(entry["name"], "BlockHarbor.exe");
    let hash = hex::encode(Sha256::digest(fs::read(&exe)?));
    assert_eq!(hash, "69edfa9f6edaba2bde0821bfb594b97da142137852d95affc8928a37354ab4d9");
    assert_eq!(entry["sha256"].as_str(), Some(hash.as_str()));
    println!("PASS Boot::Redirect to signed {TARGET}, SHA-256 {hash}, attempts=1");
    let mut child = Launched(Command::new(&exe).current_dir(&dir).spawn()?);
    let deadline = Instant::now() + Duration::from_secs(90);
    while Instant::now() < deadline {
        if let Some(status) = child.0.try_wait()? {
            return Err(format!("Desktop exited before window confirmation: {status}").into());
        }
        if active(data, target)? == 0 {
            thread::sleep(Duration::from_secs(2));
            assert!(child.0.try_wait()?.is_none(), "Desktop exited immediately after confirmation");
            assert_eq!(active(data, target)?, 0);
            println!("PASS public {TARGET} desktop acknowledged its visible window, attempts=0, rollback retained");
            return Ok(());
        }
        thread::sleep(Duration::from_millis(300));
    }
    Err("No desktop acknowledgment within 90 seconds".into())
}

fn main() -> Check<()> {
    assert!(cfg!(all(windows, target_arch = "x86_64")));
    assert_eq!(env!("CARGO_PKG_VERSION"), BASE);
    assert_eq!(env::var("GITHUB_ACTIONS")?, "true");
    assert_eq!(env::var("BH_RUNNER")?, "github-hosted");
    assert_eq!(env::var("GITHUB_REPOSITORY")?, "dedt1mon/BlockHarbor");
    let local = PathBuf::from(env::var_os("LOCALAPPDATA").ok_or("LOCALAPPDATA unavailable")?);
    assert!(local.is_absolute());
    assert!(!local.join("BlockHarbor").try_exists()?, "Expected a clean Windows profile");
    let data = local.join("BlockHarbor-4");
    match env::args().nth(1).as_deref() {
        Some("stage") => stage(&data),
        Some("restart") => restart(&data),
        None => {
            assert!(!data.try_exists()?);
            // Separate OS processes reproduce launcher exit and restart.
            for phase in ["stage", "restart"] {
                let status = Command::new(env::current_exe()?).arg(phase).status()?;
                if !status.success() {
                    return Err(format!("Probe phase {phase} failed with {status}").into());
                }
            }
            Ok(())
        }
        _ => Err("Unknown probe phase".into()),
    }
}
