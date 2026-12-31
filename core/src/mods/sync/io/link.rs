//! Only the guest can initiate a manifest URL. Each redirect is a new trust
//! decision. Never show a query, signed redirect URL, or credentials in logs.
use super::{check, Work, MAX_BYTES, SIZE};
use crate::{disk, packs::download::Route, transfer::Failure, NetworkMode, Result};
use reqwest::{header, Response};
use std::net::{IpAddr, SocketAddr};
use std::time::Duration;
use url::{Host, Url};

const INVALID: &str =
    "Для манифеста нужна открытая HTTPS-ссылка без логина и пароля на общедоступном сервере.";
const DNS: &str =
    "Не удалось определить публичный адрес сервера. Проверь ссылку и подключение к сети.";
const TIMEOUT: &str = "Истекло время загрузки манифеста. Повтори попытку или выбери файл на диске.";
const REDIRECTS: usize = 5;

fn public(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v) => !matches!(
            v.octets(),
            [0 | 10 | 127 | 224..=255, ..]
                | [100, 64..=127, ..]
                | [169, 254, ..]
                | [172, 16..=31, ..]
                | [192, 0, 0 | 2, _]
                | [192, 88, 99, _]
                | [192, 168, ..]
                | [198, 18 | 19, ..]
                | [198, 51, 100, _]
                | [203, 0, 113, _]
        ),
        // Only ordinary global unicast. Exclude transition mechanisms that
        // can encode an internal IPv4 address, special ranges and examples.
        IpAddr::V6(v) => {
            matches!(v.segments(), [0x2000..=0x3fff, ..])
                && !matches!(
                    v.segments(),
                    [0x2001, 0..=0x01ff | 0x0db8, ..] | [0x2002, ..] | [0x3fff, 0..=0xfff, ..]
                )
        }
    }
}

fn target(raw: &str, from: Option<&Url>) -> Result<Url> {
    let https = raw
        .get(..8)
        .is_some_and(|s| s.eq_ignore_ascii_case("https://"));
    let authority = if https {
        Some(&raw[8..])
    } else if from.is_some()
        && !raw
            .split(['/', '?', '#'])
            .next()
            .is_some_and(|p| p.contains(':'))
    {
        raw.strip_prefix("//")
    } else {
        return Err(INVALID.into());
    };
    if raw.is_empty()
        || raw.len() > 8192
        || raw.contains('\\')
        || raw.chars().any(|c| c.is_control() || c.is_whitespace())
        || authority.is_some_and(|s| {
            let host = s.split(['/', '?', '#']).next().unwrap_or_default();
            host.is_empty() || host.contains('@')
        })
    {
        return Err(INVALID.into());
    }
    let url = match from {
        Some(previous) => previous.join(raw),
        None => Url::parse(raw),
    }
    .map_err(|_| INVALID)?;
    let allowed = match url.host() {
        Some(Host::Domain(host)) => {
            host.len() <= 253
                && host.contains('.')
                && host.split('.').all(|part| {
                    (1..=63).contains(&part.len())
                        && !part.starts_with('-')
                        && !part.ends_with('-')
                        && part.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-')
                })
                && ![
                    ".localhost",
                    ".local",
                    ".localdomain",
                    ".internal",
                    ".lan",
                    ".home",
                    ".arpa",
                    ".invalid",
                    ".onion",
                    ".test",
                ]
                .iter()
                .any(|suffix| host.ends_with(suffix))
        }
        Some(Host::Ipv4(ip)) => public(ip.into()),
        Some(Host::Ipv6(ip)) => public(ip.into()),
        None => false,
    };
    if !allowed
        || url.scheme() != "https"
        || url.port().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
        || url.as_str().len() > 8192
    {
        return Err(INVALID.into());
    }
    Ok(url)
}

fn approved(addresses: &[SocketAddr]) -> Result<()> {
    if addresses.is_empty() {
        return Err(DNS.into());
    }
    if addresses.iter().any(|addr| !public(addr.ip())) {
        return Err(INVALID.into());
    }
    Ok(())
}

async fn send(url: &Url, mode: NetworkMode) -> Result<Response> {
    // Pin the checked results for direct connections. A configured HTTPS
    // proxy manages its own name resolution, after the same local preflight.
    let mut addresses = Vec::new();
    let pin = if let Some(Host::Domain(host)) = url.host() {
        addresses.extend(
            tokio::net::lookup_host((host, 443))
                .await
                .map_err(|_| DNS)?,
        );
        approved(&addresses)?;
        Some((host, addresses.as_slice()))
    } else {
        None
    };
    let route = Route::pinned(mode == NetworkMode::Direct, pin)?;
    let mut response = route.get(url).await;
    if mode == NetworkMode::Auto && matches!(&response,Err(e) if e.transient()) {
        response = Route::pinned(true, pin)?.get(url).await;
    }
    response.map_err(message)
}

fn message(issue: Failure) -> String {
    match issue {
        Failure::Dns => DNS,
        Failure::Timeout => TIMEOUT,
        Failure::Certificate => {
            "Не удалось проверить сертификат сервера манифеста. Проверь дату и время."
        }
        Failure::ProxyAuth => "Прокси запросил авторизацию. Проверь настройки прокси Windows.",
        Failure::Proxy => "Прокси не смог открыть манифест. Проверь настройки прокси Windows.",
        Failure::Interrupted => "Загрузка манифеста прервалась. Повтори попытку.",
        Failure::Tls | Failure::Connect => {
            "Не удалось получить манифест по HTTPS. Проверь ссылку и подключение к сети."
        }
    }
    .into()
}

