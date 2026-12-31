//! Explicit join intent from a successful guest comparison. Never infer a
//! server from a manifest, pasted link, environment or previous launch.
use super::*;
use crate::mods::Work;
use bh_sync::Manifest;
use sha2::{Digest, Sha512};
use std::io::Write;
use std::net::{Ipv4Addr, Ipv6Addr};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

mod bridge;
mod legacy;
#[cfg(test)]
mod tests;

const EXPIRED: &str = "Вход на сервер устарел. Сравни моды и выбери сервер ещё раз.";
const INVALID: &str =
    "Укажи публичный адрес сервера без протокола и пути, например play.example.com:25565.";
const TTL: Duration = Duration::from_secs(15 * 60);
const RECORD: &str = "pending_join.json";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct JoinRequest {
    #[serde(default)]
    coop: bool,
    #[serde(default)]
    address: String,
    token: String,
    #[serde(default)]
    legacy: bool,
}

impl JoinRequest {
    pub(super) fn invitation(token: &str) -> Self {
        Self {
            coop: true,
            address: String::new(),
            token: token.to_owned(),
            legacy: false,
        }
    }
}

// Addresses only ever become a single game argument or one NBT string.
// No DNS lookup, connection, link expansion or redirect in the launcher.
fn target(value: &str) -> Result<String> {
    if !value.is_ascii() || value.is_empty() || value.len() > 255 {
        return Err(INVALID.into());
    }
    let (host, port) = if let Some(s) = value.strip_prefix('[') {
        let (ip, tail) = s.split_once(']').ok_or(INVALID)?;
        let ip: Ipv6Addr = ip.parse().map_err(|_| INVALID)?;
        if ip.segments()[0] & 0xe000 != 0x2000
            || matches!(ip.segments(), [0x2001, 0x0db8, ..] | [0x2002, ..])
        {
            return Err(INVALID.into());
        }
        let port = if tail.is_empty() {
            None
        } else {
            Some(tail.strip_prefix(':').ok_or(INVALID)?)
        };
        (format!("[{ip}]"), port)
    } else {
        let (host, port) = value
            .split_once(':')
            .map_or((value, None), |(h, p)| (h, Some(p)));
        let name = host.to_ascii_lowercase();
        if let Ok(ip) = name.parse::<Ipv4Addr>() {
            if ip.is_private()
                || ip.is_loopback()
                || ip.is_link_local()
                || ip.is_documentation()
                || matches!(
                    ip.octets(),
                    [0 | 224..=255, ..] | [100, 64..=127, ..] | [192, 0, 0, _] | [198, 18 | 19, ..]
                )
            {
                return Err(INVALID.into());
            }
        } else {
            let suffix = name.rsplit_once('.').ok_or(INVALID)?.1;
            if name.len() > 253
                || suffix.len() < 2
                || !suffix.bytes().any(|b| b.is_ascii_alphabetic())
                || matches!(
                    suffix,
                    "localhost"
                        | "local"
                        | "lan"
                        | "home"
                        | "internal"
                        | "arpa"
                        | "onion"
                        | "invalid"
                        | "test"
                )
                || name.split('.').any(|label| {
                    label.is_empty()
                        || label.len() > 63
                        || label.starts_with('-')
                        || label.ends_with('-')
                        || !label
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b == b'-')
                })
                || !matches!(url::Host::parse(&name),Ok(url::Host::Domain(d)) if d==name)
            {
                return Err(INVALID.into());
            }
        }
        (name, port)
    };
    if let Some(port) = port {
        if port.len() > 5 || !port.bytes().all(|b| b.is_ascii_digit()) {
            return Err(INVALID.into());
        }
        let port = port
            .parse::<u16>()
            .ok()
            .filter(|n| *n != 0)
            .ok_or(INVALID)?;
        Ok(format!("{host}:{port}"))
    } else {
        Ok(host)
    }
}

// Read the flag from the integrity-checked Mojang descriptor, including
// snapshots. Do not infer the existence of a game argument from a date.
pub(super) fn supports_quick_play(base: &serde_json::Value) -> bool {
    base["arguments"]["game"].as_array().is_some_and(|args| {
        args.iter().any(|arg| {
            arg["value"].as_array().is_some_and(|pair| {
                pair.len() == 2
                    && pair[0] == "--quickPlayMultiplayer"
                    && pair[1] == "${quickPlayMultiplayer}"
            }) && arg["rules"].as_array().is_some_and(|rules| {
                rules.iter().any(|r| {
                    r["action"] == "allow" && r["features"]["is_quick_play_multiplayer"] == true
                })
            })
        })
    })
}
fn legacy_game(version: &str) -> bool {
    version
        .strip_prefix("1.")
        .and_then(|v| v.split(['.', '-']).next())
        .and_then(|v| v.parse::<u16>().ok())
        .is_some_and(|n| n < 20)
}

