//! Public stable releases. The feed can nominate a version but never a URL,
//! a signing key, an install path or a command. Authenticate before unzipping.
use super::*;
use crate::NetworkMode;
use reqwest::{header, redirect::Policy, Client, StatusCode};
use std::time::{Duration, Instant, SystemTime};
use url::Url;

const PREFIX: &str = "/dedt1mon/BlockHarbor/releases/";
const INDEX: &str = "https://github.com/dedt1mon/BlockHarbor/releases/latest/download/BlockHarbor-update.json";
const NETWORK: &str = "Не удалось получить обновление BlockHarbor с GitHub.";
const LIMIT: u64 = 64 * 1024;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Feed {
    format: u32,
    version: String,
    min_data_schema: u32,
    max_data_schema: u32,
    package: Option<Asset>,
}
#[derive(Deserialize)]
struct Asset {
    name: String,
    size: u64,
    sha256: String,
}

pub(super) fn stable(channel: Channel, version: &str) -> bool {
    channel == Channel::Development
        && version.len() <= 64
        && Version::parse(version).is_ok_and(|v|
            v.major == 4 && v.pre.is_empty() && v.build.is_empty())
}

fn offer(input: &[u8], current: &str) -> Result<Option<(String, Asset)>> {
    if input.len() > LIMIT as usize { return Err(BAD.into()); }
    let f: Feed = serde_json::from_slice(input).map_err(|_| BAD)?;
    if f.format != 1 || !stable(Channel::Development, &f.version) ||
       f.min_data_schema == 0 || f.min_data_schema > 2 || f.max_data_schema < 2 {
        return Err(BAD.into());
    }
    if !newer(&f.version, current) { return Ok(None); }
    let asset = f.package.ok_or(BAD)?;
    if asset.name != format!("BlockHarbor-{}.bhupdate", f.version) ||
       !(13..=package::MAX).contains(&asset.size) || !package::hash_ok(&asset.sha256) {
        return Err(BAD.into());
    }
    Ok(Some((f.version, asset)))
}

fn validate(version: &str, asset: &Asset, bytes: &[u8]) -> Result<Bundle> {
    if bytes.len() as u64 != asset.size || package::digest(bytes) != asset.sha256 {
        return Err(STALE.into());
    }
    let b = Bundle::authenticated(bytes)?;
    if b.version != version || !stable(b.channel, &b.version) {
        return Err(BAD.into());
    }
    Ok(b)
}

fn allowed(url: &Url) -> bool {
    url.scheme() == "https" && url.port().is_none() && url.username().is_empty()
        && url.password().is_none() && url.fragment().is_none()
        && match url.host_str() {
            Some("github.com") => url.path().strip_prefix(PREFIX)
                .is_some_and(|p| p.starts_with("download/v") || p == "latest/download/BlockHarbor-update.json"),
            Some("release-assets.githubusercontent.com" | "objects.githubusercontent.com") => true,
            _ => false,
        }
}

type Validator = (header::HeaderName, header::HeaderValue);

fn validator(headers: &header::HeaderMap) -> Option<Validator> {
    for (key, request) in [
        (header::ETAG, header::IF_NONE_MATCH),
        (header::LAST_MODIFIED, header::IF_MODIFIED_SINCE),
    ] {
        if let Some(value) = headers.get(key).filter(|v| (1..=512).contains(&v.len()) && v.as_bytes() != b"*") {
            return Some((request, value.clone()));
        }
    }
    None
}

// GitHub may supply either a delay, an HTTP date or a UTC reset timestamp.
// Bound unreasonable values and never retry a throttled request via a proxy fallback.
fn rate_limit(status: StatusCode, headers: &header::HeaderMap, now: u64) -> Option<Duration> {
    if status.is_success() || status == StatusCode::NOT_MODIFIED {
        return None;
    }
    let value = |name: &str| headers.get(name)?.to_str().ok();
    let retry = value("retry-after").and_then(|v| {
        v.parse::<u64>().ok().or_else(|| {
            let date = time::OffsetDateTime::parse(v, &time::format_description::well_known::Rfc2822).ok()?;
            Some(u64::try_from(date.unix_timestamp()).ok()?.saturating_sub(now))
        })
    });
    let reset = value("x-ratelimit-reset")
        .and_then(|s| s.parse::<u64>().ok()).map(|s| s.saturating_sub(now));
    if status != StatusCode::TOO_MANY_REQUESTS && status != StatusCode::FORBIDDEN && retry.is_none() {
        return None;
    }
    Some(Duration::from_secs(retry.max(reset).unwrap_or(60).clamp(30, 86400)))
}

