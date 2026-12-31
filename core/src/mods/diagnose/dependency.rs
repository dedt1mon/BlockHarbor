//! Evaluate declared dependencies against the active loader and mod providers.
use super::{
    constraint,
    jar::{self, Dep, Meta},
    Entry, Finding, Index, Issues, Profile, Provider, Severity,
};

fn loader_id(p: &Profile, id: &str) -> bool {
    matches!(
        (p.loader.as_str(), id),
        ("fabric", "fabricloader") | ("forge", "forge") | ("neoforge", "neoforge")
    )
}

fn predicate(d: &Dep, version: &str) -> Option<bool> {
    let result = jar::matches(version, &d.range)?;
    if d.id == "java" && d.range.contains('.') {
        // The install receipt only guarantees a major version. Do not claim
        // an exact patch level when a dependency distinguishes patch releases.
        let upper = format!("{version}.2147483647.2147483647");
        // A bounded interval like [21.0.2,21.0.5) can exclude both
        // endpoints without excluding every patch of Java 21.
        if jar::matches(&upper, &d.range) != Some(result)
            || d.range
                .split([
                    '[', ']', '(', ')', ',', ' ', '|', '>', '<', '=', '~', '^', '!',
                ])
                .any(|bound| {
                    bound.split_once('.').is_some_and(|(major, rest)| {
                        major == version && rest.bytes().any(|b| matches!(b, b'1'..=b'9'))
                    })
                })
        {
            return None;
        }
    }
    Some(result)
}

/// Follow only unambiguous required edges into bundled modules. An optional
/// nested JAR is not an installation request, and several candidate versions
/// can have different requirements. The worklist also handles dependency cycles.
pub(super) fn check_all<'a>(
    index: &Index<'a>,
    p: &Profile,
    roots: impl Iterator<Item = (&'a Entry, &'a Meta)>,
    issues: &mut Issues,
) {
    let mut pending = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for root in roots {
        pending.push(root);
        while let Some((e, m)) = pending.pop() {
            for d in &m.deps {
                check(index, p, e, m, d, issues);
                if d.kind != "required"
                    || matches!(
                        d.id.as_str(),
                        "minecraft" | "java" | "javafml" | "lowcodefml"
                    )
                    || loader_id(p, &d.id)
                {
                    continue;
                }
                let Some([provider]) = index.providers.get(d.id.as_str()).map(Vec::as_slice) else {
                    continue;
                };
                let (Some(parent), Some(child)) = (provider.owner, provider.descriptor) else {
                    continue;
                };
                if child.embedded
                    && !child.deps.is_empty()
                    && predicate(d, &child.version) == Some(true)
                    && seen.insert(child.id.as_str())
                {
                    pending.push((parent, child));
                }
            }
        }
    }
}