#[derive(Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Receipt {
    id: String,
    instance: String,
    target: String,
    legacy: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    lobby: Option<String>,
    manifest_sha512: String,
    expires_at: u64,
}

pub(super) struct Pending {
    manifest: Option<Manifest>,
    tunnel: Option<bridge::Tunnel>,
    receipt: Receipt,
    path: PathBuf,
    issued: Instant,
    consumed: bool,
}

fn time() -> Result<u64> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .map_err(|_| EXPIRED.into())
}
fn fingerprint(m: &Manifest) -> Result<String> {
    Ok(hex::encode(Sha512::digest(
        serde_json::to_vec(m).map_err(|_| EXPIRED)?,
    )))
}

fn manifest_hash(manifest: Option<&Manifest>) -> Result<String> {
    match manifest {
        Some(m) => fingerprint(m),
        None => Ok(hex::encode(Sha512::digest([]))),
    }
}

fn read_record(path: &Path) -> Option<Receipt> {
    ensure_real(path).ok()?;
    let st = fs::symlink_metadata(path).ok()?;
    if !st.is_file() || st.len() > 2048 || !profiles::one_link(path, &st) {
        return None;
    }
    let mut bytes = Vec::new();
    File::open(path)
        .ok()?
        .take(2049)
        .read_to_end(&mut bytes)
        .ok()?;
    if bytes.len() > 2048 {
        return None;
    }
    serde_json::from_slice(&bytes).ok()
}

// Stale intent is never authority for a new launch. After a crash, discard
// only recognized launcher receipts; do not overwrite unrelated user data.
pub(super) fn discard_interrupted(data: &Path) {
    let path = data.join(RECORD);
    if read_record(&path).is_some_and(|r| {
        r.id.len() == 32
            && r.instance.len() == 32
            && r.manifest_sha512.len() == 128
            && r.id
                .bytes()
                .chain(r.instance.bytes())
                .chain(r.manifest_sha512.bytes())
                .all(|b| b.is_ascii_hexdigit())
    }) {
        let _ = fs::remove_file(path);
    }
}

// Match both endpoints on the official final 1.8 client when Steam is
// active, including a host who has yet to open their world. Never change
// the stored profile, mod loaders or launches targeting a public server.
pub(super) fn lan_client(
    profile: &Profile,
    connected: bool,
    intent: Option<&Pending>,
) -> Option<Profile> {
    let steam = intent.map_or(connected, |p| {
        p.tunnel.is_some() && p.receipt.instance == profile.id
    });
    (steam && profile.loader == "vanilla" && profile.version == "1.8").then(|| Profile {
        version: "1.8.9".into(),
        ..profile.clone()
    })
}

impl Pending {
    fn new(
        data: &Path,
        p: &Profile,
        address: String,
        legacy: bool,
        manifest: Manifest,
    ) -> Result<Self> {
        Self::create(data, p, address, legacy, Some(manifest), None)
    }

    fn from_session(data: &Path, p: &Profile, token: String, remote: coop::Target) -> Result<Self> {
        let tunnel = bridge::Tunnel::bind(token, p, &remote)?;
        Self::create(
            data,
            p,
            tunnel.address(),
            false,
            remote.manifest,
            Some(tunnel),
        )
    }

    fn create(
        data: &Path,
        p: &Profile,
        address: String,
        legacy: bool,
        manifest: Option<Manifest>,
        tunnel: Option<bridge::Tunnel>,
    ) -> Result<Self> {
        let receipt = Receipt {
            id: uuid::Uuid::new_v4().simple().to_string(),
            instance: p.id.clone(),
            target: address,
            legacy,
            lobby: tunnel.as_ref().map(|t| t.lobby.clone()),
            manifest_sha512: manifest_hash(manifest.as_ref())?,
            expires_at: time()?.saturating_add(TTL.as_secs()),
        };
        let path = data.join(RECORD);
        ensure_real(&path)?;
        let mut tmp = tempfile::NamedTempFile::new_in(data).map_err(disk)?;
        tmp.write_all(&serde_json::to_vec(&receipt).map_err(|_| EXPIRED)?)
            .map_err(disk)?;
        tmp.as_file().sync_all().map_err(disk)?;
        tmp.persist_noclobber(&path).map_err(|e| disk(e.error))?;
        Ok(Self {
            manifest,
            tunnel,
            receipt,
            path,
            issued: Instant::now(),
            consumed: false,
        })
    }

