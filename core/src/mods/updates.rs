//! Update checks send only hashes and compatibility filters to Modrinth.
//! A selection refers to a native snapshot, never to a URI or release provided
//! by the WebView. A new search cannot retarget an older preview.
use super::{
    api::{self, Version},
    check, resolve, scan, Cache, Entry, Profile, Snapshot, Work,
};
use crate::Result;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::time::{Duration, Instant};

const STALE: &str = "Список обновлений устарел. Проверь обновления ещё раз.";
const INVALID: &str = "Выбери от 1 до 128 разных модов из списка обновлений.";
const BYTES: u64 = 2 * 1024 * 1024 * 1024;

/// The selected upper bound is part of the native snapshot. A plan cannot
/// widen it later and a previous opt-in never applies to a new check.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Channel {
    Release,
    Beta,
    Alpha,
}
impl Channel {
    pub(super) fn from_flags(beta: bool, alpha: bool) -> Self {
        if alpha {
            Self::Alpha
        } else if beta {
            Self::Beta
        } else {
            Self::Release
        }
    }

    pub(super) fn kinds(self) -> &'static [&'static str] {
        match self {
            Self::Release => &["release"],
            Self::Beta => &["release", "beta"],
            Self::Alpha => &["release", "beta", "alpha"],
        }
    }

    pub(super) fn accepts(self, kind: &str) -> bool {
        self.kinds().contains(&kind)
    }
}

struct Candidate {
    sha: String,
    original: String,
    release: Version,
}

pub(super) struct Offer {
    profile: Profile,
    snapshot: Snapshot,
    expires: Instant,
    pub token: String,
    pub channel: Channel,
    choices: BTreeMap<String, Candidate>,
}

impl Offer {
    pub fn active(&self, p: &Profile) -> bool {
        self.expires > Instant::now() && self.profile.same_target(p)
    }

    pub fn select(
        &self,
        p: &Profile,
        token: &str,
        snapshot: &Snapshot,
        entries: &[Entry],
        files: Vec<String>,
    ) -> Result<Vec<Version>> {
        if !self.active(p) || self.token != token {
            return Err(STALE.into());
        }
        if snapshot != &self.snapshot {
            return Err(scan::CHANGED.into());
        }
        if files.is_empty() || files.len() > 128 {
            return Err(INVALID.into());
        }
        let mut size = 0u64;
        let mut roots = Vec::with_capacity(files.len());
        let mut seen = BTreeSet::new();
        for file in files {
            let choice = self.choices.get(&file).ok_or(INVALID)?;
            if !seen.insert(&choice.release.project_id) {
                return Err(INVALID.into());
            }
            if !entries.iter().any(|e| {
                e.enabled()
                    && e.file == file
                    && e.sha == choice.sha
                    && e.origin.as_ref().is_some_and(|v| {
                        v.id == choice.original && v.project_id == choice.release.project_id
                    })
            }) {
                return Err(scan::CHANGED.into());
            }
            size = size.saturating_add(resolve::primary(&choice.release).ok_or(STALE)?.size);
            if size > BYTES {
                return Err("Размер загрузки больше 2 ГиБ. Выбери меньше модов.".into());
            }
            roots.push(choice.release.clone())
        }
        Ok(roots)
    }
}

type Skip = (&'static str, &'static str);
const INVALID_JAR: Skip = (
    "invalid",
    "Не удалось прочитать описание JAR. Проверь файл в «Диагностике».",
);
const UNKNOWN: Skip = ("unknown", "Modrinth не распознал файл по SHA-512.");
const DUPLICATE: Skip = (
    "duplicate",
    "Включено несколько копий мода. Оставь одну версию.",
);
const INCOMPATIBLE: Skip = (
    "incompatible",
    "Версия игры, загрузчик или файл мода не совпадают с данными Modrinth.",
);
const MISSING: Skip = (
    "noRelease",
    "Для выбранных условий нет подходящего выпуска.",
);
const UNCERTAIN: Skip = (
    "uncertain",
    "Не удалось подтвердить, что найденная версия новее. Проверь её вручную.",
);
const AMBIGUOUS: Skip = (
    "ambiguous",
    "Установлен дополнительный файл проекта. Проверь нужный вариант вручную.",
);

