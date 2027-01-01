use super::*;
use std::cell::RefCell;

#[derive(Default)]
struct Fake {
    versions: Vec<Version>,
    requests: RefCell<Vec<String>>,
    offline_pins: bool,
}

impl Catalog for Fake {
    fn graphics(&self, project: &str, _game: &str, pin: &str) -> Result<Option<(Kind, Version)>> {
        Ok(self
            .versions
            .iter()
            .filter(|v| {
                v.project_id == project && primary(v).is_none() && (pin.is_empty() || v.id == pin)
            })
            .find_map(|v| {
                let kind = match v.loaders.first()?.as_str() {
                    "minecraft" => Kind::Resource,
                    "iris" => Kind::Shader,
                    _ => return None,
                };
                Some((kind, v.clone()))
            }))
    }
    fn list(&self, project: &str, _game: &str, _loader: &str) -> Result<Vec<Version>> {
        self.requests.borrow_mut().push(project.into());
        Ok(self
            .versions
            .iter()
            .filter(|v| v.project_id == project)
            .cloned()
            .collect())
    }
    fn one(&self, id: &str) -> Result<Version> {
        self.requests.borrow_mut().push(id.into());
        self.versions
            .iter()
            .find(|v| v.id == id && !self.offline_pins)
            .cloned()
            .ok_or_else(|| format!("Нет версии {id}."))
    }
    fn title(&self, id: &str) -> Option<String> {
        Some(format!("Мод {id}"))
    }
}

fn dep(id: &str) -> Dependency {
    Dependency {
        project_id: Some(id.into()),
        dependency_type: "required".into(),
        ..Default::default()
    }
}
fn pin(id: &str, v: &str) -> Dependency {
    Dependency {
        version_id: Some(v.into()),
        ..dep(id)
    }
}
fn incompatible(id: &str) -> Dependency {
    Dependency {
        dependency_type: "incompatible".into(),
        ..dep(id)
    }
}
fn build(id: &str, number: u8, dependencies: Vec<Dependency>) -> Version {
    let key = format!("{id}{number}");
    Version {
        id: key.clone(),
        project_id: id.into(),
        name: format!("Мод {key}"),
        version_number: number.to_string(),
        version_type: "release".into(),
        date_published: format!("2026-03-{number:02}T00:00:00Z"),
        game_versions: vec!["1.20.1".into()],
        loaders: vec!["fabric".into()],
        dependencies,
        files: vec![ModFile {
            filename: format!("{key}.jar"),
            primary: true,
            ..Default::default()
        }],
        ..Default::default()
    }
}
fn installed(v: Version, enabled: bool) -> Installed {
    let suffix = if enabled { ".jar" } else { ".jar.disabled" };
    Installed {
        file: format!("{}{suffix}", v.id),
        verified_primary: false,
        version: v,
        enabled,
    }
}
fn solver<'a>(catalog: &'a Fake, installed: &'a [Installed]) -> Solver<'a> {
    Solver::new(catalog, "1.20.1", "fabric", installed)
}
fn source(versions: Vec<Version>) -> Fake {
    Fake {
        versions,
        ..Default::default()
    }
}
fn ids(r: &Resolution) -> Vec<&str> {
    r.chosen.iter().map(|c| c.version.id.as_str()).collect()
}

#[test]
fn diamond_cycle_optional_embedded_and_late_pin() {
    let optional = Dependency {
        dependency_type: "optional".into(),
        ..dep("O")
    };
    let embedded = Dependency {
        dependency_type: "embedded".into(),
        ..dep("E")
    };
    let api = source(vec![
        build("A", 1, vec![dep("C"), dep("B"), optional, embedded]),
        build("B", 1, vec![dep("A"), dep("D")]),
        build("C", 1, vec![pin("D", "D1")]),
        build("D", 2, vec![]),
        build("D", 1, vec![]),
    ]);
    let r = solver(&api, &[]).solve("A", "").unwrap();
    assert_eq!(ids(&r), ["A1", "B1", "C1", "D1"]);
    assert_eq!(r.optional, ["Мод O для «Мод A1»"]);
    assert_eq!(r.chosen[3].reason, "Требуется для Мод B1, Мод C1");
    assert_eq!(*api.requests.borrow(), ["A", "B", "C", "D1"]);
}

#[test]
fn stale_nodes_and_orphan_cycles_disappear_after_repin() {
    let api = source(vec![
        build("A", 1, vec![dep("B"), dep("C")]),
        build("B", 2, vec![dep("D")]),
        build("B", 1, vec![]),
        build("C", 1, vec![dep("F")]),
        build("F", 1, vec![pin("B", "B1")]),
        build("D", 1, vec![dep("D"), incompatible("C"), dep("NotFound")]),
    ]);
    let r = solver(&api, &[]).solve("A", "").unwrap();
    assert_eq!(ids(&r), ["A1", "B1", "C1", "F1"]);
}

