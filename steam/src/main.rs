//! Optional private child. Its Steam SDK import, callback loop and environment
//! never enter the desktop process or Minecraft's JVM. One thread is the sole
//! owner of all Steam calls. Closing the control pipe ends the lobby.
mod lobby;
mod sdk;
mod service;
mod transport;

use serde_json::Value;
use service::{Request, Service};
use std::io::{self, Read, Write};
use std::sync::mpsc::{sync_channel, TryRecvError};
use std::time::{Duration, Instant};
use transport::Result;

const MAX_IPC: usize = 12 * 1024 * 1024;
fn read(input: &mut impl Read) -> Option<Request> {
    let mut len = [0; 4];
    input.read_exact(&mut len).ok()?;
    let n = u32::from_le_bytes(len) as usize;
    if !(1..=MAX_IPC).contains(&n) {
        return None;
    }
    let mut data = vec![0; n];
    input.read_exact(&mut data).ok()?;
    serde_json::from_slice(&data).ok()
}
fn write(value: Result<Value>) -> io::Result<()> {
    let data = serde_json::to_vec(&value)?;
    if data.len() > MAX_IPC {
        return Err(io::Error::other("IPC"));
    }
    let mut out = io::stdout().lock();
    out.write_all(&(data.len() as u32).to_le_bytes())?;
    out.write_all(&data)?;
    out.flush()
}
fn main() {
    if std::env::args_os().nth(1).as_deref() != Some(std::ffi::OsStr::new("--blockharbor-steam-v1"))
    {
        return;
    }
    let sdk = match sdk::Sdk::new() {
        Ok(sdk) => sdk,
        Err(e) => {
            let _ = write(Err(e));
            return;
        }
    };
    let mut service = Service::new(sdk);
    let (tx, rx) = sync_channel(2);
    std::thread::spawn(move || {
        let mut input = io::stdin().lock();
        while let Some(command) = read(&mut input) {
            if tx.send(command).is_err() {
                break;
            }
        }
    });
    let interval = Duration::from_millis(4);
    loop {
        let now = Instant::now();
        if service.tick().is_err() {
            break;
        }
        match rx.try_recv() {
            Ok(req) => {
                let shutdown = matches!(req, Request::Shutdown);
                if write(service.request(req)).is_err() || shutdown {
                    break;
                }
            }
            Err(TryRecvError::Disconnected) => break,
            Err(TryRecvError::Empty) => {}
        }
        std::thread::sleep(interval.saturating_sub(now.elapsed()));
    }
}

// Link the same close and native tray handlers into the two-player TCP tests.
#[cfg(test)]
extern crate self as windows_sys;
#[cfg(test)]
#[path = "../../desktop/tests/r22_tray.rs"]
mod shell;
#[cfg(test)]
use shell::{splash, tray, Win32, DESKTOP};
