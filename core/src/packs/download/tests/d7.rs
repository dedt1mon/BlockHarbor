//! Synthetic pack data only. The transport intercept is loopback-only.
use super::*;

const HOST: &str = "cdn.modrinth.com/";
const ALT: &str = "https://cdn.modrinth.com/second";
const BAD: &str = "BAD";

fn pack() -> (tempfile::TempDir, Downloader, TcpListener) {
    let (root, net, server) = harness();
    let mut manifest = Manifest::new("test.7");
    manifest.catalog = Some(("test".into(), "exact-id".into()));
    manifest.archive_sha512 = hex::encode(Sha512::digest(b"fixture"));
    (root, net.with_manifest(manifest), server)
}

fn respond(server: &TcpListener, data: &str, revalidate: bool) {
    let (mut socket, headers) = request_headers(server, HOST);
    assert_eq!(headers.contains("cache-control: no-cache"), revalidate);
    write!(socket, "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{data}", data.len()).unwrap();
}

#[test]
fn one_corrupt_object_gets_isolated_then_one_verified_copy_serves_all_workers() {
    let (_root, net, server) = pack();
    let good = net.root.join(hex::encode(Sha512::digest(b"untouched")));
    let entry = net.root.join(hash());
    fs::write(&good, b"untouched").unwrap();
    fs::write(&entry, BAD).unwrap();
    let worker = std::thread::spawn(move || {
        respond(&server, BAD, true);
        respond(&server, "abc", true);
    });
    std::thread::scope(|pool| {
        for _ in 0..4 {
            pool.spawn(|| assert_eq!(net.fetch(&[CDN.into()], &hash(), 3).unwrap(), entry));
        }
    });
    worker.join().unwrap();
    assert_eq!(fs::read(good).unwrap(), b"untouched");
    assert_eq!(fs::read(entry).unwrap(), b"abc");
    let isolated = net.root.join(format!("rejected-{}.bin", hash()));
    assert_eq!(fs::read_to_string(isolated).unwrap(), BAD);
    assert_eq!(fs::read_dir(net.root).unwrap().count(), 3);
}

#[test]
fn verified_cache_with_inconsistent_manifest_size_is_not_removed() {
    let (_root, net, _server) = pack();
    let entry = net.root.join(hash());
    fs::write(&entry, b"abc").unwrap();
    assert!(net.fetch(&[CDN.into()], &hash(), 4).unwrap_err().contains("манифесте"));
    assert_eq!(fs::read(&entry).unwrap(), b"abc");
    assert_eq!(net.fetch(&[CDN.into()], &hash(), 3).unwrap(), entry);
}

#[test]
fn bad_digest_stops_after_one_revalidation_and_logs_no_signed_urls() {
    let (root, net, server) = pack();
    let worker = std::thread::spawn(move || {
        for fresh in [false, true] {
            reply(&server, HOST, "302 Found", "Location: /other?token=secret\r\n", "");
            respond(&server, BAD, fresh);
        }
    });
    let error = net.fetch(&[CDN.into()], &hash(), 3).unwrap_err();
    worker.join().unwrap();
    assert!(error.contains("SHA-512") && error.contains("Повтори"));
    assert!(!error.contains("secret"));
    let text = fs::read_to_string(root.path().join("pack-install-last-error.json")).unwrap();
    for forbidden in ["https://", "token", "secret", "other"] {
        assert!(!text.contains(forbidden));
    }
    let record: serde_json::Value = serde_json::from_str(&text).unwrap();
    assert_eq!(record["manifest"]["catalog"][1], "exact-id");
    assert_eq!(record["manifest"]["version_id"], "test.7");
    assert_eq!(record["expected_sha512"], hash());
    assert_eq!(record["expected_size"], 3);
    let attempts = record["attempts"].as_array().unwrap();
    assert_eq!(attempts.len(), 2);
    for item in attempts {
        assert_eq!(item["hops"][0][1], 302);
        assert_eq!(item["hops"][1][1], 200);
        assert_eq!(item["received"], 3);
        assert_eq!(item["sha512"], hex::encode(Sha512::digest(BAD.as_bytes())));
    }
    assert_eq!(fs::read_dir(net.root).unwrap().count(), 0);
}

#[test]
fn truncated_response_then_partial_http_status_then_correct_file() {
    let (_root, net, server) = pack();
    let worker = std::thread::spawn(move || {
        request(&server, HOST).write_all(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 3\r\n\r\na"
        ).unwrap();
        reply(&server, HOST, "206 Partial Content", "Content-Range: bytes 0-1/3\r\n", "ab");
        reply(&server, "cdn.modrinth.com/second", "200 OK", "", "abc");
    });
    let path = net.fetch(&[CDN.into(), ALT.into()], &hash(), 3).unwrap();
    worker.join().unwrap();
    assert_eq!(fs::read(path).unwrap(), b"abc");
    assert_eq!(fs::read_dir(net.root).unwrap().count(), 1);
}

#[test]
fn html_and_incorrect_size_or_hash_never_become_installable() {
    let (root, net, server) = pack();
    let worker = std::thread::spawn(move || {
        reply(&server, HOST, "200 OK", "", "<HTML>oops!");
        reply(&server, HOST, "200 OK", "Content-Type: text/html\r\n", "<html>error");
    });
    let error = net.fetch(&[CDN.into()], &hash(), 11).unwrap_err();
    worker.join().unwrap();
    assert!(error.contains("HTML"));
    assert_eq!(fs::read_dir(net.root).unwrap().count(), 0);
    let text = fs::read_to_string(root.path().join("pack-install-last-error.json")).unwrap();
    assert!(text.contains("\"html\":true"));
}

#[test]
fn reject_wrong_hash_then_verify_explicit_manifest_mirror() {
    let (_root, net, server) = pack();
    let worker = std::thread::spawn(move || {
        reply(&server, HOST, "200 OK", "", BAD);
        reply(&server, "cdn.modrinth.com/second", "200 OK", "", "abc");
    });
    let path = net.fetch(&[CDN.into(), ALT.into()], &hash(), 3).unwrap();
    worker.join().unwrap();
    assert_eq!(fs::read(path).unwrap(), b"abc");
}
