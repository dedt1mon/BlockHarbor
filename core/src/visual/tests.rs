use super::*;
use crate::{manager::Manager, profiles};
use std::fs;
use std::io::Write;
use zip::{write::SimpleFileOptions, ZipWriter};

const DEMO: &[u8] = include_bytes!("../../../docs/BlockHarbor-Menu-1.21.1.zip");
const NAME: &str = "Главное меню 雪.zip";

pub(super) fn fixture(test: impl FnOnce(&Manager, Work<'_>)) {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("Мои игры").join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let id = m
        .library(Some(profiles::Op::Create {
            optimize: true,
            name: "Тест графики".into(),
            version: "1.21.1".into(),
            loader: "vanilla".into(),
            loader_version: None,
        }))
        .unwrap()
        .active;
    let p = profiles::get(&data, &id).unwrap();
    let root = data.join("instances").join(&id);
    test(
        &m,
        Work {
            history: Default::default(),
            data: &data,
            root: &root,
            p: &p,
            mode: NetworkMode::Auto,
            stop: Arc::new(AtomicBool::new(false)),
            stage: &|_, _, _| {},
        },
    )
}
fn op(v: Value) -> Op {
    serde_json::from_value(v).unwrap()
}
fn cmd(kind: &str, action: &str) -> Value {
    json!({"action":action,"kind":kind})
}
fn edit(mode: &str, row: &Value) -> Value {
    json!({"action":"edit","mode":mode,"kind":"resource","files":[{"file":row["file"],"sha512":row["sha512"]}]})
}
fn confirm(kind: &str, preview: &Value) -> Value {
    json!({"action":"confirm","kind":kind,"token":preview["token"]})
}
fn simple_shader(path: &Path) {
    let mut z = ZipWriter::new(fs::File::create(path).unwrap());
    z.start_file("shaders/final.fsh", SimpleFileOptions::default())
        .unwrap();
    z.write_all(b"void main(){}").unwrap();
    z.finish().unwrap();
}

#[test]
fn local_vanilla_demo_confirm_enable_disable_delete_and_undo_preserve_selection() {
    fixture(|m, w| {
        let _offline = crate::mods::api::fixture::offline();
        let path = w.data.join(NAME);
        fs::write(&path, DEMO).unwrap();
        let options = w.root.join("options.txt");
        let body = format!("resourcePacks:[\"vanilla\",\"file/{NAME}\"]\r\nfov:0.25\r\n");
        fs::write(&options, &body).unwrap();
        let live = w.root.join("resourcepacks").join(NAME);
        let mut pending = None;
        let v = plan::local(&w, Kind::Resource, &path, &mut pending).unwrap();
        assert_eq!(v["format"], "34");
        assert!(v["description"].as_str().unwrap().contains("Dev 08"));
        assert!(!live.exists() && !v.to_string().contains(&w.data.display().to_string()));
        assert!(w.execute(op(confirm("shader", &v)), &mut pending).is_err());
        w.execute(op(confirm("resource", &v)), &mut pending)
            .unwrap();
        assert!(w
            .execute(op(confirm("resource", &v)), &mut pending)
            .is_err());
        assert_eq!(fs::read(&live).unwrap(), DEMO);
        let api = |v| m.visual(&w.p.id, op(v));
        let list = || api(cmd("resource", "list")).unwrap();
        let first = list();
        let row = &first["items"][0];
        assert_eq!(row["selected"], true);
        let extra = plan::local(&w, Kind::Resource, &path, &mut None).unwrap();
        assert_eq!(extra["changes"][0]["file"], "Главное меню 雪 (1).zip");
        let off = api(edit("disable", row)).unwrap();
        assert!(live.exists());
        api(confirm("resource", &off)).unwrap();
        assert!(!live.exists());
        let disabled = &list()["items"][0];
        assert_eq!(disabled["enabled"], false);
        assert_eq!(disabled["file"], format!("{NAME}.disabled"));
        let on = api(edit("enable", disabled)).unwrap();
        api(confirm("resource", &on)).unwrap();
        assert_eq!(fs::read(&live).unwrap(), DEMO);
        let del = api(edit("remove", row)).unwrap();
        api(confirm("resource", &del)).unwrap();
        assert!(list()["items"].as_array().unwrap().is_empty());
        api(cmd("resource", "undo")).unwrap();
        assert_eq!(fs::read(&live).unwrap(), DEMO);
        assert_eq!(fs::read_to_string(options).unwrap(), body);
        assert_eq!(fs::read(path).unwrap(), DEMO);
    });
}

#[test]
fn wrong_kind_stale_source_tampered_staging_and_discard_never_publish() {
    fixture(|_, w| {
        let _offline = crate::mods::api::fixture::offline();
        let path = w.data.join(NAME);
        fs::write(&path, DEMO).unwrap();
        let mut slot = None;
        assert!(plan::local(&w, Kind::Shader, &path, &mut slot).is_err());
        let v = plan::local(&w, Kind::Resource, &path, &mut slot).unwrap();
        let staged = w.root.join(".bh/visual-preview");
        fs::write(&path, b"changed").unwrap();
        assert!(w.execute(op(confirm("resource", &v)), &mut slot).is_err());
        assert_eq!(fs::read_dir(&staged).unwrap().count(), 0);
        fs::write(&path, DEMO).unwrap();
        let v = plan::local(&w, Kind::Resource, &path, &mut slot).unwrap();
        let dir = fs::read_dir(&staged)
            .unwrap()
            .next()
            .unwrap()
            .unwrap()
            .path();
        let file = fs::read_dir(dir).unwrap().next().unwrap().unwrap().path();
        fs::write(file, b"bad").unwrap();
        assert!(w.execute(op(confirm("resource", &v)), &mut slot).is_err());
        let v = plan::local(&w, Kind::Resource, &path, &mut slot).unwrap();
        w.execute(
            op(json!({"action":"discard","kind":"resource","token":v["token"]})),
            &mut slot,
        )
        .unwrap();
        assert!(w.execute(op(confirm("resource", &v)), &mut slot).is_err());
        assert_eq!(fs::read_dir(&staged).unwrap().count(), 0);
        assert!(!w.root.join("resourcepacks").join(NAME).exists());
        w.stop.store(true, Ordering::Release);
        assert!(plan::local(&w, Kind::Resource, &path, &mut slot).is_err());
    });
}

#[test]
fn shader_provider_hint_no_mod_install_and_isolated_undo() {
    fixture(|m, w| {
        let _offline = crate::mods::api::fixture::offline();
        let path = w.data.join("Солнце.ZIP");
        simple_shader(&path);
        let mut slot = None;
        assert!(plan::local(&w, Kind::Resource, &path, &mut slot).is_err());
        let v = plan::local(&w, Kind::Shader, &path, &mut slot).unwrap();
        assert!(v["warnings"].to_string().contains("Iris"));
        w.execute(op(confirm("shader", &v)), &mut slot).unwrap();
        let live = w.root.join("shaderpacks/Солнце.zip");
        assert!(live.is_file());
        assert!(
            !w.root.join("mods").exists()
                || fs::read_dir(w.root.join("mods")).unwrap().count() == 0
        );
        let api = |v| m.visual(&w.p.id, op(v));
        assert_eq!(api(cmd("resource", "list")).unwrap()["canUndo"], false);
        assert!(api(cmd("resource", "undo")).is_err());
        assert!(live.is_file());
        api(cmd("shader", "undo")).unwrap();
        assert!(!live.exists());
        assert!(path.exists());
    });
}

#[test]
fn stale_bulk_plan_protects_every_original_and_conflicting_names() {
    fixture(|m, w| {
        let _offline = crate::mods::api::fixture::offline();
        let live = w.root.join("resourcepacks");
        let a = live.join("А.zip");
        let b = live.join("Б.zip");
        fs::create_dir_all(&live).unwrap();
        fs::write(&a, DEMO).unwrap();
        fs::write(&b, DEMO).unwrap();
        let api = |v| m.visual(&w.p.id, op(v));
        let list = api(cmd("resource", "list")).unwrap();
        let rows = list["items"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| json!({"file":r["file"],"sha512":r["sha512"]}))
            .collect::<Vec<_>>();
        let request = json!({"action":"edit","mode":"disable","kind":"resource","files":rows});
        let v = api(request.clone()).unwrap();
        assert_eq!(v["changes"].as_array().unwrap().len(), 2);
        fs::write(&b, b"replaced").unwrap();
        assert!(api(confirm("resource", &v)).is_err());
        assert_eq!(fs::read(a).unwrap(), DEMO);
        assert_eq!(fs::read(&b).unwrap(), b"replaced");
        assert!(api(request).is_err());
        let path = w.data.join("Б.zip");
        fs::write(&path, DEMO).unwrap();
        let copy = plan::local(&w, Kind::Resource, &path, &mut None).unwrap();
        assert_eq!(copy["changes"][0]["file"], "Б (1).zip");
        fs::write(live.join("broken.zip.disabled"), b"bad zip").unwrap();
        let current = api(cmd("resource", "list")).unwrap();
        let broken = current["items"]
            .as_array()
            .unwrap()
            .iter()
            .find(|r| r["file"] == "broken.zip.disabled")
            .unwrap();
        assert!(api(edit("enable", broken)).is_err());
        let v = api(edit("remove", broken)).unwrap();
        api(confirm("resource", &v)).unwrap();
        assert!(!live.join("broken.zip.disabled").exists());
    });
}

#[test]
fn webview_cannot_supply_native_paths_domains_or_implicit_categories() {
    for v in [
        json!({"action":"local"}),
        json!({"action":"folder","kind":"../mods"}),
        json!({"action":"local","kind":"resource","path":"c:/bad.zip"}),
        json!({"action":"plan","kind":"shader","project":"abc","url":"https://example.org/a.zip"}),
        json!({"action":"edit","kind":"resource","mode":"remove","files":[{"file":"a.zip"}]}),
        json!({"action":"confirm","kind":"shader","token":"t","file":"a.zip"}),
    ] {
        assert!(serde_json::from_value::<Op>(v).is_err());
    }
}

#[test]
#[ignore = "Live Modrinth metadata, ZIP and SHA-512 verification, no game launch"]
fn live_visual_catalog_allows_old_versions_and_rejects_disabled_repeat() {
    fixture(|m, w| {
        let api = |v| m.visual(&w.p.id, op(v));
        let get = |version: &str| {
            api(json!({"action":"plan","kind":"resource","project":"6SLU7tS5","version":version}))
                .unwrap()
        };
        let list = || api(cmd("resource", "list")).unwrap();
        let first = get("KW0bu9nm");
        assert!(list()["items"].as_array().unwrap().is_empty());
        api(confirm("resource", &first)).unwrap();
        let original = &list()["items"][0];
        assert!(original["icon"].is_string() && original["version"].is_string());
        assert_eq!(original["project"], "6SLU7tS5");
        let repeat = || api(json!({"action":"plan","kind":"resource","project":"6SLU7tS5","version":"KW0bu9nm"}));
        assert_eq!(repeat().unwrap_err(), crate::mods::CATALOG_INSTALLED);
        assert_eq!(list()["items"].as_array().unwrap().len(), 1);
        let older = get("fs8V82bG");
        assert_eq!(older["changes"].as_array().unwrap().len(), 1);
        api(confirm("resource", &older)).unwrap();
        assert_eq!(list()["items"].as_array().unwrap().len(), 2);
        api(cmd("resource", "undo")).unwrap();
        assert_eq!(list()["items"].as_array().unwrap().len(), 1);
        let disable = api(edit("disable", original)).unwrap();
        api(confirm("resource", &disable)).unwrap();
        assert_eq!(repeat().unwrap_err(), crate::mods::CATALOG_INSTALLED);
        let rows = list();
        let items = rows["items"].as_array().unwrap();
        assert_eq!(items.len(), 1);
        assert_eq!(items.iter().filter(|item| item["enabled"] == false).count(), 1);
        assert!(items.iter().all(|i| i["sha512"] == original["sha512"]));
        let shader =
            api(json!({"action":"plan","kind":"shader","project":"izsIPI7a","version":"lmC9ppNR"}))
                .unwrap();
        api(confirm("shader", &shader)).unwrap();
        assert_eq!(
            api(cmd("shader", "list")).unwrap()["items"][0]["project"],
            "izsIPI7a"
        );
        api(cmd("shader", "undo")).unwrap();
        assert_eq!(list()["items"][0]["sha512"], original["sha512"]);
    })
}

#[test]
fn abandoned_previews_only_clean_generated_zip_and_preserve_unrecognized_files() {
    fixture(|_, w| {
        let base = w.root.join(".bh/visual-preview");
        let slot = base.join("1".repeat(32));
        fs::create_dir_all(&slot).unwrap();
        let stale = slot.join(format!("{}.zip", "a".repeat(32)));
        fs::write(&stale, DEMO).unwrap();
        let personal = slot.join(NAME);
        fs::write(&personal, b"keep").unwrap();
        clean_previews(w.root);
        assert!(!stale.exists());
        assert_eq!(fs::read(personal).unwrap(), b"keep");
        clean_previews(w.root);
        assert!(slot.exists());
    });
}

#[test]
fn profile_change_invalidates_confirmation_even_when_reselected() {
    fixture(|m, w| {
        let file = w.root.join("resourcepacks").join(NAME);
        fs::create_dir_all(file.parent().unwrap()).unwrap();
        fs::write(&file, DEMO).unwrap();
        let row = &m.visual(&w.p.id, op(cmd("resource", "list"))).unwrap()["items"][0];
        let pending = m.visual(&w.p.id, op(edit("remove", row))).unwrap();
        let id = m
            .library(Some(profiles::Op::Create {
                optimize: true,
                name: "Другая сборка".into(),
                version: "1.21.1".into(),
                loader: "vanilla".into(),
                loader_version: None,
            }))
            .unwrap()
            .active;
        assert!(m.visual(&id, op(confirm("resource", &pending))).is_err());
        m.library(Some(profiles::Op::Select { id: w.p.id.clone() }))
            .unwrap();
        assert!(m
            .visual(&w.p.id, op(confirm("resource", &pending)))
            .is_err());
        assert_eq!(fs::read(file).unwrap(), DEMO);
    })
}

#[test]
fn batch_undo_restores_exact_zip_bytes_and_survives_reload() {
    let temp = tempfile::tempdir().unwrap();
    let data = temp.path().join("BlockHarbor-4");
    let m = Manager::open(data.clone()).unwrap();
    let id = m.library(None).unwrap().active;
    let dir = data.join("instances").join(&id).join("resourcepacks");
    fs::create_dir_all(&dir).unwrap();
    for file in ["Юг.zip", "Север.zip"] {
        fs::write(dir.join(file), DEMO).unwrap()
    }
    let rows = m.visual(&id, op(cmd("resource", "list"))).unwrap();
    let files = rows["items"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| json!({"file":r["file"],"sha512":r["sha512"]}))
        .collect::<Vec<_>>();
    let v = m
        .visual(
            &id,
            op(json!({"action":"edit","mode":"remove","kind":"resource","files":files})),
        )
        .unwrap();
    m.visual(&id, op(confirm("resource", &v))).unwrap();
    assert_eq!(fs::read_dir(&dir).unwrap().count(), 0);
    drop(m);
    let next = Manager::open(data).unwrap();
    assert!(next.visual(&id, op(cmd("shader", "undo"))).is_err());
    next.visual(&id, op(cmd("resource", "undo"))).unwrap();
    for file in ["Юг.zip", "Север.zip"] {
        assert_eq!(fs::read(dir.join(file)).unwrap(), DEMO)
    }
}

#[test]
fn selected_local_zip_matches_by_content_and_pulls_transitive_mod_and_shader() {
    use crate::mods::api::fixture as test;
    let _offline = test::offline();
    fixture(|_, w| {
        let mut p = w.p.clone();
        p.loader = "fabric".into();
        let w = Work { p: &p, ..w };
        let selected = w.data.join("Переименованный ресурс.zip");
        fs::write(
            &selected,
            test::seed(w.data, "Resource", "minecraft", &["Addon"]),
        )
        .unwrap();
        test::seed(w.data, "Addon", "fabric", &["Shade", "Resource"]);
        test::seed(w.data, "Shade", "iris", &["Base"]);
        test::seed(w.data, "Base", "fabric", &[]);
        let mut slot = None;
        let view = plan::local(&w, Kind::Resource, &selected, &mut slot).unwrap();
        let paths = [
            "resourcepacks/Переименованный ресурс.zip",
            "mods/Addon.jar",
            "shaderpacks/Shade.zip",
            "mods/Base.jar",
        ];
        for path in &paths {
            assert!(!w.root.join(path).exists());
        }
        w.execute(op(confirm("resource", &view)), &mut slot)
            .unwrap();
        for path in &paths {
            assert!(w.root.join(path).exists(), "{path}");
        }
        assert_eq!(
            fs::read(w.root.join(paths[0])).unwrap(),
            fs::read(selected).unwrap()
        );
    })
}

#[test]
fn shader_and_resource_zip_collisions_are_scoped_and_undo_preserves_originals() {
    fixture(|_, w| {
        let _offline = crate::mods::api::fixture::offline();
        for kind in [Kind::Resource, Kind::Shader] {
            let folder = w.root.join(kind.dir());
            fs::create_dir_all(&folder).unwrap();
            let original = folder.join("ВОЛНА.ZIP");
            let disabled = folder.join("Волна (2).zip.disabled");
            fs::write(&original, b"keep enabled").unwrap();
            fs::write(&disabled, b"keep disabled").unwrap();
            let src = w.data.join("Волна.zip");
            if kind == Kind::Resource {
                fs::write(&src, DEMO).unwrap();
            } else {
                simple_shader(&src);
            }
            let mut slot = None;
            let preview = plan::local(&w, kind, &src, &mut slot).unwrap();
            assert_eq!(preview["changes"][0]["file"], "Волна (1).zip");
            let dest = folder.join("Волна (1).zip");
            fs::write(&dest, b"late").unwrap();
            assert!(
                Pending::confirm(&w, kind, &mut slot, preview["token"].as_str().unwrap()).is_err()
            );
            assert_eq!(fs::read(&dest).unwrap(), b"late");
            let preview = plan::local(&w, kind, &src, &mut slot).unwrap();
            Pending::confirm(&w, kind, &mut slot, preview["token"].as_str().unwrap()).unwrap();
            let added = folder.join("Волна (3).zip");
            assert_eq!(fs::read(&added).unwrap(), fs::read(&src).unwrap());
            journal::undo(w.root, kind).unwrap();
            assert!(!added.exists());
            assert_eq!(fs::read(&original).unwrap(), b"keep enabled");
            assert_eq!(fs::read(&disabled).unwrap(), b"keep disabled");
            assert_eq!(fs::read(&dest).unwrap(), b"late");
        }
    });
}

#[test]
fn unknown_zip_is_not_a_catalog_error_and_a_changed_loader_pin_expires_the_plan() {
    let _offline = crate::mods::api::fixture::offline();
    fixture(|_, work| {
        let src = work.data.join(NAME);
        fs::write(&src, DEMO).unwrap();
        let mut profile = work.p.clone();
        profile.loader = "fabric".into();
        let pinned = crate::profiles::Profile {
            loader_version: Some("0.16.9".into()),
            ..profile.clone()
        };
        let w = Work { p: &profile, ..work };
        let mut pending = None;
        let preview = plan::local(&w, Kind::Resource, &src, &mut pending).unwrap();
        assert!(preview["warnings"].as_array().unwrap().iter().all(|message| {
            let text = message.as_str().unwrap();
            !text.contains("Modrinth") && !text.contains("зависимости выбранного ZIP")
        }));
        let changed = Work { p: &pinned, ..w };
        assert!(changed.execute(op(confirm("resource", &preview)), &mut pending).is_err());
        assert!(!changed.root.join("resourcepacks").join(NAME).exists());
        assert_eq!(fs::read(src).unwrap(), DEMO);
    });
}

#[test]
fn visual_versions_return_exact_file_digest_and_size_no_urls() {
    use sha2::{Digest, Sha512};
    let _offline = crate::mods::api::fixture::offline();
    fixture(|_, w| {
        for (kind,project,loader) in [(Kind::Shader,"Shade","iris"),
                                     (Kind::Resource,"TestResource","minecraft")] {
            let body = crate::mods::api::fixture::seed(w.data, project, loader, &[]);
            let result = w.browse(Op::Versions { kind, project:project.into() }).unwrap();
            assert_eq!(result["versions"][0]["sha512"], hex::encode(Sha512::digest(&body)));
            assert_eq!(result["versions"][0]["size"], body.len() as u64);
            assert!(!result.to_string().contains("https://"));
        }
    });
}

#[test]
fn identical_manual_graphics_copies_keep_disabled_original_and_have_independent_undo() {
    let _offline = crate::mods::api::fixture::offline();
    fixture(|_, w| {
        for kind in [Kind::Shader, Kind::Resource] {
            let source = w.data.join("Море.zip");
            if kind == Kind::Shader {
                simple_shader(&source);
            } else {
                fs::write(&source, DEMO).unwrap();
            }
            let bytes = fs::read(&source).unwrap();
            let dir = w.root.join(kind.dir());
            fs::create_dir_all(&dir).unwrap();
            let original = dir.join("МОРЕ.ZIP.disabled");
            fs::write(&original, &bytes).unwrap();
            let mut slot = None;
            for n in 1..=3 {
                let view = plan::local(&w, kind, &source, &mut slot).unwrap();
                let file = format!("Море ({n}).zip");
                assert_eq!(view["changes"][0]["file"], file);
                assert_eq!(view["changes"].as_array().unwrap().len(), 1);
                Pending::confirm(&w, kind, &mut slot, view["token"].as_str().unwrap()).unwrap();
                assert_eq!(fs::read(dir.join(&file)).unwrap(), bytes);
                assert_eq!(fs::read(&original).unwrap(), bytes);
            }
            journal::undo(w.root, kind).unwrap();
            assert!(!dir.join("Море (3).zip").exists());
            for file in ["Море (1).zip", "Море (2).zip", "МОРЕ.ZIP.disabled"] {
                assert_eq!(fs::read(dir.join(file)).unwrap(), bytes);
            }
        }
    });
}

#[test]
fn d9_catalog_checks_disabled_and_active_archives_before_installing_dependencies() {
    use crate::mods::api::fixture as test;
    let _offline = test::offline();
    fixture(|_, w| {
        for (kind, loader, id, dep) in [
            (Kind::Resource, "minecraft", "Rain", "RainBase"),
            (Kind::Shader, "iris", "Cloud", "CloudBase"),
        ] {
            let main = test::seed(w.data, id, loader, &[dep]);
            let base = test::seed(w.data, dep, loader, &[]);
            let dir = w.root.join(kind.dir());
            fs::create_dir_all(&dir).unwrap();
            let disabled = dir.join(format!("{id}.zip.disabled"));
            fs::write(&disabled, &main).unwrap();
            let mut slot = None;
            let version = format!("{id}1");
            let request = |slot: &mut Option<Pending>| plan::catalog(&w, kind, id, &version, slot);
            assert_eq!(request(&mut slot).unwrap_err(), crate::mods::CATALOG_INSTALLED);
            assert_eq!(fs::read(&disabled).unwrap(), main);
            assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
            fs::remove_file(&disabled).unwrap();
            let view = request(&mut slot).unwrap();
            Pending::confirm(&w, kind, &mut slot, view["token"].as_str().unwrap()).unwrap();
            assert_eq!(fs::read(dir.join(format!("{id}.zip"))).unwrap(), main);
            assert_eq!(fs::read(dir.join(format!("{dep}.zip"))).unwrap(), base);
            assert_eq!(request(&mut slot).unwrap_err(), crate::mods::CATALOG_INSTALLED);
            assert_eq!(fs::read_dir(&dir).unwrap().count(), 2);
        }
    });
}