#[test]
fn pinned_conflicts_name_both_parents() {
    let api = source(vec![
        build("A", 1, vec![dep("B"), dep("C")]),
        build("B", 1, vec![pin("D", "D1")]),
        build("C", 1, vec![pin("D", "D2")]),
    ]);
    let error = solver(&api, &[]).solve("A", "").unwrap_err();
    for label in ["Конфликт версий", "Мод B1", "Мод C1", "D1", "D2"] {
        assert!(error.contains(label), "{error}");
    }
}

#[test]
fn contradictory_version_cycle_stops() {
    let api = source(vec![
        build("A", 1, vec![pin("B", "B1")]),
        build("A", 2, vec![pin("B", "B2")]),
        build("B", 1, vec![pin("A", "A2")]),
        build("B", 2, vec![pin("A", "A1")]),
    ]);
    assert!(solver(&api, &[])
        .solve("A", "")
        .unwrap_err()
        .contains("Конфликт"));
    assert!(api.requests.borrow().len() <= 5);
}

#[test]
fn exact_dependency_without_project_and_alternate_list_route() {
    let only_id = Dependency {
        project_id: None,
        ..pin("B", "B1")
    };
    let mut api = source(vec![
        build("A", 1, vec![only_id]),
        build("B", 1, vec![]),
        build("B", 2, vec![]),
    ]);
    let r = solver(&api, &[]).solve("A", "A1").unwrap();
    assert_eq!(ids(&r), ["A1", "B1"]);
    api.offline_pins = true;
    api.versions[0].dependencies = vec![pin("B", "B1")];
    let r = solver(&api, &[]).solve("A", "A1").unwrap();
    assert_eq!(ids(&r), ["A1", "B1"]);
    assert!(solver(&api, &[]).solve("A", "A4").is_err());
}

#[test]
fn refuses_missing_unknown_and_cross_project_required_versions() {
    for d in [
        dep("Missing"),
        pin("B", "C1"),
        Dependency {
            project_id: None,
            ..dep("NoId")
        },
    ] {
        let api = source(vec![
            build("A", 1, vec![d]),
            build("B", 1, vec![]),
            build("C", 1, vec![]),
        ]);
        assert!(solver(&api, &[]).solve("A", "").is_err());
    }
}

#[test]
fn respects_active_incompatibilities_in_both_directions() {
    for (a, b) in [
        (vec![incompatible("B")], vec![]),
        (vec![], vec![incompatible("A")]),
    ] {
        let api = source(vec![build("A", 1, a)]);
        let mut files = vec![installed(build("B", 1, b), true)];
        assert!(solver(&api, &files)
            .solve("A", "")
            .unwrap_err()
            .contains("несовместимы"));
        files[0].enabled = false;
        assert!(solver(&api, &files).solve("A", "").is_ok());
    }
    let api = source(vec![
        build("A", 1, vec![dep("B"), dep("C")]),
        build("B", 1, vec![incompatible("C")]),
        build("C", 1, vec![]),
    ]);
    assert!(solver(&api, &[]).solve("A", "").is_err());
}

#[test]
fn incompatible_version_applies_to_that_version_only() {
    let d = Dependency {
        version_id: Some("B2".into()),
        ..incompatible("B")
    };
    let api = source(vec![build("A", 1, vec![d])]);
    for n in [1, 2] {
        let files = vec![installed(build("B", n, vec![]), true)];
        assert_eq!(solver(&api, &files).solve("A", "").is_ok(), n == 1);
    }
}

#[test]
fn installed_and_disabled_mods_keep_their_own_dependencies() {
    let api = source(vec![build("A", 1, vec![dep("B")]), build("C", 1, vec![])]);
    let mut files = vec![installed(build("B", 1, vec![dep("C")]), true)];
    assert_eq!(
        ids(&solver(&api, &files).solve("A", "").unwrap()),
        ["A1", "C1"]
    );
    files[0] = installed(files[0].version.clone(), false);
    let r = solver(&api, &files).solve("A", "").unwrap();
    assert_eq!(ids(&r), ["A1", "B1", "C1"]);
    assert_eq!(r.chosen[1].enable.as_deref(), Some("B1.jar.disabled"));
    assert!(r.chosen[1].replace.is_none());
}

