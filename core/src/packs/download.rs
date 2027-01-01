//! Client pack sources are deliberately separate from launcher/game downloads.
//! Only the hash names a cache entry. Interruptions never publish partial files,
//! and even an offline cache hit is rehashed before use.
use crate::{
    disk, ensure_real, linked,
    profiles::one_link,
    publish,
    transfer::{classify, network_message, Failure},
    NetworkMode, Result,
};
use reqwest::{header, Client, Response};
use sha2::{Digest, Sha512};
use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use std::time::Duration;
use url::Url;

mod manifest;
pub(super) use manifest::Manifest;
use manifest::{Attempt, Cache};

const LIMIT: u64 = 512 * 1024 * 1024;
const MAX_REDIRECTS: usize = 5;
const INVALID: &str = "В сборке указан недопустимый источник файла.";
const MISMATCH: &str = "Размер или SHA-512 файла не совпадает с описанием сборки.";
const INTERRUPTED: &str = "Импорт сборки отменён.";
const CACHE: &str = "Проверь доступ к кэшу файлов сборок BlockHarbor.";

fn check(stop: &AtomicBool) -> Result<()> {
    if stop.load(Ordering::Acquire) {
        return Err(INTERRUPTED.into());
    }
    Ok(())
}

fn source(raw: &str, from: Option<&Url>) -> Result<Url> {
    if raw.is_empty()
        || raw.len() > 8192
        || raw.contains('\\')
        || raw.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return Err(INVALID.into());
    }
    // URL parsers also accept forms such as "https:host/path" and silently
    // discard an empty username. An index must provide an explicit authority.
    let absolute = raw
        .get(..8)
        .is_some_and(|s| s.eq_ignore_ascii_case("https://"));
    let authority = if absolute {
        Some(&raw[8..])
    } else if from.is_some() {
        raw.strip_prefix("//")
    } else {
        return Err(INVALID.into());
    };
    if let Some(authority) = authority {
        let host = authority.split(['/', '?', '#']).next().unwrap_or_default();
        if host.is_empty() || host.contains('@') {
            return Err(INVALID.into());
        }
    }
    let url = match from {
        None => Url::parse(raw),
        Some(previous) => previous.join(raw),
    }
    .map_err(|_| INVALID)?;
    let allowed = match url.host_str() {
        Some("cdn.modrinth.com" | "github.com" | "raw.githubusercontent.com" | "gitlab.com") => {
            true
        }
        // A release URL may be exchanged for a short-lived signed asset URL.
        // Never allow these storage hosts to be supplied by an index directly.
        Some("release-assets.githubusercontent.com" | "objects.githubusercontent.com") => {
            from.is_some_and(|p| p.host_str() == Some("github.com"))
                && url.path().starts_with("/github-production-release-asset")
        }
        _ => false,
    };
    if !allowed
        || url.scheme() != "https"
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port().is_some()
        || url.fragment().is_some()
        || url.path() == "/"
        || url.as_str().len() > 8192
    {
        return Err(INVALID.into());
    }
    Ok(url)
}

// Map downloads stay bound to the file ID in the trusted catalogue or API.
// Modpack indexes still have no access to either CurseForge or its CDN.
pub(crate) fn map_location(raw: &str, file: u32) -> Result<Url> {
    let url = Url::parse(raw).map_err(|_| INVALID)?;
    let prefix = format!("/files/{}/{}/", file / 1000, file % 1000);
    let padded = format!("/files/{}/{:03}/", file / 1000, file % 1000);
    if !matches!(
        url.host_str(),
        Some("edge.forgecdn.net" | "mediafilez.forgecdn.net" | "media.forgecdn.net")
    ) || url.scheme() != "https"
        || url.port().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
        || !url
            .path()
            .strip_prefix(&prefix)
            .or_else(|| url.path().strip_prefix(&padded))
            .is_some_and(|name| {
                let lower = name.to_ascii_lowercase();
                !name.contains('/')
                    && !lower.contains("%2f")
                    && !lower.contains("%5c")
                    && lower.ends_with(".zip")
            })
    {
        return Err(INVALID.into());
    }
    Ok(url)
}

