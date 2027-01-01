use super::*;
use std::io::{BufRead, BufReader};
use std::net::{TcpListener, TcpStream};
use std::time::Instant;

const CDN: &str = "https://cdn.modrinth.com/data/id/versions/version/pack.mrpack";
const GITHUB: &str = "https://github.com/user/repo/releases/download/tag/mod.jar";
const ASSET: &str = "https://release-assets.githubusercontent.com/github-production-release-asset/1/asset?signature=not-for-display";
fn hash() -> String {
    hex::encode(Sha512::digest(b"abc"))
}

#[test]
fn validates_each_source_and_size_even_with_a_cached_file() {
    let cdn = source(CDN, None).unwrap();
    let github = source(GITHUB, None).unwrap();
    assert!(source("https:cdn.modrinth.com/file", None).is_err());
    assert!(source("https:///cdn.modrinth.com/file", None).is_err());
    assert!(source(ASSET, None).is_err());
    assert!(source(ASSET, Some(&cdn)).is_err());
    assert!(source(ASSET, Some(&github)).is_ok());
    assert!(source("../file.jar", Some(&github)).is_ok());
    assert!(source("https://gitlab.com/project/file", None).is_ok());
    assert!(source(
        "https://raw.githubusercontent.com/user/repo/main/file",
        None
    )
    .is_ok());
    for bad in [
        "http://cdn.modrinth.com/a",
        "https://modrinth.com/a",
        "https://cdn.modrinth.com.example.org/a",
        "https://github.com@127.0.0.1/a",
        "https://@github.com/file",
        "https://user:pass@gitlab.com/a",
        "https://cdn.modrinth.com:8443/path",
        "https://cdn.modrinth.com/path#secret",
        "https://github.com\\secret",
        "https://github.com/path\r\nAuthorization",
        "file:///C:/Temp/file",
        "//localhost/path",
        "//[::1]/path",
        "",
    ] {
        assert!(source(bad, Some(&cdn)).is_err(), "{bad}");
        assert!(validate(&[CDN.into(), bad.into()], &hash(), 3).is_err());
    }
    assert!(validate(&[], &hash(), 3).is_err());
    assert!(validate(&vec![CDN.into(); 17], &hash(), 3).is_err());
    assert!(validate(&[CDN.into()], &hash(), LIMIT).is_ok());
    assert!(validate(&[CDN.into()], &hash(), LIMIT + 1).is_err());
    assert!(validate(&[CDN.into()], &hash(), 0).is_err());
    assert!(validate(&[CDN.into()], &"x".repeat(128), 3).is_err());
    assert!(validate(&[CDN.into()], "../file", 3).is_err());
    let (_temp, downloader, _) = harness();
    fs::write(downloader.root.join(hash()), b"abc").unwrap();
    assert!(downloader
        .fetch(&[CDN.into(), ASSET.into()], &hash(), 3)
        .is_err());
}

pub(in crate::packs) fn harness() -> (tempfile::TempDir, Downloader, TcpListener) {
    let root = tempfile::tempdir().unwrap();
    let mut downloader = Downloader::new(root.path(), NetworkMode::Direct, Arc::default()).unwrap();
    let server = TcpListener::bind("127.0.0.1:0").unwrap();
    server.set_nonblocking(true).unwrap();
    downloader.server = Some(server.local_addr().unwrap());
    downloader.primary.client = Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(5))
        .build()
        .unwrap();
    downloader.primary.fallback = None;
    (root, downloader, server)
}

mod d7;

pub(in crate::packs) fn request(server: &TcpListener, expected: &str) -> TcpStream {
    request_headers(server, expected).0
}

fn request_headers(server: &TcpListener, expected: &str) -> (TcpStream, String) {
    let started = Instant::now();
    let socket = loop {
        match server.accept() {
            Ok((socket, _)) => break socket,
            Err(e)
                if e.kind() == std::io::ErrorKind::WouldBlock
                    && started.elapsed() < Duration::from_secs(5) =>
            {
                std::thread::sleep(Duration::from_millis(5));
            }
            Err(e) => panic!("missing request: {e}"),
        }
    };
    socket.set_nonblocking(false).unwrap();
    socket
        .set_read_timeout(Some(Duration::from_secs(3)))
        .unwrap();
    let mut stream = BufReader::new(&socket);
    let mut headers = String::new();
    while stream.read_line(&mut headers).unwrap() > 2 {}
    assert!(
        headers.starts_with(&format!("GET /{expected}")),
        "{headers}"
    );
    let headers = headers.to_ascii_lowercase();
    assert!(!headers.contains("authorization:"));
    assert!(!headers.contains("referer:"));
    assert!(!headers.contains("cookie:"));
    (socket, headers)
}

