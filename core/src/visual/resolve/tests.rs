use super::graph::{solve, Catalog};
use super::*;
use crate::mods::api::{Dependency, Project};
use sha2::{Digest, Sha512};
use std::collections::HashMap;

const GAME: &str = "1.21.1";
fn edge(kind: &str, p: &str, id: &str) -> Dependency {
    Dependency {
        project_id: (!p.is_empty()).then(|| p.to_owned()),
        version_id: (!id.is_empty()).then(|| id.to_owned()),
        dependency_type: kind.into(),
    }
}
fn need(p: &str, id: &str) -> Dependency {
    edge("required", p, id)
}
fn release(p: &str, id: &str, deps: Vec<Dependency>) -> Version {
    let file = ModFile {
        filename: format!("{id}.zip"),
        url: format!("https://cdn.modrinth.com/data/{p}/versions/{id}/{id}.zip"),
        sha512: hex::encode(Sha512::digest(id)),
        size: 500,
        primary: true,
    };
    Version {
        id: id.into(),
        project_id: p.into(),
        name: format!("Название {p}"),
        version_number: id.into(),
        version_type: "release".into(),
        date_published: "2026-07-01".into(),
        game_versions: vec![GAME.into()],
        loaders: vec!["minecraft".into()],
        files: vec![file],
        dependencies: deps,
        ..Default::default()
    }
}
fn local(v: &Version, enabled: bool) -> Installed {
    Installed {
        dest: Destination::Visual(Kind::Resource),
        file: format!(
            "Мой пакет {}.zip{}",
            v.id,
            if enabled { "" } else { ".disabled" }
        ),
        sha512: v.files[0].sha512.clone(),
        enabled,
        origin: Some(v.clone()),
    }
}

struct Mock(Vec<Version>);
impl Catalog for Mock {
    fn project(&self, id: &str) -> Result<Project> {
        if id == "Missing" {
            return Err("offline".into());
        }
        Ok(Project {
            id: id.into(),
            title: format!("Пакет {id}"),
            description: "Описание".into(),
            server_side: String::new(),
            client_side: "required".into(),
            project_type: match id {
                "Iris" | "Data" | "DataLib" => "mod",
                "Shaders" => "shader",
                _ => "resourcepack",
            }
            .into(),
        })
    }
    fn version(&self, id: &str) -> Result<Version> {
        self.0
            .iter()
            .find(|v| v.id == id)
            .cloned()
            .ok_or("Нет версии".into())
    }
    fn choose(&self, _kind: Kind, _game: &str, id: &str, pin: &str) -> Result<Version> {
        if !pin.is_empty() {
            return self.version(pin);
        }
        self.0
            .iter()
            .find(|v| v.project_id == id)
            .cloned()
            .ok_or("Нет проекта".into())
    }
    fn data(&self, game: &str, id: &str, pin: &str) -> Result<Version> {
        self.choose(Kind::Resource, game, id, pin)
            .ok()
            .filter(|v| v.loaders.iter().any(|l| l == "datapack"))
            .ok_or_else(|| crate::mods::api::datapacks::MISSING.into())
    }
    fn identify(&self, hashes: &[String]) -> Result<HashMap<String, Version>> {
        if hashes.iter().any(|h| h.starts_with("0000")) {
            return Err("offline".into());
        }
        Ok(self
            .0
            .iter()
            .filter(|v| hashes.contains(&v.files[0].sha512))
            .map(|v| (v.files[0].sha512.clone(), v.clone()))
            .collect())
    }
}
fn pack(rows: Vec<Version>, installed: &[Installed]) -> Result<Plan> {
    solve(&Mock(rows), Kind::Resource, GAME, "Pack", "", installed)
}
fn ids(plan: &Plan) -> Vec<&str> {
    plan.picks.iter().map(|p| p.version.id.as_str()).collect()
}