#[test]
fn update_honors_reverse_pins_and_identifies_replacement() {
    let api = source(vec![build("A", 2, vec![]), build("A", 3, vec![])]);
    let mut files = vec![
        installed(build("A", 2, vec![]), true),
        installed(build("B", 1, vec![pin("A", "A2")]), true),
    ];
    assert!(solver(&api, &files)
        .solve("A", "A3")
        .unwrap_err()
        .contains("Мод B1"));
    assert!(solver(&api, &files)
        .solve("A", "")
        .unwrap()
        .chosen
        .is_empty());
    files[1].enabled = false;
    let r = solver(&api, &files).solve("A", "A3").unwrap();
    assert_eq!(ids(&r), ["A3"]);
    assert_eq!(r.chosen[0].replace.as_deref(), Some("A2.jar"));
    assert!(r.warnings[0].contains("2 → 3"));
    assert_eq!(r.chosen[0].file.filename, "A3.jar");
}

#[test]
fn accidental_downgrade_and_duplicates_are_rejected() {
    let api = source(vec![build("A", 1, vec![])]);
    let mut files = vec![installed(build("A", 2, vec![]), true)];
    assert!(solver(&api, &files)
        .solve("A", "")
        .unwrap_err()
        .contains("вручную"));
    assert!(solver(&api, &files).solve("A", "A1").is_ok());
    files.push(installed(build("A", 3, vec![]), true));
    assert!(solver(&api, &files)
        .solve("A", "A1")
        .unwrap_err()
        .contains("два файла"));
}

#[test]
fn release_before_beta_alpha_requires_manual_approval() {
    let r = build("A", 1, vec![]);
    let mut beta = build("A", 3, vec![]);
    beta.version_type = "beta".into();
    let mut alpha = build("A", 4, vec![]);
    alpha.version_type = "alpha".into();
    let api = source(vec![alpha.clone(), beta.clone(), r, build("A", 2, vec![])]);
    assert_eq!(ids(&solver(&api, &[]).solve("A", "").unwrap()), ["A2"]);
    let api = source(vec![alpha.clone(), beta]);
    assert_eq!(ids(&solver(&api, &[]).solve("A", "").unwrap()), ["A3"]);
    let api = source(vec![alpha, build("B", 1, vec![pin("A", "A4")])]);
    assert!(solver(&api, &[]).solve("A", "").is_err());
    assert!(solver(&api, &[]).solve("B", "").is_err());
    assert_eq!(ids(&solver(&api, &[]).solve("A", "A4").unwrap()), ["A4"]);
}

#[test]
fn exact_game_loader_and_jar_selection() {
    let mut wrong_loader = build("A", 2, vec![]);
    wrong_loader.loaders = vec!["neoforge".into()];
    let mut snapshot = build("A", 3, vec![]);
    snapshot.game_versions = vec!["23w18a".into()];
    let mut ambiguous = build("A", 4, vec![]);
    ambiguous.files[0].primary = false;
    ambiguous.files.push(ModFile {
        filename: "other.jar".into(),
        ..Default::default()
    });
    let mut zip = build("A", 5, vec![]);
    zip.files[0].filename = "test.zip".into();
    let mut source = build("A", 6, vec![]);
    source.files[0].filename = "test-sources.jar".into();
    let mut fabric = build("A", 1, vec![]);
    fabric.files.insert(
        0,
        ModFile {
            filename: "other.jar".into(),
            ..Default::default()
        },
    );
    let list = vec![wrong_loader, snapshot, ambiguous, zip, source, fabric];
    let candidates = sorted(list.clone(), "1.20.1", "fabric");
    assert_eq!(candidates.len(), 1);
    assert_eq!(primary(&candidates[0]).unwrap().filename, "A1.jar");
    assert_eq!(sorted(list.clone(), "23w18a", "fabric")[0].id, "A3");
    assert!(sorted(list.clone(), "1.20.1", "forge").is_empty());
    assert!(sorted(list.clone(), "1.20.1", "vanilla").is_empty());
    let api = Fake {
        versions: list,
        ..Default::default()
    };
    assert!(solver(&api, &[]).solve("A", "A2").is_err());
}

#[test]
fn automatic_repair_cannot_authorize_alpha_or_update_without_a_pin() {
    let mut alpha = build("A", 3, vec![]);
    alpha.version_type = "alpha".into();
    let api = source(vec![alpha, build("A", 2, vec![])]);
    let files = vec![installed(build("A", 1, vec![]), true)];
    assert!(solver(&api, &files).run("A", "A3", false).is_err());
    assert!(solver(&api, &files)
        .run("A", "", false)
        .unwrap()
        .chosen
        .is_empty());
    assert!(solver(&api, &files).run("A", "A3", true).is_ok());
}

