//! Both the loader descriptor and authoritative catalog edges matter.
//! Optional and embedded dependencies never create a request on their own.
mod catalog;
mod dependency;
#[cfg(test)]
mod tests;

use super::{jar, scan::Entry, Work};
use crate::{
    diagnostics::{known, Finding as Diagnostic, Severity},
    profiles::Profile,
};
use std::collections::{BTreeMap, BTreeSet, HashMap};

pub(crate) struct Report {
    pub fingerprint: String,
    pub findings: Vec<Diagnostic>,
    pub active: usize,
    pub disabled: usize,
    pub ids: Vec<String>,
}

// If metadata indexing failed, a user can still explicitly skip analysis
// for an identifiable, unchanged set of active files. A race is not consent.
pub(crate) fn fallback(root: &std::path::Path, reason: String) -> crate::Result<Report> {
    use sha2::{Digest, Sha256};
    if reason == super::scan::CHANGED {
        return Err(reason);
    }
    let files = super::scan::snapshot(root)?;
    let mut digest = Sha256::new();
    let mut active = 0;
    for (name, stamp) in &files {
        if name.to_ascii_lowercase().ends_with(".jar") {
            active += 1;
            digest.update(name.as_bytes());
            digest.update([0]);
            digest.update(stamp.as_bytes());
            digest.update([0]);
        }
    }
    let mut warning=Diagnostic::new("unreadable_mods",Severity::Unknown,"Не удалось проверить моды",
        "Часть файлов или кэш модов недоступны. При продолжении игра запустится без проверки совместимости.",
        "Проверь доступ к папке сборки и повтори проверку.");
    warning.actions = vec!["mods".into(), "folder".into()];
    Ok(Report {
        fingerprint: hex::encode(digest.finalize()),
        findings: vec![warning],
        active,
        disabled: files.len() - active,
        ids: vec![],
    })
}

pub(crate) fn report(work: &Work<'_>) -> crate::Result<Report> {
    let (snapshot, entries) =
        super::scan::Cache::open(work.data)?.scan(&work.root, work.p, &work.stop)?;
    use sha2::{Digest, Sha256};
    let mut enabled: Vec<_> = entries.iter().filter(|e| e.enabled()).collect();
    enabled.sort_unstable_by_key(|e| &e.file);
    let active = enabled.len();
    let mut digest = Sha256::new();
    for e in enabled {
        digest.update(e.file.as_bytes());
        digest.update([0]);
        digest.update(e.sha.as_bytes());
        if e.sha.is_empty() {
            // Oversized JARs have no digest. Invalidate consent on replacement.
            digest.update(snapshot[&e.file].as_bytes());
        }
        digest.update([0]);
        digest.update(e.size.to_le_bytes());
        digest.update([0]);
    }
    let fingerprint = hex::encode(digest.finalize());
    let ids = entries
        .iter()
        .filter(|e| e.enabled())
        .flat_map(Entry::primary)
        .map(|m| m.id.clone())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let findings = details(&entries, work);
    super::check(&work.stop)?;
    if snapshot != super::scan::snapshot(&work.root)? {
        return Err(super::scan::CHANGED.into());
    }
    Ok(Report {
        fingerprint,
        findings,
        active,
        disabled: entries.len() - active,
        ids,
    })
}

/// Use the same priority order even where the old UI truncates the list.
pub(super) fn details(entries: &[Entry], work: &Work<'_>) -> Vec<Diagnostic> {
    let mut findings: Vec<_> = analyze(entries, work)
        .into_iter()
        .map(|f| f.detail)
        .collect();
    findings.sort_by_key(|f| f.severity);
    findings
}

// The report, launch check and install planner consume the very same findings.
// Only the planner needs private, typed hints to resolve missing dependencies.
#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd)]
pub(super) struct Finding {
    pub detail: Diagnostic,
    pub missing: Option<String>,
    pub project: Option<(String, String)>,
}

impl Finding {
    fn new(detail: Diagnostic) -> Self {
        Self {
            detail,
            missing: None,
            project: None,
        }
    }

    fn for_mod(
        e: &Entry,
        m: &jar::Meta,
        id: &str,
        severity: Severity,
        title: &str,
        message: impl AsRef<str>,
        advice: &str,
    ) -> Self {
        let mut detail = Diagnostic::new(
            id,
            severity,
            title,
            format!("{} · {}", m.name, message.as_ref()),
            advice,
        );
        detail.files.push(e.file.clone());
        detail.params.insert("modId".into(), m.id.clone());
        detail.actions.push("mods".into());
        Self::new(detail)
    }