#[test]
fn required_only_with_version_only_pin_and_optional_names() {
    let root = release(
        "Pack",
        "a",
        vec![
            need("", "b"),
            edge("optional", "Font", ""),
            edge("embedded", "Unused", ""),
        ],
    );
    let b = release("Base", "b", vec![need("Color", "")]);
    let c = release("Color", "c", vec![]);
    let plan = pack(vec![root, b, c], &[]).unwrap();
    assert_eq!(ids(&plan), ["a", "b", "c"]);
    assert_eq!(plan.description, "Описание");
    assert_eq!(plan.optional.len(), 1);
    assert!(plan.optional[0].contains("Пакет Font"));
    assert!(plan.picks[1].reason.contains("Название Pack"));
}
#[test]
fn external_required_mod_is_not_installed_as_zip() {
    let root = release(
        "Pack",
        "a",
        vec![need("Iris", "iris1"), need("Shaders", "")],
    );
    let iris = release("Iris", "iris1", vec![]);
    let mut shader = release("Shaders", "s", vec![]);
    shader.loaders = vec!["iris".into()];
    let plan = pack(vec![root, iris, shader], &[]).unwrap();
    assert_eq!(ids(&plan), ["a", "s"]);
    assert_eq!(plan.mods["Iris"], "iris1");
    assert_eq!(plan.picks[1].dest, Destination::Visual(Kind::Shader));
}
#[test]
fn transient_orphan_cycle_disappears_when_late_pin_replaces_parent() {
    let root = release("Pack", "a", vec![need("Base", ""), need("Patch", "")]);
    let old = release("Base", "b0", vec![need("Old", "")]);
    let replacement = release("Base", "b1", vec![]);
    let row = release("Patch", "patch", vec![need("Base", "b1")]);
    let orphan = release("Old", "old", vec![need("Old", "")]);
    let plan = pack(vec![root, old, replacement, row, orphan], &[]).unwrap();
    assert_eq!(ids(&plan), ["a", "b1", "patch"]);
}
#[test]
fn cycles_are_deduplicated_and_conflicting_pins_rejected() {
    let root = release("Pack", "a", vec![need("Base", "b1")]);
    let base = release("Base", "b1", vec![need("Pack", "a")]);
    let plan = pack(vec![root, base], &[]).unwrap();
    assert_eq!(ids(&plan), ["a", "b1"]);
    let root = release("Pack", "a", vec![need("Base", "b1"), need("Base", "b2")]);
    let err = pack(vec![root], &[]).unwrap_err();
    assert!(err.contains("разные версии") && err.contains("b1") && err.contains("b2"));
}
#[test]
fn pinned_dependency_cannot_silently_change_existing_dependents() {
    let root = release("Pack", "a", vec![need("Base", "b2")]);
    let base = release("Base", "b2", vec![]);
    let installed = local(&release("Installed", "x", vec![need("Base", "b1")]), true);
    let err = pack(vec![root, base], &[installed]).unwrap_err();
    assert!(err.contains("разные версии"));
}
#[test]
fn incompatible_in_either_direction_stops_install_but_disabled_file_does_not() {
    let root = release("Pack", "a", vec![edge("incompatible", "Other", "")]);
    let mut other = local(&release("Other", "x", vec![]), true);
    assert!(pack(vec![root.clone()], std::slice::from_ref(&other))
        .unwrap_err()
        .contains("несовместимы"));
    other.enabled = false;
    assert!(pack(vec![root], &[other]).is_ok());
    let root = release("Pack", "a", vec![]);
    let other = local(
        &release("Other", "x", vec![edge("incompatible", "", "a")]),
        true,
    );
    assert!(pack(vec![root], &[other])
        .unwrap_err()
        .contains("несовместимы"));
}
#[test]
fn preserve_installed_release_reenable_disabled_and_identify_renamed_by_hash() {
    let root = release("Pack", "a", vec![need("Base", "")]);
    let base = release("Base", "base", vec![]);
    let mut installed = local(&base, true);
    installed.origin = None;
    let plan = pack(
        vec![root.clone(), base.clone()],
        std::slice::from_ref(&installed),
    )
    .unwrap();
    assert_eq!(ids(&plan), ["a"]);
    installed.enabled = false;
    let plan = pack(vec![root.clone(), base], &[installed]).unwrap();
    assert_eq!(ids(&plan), ["a", "base"]);
    let installed = local(&release("Base", "newer", vec![]), true);
    let plan = pack(vec![root], &[installed]).unwrap();
    assert_eq!(ids(&plan), ["a"]);
}
#[test]
fn exact_file_is_not_reinstalled_and_missing_dependencies_can_be_repaired() {
    let root = release("Pack", "a", vec![need("Base", "")]);
    let base = release("Base", "base", vec![]);
    let files = [local(&root, true), local(&base, true)];
    let plan = pack(vec![root.clone(), base.clone()], &files[..1]).unwrap();
    assert_eq!(ids(&plan), ["base"]);
    assert!(pack(vec![root, base], &files).unwrap().picks.is_empty());
    let mod_dependent = release("Pack", "a", vec![need("Iris", "")]);
    let result = pack(vec![mod_dependent.clone()], &[local(&mod_dependent, true)]).unwrap();
    assert!(result.picks.is_empty());
    assert!(result.mods.contains_key("Iris"));
}
#[test]
fn automatic_downgrade_blocked_explicit_selection_lists_replacement() {
    let root = release("Pack", "a", vec![]);
    let mut newer = release("Pack", "b", vec![]);
    newer.date_published = "2026-10-01".into();
    let installed = local(&newer, true);
    assert!(pack(vec![root.clone()], std::slice::from_ref(&installed))
        .unwrap_err()
        .contains("старше"));
    let plan = solve(
        &Mock(vec![root]),
        Kind::Resource,
        GAME,
        "Pack",
        "a",
        std::slice::from_ref(&installed),
    )
    .unwrap();
    assert_eq!(plan.picks[0].replace.as_ref(), Some(&installed.file));
}
#[test]
fn alpha_needs_explicit_consent_even_when_pinned() {
    let root = release("Pack", "a", vec![need("Base", "b1")]);
    let mut alpha = release("Base", "b1", vec![]);
    alpha.version_type = "alpha".into();
    assert!(pack(vec![root, alpha.clone()], &[])
        .unwrap_err()
        .contains("альфа"));
    let plan = solve(&Mock(vec![alpha]), Kind::Resource, GAME, "Base", "b1", &[]).unwrap();
    assert!(plan.warnings.iter().any(|w| w.contains("alpha")));
}
#[test]
fn pin_owner_and_resource_type_are_both_checked() {
    let root = release("Pack", "a", vec![need("Base", "other")]);
    let wrong = release("Other", "other", vec![]);
    assert!(pack(vec![root, wrong], &[]).is_err());
    let mut shader = release("Shaders", "shader", vec![]);
    shader.loaders = vec!["iris".into()];
    assert!(solve(
        &Mock(vec![shader.clone()]),
        Kind::Resource,
        GAME,
        "Shaders",
        "",
        &[]
    )
    .is_err());
    assert!(solve(&Mock(vec![shader]), Kind::Shader, GAME, "Shaders", "", &[]).is_ok());
}
#[test]
fn failed_hash_lookup_is_a_warning_and_optional_metadata_does_not_block() {
    let root = release("Pack", "a", vec![edge("optional", "Missing", "")]);
    let unknown = Installed {
        dest: Destination::Visual(Kind::Resource),
        enabled: true,
        origin: None,
        file: "местный.zip".into(),
        sha512: "0".repeat(128),
    };
    let plan = pack(vec![root], &[unknown]).unwrap();
    assert!(plan.warnings.iter().any(|w| w.contains("сверить")));
    assert!(plan.optional[0].contains("Missing"));
}

