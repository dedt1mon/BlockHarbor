//! Each Steam reliable message contains exactly one frame. No address,
//! port, Steam identity or local path is ever negotiated by this codec.
use super::{Result, PROTO};
use bh_sync::Game;
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;

pub const MAX_FRAME: usize = 64 * 1024;
pub const CHUNK: usize = MAX_FRAME - 7;
const HEADER: [u8; 2] = [b'C', 1]; // category, major protocol version
const MAX_JSON: usize = 4096;
const MAX_PENDING: usize = 256 * 1024;
const MAX_MESSAGES: usize = 512;

#[derive(Debug, Serialize, Deserialize)]
#[serde(tag = "op", deny_unknown_fields)]
pub enum Control {
    Hello {
        app: u32,
        lobby: u64,
        launcher: String,
        game: Game,
        capabilities: u8,
        nonce: String,
    },
    // The host's acknowledgement carries the manifest offer so cached
    // manifests can bypass both the request and all subsequent chunks.
    HelloAck {
        nonce: String,
        game: Game,
        sha512: String,
        size: u32,
    },
    Request,
    Ready {
        sha512: String,
    },
    Ping {
        seq: u32,
    },
    Pong {
        seq: u32,
    },
    Reject {
        code: String,
    },
}

pub enum Frame<'a> {
    Control(Control),
    Skin(&'a [u8]),
    Chunk(usize, &'a [u8]),
    Game(u8, u32, &'a [u8]),
}

pub fn decode(bytes: &[u8]) -> Result<Frame<'_>> {
    if bytes.len() > MAX_FRAME {
        return Err(PROTO.into());
    }
    match bytes {
        [b'C', 1, 0, json @ ..] if json.len() <= MAX_JSON => serde_json::from_slice(json)
            .map(Frame::Control)
            .map_err(|_| PROTO.into()),
        [b'C', 1, 2 | 3 | 4, ..] => Ok(Frame::Skin(bytes)),
        [b'C', 1, 1, a, b, c, d, body @ ..] if !body.is_empty() => Ok(Frame::Chunk(
            u32::from_be_bytes([*a, *b, *c, *d]) as usize,
            body,
        )),
        [b'G', kind, a, b, c, d, body @ ..] => Ok(Frame::Game(
            *kind,
            u32::from_be_bytes([*a, *b, *c, *d]),
            body,
        )),
        _ => Err(PROTO.into()),
    }
}

fn encode(ctrl: &Control) -> Result<Vec<u8>> {
    let mut frame = HEADER.to_vec();
    frame.push(0);
    serde_json::to_writer(&mut frame, ctrl).map_err(|_| PROTO)?;
    if frame.len() > MAX_JSON + 3 {
        return Err(PROTO.into());
    }
    Ok(frame)
}

pub fn known(code: &str) -> &'static str {
    match code {
        "PROTO_MISMATCH" => PROTO,
        "NOT_ALLOWED" => "NOT_ALLOWED",
        "BANNED" => "BANNED",
        "FULL" => "FULL",
        "KICKED" => "KICKED",
        "HOST_CLOSED" => "HOST_CLOSED",
        "WORLD_NOT_OPEN" => "WORLD_NOT_OPEN",
        "VERSION_MISMATCH" => "VERSION_MISMATCH",
        "TIMEOUT" => "TIMEOUT",
        "STEAM_UNAVAILABLE" => "STEAM_UNAVAILABLE",
        "RELAY_UNAVAILABLE" => "RELAY_UNAVAILABLE",
        "CONNECTION_FAILED" => "CONNECTION_FAILED",
        "BAD_MANIFEST" => "BAD_MANIFEST",
        "DISCONNECTED" => "DISCONNECTED",
        _ => "NOT_ALLOWED",
    }
}

/// All terminal notices including Kick and Bye use a closed list of codes.
/// Never send untrusted or implementation-specific error text over the wire.
pub fn reject(code: &str) -> Vec<u8> {
    encode(&Control::Reject {
        code: known(code).into(),
    })
    .unwrap_or_default()
}

#[derive(Default)]
pub struct Outbox {
    queue: VecDeque<Vec<u8>>,
    // One staged HD chunk. All other traffic bypasses this slot.
    detail: Option<Vec<u8>>,
    bytes: usize,
}

impl Outbox {
    pub fn first(&self) -> Option<&[u8]> {
        self.queue.front().map(Vec::as_slice).or(self.detail.as_deref())
    }
    pub fn sent(&mut self) {
        if let Some(frame) = self.queue.pop_front() {
            self.bytes -= frame.len();
        } else {
            self.detail = None;
        }
    }
    pub(super) fn detail_room(&self) -> bool {
        self.detail.is_none() && self.bytes < MAX_PENDING / 2
    }
    pub(super) fn detail(&mut self, frame: Vec<u8>) {
        debug_assert!(self.detail_room() && frame.len() <= MAX_FRAME);
        self.detail = Some(frame);
    }
    pub(super) fn cancel_revision(&mut self, rev: u64) {
        if self.detail.as_ref().is_some_and(|f| f[9..17] == rev.to_be_bytes()) {
            self.detail = None;
        }
    }
    pub(super) fn cancel_detail(&mut self, slot: Option<u8>) {
        if self.detail.as_ref().is_some_and(|f| slot.is_none_or(|s| s == f[3])) {
            self.detail = None;
        }
    }
    pub fn room(&self, len: usize) -> bool {
        // Keep space for receipts, keepalives and terminal stream frames.
        self.bytes + len <= MAX_PENDING && self.queue.len() + 32 <= MAX_MESSAGES
    }
    pub fn control(&mut self, ctrl: Control) -> Result<()> {
        self.push(encode(&ctrl)?)
    }
    pub fn chunk(&mut self, offset: usize, bytes: &[u8]) -> Result<()> {
        let mut frame = Vec::with_capacity(bytes.len() + 7);
        frame.extend_from_slice(&HEADER);
        frame.push(1);
        frame.extend_from_slice(&(offset as u32).to_be_bytes());
        frame.extend_from_slice(bytes);
        self.push(frame)
    }
    pub fn game(&mut self, kind: u8, id: u32, payload: &[u8]) -> Result<()> {
        let mut frame = Vec::with_capacity(payload.len() + 6);
        frame.push(b'G');
        frame.push(kind);
        frame.extend_from_slice(&id.to_be_bytes());
        frame.extend_from_slice(payload);
        self.push(frame)
    }
    // Skin frames carry the slot in byte 3 on both the JSON and binary
    // path. Revocations can cancel unsent advertisements/data even when
    // the Steam send queue is temporarily full. Slot 254 is our subscription
    // and requests. Slot 255 is link control. None clears all published slots.
    pub(super) fn cancel_skin(&mut self, slot: Option<u8>) {
        self.cancel_detail(slot);
        self.queue.retain(|frame| {
            if let [b'C', 1, 2 | 3 | 4, id, ..] = frame.as_slice() {
                if slot.map_or(usize::from(*id) < super::MAX_PLAYERS, |s| s == *id) {
                    self.bytes -= frame.len();
                    return false;
                }
            }
            true
        });
    }

    pub(super) fn push(&mut self, frame: Vec<u8>) -> Result<()> {
        if frame.len() > MAX_FRAME
            || self.bytes + frame.len() > MAX_PENDING + MAX_JSON * 2
            || self.queue.len() >= MAX_MESSAGES
        {
            return Err(PROTO.into());
        }
        self.bytes += frame.len();
        self.queue.push_back(frame);
        Ok(())
    }
}
