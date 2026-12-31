use crate::Result;
use reqwest::header::{CONTENT_RANGE, RANGE, RETRY_AFTER};
use reqwest::{Client, Response};
use serde::{Deserialize, Serialize};
use sha1::{Digest, Sha1};
use sha2::Sha256;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, AtomicUsize, Ordering},
    Arc, Mutex,
};
use std::time::Duration;
use url::Url;

pub(crate) mod history;
mod legacy;

#[derive(Clone, Debug)]
pub struct Artifact {
    pub url: String,
    pub path: PathBuf,
    pub sha1: Option<String>,
    pub size: Option<u64>,
}

const MAX_FILE: u64 = 512 * 1024 * 1024;
const HOSTS: &[&str] = &[
    "piston-meta.mojang.com",
    "piston-data.mojang.com",
    "libraries.minecraft.net",
    "resources.download.minecraft.net",
    "launchermeta.mojang.com",
    "launcher.mojang.com",
    "meta.fabricmc.net",
    "maven.fabricmc.net",
    "repo.maven.apache.org",
    "repo1.maven.org",
    "maven.minecraftforge.net",
    "files.minecraftforge.net",
    "maven.neoforged.net",
];
fn allowed(u: &Url) -> bool {
    u.scheme() == "https"
        && u.port().is_none()
        && u.username().is_empty()
        && u.password().is_none()
        && u.fragment().is_none()
        && u.host_str().is_some_and(|s| HOSTS.contains(&s))
}
fn source(url: &str) -> Result<Url> {
    let parsed = Url::parse(url).map_err(|_| "Некорректный адрес источника.")?;
    if !allowed(&parsed) {
        return Err(format!(
            "Источник {} не разрешён.",
            parsed.host_str().unwrap_or("?")
        ));
    }
    Ok(parsed)
}

// Both Mojang aliases serve the same content-addressed paths. Do not retry
// arbitrary paths, unsigned metadata or URLs carrying a query on another host.
fn mojang_alias(primary: &Url, digest: &str) -> Option<Url> {
    let (prefix, host) = match primary.host_str()? {
        "piston-meta.mojang.com" => ("/v1/packages/", "launchermeta.mojang.com"),
        "piston-data.mojang.com" => ("/v1/objects/", "launcher.mojang.com"),
        _ => return None,
    };
    let (sha, name) = primary.path().strip_prefix(prefix)?.split_once('/')?;
    if !digest.eq_ignore_ascii_case(sha)
        || !safe_part(name)
        || !name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._-+@".contains(&c))
        || (host == "launchermeta.mojang.com" && !name.ends_with(".json"))
    {
        return None;
    }
    let mut alias = primary.clone();
    alias.set_host(Some(host)).ok()?;
    allowed(&alias).then_some(alias)
}

// Forge mirrors may only deliver binaries with an independently obtained digest.
// Neither Sponge nor CreeperHost can be named directly in a manifest or redirect.
fn sources(a: &Artifact) -> Result<Vec<Url>> {
    let primary = source(&a.url)?;
    // Older installers (notably 1.13.2) point at a permanent redirect. Resolve
    // its canonical HTTPS target here to avoid relying on two available hosts.
    let primary = match (primary.host_str(), primary.path().strip_prefix("/maven/")) {
        (Some("files.minecraftforge.net"), Some(path)) if primary.query().is_none() => {
            source(&format!("https://maven.minecraftforge.net/releases/{path}"))?
        }
        _ => primary,
    };
    let Some(sha) = a.sha1.as_deref().filter(|s| {
        s.len() == 40 && s.bytes().all(|c| c.is_ascii_hexdigit()) && primary.query().is_none()
    }) else {
        return Ok(vec![primary]);
    };
    if let Some(alias) = mojang_alias(&primary, sha) {
        return Ok(vec![primary, alias]);
    }
    let path = primary
        .path()
        .strip_prefix("/releases/")
        .unwrap_or_else(|| primary.path().trim_start_matches('/'));
    let eligible = primary.host_str() == Some("maven.minecraftforge.net")
        && safe_rel(path)
        && path
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"._+-/".contains(&c))
        && (path.ends_with(".jar") || path.ends_with(".zip"));
    if !eligible {
        return Ok(vec![primary]);
    }
    let mut list = vec![primary.clone()];
    for base in [
        "https://repo.spongepowered.org/repository/maven-public/",
        "https://maven.neoforged.net/releases/",
        "https://maven.creeperhost.net/",
    ] {
        list.push(
            Url::parse(&format!("{base}{path}"))
                .map_err(|_| "Неверный адрес резервного источника.")?,
        );
    }
    Ok(list)
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Failure {
    Timeout,
    Certificate,
    Dns,
    Proxy,
    ProxyAuth,
    Tls,
    Connect,
    Interrupted,
}