struct Response {
    bytes: Vec<u8>,
    validator: Option<Validator>,
}

async fn get(
    direct: bool, url: &str, limit: u64, condition: Option<&Validator>, throttle: &mut Option<Instant>,
) -> Result<Option<Response>> {
    let builder = Client::builder()
        .user_agent(concat!("BlockHarbor/",env!("CARGO_PKG_VERSION")))
        .https_only(true).min_tls_version(reqwest::tls::Version::TLS_1_2)
        .connect_timeout(Duration::from_secs(10)).read_timeout(Duration::from_secs(30))
        .timeout(Duration::from_secs(if url == INDEX { 30 } else { 300 })).referer(false)
        .redirect(Policy::custom(|a| {
            if a.previous().len() < 5 && allowed(a.url()) { a.follow() } else { a.stop() }
        }));
    let client = if direct { builder.no_proxy() } else { builder }.build().map_err(|_| NETWORK)?;
    let mut request = client.get(url);
    if url == INDEX {
        request = request.header(header::CACHE_CONTROL, "no-cache");
        if let Some((name, value)) = condition {
            request = request.header(name.clone(), value.clone());
        }
    }
    let mut res = request.send().await.map_err(|_| NETWORK)?;
    if !allowed(res.url()) { return Err(BAD.into()); }
    let now = SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).unwrap_or_default();
    if let Some(delay) = rate_limit(res.status(), res.headers(), now.as_secs()) {
        *throttle = Some(Instant::now() + delay);
        return Err(NETWORK.into());
    }
    if res.status() == StatusCode::NOT_MODIFIED && url == INDEX && condition.is_some() {
        return Ok(None);
    }
    if res.status() != StatusCode::OK || res.content_length().is_some_and(|n| n > limit) {
        return Err(BAD.into());
    }
    let validator = validator(res.headers());
    let mut bytes = Vec::with_capacity(res.content_length().unwrap_or(0) as usize);
    let mut last=0;
    while let Some(chunk) = res.chunk().await.map_err(|_| NETWORK)? {
        if chunk.len() > limit as usize - bytes.len() { return Err(BAD.into()); }
        bytes.extend_from_slice(&chunk);
        let done=bytes.len() as u64;
        if url!=INDEX && (done==limit || done-last>=256*1024) {
            super::report("download",done,limit,"");
            last=done;
        }
    }
    Ok(Some(Response { bytes, validator }))
}

// Called only on bh-update. No launcher mutex is held across HTTP or validation.
fn request(
    mode: NetworkMode, url: &str, limit: u64, condition: Option<&Validator>, throttle: &mut Option<Instant>,
) -> Result<Option<Response>> {
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().map_err(disk)?;
    let result = rt.block_on(get(mode == NetworkMode::Direct, url, limit, condition, throttle));
    match result {
        Err(e) if e == NETWORK && mode == NetworkMode::Auto && throttle.is_none() =>
            rt.block_on(get(true, url, limit, condition, throttle)),
        other => other,
    }
}

// Keep validators only together with a successfully parsed response. A 304
// must not lose an offer that arrived during a game. After consuming it, a
// failed transfer or a late opt-out must allow the same release to be retried.
#[derive(Default)]
pub(crate) struct Poll {
    condition: Option<Validator>,
    available: Option<(String, Asset)>,
    next: Option<Instant>,
    throttle: Option<Instant>,
    failures: u8,
}

pub(crate) const INTERVAL: Duration = Duration::from_secs(300);
pub(crate) struct Download(Bundle);

impl Poll {
    pub(crate) fn wake(&mut self) {
        self.condition = None;
        self.available = None;
        self.next = self.throttle;
    }

    pub(crate) fn has_offer(&self) -> bool {
        self.available.is_some()
    }

    pub(crate) fn delay(&self) -> Duration {
        self.next.map(|n| n.saturating_duration_since(Instant::now())).unwrap_or_default()
    }

    pub(crate) fn failed(&mut self) -> Duration {
        self.wake();
        let retry = Duration::from_secs(30 << self.failures.min(5));
        self.failures = self.failures.saturating_add(1);
        self.next = self.throttle.max(Some(Instant::now() + retry));
        self.delay()
    }