fn sources(urls: &[String], sha512: &str, size: u64) -> Result<Vec<Url>> {
    if !(1..=16).contains(&urls.len()) {
        return Err(INVALID.into());
    }
    if !(1..=LIMIT).contains(&size)
        || sha512.len() != 128
        || !sha512.bytes().all(|c| c.is_ascii_hexdigit())
    {
        return Err(MISMATCH.into());
    }
    urls.iter().map(|u| source(u, None)).collect()
}

pub(crate) fn validate(urls: &[String], sha512: &str, size: u64) -> Result<()> {
    sources(urls, sha512, size).map(|_| ())
}

fn cached(
    path: &Path,
    sha512: &str,
    size: u64,
    stop: &AtomicBool,
    mut output: impl Write,
) -> Result<bool> {
    check(stop)?;
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(disk(e)),
        Ok(m) if linked(&m) || !m.is_file() || !one_link(path, &m) => return Err(CACHE.into()),
        Ok(m) if m.len() != size => return Ok(false),
        _ => {}
    }
    let mut file = File::open(path).map_err(disk)?;
    let mut hash = Sha512::new();
    let mut total = 0;
    let mut buf = [0; 65536];
    loop {
        check(stop)?;
        let n = file.read(&mut buf).map_err(disk)?;
        if n == 0 {
            break;
        }
        total += n as u64;
        if total > size {
            return Ok(false);
        }
        hash.update(&buf[..n]);
        output.write_all(&buf[..n]).map_err(disk)?;
    }
    Ok(total == size && hex::encode(hash.finalize()).eq_ignore_ascii_case(sha512))
}

/// Staging is private and discarded as a unit on failure. Never hard-link a
/// mutable instance to the cache, even when both are on the same volume.
pub(crate) fn materialize(
    src: &Path,
    dest: &Path,
    sha512: &str,
    size: u64,
    stop: &AtomicBool,
) -> Result<()> {
    check(stop)?;
    ensure_real(dest)?;
    let mut file = File::create_new(dest).map_err(disk)?;
    let result = cached(src, sha512, size, stop, &mut file).and_then(|ok| {
        if !ok {
            return Err(MISMATCH.into());
        }
        file.flush().map_err(disk)?;
        check(stop)
    });
    if result.is_err() {
        drop(file);
        let _ = fs::remove_file(dest);
    }
    result
}

pub(crate) struct Route {
    client: Client,
    fallback: Option<Client>,
}

impl Route {
    fn new(direct: bool) -> Result<Self> {
        Self::pinned(direct, None)
    }

    pub(crate) fn pinned(
        direct: bool,
        pin: Option<(&str, &[std::net::SocketAddr])>,
    ) -> Result<Self> {
        Self::build(direct, pin, 30, 300)
    }

    // Managed map downloads may resolve several releases before the first
    // byte. Match the API's 70 s resolution and 1 h transfer limits, with
    // room for transport setup. Other downloads retain their normal limits.
    pub(crate) fn managed_maps(direct: bool) -> Result<Self> {
        Self::build(direct, None, 85, 3620)
    }

    fn build(
        direct: bool,
        pin: Option<(&str, &[std::net::SocketAddr])>,
        idle_seconds: u64,
        total_seconds: u64,
    ) -> Result<Self> {
        let builder = || {
            let client = Client::builder()
                .user_agent(concat!(
                    "dedt1mon/BlockHarbor/",
                    env!("CARGO_PKG_VERSION"),
                    " (https://github.com/dedt1mon/BlockHarbor)"
                ))
                .https_only(true)
                .min_tls_version(reqwest::tls::Version::TLS_1_2)
                .redirect(reqwest::redirect::Policy::none())
                .referer(false)
                .retry(reqwest::retry::never())
                .connect_timeout(Duration::from_secs(12))
                .read_timeout(Duration::from_secs(idle_seconds))
                .timeout(Duration::from_secs(total_seconds));
            let client = match pin {
                Some((host, addresses)) => client.resolve_to_addrs(host, addresses),
                None => client,
            };
            if direct {
                client.no_proxy()
            } else {
                client
            }
        };
        let rustls = builder().use_rustls_tls().build();
        #[cfg(windows)]
        let (primary, fallback) = match builder().use_native_tls().build() {
            Ok(system) => (Ok(system), rustls.ok()),
            Err(_) => (rustls, None),
        };
        #[cfg(not(windows))]
        let (primary, fallback) = (rustls, None);
        Ok(Self {
            client: primary.map_err(|_| "Не удалось инициализировать HTTPS.")?,
            fallback,
        })
    }