impl Failure {
    pub(crate) fn transient(self) -> bool {
        matches!(
            self,
            Self::Timeout | Self::Proxy | Self::Interrupted | Self::Connect | Self::Tls
        )
    }
    fn retry_after(self, previous: Option<Self>) -> bool {
        // Never repeat a certificate error or a proxy challenge just because
        // the other route was temporarily unavailable.
        let terminal = |e| matches!(e, Self::ProxyAuth | Self::Certificate);
        !terminal(self)
            && !previous.is_some_and(terminal)
            && (self.transient() || previous.is_some_and(Self::transient))
    }
}

struct RequestFailure {
    message: String,
    transient: bool,
}

impl From<String> for RequestFailure {
    fn from(message: String) -> Self {
        Self {
            message,
            transient: false,
        }
    }
}

// An error's debug output may contain a URL, query parameters or proxy settings.
// Only use the cause chain for classification, never display it verbatim.
pub(crate) fn classify(error: &reqwest::Error) -> Failure {
    use std::error::Error;
    if error.is_timeout() {
        return Failure::Timeout;
    }
    let mut cause = error.source();
    let mut detail = String::new();
    while let Some(e) = cause {
        detail.push_str(&e.to_string().to_ascii_lowercase());
        detail.push(' ');
        cause = e.source();
    }
    classify_detail(&detail, error.is_connect())
}

fn classify_detail(detail: &str, connecting: bool) -> Failure {
    let has = |needles: &[&str]| needles.iter().any(|needle| detail.contains(needle));
    if has(&[
        "certificate",
        "invalid peer cert",
        "unknownissuer",
        "cert_e_",
        "0x80090325",
        "0x80090328",
        "0x800b010",
        "сертификат",
    ]) {
        Failure::Certificate
    } else if has(&[
        "dns",
        "resolve",
        "name resolution",
        "no such host",
        "11001",
        "11002",
        "11004",
    ]) {
        Failure::Dns
    } else if has(&[
        "proxy authorization required",
        "proxy authentication required",
    ]) {
        Failure::ProxyAuth
    } else if has(&[
        "connection reset",
        "10054",
        "unexpected end of file",
        "unexpected eof",
        "connection closed",
        "broken pipe",
        "io error establishing tunnel",
    ]) {
        // hyper-util reports resets during CONNECT as "tunnel error". They
        // say nothing about the correctness of the user's proxy settings.
        Failure::Interrupted
    } else if has(&[
        "tunnel error:",
        "unsuccessful tunnel",
        "proxy connect failed",
    ]) {
        Failure::Proxy
    } else if has(&["tls", "ssl", "schannel", "handshake"]) {
        Failure::Tls
    } else if connecting {
        Failure::Connect
    } else {
        Failure::Interrupted
    }
}

pub(crate) fn network_message(host: &str, issue: Failure) -> String {
    match issue {
        Failure::Timeout => format!("Истекло время ожидания {host}."),
        Failure::Certificate => format!("Не удалось проверить сертификат {host}. Проверь дату, время и доверенные корневые сертификаты Windows."),
        Failure::Dns => format!("DNS не нашёл {host}. Проверь сетевое подключение и настройки DNS."),
        Failure::ProxyAuth => format!("Прокси запросил авторизацию для {host} (HTTP 407). Проверь настройки прокси Windows."),
        Failure::Proxy => format!("Промежуточный сервер не смог установить соединение с {host}. Повтори попытку."),
        Failure::Tls => format!("Не удалось согласовать TLS с {host}. Проверь параметры HTTPS."),
        Failure::Connect => format!("Не удалось подключиться к {host} по HTTPS."),
        Failure::Interrupted => format!("Соединение с {host} прервано. Повтори попытку."),
    }
}

