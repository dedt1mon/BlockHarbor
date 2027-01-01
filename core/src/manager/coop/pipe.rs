//! Optional SDK isolation. Only the packaged helper can be started. Framing
//! and receive deadlines keep an unresponsive Steam client out of the UI.
use super::UNAVAILABLE;
use crate::Result;
use serde_json::{json, Value};
use std::io::{self, Read, Write};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::time::{Duration, Instant};
const MAX: usize = 12 * 1024 * 1024;

pub(super) struct Pipe {
    process: Child,
    tx: SyncSender<Vec<u8>>,
    rx: Receiver<Result<Value>>,
    first: bool,
    failed: bool,
}
fn exchange(
    output: &mut impl Write,
    input: &mut impl Read,
    bytes: &[u8],
) -> io::Result<Result<Value>> {
    if !(1..=MAX).contains(&bytes.len()) {
        return Err(io::Error::other("IPC"));
    }
    output.write_all(&(bytes.len() as u32).to_le_bytes())?;
    output.write_all(bytes)?;
    output.flush()?;
    let mut len = [0; 4];
    input.read_exact(&mut len)?;
    let len = u32::from_le_bytes(len) as usize;
    if !(1..=MAX).contains(&len) {
        return Err(io::Error::other("IPC"));
    }
    let mut response = vec![0; len];
    input.read_exact(&mut response)?;
    Ok(serde_json::from_slice(&response)?)
}
impl Pipe {
    pub(super) fn spawn(slot: u8) -> Result<Self> {
        let exe = std::env::current_exe().map_err(|_| UNAVAILABLE)?;
        let base = exe.parent().ok_or(UNAVAILABLE)?;
        let helper = base.join(if cfg!(windows) {
            "BlockHarbor-Steam.exe"
        } else {
            "bh-steam"
        });
        crate::ensure_real(&helper)?;
        if !helper.is_file() {
            return Err(UNAVAILABLE.into());
        }
        let mut cmd = Command::new(helper);
        #[cfg(windows)]
        {
            use sha2::{Digest, Sha256};
            use std::os::windows::process::CommandExt;
            let dll = base.join("steam_api64.dll");
            crate::ensure_real(&dll)?;
            let bytes = std::fs::read(&dll).map_err(|_| UNAVAILABLE)?;
            if hex::encode(Sha256::digest(&bytes))
                != "eb17909a76668cf9ae0b92a618a34a50f6c73d3a6787cb4dd8ce36a8b10bfb75"
            {
                return Err(
                    concat!("Не совпадает версия steam_api64.dll. Распакуй комплект ", env!("CARGO_PKG_VERSION"), " в новую папку.")
                        .into(),
                );
            }
            cmd.creation_flags(0x08000000);
        }
        let mut process = cmd
            .current_dir(base)
            .arg("--blockharbor-steam-v1")
            .env("BH_STEAM_SLOT", slot.to_string())
            .env("SteamAppId", "480")
            .env("SteamGameId", "480")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| UNAVAILABLE)?;
        let mut writer = process.stdin.take().ok_or(UNAVAILABLE)?;
        let mut reader = process.stdout.take().ok_or(UNAVAILABLE)?;
        let (tx, requests) = sync_channel::<Vec<u8>>(1);
        let (sender, rx) = sync_channel(1);
        std::thread::Builder::new()
            .name("steam-bridge".into())
            .spawn(move || {
                while let Ok(bytes) = requests.recv() {
                    let Ok(answer) = exchange(&mut writer, &mut reader, &bytes) else {
                        break;
                    };
                    if sender.send(answer).is_err() {
                        break;
                    }
                }
            })
            .map_err(crate::disk)?;
        Ok(Self {
            process,
            tx,
            rx,
            first: true,
            failed: false,
        })
    }
    pub(super) fn request(&mut self, req: Value) -> Result<Value> {
        if self.failed {
            return Err(UNAVAILABLE.into());
        }
        let bytes = serde_json::to_vec(&req).map_err(|_| "BAD_MANIFEST")?;
        if bytes.len() > MAX {
            return Err("BAD_MANIFEST".into());
        }
        let limit = if self.first {
            Duration::from_secs(12)
        } else {
            Duration::from_secs(5)
        };
        self.first = false;
        if self.tx.try_send(bytes).is_err() {
            self.failed = true;
            return Err(UNAVAILABLE.into());
        }
        self.rx.recv_timeout(limit).map_err(|_| {
            self.failed = true;
            UNAVAILABLE.to_string()
        })?
    }
}
impl Drop for Pipe {
    fn drop(&mut self) {
        if !self.failed {
            let _ = self
                .tx
                .try_send(json!({"action":"shutdown"}).to_string().into_bytes());
        }
        let start = Instant::now();
        while start.elapsed() < Duration::from_millis(900) {
            if self.process.try_wait().ok().flatten().is_some() {
                return;
            }
            std::thread::sleep(Duration::from_millis(12));
        }
        // Only our dedicated worker is owned here, never Steam or the JVM.
        let _ = self.process.kill();
        let _ = self.process.wait();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn bounded_framing_keeps_large_utf8_names_and_rejects_broken_frames() {
        let value: Result<Value> = Ok(json!({"player":"Тест 🎮","bytes":"a".repeat(90_000)}));
        let body = serde_json::to_vec(&value).unwrap();
        let mut input = (body.len() as u32).to_le_bytes().to_vec();
        input.extend(body);
        let mut out = vec![];
        assert_eq!(
            exchange(&mut out, &mut input.as_slice(), b"{}").unwrap(),
            value
        );
        assert_eq!(out, b"\x02\0\0\0{}");
        for bad in [vec![], vec![1, 0, 0, 0], vec![255; 4], vec![0; 4]] {
            assert!(exchange(&mut out, &mut bad.as_slice(), b"{}").is_err());
        }
    }
}