    pub(crate) async fn get(&self, url: &Url) -> std::result::Result<Response, Failure> {
        self.request(url, None, false).await
    }

    pub(crate) async fn map_post(
        &self,
        url: &Url,
        body: &[u8],
    ) -> std::result::Result<Response, Failure> {
        self.request(url, Some(body), false).await
    }

    async fn request(
        &self,
        url: &Url,
        body: Option<&[u8]>,
        revalidate: bool,
    ) -> std::result::Result<Response, Failure> {
        let get = |client: &Client| {
            let request = match body {
                Some(json) => client
                    .post(url.clone())
                    .header(header::CONTENT_TYPE, "application/json")
                    .body(json.to_owned()),
                None => client.get(url.clone()),
            };
            let request = if revalidate {
                // Revalidate through intermediate caches without ever changing
                // the manifest URL, its signature, or content expectations.
                request
                    .header(header::CACHE_CONTROL, "no-cache")
                    .header(header::PRAGMA, "no-cache")
            } else {
                request
            };
            request.header(header::ACCEPT_ENCODING, "identity").send()
        };
        let first = get(&self.client).await.map_err(|e| classify(&e));
        if let (Err(Failure::Certificate | Failure::Tls | Failure::Connect), Some(other)) =
            (&first, &self.fallback)
        {
            return get(other).await.map_err(|e| classify(&e));
        }
        first
    }
}

pub(crate) struct Downloader {
    root: PathBuf,
    manifest: Option<Manifest>,
    logged: AtomicBool,
    primary: Route,
    direct: Option<Route>,
    runtime: tokio::runtime::Runtime,
    stop: Arc<AtomicBool>,
    // Callers can further restrict an already validated pack redirect.
    redirect_filter: Option<fn(&Url, &Url) -> bool>,
    // Serialize only identical hashes, including two paths in one index.
    locks: Mutex<HashMap<String, Arc<Mutex<()>>>>,
    #[cfg(test)]
    server: Option<std::net::SocketAddr>,
}

// Try other listed mirrors on a source error, but stop on a bad redirect,
// cancellation or a local filesystem error. Never surface signed URLs.
enum Problem {
    Fatal(String),
    Mirror(String),
    Integrity(String),
    Retry(String, Duration),
    Connect(Failure, String),
}
impl From<String> for Problem {
    fn from(value: String) -> Self {
        Self::Fatal(value)
    }
}
type Reply<T> = std::result::Result<T, Problem>;

impl Downloader {
    pub(crate) fn with_redirect_filter(mut self, filter: fn(&Url, &Url) -> bool) -> Self {
        self.redirect_filter = Some(filter);
        self
    }

    pub(crate) fn new(data: &Path, mode: NetworkMode, stop: Arc<AtomicBool>) -> Result<Self> {
        check(&stop)?;
        let root = data.join("pack-cache-v1");
        ensure_real(&root)?;
        fs::create_dir_all(&root).map_err(disk)?;
        Ok(Self {
            root,
            manifest: None,
            logged: AtomicBool::new(false),
            primary: Route::new(mode == NetworkMode::Direct)?,
            direct: (mode == NetworkMode::Auto)
                .then(|| Route::new(true))
                .transpose()?,
            runtime: tokio::runtime::Builder::new_multi_thread()
                .worker_threads(2)
                .enable_all()
                .build()
                .map_err(disk)?,
            stop,
            redirect_filter: None,
            locks: Mutex::default(),
            #[cfg(test)]
            server: None,
        })
    }

    fn wait<T>(&self, future: impl std::future::Future<Output = T>) -> Result<T> {
        self.runtime.block_on(async {
            let mut work = std::pin::pin!(future);
            loop {
                check(&self.stop)?;
                if let Ok(result) =
                    tokio::time::timeout(Duration::from_millis(100), &mut work).await
                {
                    return Ok(result);
                }
            }
        })
    }

