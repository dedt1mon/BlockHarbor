use super::*;
use std::io::Write;
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::thread;
use std::time::{Duration, Instant};

const VALID: &str = r#"{"description":{"text":"LAN"},"version":{"protocol":763,"name":"1.20.1"},"players":{"online":1,"max":8}}"#;

#[test]
fn accepts_newest_world_log_or_an_older_client_record() {
    let events = concat!(
        "[13:22:30] [Server thread/INFO]: Started serving on 56001\n",
        "[13:22:31] [Render thread/INFO]: [CHAT] Local game hosted on port [9999]\n",
        "[13:22:32] [Render thread/INFO]: [CHAT] <player> Started serving on 55999"
    );
    assert_eq!(latest(events), Some(56001));
    assert_eq!(
        latest(&format!(
            "{events}\n[13:22:35] [Server thread/INFO]: Stopping server"
        )),
        None
    );
    let forge = concat!(
        "[19Dec2026 15:11:23.370] [Render thread/INFO] ",
        "[net.minecraft.client.server.IntegratedServer/]: Started serving on 62031"
    );
    assert_eq!(latest(&format!("{events}\n{forge}")), Some(62031));
    assert_eq!(
        latest("[02:10:52] [Client thread/INFO]: Local game hosted on port [59133]"),
        Some(59133)
    );
}

#[test]
fn excludes_chat_injection_and_malformed_ports() {
    for line in [
        "[13:22:31] [Render thread/INFO]: [CHAT] Local game hosted on port [12730]",
        "[13:22:31] [Render thread/INFO]: <Bo> Started serving on 12000",
        "[13:22:31] [Render thread/INFO]: [13:22:31] [Render thread/INFO]: Started serving on 12001",
        "[13:22:31] [Render thread/INFO]: Started serving on +4483",
        "[13:22:31] [Render thread/INFO]: Started serving on 4412.0",
        "[13:22:31] [Render thread/INFO]: Started serving on 65536",
        "[13:22:31] [Render thread/INFO]: Started serving on 80",
        "[13:22:31] [Render thread/INFO]: Started serving on 55643 | other",
        "[13:22:31] [Render thread/INFO]: Started serving on example.org:55643",
        "[13:22:31] [Mod thread/INFO]: Started serving on 55643",
        "Started serving on 55643",
    ] {
        assert_eq!(latest(line), None, "{line}");
    }
}

#[test]
fn reading_only_the_log_tail_never_promotes_a_partial_record() {
    let dir = tempfile::tempdir().unwrap();
    let logs = dir.path().join("logs");
    fs::create_dir(&logs).unwrap();
    let path = logs.join("latest.log");
    let line = "[13:22:30] [Render thread/INFO]: Started serving on 58003\n";
    let filler = "x".repeat(TAIL as usize - line.len());
    fs::write(&path, format!("chat message: {line}{filler}")).unwrap();
    assert_eq!(from_log(dir.path()), None);
    fs::write(&path, format!("chat message: {filler}\n{line}")).unwrap();
    assert_eq!(from_log(dir.path()), Some(58003));
}

fn server() -> (TcpListener, u16) {
    let socket = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
    socket.set_nonblocking(true).unwrap();
    let port = socket.local_addr().unwrap().port();
    (socket, port)
}

fn accept(listener: &TcpListener) -> TcpStream {
    let deadline = Instant::now() + Duration::from_secs(3);
    let (stream, remote) = loop {
        match listener.accept() {
            Ok(pair) => break pair,
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock && Instant::now() < deadline => {
                thread::sleep(Duration::from_millis(1));
            }
            Err(e) => panic!("missing local game probe: {e}"),
        }
    };
    assert!(remote.ip().is_loopback());
    stream.set_nonblocking(false).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    stream
}

fn varint(mut n: usize) -> Vec<u8> {
    let mut bytes = vec![];
    while n > 127 {
        bytes.push(n as u8 | 128);
        n >>= 7;
    }
    bytes.push(n as u8);
    bytes
}