fn readable(e: &Entry) -> bool {
    e.enabled() && e.error.is_none() && !e.sha.is_empty() && e.primary().next().is_some()
}

fn eligible<'a>(e: &'a Entry, p: &Profile) -> std::result::Result<&'a Version, Skip> {
    if !readable(e) {
        return Err(INVALID_JAR);
    }
    let old = e.origin.as_ref().ok_or(UNKNOWN)?;
    if !resolve::eligible(old, &p.version, &p.loader) || old.version_number.trim().is_empty() {
        return Err(INCOMPATIBLE);
    }
    let file = resolve::primary(old).ok_or(AMBIGUOUS)?;
    if !file.sha512.eq_ignore_ascii_case(&e.sha) || file.size != e.size {
        return Err(AMBIGUOUS);
    }
    Ok(old)
}

fn semver(s: &str) -> Option<semver::Version> {
    let s = s.trim().trim_start_matches(['v', 'V']);
    if let Ok(v) = semver::Version::parse(s) {
        return Some(v);
    }
    if s.bytes().all(|c| c.is_ascii_digit() || c == b'.') && s.len() <= 64 {
        return match s.matches('.').count() {
            0 => semver::Version::parse(&format!("{s}.0.0")).ok(),
            1 => semver::Version::parse(&format!("{s}.0")).ok(),
            _ => None,
        };
    }
    None
}

// Compare actual publication instants. Display strings such as "1.9" and
// "1.10" are not lexicographically sortable. Reject concrete downgrades.
fn newer(
    old: &Version,
    next: &Version,
    p: &Profile,
    channel: Channel,
) -> std::result::Result<bool, Skip> {
    let valid = if next.id.starts_with("BHghV") {
        api::authors::versions(&old.project_id, &p.version, &p.loader)
            .iter().any(|v| v.id == next.id && resolve::primary(next)
                .is_some_and(|f| api::authors::trusted(f, Some(v))))
    } else {
        api::compatible::jar_release(next, &old.project_id, &p.version, &p.loader)
    };
    if old.project_id != next.project_id || !valid || next.version_number.trim().is_empty() {
        return Err(INCOMPATIBLE);
    }
    if next.id == old.id {
        return Ok(false);
    }
    if !channel.accepts(&next.version_type) {
        return Err(MISSING);
    }
    let (a, b) = resolve::published(old)
        .zip(resolve::published(next))
        .ok_or(UNCERTAIN)?;
    if b < a {
        return Ok(false);
    }
    let file = resolve::primary(next).ok_or(AMBIGUOUS)?;

    if old
        .files
        .iter()
        .any(|f| f.sha512.eq_ignore_ascii_case(&file.sha512))
    {
        return Ok(false);
    }
    if b == a
        || next.version_number == old.version_number
        || semver(&old.version_number)
            .zip(semver(&next.version_number))
            .is_some_and(|(o, n)| n.cmp_precedence(&o).is_lt())
    {
        return Err(UNCERTAIN);
    }
    Ok(true)
}

fn skip(e: &Entry, (code, reason): Skip) -> Value {
    json!({"file":e.file,"name":e.name(),"code":code,"reason":reason})
}

fn duplicate_files(entries: &[Entry]) -> BTreeSet<&str> {
    let mut keys = BTreeMap::new();
    let mut duplicates = BTreeSet::new();
    for e in entries.iter().filter(|e| e.enabled()) {
        let ids = e.primary().map(|m| ("mod", m.id.as_str()));
        let projects = e.origin.iter().map(|v| ("project", v.project_id.as_str()));
        for key in ids.chain(projects) {
            if let Some(other) = keys.insert(key, e.file.as_str()) {
                if other != e.file {
                    duplicates.insert(other);
                    duplicates.insert(e.file.as_str());
                }
            }
        }
    }
    duplicates
}