    async fn response(&self, mut url: Url, route: &Route, trace: &mut Attempt) -> Reply<Response> {
        let map = (url.host_str() == Some("www.curseforge.com"))
            .then(|| {
                let (project, file) = url
                    .path()
                    .strip_prefix("/api/v1/mods/")?
                    .strip_suffix("/download")?
                    .split_once("/files/")?;
                let file = file.parse::<u32>().ok()?;
                crate::worlds::pinned_map(project.parse().ok()?, file).then_some(file)
            })
            .flatten();
        for hop in 0..=MAX_REDIRECTS {
            check(&self.stop)?;
            let host = url.host_str().unwrap_or_default();
            let target = &url;
            #[cfg(test)]
            let target = &match self.server {
                None => target.clone(),
                Some(addr) => {
                    assert!(addr.ip().is_loopback());
                    Url::parse(&format!("http://{addr}/{host}{}", url.path())).unwrap()
                }
            };
            let response = route.request(target, None, trace.revalidated).await.map_err(|e| {
                let message = network_message(host, e);
                if e.transient() || e == Failure::Dns {
                    Problem::Connect(e, message)
                } else {
                    Problem::Mirror(message)
                }
            })?;
            let code = response.status().as_u16();
            trace.hops.push((host.to_owned(), code));
            match code {
                200 => return Ok(response),
                301 | 302 | 303 | 307 | 308 if hop < MAX_REDIRECTS => {
                    let location = response
                        .headers()
                        .get(header::LOCATION)
                        .and_then(|v| v.to_str().ok())
                        .ok_or_else(|| INVALID.to_string())?;
                    let next = if let Some(file) = map {
                        map_location(location, file)?
                    } else {
                        source(location, Some(&url))?
                    };
                    if self
                        .redirect_filter
                        .is_some_and(|accept| !accept(&url, &next))
                    {
                        return Err(Problem::Fatal(INVALID.into()));
                    }
                    url = next;
                }
                300..=399 => {
                    return Err(Problem::Fatal(
                        "Некорректное перенаправление при загрузке сборки.".into(),
                    ))
                }
                206 if self.manifest.is_some() => {
                    return Err(Problem::Integrity(format!(
                        "{host} вернул HTTP 206 вместо полного файла."
                    )))
                }
                407 => return Err(Problem::Fatal(network_message(host, Failure::ProxyAuth))),
                408 | 429 | 500 | 502 | 503 | 504 => {
                    let seconds = response
                        .headers()
                        .get(header::RETRY_AFTER)
                        .and_then(|v| v.to_str().ok())
                        .and_then(|v| v.parse::<u64>().ok())
                        .unwrap_or(if code == 429 { 5 } else { 0 });
                    let message = format!("{host} вернул HTTP {code}. Повтори попытку позже.");
                    if seconds > 30 {
                        return Err(Problem::Mirror(message));
                    }
                    return Err(Problem::Retry(message, Duration::from_secs(seconds)));
                }
                _ => return Err(Problem::Mirror(format!("{host} вернул HTTP {code}."))),
            }
        }
        Err(Problem::Fatal(INVALID.into()))
    }

