//! Byte-preserving TCP streams over the ordered message link.
//!
//! Every stream has independent byte credits. A slow socket gets no more
//! credits until local writes progress, leaving other streams and control
//! messages free to move. A FIN closes just the sending half.
use super::{wire::Outbox, Result, PROTO};
use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, Shutdown, SocketAddr, TcpStream};
use std::sync::mpsc::{self, Receiver, TryRecvError};
use std::time::{Duration, Instant};

const OPEN: u8 = 1;
const ACCEPT: u8 = 2;
const DATA: u8 = 3;
const CREDIT: u8 = 4;
const FIN: u8 = 5;
const RESET: u8 = 6;
const MAX_STREAMS: usize = 8;
const OPENS_PER_SECOND: usize = 5;
const BLOCK: usize = 32 * 1024;
const WINDOW: usize = 256 * 1024;
const OPEN_TIMEOUT: Duration = Duration::from_secs(12);
const DRAIN_TIMEOUT: Duration = Duration::from_secs(60);

enum Socket {
    Waiting(TcpStream),
    Connecting(Receiver<io::Result<TcpStream>>),
    Connected(TcpStream),
}

fn configure(socket: TcpStream) -> io::Result<TcpStream> {
    socket.set_nonblocking(true)?;
    socket.set_nodelay(true)?;
    Ok(socket)
}

fn dial(port: u16, pid: Option<u32>) -> io::Result<Socket> {
    // connect_timeout is blocking even for loopback when a firewall silently
    // drops packets. Never block Steam's callback thread. New connections are
    // rate-limited per peer, each short-lived worker exits after one attempt.
    let (tx, rx) = mpsc::sync_channel(1);
    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    std::thread::Builder::new()
        .name("bh-loopback".into())
        .spawn(move || {
            let result =
                TcpStream::connect_timeout(&addr, Duration::from_millis(1500)).and_then(|socket| {
                    if let Some(owner) = pid {
                        #[cfg(windows)]
                        let valid = super::server_pid(&socket, port) == Some(owner);
                        #[cfg(not(windows))]
                        let valid = cfg!(test) && owner == std::process::id();
                        if !valid {
                            return Err(io::Error::from(io::ErrorKind::PermissionDenied));
                        }
                    }
                    configure(socket)
                });
            let _ = tx.send(result);
        })?;
    Ok(Socket::Connecting(rx))
}

// Only count bytes transferred on an established TCP socket. The listener
// also receives server-list pings and unsuccessful logins. Neither opening
// a stream nor joining a Steam lobby is evidence of playing in a world.
#[derive(Default)]
struct Traffic {
    read: usize,
    written: usize,
}
impl Traffic {
    fn playing(&self, host: bool) -> bool {
        let (world, player) = if host {
            (self.read, self.written)
        } else {
            (self.written, self.read)
        };
        world >= 16 * 1024 && player >= 256
    }
}

struct Channel {
    traffic: Traffic,
    opened: Instant,
    id: u32,
    socket: Option<Socket>,
    last_activity: Instant,
    transmit_credit: usize,
    // At most WINDOW bytes, including data received while the local socket
    // is stalled. A byte queue also bounds tiny-fragment overhead.
    pending: VecDeque<u8>,
    got_fin: bool,
    sent_fin: bool,
    closed_write: bool,
}
impl Channel {
    fn new(id: u32, socket: Socket, now: Instant) -> Self {
        Self {
            id,
            socket: Some(socket),
            traffic: Traffic::default(),
            opened: now,
            last_activity: now,
            transmit_credit: WINDOW,
            pending: VecDeque::new(),
            got_fin: false,
            sent_fin: false,
            closed_write: false,
        }
    }
    fn receive(&mut self, kind: u8, payload: &[u8], now: Instant) -> Result<()> {
        if kind == ACCEPT && payload.is_empty() && matches!(self.socket, Some(Socket::Waiting(_))) {
            if let Some(Socket::Waiting(socket)) = self.socket.take() {
                self.socket = Some(Socket::Connected(socket));
            }
        } else if matches!(self.socket, Some(Socket::Connected(_))) {
            match (kind, payload) {
                (DATA, p)
                    if !self.got_fin
                        && !p.is_empty()
                        && p.len() <= BLOCK
                        && p.len() <= WINDOW - self.pending.len() =>
                {
                    self.pending.extend(p);
                }
                (CREDIT, [a, b, c, d]) => {
                    let n = u32::from_be_bytes([*a, *b, *c, *d]) as usize;
                    if n == 0 || n > WINDOW - self.transmit_credit {
                        return Err(PROTO.into());
                    }
                    self.transmit_credit += n;
                }
                (FIN, []) if !self.got_fin => self.got_fin = true,
                _ => return Err(PROTO.into()),
            }
        } else {
            return Err(PROTO.into());
        }
        self.last_activity = now;
        Ok(())
    }