#[test]
fn pinned_update_can_reuse_a_disabled_copy() {
    let api = source(vec![build("A", 1, vec![pin("B", "B2")])]);
    let files = vec![
        installed(build("B", 1, vec![]), true),
        installed(build("B", 2, vec![]), false),
    ];
    let plan = solver(&api, &files).solve("A", "").unwrap();
    assert_eq!(ids(&plan), ["A1", "B2"]);
    assert_eq!(plan.chosen[1].replace.as_deref(), Some("B1.jar"));
    assert_eq!(plan.chosen[1].enable.as_deref(), Some("B2.jar.disabled"));
    assert_eq!(*api.requests.borrow(), ["A"]);
}

#[test]
fn resource_bounds_reject_oversized_or_invalid_requests() {
    let api = source(vec![build(
        "A",
        1,
        (0..MAX_PROJECTS).map(|i| dep(&format!("dep{i}"))).collect(),
    )]);
    assert!(solver(&api, &[]).solve("../A", "").is_err());
    assert!(solver(&api, &[]).solve("A", "../pin").is_err());
    assert!(api.requests.borrow().is_empty());
    assert_eq!(solver(&api, &[]).solve("A", "").unwrap_err(), TOO_MANY);
    assert_eq!(*api.requests.borrow(), ["A"]);
}

#[test]
fn old_reverse_pin_is_removed_by_a_coordinated_update() {
    let api = source(vec![
        build("A", 2, vec![pin("B", "B2")]),
        build("B", 2, vec![pin("A", "A2")]),
    ]);
    let files = vec![
        installed(build("A", 1, vec![]), true),
        installed(build("B", 1, vec![pin("A", "A1")]), true),
    ];
    let plan = solver(&api, &files).solve("A", "A2").unwrap();
    assert_eq!(ids(&plan), ["A2", "B2"]);
    assert!(plan.chosen.iter().all(|c| c.replace.is_some()));
}

#[test]
fn reverse_pin_with_only_version_id_cannot_be_ignored() {
    let api = source(vec![build("A", 1, vec![]), build("A", 2, vec![])]);
    let only_id = Dependency {
        project_id: None,
        ..pin("A", "A1")
    };
    let files = vec![installed(build("B", 1, vec![only_id]), true)];
    assert!(solver(&api, &files)
        .solve("A", "A2")
        .unwrap_err()
        .contains("Конфликт"));
}

#[test]
fn numeric_release_title_still_identifies_parent() {
    let mut parent = build("A", 1, vec![dep("B")]);
    parent.name = "14.1.21+forge-1.20.1".into();
    parent.files[0].filename = "waystones-forge-1.20.1-14.1.21.jar".into();
    let api = source(vec![parent, build("B", 1, vec![])]);
    let plan = solver(&api, &[]).solve("A", "").unwrap();
    assert!(plan.chosen[1].reason.contains("waystones-forge"));
}

#[test]
fn batch_replaces_mutually_pinned_projects_together_without_root_network_requests() {
    let old = [
        installed(build("A", 1, vec![pin("B", "B1")]), true),
        installed(build("B", 1, vec![pin("A", "A1")]), true),
    ];
    let only_id = Dependency {
        project_id: None,
        ..pin("A", "A2")
    };
    let roots = [
        build("B", 2, vec![only_id, dep("D")]),
        build("A", 2, vec![pin("B", "B2"), dep("D")]),
    ];
    let catalog = source(vec![build("D", 1, vec![]), build("A", 5, vec![])]);
    let result = solver(&catalog, &old).batch(&roots).unwrap();
    assert_eq!(ids(&result), ["A2", "B2", "D1"]);
    assert_eq!(result.chosen[0].replace.as_deref(), Some("A1.jar"));
    assert_eq!(result.chosen[1].replace.as_deref(), Some("B1.jar"));
    assert!(result.warnings.is_empty());
    assert_eq!(result.chosen[2].reason, "Требуется для Мод A2, Мод B2");
    assert_eq!(*catalog.requests.borrow(), ["D"]);
}

#[test]
fn batch_does_not_replace_or_downgrade_unselected_active_dependency() {
    let catalog = Fake::default();
    let old = [
        installed(build("A", 1, vec![]), true),
        installed(build("B", 2, vec![]), true),
        installed(build("B", 1, vec![]), false),
        installed(build("B", 3, vec![]), false),
    ];
    for target in ["B1", "B3"] {
        let roots = [build("A", 2, vec![pin("B", target)])];
        let error = solver(&catalog, &old).batch(&roots).unwrap_err();
        assert!(
            error.contains("Мод B2") && error.contains(target),
            "{error}"
        );
    }
    let same = [build("A", 2, vec![dep("B")])];
    let plan = solver(&catalog, &old).batch(&same).unwrap();
    assert_eq!(ids(&plan), ["A2"]);
    assert!(catalog.requests.borrow().is_empty());
}

