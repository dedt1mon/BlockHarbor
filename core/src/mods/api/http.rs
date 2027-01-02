use super::{NetworkMode, Result, BAD, MAX_JSON};
use crate::transfer::{classify, network_message, Failure};
use reqwest::{
    header::{HeaderMap, ACCEPT, ACCEPT_ENCODING, CONTENT_ENCODING, CONTENT_TYPE},
    Client, Response,
};
use serde::de::DeserializeOwned;
use std::collections::VecDeque;
use std::io::Read;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex, OnceLock,
};
use std::time::{Duration, Instant};
use tokio::runtime::Runtime;
use url::Url;

const UA: &str = concat!(
    "dedt1mon/BlockHarbor/",
    env!("CARGO_PKG_VERSION"),
    " (https://github.com/dedt1mon/BlockHarbor)"
);
const CANCEL: &str = "Операция Modrinth отменена.";
const TIMEOUT: &str =
    "Не удалось завершить пофайловую проверку Modrinth за отведённое время. Повтори попытку позже.";
pub(super) const LARGE: &str = "Ответ сервера превышает допустимый размер.";
const LIMITED: &str = "Modrinth временно ограничил число запросов. Повтори попытку через минуту.";
const MINUTE: Duration = Duration::from_secs(60);
// Interactive reads do not share the multi-minute retry policy of real file
// transfers. The total budget includes connection, proxy fallback and body.
const BROWSE_BUDGET: Duration = Duration::from_secs(10);
const BROWSE_ATTEMPT: Duration = Duration::from_secs(6);
const BROWSE_TIMEOUT: &str =
    "Не удалось получить ответ каталога Modrinth. Проверь подключение и повтори попытку.";
// The CDN has its own Retry-After. A temporary refusal must not keep all
// visible image slots occupied or make us bypass the server's backoff.
static COVER_RETRY: Mutex<Option<Instant>> = Mutex::new(None);

/// One rolling window across all searches and install workers. Server-side
/// limits may be shared with other apps on the same connection.
#[derive(Default)]
struct Rate {
    sent: VecDeque<Instant>,
    limit: Option<usize>,
    blocked: Option<Instant>,
}
fn rate() -> std::sync::MutexGuard<'static, Rate> {
    static WINDOW: OnceLock<Mutex<Rate>> = OnceLock::new();
    WINDOW
        .get_or_init(Mutex::default)
        .lock()
        .unwrap_or_else(|e| e.into_inner())
}
fn seconds(headers: &HeaderMap, name: &str) -> Option<u64> {
    headers.get(name)?.to_str().ok()?.parse().ok()
}
impl Rate {
    fn reserve(&mut self, now: Instant) -> Option<Duration> {
        while self
            .sent
            .front()
            .is_some_and(|t| now.saturating_duration_since(*t) >= MINUTE)
        {
            self.sent.pop_front();
        }
        let mut until = self.blocked.unwrap_or(now);
        if self.sent.len() >= self.limit.unwrap_or(250) {
            until = until.max(self.sent[0] + MINUTE);
        }
        if until > now {
            return Some(until - now);
        }
        self.sent.push_back(now);
        None
    }
    fn observe(&mut self, now: Instant, status: u16, headers: &HeaderMap) {
        if let Some(n) = seconds(headers, "x-ratelimit-limit") {
            self.limit = Some(n.clamp(1, 250) as usize);
        }
        if status == 429 || seconds(headers, "x-ratelimit-remaining") == Some(0) {
            let retry = seconds(headers, "retry-after").unwrap_or(0);
            let reset = seconds(headers, "x-ratelimit-reset").unwrap_or(0);
            let wait = match retry.max(reset) {
                0 if status == 429 => 60,
                n => n.clamp(1, 3600),
            };
            let until = now + Duration::from_secs(wait);
            self.blocked = Some(self.blocked.unwrap_or(until).max(until));
        }
    }
}

