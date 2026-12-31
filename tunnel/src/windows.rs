//! Check the accepted side of the actual loopback connection before sending
//! data. Checking a listening port alone could match a stale or unrelated PID.
use std::mem::{offset_of, size_of};
use std::net::{Ipv4Addr, TcpStream};
use windows_sys::Win32::{
    Foundation::ERROR_INSUFFICIENT_BUFFER,
    NetworkManagement::IpHelper::{
        GetExtendedTcpTable, MIB_TCP6ROW_OWNER_PID, MIB_TCP6TABLE_OWNER_PID, MIB_TCPROW_OWNER_PID,
        MIB_TCPTABLE_OWNER_PID, MIB_TCP_STATE_ESTAB, MIB_TCP_STATE_LISTEN, TCP_TABLE_CLASS,
        TCP_TABLE_OWNER_PID_CONNECTIONS, TCP_TABLE_OWNER_PID_LISTENER,
    },
    Networking::WinSock::{AF_INET, AF_INET6},
};

fn table(family: u16, class: TCP_TABLE_CLASS) -> Option<Vec<u32>> {
    let mut buffer = vec![0u32; 4096];
    for _ in 0..3 {
        let mut bytes = std::mem::size_of_val(buffer.as_slice()) as u32;
        // SAFETY: the initialized, DWORD-aligned buffer is writable for exactly
        // 'bytes' bytes and the synchronous call does not retain either pointer.
        let result = unsafe {
            GetExtendedTcpTable(
                buffer.as_mut_ptr().cast(),
                &mut bytes,
                0,
                u32::from(family),
                class,
                0,
            )
        };
        if result == 0 {
            return Some(buffer);
        }
        if result != ERROR_INSUFFICIENT_BUFFER || bytes > 8 * 1024 * 1024 {
            return None;
        }
        buffer.resize((bytes as usize).div_ceil(4), 0);
    }
    None
}

// Read the Win32 IPv4 and IPv6 tables using their own row layouts. Convert
// addresses to mapped IPv6 only for the loopback comparison.
fn walk(
    family: u16,
    class: TCP_TABLE_CLASS,
    mut visit: impl FnMut(u32, u32, u16, u16, bool, bool) -> bool,
) -> Option<()> {
    let buffer = table(family, class)?;
    let count = *buffer.first()? as usize;
    macro_rules! rows {
        ($table:ty, $row:ty, $addresses:expr, $local:expr) => {{
            let start = offset_of!($table, table);
            let width = size_of::<$row>();
            let room = std::mem::size_of_val(buffer.as_slice()).saturating_sub(start) / width;
            if count > room {
                return None;
            }
            for i in 0..count {
                // SAFETY: count <= room. Each Windows row consists entirely
                // of byte arrays and DWORDs and any bit pattern is valid.
                let r = unsafe {
                    buffer
                        .as_ptr()
                        .cast::<u8>()
                        .add(start + i * width)
                        .cast::<$row>()
                        .read_unaligned()
                };
                let (local, remote) = ($addresses)(r);
                if visit(
                    r.dwState,
                    r.dwOwningPid,
                    u16::from_be(r.dwLocalPort as u16),
                    u16::from_be(r.dwRemotePort as u16),
                    local.iter().all(|&v| v == 0),
                    local == $local && remote == $local,
                ) {
                    break;
                }
            }
        }};
    }
    if family == AF_INET {
        rows!(
            MIB_TCPTABLE_OWNER_PID,
            MIB_TCPROW_OWNER_PID,
            |r: MIB_TCPROW_OWNER_PID| (r.dwLocalAddr.to_ne_bytes(), r.dwRemoteAddr.to_ne_bytes()),
            Ipv4Addr::LOCALHOST.octets()
        );
    } else {
        rows!(
            MIB_TCP6TABLE_OWNER_PID,
            MIB_TCP6ROW_OWNER_PID,
            |r: MIB_TCP6ROW_OWNER_PID| (r.ucLocalAddr, r.ucRemoteAddr),
            Ipv4Addr::LOCALHOST.to_ipv6_mapped().octets()
        );
    }
    Some(())
}