    async fn download(
        &self,
        url: &Url,
        route: &Route,
        sha512: &str,
        size: u64,
        ticket: &crate::transfer::history::Ticket<'_>,
        trace: &mut Attempt,
    ) -> Reply<tempfile::NamedTempFile> {
        ticket.start(0, size);
        let mut response = self.response(url.clone(), route, trace).await?;
        trace.content_length = response.content_length();
        let host = trace.last_host().to_owned();
        let manifest = self.manifest.is_some();
        if !manifest && trace.content_length.is_some_and(|n| n != size) {
            return Err(Problem::Mirror(MISMATCH.into()));
        }
        let html_type = response
            .headers()
            .get(header::CONTENT_TYPE)
            .and_then(|s| s.to_str().ok())
            .and_then(|s| s.split(';').next())
            .is_some_and(|s| s.trim().eq_ignore_ascii_case("text/html"));
        // Small metadata errors (e.g. one byte in some .mrpack indexes)
        // can be diagnosed precisely by hashing the actual response. Permit
        // a bounded diagnostic read only. Never write excess bytes or accept
        // a size mismatch, even when the SHA-512 exactly matches.
        let read_limit = if manifest {
            (size + 64 * 1024).min(LIMIT)
        } else {
            size
        };
        if let Some(n) = trace.content_length.filter(|n| *n > read_limit) {
            trace.html = html_type;
            let kind = if html_type { " (text/html)" } else { "" };
            return Err(Problem::Integrity(format!("{host} объявил {n} байт{kind}, ожидалось {size}.")));
        }
        ensure_real(&self.root)?;
        let mut tmp = tempfile::Builder::new()
            .prefix("pack-")
            .suffix(".part")
            .tempfile_in(&self.root)
            .map_err(disk)?;
        let mut sum = Sha512::new();
        let mut prefix = Vec::new();
        loop {
            let bytes = match response.chunk().await {
                Ok(Some(bytes)) => bytes,
                Ok(None) => break,
                Err(_) => {
                    let message = format!(
                        "{host} прервал передачу. Получено {} из {size} байт.",
                        trace.received
                    );
                    return Err(Problem::Retry(message, Duration::ZERO));
                }
            };
            check(&self.stop)?;
            trace.received += bytes.len() as u64;
            if manifest && prefix.len() < 128 {
                prefix.extend_from_slice(&bytes[..bytes.len().min(128 - prefix.len())]);
                trace.html = manifest::looks_like_html(&prefix);
            }
            if trace.received > read_limit {
                if !manifest {
                    return Err(Problem::Mirror(MISMATCH.into()));
                }
                if trace.html {
                    return Err(Problem::Integrity(format!("{host} вернул HTML вместо файла.")));
                }
                return Err(Problem::Integrity(format!("{host} передал больше {size} байт. Загрузка остановлена.")));
            }
            sum.update(&bytes);
            if trace.received <= size {
                tmp.write_all(&bytes).map_err(disk)?;
                ticket.received(bytes.len());
            }
        }
        ticket.verify();
        let digest = hex::encode(sum.finalize());
        trace.sha512 = Some(digest.clone());
        let total = trace.received;
        let matches = digest.eq_ignore_ascii_case(sha512);
        if manifest && !matches && trace.html {
            return Err(Problem::Integrity(format!("{host} вернул HTML вместо файла.")));
        }
        if total != size {
            let message = format!("{host} передал {total} байт. В манифесте указано {size}.");
            if matches {
                return Err(Problem::Mirror(format!(
                    "{message} SHA-512 совпал, размер в манифесте ошибочен."
                )));
            }
            if total > size {
                return Err(Problem::Integrity(format!("{message} SHA-512 тоже отличается.")));
            }
            return Err(Problem::Retry(message, Duration::ZERO));
        }
        if !matches {
            if !manifest {
                return Err(Problem::Mirror(MISMATCH.into()));
            }
            return Err(Problem::Integrity(format!(
                "{host} вернул файл ожидаемого размера ({size} байт), но SHA-512 другой ({}… вместо {}…).",
                &digest[..12], &sha512[..12]
            )));
        }
        tmp.as_file().sync_all().map_err(disk)?;
        Ok(tmp)
    }

    #[cfg(test)]
    fn fetch(&self, urls: &[String], sha512: &str, size: u64) -> Result<PathBuf> {
        self.fetch_named(
            urls,
            sha512,
            size,
            &Default::default(),
            Path::new("test.jar"),
        )
    }

    pub(crate) fn fetch_named(
        &self,
        urls: &[String],
        sha512: &str,
        size: u64,
        history: &crate::transfer::history::History,
        name: &Path,
    ) -> Result<PathBuf> {
        check(&self.stop)?;
        self.fetch_validated(sources(urls, sha512, size)?, sha512, size, history, name)
    }