#[test]
fn explicit_disabled_release_still_replaces_the_active_file() {
    let a = release("Pack", "a", vec![]);
    let b = release("Pack", "b", vec![]);
    let files = [local(&a, true), local(&b, false)];
    let plan = solve(&Mock(vec![a, b]), Kind::Resource, GAME, "Pack", "b", &files).unwrap();
    assert_eq!(ids(&plan), ["b"]);
    assert_eq!(plan.picks[0].replace.as_ref(), Some(&files[0].file));
    assert_eq!(plan.picks[0].file.sha512, files[1].sha512);
}

#[test]
fn malformed_and_oversized_graphs_are_rejected() {
    assert!(pack(vec![release("Pack", "a", vec![need("", "")])], &[]).is_err());
    let oversized = release("Pack", "a", vec![need("Base", ""); 1025]);
    assert!(pack(vec![oversized], &[])
        .unwrap_err()
        .contains("Слишком много"));
    let many = release(
        "Pack",
        "a",
        (0..70).map(|i| need(&format!("dep{i}"), "")).collect(),
    );
    assert!(pack(vec![many], &[]).unwrap_err().contains("Слишком много"));
}

#[test]
fn world_graph_keeps_datapacks_mods_and_resources_separate() {
    let mut root = release(
        "Data",
        "data1",
        vec![
            need("DataLib", ""),
            need("Pack", ""),
            edge("optional", "Font", ""),
        ],
    );
    let mut lib = release("DataLib", "lib1", vec![need("", "iris1"), need("Data", "")]);
    for row in [&mut root, &mut lib] {
        row.loaders = vec!["datapack".into()];
    }
    let pack = release("Pack", "r1", vec![]);
    let iris = release("Iris", "iris1", vec![]);
    let plan = solve(
        &Mock(vec![root, lib, pack, iris]),
        Destination::Data,
        GAME,
        "Data",
        "",
        &[],
    )
    .unwrap();
    assert_eq!(ids(&plan), ["data1", "lib1", "r1"]);
    assert_eq!(plan.picks[1].dest, Destination::Data);
    assert_eq!(plan.picks[2].dest, Destination::Visual(Kind::Resource));
    assert_eq!(plan.mods["Iris"], "iris1");
    assert_eq!(plan.optional.len(), 1);
}

#[test]
fn world_graph_rejects_missing_incompatible_and_automatic_alpha_dependencies() {
    for case in ["incompatible", "alpha", "missing", "pin"] {
        let mut root = release(
            "Data",
            "data1",
            vec![need("DataLib", if case == "pin" { "wrong" } else { "" })],
        );
        let mut lib = release("DataLib", "lib1", vec![]);
        for row in [&mut root, &mut lib] {
            row.loaders = vec!["datapack".into()];
        }
        if case == "alpha" {
            lib.version_type = "alpha".into();
        }
        if case == "incompatible" {
            lib.dependencies.push(edge("incompatible", "Data", ""));
        }
        if case == "missing" {
            root.dependencies.push(need("Missing", ""));
        }
        assert!(
            solve(
                &Mock(vec![root, lib]),
                Destination::Data,
                GAME,
                "Data",
                "",
                &[]
            )
            .is_err(),
            "{case}"
        );
    }
}
