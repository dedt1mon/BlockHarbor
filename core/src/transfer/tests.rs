use super::*;
use std::io::{BufRead, BufReader};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::sync::mpsc;
use std::time::Instant;

fn artifact(bytes: &[u8]) -> Artifact {
    Artifact {
        url: "https://libraries.minecraft.net/test".into(),
        path: "libs/test.jar".into(),
        size: Some(bytes.len() as u64),
        sha1: Some(hex::encode(Sha1::digest(bytes))),
    }
}

fn harness() -> (tempfile::TempDir, Ctx, TcpListener) {
    let temp = tempfile::tempdir().unwrap();
    let mut ctx = Ctx::new(temp.path().into()).unwrap();
    let server = TcpListener::bind("127.0.0.1:0").unwrap();
    let SocketAddr::V4(addr) = server.local_addr().unwrap() else {
        unreachable!()
    };
    ctx.test_server = Some(addr);
    ctx.primary = Route {
        client: Client::builder().no_proxy().build().unwrap(),
        other_tls: None,
        direct: false,
    };
    ctx.alternate = None;
    (temp, ctx, server)
}
fn request(server: &TcpListener) -> (TcpStream, String) {
    let (stream, _) = server.accept().unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    let mut reader = BufReader::new(&stream);
    let mut headers = String::new();
    loop {
        let n = reader.read_line(&mut headers).unwrap();
        if n <= 2 {
            break;
        }
    }
    (stream, headers.to_ascii_lowercase())
}

#[test]
fn restricts_paths_sources_and_duplicate_destinations() {
    for s in [
        "../mods",
        "/test",
        "c:/test",
        "NUL.jar",
        "foo/CON .xml",
        "aux",
        "foo.",
        "\\test",
        "logs//a",
        "a/b:c",
        "lpt².json",
        "x\u{202e}.jar",
    ] {
        assert!(!safe_rel(s), "{s}")
    }
    assert!(safe_rel("versions/1.20.1/1.20.1.json"));
    for s in [
        "http://libraries.minecraft.net/x",
        "https://example.com/x",
        "https://piston-data.mojang.com:99/x",
        "https://x@libraries.minecraft.net/",
    ] {
        assert!(!allowed(&Url::parse(s).unwrap()));
    }
    let (_temp, ctx, _) = harness();
    assert!(ctx.resolve(Path::new("../file")).is_err());
    let mut b = artifact(b"x");
    b.path = "LIBS/test.jar".into();
    assert!(ctx.batch("Файлы", vec![artifact(b"y"), b]).is_err());
}

#[test]
fn cancellation_drops_a_stalled_response_and_cleans_tempfile() {
    let (_temp, ctx, server) = harness();
    let stop = ctx.stop.clone();
    let (tx, rx) = mpsc::channel();
    let worker = std::thread::spawn(move || {
        let (mut client, _) = request(&server);
        client
            .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\na")
            .unwrap();
        std::thread::sleep(Duration::from_millis(120));
        stop.store(true, Ordering::Release);
        rx.recv_timeout(Duration::from_secs(4)).ok();
    });
    let started = Instant::now();
    assert!(ctx
        .fetch(&artifact(b"abc"))
        .unwrap_err()
        .contains("отменена"));
    tx.send(()).ok();
    worker.join().unwrap();
    assert_eq!(
        serde_json::json!(ctx.history.snapshot())[0]["state"],
        "cancelled"
    );
    assert!(started.elapsed() < Duration::from_secs(3));
    assert_eq!(fs::read_dir(ctx.root.join("libs")).unwrap().count(), 0);
}