    fn accept(&mut self, response: Option<Response>, current: &str) -> Result<()> {
        if let Some(r) = response {
            self.available = offer(&r.bytes, current)?;
            self.condition = r.validator;
        } else if self.condition.is_none() {
            return Err(BAD.into());
        }
        self.next = Some(Instant::now() + INTERVAL);
        if self.available.is_none() {
            self.failures = 0;
        }
        Ok(())
    }

    pub(crate) fn check(&mut self, mode: NetworkMode) -> Result<Option<&str>> {
        if self.delay().is_zero() {
            self.throttle = None;
            let response = request(mode, INDEX, LIMIT, self.condition.as_ref(), &mut self.throttle)?;
            self.accept(response, running_version())?;
        }
        Ok(self.available.as_ref().map(|(v, _)| v.as_str()))
    }

    pub(crate) fn download(&mut self, mode: NetworkMode) -> Result<Download> {
        let (version, asset) = self.available.take().ok_or(STALE)?;
        self.condition = None;
        let url = format!("https://github.com{PREFIX}download/v{version}/{}", asset.name);
        let response = request(mode, &url, asset.size, None, &mut self.throttle)?.ok_or(BAD)?;
        super::report("verify",0,0,"");
        validate(&version, &asset, &response.bytes).map(Download)
    }
}

