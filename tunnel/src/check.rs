//! Optional local diagnostic. Both edges bind ephemeral 127.0.0.1 sockets.
//! It needs no Steam session, network service, installed game or user data.
use crate::{Link, Phase, Result};
use bh_sync::Game;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, Shutdown, TcpListener, TcpStream};
use std::sync::Arc;
use std::time::{Duration, Instant};

const IO: &str = "CONNECTION_FAILED";
const N: usize = 128 * 1024;
const LOOPBACK: Ipv4Addr = Ipv4Addr::LOCALHOST;

fn bind() -> io::Result<TcpListener> {
    let s = TcpListener::bind((LOOPBACK, 0))?;
    s.set_nonblocking(true)?;
    Ok(s)
}
fn local(mut op: impl FnMut() -> io::Result<usize>) -> Result<usize> {
    match op() {
        Ok(0) => Err(IO.into()),
        Ok(n) => Ok(n),
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
            ) =>
        {
            Ok(0)
        }
        Err(_) => Err(IO.into()),
    }
}

fn accept(listener: &TcpListener) -> Result<Option<TcpStream>> {
    match listener.accept() {
        Ok((socket, peer)) if peer.ip() == LOOPBACK => {
            socket.set_nonblocking(true).map_err(|_| IO)?;
            socket.set_nodelay(true).map_err(|_| IO)?;
            Ok(Some(socket))
        }
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
            ) =>
        {
            Ok(None)
        }
        _ => Err(IO.into()),
    }
}
fn forward(from: &mut Link, to: &mut Link) -> Result<()> {
    from.tick()?;
    while let Some(frame) = from.outgoing() {
        to.receive(frame)?;
        from.sent();
    }
    Ok(())
}

/// Exercise both local TCP edges and the in-memory reliable frame path.
/// Returns the verified payload length in one direction. No Steam API calls.
/// Run on a worker; loopback connectivity is given a finite time budget.
pub fn self_test() -> Result<usize> {
    let start = Instant::now();
    let service = bind().map_err(|_| IO)?;
    let edge = bind().map_err(|_| IO)?;
    let port = service.local_addr().map_err(|_| IO)?.port();
    let game = Game {
        minecraft: "1.20.1".into(),
        loader: "vanilla".into(),
        loader_version: String::new(),
    };
    let mut host = Link::host(480, 1, game.clone(), Arc::default(), port)?;
    let mut guest = Link::guest(480, 1, game, None)?;
    forward(&mut guest, &mut host)?;
    host.approve()?;
    forward(&mut host, &mut guest)?;
    guest.ready()?;
    forward(&mut guest, &mut host)?;
    if host.phase() != Phase::Ready {
        return Err(IO.into());
    }

    let edge_addr = edge.local_addr().map_err(|_| IO)?;
    let mut client =
        TcpStream::connect_timeout(&edge_addr, Duration::from_secs(2)).map_err(|_| IO)?;
    client.set_nonblocking(true).map_err(|_| IO)?;
    client.set_nodelay(true).map_err(|_| IO)?;
    let nonce = uuid::Uuid::new_v4().into_bytes();
    let bytes: Vec<_> = (0..N)
        .map(|i| (i.wrapping_mul(31) as u8) ^ nonce[i % 16] ^ ((i >> 8) as u8))
        .collect();
    let mut echo = vec![0; N];
    let mut reply = vec![0; N];
    let (mut sent, mut read, mut written, mut received) = (0, 0, 0, 0);
    let mut server = None;
    let mut attached = false;
    while start.elapsed() < Duration::from_secs(5) {
        if !attached {
            if let Some(socket) = accept(&edge)? {
                if socket.peer_addr().map_err(|_| IO)? != client.local_addr().map_err(|_| IO)? {
                    return Err(IO.into());
                }
                guest.add_stream(socket)?;
                attached = true;
            }
        }
        if sent < N {
            sent += local(|| client.write(&bytes[sent..]))?;
            if sent == N {
                client.shutdown(Shutdown::Write).map_err(|_| IO)?;
            }
        }
        forward(&mut guest, &mut host)?;
        forward(&mut host, &mut guest)?;
        if server.is_none() {
            server = accept(&service)?;
        }
        if let Some(socket) = server.as_mut() {
            if read < N {
                read += local(|| socket.read(&mut echo[read..]))?;
            }
            if written < read {
                written += local(|| socket.write(&echo[written..read]))?;
                if written == N {
                    socket.shutdown(Shutdown::Write).map_err(|_| IO)?;
                }
            }
        }
        if received < N {
            received += local(|| client.read(&mut reply[received..]))?;
        }
        if received == N {
            if echo != bytes || reply != bytes {
                return Err(IO.into());
            }
            return Ok(received);
        }
        std::thread::sleep(Duration::from_millis(1));
    }
    Err("TIMEOUT".into())
}

#[cfg(test)]
mod tests {
    #[test]
    fn diagnostic_roundtrip_is_repeatable() {
        assert_eq!(super::self_test().unwrap(), super::N);
        assert_eq!(super::self_test().unwrap(), super::N);
    }
}