#[derive(Clone)]
pub(super) enum Problem {
    Status(u16),
    Network(String),
    Failed(String),
}
impl Problem {
    pub(super) fn temporary(&self) -> bool {
        matches!(
            self,
            Self::Network(_) | Self::Status(408 | 429 | 500 | 502 | 503 | 504)
        ) || matches!(self, Self::Failed(message) if message == BROWSE_TIMEOUT || message == LIMITED)
    }
    pub(super) fn message(self) -> String {
        match self {
            Self::Network(s) | Self::Failed(s) => s,
            Self::Status(404) => "Проект, версия или файл больше не доступны на Modrinth.".into(),
            Self::Status(407) => {
                "Прокси запросил авторизацию для Modrinth. Проверь системные настройки сети.".into()
            }
            Self::Status(429) => LIMITED.into(),
            Self::Status(300..=399) => "Modrinth перенаправил запрос. Загрузка остановлена.".into(),
            Self::Status(code) => format!("Modrinth вернул HTTP {code}. Повтори попытку позже."),
        }
    }
}
impl From<String> for Problem {
    fn from(value: String) -> Self {
        Self::Failed(value)
    }
}
type Reply<T> = std::result::Result<T, Problem>;

fn decode_json<T: DeserializeOwned>(bytes: &[u8], gzip: bool, max: usize) -> Reply<T> {
    let mut buffer = Vec::new();
    let body = if gzip {
        // Bound both wire bytes and expanded bytes. Feed the JSON parser only
        // after checking the gzip trailer, including for large version lists.
        flate2::read::GzDecoder::new(bytes)
            .take(max as u64 + 1)
            .read_to_end(&mut buffer)
            .map_err(|_| Problem::Failed(BAD.into()))?;
        buffer.as_slice()
    } else {
        bytes
    };
    if body.len() > max {
        return Err(Problem::Failed(LARGE.into()));
    }
    serde_json::from_slice(body).map_err(|_| Problem::Failed(BAD.into()))
}

#[derive(Clone)]
struct Route {
    client: Client,
    rustls: Option<Client>,
}
impl Route {
    // All clients are first used on the same long-lived reactor. Reusing the
    // sockets across cards saves one TCP/TLS handshake per thumbnail and
    // release list. Re-read system proxy/certificate choices every minute.
    fn pooled(direct: bool) -> Result<Self> {
        static PROXY: Mutex<Option<(Instant, Route)>> = Mutex::new(None);
        static DIRECT: Mutex<Option<(Instant, Route)>> = Mutex::new(None);
        let mut slot = if direct { &DIRECT } else { &PROXY }
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        if let Some((then, route)) = slot.as_ref() {
            if then.elapsed() < MINUTE {
                return Ok(route.clone());
            }
        }
        let route = Self::new(direct)?;
        *slot = Some((Instant::now(), route.clone()));
        Ok(route)
    }
    fn new(direct: bool) -> Result<Self> {
        let builder = || {
            let c = Client::builder()
                .user_agent(UA)
                .https_only(true)
                .pool_idle_timeout(Duration::from_secs(30))
                .pool_max_idle_per_host(8)
                .min_tls_version(reqwest::tls::Version::TLS_1_2)
                .redirect(reqwest::redirect::Policy::none())
                .retry(reqwest::retry::never())
                .connect_timeout(Duration::from_secs(10))
                .read_timeout(Duration::from_secs(30));
            if direct {
                c.no_proxy()
            } else {
                c
            }
        };
        let rustls = builder().use_rustls_tls().build();
        #[cfg(windows)]
        let (primary, other) = match builder().use_native_tls().build() {
            Ok(system) => (Ok(system), rustls.ok()),
            Err(_) => (rustls, None),
        };
        #[cfg(not(windows))]
        let (primary, other) = (rustls, None);
        Ok(Self {
            client: primary
                .map_err(|_| "Не удалось подготовить защищённое соединение с Modrinth.")?,
            rustls: other,
        })
    }
}

