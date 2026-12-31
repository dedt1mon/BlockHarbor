//! Only Minecraft Java's server-list status protocol is sent. No username,
//! game login, remote address, MOTD or player name enters launcher state.
use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::{Duration, Instant};

const STATUS_LIMIT: usize = 256 * 1024;
const ATTEMPT: Duration = Duration::from_millis(1000);

struct Probe {
    owner: Option<u32>,
    socket: TcpStream,
    deadline: Instant,
}

impl Probe {
    fn open(port: u16, pid: Option<u32>) -> Option<Self> {
        let deadline = Instant::now() + ATTEMPT;
        let endpoint = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
        let socket = TcpStream::connect_timeout(&endpoint, Duration::from_millis(350)).ok()?;
        #[cfg(windows)]
        let owner = Some(bh_tunnel::server_pid(&socket, port)?);
        #[cfg(not(windows))]
        let owner = pid;
        if let Some(pid) = pid {
            #[cfg(windows)]
            if owner != Some(pid) {
                return None;
            }
            // Native integration tests simulate a JVM in this process.
            // Other platforms must implement ownership before auto-hosting.
            #[cfg(not(windows))]
            if !cfg!(test) || pid != std::process::id() {
                return None;
            }
        }
        socket
            .set_write_timeout(Some(Duration::from_millis(200)))
            .ok()?;
        Some(Self {
            socket,
            deadline,
            owner,
        })
    }

    fn read(&mut self, mut bytes: &mut [u8]) -> Option<()> {
        // A per-read timeout alone can be kept alive indefinitely by trickling
        // bytes. Every step shares the same total deadline.
        while !bytes.is_empty() {
            let left = self.deadline.checked_duration_since(Instant::now())?;
            self.socket.set_read_timeout(Some(left)).ok()?;
            let n = self.socket.read(bytes).ok()?;
            if n == 0 {
                return None;
            }
            bytes = &mut bytes[n..];
        }
        Some(())
    }

    fn byte(&mut self) -> Option<u8> {
        let mut b = [0u8];
        self.read(&mut b)?;
        Some(b[0])
    }

    fn modern(&mut self, port: u16) -> Option<()> {
        let mut stamp = [0; 8];
        getrandom::fill(&mut stamp).ok()?;
        // Handshake packet, protocol -1, host, port, intention 1 (status),
        // status query followed by a ping. Some servers batch both replies.
        let mut request = vec![19, 0, 0xff, 0xff, 0xff, 0xff, 0x0f, 9];
        request.extend_from_slice(b"127.0.0.1");
        request.extend_from_slice(&port.to_be_bytes());
        request.extend_from_slice(&[1, 1, 0, 9, 1]);
        request.extend_from_slice(&stamp);
        self.socket.write_all(&request).ok()?;

        let length = varint(|| self.byte())?;
        if !(4..=STATUS_LIMIT).contains(&length) || self.byte()? != 0 {
            return None;
        }
        let mut bytes = vec![0; length - 1];
        self.read(&mut bytes)?;
        let mut text = bytes.into_iter();
        if varint(|| text.next())? != text.len() {
            return None;
        }
        let status: serde_json::Value = serde_json::from_slice(text.as_slice()).ok()?;
        let version = status.get("version")?;
        version.get("protocol")?.as_i64()?;
        version.get("name")?.as_str().filter(|s| !s.is_empty())?;
        if !matches!(
            status.get("description")?,
            serde_json::Value::Object(_)
                | serde_json::Value::String(_)
                | serde_json::Value::Array(_)
        ) {
            return None;
        }
        let mut pong = [0; 10];
        self.read(&mut pong)?;
        (pong[..2] == [9, 1] && pong[2..] == stamp).then_some(())
    }

    fn legacy(&mut self, port: u16) -> Option<()> {
        // 1.6 PingHost includes the legacy FE 01 prefix understood by older
        // games. The response is a UTF-16BE disconnect packet, not JSON.
        let mut packet = vec![0xfe, 1, 0xfa, 0, 11];
        for c in "MC|PingHost".encode_utf16() {
            packet.extend_from_slice(&c.to_be_bytes());
        }
        packet.extend_from_slice(&[0, 25, 78, 0, 9]);
        for c in "127.0.0.1".encode_utf16() {
            packet.extend_from_slice(&c.to_be_bytes());
        }
        packet.extend_from_slice(&u32::from(port).to_be_bytes());
        self.socket.write_all(&packet).ok()?;
        let mut prefix = [0; 3];
        self.read(&mut prefix)?;
        let units = u16::from_be_bytes([prefix[1], prefix[2]]) as usize;
        if prefix[0] != 0xff || !(4..=4096).contains(&units) {
            return None;
        }
        let mut bytes = vec![0; units * 2];
        self.read(&mut bytes)?;
        let (pairs, _) = bytes.as_chunks::<2>();
        let units: Vec<_> = pairs.iter().copied().map(u16::from_be_bytes).collect();
        let decoded = String::from_utf16(&units).ok()?;
        legacy_reply(&decoded).then_some(())
    }
}

fn legacy_reply(text: &str) -> bool {
    let number = |v: &str| {
        !v.is_empty() && v.bytes().all(|v| v.is_ascii_digit()) && v.parse::<u32>().is_ok()
    };
    if text.contains('\0') {
        let fields: Vec<_> = text.split('\0').collect();
        matches!(
            fields.as_slice(),
            ["§1", protocol, version, _, online, max]
                if number(protocol) && !version.is_empty() && number(online) && number(max)
        )
    } else {
        let mut fields = text.rsplitn(3, '§');
        fields.next().is_some_and(number)
            && fields.next().is_some_and(number)
            && fields.next().is_some()
    }
}

// Packet length and JSON length both fit in three bytes under STATUS_LIMIT.
fn varint(mut byte: impl FnMut() -> Option<u8>) -> Option<usize> {
    let mut n = 0usize;
    for shift in [0, 7, 14] {
        let b = byte()?;
        n |= usize::from(b & 127) << shift;
        if b & 128 == 0 {
            return Some(n);
        }
    }
    None
}

pub(super) fn resolve(port: u16, pid: Option<u32>) -> Option<Option<u32>> {
    let mut conn = Probe::open(port, pid)?;
    if conn.modern(port).is_some() {
        return Some(conn.owner);
    }
    drop(conn);
    let mut old = Probe::open(port, pid)?;
    old.legacy(port)?;
    Some(old.owner)
}
pub(super) fn ping(port: u16, pid: Option<u32>) -> bool {
    resolve(port, pid).is_some()
}