#[test]
fn batch_detects_different_pins_from_two_roots_and_reverse_only_pins() {
    let catalog = Fake::default();
    let only_id = Dependency {
        project_id: None,
        ..pin("A", "A1")
    };
    let mut old = [
        installed(build("A", 1, vec![]), true),
        installed(build("B", 1, vec![]), true),
        installed(build("C", 1, vec![only_id]), true),
    ];
    let roots = [build("A", 2, vec![]), build("B", 2, vec![])];
    let error = solver(&catalog, &old).batch(&roots).unwrap_err();
    for label in ["Мод C1", "Мод A2", "A1"] {
        assert!(error.contains(label), "{error}");
    }
    old[2].enabled = false;
    assert_eq!(
        ids(&solver(&catalog, &old).batch(&roots).unwrap()),
        ["A2", "B2"]
    );
    let roots = [
        build("A", 2, vec![pin("D", "D1")]),
        build("B", 2, vec![pin("D", "D2")]),
    ];
    let error = solver(&catalog, &old).batch(&roots).unwrap_err();
    for label in ["Мод A2", "Мод B2", "D1", "D2"] {
        assert!(error.contains(label), "{error}");
    }
    assert!(catalog.requests.borrow().is_empty());
}

#[test]
fn batch_checks_both_directions_against_new_and_unchanged_mods() {
    let catalog = Fake::default();
    for (a, b, c) in [
        (vec![incompatible("B")], vec![], vec![]),
        (vec![], vec![incompatible("A")], vec![]),
        (vec![incompatible("C")], vec![], vec![]),
        (
            vec![],
            vec![],
            vec![Dependency {
                version_id: Some("B2".into()),
                ..incompatible("B")
            }],
        ),
    ] {
        let old = [
            installed(build("A", 1, vec![]), true),
            installed(build("B", 1, vec![]), true),
            installed(build("C", 1, c), true),
        ];
        let roots = [build("A", 2, a), build("B", 2, b)];
        let error = solver(&catalog, &old).batch(&roots).unwrap_err();
        assert!(error.contains("несовместимы"), "{error}");
    }
    assert!(catalog.requests.borrow().is_empty());
}

#[test]
fn batch_discloses_enabling_disabled_dependency_and_beta_and_keeps_optional_out() {
    let catalog = Fake::default();
    let old = [
        installed(build("A", 1, vec![]), true),
        installed(build("B", 2, vec![]), false),
    ];
    let optional = Dependency {
        dependency_type: "optional".into(),
        ..dep("C")
    };
    let mut root = build("A", 2, vec![dep("B"), optional]);
    root.version_type = "beta".into();
    let plan = solver(&catalog, &old).batch(&[root]).unwrap();
    assert_eq!(ids(&plan), ["A2", "B2"]);
    assert!(plan.warnings.iter().any(|w| w.contains("beta")));
    assert_eq!(plan.warnings.len(), 1);
    assert_eq!(plan.chosen[1].enable.as_deref(), Some("B2.jar.disabled"));
    assert_eq!(plan.optional, ["Мод C для «Мод A2»"]);
    assert!(catalog.requests.borrow().is_empty());
}

#[test]
fn batch_rejects_stale_disabled_duplicate_or_mistargeted_roots() {
    let catalog = Fake::default();
    let old = [installed(build("A", 2, vec![]), true)];
    let valid = build("A", 3, vec![]);
    let attempt = |roots: &[Version]| solver(&catalog, &old).batch(roots);
    assert!(attempt(&[]).is_err());
    assert!(attempt(&[valid.clone(), valid.clone()]).is_err());
    assert!(attempt(&vec![valid.clone(); MAX_PROJECTS + 1]).is_err());
    let off = [installed(build("A", 2, vec![]), false)];
    assert!(solver(&catalog, &off)
        .batch(std::slice::from_ref(&valid))
        .is_err());
    let duplicate = [old[0].clone(), old[0].clone()];
    assert!(solver(&catalog, &duplicate)
        .batch(std::slice::from_ref(&valid))
        .is_err());
    for candidate in [
        build("A", 1, vec![]),
        build("A", 2, vec![]),
        build("B", 3, vec![]),
        Version {
            id: "A2".into(),
            ..valid.clone()
        },
        Version {
            date_published: "unknown".into(),
            ..valid.clone()
        },
        Version {
            date_published: "2026-03-02T01:00:00+02:00".into(),
            ..valid.clone()
        },
        Version {
            date_published: "2026-03-02T00:00:00.000Z".into(),
            ..valid.clone()
        },
        Version {
            version_type: "alpha".into(),
            ..valid.clone()
        },
        Version {
            loaders: vec!["forge".into()],
            ..valid.clone()
        },
        Version {
            game_versions: vec!["1.21".into()],
            ..valid.clone()
        },
    ] {
        assert!(attempt(&[candidate]).is_err());
    }
    assert!(catalog.requests.borrow().is_empty());
}