    fn related(&mut self, e: &Entry) {
        if !self.detail.files.contains(&e.file) {
            self.detail.files.push(e.file.clone());
        }
    }

    pub(super) fn owner(&self) -> &str {
        self.detail.files.first().map_or("", String::as_str)
    }

    pub(super) fn hard(&self) -> bool {
        self.detail.severity == Severity::Error
    }
}

#[derive(Default)]
struct Issues {
    items: BTreeSet<Finding>,
    conflicts: BTreeSet<(String, String)>,
}

impl Issues {
    fn insert(&mut self, mut f: Finding) {
        if f.detail.files.len() == 2
            && matches!(f.detail.id.as_str(), "incompatible" | "known_conflict")
        {
            let pair = &f.detail.files;
            let key = if pair[0] < pair[1] {
                (pair[0].clone(), pair[1].clone())
            } else {
                (pair[1].clone(), pair[0].clone())
            };
            // Prefer a concrete declaration over a duplicate reverse edge or a generic rule.
            if !self.conflicts.insert(key) {
                return;
            }
        }
        // The planner can also reactivate a local dependency whose modId
        // does not appear in the small catalog mapping.
        if f.project.is_some() || f.missing.is_some() {
            f.detail.actions.push("repair".into());
        }
        self.items.insert(f);
    }
}

struct Provider<'a> {
    version: &'a str,
    owner: Option<&'a Entry>,
    descriptor: Option<&'a jar::Meta>,
}

#[derive(Default)]
struct Index<'a> {
    graphics: BTreeSet<(String, String)>,
    providers: HashMap<&'a str, Vec<Provider<'a>>>,
    projects: HashMap<&'a str, Vec<&'a Entry>>,
    versions: HashMap<&'a str, Vec<&'a Entry>>,
    pin: Option<&'a str>,
    java: Option<String>,
    installed: bool,
    has_local_mods: bool,
    provided_projects: BTreeSet<&'static str>,
}

pub(super) fn suitable(m: &jar::Meta, p: &Profile) -> bool {
    m.loader == p.loader
}

fn descriptor_error(e: &Entry, err: &str) -> Finding {
    let (id, severity, title, advice) =
        if matches!(err, jar::UNKNOWN | jar::LIMIT) || e.size > super::scan::MAX_BYTES {
            (
                "unknown_jar",
                Severity::Unknown,
                "Не удалось проверить JAR",
                "Проверь назначение файла и поддержку выбранного загрузчика.",
            )
        } else {
            (
                "damaged_jar",
                Severity::Error,
                "Ошибка чтения мода",
                "Скачай мод заново или отключи повреждённый файл.",
            )
        };
    let mut detail = Diagnostic::new(id, severity, title, format!("{} · {err}", e.file), advice);
    detail.files.push(e.file.clone());
    detail.actions = vec!["mods".into(), "folder".into()];
    Finding::new(detail)
}

fn duplicates(primary: BTreeMap<&str, BTreeSet<&str>>, issues: &mut Issues) {
    for (id, files) in primary.into_iter().filter(|(_, files)| files.len() > 1) {
        let names = files.iter().copied().take(4).collect::<Vec<_>>().join(", ");
        let mut detail = Diagnostic::new(
            "duplicate",
            Severity::Error,
            "Дубликат мода",
            format!(
                "Файлы с идентификатором {id} · {names}{}.",
                if files.len() > 4 {
                    " и другие"
                } else {
                    ""
                }
            ),
            "Оставь включённой только одну совместимую версию мода.",
        );
        detail.params.insert("modId".into(), id.to_owned());
        detail.files = files.into_iter().map(str::to_owned).collect();
        detail.actions.push("mods".into());
        issues.insert(Finding::new(detail));
    }
}