fn check(index: &Index<'_>, p: &Profile, e: &Entry, m: &Meta, d: &Dep, issues: &mut Issues) {
    // FML checks an optional dependency's range when present. Fabric's
    // "suggests" and "recommends" stay advisory and never require a download.
    let optional_fml = d.kind == "optional" && matches!(p.loader.as_str(), "forge" | "neoforge");
    if !optional_fml && !matches!(d.kind.as_str(), "required" | "incompatible" | "discouraged") {
        return;
    }
    let rule = |id: &str, severity: Severity, title: &str, text: String, advice: &str| {
        let mut f = Finding::for_mod(e, m, id, severity, title, text, advice);
        f.detail.params.insert("dependency".into(), d.id.clone());
        f.detail.params.insert("required".into(), d.range.clone());
        f
    };
    let required = d.kind == "required" || optional_fml;
    let builtin = match d.id.as_str() {
        "minecraft" => Some(p.version.as_str()),
        "java" => match index.java.as_deref() {
            Some(major) => Some(major),
            None => return,
        },
        "javafml" | "lowcodefml" => return,
        // An automatic loader has no chosen version until the first install.
        id if loader_id(p, id) => match index.pin {
            Some(pin) => Some(pin),
            None => return,
        },
        "mixinextras"
            if matches!(p.loader.as_str(), "fabric")
                && !index.installed
                && !index.providers.contains_key("mixinextras") =>
        {
            return
        }
        _ => None,
    };
    let single;
    let providers = if let Some(version) = builtin {
        single = [Provider {
            version,
            owner: None,
            descriptor: None,
        }];
        single.as_slice()
    } else if let Some(providers) = index.providers.get(d.id.as_str()) {
        providers.as_slice()
    } else {
        if required && !optional_fml {
            let mut f = rule(
                "missing_dependency",
                Severity::Error,
                "Не хватает зависимости",
                format!("Требуется {}{}.", d.id, constraint(&d.range)),
                "Включи или установи совместимую версию зависимости.",
            );
            f.missing = Some(d.id.clone());
            issues.insert(f);
        }
        return;
    };
    let mut unknown = false;
    let mut matched = None;
    for provider in providers {
        if !required && provider.owner.is_some_and(|other| other.file == e.file) {
            // Bundled aliases in one archive cannot be disabled separately.
            continue;
        }
        match predicate(d, provider.version) {
            Some(true) => {
                matched = Some(provider);
                break;
            }
            Some(false) => {}
            None => unknown = true,
        }
    }
    if let Some(provider) = matched {
        if required {
            return;
        }
        let (id, level, title) = if d.kind == "discouraged" {
            (
                "discouraged",
                Severity::Warning,
                "Нежелательное сочетание модов",
            )
        } else {
            (
                "incompatible",
                Severity::Error,
                "Заявленная несовместимость",
            )
        };
        let text = if level == Severity::Warning {
            format!(
                "Автор не рекомендует сочетание с {} {}.",
                d.id, provider.version
            )
        } else {
            format!("Несовместим с {} {}.", d.id, provider.version)
        };
        let mut f = rule(
            id,
            level,
            title,
            text,
            "Подбери совместимые версии или отключи один из модов.",
        );
        f.detail
            .params
            .insert("actual".into(), provider.version.to_owned());
        if let Some(other) = provider.owner {
            f.related(other);
        }
        issues.insert(f);
        return;
    }
    // NeoForge FML VersionSupportMatrix for 1.21.1 accepts the corresponding
    // 1.21 game and loader requirements, but only on this specific release.
    if required && p.loader == "neoforge" && p.version == "1.21.1" {
        let alternative = match d.id.as_str() {
            "minecraft" => Some("1.21"),
            "neoforge" => Some("21.0.166"),
            _ => None,
        };
        if alternative.is_some_and(|v| jar::matches(v, &d.range) == Some(true)) {
            return;
        }
    }
    let actual = providers
        .iter()
        .map(|v| v.version)
        .take(4)
        .collect::<Vec<_>>()
        .join(", ");
    let mut f = if unknown {
        rule(
            "unknown_version",
            Severity::Unknown,
            "Не удалось сравнить версии",
            format!(
                "Проверь {} вручную. Указано «{}», обнаружено «{actual}».",
                d.id, d.range
            ),
            "Проверь требования автора вручную. Совместимость не подтверждена.",
        )
    } else if required {
        let (id, title, advice) = match d.id.as_str() {
            "minecraft" => (
                "game_version",
                "Другая версия Minecraft",
                "Подбери мод для версии Minecraft в этой сборке.",
            ),
            "java" => (
                "java_version",
                "Другая версия Java",
                "Проверь требования к Java и установку сборки.",
            ),
            id if loader_id(p, id) => (
                "loader_version",
                "Не подходит версия загрузчика",
                "Выбери совместимую версию загрузчика или мода.",
            ),
            _ => (
                "dependency_version",
                "Не подходит версия зависимости",
                "Установи совместимую версию зависимости.",
            ),
        };
        let mut f = rule(
            id,
            Severity::Error,
            title,
            format!("Требуется {} {}, сейчас {actual}.", d.id, d.range),
            advice,
        );
        if !optional_fml
            && providers.len() == 1
            && providers[0].descriptor.is_some_and(|m| !m.embedded)
        {
            f.project = providers[0]
                .owner
                .and_then(|e| e.origin.as_ref())
                .map(|v| (v.project_id.clone(), String::new()));
        }
        if d.id == "java" {
            f.detail.actions.push("verify".into());
        }
        f
    } else {
        return;
    };
    f.detail.params.insert("actual".into(), actual);
    for other in providers.iter().filter_map(|v| v.owner).take(16) {
        f.related(other);
    }
    issues.insert(f);
}