    fn poll(&mut self, out: &mut Outbox, now: Instant, bytes: &mut [u8]) -> Result<bool> {
        if !out.room(32) {
            return Ok(true);
        }
        let stale = now.saturating_duration_since(self.last_activity);
        if (!matches!(self.socket, Some(Socket::Connected(_))) && stale >= OPEN_TIMEOUT)
            || ((self.got_fin || self.sent_fin) && stale >= DRAIN_TIMEOUT)
        {
            out.game(RESET, self.id, &[])?;
            return Ok(false);
        }
        if let Some(Socket::Connecting(rx)) = &self.socket {
            match rx.try_recv() {
                Ok(Ok(stream)) => {
                    self.socket = Some(Socket::Connected(stream));
                    self.last_activity = now;
                    out.game(ACCEPT, self.id, &[])?;
                }
                Err(TryRecvError::Empty) => return Ok(true),
                _ => {
                    out.game(RESET, self.id, &[])?;
                    return Ok(false);
                }
            }
        }
        let Some(Socket::Connected(socket)) = &mut self.socket else {
            return Ok(true);
        };
        if !self.pending.is_empty() {
            let slice = self.pending.as_slices().0;
            match socket.write(&slice[..slice.len().min(BLOCK * 2)]) {
                Ok(0) => {
                    out.game(RESET, self.id, &[])?;
                    return Ok(false);
                }
                Ok(n) => {
                    self.traffic.written = self.traffic.written.saturating_add(n);
                    self.pending.drain(..n);
                    self.last_activity = now;
                    out.game(CREDIT, self.id, &(n as u32).to_be_bytes())?;
                }
                Err(e) if temporary(&e) => {}
                Err(_) => {
                    out.game(RESET, self.id, &[])?;
                    return Ok(false);
                }
            }
        }
        if self.pending.is_empty() && self.got_fin && !self.closed_write {
            let _ = socket.shutdown(Shutdown::Write);
            self.closed_write = true;
        }
        if !self.sent_fin && self.transmit_credit > 0 {
            let limit = self.transmit_credit.min(BLOCK);
            if out.room(6 + limit) {
                match socket.read(&mut bytes[..limit]) {
                    Ok(0) => {
                        self.sent_fin = true;
                        self.last_activity = now;
                        out.game(FIN, self.id, &[])?;
                    }
                    Ok(n) => {
                        self.traffic.read = self.traffic.read.saturating_add(n);
                        self.transmit_credit -= n;
                        self.last_activity = now;
                        out.game(DATA, self.id, &bytes[..n])?;
                    }
                    Err(e) if temporary(&e) => {}
                    Err(_) => {
                        out.game(RESET, self.id, &[])?;
                        return Ok(false);
                    }
                }
            }
        }
        Ok(!(self.closed_write && self.sent_fin))
    }
}
fn temporary(e: &io::Error) -> bool {
    matches!(
        e.kind(),
        io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
    )
}