fn matches_server(family: u16, port: u16, peer: u16) -> Option<u32> {
    let mut found = None;
    walk(
        family,
        TCP_TABLE_OWNER_PID_CONNECTIONS,
        |state, owner, local, remote, _, loopback| {
            if loopback
                && state == MIB_TCP_STATE_ESTAB as u32
                && owner != 0
                && local == port
                && remote == peer
            {
                found = Some(owner);
                return true;
            }
            false
        },
    )?;
    found
}

/// Minecraft opens its LAN world on a wildcard interface. Limit candidates
/// to the exact local processes tracked by the launcher. This is only a hint:
/// the accepted socket must still be checked by server_pid before any I/O.
pub fn lan_listeners(games: &[u32]) -> Option<Vec<(u32, u16)>> {
    let mut ports = Vec::new();
    for family in [AF_INET, AF_INET6] {
        walk(
            family,
            TCP_TABLE_OWNER_PID_LISTENER,
            |state, owner, local, _, any, _| {
                if state == MIB_TCP_STATE_LISTEN as u32
                    && any
                    && local >= 1024
                    && owner != 0
                    && games.contains(&owner)
                {
                    ports.push((owner, local));
                }
                false
            },
        )?;
    }
    ports.sort_unstable();
    ports.dedup();
    Some(ports)
}

/// Read-only diagnostic for a known game PID. Require both established
/// loopback rows. A dual-stack JVM may have the reverse row in the IPv6
/// table, even when the native bridge uses its IPv4 socket.
pub fn game_loopback_peers(game: u32) -> Option<Vec<(u32, u16, u16)>> {
    if game == 0 {
        return None;
    }
    let mut game_rows = std::collections::BTreeSet::new();
    let mut peers = Vec::new();
    for family in [AF_INET, AF_INET6] {
        walk(
            family,
            TCP_TABLE_OWNER_PID_CONNECTIONS,
            |state, owner, local, remote, _, loopback| {
                if loopback && owner != 0 && state == MIB_TCP_STATE_ESTAB as u32 {
                    if owner == game {
                        game_rows.insert((local, remote));
                    } else {
                        peers.push((owner, remote, local));
                    }
                }
                false
            },
        )?;
    }
    peers.retain(|&(_, game_port, peer_port)| game_rows.contains(&(game_port, peer_port)));
    peers.sort_unstable();
    peers.dedup();
    Some(peers)
}

/// Identify the other endpoint of this specific accepted connection, not
/// just the process listening on a port that could have since been reused.
pub fn server_pid(socket: &TcpStream, port: u16) -> Option<u32> {
    let peer = socket.local_addr().ok()?.port();
    for delay in [0, 5, 15] {
        if delay != 0 {
            std::thread::sleep(std::time::Duration::from_millis(delay));
        }
        if let Some(pid) =
            matches_server(AF_INET, port, peer).or_else(|| matches_server(AF_INET6, port, peer))
        {
            return Some(pid);
        }
    }
    None
}

#[cfg(test)]
#[test]
fn server_is_identified_for_the_accepted_socket() {
    let listener = std::net::TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let addr = listener.local_addr().unwrap();
    let client = TcpStream::connect(addr).unwrap();
    let _accepted = listener.accept().unwrap();
    assert_eq!(server_pid(&client, addr.port()), Some(std::process::id()));
}

#[cfg(test)]
#[test]
fn only_requested_process_wildcard_listeners_are_candidates() {
    let owner = std::process::id();
    let world = std::net::TcpListener::bind((Ipv4Addr::UNSPECIFIED, 0)).unwrap();
    let service = std::net::TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    let ports = lan_listeners(&[owner]).unwrap();
    assert!(ports.contains(&(owner, world.local_addr().unwrap().port())));
    assert!(!ports.contains(&(owner, service.local_addr().unwrap().port())));
    assert!(lan_listeners(&[]).unwrap().is_empty());
}