pub(super) fn analyze(entries: &[Entry], work: &Work<'_>) -> BTreeSet<Finding> {
    analyze_linked(entries, work, &[])
}
pub(super) fn analyze_linked(
    entries: &[Entry],
    work: &Work<'_>,
    linked: &[super::api::Version],
) -> BTreeSet<Finding> {
    let p = work.p;
    let active = || entries.iter().filter(|e| e.enabled());
    let runtime = crate::manager::installed_runtime(&work.root, p);
    let pin = runtime
        .as_ref()
        .and_then(|(pin, _)| pin.as_deref())
        .or(p.loader_version.as_deref());
    let loader = if active()
        .flat_map(|e| &e.meta)
        .any(|m| m.deps.iter().any(|d| d.id == "mixinextras"))
    {
        bundled(work.data, p, pin)
    } else {
        None
    };
    let mut index = Index {
        pin,
        java: runtime.as_ref().map(|(_, major)| major.to_string()),
        installed: runtime.is_some() || loader.is_some(),
        ..Index::default()
    };
    let mut issues = Issues::default();
    let mut primary = BTreeMap::<&str, BTreeSet<&str>>::new();
    let mut known_active = Vec::new();
    for e in active() {
        if let Some(err) = &e.error {
            issues.insert(descriptor_error(e, err));
            continue;
        }
        for m in e.primary() {
            primary.entry(&m.id).or_default().insert(&e.file);
            if !suitable(m, p) {
                let mut f = Finding::for_mod(
                    e,
                    m,
                    "wrong_loader",
                    Severity::Error,
                    "Другой загрузчик",
                    format!("Нужен загрузчик {}, выбран {}.", m.loader, p.loader),
                    "Подбери версию мода для загрузчика этой сборки.",
                );
                f.detail.params.insert("required".into(), m.loader.clone());
                f.detail.params.insert("actual".into(), p.loader.clone());
                issues.insert(f);
            } else if m.side == "server" {
                issues.insert(Finding::for_mod(
                    e,
                    m,
                    "server_only",
                    Severity::Error,
                    "Серверный мод",
                    "Мод предназначен только для сервера.",
                    "Отключи мод в клиентской сборке.",
                ));
            } else {
                known_active.push(known::Active {
                    file: &e.file,
                    id: &m.id,
                    version: &m.version,
                });
            }
        }
        if !e.primary().any(|m| suitable(m, p) && m.side != "server") {
            continue;
        }
        for m in e
            .meta
            .iter()
            .filter(|m| suitable(m, p) && m.side != "server")
        {
            if let Some(project) = provided_project(&m.id) {
                index.provided_projects.insert(project);
            }
            index.providers.entry(&m.id).or_default().push(Provider {
                version: &m.version,
                owner: Some(e),
                descriptor: Some(m),
            });
        }
        if let Some(v) = &e.origin {
            index.projects.entry(&v.project_id).or_default().push(e);
            index.versions.entry(&v.id).or_default().push(e);
        } else {
            index.has_local_mods = true;
        }
    }
    for m in loader
        .iter()
        .flatten()
        .filter(|m| m.embedded && m.id == "mixinextras")
    {
        index.providers.entry(&m.id).or_default().push(Provider {
            version: &m.version,
            owner: None,
            descriptor: None,
        });
    }
    duplicates(primary, &mut issues);
    let valid = || {
        active().filter(|e| {
            e.error.is_none() && e.primary().any(|m| suitable(m, p) && m.side != "server")
        })
    };
    // A Fabric root JAR has to load. A bundled alternative with the same
    // id cannot override an installed, incompatible root just to satisfy
    // another mod. Do not give aliases or nested copies that priority.
    if p.loader == "fabric" {
        for rows in index.providers.values_mut() {
            if rows
                .iter()
                .any(|r| r.descriptor.is_some_and(|m| !m.embedded))
            {
                rows.retain(|r| r.descriptor.is_some_and(|m| !m.embedded));
            }
        }
    }
    let roots = valid().flat_map(|e| {
        e.primary()
            .filter(|m| suitable(m, p) && m.side != "server")
            .map(move |m| (e, m))
    });
    dependency::check_all(&index, p, roots, &mut issues);
    let unresolved = valid()
        .filter_map(|e| e.origin.as_ref())
        .flat_map(|v| &v.dependencies)
        .any(|d| {
            matches!(d.dependency_type.as_str(), "required" | "incompatible")
                && d.project_id
                    .as_deref()
                    .is_none_or(|p| !index.projects.contains_key(p))
                && d.version_id
                    .as_deref()
                    .is_none_or(|v| !index.versions.contains_key(v))
        });
    if unresolved {
        index.graphics = crate::visual::Linked::active(&work.graphics()).unwrap_or_default();
        for v in linked {
            index.graphics.insert((v.project_id.clone(), v.id.clone()));
        }
    }
    for e in valid() {
        if let Some(v) = &e.origin {
            catalog::check(&index, p, e, v, &mut issues);
        }
    }
    for detail in known::check(work.data, p, &known_active) {
        issues.insert(Finding::new(detail));
    }
    issues.items
}