fn modern(mut stream: TcpStream, text: &str, same_ping: bool) {
    let mut request = [0; 32];
    stream.read_exact(&mut request).unwrap();
    assert_eq!(request[0], 19);
    assert_eq!(&request[8..17], b"127.0.0.1");
    assert_eq!(
        &request[17..19],
        &stream.local_addr().unwrap().port().to_be_bytes()
    );
    assert_eq!(&request[19..24], &[1, 1, 0, 9, 1]);
    let length = varint(text.len());
    let mut reply = varint(1 + length.len() + text.len());
    reply.push(0);
    reply.extend(length);
    reply.extend_from_slice(text.as_bytes());
    reply.extend_from_slice(&request[22..]);
    if !same_ping {
        *reply.last_mut().unwrap() ^= 1;
    }
    stream.write_all(&reply).unwrap();
}

#[test]
fn foreign_process_never_receives_game_data() {
    let (listener, port) = server();
    let foreign = std::process::id().wrapping_add(1);
    assert!(!check_owned(port, foreign));
    let mut stream = accept(&listener);
    let mut byte = [0];
    assert_eq!(stream.read(&mut byte).unwrap(), 0);
}

#[test]
fn modern_multi_byte_lengths_are_checked_before_parsing() {
    let (listener, port) = server();
    let worker = thread::spawn(move || {
        let text = VALID.replace("LAN", &"Мир".repeat(3000));
        modern(accept(&listener), &text, true);
    });
    assert!(check(port));
    worker.join().unwrap();

    let (listener, port) = server();
    let worker = thread::spawn(move || {
        let mut current = accept(&listener);
        current.read_exact(&mut [0; 32]).unwrap();
        current.write_all(&varint(1_000_000)).unwrap();
        let mut old = accept(&listener);
        old.read_exact(&mut [0; 54]).unwrap();
        old.write_all(&[0xff, 0xff, 0xff]).unwrap();
    });
    assert!(!check(port));
    worker.join().unwrap();
}

#[test]
fn logged_world_requires_a_running_game_and_a_matching_ping() {
    let dir = tempfile::tempdir().unwrap();
    let (listener, port) = server();
    fs::create_dir(dir.path().join("logs")).unwrap();
    fs::write(
        dir.path().join("logs/latest.log"),
        format!("[13:22:30] [Render thread/INFO]: Started serving on {port}\n"),
    )
    .unwrap();
    assert!(verify(None).is_err());
    assert!(verify(Some((0, port))).is_err());
    let owner = std::process::id();
    let window = Window {
        pid: owner,
        root: dir.path().to_owned(),
        log: "blockharbor-test.log".into(),
    };
    let found = choose(&[window], None);
    assert_eq!(found, Some((owner, port)));
    let worker = thread::spawn(move || modern(accept(&listener), VALID, true));
    assert_eq!(verify(found), Ok((owner, port)));
    worker.join().unwrap();
    assert!(verify(found).is_err());
}