#[test]
fn batch_rejects_foreign_or_alpha_required_files() {
    let old = [installed(build("A", 1, vec![]), true)];
    let catalog = source(vec![Version {
        version_type: "alpha".into(),
        ..build("C", 2, vec![])
    }]);
    for target in [pin("B", "A2"), pin("B", "C2"), pin("C", "C2")] {
        assert!(solver(&catalog, &old)
            .batch(&[build("A", 2, vec![target])])
            .is_err());
    }
}

#[test]
fn update_check_and_catalog_order_use_the_same_date_even_with_different_utc_offsets() {
    let a = Version {
        date_published: "2026-03-02T01:00:00+02:00".into(),
        ..build("A", 1, vec![])
    };
    let b = Version {
        date_published: "2026-03-01T23:00:00.001Z".into(),
        ..build("A", 2, vec![])
    };
    assert!(newer(&b, &a));
    let list = sorted(vec![a.clone(), b.clone()], "1.20.1", "fabric");
    assert_eq!(list[0].id, b.id);
    let old = [installed(a, true)];
    let plan = solver(&Fake::default(), &old).batch(&[b]).unwrap();
    assert_eq!(ids(&plan), ["A2"]);
}

#[test]
fn batch_never_reuses_a_version_id_for_another_project() {
    let old = [
        installed(build("A", 1, vec![]), true),
        installed(build("B", 1, vec![]), true),
    ];
    let b = build("B", 2, vec![]);
    let fake = Fake::default();
    let attempt = |roots: &[Version]| solver(&fake, &old).batch(roots);
    let mislabeled = Version {
        id: "B1".into(),
        ..build("A", 2, vec![])
    };
    assert_eq!(attempt(&[mislabeled]).unwrap_err(), BAD_PIN);
    let duplicate = Version {
        id: b.id.clone(),
        ..build("A", 2, vec![])
    };
    assert_eq!(attempt(&[duplicate, b]).unwrap_err(), BAD_PIN);
    assert!(fake.requests.borrow().is_empty());
}

fn zip_release(id: &str, n: u8, deps: Vec<Dependency>) -> Version {
    let mut v = build(id, n, deps);
    v.loaders = vec!["minecraft".into()];
    v.files = vec![ModFile {
        filename: format!("{id}.zip"),
        url: format!("https://cdn.modrinth.com/data/{id}/versions/{id}{n}/{id}.zip"),
        sha512: "a".repeat(128),
        size: 11,
        primary: true,
    }];
    v
}

#[test]
fn cross_format_diamond_uses_late_pin_and_drops_orphaned_jar() {
    let input = source(vec![
        build("A", 1, vec![dep("Textures"), dep("B")]),
        build("B", 1, vec![pin("Textures", "Textures2")]),
        zip_release("Textures", 1, vec![dep("Old")]),
        zip_release("Textures", 2, vec![dep("A"), dep("New")]),
        build("Old", 1, vec![]),
        build("New", 1, vec![]),
    ]);
    let result = solver(&input, &[]).solve("A", "").unwrap();
    assert_eq!(ids(&result), vec!["A1", "B1", "New1"]);
    assert_eq!(result.graphics.len(), 1);
    assert_eq!(result.graphics[0].version.id, "Textures2");
    assert_eq!(result.graphics[0].file.filename, "Textures.zip");
}

#[test]
fn zip_dependency_must_match_owner_version_channel_and_conflicts() {
    let attempt = |row| {
        let input = source(vec![build("A", 1, vec![pin("Textures", "Textures1")]), row]);
        solver(&input, &[]).solve("A", "A1").unwrap_err()
    };
    let valid = zip_release("Textures", 1, vec![]);
    let mut row = valid.clone();
    row.version_type = "alpha".into();
    assert!(attempt(row).contains("альфа"));
    let mut row = valid.clone();
    row.game_versions = vec!["1.18".into()];
    assert!(attempt(row).contains(BAD_PIN));
    let mut row = valid.clone();
    row.files[0].url = "https://cdn.modrinth.com/data/Other/versions/Textures1/Textures.zip".into();
    assert!(attempt(row).contains(BAD_PIN));
    let mut row = valid.clone();
    row.files[0].sha512 = "x".repeat(128);
    assert!(attempt(row).contains(BAD_PIN));
    assert!(attempt(zip_release("Textures", 1, vec![incompatible("A")])).contains("несовместимы"));
    assert!(attempt(zip_release("Textures", 1, vec![pin("A", "A2")])).contains("верс"));
}