async fn body(mut response: Response) -> Result<Vec<u8>> {
    if response
        .content_length()
        .is_some_and(|size| !(1..=MAX_BYTES as u64).contains(&size))
    {
        return Err(SIZE.into());
    }
    let mut bytes = vec![];
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| "Загрузка манифеста прервалась.")?
    {
        if chunk.len() > MAX_BYTES - bytes.len() {
            return Err(SIZE.into());
        }
        bytes.extend_from_slice(&chunk);
    }
    if bytes.is_empty() {
        return Err(SIZE.into());
    }
    Ok(bytes)
}

async fn read(mut url: Url, mode: NetworkMode) -> Result<Vec<u8>> {
    for hop in 0..=REDIRECTS {
        let response = send(&url, mode).await?;
        match response.status().as_u16() {
            200 => return body(response).await,
            301 | 302 | 303 | 307 | 308 if hop < REDIRECTS => {
                let location = response
                    .headers()
                    .get(header::LOCATION)
                    .and_then(|v| v.to_str().ok())
                    .ok_or(INVALID)?;
                url = target(location, Some(&url))?;
            }
            300..=399 => {
                return Err("Не удалось проверить перенаправление ссылки на манифест.".into())
            }
            407 => return Err(message(Failure::ProxyAuth)),
            status => {
                return Err(format!(
                    "Сервер манифеста вернул HTTP {status}. Проверь доступ к файлу."
                ))
            }
        }
    }
    Err(INVALID.into())
}

pub(super) fn get(work: &Work, raw: &str) -> Result<Vec<u8>> {
    let url = target(raw, None)?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(disk)?;
    let result = runtime.block_on(async {
        let mut op = std::pin::pin!(tokio::time::timeout(
            Duration::from_secs(30),
            read(url, work.mode)
        ));
        loop {
            check(&work.stop)?;
            if let Ok(result) = tokio::time::timeout(Duration::from_millis(100), &mut op).await {
                check(&work.stop)?;
                return result.map_err(|_| TIMEOUT)?;
            }
        }
    });
    // The OS resolver can outlive a cancellation. Do not wait for a pending
    // DNS thread here. Only the cancelled task could have issued an HTTP call.
    runtime.shutdown_background();
    result
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn manifest_redirect_revalidates_scheme_authority_and_public_destination() {
        let base = target(
            "https://example.org/path/guest.bhsync.json?invite=private",
            None,
        )
        .unwrap();
        assert_eq!(
            target("../next", Some(&base)).unwrap().as_str(),
            "https://example.org/next"
        );
        assert!(target("https://cdn.example.org/file", Some(&base)).is_ok());
        for url in [
            "http://example.org/a",
            "https:example.org",
            "https:///example.org",
            "//localhost/a",
            "https://@example.org/",
            "https://user:password@example.org/",
            "https://x.local/",
            "https://localhost./",
            "https://127.1/",
            "https://0x7f000001/",
            "https://[::1]/",
            "https://[::ffff:7f00:1]/",
            "https://169.254.169.254/",
            "https://100.64.1.1/",
            "https://[2002:c0a8:101::]/",
            "https://[2001:db8::1]/",
            "https://[fc00::]/",
            "https://192.168.10.1/",
            "https://10.2.0.8/",
            "https://172.31.0.1/",
            "https://x.localhost/",
            "https://[fe80::1]/",
            "https://example.org:8080/a",
            "https://example.org/a#token",
            "https://example.org/\\secret",
            "file:///tmp/evil",
            "https://example.org/a\nsecret",
        ] {
            assert!(target(url, None).is_err(), "{url}");
            assert!(target(url, Some(&base)).is_err(), "{url}");
        }
        assert!(target("//example.org", None).is_err());
    }
    #[test]
    fn reject_empty_or_mixed_private_and_public_dns_answers() {
        let a = "8.8.8.8:443".parse().unwrap();
        let b = "[2606:4700:4700::1111]:443".parse().unwrap();
        assert!(approved(&[a, b]).is_ok());
        assert!(approved(&[]).is_err());
        assert!(approved(&[a, "127.0.0.1:443".parse().unwrap()]).is_err());
    }
    #[test]
    fn manifest_limit_applies_to_streams_without_size_header() {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        for n in [0, 1, MAX_BYTES, MAX_BYTES + 1] {
            let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
            let url = format!("http://{}/manifest", listener.local_addr().unwrap());
            let writer = std::thread::spawn(move || {
                use std::io::{BufRead, BufReader, Write};
                let (mut client, _) = listener.accept().unwrap();
                client
                    .set_read_timeout(Some(Duration::from_secs(5)))
                    .unwrap();
                let mut reader = BufReader::new(&client);
                let mut line = String::new();
                while reader.read_line(&mut line).unwrap() > 2 {
                    line.clear();
                }
                write!(client, "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n").unwrap();
                let _ = client.write_all(&vec![b'x'; n]);
            });
            let client = reqwest::Client::builder()
                .no_proxy()
                .timeout(Duration::from_secs(5))
                .build()
                .unwrap();
            let reply = rt.block_on(async { client.get(url).send().await }).unwrap();
            assert_eq!(
                rt.block_on(body(reply)).is_ok(),
                (1..=MAX_BYTES).contains(&n)
            );
            writer.join().unwrap();
        }
    }
}