pub(super) struct Http {
    mode: NetworkMode,
    runtime: &'static Runtime,
    stop: Arc<AtomicBool>,
    pub(super) browsing: bool,
    #[cfg(test)]
    pub(super) offline: bool,
}
impl Http {
    pub(super) fn new(mode: NetworkMode, stop: Arc<AtomicBool>) -> Result<Self> {
        static REACTOR: OnceLock<Result<Runtime>> = OnceLock::new();
        let runtime = REACTOR
            .get_or_init(|| {
                tokio::runtime::Builder::new_multi_thread()
                    .worker_threads(2)
                    .thread_name("bh-catalog")
                    .enable_all()
                    .build()
                    .map_err(crate::disk)
            })
            .as_ref()
            .map_err(Clone::clone)?;
        Ok(Self {
            // Cache hits and offline previews need neither clients nor roots.
            mode,
            runtime,
            stop,
            browsing: false,
            #[cfg(test)]
            offline: false,
        })
    }
    pub(super) fn stop(&self) -> &AtomicBool {
        &self.stop
    }
    pub(super) fn check(&self) -> Result<()> {
        if self.stop.load(Ordering::Acquire) {
            Err(CANCEL.into())
        } else {
            Ok(())
        }
    }
    fn wait<T>(
        &self,
        deadline: Option<Instant>,
        future: impl std::future::Future<Output = T>,
    ) -> Result<T> {
        self.runtime.block_on(async {
            let mut work = std::pin::pin!(future);
            loop {
                self.check()?;
                let mut tick = Duration::from_millis(100);
                if let Some(end) = deadline {
                    tick = tick.min(end.saturating_duration_since(Instant::now()));
                    if tick.is_zero() {
                        return Err(if self.browsing {
                            BROWSE_TIMEOUT
                        } else {
                            TIMEOUT
                        }
                        .into());
                    }
                }
                if let Ok(result) = tokio::time::timeout(tick, &mut work).await {
                    return Ok(result);
                }
            }
        })
    }
    fn pause(&self, duration: Duration, deadline: Option<Instant>) -> Result<()> {
        if duration > Duration::from_secs(61) {
            return Err(LIMITED.into());
        }
        self.wait(deadline, async { tokio::time::sleep(duration).await })
    }
    fn permit(&self, deadline: Option<Instant>) -> Result<()> {
        loop {
            self.check()?;
            // Release the global lock before sleeping or issuing any requests.
            let delay = rate().reserve(Instant::now());
            match delay {
                Some(_) if self.browsing => return Err(LIMITED.into()),
                Some(wait) => self.pause(wait, deadline)?,
                None => return Ok(()),
            }
        }
    }