fn build(
    p: &Profile,
    snapshot: Snapshot,
    entries: &[Entry],
    mut results: HashMap<String, Version>,
    channel: Channel,
) -> (Option<Offer>, Value) {
    let mut choices = BTreeMap::new();
    let mut items = Vec::new();
    let mut skipped = Vec::new();
    let mut current = 0usize;
    let mut disabled = 0usize;
    let duplicates = duplicate_files(entries);
    for e in entries {
        if !e.enabled() {
            disabled += 1;
            continue;
        }
        if duplicates.contains(e.file.as_str()) {
            skipped.push(skip(e, DUPLICATE));
            continue;
        }
        let old = match eligible(e, p) {
            Ok(v) => v,
            Err(reason) => {
                skipped.push(skip(e, reason));
                continue;
            }
        };
        let Some(next) = results.remove(&e.sha) else {
            skipped.push(skip(e, MISSING));
            continue;
        };
        match newer(old, &next, p, channel) {
            Ok(true) => {}
            Ok(false) => {
                current += 1;
                continue;
            }
            Err(reason) => {
                skipped.push(skip(e, reason));
                continue;
            }
        }
        let Some(file) = resolve::primary(&next) else {
            skipped.push(skip(e, AMBIGUOUS));
            continue;
        };
        items.push(json!({"name":e.name(),"file":e.file,"project":old.project_id,"from":old.version_number,
            "to":next.version_number,"kind":next.version_type,"date":next.date_published,"size":file.size}));
        choices.insert(
            e.file.clone(),
            Candidate {
                sha: e.sha.clone(),
                original: old.id.clone(),
                release: next,
            },
        );
    }
    let token = if choices.is_empty() {
        String::new()
    } else {
        uuid::Uuid::new_v4().simple().to_string()
    };
    let result = json!({"token":token,"items":items,"skipped":skipped,"current":current,"disabled":disabled,"checked":entries.len()-disabled});
    let offer = (!choices.is_empty()).then(|| Offer {
        profile: p.clone(),
        snapshot,
        expires: Instant::now() + Duration::from_secs(900),
        token,
        channel,
        choices,
    });
    (offer, result)
}

pub(super) fn query(
    work: &Work<'_>,
    cache: &Cache,
    snapshot: Snapshot,
    mut entries: Vec<Entry>,
    channel: Channel,
) -> Result<(Option<Offer>, Value)> {
    let unknown: Vec<_> = entries
        .iter()
        .filter(|e| readable(e) && e.origin.is_none())
        .map(|e| e.sha.clone())
        .collect();
    if !unknown.is_empty() {
        (work.stage)("Определяем моды по SHA-512", 0, unknown.len() as u64);
        let versions = work.api()?.hashes(&unknown)?;
        for (sha, v) in &versions {
            check(&work.stop)?;
            cache.remember(sha, v)?;
        }
        for e in entries.iter_mut().filter(|e| readable(e)) {
            if let Some(v) = versions.get(&e.sha) {
                e.origin = Some(v.clone())
            }
        }
    }
    check(&work.stop)?;
    let duplicates = duplicate_files(&entries);
    let current: HashMap<_, _> = entries
        .iter()
        .filter(|e| !duplicates.contains(e.file.as_str()))
        .filter_map(|e| eligible(e, work.p).ok().map(|v| (e.sha.clone(), v.clone())))
        .collect();
    let results = if current.is_empty() {
        HashMap::new()
    } else {
        (work.stage)(
            "Ищем совместимые обновления в Modrinth",
            0,
            current.len() as u64,
        );
        let found = work
            .api()?
            .updates(&current, &work.p.version, &work.p.loader, channel)?;
        (work.stage)(
            "Сверяем версии модов",
            current.len() as u64,
            current.len() as u64,
        );
        found
    };
    check(&work.stop)?;
    if scan::snapshot(&work.root)? != snapshot {
        return Err(scan::CHANGED.into());
    }
    Ok(build(work.p, snapshot, &entries, results, channel))
}

#[cfg(test)]
mod tests;
