//! Bound previews for sharing and reconciling mods. The UI can request a
//! comparison, never a set of filesystem actions. All paths stay Rust-side.
mod apply;
mod io;
mod scan;

use super::{journal, recover, scan::check, Op, Session, Work, VANILLA};
use crate::{profiles::Profile, Result};
use bh_sync::{self as spec, Game, Local, Manifest, Plan};
use scan::Record;
use serde_json::{json, Value};
use std::time::{Duration, Instant};

const EXPIRED: &str = "Сравнение устарело. Заново открой список хоста или создай новый манифест.";
const CHANGED: &str = "Моды изменились после проверки. Повтори сравнение перед исправлением.";
const INVALID: &str = "Некорректный запрос синхронизации.";
const LARGE: u64 = 500 * 1024 * 1024;

pub(super) struct Preview {
    token: String,
    expires: Instant,
    profile: Profile,
    manifest: Manifest,
    records: Vec<Record>,
    // None is a host preview. Only a guest comparison authorizes a fix.
    plan: Option<Plan>,
}

fn game(work: &Work<'_>) -> Game {
    Game {
        minecraft: work.p.version.clone(),
        loader: work.p.loader.clone(),
        loader_version: work.p.loader_version.clone().unwrap_or_default(),
    }
}
fn locals(records: &[Record]) -> Vec<Local> {
    records.iter().map(|r| r.local.clone()).collect()
}

fn compare(work: &Work<'_>, manifest: &Manifest, records: &[Record]) -> Result<Plan> {
    let plan = spec::diff(manifest, &game(work), &locals(records))?;
    for item in &plan.items {
        if matches!(item.status.as_str(), "ok" | "enable") {
            let local = item.local.and_then(|i| records.get(i)).ok_or(INVALID)?;
            let target = item
                .target
                .and_then(|i| manifest.files.get(i))
                .ok_or(INVALID)?;
            if !local.suitable {
                return Err(format!(
                    "Для «{}» нужен другой загрузчик. Проверь описание мода и сборку хоста.",
                    target.mod_id
                ));
            }
            if !target.hashes.sha1.is_empty() && local.sha1 != target.hashes.sha1 {
                return Err(format!(
                    "Контрольная сумма SHA-1 мода «{}» в манифесте не совпадает с файлом.",
                    target.mod_id
                ));
            }
        }
    }
    Ok(plan)
}

impl Preview {
    fn new(work: &Work<'_>, manifest: Manifest, records: Vec<Record>, plan: Option<Plan>) -> Self {
        Self {
            token: uuid::Uuid::new_v4().simple().to_string(),
            expires: Instant::now() + Duration::from_secs(900),
            profile: work.p.clone(),
            manifest,
            records,
            plan,
        }
    }

    fn valid(&self, work: &Work<'_>, token: &str) -> bool {
        self.token == token && self.profile == *work.p && self.expires > Instant::now()
    }

    fn response(&self, work: &Work<'_>) -> Value {
        json!({"token":self.token,"manifest":self.manifest,"locals":locals(&self.records),
            "plan":self.plan,"destinations":apply::destinations(self),"incompatible":false,"undo":journal::last_sync(&work.root)})
    }

    fn refreshed(&self, work: &Work<'_>) -> Result<()> {
        let fresh = scan::guest(work, &self.manifest, true)?;
        if self.records != fresh
            || self.plan.as_ref() != Some(&compare(work, &self.manifest, &fresh)?)
        {
            return Err(CHANGED.into());
        }
        check(&work.stop)
    }
}