    fn request(&self, url: &Url, body: Option<&str>, deadline: Option<Instant>) -> Reply<Response> {
        self.checked_request(url, body, deadline, false)
    }
    fn checked_request(
        &self,
        url: &Url,
        body: Option<&str>,
        deadline: Option<Instant>,
        asset: bool,
    ) -> Reply<Response> {
        self.check()?;
        #[cfg(test)]
        if self.offline || super::fixture::active() {
            return Err(Problem::Network("offline".into()));
        }
        let host = url.host_str().unwrap_or_default();
        let metadata = host == "api.modrinth.com";
        if !asset && !metadata && (host != "cdn.modrinth.com" || body.is_some()) {
            return Err(Problem::Failed(BAD.into()));
        }
        let send = |client: &Client| {
            if metadata {
                self.permit(deadline)?
            }
            let req = match body {
                Some(json) => client
                    .post(url.clone())
                    .header(CONTENT_TYPE, "application/json")
                    .body(json.to_owned()),
                None => client.get(url.clone()),
            }
            .timeout(if self.browsing {
                BROWSE_ATTEMPT
            } else {
                Duration::from_secs(if metadata { 35 } else { 300 })
            });
            let req = if metadata {
                req.header(ACCEPT, "application/json")
                    .header(ACCEPT_ENCODING, "gzip")
            } else {
                req
            };
            self.wait(deadline, async { req.send().await })
                .map(|r| r.map_err(|e| classify(&e)))
        };
        let primary = Route::pooled(self.mode == NetworkMode::Direct)?;
        let mut route = primary.clone();
        let mut direct = self.mode == NetworkMode::Auto;
        let mut retried_direct = false;
        for attempt in 0..3 {
            let mut sent = send(&route.client)?;
            if let Some(other) = &route.rustls {
                if matches!(
                    sent,
                    Err(Failure::Certificate | Failure::Tls | Failure::Connect)
                ) {
                    sent = send(other)?
                }
            }
            match sent {
                Ok(response) => {
                    let code = response.status().as_u16();
                    if metadata {
                        rate().observe(Instant::now(), code, response.headers())
                    }
                    if code == 200 || asset && matches!(code, 301 | 302 | 303 | 307 | 308) {
                        return Ok(response);
                    }
                    if self.browsing && code == 429 {
                        if !metadata {
                            let seconds = seconds(response.headers(), "retry-after").unwrap_or(60);
                            let until =
                                Instant::now() + Duration::from_secs(seconds.clamp(1, 3600));
                            let mut cooldown =
                                COVER_RETRY.lock().unwrap_or_else(|e| e.into_inner());
                            *cooldown = Some(cooldown.unwrap_or(until).max(until));
                        }
                        return Err(Problem::Status(429));
                    }
                    if attempt >= if self.browsing { 1 } else { 2 }
                        || !matches!(code, 408 | 429 | 500 | 502 | 503 | 504)
                    {
                        return Err(Problem::Status(code));
                    }
                    if code == 429 {
                        // API backoff is shared via the limiter. The CDN has its
                        // own budget and should not block unrelated searches.
                        if !metadata {
                            let delay = seconds(response.headers(), "retry-after")
                                .or_else(|| seconds(response.headers(), "x-ratelimit-reset"))
                                .unwrap_or(60);
                            self.pause(Duration::from_secs(delay.clamp(1, 3600)), deadline)?;
                        }
                        continue;
                    }
                    if let Some(wait) = seconds(response.headers(), "retry-after") {
                        self.pause(Duration::from_secs(wait.clamp(1, 3600)), deadline)?;
                        continue;
                    }
                }
                Err(failure) => {
                    // A direct route may lack DNS when the user's system proxy
                    // is mandatory. Retry the original transient failure once.
                    let direct_dns = failure == Failure::Dns && retried_direct;
                    if (!failure.transient() && !direct_dns)
                        || attempt >= 2
                        || self.browsing && attempt >= 1 && !direct_dns
                    {
                        return Err(Problem::Network(network_message(host, failure)));
                    }
                    if direct {
                        direct = false;
                        retried_direct = true;
                        route = Route::pooled(true)?;
                        continue;
                    }
                    retried_direct = false;
                    route = primary.clone();
                }
            }
            let pause = if self.browsing { 160 } else { 400 };
            self.pause(Duration::from_millis(pause << attempt), deadline)?;
        }
        Err(Problem::Network("Не удалось связаться с Modrinth.".into()))
    }
    fn read(
        &self,
        mut response: Response,
        limit: u64,
        deadline: Option<Instant>,
        mut write: impl FnMut(&[u8]) -> Result<()>,
    ) -> Reply<u64> {
        let large = || Problem::Failed(LARGE.into());
        if response.content_length().is_some_and(|n| n > limit) {
            return Err(large());
        }
        let mut total = 0;
        self.wait(deadline, async {
            while let Some(bytes) = response.chunk().await.map_err(|_| {
                Problem::Network("Загрузка файла прервалась. Повтори попытку.".into())
            })? {
                self.check()?;
                total += bytes.len() as u64;
                if total > limit {
                    return Err(large());
                }
                write(&bytes)?;
            }
            Ok(total)
        })?
    }
    pub(super) fn cover(&self, url: &Url, deadline: Instant) -> Reply<Vec<u8>> {
        if self.browsing
            && COVER_RETRY
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .is_some_and(|next| Instant::now() < next)
        {
            return Err(Problem::Status(429));
        }
        let deadline = Some(deadline);
        let response = self.request(url, None, deadline)?;
        let mut bytes = Vec::new();
        self.read(response, super::covers::MAX as u64, deadline, |block| {
            bytes.extend_from_slice(block);
            Ok(())
        })?;
        Ok(bytes)
    }
    pub(super) fn json<T: DeserializeOwned>(&self, url: &Url, body: Option<&str>) -> Reply<T> {
        self.json_until(url, body, None)
    }
    pub(super) fn json_until<T: DeserializeOwned>(
        &self,
        url: &Url,
        body: Option<&str>,
        deadline: Option<Instant>,
    ) -> Reply<T> {
        let deadline = if self.browsing {
            let end = Instant::now() + BROWSE_BUDGET;
            Some(deadline.unwrap_or(end).min(end))
        } else {
            deadline
        };
        let response = self.request(url, body, deadline)?;
        let gzip = response
            .headers()
            .get(CONTENT_ENCODING)
            .is_some_and(|header| header.as_bytes().eq_ignore_ascii_case(b"gzip"));
        let mut bytes = Vec::new();
        self.read(response, MAX_JSON as u64, deadline, |block| {
            bytes.extend_from_slice(block);
            Ok(())
        })?;
        decode_json(&bytes, gzip, MAX_JSON)
    }
    pub(super) fn stream(
        &self,
        url: &Url,
        limit: u64,
        write: impl FnMut(&[u8]) -> Result<()>,
    ) -> Result<u64> {
        #[cfg(test)]
        if super::fixture::active() {
            self.check()?;
            let data = super::fixture::bytes(url)?;
            if data.len() as u64 > limit {
                return Err(BAD.into());
            }
            let mut write = write;
            write(&data)?;
            return Ok(data.len() as u64);
        }
        let response = if super::authors::asset(url) {
            // Only a URL in the embedded index may start a handoff. Accept
            // exactly one redirect, never forward credentials or a body.
            let get = |url: &Url| {
                self.checked_request(url, None, None, true)
                    .map_err(|e| match e {
                        Problem::Status(code) => format!(
                            "GitHub вернул HTTP {code}. Проверь доступность авторского выпуска."
                        ),
                        other => other.message(),
                    })
            };
            let first = get(url)?;
            if first.status().is_redirection() {
                let next = first
                    .headers()
                    .get(reqwest::header::LOCATION)
                    .and_then(|v| v.to_str().ok())
                    .and_then(super::authors::handoff)
                    .ok_or("Недопустимый адрес файла выпуска GitHub.")?;
                let final_response = get(&next)?;
                if final_response.status().as_u16() != 200 {
                    return Err("Повторное перенаправление GitHub отклонено.".into());
                }
                final_response
            } else {
                first
            }
        } else {
            self.request(url, None, None).map_err(Problem::message)?
        };
        self.read(response, limit, None, write)
            .map_err(Problem::message)
    }
}