fn constraint(s: &str) -> String {
    let value = s.trim();
    if matches!(value, "" | "*" | "(,)") {
        return String::new();
    }
    if let Some(min) = value
        .strip_prefix('[')
        .and_then(|v| v.strip_suffix(",)"))
        .or_else(|| value.strip_prefix(">="))
        .filter(|n| !n.is_empty() && !n.contains([' ', ',']))
    {
        return format!(" версии {min} или новее");
    }
    if value.starts_with(['[', '(']) && value.contains(',') {
        return format!(" из диапазона версий {value}");
    }
    format!(" с требованием к версии «{value}»")
}

// Inspect the exact, locally installed loader. Some Fabric
// releases supply MixinExtras themselves. Never suggest an extra copy
// until the loader has been installed and its descriptor is available.
fn bundled(data: &std::path::Path, p: &Profile, pin: Option<&str>) -> Option<Vec<jar::Meta>> {
    let (path, id) = match p.loader.as_str() {
        "fabric" => ("net/fabricmc/fabric-loader", "fabricloader"),

        _ => return None,
    };
    let pin = pin.filter(|v| crate::safe_part(v))?;
    let file = data
        .join("game/libraries")
        .join(path)
        .join(pin)
        .join(format!("{}-loader-{pin}.jar", p.loader));
    let meta = jar::inspect(&file, &p.loader).ok()?;
    meta.iter()
        .any(|m| !m.embedded && m.id == id && m.version == pin)
        .then_some(meta)
}

// A single component can suggest where to obtain its parent distribution.
// It does not supply the whole distribution for an unrelated catalog edge.
pub(super) fn provided_project(id: &str) -> Option<&'static str> {
    match library(id)? {
        super::starter::FABRIC_API if !matches!(id, "fabric" | "fabric-api") => None,
        "K01OU20C" if id != "cardinal-components" => None,
        project => Some(project),
    }
}

// A descriptor mod id is NOT generally a Modrinth project id. Never guess a
// download from search relevance or a URL supplied inside an untrusted JAR.
pub(super) fn library(id: &str) -> Option<&'static str> {
    Some(match id {
        "fabric" | "fabric-api" => super::starter::FABRIC_API,
        "fabric-language-kotlin" => "Ha28R6CL",

        "architectury" => "lhGA9TYQ",
        "cloth-config" | "cloth_config" | "cloth-config2" => "9s6osm5g",
        "balm" => "MBAkmtvl",
        "mezz_config" => "7tEfOcA7",
        "sodium" => super::starter::SODIUM,
        "iris" => super::starter::IRIS,
        "lithium" => super::starter::LITHIUM,
        "embeddium" => super::starter::EMBEDDIUM,
        "oculus" => super::starter::OCULUS,
        "rubidium" => super::starter::RUBIDIUM,
        "entity_texture_features" => "BVzZfTc1",
        "modmenu" => super::starter::MOD_MENU,
        "ferritecore" => super::starter::FERRITECORE,
        "modernfix" => super::starter::MODERNFIX,
        "yet_another_config_lib_v3" | "yet_another_config_lib" => "1eAoo2KR",
        "moonlight" => "twkfQtEc",
        "geckolib" | "geckolib3" => "8BmcQJ2H",
        "forgeconfigapiport" => "ohNO6lps",
        "puzzleslib" => "QAGBst4M",
        "resourcefullib" => "G1hIVOrD",
        "resourcefulconfig" => "M1953qlQ",
        "bookshelf" => "VUkUwfUG",
        "kotlinforforge" => "ordsPcFz",
        "owo" => "ccKDOlHs",
        "trinkets" => "5aaWibi9",
        "patchouli" => "nU0bVIaL",
        "curios" => "vvuO3ImH",
        "accessories" => "jtmvUHXj",
        "collective" => "e0M1UDsY",
        "creativecore" => "OsZiaDHq",
        "midnightlib" => "codAaoxh",
        "terrablender" => "kkmrDlKT",
        "iceberg" => "5faXoLqX",
        "lithostitched" => "XaDC71GB",
        "placeholder-api" => "eXts2L7r",
        "badpackets" => "ftdbN0KK",
        "fabric-api-base" => super::starter::FABRIC_API,
        s if s.starts_with("fabric-")
            && s.rsplit_once("-v")
                .is_some_and(|(_, n)| !n.is_empty() && n.bytes().all(|b| b.is_ascii_digit())) =>
        {
            super::starter::FABRIC_API
        }
        "cardinal-components" => "K01OU20C",
        s if s.starts_with("cardinal-components-") => "K01OU20C",
        _ => return None,
    })
}