#[test]
fn manual_server_requires_a_real_status_and_random_echo() {
    for (status, same_ping, ok) in [
        (VALID, true, true),
        (VALID, false, false),
        (r#"{"text":"other"}"#, true, false),
    ] {
        let (listener, port) = server();
        let worker = thread::spawn(move || {
            modern(accept(&listener), status, same_ping);
            if !ok {
                let mut old = accept(&listener);
                old.write_all(b"HTTP/1.1 200 OK\r\n").unwrap();
            }
        });
        assert_eq!(manual_host(port).is_ok(), ok);
        worker.join().unwrap();
    }
}

#[test]
fn handles_bounded_legacy_server_list_response() {
    for (reply, ok) in [
        ("§1\0\u{37}8\0\u{31}.6.4\0World\0\u{31}\0\u{38}", true),
        ("World§1§8", true),
        ("Not a Minecraft status", false),
    ] {
        let (listener, port) = server();
        let worker = thread::spawn(move || {
            drop(accept(&listener));
            let mut socket = accept(&listener);
            let mut request = [0; 54];
            socket.read_exact(&mut request).unwrap();
            assert_eq!(request[..3], [0xfe, 1, 0xfa]);
            let mut bytes = vec![0xff];
            bytes.extend_from_slice(&(reply.encode_utf16().count() as u16).to_be_bytes());
            for unit in reply.encode_utf16() {
                bytes.extend_from_slice(&unit.to_be_bytes());
            }
            socket.write_all(&bytes).unwrap();
        });
        assert_eq!(check(port), ok);
        worker.join().unwrap();
    }
}

#[test]
fn ignores_redirected_logs_and_non_game_ports() {
    let root = tempfile::tempdir().unwrap();
    fs::create_dir(root.path().join("logs")).unwrap();
    let fake = root.path().join("other");
    fs::write(
        &fake,
        "[13:22:31] [Render thread/INFO]: Started serving on 54321",
    )
    .unwrap();
    let path = root.path().join("logs/latest.log");
    fs::hard_link(&fake, &path).unwrap();
    assert_eq!(from_log(root.path()), None);
    #[cfg(unix)]
    {
        fs::remove_file(&path).unwrap();
        std::os::unix::fs::symlink(&fake, &path).unwrap();
        assert_eq!(from_log(root.path()), None);
    }
    assert!(!check(0));
    assert!(!check(80));
    assert!(!check_owned(21234, 0));
}

#[test]
fn live_listener_beats_stale_log_and_never_crosses_windows() {
    let temp = tempfile::tempdir().unwrap();
    let window = |slot: &str, pid: u32| Window {
        pid,
        root: temp.path().join(slot),
        log: format!("blockharbor-{pid}.log"),
    };
    let games = [window("main", 123), window("slot-2", 456)];
    let ports = [(888, 9999), (456, 55444)];
    // A non-logged LAN world of the extra window is sufficient. A foreign
    // JVM, a stale port or an ambiguous pair must never be chosen instead.
    assert_eq!(choose(&games, Some(&ports)), Some((456, 55444)));
    assert_eq!(choose(&games, Some(&ports[..1])), None);
    assert_eq!(choose(&games, Some(&[(456, 55444), (456, 60000)])), None);
    assert_eq!(choose(&games, Some(&[(123, 55444), (456, 60000)])), None);
    let logs = games[1].root.join("logs");
    fs::create_dir_all(&logs).unwrap();
    let old = "[12:30:14] [Render thread/INFO]: Started serving on 50007";
    fs::write(logs.join("latest.log"), old).unwrap();
    assert_eq!(choose(&games, Some(&ports)), Some((456, 55444)));
    assert_eq!(choose(&games, Some(&[])), None);
    let current = "[12:30:17] [Server thread/INFO]: Started serving on 55444";
    fs::write(logs.join(&games[1].log), current).unwrap();
    let ambiguous = [(456, 60007), (456, 55444)];
    assert_eq!(choose(&games, Some(&ambiguous)), Some((456, 55444)));
    fs::remove_file(logs.join("latest.log")).unwrap();
    assert_eq!(choose(&games, None), Some((456, 55444)));
    assert_eq!(choose(&games, Some(&[(123, 80), (456, 0)])), None);
}

#[test]
fn no_log_still_requires_real_current_minecraft_status() {
    let temp = tempfile::tempdir().unwrap();
    let (listener, port) = server();
    let owner = std::process::id();
    let window = Window {
        pid: owner,
        root: temp.path().into(),
        log: "blockharbor-test.log".into(),
    };
    let candidate = choose(&[window], Some(&[(owner, port)]));
    let worker = thread::spawn(move || {
        modern(accept(&listener), VALID, true);
        modern(accept(&listener), VALID, false);
        drop(accept(&listener));
    });
    assert_eq!(verify(candidate), Ok((owner, port)));
    assert!(verify(candidate).is_err());
    worker.join().unwrap();
}