fn reply(server: &TcpListener, expected: &str, status: &str, extra: &str, data: &str) {
    let mut socket = request(server, expected);
    write!(
        socket,
        "HTTP/1.1 {status}\r\nConnection: close\r\nContent-Length: {}\r\n{extra}\r\n{data}",
        data.len()
    )
    .unwrap();
}

#[test]
fn follows_three_redirects_then_reuses_only_verified_content_across_workers() {
    let (_root, downloader, server) = harness();
    let worker = std::thread::spawn(move || {
        reply(
            &server,
            "cdn.modrinth.com/data/",
            "301 Moved",
            "Location: /asset\r\n",
            "",
        );
        reply(
            &server,
            "cdn.modrinth.com/asset",
            "307 Temporary Redirect",
            &format!("Location: {GITHUB}\r\n"),
            "",
        );
        reply(
            &server,
            "github.com/user/",
            "302 Found",
            &format!("Location: {ASSET}\r\n"),
            "",
        );
        reply(
            &server,
            "release-assets.githubusercontent.com/",
            "200 OK",
            "",
            "abc",
        );
    });
    let target = downloader.root.join(hash());
    let history = crate::transfer::history::History::default();
    fs::write(&target, b"old").unwrap();
    std::thread::scope(|s| {
        for _ in 0..4 {
            s.spawn(|| {
                let found = downloader
                    .fetch_named(
                        &[CDN.into()],
                        &hash().to_uppercase(),
                        3,
                        &history,
                        Path::new("mods/Safe.jar"),
                    )
                    .unwrap();
                assert_eq!(found, target);
            });
        }
    });
    worker.join().unwrap();
    assert_eq!(fs::read(&target).unwrap(), b"abc");
    assert_eq!(
        downloader
            .fetch_named(
                &[GITHUB.into()],
                &hash(),
                3,
                &history,
                Path::new("test.jar")
            )
            .unwrap(),
        target
    );
    assert_eq!(fs::read_dir(&downloader.root).unwrap().count(), 1);
    let list = serde_json::json!(history.snapshot());
    assert_eq!(list.as_array().unwrap().len(), 1);
    assert_eq!(list[0]["title"], "Safe.jar");
    assert_eq!(list[0]["state"], "done");
    assert_eq!(list[0]["bytes"], 3);
    assert!(!list.to_string().contains("signature"));
}

#[test]
fn blocked_hop_stops_before_any_request_and_never_displays_signed_url() {
    let (_root, downloader, server) = harness();
    let worker = std::thread::spawn(move || {
        reply(
            &server,
            "cdn.modrinth.com/",
            "302 Found",
            "Location: https://unlisted.example/?secret=not-for-display\r\n",
            "",
        );
    });
    let error = downloader
        .fetch(&[CDN.into(), GITHUB.into()], &hash(), 3)
        .unwrap_err();
    worker.join().unwrap();
    assert_eq!(error, INVALID);
    assert_eq!(fs::read_dir(&downloader.root).unwrap().count(), 0);
}

#[test]
fn bounded_redirect_chain() {
    let (_root, downloader, server) = harness();
    let worker = std::thread::spawn(move || {
        for _ in 0..=MAX_REDIRECTS {
            reply(
                &server,
                "cdn.modrinth.com/",
                "308 Redirect",
                "Location: /loop\r\n",
                "",
            );
        }
    });
    let error = downloader.fetch(&[CDN.into()], &hash(), 3).unwrap_err();
    worker.join().unwrap();
    assert!(error.contains("перенаправление"));
    assert_eq!(fs::read_dir(&downloader.root).unwrap().count(), 0);
}

