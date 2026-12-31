//! Only active primary descriptors are eligible. No guessing from file names,
//! provided IDs, project slugs or bundled libraries.
use super::{Finding, Severity};
use crate::{mods::jar, profiles::Profile, safe_part};
use std::{collections::BTreeMap, path::Path};

mod rules;

#[cfg(test)]
mod tests;

pub(crate) struct Active<'a> {
    pub file: &'a str,
    pub id: &'a str,
    pub version: &'a str,
}

// A Forge JAR may declare the same ID as the mod it replaces (e.g. Embeddium
// also declares Rubidium). Never pair a file with itself. Leave ambiguous
// duplicates to the duplicate detector instead of selecting a random version.
fn other<'a>(items: &[&'a Active<'a>], file: &str) -> Option<&'a Active<'a>> {
    let mut others = items
        .iter()
        .copied()
        .filter(|item| !item.file.eq_ignore_ascii_case(file));
    let found = others.next()?;
    others.next().is_none().then_some(found)
}

fn evaluate(
    rule: &rules::Rule,
    p: &Profile,
    installed: &BTreeMap<&str, Vec<&Active<'_>>>,
) -> Option<Finding> {
    if !rule.loaders.contains(&p.loader) {
        return None;
    }
    let left = installed.get(rule.left.as_str())?;
    let right = installed.get(rule.right.as_str())?;
    let (a, b) = match (left.as_slice(), right.as_slice()) {
        ([a], rest) => (*a, other(rest, a.file)?),
        (rest, [b]) => (other(rest, b.file)?, *b),
        _ => return None,
    };
    let conditions = [
        jar::matches(&p.version, &rule.minecraft),
        jar::matches(a.version, &rule.left_version),
        jar::matches(b.version, &rule.right_version),
    ];
    if conditions.contains(&Some(false)) {
        return None;
    }
    let mut finding = if conditions.contains(&None) {
        Finding::new(
            "known_conflict",
            Severity::Unknown,
            "Нужно уточнить версии модов",
            format!(
                "Для {} и {} есть ограничение совместимости. Не удалось сравнить все версии.",
                a.id, b.id
            ),
            "Сверь версии Minecraft и обоих модов с требованиями их авторов.",
        )
    } else {
        let advice = if a.id == "indium"
            && b.id == "sodium"
            && matches!(p.loader.as_str(), "fabric")
            && jar::matches(b.version, ">=0.6.0") == Some(true)
        {
            "В Sodium 0.6 и новее уже есть функции Indium. Временно отключи Indium и проверь запуск."
        } else {
            "Проверь, от какого из модов зависят другие. Временно отключи второй и проверь запуск."
        };
        Finding::new(
            "known_conflict",
            Severity::Warning,
            rule.reason.title(),
            format!(
                "Сочетание {} и {} отмечено в списке несовместимых модов.",
                a.id, b.id
            ),
            advice,
        )
    };
    finding.files = vec![a.file.to_owned(), b.file.to_owned()];
    finding.actions.push("mods".into());
    finding.params = BTreeMap::from([
        ("modId".into(), rule.left.clone()),
        ("dependency".into(), rule.right.clone()),
        ("left".into(), rule.left.clone()),
        ("right".into(), rule.right.clone()),
        ("reason".into(), rule.reason.code().into()),
        ("minecraft".into(), rule.minecraft.clone()),
        ("leftVersion".into(), rule.left_version.clone()),
        ("rightVersion".into(), rule.right_version.clone()),
    ]);
    Some(finding)
}

pub(crate) fn check(data: &Path, p: &Profile, active: &[Active<'_>]) -> Vec<Finding> {
    let mut findings = Vec::new();
    let local = rules::load(data).unwrap_or_else(|()| {
        findings.push(Finding::new(
            "known_rules_invalid", Severity::Warning,
            "Локальный список конфликтов недоступен",
            "Не удалось прочитать или проверить conflicts.json. Используется встроенный список.",
            "Проверь формат файла в data/diagnostics или убери его, чтобы оставить встроенные правила.",
        ));
        None
    });
    let mut installed = BTreeMap::<_, Vec<_>>::new();
    for item in active {
        if safe_part(item.file)
            && item
                .file
                .rsplit_once('.')
                .is_some_and(|(_, ext)| ext.eq_ignore_ascii_case("jar"))
        {
            installed.entry(item.id).or_default().push(item);
        }
    }
    let config = local.as_ref().unwrap_or_else(|| &rules::BUILTIN);
    findings.extend(
        config
            .rules
            .iter()
            .filter_map(|rule| evaluate(rule, p, &installed)),
    );
    findings
}