// Keep only the identity, not the package bytes, while waiting for idle.
pub(crate) struct Installed(Slot);
impl Download {
    pub(crate) fn install(self, data: &Path) -> Result<Installed> {
        super::report("install",0,0,&self.0.version);
        self.0.install(&data.join("updates/versions"))?;
        Ok(Installed(Slot { version: self.0.version, id: Some(self.0.id) }))
    }
}
impl Runtime {
    fn eligible(&self, data: &Path) -> Result<Option<Ledger>> {
        let s = Ledger::read(&data.join("updates"))?;
        Ok((self.candidate.is_none() && s.automatic && s.attempts == 0 &&
            s.pending.is_none() && s.active.version == running_version() &&
            stable(s.channel, &s.active.version)).then_some(s))
    }
    pub(crate) fn online_enabled(&self, data: &Path) -> Result<bool> {
        Ok(self.eligible(data)?.is_some())
    }
    pub(crate) fn online_pending(&self, data: &Path) -> Result<Option<String>> {
        let s = Ledger::read(&data.join("updates"))?;
        let Some(pending) = s.pending else { return Ok(None) };
        Ok((self.candidate.is_none() && s.automatic && !pending.rollback && s.attempts == 0
            && s.active.version == running_version()
            && matches!(s.notice, Some(Notice::Staged | Notice::Deferred))
            && stable(s.channel, &s.active.version) && stable(s.channel, &pending.target.version))
            .then_some(pending.target.version))
    }
    // Called after install, while the launcher is idle. Never overwrite the
    // ledger snapshot with one read before network I/O or a settings change.
    pub(crate) fn commit_online(&self, data: &Path, download: &Installed) -> Result<Option<String>> {
        if let Some(mut s) = self.eligible(data)? {
            if !newer(&download.0.version, &s.active.version) {
                return Err(NO_NEW.into());
            }
            s.record_update(download.0.clone());
            s.notice = Some(Notice::Staged);
            s.save(&data.join("updates"))?;
            return Ok(Some(download.0.version.clone()));
        }
        Ok(None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn feed(v: &str) -> Value {
        json!({"format":1,"version":v,"minDataSchema":1,"maxDataSchema":2,
               "package":{"name":format!("BlockHarbor-{v}.bhupdate"),"size":1048576,"sha256":"a".repeat(64)}})
    }
    #[test]
    fn stable_newer_only_and_bounded_version_pinned_assets() {
        let check = |v: Value| offer(&serde_json::to_vec(&v).unwrap(), "4.0.3");
        assert!(check(feed("4.1.0")).unwrap().is_some());
        for v in ["4.0.1", "4.0.3"] { assert!(check(feed(v)).unwrap().is_none()); }
        for v in ["4.0.4-alpha.2","4.1.1-beta.1","4.1.0+build","5.0.0","../4.0.4","4.0.04"] {
            assert!(check(feed(v)).is_err());
        }
        for (k,v) in [("size",json!(0)),("size",json!(package::MAX+1)),("sha256",json!("bad")),("name",json!("../other"))] {
            let mut f=feed("4.0.4"); f["package"][k]=v;
            assert!(check(f).is_err());
        }
        let mut f=feed("4.0.4"); f["minDataSchema"]=json!(3);
        assert!(check(f).is_err());
        let bytes=b"BHUPD1\r\nbad bytes";
        let a=Asset{name:"fake".into(),size:bytes.len() as u64,sha256:package::digest(bytes)};
        assert!(validate("4.0.4",&a,bytes).is_err());
    }
    #[test]
    fn conditional_checks_keep_busy_offers_and_retry_incomplete_downloads() {
        let mut h = header::HeaderMap::new();
        h.insert(header::LAST_MODIFIED, "Sat, 12 Jun 1993 13:25:19 GMT".parse().unwrap());
        assert_eq!(validator(&h).unwrap().0, header::IF_MODIFIED_SINCE);
        h.insert(header::ETAG, "W/\"v1\"".parse().unwrap());
        assert_eq!(validator(&h).unwrap().0, header::IF_NONE_MATCH);
        let response = || Some(Response {
            bytes: serde_json::to_vec(&feed("4.0.6")).unwrap(),
            validator: validator(&h),
        });
        let mut poll = Poll::default();
        assert!(poll.accept(None, "4.0.5").is_err());
        poll.accept(response(), "4.0.5").unwrap();
        poll.accept(None, "4.0.5").unwrap();
        assert_eq!(poll.available.as_ref().unwrap().0, "4.0.6");
        assert_eq!(poll.condition, validator(&h));
        assert!(poll.delay() > Duration::from_secs(295));
        let broken = Response { bytes: vec![], validator: None };
        assert!(poll.accept(Some(broken), "4.0.5").is_err());
        assert_eq!(poll.condition, validator(&h));
        assert!(poll.failed() > Duration::from_secs(25));
        assert!(!poll.has_offer() && poll.condition.is_none());
        poll.accept(response(), "4.0.6").unwrap();
        poll.accept(None, "4.0.6").unwrap();
        assert!(!poll.has_offer() && poll.condition.is_some());
        poll.wake();
        assert!(poll.condition.is_none() && poll.delay().is_zero());
    }
    #[test]
    fn retries_are_bounded_and_preferences_do_not_bypass_github_limits() {
        let mut h = header::HeaderMap::new();
        let limited = StatusCode::TOO_MANY_REQUESTS;
        assert_eq!(rate_limit(limited, &h, 0), Some(Duration::from_secs(60)));
        h.insert(header::RETRY_AFTER, "Thu, 01 Jan 1970 00:02:00 GMT".parse().unwrap());
        assert_eq!(rate_limit(limited, &h, 0), Some(Duration::from_secs(120)));
        h.insert(header::RETRY_AFTER, "45".parse().unwrap());
        assert_eq!(rate_limit(StatusCode::SERVICE_UNAVAILABLE, &h, 0), Some(Duration::from_secs(45)));
        h.insert("x-ratelimit-reset", "850".parse().unwrap());
        assert_eq!(rate_limit(StatusCode::FORBIDDEN, &h, 250), Some(Duration::from_secs(600)));
        assert_eq!(rate_limit(StatusCode::OK, &h, 0), None);
        h.insert(header::RETRY_AFTER, "999999".parse().unwrap());
        assert_eq!(rate_limit(limited, &h, 0), Some(Duration::from_secs(86400)));
        let mut poll = Poll::default();
        poll.throttle = Some(Instant::now() + Duration::from_secs(600));
        assert!(poll.failed() > Duration::from_secs(590));
        poll.wake();
        assert!(poll.delay() > Duration::from_secs(590));
        for _ in 0..40 { poll.failed(); }
        assert!((950..=960).contains(&poll.delay().as_secs()));
    }
    #[test]
    fn redirects_stay_on_official_https_hosts() {
        for u in [INDEX,"https://github.com/dedt1mon/BlockHarbor/releases/download/v4.0.4/BlockHarbor-update.json",
                  "https://release-assets.githubusercontent.com/github-production-release-asset/a?ticket=b"] {
            assert!(allowed(&Url::parse(u).unwrap()));
        }
        for u in ["http://github.com/dedt1mon/BlockHarbor/releases/download/v4.0.3/a",
            "https://github.com/other/BlockHarbor/releases/download/v5/a",
            "https://release-assets.githubusercontent.com.invalid/a", "https://objects.githubusercontent.com:8443/a"] {
            assert!(!allowed(&Url::parse(u).unwrap()));
        }
    }
    #[test]
    fn respect_opt_out_pending_rollback_and_unacknowledged_start() {
        let tmp=tempfile::tempdir().unwrap();
        let data=tmp.path();
        let r=Runtime::default();
        let mut s=Ledger::new(CURRENT);
        let enabled=|s:&Ledger|{s.save(&data.join("updates")).unwrap();r.online_enabled(data).unwrap()};
        assert!(enabled(&s));
        s.automatic=false; assert!(!enabled(&s)); s.automatic=true;
        s.channel=Channel::Beta; assert!(!enabled(&s)); s.channel=Channel::Development;
        s.attempts=1; assert!(!enabled(&s)); s.attempts=0;
        s.previous=Some(Slot::base(CURRENT));
        s.pending=Some(Pending{target:Slot::base(CURRENT),rollback:true});
        assert!(!enabled(&s));
        assert!(r.online_pending(data).unwrap().is_none());
    }
    #[test]
    fn restart_only_automatic_staged_or_deferred_updates() {
        let tmp = tempfile::tempdir().unwrap();
        let runtime = Runtime::default();
        let mut s = Ledger::new(CURRENT);
        s.record_update(Slot { version: "4.99.1".into(), id: Some("a".repeat(64)) });
        let pending = |s: &Ledger| {
            s.save(&tmp.path().join("updates")).unwrap();
            runtime.online_pending(tmp.path()).unwrap()
        };
        assert!(pending(&s).is_none());
        for notice in [Notice::Staged, Notice::Deferred] {
            s.notice = Some(notice);
            assert_eq!(pending(&s).as_deref(), Some("4.99.1"));
        }
        s.automatic = false;
        assert!(pending(&s).is_none());
        s.automatic = true;
        s.attempts = 1;
        assert!(pending(&s).is_none());
    }
    #[test]
    #[ignore = "requires the exact release manifest and signed package"]
    fn production_feed_stages_once_and_respects_late_opt_out() {
        let path = |name| PathBuf::from(std::env::var_os(name).unwrap());
        let index = std::fs::read(path("BH_MANIFEST_FIXTURE")).unwrap();
        let mut bytes = std::fs::read(path("BH_SETUP_FIXTURE")).unwrap();
        assert!(offer(&index, CURRENT).unwrap().is_none());
        let base = "4.0.8";
        let (version, mut asset) = offer(&index, base).unwrap().unwrap();
        assert_eq!(version, CURRENT);
        assert!(validate("4.0.8", &asset, &bytes).is_err());
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path();
        let root = data.join("updates");
        let downloaded = Download(validate(&version, &asset, &bytes).unwrap());
        let installed = downloaded.install(data).unwrap();
        let dir = root.join("versions").join(installed.0.id.as_ref().unwrap());
        package::check_slot(&dir, CURRENT, installed.0.id.as_ref().unwrap()).unwrap();
        *bytes.last_mut().unwrap() ^= 1;
        assert!(validate(CURRENT, &asset, &bytes).is_err());
        asset.sha256 = package::digest(&bytes);
        assert!(validate(CURRENT, &asset, &bytes).is_err());
        // All signatures above use the production trust anchor. Only the
        // journal transition below models a client reporting an older version.
        let runtime = Runtime::default();
        let mut s = Ledger::new(base);
        s.automatic = false;
        s.save(&root).unwrap();
        super::super::tests::trial(base, || {
            assert!(runtime.commit_online(data, &installed).unwrap().is_none());
            assert!(Ledger::read(&root).unwrap().pending.is_none());
            s.automatic = true;
            s.save(&root).unwrap();
            assert_eq!(runtime.commit_online(data, &installed).unwrap().as_deref(), Some(CURRENT));
            assert_eq!(runtime.online_pending(data).unwrap().as_deref(), Some(CURRENT));
            let saved = Ledger::read(&root).unwrap();
            assert_eq!(saved.active, Slot::base(base));
            assert_eq!(saved.pending.as_ref().unwrap().target, installed.0);
            assert!(matches!(saved.notice, Some(Notice::Staged)));
            assert!(!runtime.online_enabled(data).unwrap());
        });
    }
}