fn save_host(work: &Work<'_>, original: &Preview, edited: Manifest) -> Result<Value> {
    let base = &original.manifest;
    // The host may edit policy, roles, sides and add explicit release links,
    // never silently redirect a catalog source or change a listed artifact.
    if original.plan.is_some() || edited.game != base.game || edited.files.len() != base.files.len()
    {
        return Err(EXPIRED.into());
    }
    spec::validate(&edited)?;
    for (f, old) in edited.files.iter().zip(&base.files) {
        if f.path != old.path
            || f.mod_id != old.mod_id
            || f.version != old.version
            || f.size != old.size
            || f.hashes != old.hashes
            || !f
                .sources
                .iter()
                .all(|s| s.kind == "github" || old.sources.contains(s))
        {
            return Err(INVALID.into());
        }
    }
    let bytes = serde_json::to_vec_pretty(&edited).map_err(|_| INVALID)?;
    if bytes.len() > spec::MAX_BYTES {
        return Err("Манифест больше 4 МиБ. Сократи список файлов или ссылок.".into());
    }
    let current = scan::scan(work, false, true)?;
    if current.len() != original.records.len()
        || !original.records.iter().zip(&current).all(|(a, b)| {
            a.path == b.path && a.local.sha512 == b.local.sha512 && a.local.state == b.local.state
        })
    {
        return Err("Состав сборки изменился. Создай манифест заново.".into());
    }
    check(&work.stop)?;
    // Reject host policies that make a required file impossible to install,
    // such as a ban on one of its bundled modules.
    compare(work, &edited, &current)?;
    Ok(json!(io::save(&bytes, work.data)?))
}

fn load(work: &Work<'_>, kind: &str, value: String, slot: &mut Option<Preview>) -> Result<Value> {
    let bytes = match kind {
        "file" if value.is_empty() => match io::open()? {
            Some(bytes) => bytes,
            None => return Ok(Value::Null),
        },
        "url" => io::remote(work, &value)?,
        "text" => value.into_bytes(),
        _ => return Err(INVALID.into()),
    };
    check(&work.stop)?;
    let manifest = spec::parse(&bytes)?;
    if !spec::compatible(&manifest, &game(work)) {
        return Ok(
            json!({"manifest":manifest,"token":null,"incompatible":true,"plan":null,
            "locals":[],"undo":journal::last_sync(&work.root)}),
        );
    }
    (work.stage)("Сверяем моды со списком хоста", 0, 0);
    let records = scan::guest(work, &manifest, false)?;
    let plan = compare(work, &manifest, &records)?;
    check(&work.stop)?;
    let view = Preview::new(work, manifest, records, Some(plan));
    let response = view.response(work);
    *slot = Some(view);
    Ok(response)
}

pub(super) fn run(work: &Work<'_>, op: Op, slot: &mut Option<Preview>) -> Result<Value> {
    if work.p.loader == "vanilla" {
        return Err(VANILLA.into());
    }
    recover(&work.root)?;
    if slot
        .as_ref()
        .is_some_and(|s| s.expires <= Instant::now() || s.profile != *work.p)
    {
        slot.take();
    }
    match op {
        Op::SyncStatus {} => Ok(json!({"undo":journal::last_sync(&work.root)})),
        Op::SyncBuild { online } => {
            slot.take();
            (work.stage)("Готовим список модов хоста", 0, 0);
            let records = scan::scan(work, false, false)?;
            let manifest = scan::build(work, &records, online)?;
            spec::validate(&manifest)?;
            check(&work.stop)?;
            let host = Preview::new(work, manifest, records, None);
            let response = json!({"token":host.token,"manifest":host.manifest});
            *slot = Some(host);
            Ok(response)
        }
        Op::SyncSave { token, manifest } => {
            let host = slot
                .as_ref()
                .filter(|s| s.valid(work, &token))
                .ok_or(EXPIRED)?;
            save_host(work, host, *manifest)
        }
        Op::SyncLoad { kind, value } => {
            slot.take();
            load(work, &kind, value, slot)
        }
        Op::SyncFix { token, large } => {
            let guest = slot
                .as_ref()
                .filter(|s| s.valid(work, &token))
                .ok_or(EXPIRED)?;
            let plan = guest.plan.as_ref().ok_or(EXPIRED)?;
            if plan.allowed || !plan.can_fix {
                return Err("Проверь список модов. Для автоматического исправления нужны источники всех недостающих файлов.".into());
            }
            if plan.download_bytes > LARGE && !large {
                return Err("Подтверди загрузку больше 500 МиБ.".into());
            }
            let guest = slot.take().ok_or(EXPIRED)?;
            let (records, final_plan) = apply::execute(work, &guest)?;
            let after = Preview::new(work, guest.manifest, records, Some(final_plan));
            let response = after.response(work);
            *slot = Some(after);
            Ok(response)
        }
        Op::SyncUndo { token } => {
            check(&work.stop)?;
            slot.take();
            (work.stage)("Отменяем исправление модов", 0, 0);
            journal::undo_sync(&work.root, &token)?;
            Ok(json!({"undo":journal::last_sync(&work.root)}))
        }
        _ => Err(INVALID.into()),
    }
}

