//! Public stable releases. The feed can nominate a version but never a URL,
//! a signing key, an install path or a command. Authenticate before unzipping.
use super::*;
use crate::NetworkMode;
use reqwest::{redirect::Policy, Client, StatusCode};
use std::time::Duration;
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

async fn get(client: &Client, url: &str, limit: u64) -> Result<Vec<u8>> {
    let mut res = client.get(url).send().await.map_err(|_| NETWORK)?;
    if res.status() != StatusCode::OK || !allowed(res.url()) ||
       res.content_length().is_some_and(|n| n > limit) { return Err(NETWORK.into()); }
    let mut data = Vec::with_capacity(res.content_length().unwrap_or(0) as usize);
    while let Some(chunk) = res.chunk().await.map_err(|_| NETWORK)? {
        if chunk.len() > limit as usize - data.len() { return Err(BAD.into()); }
        data.extend_from_slice(&chunk);
    }
    Ok(data)
}

async fn attempt(direct: bool, current: &str) -> Result<Option<Bundle>> {
    let builder = Client::builder()
        .user_agent(concat!("BlockHarbor/",env!("CARGO_PKG_VERSION")))
        .https_only(true).min_tls_version(reqwest::tls::Version::TLS_1_2)
        .connect_timeout(Duration::from_secs(10)).read_timeout(Duration::from_secs(30))
        .timeout(Duration::from_secs(300)).referer(false)
        .redirect(Policy::custom(|a| {
            if a.previous().len() < 5 && allowed(a.url()) { a.follow() } else { a.stop() }
        }));
    let client = if direct { builder.no_proxy() } else { builder }.build().map_err(|_| NETWORK)?;
    let Some((version, asset)) = offer(&get(&client, INDEX, LIMIT).await?, current)? else {return Ok(None)};
    let url = format!("https://github.com{PREFIX}download/v{version}/{}",asset.name);
    let bytes = get(&client, &url, asset.size).await?;
    validate(&version, &asset, &bytes).map(Some)
}

// Called only on the dedicated background thread, without any launcher locks.
pub(crate) struct Download(Bundle);
pub(crate) fn fetch(mode: NetworkMode) -> Result<Option<Download>> {
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().map_err(disk)?;
    let result = rt.block_on(attempt(mode == NetworkMode::Direct, running_version()));
    match result {
        Err(e) if e == NETWORK && mode == NetworkMode::Auto =>
            rt.block_on(attempt(true, running_version())).map(|b| b.map(Download)),
        other => other.map(|b| b.map(Download)),
    }
}

// Keep only the identity, not the package bytes, while waiting for idle.
pub(crate) struct Installed(Slot);
impl Download {
    pub(crate) fn install(self, data: &Path) -> Result<Installed> {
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
    // Called after install, while the launcher is idle. Never overwrite the
    // ledger snapshot with one read before network I/O or a settings change.
    pub(crate) fn commit_online(&self, data: &Path, download: &Installed) -> Result<()> {
        if let Some(mut s) = self.eligible(data)? {
            if !newer(&download.0.version, &s.active.version) {
                return Err(NO_NEW.into());
            }
            s.record_update(download.0.clone());
            s.notice = Some(Notice::Staged);
            s.save(&data.join("updates"))?;
        }
        Ok(())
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
    }
    #[test]
    #[ignore = "requires the exact release manifest and signed package"]
    fn production_feed_stages_once_and_respects_late_opt_out() {
        let path = |name| PathBuf::from(std::env::var_os(name).unwrap());
        let index = std::fs::read(path("BH_MANIFEST_FIXTURE")).unwrap();
        let mut bytes = std::fs::read(path("BH_SETUP_FIXTURE")).unwrap();
        assert!(offer(&index, CURRENT).unwrap().is_none());
        let base = "4.0.4";
        let (version, mut asset) = offer(&index, base).unwrap().unwrap();
        assert_eq!(version, CURRENT);
        assert!(validate("4.1.0", &asset, &bytes).is_err());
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
            runtime.commit_online(data, &installed).unwrap();
            assert!(Ledger::read(&root).unwrap().pending.is_none());
            s.automatic = true;
            s.save(&root).unwrap();
            runtime.commit_online(data, &installed).unwrap();
            let saved = Ledger::read(&root).unwrap();
            assert_eq!(saved.active, Slot::base(base));
            assert_eq!(saved.pending.as_ref().unwrap().target, installed.0);
            assert!(matches!(saved.notice, Some(Notice::Staged)));
            assert!(!runtime.online_enabled(data).unwrap());
        });
    }
}