// Standalone read of a public catalog caption. Never use a Modrinth URL,
// Modrinth headers, authenticated account client or search parameters here.
pub(super) fn public_translation(mode: NetworkMode, caption: &str, pair: &str) -> ResultTranslation {
    let api = Http::new(mode, Default::default()).map_err(|_| MINUTE)?;
    let route = Route::pooled(mode == NetworkMode::Direct).map_err(|_| MINUTE)?;
    api.runtime.block_on(async {
        let mut url = Url::parse("https://api.mymemory.translated.net/get").map_err(|_| MINUTE)?;
        url.query_pairs_mut().append_pair("q", caption).append_pair("langpair", pair);
        // Translation is background-only. Cold TLS plus inference can exceed 5 s.
        let mut reply = route.client.get(url).timeout(Duration::from_secs(10))
            .send().await.map_err(|_| MINUTE)?;
        if reply.status() == reqwest::StatusCode::TOO_MANY_REQUESTS {
            return Err(Duration::from_secs(86400));
        }
        if reply.status() != reqwest::StatusCode::OK {
            return Err(MINUTE);
        }
        let mut body = vec![];
        while let Some(part) = reply.chunk().await.map_err(|_| MINUTE)? {
            if body.len() + part.len() > 32 * 1024 {
                return Err(MINUTE);
            }
            body.extend_from_slice(&part);
        }
        serde_json::from_slice(&body).map_err(|_| MINUTE)
    })
}
type ResultTranslation = std::result::Result<serde_json::Value, Duration>;

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn compressed_metadata_is_validated_and_bounded_after_expansion() {
        use std::io::Write;
        let plain = br#"{"id":"test"}"#;
        let mut writer = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        writer.write_all(plain).unwrap();
        let compressed = writer.finish().unwrap();
        for (body, zip) in [(&compressed[..], true), (&plain[..], false)] {
            let parsed = decode_json::<serde_json::Value>(body, zip, plain.len())
                .map_err(Problem::message)
                .unwrap();
            assert_eq!(parsed["id"], "test");
            assert!(decode_json::<serde_json::Value>(body, zip, plain.len() - 1).is_err());
        }
        assert!(decode_json::<serde_json::Value>(
            &compressed[..compressed.len() - 2],
            true,
            MAX_JSON
        )
        .is_err());
    }
    #[test]
    fn catalog_deadline_allows_stale_fallback_but_not_after_cancel() {
        let mut http = Http::new(NetworkMode::System, Arc::new(AtomicBool::new(false))).unwrap();
        http.browsing = true;
        let timeout = http.pause(MINUTE, Some(Instant::now())).unwrap_err();
        assert_eq!(timeout, BROWSE_TIMEOUT);
        assert!(Problem::from(timeout).temporary());
        assert!(Problem::from(LIMITED.to_string()).temporary());
        assert!(!Problem::from(CANCEL.to_string()).temporary());
        assert!(!Problem::from(BAD.to_string()).temporary());
    }
    #[test]
    fn cancellation_interrupts_an_active_rate_limit_wait() {
        let stop = Arc::new(AtomicBool::new(false));
        let http = Http::new(NetworkMode::System, stop.clone()).unwrap();
        let result = http.wait(None, async {
            stop.store(true, Ordering::Release);
            tokio::time::sleep(Duration::from_secs(2)).await
        });
        assert_eq!(result.unwrap_err(), CANCEL);
    }

    #[test]
    fn fallback_deadline_covers_retry_and_limiter_waits() {
        let http = Http::new(NetworkMode::System, Arc::new(AtomicBool::new(false))).unwrap();
        let until = Instant::now() + Duration::from_millis(10);
        assert_eq!(
            http.pause(Duration::from_secs(5), Some(until)).unwrap_err(),
            TIMEOUT
        );
        assert!(http.wait(None, async { true }).unwrap());
    }

    #[test]
    fn rolling_window_obeys_reset_retry_and_local_limit() {
        let mut window = Rate::default();
        let now = Instant::now();
        for _ in 0..250 {
            assert_eq!(window.reserve(now), None)
        }
        assert_eq!(window.reserve(now), Some(MINUTE));
        let next = now + MINUTE;
        assert_eq!(window.reserve(next), None);
        let mut headers = HeaderMap::new();
        headers.insert("x-ratelimit-limit", "300".parse().unwrap());
        headers.insert("x-ratelimit-remaining", "0".parse().unwrap());
        headers.insert("x-ratelimit-reset", "9".parse().unwrap());
        headers.insert("retry-after", "12".parse().unwrap());
        window.observe(next, 429, &headers);
        assert_eq!(window.reserve(next), Some(Duration::from_secs(12)));
        assert_eq!(window.reserve(next + Duration::from_secs(12)), None);
    }
}