pub(crate) fn join_manifest(
    work: &Work<'_>,
    session: &mut Session,
    token: &str,
) -> Result<Manifest> {
    join_report(work, session, token).map(|(manifest, _)| manifest)
}

/// Both interactive and tray-only Steam admission use this same final fresh
/// inventory. Only a verified, allowed plan may be turned into a ready ticket.
pub(crate) fn join_report(
    work: &Work<'_>,
    session: &mut Session,
    token: &str,
) -> Result<(Manifest, Vec<Value>)> {
    let ready = session
        .sync
        .as_ref()
        .filter(|s| s.valid(work, token) && s.plan.as_ref().is_some_and(|p| p.allowed))
        .ok_or(EXPIRED)?;
    let differences = guest_report(work, &ready.manifest)?;
    Ok((session.sync.take().ok_or(EXPIRED)?.manifest, differences))
}

pub(crate) fn verify_join(work: &Work<'_>, manifest: &Manifest) -> Result<()> {
    guest_report(work, manifest).map(drop)
}

pub(crate) fn guest_report(work: &Work<'_>, manifest: &Manifest) -> Result<Vec<Value>> {
    let records = scan::scan(work, false, true)?;
    let plan = compare(work, manifest, &records)?;
    if !plan.allowed {
        return Err(CHANGED.into());
    }
    check(&work.stop)?;
    // A local-only summary, never sent to Steam. Keep neither full paths,
    // source URLs nor hashes alive once the join has been approved.
    let mut differences = vec![];
    for item in &plan.items {
        if !matches!(item.status.as_str(), "optional" | "client-only") {
            continue;
        }
        let host = item.target.and_then(|i| manifest.files.get(i));
        let local = item.local.and_then(|i| records.get(i)).map(|r| &r.local);
        if matches!((host, local), (Some(expected), Some(file))
            if file.sha512.eq_ignore_ascii_case(&expected.hashes.sha512))
        {
            continue;
        }
        let id = host
            .map(|f| f.mod_id.as_str())
            .or_else(|| local.and_then(|f| f.ids.first().map(String::as_str)))
            .ok_or(INVALID)?;
        differences.push(
            json!({"id":id, "host":host.map(|f| &f.version), "guest":local.map(|f| &f.version)}),
        );
    }
    Ok(differences)
}

/// Snapshot an active host without touching its mod files or trusting the cache.
pub(crate) fn coop_host(work: &Work<'_>, online: bool, _strict: bool) -> Result<String> {
    if work.p.loader == "vanilla" {
        return Ok(String::new());
    }
    let records = scan::scan(work, false, true)?;
    let mut list = scan::build(work, &records, online)?;
    // An unidentified extra can contain server code. Only declared client
    // extras are allowed in a live room. Offline file sharing keeps its policy.
    list.policy.extra_mods = "strict".into();
    if !online && !list.files.is_empty() {
        scan::local_sources(work, &mut list)?;
    }
    spec::validate(&list)?;
    compare(work, &list, &records)?;
    check(&work.stop)?;
    let text = serde_json::to_string(&list).map_err(|_| INVALID)?;
    if text.len() > spec::MAX_BYTES {
        return Err("BAD_MANIFEST".into());
    }
    Ok(text)
}

pub(crate) fn coop_guest(work: &Work<'_>, session: &mut Session, value: String) -> Result<Value> {
    session.sync.take();
    if work.p.loader == "vanilla" {
        return Err(VANILLA.into());
    }
    load(work, "text", value, &mut session.sync)
}