#[test]
fn cross_format_updates_use_exact_zip_and_do_not_stage_optional_archives() {
    let mut optional = dep("Optional");
    optional.dependency_type = "optional".into();
    let input = source(vec![
        zip_release("Textures", 1, vec![]),
        zip_release("Optional", 1, vec![]),
    ]);
    let installed = [installed(build("A", 1, vec![]), true)];
    let result = solver(&input, &installed)
        .batch(&[build("A", 2, vec![pin("Textures", "Textures1"), optional])])
        .unwrap();
    assert_eq!(ids(&result), vec!["A2"]);
    assert_eq!(result.graphics.len(), 1);
    assert_eq!(result.graphics[0].version.id, "Textures1");
    assert_eq!(result.optional.len(), 1);
}

#[test]
fn compatible_earlier_release_replaces_only_automatic_conflicts() {
    let bad = build("A", 2, vec![incompatible("B"), dep("Orphan")]);
    let good = build("A", 1, vec![dep("Required")]);
    let input = source(vec![
        good,
        bad,
        build("Orphan", 1, vec![]),
        build("Required", 1, vec![]),
    ]);
    let installed = [installed(build("B", 1, vec![]), true)];
    let chosen = solver(&input, &installed).solve("A", "").unwrap();
    assert_eq!(ids(&chosen), ["A1", "Required1"]);
    assert_eq!(
        input
            .requests
            .borrow()
            .iter()
            .filter(|s| s.as_str() == "A")
            .count(),
        1
    );
    assert!(solver(&input, &installed).solve("A", "A2").is_err());
}

#[test]
fn older_unpinned_child_fixes_reverse_conflict_while_preserving_root_pin() {
    let input = source(vec![
        build("A", 1, vec![dep("B")]),
        build("B", 2, vec![]),
        build("B", 1, vec![]),
    ]);
    let files = [installed(
        build(
            "C",
            1,
            vec![Dependency {
                version_id: Some("B2".into()),
                ..incompatible("B")
            }],
        ),
        true,
    )];
    assert_eq!(
        ids(&solver(&input, &files).solve("A", "A1").unwrap()),
        ["A1", "B1"]
    );
}

#[test]
fn fallback_keeps_valid_pins_and_does_not_auto_install_alpha() {
    let mut alpha = build("A", 1, vec![]);
    alpha.version_type = "alpha".into();
    let missing = build("A", 3, vec![dep("unavailable")]);
    let api = source(vec![missing.clone(), alpha.clone()]);
    assert!(solver(&api, &[]).solve("A", "").is_err());
    let input = source(vec![missing, alpha, build("A", 2, vec![])]);
    assert_eq!(ids(&solver(&input, &[]).solve("A", "").unwrap()), ["A2"]);
    assert!(solver(&input, &[]).solve("A", "A3").is_err());
    let graph = source(vec![
        build("A", 2, vec![pin("B", "B2"), dep("C")]),
        build("A", 1, vec![pin("B", "B1"), dep("C")]),
        build("B", 1, vec![]),
        build("B", 2, vec![]),
        build("C", 1, vec![pin("B", "B1")]),
    ]);
    assert_eq!(
        ids(&solver(&graph, &[]).solve("A", "").unwrap()),
        ["A1", "B1", "C1"]
    );
}

#[test]
fn automatic_ancestor_can_change_a_pin_without_overriding_it() {
    for loader in ["fabric", "forge", "neoforge"] {
        let mut versions = vec![
            build("A", 2, vec![pin("B", "B2")]),
            build("A", 1, vec![pin("B", "B1")]),
            build("B", 2, vec![dep("D")]),
            build("B", 1, vec![]),
            build("D", 1, vec![dep("WrongLoader")]),
        ];
        for v in &mut versions {
            v.loaders = vec![loader.into()];
        }
        let mut wrong = build("WrongLoader", 1, vec![]);
        wrong.loaders = vec!["quilt".into()];
        versions.push(wrong);
        let input = source(versions);
        let make = || Solver::new(&input, "1.20.1", loader, &[]);
        let selected = make().solve("A", "").unwrap();
        assert_eq!(ids(&selected), ["A1", "B1"]);
        assert!(make().solve("A", "A2").is_err());
    }
}