pub struct Pool {
    pub(super) pid: Option<u32>,
    // Some only on the host. There is deliberately no field on the wire
    // where a guest could identify a destination, even another local port.
    port: Option<u16>,
    channels: VecDeque<Channel>,
    serial: u32,
    starts: VecDeque<Instant>,
    // One bounded read buffer per active link. Only bytes actually read
    // are copied to frames, even when streams share this scratch space.
    scratch: Vec<u8>,
}
impl Pool {
    pub fn new(port: Option<u16>) -> Self {
        Self {
            port,
            pid: None,
            channels: VecDeque::new(),
            serial: 0,
            starts: VecDeque::new(),
            scratch: Vec::new(),
        }
    }
    pub fn clear(&mut self) {
        self.channels.clear();
    }
    pub fn len(&self) -> usize {
        self.channels.len()
    }
    pub fn play_stream(&self) -> Option<u32> {
        self.channels
            .iter()
            .filter(|ch| {
                !ch.got_fin
                    && !ch.sent_fin
                    && ch.traffic.playing(self.port.is_some())
                    && ch.opened.elapsed() >= Duration::from_secs(2)
            })
            .map(|ch| ch.id)
            .max()
    }
    fn reserve(&mut self, now: Instant) -> bool {
        while self
            .starts
            .front()
            .is_some_and(|t| now.saturating_duration_since(*t) >= Duration::from_secs(1))
        {
            self.starts.pop_front();
        }
        if self.len() >= MAX_STREAMS || self.starts.len() >= OPENS_PER_SECOND {
            return false;
        }
        self.starts.push_back(now);
        true
    }
    pub fn add(&mut self, socket: TcpStream, out: &mut Outbox, now: Instant) -> Result<()> {
        if self.port.is_some()
            || !socket
                .local_addr()
                .is_ok_and(|a| a.ip() == Ipv4Addr::LOCALHOST)
            || !socket
                .peer_addr()
                .is_ok_and(|a| a.ip() == Ipv4Addr::LOCALHOST)
        {
            return Err("NOT_ALLOWED".into());
        }
        if !out.room(6) || !self.reserve(now) {
            return Err("FULL".into());
        }
        let socket = configure(socket).map_err(|_| "DISCONNECTED")?;
        let id = self.serial.checked_add(1).ok_or("FULL")?;
        out.game(OPEN, id, &[])?;
        self.serial = id;
        self.channels
            .push_back(Channel::new(id, Socket::Waiting(socket), now));
        Ok(())
    }
    pub fn receive(
        &mut self,
        kind: u8,
        id: u32,
        payload: &[u8],
        out: &mut Outbox,
        now: Instant,
    ) -> Result<()> {
        if id == 0 || !(OPEN..=RESET).contains(&kind) {
            return Err(PROTO.into());
        }
        if kind == OPEN {
            let port = self.port.ok_or(PROTO)?;
            if self.serial.checked_add(1) != Some(id) || !payload.is_empty() {
                return Err(PROTO.into());
            }
            self.serial = id;
            if self.reserve(now) {
                if let Ok(socket) = dial(port, self.pid) {
                    self.channels.push_back(Channel::new(id, socket, now));
                    return Ok(());
                }
            }
            return out.game(RESET, id, &[]);
        }
        if id > self.serial {
            return Err(PROTO.into());
        }
        // Peer frames already in flight may cross a reset or a final FIN.
        // Strictly increasing IDs allow us to ignore them without tombstones.
        let Some(index) = self.channels.iter().position(|ch| ch.id == id) else {
            return Ok(());
        };
        if kind == RESET && payload.is_empty() {
            self.channels.remove(index);
            return Ok(());
        }
        self.channels[index].receive(kind, payload, now)
    }
    pub fn tick(&mut self, out: &mut Outbox, now: Instant) -> Result<()> {
        if self.channels.is_empty() {
            return Ok(());
        }
        self.scratch.resize(BLOCK, 0);
        for _ in 0..self.len() {
            let mut channel = self.channels.pop_front().ok_or(PROTO)?;
            if channel.poll(out, now, &mut self.scratch)? {
                self.channels.push_back(channel);
            }
        }
        if self.len() > 1 {
            self.channels.rotate_left(1);
        }
        Ok(())
    }
}

#[test]
fn visits_exclude_status_queries_and_early_login_failures() {
    assert!(!Traffic {
        read: 80_000,
        written: 64
    }
    .playing(true));
    assert!(!Traffic {
        read: 400,
        written: 800
    }
    .playing(false));
    assert!(Traffic {
        read: 80_000,
        written: 512
    }
    .playing(true));
    assert!(Traffic {
        read: 512,
        written: 80_000
    }
    .playing(false));
}