impl super::Api {
    /// The dated filenames and SHA-512 pins come exclusively from our
    /// compiled table. Resolve the transient query on optifine.net itself.
    pub(in crate::mods) fn optifine(&self, name: &str, size: u64) -> Result<Vec<u8>> {
        const BAD_FILE: &str = "Не удалось получить проверенный файл OptiFine.";
        if !name.starts_with("OptiFine_")
            || !name.ends_with(".jar")
            || !name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_'))
            || !(1..=24 * 1024 * 1024).contains(&size)
        {
            return Err(BAD_FILE.into());
        }
        let read = |suffix: String, max: u64| {
            let url =
                Url::parse(&format!("https://optifine.net/{suffix}")).map_err(|_| BAD_FILE)?;
            let deadline = Some(Instant::now() + Duration::from_secs(45));
            let response = self
                .http
                .checked_request(&url, None, deadline, true)
                .map_err(|_| BAD_FILE)?;
            if response.status() != 200 {
                return Err(BAD_FILE.to_owned());
            }
            let mut bytes = Vec::new();
            self.http
                .read(response, max, deadline, |b| {
                    bytes.extend_from_slice(b);
                    Ok(())
                })
                .map_err(|_| BAD_FILE)?;
            Ok(bytes)
        };
        let page = read(format!("adloadx?f={name}"), 256 * 1024)?;
        let html = std::str::from_utf8(&page).map_err(|_| BAD_FILE)?;
        let query = format!("downloadx?f={name}&x=");
        let value = html
            .split_once(&query)
            .map(|(_, v)| v.split(['\'', '"']).next().unwrap_or_default())
            .ok_or(BAD_FILE)?;
        if !(16..=128).contains(&value.len()) || !value.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(BAD_FILE.into());
        }
        read(format!("{query}{value}"), size)
    }
}