    fn validate(&self, p: &Profile) -> Result<()> {
        if self.receipt.instance != p.id
            || self.issued.elapsed() >= TTL
            || time()? >= self.receipt.expires_at
            || self.receipt.manifest_sha512 != manifest_hash(self.manifest.as_ref())?
            || self.receipt.lobby.as_ref() != self.tunnel.as_ref().map(|t| &t.lobby)
            || self
                .tunnel
                .as_ref()
                .is_some_and(|t| self.receipt.target != t.address())
            || read_record(&self.path).as_ref() != Some(&self.receipt)
        {
            return Err(EXPIRED.into());
        }
        Ok(())
    }

    pub(super) fn consume(mut self, p: &Profile, prepared: &mut integrity::Prepared) -> Result<()> {
        self.validate(p)?;
        let address = &self.receipt.target;
        if prepared.plan.args.iter().any(|arg| {
            let flag = arg.split_once('=').map_or(arg.as_str(), |v| v.0);
            matches!(
                flag.to_ascii_lowercase().as_str(),
                "--server"
                    | "--port"
                    | "--quickplaymultiplayer"
                    | "--quickplaysingleplayer"
                    | "--quickplayrealms"
            )
        }) {
            return Err("В профиле игры уже задан адрес входа. Проверь файлы сборки.".into());
        }
        fs::remove_file(&self.path).map_err(disk)?;
        self.consumed = true;
        if let Some(tunnel) = &self.tunnel {
            tunnel.require_verified()?;
        } else if self.receipt.legacy && legacy_game(&p.version) {
            legacy::add(&prepared.dir, address)?;
        } else if prepared.quick_play && !self.receipt.legacy {
            prepared.plan.args.push("--quickPlayMultiplayer".into());
            prepared.plan.args.push(address.clone());
        } else {
            return Err("Этот выпуск не поддерживает быстрый вход. Открой игру и добавь сервер в списке сетевой игры.".into());
        }
        Ok(())
    }
}
impl Drop for Pending {
    fn drop(&mut self) {
        if !self.consumed && read_record(&self.path).as_ref() == Some(&self.receipt) {
            let _ = fs::remove_file(&self.path);
        }
    }
}

impl Manager {
    fn with_join_work<R>(
        &self,
        ctx: &Ctx,
        p: &Profile,
        f: impl FnOnce(&Work<'_>) -> Result<R>,
    ) -> Result<R> {
        ctx.check()?;
        let root = self.data.join("instances").join(&p.id);
        let mut active = profiles::get(&self.data, &p.id)?;
        if active != *p || profiles::state(&self.data)?.active != p.id {
            return Err(EXPIRED.into());
        }
        active.loader_version = previous(&root.join("bh-install.json"), p)
            .filter(|r| r.complete)
            .ok_or(EXPIRED)?
            .pin;
        f(&Work {
            history: self.transfers.clone(),
            data: &self.data,
            root,
            p: &active,
            mode: auth::network(&self.data)?,
            stop: self.stop.clone(),
            stage: &|s, d, t| ctx.progress(s, d, t),
        })
    }

    pub(super) fn begin_join(
        &self,
        ctx: &Ctx,
        p: &Profile,
        request: JoinRequest,
    ) -> Result<Pending> {
        if request.coop {
            if !request.address.is_empty() || request.token.is_empty() || request.token.len() > 256
            {
                return Err(EXPIRED.into());
            }
            let remote = self.coop_target(p, &request.token)?;
            self.with_join_work(ctx, p, |work| {
                verify_manifest(work, remote.manifest.as_ref())
            })?;
            return Pending::from_session(&self.data, p, request.token, remote);
        }
        let address = target(&request.address)?;
        if request.legacy != legacy_game(&p.version) {
            return Err(EXPIRED.into());
        }
        let manifest = self.with_join_work(ctx, p, |work| {
            let mut slot = self.mod_pending.lock().unwrap_or_else(|e| e.into_inner());
            crate::mods::join_manifest(work, slot.as_mut().ok_or(EXPIRED)?, &request.token)
        })?;
        Pending::new(&self.data, p, address, request.legacy, manifest)
    }
    pub(super) fn check_join(&self, ctx: &Ctx, p: &Profile, pending: &mut Pending) -> Result<()> {
        pending.validate(p)?;
        ctx.progress("Сверяем моды перед входом на сервер", 0, 0);
        self.with_join_work(ctx, p, |work| {
            verify_manifest(work, pending.manifest.as_ref())
        })?;
        if let Some(tunnel) = &mut pending.tunnel {
            let fresh = self.coop_target(p, &tunnel.token)?;
            tunnel.recheck(&fresh, pending.manifest.as_ref())?;
        }
        ctx.check()
    }
}

fn verify_manifest(work: &Work<'_>, manifest: Option<&Manifest>) -> Result<()> {
    match (work.p.loader.as_str(), manifest) {
        ("vanilla", None) => Ok(()),
        ("vanilla", Some(_)) | (_, None) => Err(EXPIRED.into()),
        (_, Some(m)) => crate::mods::verify_join(work, m),
    }
}