pub fn safe_part(s: &str) -> bool {
    if s.is_empty()
        || s.len() > 255
        || s.ends_with(['.', ' '])
        || s.chars().any(|c| {
            c.is_control()
                || "<>:\"/\\|?*".contains(c)
                || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}')
        })
    {
        return false;
    }
    let name = s
        .split('.')
        .next()
        .unwrap_or("")
        .trim_end()
        .to_ascii_uppercase();
    let port = name
        .strip_prefix("COM")
        .or_else(|| name.strip_prefix("LPT"));
    !matches!(
        name.as_str(),
        "CON" | "PRN" | "NUL" | "AUX" | "CONIN$" | "CONOUT$"
    ) && !port.is_some_and(|p| p.chars().count() == 1 && "0123456789¹²³".contains(p))
}
pub fn safe_rel(s: &str) -> bool {
    !s.is_empty() && s.len() <= 1024 && s.split('/').all(safe_part)
}

pub fn linked(meta: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if meta.file_attributes() & 0x400 != 0 {
            return true;
        }
    }
    meta.file_type().is_symlink()
}
pub fn ensure_real(p: &Path) -> Result<()> {
    for a in p.ancestors().filter(|v| !v.as_os_str().is_empty()) {
        match fs::symlink_metadata(a) {
            Ok(m) if linked(&m) => {
                return Err(
                    "Папка или файл перенаправлены. Выбери обычный локальный каталог.".into(),
                )
            }
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(disk(e)),
            _ => (),
        }
    }
    Ok(())
}

pub fn disk(e: std::io::Error) -> String {
    match e.kind() {
        std::io::ErrorKind::StorageFull => "Недостаточно места на диске.".into(),
        std::io::ErrorKind::PermissionDenied => {
            "Доступ к файлу запрещён. Проверь права и закрой использующие его программы.".into()
        }
        _ => format!("Ошибка работы с файлами ({:?}).", e.kind()),
    }
}

pub fn publish(file: tempfile::NamedTempFile, to: &Path) -> Result<()> {
    let mut pending = file;
    for i in 0..4 {
        match pending.persist(to) {
            Ok(_) => return Ok(()),
            Err(e) if i < 3 && e.error.kind() == std::io::ErrorKind::PermissionDenied => {
                pending = e.file;
                std::thread::sleep(Duration::from_millis(200));
            }
            Err(e) => return Err(disk(e.error)),
        }
    }
    Err("Не удалось заменить файл.".into())
}
pub fn atomic_write(path: &Path, data: &[u8]) -> Result<()> {
    let parent = path.parent().ok_or("Недопустимый путь.")?;
    ensure_real(path)?;
    fs::create_dir_all(parent).map_err(disk)?;
    let mut tmp = tempfile::Builder::new()
        .suffix(".part")
        .tempfile_in(parent)
        .map_err(disk)?;
    tmp.write_all(data).map_err(disk)?;
    tmp.as_file().sync_all().map_err(disk)?;
    publish(tmp, path)
}

/// Only used for public game downloads. Account endpoints have their own policy.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum NetworkMode {
    #[default]
    Auto,
    System,
    Direct,
}

#[derive(Clone)]
struct Route {
    client: Client,
    other_tls: Option<Client>,
    direct: bool,
}
impl Route {
    fn new(direct: bool) -> Result<Self> {
        let builder = || {
            let builder = Client::builder();
            let builder = if direct { builder.no_proxy() } else { builder };
            builder
                .user_agent(concat!(
                    "BlockHarbor-Development/",
                    env!("CARGO_PKG_VERSION")
                ))
                .https_only(true)
                .min_tls_version(reqwest::tls::Version::TLS_1_2)
                .read_timeout(Duration::from_secs(30))
                .pool_max_idle_per_host(8)
                .connect_timeout(Duration::from_secs(12))
                .timeout(Duration::from_secs(90))
                .redirect(reqwest::redirect::Policy::custom(|p| {
                    if p.previous().len() >= 5 || !allowed(p.url()) {
                        p.stop()
                    } else {
                        p.follow()
                    }
                }))
        };
        // Both backends verify the host and the certificate chain. Windows uses
        // Schannel by default, so intermediates and proxy settings match the OS.
        let rustls = builder().use_rustls_tls().build();
        #[cfg(windows)]
        let (client, other_tls) = match builder().use_native_tls().build() {
            Ok(system) => (Ok(system), rustls.ok()),
            Err(_) => (rustls, None),
        };
        #[cfg(not(windows))]
        let (client, other_tls) = (rustls, None);
        let client = client.map_err(|_| "Не удалось инициализировать HTTPS.")?;
        Ok(Self {
            client,
            other_tls,
            direct,
        })
    }
}

