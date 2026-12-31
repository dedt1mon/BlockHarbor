//! Modrinth identities are trusted only after the local SHA-512 lookup.
//! Project ids and loader mod ids belong to separate namespaces.
use super::{provided_project, Entry, Finding, Index, Issues, Profile, Severity};
use crate::mods::api::Version;

pub(super) fn check(index: &Index<'_>, p: &Profile, e: &Entry, v: &Version, issues: &mut Issues) {
    let Some(m) = e.primary().next() else { return };
    // Catalog tags may lag a loader's own compatibility rules. Only use
    // them as advice and prefer explicit Minecraft constraints in the JAR.
    let declared = || e.primary().flat_map(|m| &m.deps);
    if !v.game_versions.is_empty()
        && !v.game_versions.contains(&p.version)
        && !declared().any(|d| d.kind == "required" && d.id == "minecraft")
    {
        let mut f = Finding::for_mod(
            e,
            m,
            "catalog_game",
            Severity::Warning,
            "Версия игры не заявлена",
            format!("В карточке Modrinth нет Minecraft {}.", p.version),
            "Проверь список поддерживаемых версий выпуска.",
        );
        f.detail.params.insert("actual".into(), p.version.clone());
        f.detail
            .params
            .insert("projectId".into(), v.project_id.clone());
        issues.insert(f);
    }
    if !v.loaders.is_empty() && !v.loaders.iter().any(|l| l == &p.loader) {
        let mut f = Finding::for_mod(
            e,
            m,
            "catalog_loader",
            Severity::Warning,
            "Загрузчик не заявлен",
            format!("В карточке Modrinth не указан загрузчик {}.", p.loader),
            "Проверь поддержку загрузчика в описании выпуска.",
        );
        f.detail.params.insert("actual".into(), p.loader.clone());
        f.detail
            .params
            .insert("projectId".into(), v.project_id.clone());
        issues.insert(f);
    }
    for dep in &v.dependencies {
        let required = dep.dependency_type == "required";
        if !required && dep.dependency_type != "incompatible" {
            continue;
        }
        let pin = dep.version_id.as_deref().unwrap_or_default();
        let id = dep.project_id.as_deref().unwrap_or_default();
        if id.is_empty() && pin.is_empty() {
            continue;
        }
        if index
            .graphics
            .iter()
            .any(|(project, v)| (id.is_empty() || project == id) && (pin.is_empty() || pin == v))
        {
            if required {
                continue;
            }
            issues.insert(Finding::for_mod(
                e,
                m,
                "incompatible",
                Severity::Error,
                "Заявленная несовместимость",
                format!("Активный пакет «{id} {pin}» несовместим с модом по данным Modrinth."),
                "Отключи пакет или выбери другую версию мода.",
            ));
            continue;
        }
        let installed = if id.is_empty() {
            index.versions.get(pin)
        } else {
            index.projects.get(id)
        };
        let other = installed.into_iter().flatten().copied().find(|f| {
            f.file != e.file
                && f.origin
                    .as_ref()
                    .is_some_and(|origin| pin.is_empty() || origin.id == pin)
        });
        let mut f = if let Some(other) = other {
            if required {
                continue;
            }
            let mut f = Finding::for_mod(
                e,
                m,
                "incompatible",
                Severity::Error,
                "Заявленная несовместимость",
                format!("На Modrinth указана несовместимость с {}.", other.name()),
                "Подбери совместимые версии или отключи один из модов.",
            );
            f.related(other);
            if let Some(other_mod) = other.primary().next() {
                f.detail
                    .params
                    .insert("dependency".into(), other_mod.id.clone());
            }
            f
        } else if required {
            // An unpinned project supplied by an embedded mod or manually
            // copied JAR must not be downloaded a second time.
            if pin.is_empty()
                && (declared().any(|d| d.kind == "required" && provided_project(&d.id) == Some(id))
                    || index.provided_projects.contains(id))
            {
                continue;
            }
            let wrong = installed.and_then(|rows| rows.first()).copied();
            let name = wrong.map_or(id, |f| f.name());
            let label = match (name, pin) {
                ("", pin) => pin.to_owned(),
                (name, "") => name.to_owned(),
                (name, pin) => format!("{name} ({pin})"),
            };
            let (rule, title, text) = if wrong.is_some() {
                (
                    "modrinth_version",
                    "Не подходит выпуск Modrinth",
                    format!("Нужна другая версия зависимости Modrinth «{label}»."),
                )
            } else {
                (
                    "modrinth_missing",
                    "Зависимость Modrinth не найдена",
                    format!("Не найдена активная зависимость Modrinth «{label}»."),
                )
            };
            // A local, unindexed dependency might provide the project.
            let uncertain = wrong.is_none() && index.has_local_mods;
            let mut f = Finding::for_mod(
                e,
                m,
                rule,
                if uncertain {
                    Severity::Unknown
                } else {
                    Severity::Error
                },
                title,
                text,
                "Проверь локальные файлы и план установки зависимостей.",
            );
            if let Some(other) = wrong {
                f.related(other);
                if let Some(other_mod) = other.primary().next() {
                    f.detail
                        .params
                        .insert("dependency".into(), other_mod.id.clone());
                }
            }
            f.project = Some((id.into(), pin.into()));
            f
        } else {
            continue;
        };
        if !id.is_empty() {
            f.detail.params.insert("projectId".into(), id.to_owned());
        }
        if !pin.is_empty() {
            f.detail.params.insert("versionId".into(), pin.to_owned());
        }
        f.detail.params.insert("source".into(), "modrinth".into());
        issues.insert(f);
    }
}
