//! Add shader support to an existing instance without changing the user's
//! installed JARs. All missing pieces are resolved and committed together.
use super::{
    check, diagnose, resolve, scan,
    starter::{EMBEDDIUM, FABRIC_API, IRIS, OCULUS, RUBIDIUM, SODIUM},
    Cache, Entry, Work,
};
use crate::Result;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const CONFLICT: &str = "Проверь совместимость графических модов в сборке. Для шейдеров нужен один совместимый рендерер.";
const DISABLED: &str = "Графический мод или его библиотека отключены. Проверь их в разделе «Моды».";
const UNSAFE: &str =
    "Для поддержки шейдеров нужно изменить установленные моды. Проверь их в разделе «Моды».";

fn provides(entry: &Entry, project: &str) -> bool {
    entry
        .primary()
        .any(|m| diagnose::provided_project(&m.id) == Some(project))
}

fn engine(entry: &Entry) -> Option<&'static str> {
    // Embeddium can also publish the rubidium compatibility alias.
    [EMBEDDIUM, RUBIDIUM, SODIUM]
        .into_iter()
        .find(|p| provides(entry, p))
}

fn graphics(entry: &Entry) -> bool {
    engine(entry).is_some()
        || entry.primary().any(|m| {
            matches!(
                m.id.as_str(),
                "iris" | "oculus" | "optifine" | "fabric-api" | "fabric"
            )
        })
}