// These preferences live only for a single operation. A proxy failure on one
// host never changes how the next, unrelated host is contacted.
#[derive(Default)]
struct Preferred {
    direct: BTreeSet<String>,
    mirror: BTreeMap<String, String>,
}

type Progress = Arc<dyn Fn(&str, u64, u64) + Send + Sync>;
#[derive(Clone)]
pub struct Ctx {
    pub root: PathBuf,
    legacy_cache: Option<PathBuf>,
    pub(crate) inventory: Arc<Mutex<BTreeSet<PathBuf>>>,
    primary: Route,
    alternate: Option<Route>,
    preferred: Arc<Mutex<Preferred>>,
    net: Arc<tokio::runtime::Runtime>,
    #[cfg(test)]
    test_server: Option<std::net::SocketAddrV4>,
    stop: Arc<AtomicBool>,
    report: Progress,
    history: history::History,
}
impl Ctx {
    pub fn new(root: PathBuf) -> Result<Self> {
        Self::with_progress(root, Arc::new(AtomicBool::new(false)), |_, _, _| {})
    }
    pub fn with_progress<F: Fn(&str, u64, u64) + Send + Sync + 'static>(
        root: PathBuf,
        stop: Arc<AtomicBool>,
        f: F,
    ) -> Result<Self> {
        Self::with_network(root, stop, NetworkMode::Auto, f)
    }
    pub fn with_network<F: Fn(&str, u64, u64) + Send + Sync + 'static>(
        root: PathBuf,
        stop: Arc<AtomicBool>,
        mode: NetworkMode,
        f: F,
    ) -> Result<Self> {
        let root = std::path::absolute(root).map_err(disk)?;
        ensure_real(&root)?;
        fs::create_dir_all(&root).map_err(disk)?;
        let net = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .enable_all()
            .build()
            .map_err(disk)?;
        let primary = Route::new(mode == NetworkMode::Direct)?;
        let alternate = (mode == NetworkMode::Auto)
            .then(|| Route::new(true))
            .transpose()?;
        Ok(Self {
            root,
            legacy_cache: None,
            history: history::History::default(),
            inventory: Arc::new(Mutex::new(BTreeSet::new())),
            primary,
            alternate,
            preferred: Arc::new(Mutex::new(Preferred::default())),
            net: Arc::new(net),
            #[cfg(test)]
            test_server: None,
            stop,
            report: Arc::new(f),
        })
    }
    pub(crate) fn starter_io(&self) -> (Arc<AtomicBool>, history::History) {
        (self.stop.clone(), self.history.clone())
    }
    pub(crate) fn with_history(mut self, history: &history::History) -> Self {
        self.history = history.clone();
        self
    }
    fn preferred(&self) -> std::sync::MutexGuard<'_, Preferred> {
        self.preferred.lock().unwrap_or_else(|e| e.into_inner())
    }
    pub fn check(&self) -> Result<()> {
        if self.stop.load(Ordering::Acquire) {
            Err("Установка отменена.".into())
        } else {
            Ok(())
        }
    }
    pub fn progress(&self, stage: &str, done: u64, total: u64) {
        (self.report)(stage, done, total);
    }
    pub fn resolve(&self, path: &Path) -> Result<PathBuf> {
        if path.as_os_str().is_empty() || path.is_absolute() {
            return Err("Требуется относительный путь.".into());
        }
        let mut dst = self.root.clone();
        for c in path.components() {
            let Component::Normal(name) = c else {
                return Err("Путь выходит за пределы игры.".into());
            };
            if !name.to_str().is_some_and(safe_part) {
                return Err("Недопустимое имя файла.".into());
            }
            dst.push(name);
            match fs::symlink_metadata(&dst) {
                Ok(m) if linked(&m) => {
                    return Err("Путь содержит ссылку или точку подключения.".into())
                }
                Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(disk(e)),
                _ => (),
            }
        }
        Ok(dst)
    }
    pub fn write(&self, path: &Path, data: &[u8]) -> Result<()> {
        self.track(path);
        self.check()?;
        atomic_write(&self.resolve(path)?, data)
    }
    pub(crate) fn track(&self, path: &Path) {
        self.inventory
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .insert(path.to_path_buf());
    }
    fn pause(&self, ms: u64) -> Result<()> {
        for _ in 0..ms.div_ceil(100) {
            self.check()?;
            std::thread::sleep(Duration::from_millis(100));
        }
        Ok(())
    }
    // Interrupt a stalled DNS lookup, connection or body read without detaching
    // file writers. The whole future is dropped on cancellation.
    fn wait<T>(&self, future: impl std::future::Future<Output = T>) -> Result<T> {
        self.net.block_on(async {
            let mut work = std::pin::pin!(future);
            loop {
                self.check()?;
                if let Ok(result) =
                    tokio::time::timeout(Duration::from_millis(100), &mut work).await
                {
                    return Ok(result);
                }
            }
        })
    }
    fn response(
        &self,
        parsed: &Url,
        large: bool,
        offset: u64,
        has_mirrors: bool,
    ) -> std::result::Result<Response, RequestFailure> {
        let host = parsed.host_str().unwrap_or("?");
        #[cfg(test)]
        let parsed = if let Some(addr) = self.test_server {
            assert!(addr.ip().is_loopback());
            Url::parse(&format!("http://{addr}/{host}{}", parsed.path())).unwrap()
        } else {
            parsed.clone()
        };
        let send = |client: &Client| {
            let mut request = client
                .get(parsed.clone())
                .timeout(Duration::from_secs(if large { 300 } else { 45 }));
            if offset > 0 {
                request = request.header(RANGE, format!("bytes={offset}-"));
            }
            self.wait(async { request.send().await })
        };
        let connect = |route: &Route| -> Result<std::result::Result<Response, Failure>> {
            let sent = send(&route.client)?.map_err(|e| classify(&e));
            if let Some(other) = &route.other_tls {
                // A failed CONNECT tunnel or DNS lookup cannot be fixed by a
                // different TLS engine. Switch routes immediately in Auto.
                if matches!(
                    sent,
                    Err(Failure::Certificate | Failure::Tls | Failure::Connect)
                ) {
                    return Ok(send(other)?.map_err(|e| classify(&e)));
                }
            }
            Ok(sent)
        };
        let (mut current, mut next) = match &self.alternate {
            Some(direct) if self.preferred().direct.contains(host) => (direct, Some(&self.primary)),
            other => (&self.primary, other.as_ref()),
        };
        let mut failed_route = None;
        for attempt in 0..3 {
            self.check()?;
            let mut wait = 400u64 << attempt;
            let response = connect(current)?;
            let response = match response {
                Ok(resp) if resp.status().as_u16() == 407 => Err(Failure::ProxyAuth),
                other => other,
            };
            match response {
                Ok(resp)
                    if resp.status().as_u16() == 200
                        || (offset > 0 && resp.status().as_u16() == 206) =>
                {
                    if self.alternate.is_some() {
                        let mut prefs = self.preferred();
                        if current.direct {
                            prefs.direct.insert(host.into());
                        } else {
                            prefs.direct.remove(host);
                        }
                    }
                    return Ok(resp);
                }
                Ok(resp) => {
                    let code = resp.status().as_u16();
                    if attempt == 2
                        || (has_mirrors && code != 429)
                        || !(matches!(code, 408 | 429 | 500 | 502 | 503 | 504))
                    {
                        return Err(RequestFailure {
                            message: format!("{host} вернул HTTP {code}."),
                            transient: matches!(code, 408 | 500 | 502 | 503 | 504),
                        });
                    }
                    if let Some(after) = resp
                        .headers()
                        .get(RETRY_AFTER)
                        .and_then(|v| v.to_str().ok())
                        .and_then(|s| s.parse::<u64>().ok())
                    {
                        if after > 20 {
                            return Err(format!(
                                "{host} временно ограничил запросы. Повтори позже."
                            )
                            .into());
                        }
                        wait = wait.max(after * 1000);
                    }
                }
                Err(issue) => {
                    if let Some(route) = next.take().filter(|_| attempt < 2) {
                        failed_route = Some((current.direct, issue));
                        current = route;
                        continue;
                    }
                    let transient = issue.retry_after(failed_route.map(|(_, first)| first));
                    if attempt == 2 || has_mirrors || !transient {
                        let describe = |direct, error| {
                            let name = if direct {
                                "Без прокси"
                            } else {
                                "Системное подключение"
                            };
                            format!("{name} — {}", network_message(host, error))
                        };
                        let msg = describe(current.direct, issue);
                        let message = match failed_route {
                            Some((direct, first)) if first != issue => {
                                format!("{} {msg}", describe(direct, first))
                            }
                            Some(_) => format!(
                                "Системное и прямое подключения не удались. {}",
                                network_message(host, issue)
                            ),
                            None => msg,
                        };
                        return Err(RequestFailure { message, transient });
                    }
                    // If the direct route cannot resolve the host, retry the
                    // temporarily interrupted system route after a short pause.
                    if failed_route.is_some_and(|(direct, first)| !direct && first.transient()) {
                        failed_route = Some((current.direct, issue));
                        current = &self.primary;
                    }
                }
            }
            self.pause(wait + u64::from(uuid::Uuid::new_v4().as_bytes()[0]))?;
        }
        Err(String::from("Не удалось скачать файл.").into())
    }
    pub fn bytes(&self, url: &str, limit: usize) -> Result<Vec<u8>> {
        let mut response = self
            .response(&source(url)?, limit > 16 * 1024 * 1024, 0, false)
            .map_err(|failure| failure.message)?;
        let limit = (limit as u64).min(MAX_FILE);
        if response.content_length().is_some_and(|n| n > limit) {
            return Err("Файл источника больше допустимого.".into());
        }
        self.wait(async {
            let mut buf = Vec::new();
            while let Some(block) = response
                .chunk()
                .await
                .map_err(|_| "Загрузка прервалась. Повтори попытку.")?
            {
                self.check()?;
                if (buf.len() + block.len()) as u64 > limit {
                    return Err("Превышен размер ответа.".into());
                }
                buf.extend_from_slice(&block);
            }
            Ok(buf)
        })?
    }
    pub fn json(&self, url: &str) -> Result<serde_json::Value> {
        serde_json::from_slice(&self.bytes(url, 16 * 1024 * 1024)?)
            .map_err(|_| "Источник вернул неверный JSON.".into())
    }
    fn receipt(&self, a: &Artifact) -> Result<PathBuf> {
        let key = hex::encode(Sha256::digest(
            format!("{}\n{}", a.url, a.path.to_string_lossy()).as_bytes(),
        ));
        self.resolve(&PathBuf::from(".verified").join(key))
    }
    pub(crate) fn verified(&self, a: &Artifact, p: &Path) -> Result<bool> {
        let Ok(meta) = fs::symlink_metadata(p) else {
            return Ok(false);
        };
        if !meta.is_file()
            || linked(&meta)
            || (meta.len() == 0 && a.size != Some(0))
            || meta.len() > MAX_FILE
            || a.size.is_some_and(|s| s != meta.len())
        {
            return Ok(false);
        }
        let expected = match &a.sha1 {
            Some(s) => s.clone(),
            None => {
                let path = self.receipt(a)?;
                if !fs::metadata(&path).is_ok_and(|m| m.len() == 64) {
                    return Ok(false);
                }
                let bytes = fs::read(path).map_err(disk)?;
                let Ok(digest) = String::from_utf8(bytes) else {
                    return Ok(false);
                };
                digest
            }
        };
        let mut file = fs::File::open(p).map_err(disk)?;
        let mut hash = Content::default();
        let mut buf = [0; 65536];
        loop {
            self.check()?;
            let n = file.read(&mut buf).map_err(disk)?;
            if n == 0 {
                break;
            }
            hash.update(&buf[..n], a)?;
        }
        Ok(hash
            .finish(a)
            .is_ok_and(|digest| expected.eq_ignore_ascii_case(&digest)))
    }
    pub fn fetch(&self, a: &Artifact) -> Result<()> {
        self.track(&a.path);
        self.check()?;
        let p = self.resolve(&a.path)?;
        if a.sha1
            .as_ref()
            .is_some_and(|s| s.len() != 40 || !s.bytes().all(|c| c.is_ascii_hexdigit()))
            || a.size.is_some_and(|n| n > MAX_FILE)
        {
            return Err("Неверные данные файла в манифесте.".into());
        }
        if self.verified(a, &p)? {
            return Ok(());
        }
        let mut urls = sources(a)?;
        let parent = p.parent().ok_or("Неверный путь.")?;
        fs::create_dir_all(parent).map_err(disk)?;
        if self.reuse_legacy(a, &urls[0], &p)? {
            return Ok(());
        }
        let mut tmp = tempfile::Builder::new()
            .suffix(".part")
            .tempfile_in(parent)
            .map_err(disk)?;
        let ticket = self
            .history
            .begin(&a.path, a.size.unwrap_or_default(), &self.stop);
        let mut hash = Content::default();
        let has_mirrors = urls.len() > 1;
        let original = urls[0].host_str().unwrap_or("?").to_owned();
        if has_mirrors {
            if let Some(host) = self.preferred().mirror.get(&original) {
                if let Some(index) = urls.iter().position(|u| u.host_str() == Some(host)) {
                    urls.rotate_left(index);
                }
            }
        }
        let mut failures = vec![String::new(); urls.len()];
        // Give each source one chance before waiting. Retry only transient
        // failures, keeping hard failures (e.g. 404 or a bad digest) final.
        let mut retry = vec![true; urls.len()];
        for attempt in 0..urls.len() * 3 {
            self.check()?;
            let index = attempt % urls.len();
            if has_mirrors {
                if index == 0 && attempt != 0 {
                    if !retry.contains(&true) {
                        break;
                    }
                    let delay = if attempt == urls.len() { 700 } else { 1900 };
                    self.pause(delay + u64::from(uuid::Uuid::new_v4().as_bytes()[0]))?;
                }
                if !std::mem::take(&mut retry[index]) {
                    continue;
                }
            }
            let url = &urls[index];
            let request_offset = hash.resume(a);
            let mut response = match self.response(
                url,
                a.size.unwrap_or(MAX_FILE) > 8 * 1024 * 1024,
                request_offset,
                has_mirrors,
            ) {
                Ok(resp) => resp,
                Err(e) if has_mirrors => {
                    self.check()?;
                    retry[index] = e.transient;
                    failures[index] = e.message;
                    continue;
                }
                Err(e) => return Err(e.message),
            };
            let offset = if response.status().as_u16() == 206 {
                let range = response
                    .headers()
                    .get(CONTENT_RANGE)
                    .and_then(|h| h.to_str().ok());
                if !valid_range(range, request_offset, a.size) {
                    if has_mirrors {
                        failures[index] = format!(
                            "{} вернул неверный диапазон файла.",
                            url.host_str().unwrap_or("?")
                        );
                        continue;
                    }
                    return Err("Сервер вернул неверный диапазон файла.".into());
                }
                request_offset
            } else {
                if hash.len > 0 {
                    tmp.as_file_mut().set_len(0).map_err(disk)?;
                    std::io::Seek::rewind(tmp.as_file_mut()).map_err(disk)?;
                    hash = Content::default();
                }
                0
            };
            if response
                .content_length()
                .is_some_and(|n| n > MAX_FILE - offset || a.size.is_some_and(|s| n + offset != s))
            {
                if has_mirrors {
                    failures[index] = format!(
                        "{} указал неверный размер файла.",
                        url.host_str().unwrap_or("?")
                    );
                    continue;
                }
                return Err("Сервер указал неверный размер файла.".into());
            }
            ticket.start(
                offset,
                a.size
                    .or_else(|| response.content_length().map(|n| n + offset))
                    .unwrap_or_default(),
            );
            let mut can_retry = true;
            let mut interrupted = false;
            let check: Result<String> = self.wait(async {
                while let Some(block) = response.chunk().await.map_err(|_| {
                    interrupted = true;
                    "Загрузка файла прервалась."
                })? {
                    self.check()?;
                    hash.update(&block, a)?;
                    if let Err(e) = tmp.write_all(&block) {
                        can_retry = false;
                        return Err(disk(e));
                    }
                    ticket.received(block.len());
                }
                ticket.verify();
                interrupted = a.size.is_some_and(|size| hash.len < size);
                hash.finish(a)
            })?;
            self.check()?;
            let got = match check {
                Ok(h) => h,
                Err(e) if !can_retry => return Err(e),
                Err(e) if has_mirrors => {
                    retry[index] = interrupted;
                    failures[index] = format!("{} — {e}", url.host_str().unwrap_or("?"));
                    continue;
                }
                Err(e) if attempt == 2 => return Err(e),
                Err(_) => {
                    self.pause(400 << attempt)?;
                    continue;
                }
            };
            tmp.flush().map_err(disk)?;
            publish(tmp, &p)?;
            if has_mirrors {
                let mut prefs = self.preferred();
                let used = url.host_str().unwrap_or("?");
                if used == original {
                    prefs.mirror.remove(&original);
                } else {
                    prefs.mirror.insert(original, used.to_owned());
                }
            }
            if a.sha1.is_none() {
                atomic_write(&self.receipt(a)?, got.as_bytes())?;
            }
            ticket.done();
            return Ok(());
        }
        self.check()?;
        Err(format!(
            "Не удалось получить файл с {original} и резервных серверов. {}",
            failures.join(" ")
        ))
    }
    pub fn batch(&self, stage: &str, items: Vec<Artifact>) -> Result<()> {
        let mut unique = BTreeMap::new();
        for a in items {
            let key = a.path.to_string_lossy().replace('\\', "/").to_lowercase();
            if let Some(b) = unique.insert(key, a.clone()) {
                if b.sha1 != a.sha1
                    || b.size != a.size
                    || b.path != a.path
                    || (b.sha1.is_none() && b.url != a.url)
                {
                    return Err(format!("Конфликт файлов в {stage}."));
                }
            }
        }
        let items = unique.into_values().collect::<Vec<_>>();
        crate::space::check(self, &items)?;
        let n = items.len();
        let next = AtomicUsize::new(0);
        let status = std::sync::Mutex::new((0usize, None));
        self.progress(stage, 0, n as u64);
        std::thread::scope(|s| {
            for _ in 0..8.min(n) {
                s.spawn(|| loop {
                    let i = next.fetch_add(1, Ordering::Relaxed);
                    if i >= n || status.lock().unwrap_or_else(|e| e.into_inner()).1.is_some() {
                        break;
                    }
                    let a = &items[i];
                    let result = self.fetch(a);
                    let mut state = status.lock().unwrap_or_else(|e| e.into_inner());
                    match result {
                        Err(e) => {
                            if state.1.is_none() {
                                state.1 = Some(format!(
                                    "{} · {}. {}",
                                    stage,
                                    a.path.file_name().unwrap_or_default().to_string_lossy(),
                                    e
                                ));
                            }
                            break;
                        }
                        Ok(()) => {
                            state.0 += 1;
                            self.progress(stage, state.0 as u64, n as u64);
                        }
                    }
                });
            }
        });
        self.check()?;
        match status.into_inner().unwrap_or_else(|p| p.into_inner()).1 {
            Some(e) => Err(e),
            None => Ok(()),
        }
    }
}

