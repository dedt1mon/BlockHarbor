//! Launcher -> BlockHarbor Maps. No credentials, arbitrary upstream URLs,
//! automatic redirects, cookies or disk caches. HTTP is local development only.
use super::*;
use crate::packs::download::Route;
use reqwest::{header, Response};
use std::future::Future;
use std::sync::OnceLock;
use tokio::runtime::Runtime;

const LOCAL: &str = "http://127.0.0.1:37828";

pub(super) struct Client {
    origin: Url,
    mode: NetworkMode,
    stop: Arc<AtomicBool>,
}

pub(super) fn origin(raw: &str) -> Result<Url> {
    // Compare the original authority as well as the parsed URL. This excludes
    // disguised loopback, userinfo, query strings and normalized dot segments.
    let raw = raw.strip_suffix('/').unwrap_or(raw);
    let valid = raw.len() <= 512
        && !raw.chars().any(char::is_whitespace)
        && !raw.chars().any(char::is_control)
        && raw.split_once("://").is_some_and(|(_, authority)| {
            !authority.is_empty() && !authority.contains(['/', '\\', '?', '#', '@', '%'])
        });
    if !valid {
        return Err(OFFLINE.into());
    }
    let url = Url::parse(raw).map_err(|_| OFFLINE)?;
    let local = url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && raw
            .strip_prefix("http://127.0.0.1:")
            .is_some_and(|p| p.parse::<u16>().is_ok_and(|p| p != 0));
    if !url.has_host()
        || (url.scheme() != "https" && !local)
        || url.port() == Some(0)
        || url.path() != "/"
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return Err(OFFLINE.into());
    }
    Ok(url)
}

fn route(direct: bool) -> Result<&'static Route> {
    static SYSTEM: OnceLock<Result<Route>> = OnceLock::new();
    static DIRECT: OnceLock<Result<Route>> = OnceLock::new();
    let cell = if direct { &DIRECT } else { &SYSTEM };
    cell.get_or_init(|| Route::managed_maps(direct))
        .as_ref()
        .map_err(|_| OFFLINE.into())
}

async fn local(url: &Url, body: Option<&[u8]>) -> Result<Response> {
    if url.scheme() != "http" || url.host_str() != Some("127.0.0.1") {
        return Err(OFFLINE.into());
    }
    static CLIENT: OnceLock<Result<reqwest::Client>> = OnceLock::new();
    let client = CLIENT
        .get_or_init(|| {
            reqwest::Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .retry(reqwest::retry::never())
                .connect_timeout(Duration::from_secs(2))
                .read_timeout(Duration::from_secs(85))
                .timeout(Duration::from_secs(3620))
                .build()
                .map_err(|_| OFFLINE.to_owned())
        })
        .as_ref()
        .map_err(|_| OFFLINE)?;
    let request = match body {
        Some(json) => client
            .post(url.clone())
            .header(header::CONTENT_TYPE, "application/json")
            .body(json.to_vec()),
        None => client.get(url.clone()),
    };
    request
        .header(header::ACCEPT_ENCODING, "identity")
        .send()
        .await
        .map_err(|_| OFFLINE.into())
}

async fn bounded(mut r: Response, limit: usize) -> Result<Vec<u8>> {
    if r.content_length().is_some_and(|n| n > limit as u64) {
        return Err(TOO_LARGE.into());
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = r.chunk().await.map_err(|_| OFFLINE)? {
        if bytes.len() + chunk.len() > limit {
            return Err(TOO_LARGE.into());
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(bytes)
}

async fn checked(r: Response) -> Result<Response> {
    let code = r.status().as_u16();
    if code == 200 {
        return Ok(r);
    }
    if code == 429 {
        return Err("CURSE_LIMIT".into());
    }
    if (400..=599).contains(&code) {
        if let Ok(bytes) = bounded(r, 4096).await {
            if let Ok(payload) = serde_json::from_slice::<Value>(&bytes) {
                if let Some(error) = issue(&payload["error"]) {
                    return Err(error.into());
                }
            }
        }
    }
    Err(OFFLINE.into())
}

impl Client {
    pub(super) fn new(mode: NetworkMode, stop: Arc<AtomicBool>) -> Result<Self> {
        let raw = match option_env!("BH_MAPS_ORIGIN") {
            Some(pinned) => pinned.to_owned(),
            None => match std::env::var("BH_MAPS_ORIGIN") {
                Ok(value) => value,
                Err(std::env::VarError::NotPresent) => LOCAL.into(),
                Err(_) => return Err(OFFLINE.into()),
            },
        };
        Ok(Self {
            origin: origin(&raw)?,
            mode,
            stop,
        })
    }

    pub(super) fn run<T>(&self, future: impl Future<Output = Result<T>>) -> Result<T> {
        static RUNTIME: OnceLock<std::io::Result<Runtime>> = OnceLock::new();
        let runtime = RUNTIME
            .get_or_init(|| {
                tokio::runtime::Builder::new_multi_thread()
                    .worker_threads(2)
                    .enable_all()
                    .build()
            })
            .as_ref()
            .map_err(|_| OFFLINE)?;
        runtime.block_on(async {
            let mut work = std::pin::pin!(future);
            loop {
                if self.stop.load(Ordering::Acquire) {
                    return Err("Операция с мирами отменена.".into());
                }
                if let Ok(out) = tokio::time::timeout(Duration::from_millis(80), &mut work).await {
                    return out;
                }
            }
        })
    }

    async fn send(&self, url: &Url, body: Option<&[u8]>) -> Result<Response> {
        let get = async |direct| {
            let route = route(direct)?;
            match body {
                Some(json) => route.map_post(url, json).await,
                None => route.get(url).await,
            }
            .map_err(|_| OFFLINE.to_owned())
        };
        let response = if url.scheme() == "http" {
            local(url, body).await?
        } else {
            match get(self.mode == NetworkMode::Direct).await {
                Err(_) if self.mode == NetworkMode::Auto => get(true).await?,
                result => result?,
            }
        };
        checked(response).await
    }

    async fn request(&self, path: &str, payload: Option<&Value>) -> Result<Response> {
        let mut url = self.origin.clone();
        url.set_path(path);
        let body = payload.map(Value::to_string);
        self.send(&url, body.as_deref().map(str::as_bytes)).await
    }

    fn json(&self, path: &str, payload: Option<&Value>, limit: usize, secs: u64) -> Result<Value> {
        self.run(async {
            tokio::time::timeout(Duration::from_secs(secs), async {
                let response = self.request(path, payload).await?;
                let bytes = bounded(response, limit).await?;
                serde_json::from_slice(&bytes).map_err(|_| OFFLINE.to_string())
            })
            .await
            .map_err(|_| OFFLINE)?
        })
    }

    pub(super) fn ready(&self) -> bool {
        self.json("/healthz", None, 4096, 2).is_ok_and(|v| {
            v["ready"] == true && v["service"] == "blockharbor-maps" && v["version"] == 1
        })
    }
    pub(super) fn page(&self, path: &str, payload: &Value) -> Result<Value> {
        self.json(path, Some(payload), 2 * 1024 * 1024, 30)
    }
    pub(super) fn image(&self, url: &Url) -> Result<Vec<u8>> {
        self.run(async {
            tokio::time::timeout(Duration::from_secs(14), async {
                bounded(self.send(url, None).await?, 1024 * 1024).await
            })
            .await
            .map_err(|_| OFFLINE)?
        })
    }
    pub(super) fn archive(&self, payload: &Value) -> Result<Response> {
        self.run(self.request("/v1/maps/download", Some(payload)))
    }
}