#[test]
fn retries_transient_status_and_uses_verified_second_mirror() {
    let (_root, downloader, server) = harness();
    let worker = std::thread::spawn(move || {
        reply(
            &server,
            "cdn.modrinth.com/",
            "429 Slow down",
            "Retry-After: 0\r\n",
            "",
        );
        reply(&server, "cdn.modrinth.com/", "200 OK", "", "bad");
        reply(&server, "github.com/", "200 OK", "", "abc");
    });
    let path = downloader
        .fetch(&[CDN.into(), GITHUB.into()], &hash(), 3)
        .unwrap();
    worker.join().unwrap();
    assert_eq!(fs::read(path).unwrap(), b"abc");
}

#[test]
fn rejects_bad_hash_and_oversized_fixed_or_chunked_content_without_publishing() {
    let (_root, downloader, server) = harness();
    let worker = std::thread::spawn(move || {
        reply(&server, "cdn.modrinth.com/", "200 OK", "", "bad");
        reply(&server, "cdn.modrinth.com/", "200 OK", "", "abcd");
        request(&server, "cdn.modrinth.com/").write_all(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\n4\r\nabcd\r\n0\r\n\r\n"
        ).unwrap();
    });
    for _ in 0..3 {
        assert_eq!(
            downloader.fetch(&[CDN.into()], &hash(), 3).unwrap_err(),
            MISMATCH
        );
    }
    worker.join().unwrap();
    assert_eq!(fs::read_dir(&downloader.root).unwrap().count(), 0);
}

#[test]
fn cancellation_interrupts_a_stalled_body_and_drops_partial_file() {
    let (_root, downloader, server) = harness();
    let stop = downloader.stop.clone();
    let (tx, rx) = std::sync::mpsc::channel();
    let worker = std::thread::spawn(move || {
        let mut socket = request(&server, "cdn.modrinth.com/");
        socket
            .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\na")
            .unwrap();
        std::thread::sleep(Duration::from_millis(120));
        stop.store(true, Ordering::Release);
        rx.recv_timeout(Duration::from_secs(4)).ok();
    });
    let start = Instant::now();
    assert_eq!(
        downloader.fetch(&[CDN.into()], &hash(), 3).unwrap_err(),
        INTERRUPTED
    );
    tx.send(()).unwrap();
    worker.join().unwrap();
    assert!(start.elapsed() < Duration::from_secs(3));
    assert_eq!(fs::read_dir(&downloader.root).unwrap().count(), 0);
}

#[test]
fn staged_copies_are_verified_independent_and_never_overwrite_another_file() {
    let root = tempfile::tempdir().unwrap();
    let stop = AtomicBool::new(false);
    let src = root.path().join(hash());
    let dst = root.path().join("mod.jar");
    fs::write(&src, b"bad").unwrap();
    assert_eq!(
        materialize(&src, &dst, &hash(), 3, &stop).unwrap_err(),
        MISMATCH
    );
    assert!(!dst.exists());
    fs::write(&src, b"abc").unwrap();
    materialize(&src, &dst, &hash(), 3, &stop).unwrap();
    assert_eq!(fs::read(&dst).unwrap(), b"abc");
    fs::write(&dst, b"user changes").unwrap();
    assert!(materialize(&src, &dst, &hash(), 3, &stop).is_err());
    assert_eq!(fs::read(&dst).unwrap(), b"user changes");
    assert_eq!(fs::read(&src).unwrap(), b"abc");
    fs::remove_file(&dst).unwrap();
    fs::hard_link(&src, root.path().join("other")).unwrap();
    assert!(materialize(&src, &dst, &hash(), 3, &stop).is_err());
    assert!(!dst.exists());
}

#[test]
fn curse_map_redirects_stay_on_the_expected_file_and_do_not_relax_modpacks() {
    let url = "https://edge.forgecdn.net/files/7881/97/OneBlock.zip?x=a";
    assert!(map_location(url, 7881097).is_ok());
    assert!(map_location(url, 7881098).is_err());
    for u in [
        url.replace("edge.", "evil."),
        url.replace("https", "http"),
        url.replace(".zip", ".jar"),
        url.replace("edge.", "name@edge."),
    ] {
        assert!(map_location(&u, 7881097).is_err());
    }
    assert!(source(url, None).is_err());
    assert!(source(
        "https://www.curseforge.com/api/v1/mods/307740/files/7881097/download",
        None
    )
    .is_err());
}