fn valid_range(header: Option<&str>, offset: u64, size: Option<u64>) -> bool {
    let Some(size) = size.filter(|&n| n > offset && offset > 0) else {
        return false;
    };
    header.is_some_and(|s| s == format!("bytes {offset}-{}/{}", size - 1, size))
}

#[derive(Default)]
struct Content {
    len: u64,
    sha1: Sha1,
    sha256: Sha256,
}
impl Content {
    fn update(&mut self, bytes: &[u8], a: &Artifact) -> Result<()> {
        let next = self.len + bytes.len() as u64;
        if next > MAX_FILE || a.size.is_some_and(|s| next > s) {
            return Err("Размер файла превысил ожидаемый.".into());
        }
        self.len = next;
        if a.sha1.is_some() {
            self.sha1.update(bytes);
        } else {
            self.sha256.update(bytes);
        }
        Ok(())
    }
    fn resume(&self, a: &Artifact) -> u64 {
        if self.len > 0
            && a.sha1.is_some()
            && a.size.is_some_and(|n| n >= 1024 * 1024 && self.len < n)
        {
            self.len
        } else {
            0
        }
    }
    fn finish(&self, a: &Artifact) -> Result<String> {
        if a.size.is_some_and(|s| self.len != s) || (self.len == 0 && a.size != Some(0)) {
            return Err("Файл скачан не полностью.".into());
        }
        if let Some(expected) = &a.sha1 {
            let digest = hex::encode(self.sha1.clone().finalize());
            if !expected.eq_ignore_ascii_case(&digest) {
                return Err("Контрольная сумма файла не совпала.".into());
            }
            Ok(digest)
        } else {
            Ok(hex::encode(self.sha256.clone().finalize()))
        }
    }
}

#[cfg(test)]
mod tests;