#[test]
fn resumes_truncated_body_then_verifies_full_hash() {
    let (_temp, ctx, server) = harness();
    let payload = vec![42u8; 1024 * 1024];
    let a = artifact(&payload);
    let worker = std::thread::spawn(move || {
        let (mut first, _) = request(&server);
        first
            .write_all(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 1048576\r\n\r\n")
            .unwrap();
        first.write_all(&payload[..65536]).unwrap();
        drop(first);
        let (mut next, header) = request(&server);
        assert!(header.contains("range: bytes=65536-"), "{header}");
        next.write_all(b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 65536-1048575/1048576\r\nContent-Length: 983040\r\n\r\n").unwrap();
        next.write_all(&payload[65536..]).unwrap();
    });
    ctx.fetch(&a).unwrap();
    worker.join().unwrap();
    assert!(ctx.verified(&a, &ctx.resolve(&a.path).unwrap()).unwrap());
    ctx.fetch(&a).unwrap(); // verified cache hits must not add another row.
    let rows = serde_json::json!(ctx.history.snapshot());
    assert_eq!(rows.as_array().unwrap().len(), 1);
    assert_eq!(rows[0]["state"], "done");
    assert_eq!(rows[0]["total"], 1048576);
    assert_eq!(rows[0]["bytes"], 1048576);
    assert_eq!(rows[0]["title"], "test.jar");
    assert!(!valid_range(Some("bytes 1-9/10"), 2, Some(10)));
}

#[test]
fn handles_retry_after_corrupt_cache_and_wrong_body() {
    let (_temp, ctx, server) = harness();
    let a = artifact(b"ok");
    let dst = ctx.resolve(&a.path).unwrap();
    atomic_write(&dst, b"").unwrap();
    let worker = std::thread::spawn(move || {
        request(&server)
            .0
            .write_all(
                b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 0\r\nContent-Length: 0\r\n\r\n",
            )
            .unwrap();
        for body in ["no", "ok"] {
            let (mut client, _) = request(&server);
            write!(client, "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{body}").unwrap();
        }
    });
    ctx.fetch(&a).unwrap();
    worker.join().unwrap();
    assert_eq!(fs::read(&dst).unwrap(), b"ok");
    let mut unpinned = a.clone();
    unpinned.size = None;
    unpinned.sha1 = None;
    atomic_write(&ctx.receipt(&unpinned).unwrap(), &[255; 64]).unwrap();
    assert!(!ctx.verified(&unpinned, &dst).unwrap());
    atomic_write(&dst, b"").unwrap();
    assert!(!ctx.verified(&unpinned, &dst).unwrap());
}

#[test]
fn bad_hash_never_replaces_existing_file() {
    let (_temp, ctx, server) = harness();
    let a = artifact(b"new");
    let dst = ctx.resolve(&a.path).unwrap();
    atomic_write(&dst, b"old").unwrap();
    let worker = std::thread::spawn(move || {
        for _ in 0..3 {
            request(&server)
                .0
                .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nbad")
                .unwrap();
        }
    });
    assert!(ctx.fetch(&a).unwrap_err().contains("сумма"));
    worker.join().unwrap();
    assert_eq!(fs::read(&dst).unwrap(), b"old");
    assert_eq!(
        serde_json::json!(ctx.history.snapshot())[0]["state"],
        "failed"
    );
    assert_eq!(fs::read_dir(dst.parent().unwrap()).unwrap().count(), 1);
}

fn forge_artifact(body: &[u8]) -> Artifact {
    let mut a = artifact(body);
    a.url = "https://maven.minecraftforge.net/releases/net/minecraftforge/forge/1/demo.jar".into();
    a
}

#[test]
fn forge_mirrors_only_for_pinned_binaries() {
    let mut a = forge_artifact(b"jar");
    let list = sources(&a).unwrap();
    assert_eq!(list.len(), 4);
    assert_eq!(
        list[3].as_str(),
        "https://maven.creeperhost.net/net/minecraftforge/forge/1/demo.jar"
    );
    assert!(!allowed(&list[3]));
    assert_eq!(list[0].as_str(), a.url);
    assert_eq!(list[1].as_str(),"https://repo.spongepowered.org/repository/maven-public/net/minecraftforge/forge/1/demo.jar");
    assert_eq!(
        list[2].as_str(),
        "https://maven.neoforged.net/releases/net/minecraftforge/forge/1/demo.jar"
    );
    // Reserve hosts are generated here. No new arbitrary source or redirect permissions.
    assert!(source(list[1].as_str()).is_err());
    assert!(!allowed(&list[1]));
    a.url = "https://files.minecraftforge.net/maven/net/minecraftforge/forge/1/demo.jar".into();
    assert_eq!(sources(&a).unwrap(), list);
    for suffix in [
        "maven-metadata.xml",
        "a.jar.sha1",
        "a.jar?secret=1",
        "a.zip#fragment",
        "a%2fb.jar",
        "profile.json",
    ] {
        a.url = format!("https://maven.minecraftforge.net/x/{suffix}");
        assert!(!sources(&a).is_ok_and(|v| v.len() > 1));
    }
    a.url =
        "https://maven.minecraftforge.net/de/oceanlabs/mcp/mcp_config/1/mcp_config-1.zip".into();
    assert_eq!(sources(&a).unwrap().len(), 4);
    a.sha1 = Some("abc".into());
    assert_eq!(sources(&a).unwrap().len(), 1);
    a.sha1 = None;
    assert_eq!(sources(&a).unwrap().len(), 1);
    assert_eq!(sources(&artifact(b"x")).unwrap().len(), 1);
}

#[test]
fn forge_network_failure_then_bad_mirror_then_valid_jar() {
    let (_temp, ctx, server) = harness();
    let mut a = forge_artifact(b"jar");
    let dst = ctx.resolve(&a.path).unwrap();
    atomic_write(&dst, b"old").unwrap();
    let worker = std::thread::spawn(move || {
        let (first, headers) = request(&server);
        assert!(headers.starts_with("get /maven.minecraftforge.net/"));
        drop(first);
        for (host, body) in [
            ("repo.spongepowered.org", "bad"),
            ("maven.neoforged.net", "jar"),
            ("maven.neoforged.net", "jar"),
        ] {
            let (mut client, headers) = request(&server);
            assert!(headers.starts_with(&format!("get /{host}/")));
            write!(
                client,
                "HTTP/1.1 200 OK\r\nContent-Length: 3\r\nConnection: close\r\n\r\n{body}"
            )
            .unwrap();
        }
    });
    ctx.fetch(&a).unwrap();
    assert_eq!(fs::read(&dst).unwrap(), b"jar");
    // The following file in this operation needn't wait on an unreachable host.
    a.url = a.url.replace("demo.jar", "other.jar");
    a.path = "libs/other.jar".into();
    ctx.fetch(&a).unwrap();
    worker.join().unwrap();
    assert_eq!(fs::read(ctx.resolve(&a.path).unwrap()).unwrap(), b"jar");
}

#[test]
fn forged_mirror_body_is_never_published() {
    let (_temp, ctx, server) = harness();
    let a = forge_artifact(b"jar");
    let dst = ctx.resolve(&a.path).unwrap();
    atomic_write(&dst, b"old").unwrap();
    let worker = std::thread::spawn(move || {
        for _ in 0..4 {
            let (mut client, _) = request(&server);
            client
                .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nbad")
                .unwrap();
        }
    });
    let error = ctx.fetch(&a).unwrap_err();
    worker.join().unwrap();
    assert!(error.contains("сумма") && error.contains("repo.spongepowered.org"));
    assert_eq!(fs::read(&dst).unwrap(), b"old");
    assert!(ctx.preferred().mirror.is_empty());
}

#[test]
fn inventory_includes_verified_cache_hits_and_generated_files() {
    let (_temp, ctx, _) = harness();
    let a = forge_artifact(b"jar");
    atomic_write(&ctx.resolve(&a.path).unwrap(), b"jar").unwrap();
    ctx.clone().fetch(&a).unwrap();
    ctx.write(Path::new("versions/test.json"), b"{}").unwrap();
    let seen = ctx.inventory.lock().unwrap();
    assert_eq!(seen.len(), 2);
    assert!(seen.contains(&a.path) && seen.contains(Path::new("versions/test.json")));
}

fn package(body: &[u8]) -> Artifact {
    let mut a = artifact(body);
    a.path = "versions/1.20.1/1.20.1.json".into();
    a.url = format!(
        "https://piston-meta.mojang.com/v1/packages/{}/1.20.1.json",
        a.sha1.as_deref().unwrap()
    );
    a
}

#[test]
fn mojang_retries_only_pinned_content_addresses() {
    let mut a = package(b"json");
    let list = sources(&a).unwrap();
    assert_eq!(list.len(), 2);
    assert_eq!(
        list[1].as_str(),
        a.url.replace("piston-meta", "launchermeta")
    );
    let digest = a.sha1.clone().unwrap();
    for suffix in [
        "wrong-sha/1.20.1.json",
        &format!("{digest}/one/two.json"),
        &format!("{digest}/one%2ftwo.json"),
        &format!("{digest}/test.json?key=private"),
        &format!("{digest}/test.exe"),
    ] {
        a.url = format!("https://piston-meta.mojang.com/v1/packages/{suffix}");
        assert_eq!(sources(&a).unwrap().len(), 1);
    }
    a.url = format!("https://piston-data.mojang.com/v1/objects/{digest}/javaw.exe");
    let list = sources(&a).unwrap();
    assert_eq!(list.len(), 2);
    assert_eq!(list[1].as_str(), a.url.replace("piston-data", "launcher"));
    a.sha1 = None;
    assert_eq!(sources(&a).unwrap().len(), 1);
}

#[test]
fn mojang_alias_is_verified_and_remembered_per_origin() {
    let (_temp, ctx, server) = harness();
    let mut a = package(b"json");
    let worker = std::thread::spawn(move || {
        let (mut client, headers) = request(&server);
        assert!(headers.starts_with("get /piston-meta.mojang.com/"));
        write!(
            client,
            "HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
        )
        .unwrap();
        drop(client);
        for host in [
            "launchermeta.mojang.com",
            "launchermeta.mojang.com",
            "piston-data.mojang.com",
        ] {
            let (mut client, headers) = request(&server);
            assert!(headers.starts_with(&format!("get /{host}/")));
            write!(
                client,
                "HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\njson"
            )
            .unwrap();
        }
    });
    ctx.fetch(&a).unwrap();
    a.path = "versions/check2.json".into();
    ctx.clone().fetch(&a).unwrap();
    a.path = "versions/check3.jar".into();
    a.url = format!(
        "https://piston-data.mojang.com/v1/objects/{}/client.jar",
        a.sha1.as_deref().unwrap()
    );
    ctx.fetch(&a).unwrap();
    worker.join().unwrap();
}

#[test]
fn corrupted_alias_cannot_replace_the_local_manifest() {
    let (_temp, ctx, server) = harness();
    let a = package(b"json");
    let dst = ctx.resolve(&a.path).unwrap();
    atomic_write(&dst, b"keep").unwrap();
    let worker = std::thread::spawn(move || {
        for _ in 0..2 {
            let (mut stream, _) = request(&server);
            write!(
                stream,
                "HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nfake"
            )
            .unwrap();
        }
    });
    let err = ctx.fetch(&a).unwrap_err();
    worker.join().unwrap();
    assert!(
        err.contains("launchermeta.mojang.com") && err.contains("сумма") && !err.contains("Forge")
    );
    assert_eq!(fs::read(dst).unwrap(), b"keep");
    assert!(ctx.preferred().mirror.is_empty());
}

#[test]
fn network_modes_are_explicit_and_have_no_hidden_proxy_fallback() {
    let temp = tempfile::tempdir().unwrap();
    for (mode, wire, direct, alternate) in [
        (NetworkMode::Auto, "auto", false, true),
        (NetworkMode::Direct, "direct", true, false),
        (NetworkMode::System, "system", false, false),
    ] {
        assert_eq!(serde_json::to_value(mode).unwrap(), wire);
        let ctx = Ctx::with_network(
            temp.path().into(),
            Arc::new(AtomicBool::new(false)),
            mode,
            |_, _, _| {},
        )
        .unwrap();
        assert_eq!(ctx.primary.direct, direct);
        assert_eq!(
            ctx.alternate.as_ref().is_some_and(|route| route.direct),
            alternate
        );
    }
    assert_eq!(NetworkMode::default(), NetworkMode::Auto);
    assert!(serde_json::from_str::<NetworkMode>("\"http://proxy\"").is_err());
}

#[test]
fn real_connect_proxy_error_is_redacted_in_system_mode() {
    let dir = tempfile::tempdir().unwrap();
    let mut ctx = Ctx::with_network(
        dir.path().into(),
        Arc::new(AtomicBool::new(false)),
        NetworkMode::System,
        |_, _, _| {},
    )
    .unwrap();
    let proxy = TcpListener::bind("127.0.0.1:0").unwrap();
    let proxy_url = format!(
        "http://dummy-user:dummy-secret@{}",
        proxy.local_addr().unwrap()
    );
    ctx.primary.client = Client::builder()
        .https_only(true)
        .proxy(reqwest::Proxy::https(proxy_url).unwrap())
        .build()
        .unwrap();
    ctx.primary.other_tls = None;
    let worker = std::thread::spawn(move || {
        let (mut client, headers) = request(&proxy);
        assert!(headers.starts_with("connect piston-meta.mojang.com:443 "));
        write!(client,"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm=\"test\"\r\nConnection: close\r\nContent-Length: 0\r\n\r\n").unwrap();
    });
    let err = ctx
        .bytes("https://piston-meta.mojang.com/test?key=private", 1024)
        .unwrap_err();
    worker.join().unwrap();
    assert!(
        err.contains("Прокси") && err.contains("piston-meta.mojang.com"),
        "{err}"
    );
    assert!(!err.contains("dummy") && !err.contains("private") && !err.contains("127.0.0.1"));
}

#[test]
fn auto_retries_a_broken_proxy_and_reuses_the_direct_connection_for_one_host() {
    let (_temp, mut ctx, server) = harness();
    let proxy = TcpListener::bind("127.0.0.1:0").unwrap();
    ctx.alternate = Some(Route {
        direct: true,
        ..ctx.primary.clone()
    });
    ctx.primary.client = Client::builder()
        .proxy(reqwest::Proxy::all(format!("http://{}", proxy.local_addr().unwrap())).unwrap())
        .build()
        .unwrap();
    let a = package(b"json");
    let worker = std::thread::spawn(move || {
        let (mut client, headers) = request(&proxy);
        assert!(
            headers.starts_with("get http://127.0.0.1:")
                && headers.contains("/piston-meta.mojang.com/")
        );
        write!(client,"HTTP/1.1 407 Proxy Authentication Required\r\nConnection: close\r\nContent-Length: 0\r\n\r\n").unwrap();
        drop(client);
        for _ in 0..2 {
            let (mut c, h) = request(&server);
            assert!(
                h.starts_with("get /piston-meta.mojang.com/") && !h.contains("proxy-authorization")
            );
            write!(
                c,
                "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 4\r\n\r\njson"
            )
            .unwrap();
        }
        let (mut c, h) = request(&proxy);
        assert!(h.contains("/libraries.minecraft.net/"));
        write!(
            c,
            "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 3\r\n\r\nabc"
        )
        .unwrap();
    });
    ctx.fetch(&a).unwrap();
    assert!(ctx.preferred().direct.contains("piston-meta.mojang.com"));
    assert_eq!(ctx.bytes(&a.url, 1024).unwrap(), b"json");
    assert_eq!(
        ctx.bytes("https://libraries.minecraft.net/test", 1024)
            .unwrap(),
        b"abc"
    );
    worker.join().unwrap();
}

#[test]
fn auto_retries_connection_refused_without_leaking_proxy_credentials() {
    let (_temp, mut ctx, server) = harness();
    let proxy = TcpListener::bind("127.0.0.1:0").unwrap();
    ctx.alternate = Some(Route {
        direct: true,
        ..ctx.primary.clone()
    });
    ctx.primary.client = Client::builder()
        .proxy(
            reqwest::Proxy::all(format!(
                "http://dummy:dummy@{}",
                proxy.local_addr().unwrap()
            ))
            .unwrap(),
        )
        .build()
        .unwrap();
    drop(proxy);
    let worker = std::thread::spawn(move || {
        let (mut c, h) = request(&server);
        assert!(!h.contains("dummy") && !h.contains("proxy-authorization"));
        write!(
            c,
            "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 4\r\n\r\njson"
        )
        .unwrap();
    });
    ctx.fetch(&package(b"json")).unwrap();
    worker.join().unwrap();
}

#[test]
fn connect_resets_do_not_implicate_the_users_proxy_configuration() {
    for detail in [
        "tunnel error: unexpected end of file",
        "tunnel error: io error establishing tunnel connection reset by peer",
        "os error 10054",
    ] {
        let issue = classify_detail(detail, true);
        assert_eq!(issue, Failure::Interrupted);
        assert!(issue.transient());
    }
    assert_eq!(
        classify_detail("reqwest::proxy::matcher connection failed", true),
        Failure::Connect
    );
    assert_eq!(
        classify_detail("tunnel error: proxy authorization required", true),
        Failure::ProxyAuth
    );
    assert_eq!(
        classify_detail("tunnel error: unsuccessful", true),
        Failure::Proxy
    );
    assert!(!Failure::ProxyAuth.transient());
    assert!(!Failure::Certificate.transient());
    assert!(!Failure::Interrupted.retry_after(Some(Failure::ProxyAuth)));
    assert!(!Failure::Certificate.retry_after(Some(Failure::Interrupted)));
    assert!(Failure::Dns.retry_after(Some(Failure::Interrupted)));
}

#[test]
fn both_mojang_hosts_temporarily_unreachable_then_original_recovers() {
    let (_temp, ctx, server) = harness();
    let mut a = artifact(b"data");
    a.url = format!(
        "https://piston-data.mojang.com/v1/objects/{}/splashscreen.dll",
        a.sha1.as_deref().unwrap()
    );
    let worker = std::thread::spawn(move || {
        let (first, headers) = request(&server);
        assert!(headers.starts_with("get /piston-data.mojang.com/"));
        drop(first);
        let (mut second, headers) = request(&server);
        assert!(headers.starts_with("get /launcher.mojang.com/"));
        write!(
            second,
            "HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
        )
        .unwrap();
        drop(second);
        let (mut third, headers) = request(&server);
        assert!(headers.starts_with("get /piston-data.mojang.com/"));
        write!(
            third,
            "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 4\r\n\r\ndata"
        )
        .unwrap();
    });
    let started = Instant::now();
    ctx.fetch(&a).unwrap();
    assert!(started.elapsed() >= Duration::from_millis(700));
    worker.join().unwrap();
    assert_eq!(fs::read(ctx.resolve(&a.path).unwrap()).unwrap(), b"data");
}

#[test]
fn only_temporary_failures_are_retried_after_a_mirror_round() {
    let (_temp, ctx, server) = harness();
    let a = package(b"json");
    let worker = std::thread::spawn(move || {
        let (mut first, _) = request(&server);
        write!(
            first,
            "HTTP/1.1 404 Not Found\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
        )
        .unwrap();
        drop(first);
        for body in ["j", "json"] {
            let (mut c, h) = request(&server);
            assert!(h.starts_with("get /launchermeta.mojang.com/"));
            write!(
                c,
                "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 4\r\n\r\n{body}"
            )
            .unwrap();
        }
    });
    ctx.fetch(&a).unwrap();
    worker.join().unwrap();
    assert_eq!(fs::read(ctx.resolve(&a.path).unwrap()).unwrap(), b"json");
}

#[test]
fn interrupted_system_connection_is_retried_if_the_direct_route_also_fails() {
    let (_temp, mut ctx, server) = harness();
    ctx.alternate = Some(Route {
        direct: true,
        ..ctx.primary.clone()
    });
    let proxy = TcpListener::bind("127.0.0.1:0").unwrap();
    ctx.primary.client = Client::builder()
        .proxy(reqwest::Proxy::all(format!("http://{}", proxy.local_addr().unwrap())).unwrap())
        .build()
        .unwrap();
    let worker = std::thread::spawn(move || {
        drop(request(&proxy));
        drop(request(&server));
        let (mut c, _) = request(&proxy);
        write!(
            c,
            "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 4\r\n\r\nokay"
        )
        .unwrap();
    });
    assert_eq!(
        ctx.bytes("https://libraries.minecraft.net/test", 16)
            .unwrap(),
        b"okay"
    );
    worker.join().unwrap();
}

// Mirror a default pair of sibling installations. All network fallbacks in
// these tests are directed at a loopback listener by harness().
fn legacy_fixture() -> (tempfile::TempDir, Ctx, TcpListener, PathBuf, PathBuf) {
    let (tmp, mut ctx, server) = harness();
    let data = tmp.path().join("BlockHarbor-4");
    let cache = tmp.path().join("BlockHarbor/game-cache");
    ctx.root = data.join("game");
    fs::create_dir_all(&ctx.root).unwrap();
    fs::create_dir_all(&cache).unwrap();
    crate::profiles::state(&data).unwrap();
    (tmp, ctx, server, data, cache)
}

#[test]
fn legacy_cache_requires_explicit_opt_in_and_cannot_override_the_path() {
    let (_tmp, ctx, _server, data, cache) = legacy_fixture();
    assert!(ctx.clone().with_legacy_cache(&data).legacy_cache.is_none());
    crate::profiles::save_key(&data, "bh4:cache:3x", "D:/elsewhere").unwrap();
    assert!(ctx.clone().with_legacy_cache(&data).legacy_cache.is_none());
    crate::profiles::save_key(&data, "bh4:cache:3x", "1").unwrap();
    assert!(ctx.clone().with_legacy_cache(&cache).legacy_cache.is_none());
    assert_eq!(ctx.with_legacy_cache(&data).legacy_cache, Some(cache));
}

#[test]
fn legacy_cache_reuses_pinned_mojang_assets_and_java_without_network_or_links() {
    let (_tmp, ctx, server, data, cache) = legacy_fixture();
    drop(server);
    crate::profiles::save_key(&data, "bh4:cache:3x", "1").unwrap();
    let ctx = ctx.with_legacy_cache(&data);
    let mut a = artifact(b"abc");
    let sha = a.sha1.clone().unwrap();
    let key = format!("{}/{sha}", &sha[..2]);
    for (name, url) in [
        (
            format!("assets/objects/{key}"),
            format!("https://resources.download.minecraft.net/{key}"),
        ),
        (
            "libraries/example/1/test.jar".into(),
            "https://libraries.minecraft.net/example/1/test.jar".into(),
        ),
        (
            "versions/1/1.jar".into(),
            format!("https://piston-data.mojang.com/v1/objects/{sha}/client.jar"),
        ),
        (
            "runtime/java-runtime-gamma/windows-x64/java-runtime-gamma/bin/javaw.exe".into(),
            format!("https://piston-data.mojang.com/v1/objects/{sha}/javaw.exe"),
        ),
    ] {
        a.path = PathBuf::from(name);
        a.url = url;
        let old = cache.join(&a.path);
        let new = ctx.resolve(&a.path).unwrap();
        atomic_write(&old, b"abc").unwrap();
        ctx.fetch(&a).unwrap();
        assert_eq!(fs::read(&new).unwrap(), b"abc");
        fs::write(&new, b"xyz").unwrap();
        assert_eq!(fs::read(old).unwrap(), b"abc");
    }
    assert!(!ctx.root.join(".verified").exists());
    assert!(!cache.join(".verified").exists());
}

#[test]
fn legacy_cache_ignores_corruption_and_falls_back_to_the_regular_downloader() {
    let (_tmp, ctx, server, data, cache) = legacy_fixture();
    crate::profiles::save_key(&data, "bh4:cache:3x", "1").unwrap();
    let ctx = ctx.with_legacy_cache(&data);
    let mut a = artifact(b"new");
    a.path = "libraries/test.jar".into();
    let old = cache.join(&a.path);
    atomic_write(&old, b"bad").unwrap();
    let worker = std::thread::spawn(move || {
        request(&server)
            .0
            .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nnew")
            .unwrap();
    });
    ctx.fetch(&a).unwrap();
    let out = ctx.resolve(&a.path).unwrap();
    assert_eq!(fs::read(&out).unwrap(), b"new");
    assert_eq!(fs::read(old).unwrap(), b"bad");
    assert_eq!(fs::read_dir(out.parent().unwrap()).unwrap().count(), 1);
    worker.join().unwrap();
}

#[test]
fn legacy_cache_rejects_receipts_unpinned_files_foreign_urls_and_links() {
    let (_tmp, ctx, server, data, cache) = legacy_fixture();
    drop(server);
    crate::profiles::save_key(&data, "bh4:cache:3x", "1").unwrap();
    let ctx = ctx.with_legacy_cache(&data);
    let mut a = artifact(b"abc");
    a.path = "libraries/test.jar".into();
    let old = cache.join(&a.path);
    let out = ctx.resolve(&a.path).unwrap();
    atomic_write(&old, b"abc").unwrap();
    fs::create_dir_all(out.parent().unwrap()).unwrap();
    let misses = |item: &Artifact| {
        assert!(!ctx
            .reuse_legacy(item, &source(&item.url).unwrap(), &out)
            .unwrap());
        assert!(!out.exists());
    };
    misses(&Artifact {
        sha1: None,
        ..a.clone()
    });
    misses(&Artifact {
        size: None,
        ..a.clone()
    });
    misses(&Artifact {
        size: Some(4),
        ..a.clone()
    });
    misses(&Artifact {
        url: "https://maven.minecraftforge.net/a.jar".into(),
        ..a.clone()
    });
    for path in [".verified/stamp", "runtime/tmp.exe", "other/secret"] {
        atomic_write(&cache.join(path), b"abc").unwrap();
        misses(&Artifact {
            path: path.into(),
            ..a.clone()
        });
    }
    assert!(ctx
        .fetch(&Artifact {
            url: "https://example.invalid/a.jar".into(),
            ..a.clone()
        })
        .is_err());
    assert!(!out.exists());
    fs::hard_link(&old, cache.join("linked.jar")).unwrap();
    misses(&a);
    #[cfg(unix)]
    {
        fs::remove_file(&old).unwrap();
        std::os::unix::fs::symlink(cache.join("linked.jar"), &old).unwrap();
        misses(&a);
        let held = cache.with_file_name("original");
        fs::rename(&cache, &held).unwrap();
        std::os::unix::fs::symlink(&held, &cache).unwrap();
        assert!(ctx.clone().with_legacy_cache(&data).legacy_cache.is_none());
    }
}