impl Work<'_> {
    fn check_graphics(&self, entries: &[Entry]) -> Result<()> {
        let active = || entries.iter().filter(|e| e.enabled() && graphics(e));
        if active().filter_map(engine).count() > 1
            || active()
                .filter(|e| e.has("iris") || e.has("oculus") || e.has("optifine"))
                .count()
                > 1
            || active().any(|e| {
                e.error.is_some()
                    || e.origin
                        .as_ref()
                        .is_some_and(|v| !resolve::eligible(v, &self.p.version, &self.p.loader))
            })
        {
            return Err(CONFLICT.into());
        }
        if let Some(problem) = diagnose::analyze(entries, self)
            .into_iter()
            .find(|f| f.hard() && active().any(|e| f.detail.files.contains(&e.file)))
        {
            return Err(problem.detail.message);
        }
        Ok(())
    }

    pub(super) fn prepare_shaders(&self) -> Result<Value> {
        let choices: &[(&str, &str, &str)] = match self.p.loader.as_str() {
            "fabric" => &[(SODIUM, IRIS, "Iris")],
            "neoforge" => &[(SODIUM, IRIS, "Iris"), (EMBEDDIUM, OCULUS, "Oculus")],
            "forge" => &[(EMBEDDIUM, OCULUS, "Oculus"), (RUBIDIUM, OCULUS, "Oculus")],
            _ => return Err(super::VANILLA.into()),
        };
        let (before, entries) = Cache::open(self.data)?.scan(&self.root, self.p, &self.stop)?;
        if let Some(provider) = self.graphics().shader_provider()? {
            // Keep existing installations, including legacy OptiFine tweakers
            // and older versions of Iris that can run without Sodium.
            self.check_graphics(&entries)?;
            if scan::snapshot(&self.root)? != before {
                return Err(scan::CHANGED.into());
            }
            return Ok(json!({"shaderMod":provider,"changed":false}));
        }
        if entries.iter().any(|e| !e.enabled() && graphics(e)) {
            return Err(DISABLED.into());
        }
        if entries
            .iter()
            .any(|e| e.has("iris") || e.has("oculus") || e.has("optifine"))
        {
            return Err(CONFLICT.into());
        }
        let fabric = self.p.loader == "fabric";
        // Local, renamed libraries may have no catalog identity. Also check
        // their descriptor IDs so that a different version of an explicitly
        // disabled dependency cannot be added under another filename.
        let disabled: BTreeSet<_> = entries
            .iter()
            .filter(|e| !e.enabled())
            .flat_map(Entry::primary)
            .map(|m| m.id.as_str())
            .collect();
        let mut failure = CONFLICT.to_owned();
        for &(renderer, provider, name) in choices {
            check(&self.stop)?;
            if entries.iter().filter_map(engine).any(|id| id != renderer) {
                continue;
            }
            let mut roots = BTreeMap::from([(provider.to_owned(), String::new())]);
            for project in [renderer, FABRIC_API] {
                if (project != FABRIC_API || fabric)
                    && !entries.iter().any(|e| provides(e, project))
                {
                    roots.insert(project.to_owned(), String::new());
                }
            }
            let staged = self.prepare_checked_batch(&roots, &[], false, |after| {
                // Check actual descriptors, not filenames or project titles.
                let active = || after.iter().filter(|e| e.enabled());
                if active()
                    .filter(|e| !before.contains_key(&e.file))
                    .flat_map(Entry::primary)
                    .any(|m| disabled.contains(m.id.as_str()))
                {
                    return Err(DISABLED.into());
                }
                if !active().any(|e| engine(e) == Some(renderer))
                    || !active().any(|e| provides(e, provider))
                    || (fabric && !active().any(|e| provides(e, FABRIC_API)))
                    || active().any(|e| e.has("optifine"))
                {
                    return Err(CONFLICT.into());
                }
                self.check_graphics(after)
            });
            let (plan, extra) = match staged {
                Ok(result) => result,
                Err(reason) => {
                    check(&self.stop)?;
                    failure = reason;
                    continue;
                }
            };
            // Only fall back while staging. A stale snapshot, replacement,
            // reactivation, or journal error must never cause a second write.
            let plan = plan.ok_or(UNSAFE)?;
            if !extra.is_empty() || !plan.add_only(self, &before)? {
                return Err(UNSAFE.into());
            }
            return Ok(json!({"shaderMod":name,"changed":true}));
        }
        Err(failure)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mods::{
        api::fixture::{offline, seed_game},
        tests::{fixture, jar},
        Op,
    };
    use std::fs;

    fn prepare(work: &Work<'_>) -> Result<Value> {
        let op: Op = serde_json::from_value(json!({"action":"prepareShaders"})).unwrap();
        work.execute(op, &mut None)
    }

    #[test]
    fn shader_stack_is_atomic_per_loader_with_transitive_dependencies() {
        for (loader, game, renderer, provider, name) in [
            ("fabric", "1.21.1", SODIUM, IRIS, "Iris"),
            ("neoforge", "1.21.10", SODIUM, IRIS, "Iris"),
            ("forge", "1.20.1", EMBEDDIUM, OCULUS, "Oculus"),
            ("forge", "1.19.2", RUBIDIUM, OCULUS, "Oculus"),
        ] {
            fixture(loader, game, |w, _| {
                let _guard = offline();
                seed_game(w.data, renderer, loader, &[], game);
                seed_game(w.data, "shaderlib", loader, &[], game);
                seed_game(w.data, provider, loader, &[renderer, "shaderlib"], game);
                if loader == "fabric" {
                    seed_game(w.data, FABRIC_API, loader, &[], game);
                }
                let result = prepare(w).unwrap_or_else(|e| panic!("{loader} {game}: {e}"));
                assert_eq!(result, json!({"shaderMod":name,"changed":true}));
                let snapshot = scan::snapshot(&w.root).unwrap();
                assert_eq!(snapshot.len(), if loader == "fabric" { 4 } else { 3 });
                assert!(snapshot.contains_key("shaderlib.jar"));
                assert_eq!(
                    snapshot.contains_key(&format!("{FABRIC_API}.jar")),
                    loader == "fabric"
                );
                assert_eq!(
                    prepare(w).unwrap(),
                    json!({"shaderMod":name,"changed":false})
                );
                assert_eq!(scan::snapshot(&w.root).unwrap(), snapshot);
                w.execute(Op::Undo {}, &mut None).unwrap();
                assert!(scan::snapshot(&w.root).unwrap().is_empty());
            })
        }
    }

    #[test]
    fn locally_renamed_renderer_is_reused_without_duplicate() {
        fixture("fabric", "1.21.1", |w, _| {
            let _guard = offline();
            let file = w.root.join("mods/manual.jar");
            jar(&file, "sodium", json!({"minecraft":"1.21.1"}));
            let original = fs::read(&file).unwrap();
            seed_game(w.data, IRIS, "fabric", &[SODIUM], "1.21.1");
            seed_game(w.data, FABRIC_API, "fabric", &[], "1.21.1");
            assert_eq!(prepare(w).unwrap()["changed"], true);
            assert_eq!(fs::read(file).unwrap(), original);
            assert_eq!(scan::snapshot(&w.root).unwrap().len(), 3);
        });
    }

    #[test]
    fn disabled_wrong_game_and_conflicting_renderer_are_never_replaced() {
        for (file, id, game) in [
            ("manual.jar.disabled", "iris", "1.21.1"),
            ("manual.jar.disabled", "sodium", "1.21.1"),
            ("manual.jar.disabled", "fabric-api", "1.21.1"),
            ("manual.jar", "sodium", "1.21.4"),
            ("manual.jar", "iris", "1.21.4"),
            ("manual.jar", "embeddium", "1.21.1"),
        ] {
            fixture("fabric", "1.21.1", |w, _| {
                let _guard = offline();
                for p in [SODIUM, IRIS, FABRIC_API] {
                    seed_game(w.data, p, "fabric", &[], "1.21.1");
                }
                jar(
                    &w.root.join("mods").join(file),
                    id,
                    json!({"minecraft":game}),
                );
                let original = scan::snapshot(&w.root).unwrap();
                assert!(prepare(w).is_err(), "{id} {file} {game}");
                assert_eq!(scan::snapshot(&w.root).unwrap(), original);
            })
        }
    }

    #[test]
    fn disabled_transitive_library_cannot_be_installed_under_another_name() {
        fixture("fabric", "1.21.1", |w, _| {
            let _guard = offline();
            for p in [SODIUM, FABRIC_API, "shaderlib"] {
                seed_game(w.data, p, "fabric", &[], "1.21.1");
            }
            seed_game(w.data, IRIS, "fabric", &["shaderlib"], "1.21.1");
            jar(
                &w.root.join("mods/local.jar.disabled"),
                "shaderlib",
                json!({"minecraft":"1.21.1"}),
            );
            let before = scan::snapshot(&w.root).unwrap();
            assert!(prepare(w).is_err());
            assert_eq!(scan::snapshot(&w.root).unwrap(), before);
        });
    }

    #[test]
    fn vanilla_and_unresolved_dependencies_leave_mods_untouched() {
        for loader in ["vanilla", "fabric"] {
            fixture(loader, "1.21.1", |w, _| {
                let _guard = offline();
                seed_game(w.data, IRIS, "fabric", &["missinglib"], "1.21.1");
                seed_game(w.data, SODIUM, "fabric", &[], "1.21.1");
                seed_game(w.data, FABRIC_API, "fabric", &[], "1.21.1");
                assert!(prepare(w).is_err());
                assert!(scan::snapshot(&w.root).unwrap().is_empty());
            })
        }
        assert!(serde_json::from_value::<Op>(
            json!({"action":"prepareShaders","project":"custom"})
        )
        .is_err());
    }
}