    pub(crate) fn curse_map(
        &self,
        project: u32,
        file: u32,
        sha512: &str,
        size: u64,
        history: &crate::transfer::history::History,
        name: &Path,
    ) -> Result<PathBuf> {
        check(&self.stop)?;
        if !crate::worlds::pinned_map(project, file)
            || file == 0
            || !(1..=LIMIT).contains(&size)
            || sha512.len() != 128
            || !sha512.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return Err(MISMATCH.into());
        }
        let url = Url::parse(&format!(
            "https://www.curseforge.com/api/v1/mods/{project}/files/{file}/download"
        ))
        .map_err(|_| INVALID)?;
        self.fetch_validated(vec![url], sha512, size, history, name)
    }

    fn fetch_validated(
        &self,
        urls: Vec<Url>,
        sha512: &str,
        size: u64,
        history: &crate::transfer::history::History,
        name: &Path,
    ) -> Result<PathBuf> {
        let hash = sha512.to_ascii_lowercase();
        let path = self.root.join(&hash);
        let lock = self
            .locks
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .entry(hash)
            .or_default()
            .clone();
        let _guard = lock.lock().unwrap_or_else(|e| e.into_inner());
        let cache = self.cache_status(&path, sha512, size)?;
        match cache {
            Cache::Hit => return Ok(path),
            Cache::SizeConflict(actual) => {
                self.record_failure(name, sha512, size, cache, &[]);
                return Err(format!(
                    "Файл с верным SHA-512 имеет размер {actual} байт. В манифесте указано {size}. Выбери другую совместимую версию сборки."
                ));
            }
            Cache::Miss | Cache::Rejected => {}
        }
        let ticket = history.begin(name, size, &self.stop);
        let mut error = INVALID.to_string();
        let mut attempts = Vec::new();
        let mut integrity_error = false;
        for (mirror, url) in urls.iter().enumerate() {
            let mut route = &self.primary;
            for attempt in 0..3 {
                let mut pause = Duration::from_millis(400 << attempt);
                let mut trace = Attempt {
                    mirror: mirror + 1,
                    revalidated: self.manifest.is_some() && (attempt > 0 || cache == Cache::Rejected),
                    ..Default::default()
                };
                let result = self.wait(self.download(url, route, sha512, size, &ticket, &mut trace))?;
                if let Err(problem) = &result {
                    trace.outcome = match problem {
                        Problem::Fatal(msg)
                        | Problem::Mirror(msg)
                        | Problem::Retry(msg, _)
                        | Problem::Integrity(msg)
                        | Problem::Connect(_, msg) => msg.clone(),
                    };
                    attempts.push(trace);
                }
                match result {
                    Ok(file) => {
                        check(&self.stop)?;
                        ensure_real(&path)?;
                        publish(file, &path)?;
                        ticket.done();
                        return Ok(path);
                    }
                    Err(Problem::Fatal(msg)) => {
                        check(&self.stop)?;
                        self.record_failure(name, sha512, size, cache, &attempts);
                        return Err(msg);
                    }
                    Err(Problem::Integrity(msg)) => {
                        error = msg;
                        integrity_error = true;
                        // Prefer a distinct manifest mirror over hammering a
                        // broken one. Give the final source one fresh retry.
                        if mirror + 1 < urls.len() || attempt > 0 {
                            break;
                        }
                    }
                    Err(Problem::Mirror(msg)) => {
                        error = msg;
                        break;
                    }
                    Err(Problem::Retry(msg, after)) => {
                        error = msg;
                        pause = pause.max(after);
                    }
                    Err(Problem::Connect(issue, msg)) => {
                        error = msg;
                        if issue == Failure::Dns && std::ptr::eq(route, &self.primary) {
                            break;
                        }
                        // Auto tries a public direct route only after a transient
                        // transport problem. If that route lacks DNS, the user's
                        // system proxy still gets its last retry.
                        if let Some(alternate) = self.direct.as_ref().filter(|_| attempt == 0) {
                            route = alternate;
                            continue;
                        }
                        route = &self.primary;
                    }
                }
                if attempt < 2 {
                    self.wait(async { tokio::time::sleep(pause).await })?;
                }
            }
        }
        check(&self.stop)?;
        self.record_failure(name, sha512, size, cache, &attempts);
        let body_error = attempts
            .last()
            .and_then(|attempt| attempt.hops.last())
            .is_some_and(|(_, code)| *code == 200);
        if self.manifest.is_some() && (integrity_error || body_error) {
            error.push_str(" Повтори установку или выбери другую совместимую версию сборки.");
        }
        Err(error)
    }
}

#[cfg(test)]
pub(super) mod tests;