#[test]
fn branch_failure_can_return_to_latest_child_with_another_parent() {
    // A2 rejects B2. Switching B to B1 fails too, but A1 needs B2.
    let input = source(vec![
        build("A", 2, vec![dep("B"), incompatible("B")]),
        build("A", 1, vec![dep("B")]),
        build("B", 2, vec![]),
        build("B", 1, vec![dep("Missing")]),
    ]);
    let result = solver(&input, &[]).solve("A", "").unwrap();
    assert_eq!(ids(&result), ["A1", "B2"]);
    assert_eq!(*input.requests.borrow(), ["A", "B", "Missing"]);
}

#[test]
fn reverse_incompatibility_of_pinned_child_backtracks_to_automatic_parent() {
    let input = source(vec![
        build(
            "A",
            2,
            vec![Dependency {
                project_id: None,
                ..pin("B", "B2")
            }],
        ),
        build("A", 1, vec![pin("B", "B1")]),
        build("B", 2, vec![]),
        build("B", 1, vec![]),
    ]);
    let files = [installed(
        build(
            "C",
            1,
            vec![Dependency {
                version_id: Some("B2".into()),
                ..incompatible("B")
            }],
        ),
        true,
    )];
    let result = solver(&input, &files).solve("A", "").unwrap();
    assert_eq!(ids(&result), ["A1", "B1"]);
    assert!(solver(&input, &files).solve("A", "A2").is_err());
}

#[test]
fn incompatible_inactive_library_can_be_skipped_without_replacing_active_files() {
    let input = source(vec![
        build("A", 1, vec![dep("B")]),
        build("B", 3, vec![incompatible("C")]),
        build("B", 2, vec![]),
    ]);
    let mut files = vec![
        installed(build("C", 1, vec![]), true),
        installed(input.versions[1].clone(), false),
    ];
    let r = solver(&input, &files).solve("A", "A1").unwrap();
    assert_eq!(ids(&r), ["A1", "B2"]);
    assert!(r
        .chosen
        .iter()
        .all(|c| c.replace.is_none() && c.enable.is_none()));
    files.push(installed(input.versions[2].clone(), false));
    input.requests.borrow_mut().clear();
    let r = solver(&input, &files).solve("A", "A1").unwrap();
    assert_eq!(ids(&r), ["A1", "B2"]);
    assert_eq!(r.chosen[1].enable.as_deref(), Some("B2.jar.disabled"));
    assert_eq!(*input.requests.borrow(), ["A1"]);
    files[1].enabled = true;
    assert!(solver(&input, &files).solve("A", "A1").is_err());
}

#[test]
fn alpha_update_permission_is_bound_to_the_batch_and_jar_dependencies() {
    let active = [installed(build("A", 1, vec![]), true)];
    let alpha = Version {
        version_type: "alpha".into(),
        ..build("B", 2, vec![])
    };
    let catalog = source(vec![alpha]);
    for edge in [pin("B", "B2"), dep("B")] {
        let root = build("A", 2, vec![edge]);
        for channel in [Channel::Release, Channel::Beta, Channel::Alpha] {
            let mut s = solver(&catalog, &active);
            s.update_channel = Some(channel);
            let resolved = s.batch(std::slice::from_ref(&root));
            if channel == Channel::Alpha {
                assert_eq!(ids(&resolved.unwrap()), ["A2", "B2"]);
            } else {
                assert!(resolved.is_err());
            }
        }
        assert!(solver(&catalog, &active).batch(&[root]).is_err());
    }
}

#[test]
fn d8_active_copies_must_all_be_verified_and_satisfy_the_pin_without_replacement() {
    let api = source(vec![
        build("App", 1, vec![pin("Lib", "Lib1")]),
        build("New", 1, vec![pin("Lib", "Lib2")]),
    ]);
    let mut lib = installed(build("Lib", 1, vec![]), true);
    lib.verified_primary = true;
    lib.version.files[0].sha512 = "a".repeat(128);
    lib.version.files[0].size = 99;
    let mut second = lib.clone();
    second.file = "copy.jar".into();
    let mut files = vec![lib, second, installed(build("Lib", 2, vec![]), false)];
    let plan = solver(&api, &files).solve("App", "App1").unwrap();
    assert_eq!(ids(&plan), ["App1"]);
    assert!(plan.chosen[0].replace.is_none() && plan.chosen[0].enable.is_none());
    assert!(solver(&api, &files).solve("New", "New1").is_err());
    files[1].verified_primary = false;
    assert!(solver(&api, &files).solve("App", "App1").is_err());
    files[1].verified_primary = true;
    files[1].version.files[0].sha512 = "b".repeat(128);
    assert!(solver(&api, &files).solve("App", "App1").is_err());
    files[1].version.files[0].sha512 = "a".repeat(128);
    files[1].version.id = "Lib2".into();
    assert!(solver(&api, &files).solve("App", "App1").is_err());
}
