//! Minecraft Java listens on a wildcard UDP socket while Multiplayer is
//! open. The list uses the source IP, so unicast only on loopback and use
//! only the guest's local TCP listener. Never send any lobby or peer data.
use std::net::{Ipv4Addr, SocketAddr, TcpListener, UdpSocket};
use std::time::{Duration, Instant};

// The receiver is recreated each time the player opens Multiplayer, even
// long after the tunnel became ready. Avoid both a one-off burst at join
// time and the old 1.5 s wait for each subsequent opening.
const INTERVAL: Duration = Duration::from_millis(75);

#[derive(Default)]
pub(super) struct Discovery {
    last: Option<Instant>,
    sender: Option<UdpSocket>,
    advert: String,
    #[cfg(test)]
    pub target: Option<u16>,
    #[cfg(test)]
    pub test_time: Option<Instant>,
}

impl Discovery {
    pub(super) fn suspend(&mut self) {
        self.last = None;
        self.sender = None;
        self.advert.clear();
    }

    pub(super) fn announce(&mut self, listener: &TcpListener, now: Instant) {
        #[cfg(test)]
        let now = self.test_time.unwrap_or(now);
        #[cfg(not(test))]
        let target = 4445;
        // Test sessions must never show up in an unrelated real game.
        #[cfg(test)]
        let Some(target) = self.target
        else {
            return;
        };
        if self
            .last
            .is_some_and(|time| now.saturating_duration_since(time) < INTERVAL)
        {
            return;
        }
        self.last = Some(now);
        // A room owns exactly one immutable listener. A reconnect suspends
        // discovery until the new channel has passed its own admission checks.
        if self.sender.is_none() {
            let Ok(SocketAddr::V4(addr)) = listener.local_addr() else {
                return;
            };
            if *addr.ip() != Ipv4Addr::LOCALHOST || addr.port() == 0 {
                return;
            }
            let Ok(udp) = UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)) else {
                return;
            };
            if udp.set_nonblocking(true).is_err() {
                return;
            }
            self.sender = Some(udp);
            self.advert = format!("[MOTD]BlockHarbor · Steam[/MOTD][AD]{}[/AD]", addr.port());
        }
        // Closed UDP receivers may cause ICMP errors on Windows. Recreate
        // the sender at the next interval without affecting the TCP tunnel.
        if self.sender.as_ref().is_some_and(|udp| {
            udp.send_to(self.advert.as_bytes(), (Ipv4Addr::LOCALHOST, target))
                .is_err()
        }) {
            self.sender = None;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reopening_multiplayer_and_resuming_discovery_do_not_keep_the_old_delay() {
        let ip = Ipv4Addr::LOCALHOST;
        let port = TcpListener::bind((ip, 0)).unwrap();
        let listen = || {
            let udp = UdpSocket::bind((ip, 0)).unwrap();
            udp.set_read_timeout(Some(Duration::from_millis(500)))
                .unwrap();
            udp
        };
        let first = listen();
        let mut discovery = Discovery {
            target: Some(first.local_addr().unwrap().port()),
            ..Default::default()
        };
        let start = Instant::now();
        let mut buf = [0; 128];
        discovery.announce(&port, start);
        let (_, from) = first.recv_from(&mut buf).unwrap();
        assert!(from.ip().is_loopback());
        drop(first);

        // Simulate a newly opened screen minutes into an existing session.
        // Its receive socket must not wait for another handshake or a burst.
        let later = start + Duration::from_secs(300);
        let second = listen();
        discovery.target = Some(second.local_addr().unwrap().port());
        discovery.announce(&port, later);
        assert_eq!(second.recv_from(&mut buf).unwrap().1, from);
        second.set_nonblocking(true).unwrap();
        for ms in 0..75 {
            discovery.announce(&port, later + Duration::from_millis(ms));
        }
        assert!(second.recv_from(&mut buf).is_err());
        second.set_nonblocking(false).unwrap();
        discovery.announce(&port, later + Duration::from_millis(75));
        assert_eq!(second.recv_from(&mut buf).unwrap().1, from);
        discovery.suspend();
        discovery.announce(&port, later + Duration::from_millis(76));
        let (len, addr) = second.recv_from(&mut buf).unwrap();
        assert!(addr.ip().is_loopback());
        assert_eq!(
            &buf[..len],
            format!(
                "[MOTD]BlockHarbor · Steam[/MOTD][AD]{}[/AD]",
                port.local_addr().unwrap().port()
            )
            .as_bytes()
        );
    }
}
