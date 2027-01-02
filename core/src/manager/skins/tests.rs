use super::*;
use std::fs;
use std::sync::Arc;
use tempfile::{tempdir, TempDir};
fn game() -> (TempDir, Arc<Manager>) {
    let temp = tempdir().unwrap();
    let m = Manager::open(temp.path().join("BlockHarbor-4")).unwrap();
    m.preferences("HarborFox".into(), 2048).unwrap();
    (temp, m)
}
fn call(m: &Manager, v: Value) -> Result<Value> {
    let mut result=m.skins(serde_json::from_value(v).map_err(|e| e.to_string())?)?;
    // This notification cursor resets on restart. Compare all persisted
    // fields exactly, validating the per-process cursor separately.
    if let Some(obj)=result.as_object_mut() {
        if let Some(rev)=obj.remove("wardrobeRevision") {
            assert_eq!(rev.as_u64(),Some(m.wardrobe_revision()));
        }
    }
    Ok(result)
}
fn status(m: &Manager) -> Value {
    call(m, json!({"action":"status"})).unwrap()
}
fn image(height: u32, seed: u8) -> Vec<u8> {
    let mut buffer = vec![];
    let mut encoder = png::Encoder::new(&mut buffer, 64, height);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    let mut writer = encoder.write_header().unwrap();
    writer
        .write_image_data(&[seed, 157, 191, 255].repeat(64 * height as usize))
        .unwrap();
    drop(writer);
    bh_skin::normalize(&buffer).unwrap()
}
fn add(m: &Manager) -> (String, String) {
    let key = status(m)["account"].as_str().unwrap().to_string();
    let item=call(m,json!({"action":"add","account":key,"name":"Море","png":STANDARD.encode(image(64,27)),"model":"slim"})).unwrap();
    assert!(item["active"].is_null());
    let id = item["items"][0]["id"].as_str().unwrap().to_string();
    call(m, json!({"action":"select","account":key,"id":id})).unwrap();
    (key, id)
}
#[test]
fn active_persists_and_room_payload_belongs_to_one_local_uuid() {
    let (_temp, m) = game();
    let data = m.data.clone();
    let (a, id) = add(&m);
    assert!(status(&m).get("send").is_none());
    assert_eq!(m.room_skins(&room_profile()).0["skin"]["model"], "slim");
    assert!(call(
        &m,
        json!({"action":"privacy","account":a,"send":true,"receive":false,"consent":false})
    )
    .is_err());
    let mut w = m.wardrobe(Some(&a)).unwrap();
    assert!(w.sharing()["skin"].is_null());
    w.exchange_in_room();
    let sent = w.sharing();
    assert_eq!(sent["skin"]["model"], "slim");
    assert_eq!(sent["skin"]["png"], STANDARD.encode(image(64, 27)));
    for secret in [
        a.as_str(),
        &id,
        "Море",
        "BlockHarbor-4",
        "uuid",
        "accessToken",
    ] {
        assert!(!sent.to_string().contains(secret));
    }
    drop(m);
    let m = Manager::open(data).unwrap();
    assert_eq!(status(&m)["active"], id);
    assert_eq!(m.room_skins(&room_profile()).0["skin"]["png"], STANDARD.encode(image(64,27)));
    m.preferences("Skipper".into(), 2048).unwrap();
    let other = status(&m);
    assert_ne!(other["account"], a);
    assert!(other.get("send").is_none());
    assert_eq!(other["items"], json!([]));
    assert!(call(&m, json!({"action":"delete","account":a,"id":id})).is_err());
    m.preferences("HarborFox".into(), 3072).unwrap();
    assert_eq!(status(&m)["active"], id);
}
#[test]
fn edit_revoke_and_delete_do_not_publish_inactive_skins() {
    let (_temp, m) = game();
    let (a, id) = add(&m);
    let edited = call(
        &m,
        json!({"action":"edit","account":a,"id":id,"name":"Синий","model":"classic"}),
    )
    .unwrap();
    assert_eq!(edited["items"][0]["name"], "Синий");
    assert_eq!(
        m.room_skins(&room_profile()).0["skin"]["model"],
        "classic"
    );
    let cloned = call(&m,json!({"action":"add","account":a,"name":"Дубль","model":"classic","png":STANDARD.encode(image(64,27))})).unwrap();
    let another=cloned["items"][0]["id"].clone();
    assert_ne!(another,cloned["items"][1]["id"]);
    call(&m,json!({"action":"delete","account":a,"id":another})).unwrap();
    let clear = call(&m, json!({"action":"select","account":a,"id":null})).unwrap();
    assert!(clear["active"].is_null());
    assert!(m.room_skins(&room_profile()).0["skin"].is_null());
    assert!(m.wardrobe(None).unwrap().sharing()["skin"].is_null());
    call(&m, json!({"action":"select","account":a,"id":id})).unwrap();
    let removed = call(&m, json!({"action":"delete","account":a,"id":id})).unwrap();
    assert!(removed["active"].is_null());
    assert_eq!(removed["items"], json!([]));
    assert!(!m
        .data
        .join("skins")
        .join(&a)
        .join(format!("{id}.png"))
        .exists());
}
#[test]
fn malformed_and_legacy_images_require_valid_inputs_and_models() {
    let (_temp, m) = game();
    let a = status(&m)["account"].clone();
    let b = STANDARD.encode(image(32, 3));
    let s = call(&m, json!({"action":"input","name":"Старый","png":b})).unwrap();
    assert_eq!(s["legacy"], true);
    assert_eq!(s["model"], "classic");
    for (name, model, png) in [
        ("A", "slim", b.as_str()),
        ("..\\\\A", "classic", &b),
        ("\u{202e}test", "classic", &b),
        ("B", "classic", "AAAA"),
        ("  ", "classic", &b),
    ] {
        assert!(call(
            &m,
            json!({"action":"add","account":a,"name":name,"png":png,"model":model})
        )
        .is_err());
    }
    let item = call(
        &m,
        json!({"action":"add","account":a,"name":"Лоцман","png":b,"model":"classic"}),
    )
    .unwrap();
    assert_eq!(item["items"][0]["legacy"], true);
    assert!(call(&m,json!({"action":"edit","account":a,"name":"Лоцман","model":"slim","id":item["items"][0]["id"]})).is_err());
    assert_eq!(status(&m), item);
}
#[test]
fn corrupt_png_is_not_shared_deleted_or_exported_as_original() {
    let (_temp, m) = game();
    let (a, id) = add(&m);
    let path = m.data.join("skins").join(&a).join(format!("{id}.png"));
    let other = image(64, 253);
    fs::write(&path, &other).unwrap();
    let mut w = m.wardrobe(None).unwrap();
    w.exchange_in_room();
    assert!(w.sharing()["skin"].is_null() && w.bytes(&id).is_err());
    assert_eq!(w.view()["items"][0]["invalid"], true);
    assert!(w.delete(&id).unwrap().is_some());
    assert_eq!(fs::read(path).unwrap(), other);
}
#[test]
fn chooser_and_export_enforce_no_overwrite_and_no_links() {
    let (temp, m) = game();
    let path = temp.path().join("Мой скин.PNG");
    let png = image(64, 7);
    io::export(&path, &m.data, &png).unwrap();
    assert_eq!(io::import(&path).unwrap()["png"], STANDARD.encode(&png));
    assert!(io::export(&path, &m.data, &png).is_err());
    assert!(io::export(&m.data.join("out.png"), &m.data, &png).is_err());
    assert!(io::export(&temp.path().join("not.jar"), &m.data, &png).is_err());
    let link = temp.path().join("alias.png");
    fs::hard_link(&path, &link).unwrap();
    assert!(io::import(&link).is_err());
    assert_eq!(fs::read(path).unwrap(), png);
}
#[test]
fn malformed_index_and_ipc_cannot_supply_a_path_or_a_foreign_account() {
    let (_temp, m) = game();
    let (a, id) = add(&m);
    for v in [
        json!({"action":"pick","path":"not.png"}),
        json!({"action":"upload","account":a,"id":id,"url":"https://invalid.invalid/"}),
        json!({"action":"select","id":id}),
        json!({"action":"profile","account":a}),
        json!({"action":"reset","account":a}),
        json!({"action":"render","account":a,"instance":"../","enable":true}),
    ] {
        assert!(call(&m, v).is_err());
    }
    let index = m.data.join("skins").join(&a).join("index-v1.json");
    let original = fs::read_to_string(&index).unwrap();
    fs::write(&index, original.replace(&id, "../unrelated")).unwrap();
    assert!(call(&m, json!({"action":"status"})).is_err());
    assert!(!m.progress().running);
}
#[test]
fn guest_receives_only_in_room_and_data_never_enters_wardrobe() {
    let (_temp, m) = game();
    let mut w = m.wardrobe(None).unwrap();
    let profile = Profile {
        id: "e".repeat(32),
        name: "test".into(),
        version: "1.20.1".into(),
        loader: "vanilla".into(),
        loader_version: None,
        favorite: false,
    };
    let mut session = Projection::new(&m, &profile, &w);
    let png = image(32, 122);
    let v = json!({"skins":{"peers":[{"slot":1,"nick":"Friend","hash":digest(&png),"png":STANDARD.encode(&png),"model":"classic"}]}});
    let mut blocked = v.clone();
    session.apply(&mut blocked);
    assert_eq!(blocked["skins"]["peers"], json!([]));
    w.exchange_in_room();
    session.change(&w);
    let mut valid = v.clone();
    session.apply(&mut valid);
    assert_eq!(valid["skins"]["peers"][0]["legacy"], true);
    let cape = image(32, 200);
    valid["skins"]["peers"][0]["cape"] = json!(STANDARD.encode(&cape));
    valid["skins"]["peers"][0]["capeHash"] = json!(digest(&cape));
    session.apply(&mut valid);
    assert_eq!(valid["skins"]["peers"][0]["legacy"], true);
    valid["skins"]["peers"][0]["cape"] = json!(STANDARD.encode(image(32, 201)));
    session.apply(&mut valid);
    assert_eq!(valid["skins"]["peers"], json!([]));
    let mut bad = v;
    bad["skins"]["peers"][0]["hash"] = json!("0".repeat(64));
    session.apply(&mut bad);
    assert_eq!(bad["skins"]["peers"], json!([]));
    drop(session);
    assert_eq!(status(&m)["items"], json!([]));
}

#[test]
fn shipped_examples_import_select_and_share_the_expected_layouts() {
    let (_temp, m) = game();
    let account = status(&m)["account"].clone();
    let examples: &[(&str, &[u8], bool)] = &[
        (
            "classic",
            include_bytes!("../../../../docs/Dev13-Classic-64x32.png"),
            true,
        ),
        (
            "slim",
            include_bytes!("../../../../docs/Dev13-Slim-64x64.png"),
            false,
        ),
    ];
    for &(model, png, old) in examples {
        let candidate = call(
            &m,
            json!({"action":"input","name":model,"png":STANDARD.encode(png)}),
        )
        .unwrap();
        assert_eq!(candidate["legacy"], old);
        let library = call(
            &m, json!({"action":"add","name":model,"model":model,"account":account,"png":candidate["png"]}),
        ).unwrap();
        let id = &library["items"][0]["id"];
        call(&m, json!({"action":"select","account":account,"id":id})).unwrap();
        let (shared, _) = m.room_skins(&room_profile());
        assert_eq!(shared["skin"]["model"], model);
        assert_eq!(shared["skin"]["png"], candidate["png"]);
    }
    assert_eq!(status(&m)["items"].as_array().unwrap().len(), 2);
}

#[test]
fn classic_skin_choice_survives_restart_before_wardrobe_save() {
    let (_temp, m) = game();
    let data = m.data.clone();
    let account = status(&m)["account"].clone();
    let png = STANDARD.encode(image(64, 31));
    let wear = json!({"action":"wear","account":account,"name":"Синий","png":png,"model":"slim"});
    let draft = call(&m, wear.clone()).unwrap();
    let id = draft["active"].as_str().unwrap();
    let path = data
        .join("skins")
        .join(account.as_str().unwrap())
        .join(format!("{id}.png"));
    assert_eq!(draft["items"][0]["currentOnly"], true);
    assert_eq!(draft["items"][0]["model"], "slim");
    assert_eq!(call(&m, wear).unwrap()["active"], id);
    assert!(m.wardrobe(None).unwrap().sharing()["skin"].is_null());
    drop(m);
    let m = Manager::open(data).unwrap();
    let second = status(&m);
    assert_eq!(second["active"], id);
    assert_eq!(second["items"][0]["currentOnly"], true);
    let keep = json!({"action":"keep","account":account,"id":id,"name":"Океан"});
    assert!(call(
        &m,
        json!({"action":"keep","account":account,"id":"bad","name":"wrong"})
    )
    .is_err());
    let saved = call(&m, keep.clone()).unwrap();
    assert_eq!(saved["items"][0]["currentOnly"], false);
    assert_eq!(saved["items"][0]["name"], "Океан");
    let cloned = call(&m, keep).unwrap();
    let another=cloned["items"][0]["id"].clone();
    assert_ne!(another,cloned["items"][1]["id"]);
    call(&m,json!({"action":"delete","account":account,"id":another})).unwrap();
    let changed = call(
        &m,
        json!({"action":"wear","account":account,"name":"Океан","png":png,"model":"classic"}),
    )
    .unwrap();
    assert_eq!(changed["items"].as_array().unwrap().len(), 2);
    assert_eq!(changed["items"][1]["model"], "slim");
    assert_eq!(changed["items"][0]["currentOnly"], true);
    assert!(path.exists());
    let original = call(&m, json!({"action":"select","account":account,"id":id})).unwrap();
    assert_eq!(original["items"].as_array().unwrap().len(), 1);
    let unsaved = call(&m, json!({"action":"unlist","account":account,"id":id})).unwrap();
    assert_eq!(unsaved["items"][0]["currentOnly"], true);
    assert_eq!(unsaved["active"], id);
    assert!(path.exists());
    let cleared = call(&m, json!({"action":"select","account":account,"id":null})).unwrap();
    assert!(cleared["active"].is_null());
    assert_eq!(cleared["items"], json!([]));
    assert!(!path.exists());
}

#[test]
fn classic_wear_validates_before_replacing_current_without_room_settings() {
    let (_d, m) = game();
    let key = status(&m)["account"].clone();
    let png = STANDARD.encode(image(32, 42));
    let choose = json!({"action":"wear","account":key,"name":"Ночь","png":png,"model":"classic"});
    let active = call(&m, choose.clone()).unwrap()["active"].clone();
    for (field, v) in [
        ("model", "slim"),
        ("account", "stale"),
        ("png", "broken"),
        ("name", "..\\bad"),
    ] {
        let mut bad = choose.clone();
        bad[field] = json!(v);
        assert!(call(&m, bad).is_err());
        assert_eq!(status(&m)["active"], active);
    }
    let png = STANDARD.encode(image(64, 51));
    let data = call(
        &m,
        json!({"action":"wear","account":key,"name":"День","png":png,"model":"slim"}),
    )
    .unwrap();
    assert_eq!(data["items"].as_array().unwrap().len(), 1);
    assert!(data.get("consent").is_none() && data.get("send").is_none());
    assert_ne!(data["active"], active);
    assert!(call(
        &m,
        json!({"action":"keep","account":key,"name":"Ночь","id":active})
    )
    .is_err());
    assert_eq!(status(&m)["active"], data["active"]);
}

#[test]
fn invited_room_exchanges_only_the_active_skin_and_keeps_legacy_index_intact() {
    let (_temp, m) = game();
    let (a, id) = add(&m);
    let p = Profile {
        id: "e".repeat(32),
        name: "test".into(),
        version: "1.20.1".into(),
        loader: "vanilla".into(),
        loader_version: None,
        favorite: false,
    };
    let path = m.data.join("skins").join(&a).join("index-v1.json");
    let before = fs::read(&path).unwrap();
    let state = status(&m);
    assert!(["send", "receive", "consent"].iter().all(|k|state.get(*k).is_none()));
    assert!(!m.bridge().in_room());
    let (wire, _projection) = m.room_skins(&p);
    assert_eq!(wire["receive"], true);
    assert_eq!(wire["skin"]["png"], STANDARD.encode(image(64, 27)));
    assert_eq!(wire["skin"]["model"], "slim");
    assert!(!wire.to_string().contains(&id));
    assert_eq!(fs::read(&path).unwrap(), before);
    assert!(m.wardrobe(None).unwrap().sharing()["skin"].is_null());
    call(&m, json!({"action":"select","account":a,"id":null})).unwrap();
    let (wire, _) = m.room_skins(&p);
    assert!(wire["skin"].is_null());
    assert_eq!(wire["receive"], true);
}

#[test]
fn game_launch_activates_lobby_and_solo_textures_without_polluting_sync_or_wardrobe() {
    let Some(file) = std::env::var_os("BH_CSL_JAR") else {
        return;
    };
    let raw = fs::read(file).unwrap();
    let (_temp, m) = game();
    add(&m);
    let ctx = crate::Ctx::new(m.data.join("game")).unwrap();
    let folder = ctx.root.join("blockharbor-client");
    fs::create_dir_all(&folder).unwrap();
    fs::write(folder.join(format!("{}.jar", digest(&raw))), &raw).unwrap();
    for (n, loader) in ["forge", "fabric", "neoforge", "vanilla"]
        .iter()
        .enumerate()
    {
        let p = Profile {
            id: format!("{:032x}", n + 1),
            name: "Test".into(),
            loader: (*loader).into(),
            version: if *loader == "neoforge" {
                "26.1.2".into()
            } else {
                "1.20.1".into()
            },
            loader_version: Some("1.0".into()),
            favorite: false,
        };
        let root = m.data.join("instances").join(&p.id);
        fs::create_dir_all(&root).unwrap();
        let (lease, warning) = m.prepare_skins(&ctx, &p, &root, true).unwrap();
        assert!(warning.is_none(), "{warning:?}");
        if *loader == "vanilla" {
            assert!(lease.is_some());
            assert!(!root.join("mods").exists());
            continue;
        }
        let site = root.join("CustomSkinLoader/BlockHarbor");
        let own = site.join("HarborFox.json");
        let png = image(64, 27);
        let peer = image(64, 28);
        let tex = |raw: &[u8]| site.join("textures").join(format!("{}.png", digest(raw)));
        assert!(render::temporary(&root));
        assert!(lease.is_some());
        assert_eq!(fs::read(tex(&png)).unwrap(), png);
        assert!(own.is_file());
        let work = crate::mods::Work {
            data: &m.data,
            history: m.transfers.clone(),
            root: root.clone(),
            p: &p,
            mode: crate::NetworkMode::Auto,
            stop: m.stop.clone(),
            stage: &|_, _, _| {},
        };
        assert_eq!(crate::mods::diagnose::report(&work).unwrap().active, 0);
        let manifest = crate::mods::coop_host(&work, false, false).unwrap();
        assert!(!manifest.to_lowercase().contains("customskinloader"));
        let (cfg, mut projection) = m.room_skins(&p);
        assert!(projection.attached());
        assert_eq!(cfg["nick"], "HarborFox");
        let mut state = json!({"skins":{"peers":[{"nick":"GuestPlayer","hash":digest(&peer),"model":"classic","png":STANDARD.encode(&peer)}]}});
        projection.apply(&mut state);
        assert!(state["skins"]["renderError"].is_null(), "{state:?}");
        assert_eq!(fs::read(tex(&peer)).unwrap(), peer);
        assert_eq!(fs::read(tex(&png)).unwrap(), png);
        drop(projection);
        assert!(own.is_file());
        assert!(!tex(&peer).exists());
        drop(lease);
        assert!(!own.exists());
        assert!(!tex(&png).exists());
        assert!(!render::temporary(&root));
        assert_eq!(status(&m)["items"].as_array().unwrap().len(), 1);
    }
}

#[test]
fn vanilla_launch_only_installs_active_local_texture_and_inventory_is_clean() {
    let (_temp, m) = game();
    let lib = m
        .library(Some(profiles::Op::Create {
            optimize: true,
            name: "Vanilla skin".into(),
            version: "1.13.2".into(),
            loader: "vanilla".into(),
            loader_version: None,
        }))
        .unwrap();
    let p = profiles::get(&m.data, &lib.active).unwrap();
    let ctx = crate::Ctx::new(m.data.join("game")).unwrap();
    let root = m.data.join("instances").join(&p.id);
    assert_eq!(status(&m)["renderAvailable"], true);
    let (none, error) = m.prepare_skins(&ctx, &p, &root, true).unwrap();
    assert!(none.is_none() && error.is_none());
    assert!(!root.join("options.txt").exists());
    let (account, id) = add(&m);
    let (lease, error) = m.prepare_skins(&ctx, &p, &root, true).unwrap();
    assert!(lease.is_some() && error.is_none());
    assert!(!root
        .join("mods/BlockHarbor-Client-CustomSkinLoader-15.2.jar")
        .exists());
    assert!(!root.join("CustomSkinLoader").exists());
    let options = fs::read_to_string(root.join("options.txt")).unwrap();
    assert!(options.starts_with("resourcePacks:[\"file/BlockHarbor-PlayerSkin-"));
    let packs = m
        .visual(
            &p.id,
            crate::visual::Op::List {
                kind: crate::visual::Kind::Resource,
            },
        )
        .unwrap();
    assert_eq!(packs["items"], json!([]));
    let (_, projection) = m.room_skins(&p);
    assert!(!projection.attached());
    drop(lease);
    assert!(!root.join("options.txt").exists());
    assert_eq!(fs::read_dir(root.join("resourcepacks")).unwrap().count(), 0);
    let wardrobe = status(&m);
    assert_eq!(wardrobe["account"], account);
    assert_eq!(wardrobe["active"], id);
}

#[test]
fn vanilla_skins_follow_the_invite_and_restore_solo_without_slot_collisions() {
    for version in [
        "1.8", "1.8.9", "1.9.4", "1.10.2", "1.11.2", "1.12.2", "1.14.4", "1.16.5", "1.17",
        "1.18.2", "1.19", "1.19.1", "1.19.2", "1.19.3", "1.19.4", "1.20.1", "1.20.2", "1.20.6",
        "1.21.1", "1.21.2", "1.21.5", "1.21.8", "1.21.9", "1.21.11", "26.1.2", "26.4.1",
    ] {
        let (_temp, manager) = game();
        let p = Profile {
            id: "e".repeat(32),
            name: "Vanilla skin fixture".into(),
            version: version.into(),
            loader: "vanilla".into(),
            loader_version: None,
            favorite: false,
        };
        let root = manager.data.join("instances").join(&p.id);
        fs::create_dir_all(&root).unwrap();
        let ctx = crate::Ctx::new(manager.data.join("game")).unwrap();
        add(&manager);
        let mut args = vec![
            "-cp".into(),
            "libs".into(),
            "net.minecraft.client.main.Main".into(),
        ];
        let (pack, warning) = manager.prepare_skins(&ctx, &p, &root, true).unwrap();
        assert!(pack.is_none() && warning.is_some());
        assert!(!root.join("options.txt").exists());
        let mut slot_args = args.clone();
        let lease = crate::manager::coop::chat::attach(&manager, &p, &root, &mut args).unwrap();
        let file = manager.chat_for(&p.id).unwrap().dir().join("skins");
        let (pack, warning) = manager.prepare_skins(&ctx, &p, &root, true).unwrap();
        assert!(pack.is_none() && warning.is_none());
        assert!(!root.join("options.txt").exists());
        let solo = fs::read(&file).unwrap();
        assert!(solo.starts_with(b"BHS1\x01\x09HarborFox\x01\xff\x1b\x9d\xbf"));
        assert_eq!(solo.len(), 5 + 11 + 16384);
        let secondary = crate::manager::coop::chat::isolated_skin(&p, &mut slot_args).unwrap();
        let second_root = root.join("secondary");
        fs::create_dir_all(&second_root).unwrap();
        assert!(manager
            .prepare_window_skin(&second_root, Some(&secondary))
            .unwrap()
            .is_none());
        let other = secondary.skin_dir().join("skins");
        assert_ne!(other, file);
        assert_eq!(fs::read(&other).unwrap(), solo);
        assert!(!second_root.join("options.txt").exists());
        let (_, mut projection) = manager.room_skins(&p);
        assert!(projection.attached());
        let guest = image(32, 51);
        let message = json!({"skins":{"peers":[{"nick":"GuestName","hash":digest(&guest),"model":"classic","png":STANDARD.encode(&guest)}]}});
        let mut state = message.clone();
        projection.apply(&mut state);
        assert!(state["skins"]["renderError"].is_null());
        let pair = fs::read(&file).unwrap();
        assert_eq!(pair[4], 2);
        assert_eq!(fs::read(&other).unwrap(), solo);
        drop(secondary);
        assert!(!other.exists());
        assert_eq!(&pair[5..solo.len()], &solo[5..]);
        assert!(pair[solo.len()..].starts_with(b"\x09GuestName\x00\xff\x33\x9d\xbf"));
        assert_eq!(pair.len(), 5 + 2 * (11 + 16384));
        let mut forged = message.clone();
        forged["skins"]["peers"][0]["png"] = json!(STANDARD.encode(image(32, 101)));
        projection.apply(&mut forged);
        assert_eq!(forged["skins"]["error"], "SKIN_INVALID");
        assert_eq!(fs::read(&file).unwrap(), solo);
        projection.apply(&mut message.clone());
        assert_eq!(fs::read(&file).unwrap(), pair);
        drop(projection);
        assert_eq!(fs::read(&file).unwrap(), solo);
        let (_, mut again) = manager.room_skins(&p);
        again.apply(&mut message.clone());
        assert_eq!(fs::read(&file).unwrap(), pair);
        // Reapply the same peer snapshot across a local appearance change.
        // The peer stamp alone is insufficient to trigger this refresh.
        let account = status(&manager)["account"].clone();
        call(
            &manager,
            json!({"action":"setCape","account":account,"png":STANDARD.encode(image(32,32))}),
        )
        .unwrap();
        let update = |projection: &mut Projection| {
            let mut w = manager.wardrobe(None).unwrap();
            w.exchange_in_room();
            projection.change(&w);
            projection.apply(&mut message.clone());
            w.sharing()
        };
        assert!(update(&mut again)["skin"]["cape"].is_string());
        let wearing = fs::read(&file).unwrap();
        assert_eq!(wearing[15], 3);
        assert_eq!(wearing.len(), pair.len() + 8192);
        call(
            &manager,
            json!({"action":"resetAppearance","account":account}),
        )
        .unwrap();
        assert!(update(&mut again)["skin"].is_null());
        let guest_only = fs::read(&file).unwrap();
        assert_eq!(guest_only[4], 1);
        assert_eq!(&guest_only[5..], &pair[solo.len()..]);
        drop(lease);
        assert!(!again.attached());
        drop(again);
        assert!(!file.exists());
        assert_eq!(status(&manager)["items"].as_array().unwrap().len(), 1);
    }
}

#[test]
fn cape_is_shared_only_with_the_equipped_skin_and_independent_of_wardrobe_items() {
    let (_dir, m) = game();
    let data = m.data.clone();
    let (key, id) = add(&m);
    let cape = STANDARD.encode(image(32, 77));
    let before = fs::read(data.join("skins").join(&key).join("index-v1.json")).unwrap();
    let set = |png: Value| json!({"action":"setCape","account":key,"png":png});
    let selected = call(&m, set(json!(cape))).unwrap();
    assert_eq!(selected["cape"], cape);
    assert_eq!(selected["active"], id);
    let mut w = m.wardrobe(None).unwrap();
    w.exchange_in_room();
    assert_eq!(w.sharing()["skin"]["png"], STANDARD.encode(image(64, 27)));
    assert_eq!(w.sharing()["skin"]["cape"], cape);
    for invalid in [
        json!(true),
        json!("oops"),
        json!(STANDARD.encode(image(64, 5))),
        json!("A".repeat(700_000)),
    ] {
        assert!(call(&m, set(invalid)).is_err());
        assert_eq!(status(&m)["cape"], cape);
    }
    assert!(call(&m, json!({"action":"setCape","account":key})).is_err());
    assert_eq!(
        fs::read(data.join("skins").join(&key).join("index-v1.json")).unwrap(),
        before
    );
    drop(m);
    let m = Manager::open(data).unwrap();
    assert_eq!(status(&m)["cape"], cape);
    m.preferences("OtherFox".into(), 2048).unwrap();
    assert!(status(&m)["cape"].is_null());
    assert!(call(&m, set(Value::Null)).is_err());
    m.preferences("HarborFox".into(), 2048).unwrap();
    assert_eq!(status(&m)["cape"], cape);
    assert!(call(&m, set(Value::Null)).unwrap()["cape"].is_null());
    assert_eq!(status(&m)["active"], id);
}

#[test]
fn cape_scales_to_canonical_texture_and_rejects_linked_destination() {
    let (temp, m) = game();
    let key = status(&m)["account"].as_str().unwrap().to_string();
    for width in [128u32, 256, 320, 640] {
        let mut bytes = vec![];
        let mut enc = png::Encoder::new(&mut bytes, width, width / 2);
        enc.set_color(png::ColorType::Rgba);
        enc.set_depth(png::BitDepth::Eight);
        let mut w = enc.write_header().unwrap();
        w.write_image_data(&[89, 157, 191, 255].repeat((width * width / 2) as usize))
            .unwrap();
        w.finish().unwrap();
        let result = call(
            &m,
            json!({"action":"setCape","account":key,"png":STANDARD.encode(bytes)}),
        )
        .unwrap();
        assert_eq!(result["cape"], STANDARD.encode(image(32, 89)));
    }
    let path = m.data.join("skins").join(&key).join("cape-v1.png");
    let linked = temp.path().join("save.png");
    fs::hard_link(&path, &linked).unwrap();
    assert!(status(&m)["cape"].is_null());
    assert!(call(&m, json!({"action":"setCape","account":key,"png":null})).is_err());
    assert!(call(
        &m,
        json!({"action":"setCape","account":key,"png":STANDARD.encode(image(32,2))})
    )
    .is_err());
    assert_eq!(fs::read(linked).unwrap(), image(32, 89));
}

#[test]
fn hd_previews_survive_restart_and_stay_out_of_room_packets() {
    let (_temp, m) = game();
    let key = status(&m)["account"].as_str().unwrap().to_string();
    let sheet = |height: u32| {
        let mut bytes = vec![];
        let mut enc = png::Encoder::new(&mut bytes, 640, height);
        enc.set_color(png::ColorType::Rgba);
        enc.set_depth(png::BitDepth::Eight);
        enc.set_compression(png::Compression::NoCompression);
        let mut write = enc.write_header().unwrap();
        write
            .write_image_data(&[25, 157, 191, 255].repeat((640 * height) as usize))
            .unwrap();
        write.finish().unwrap();
        STANDARD.encode(bytes)
    };
    let skin = sheet(640);
    let cape = sheet(320);
    let input = call(&m, json!({"action":"input","name":"HD","png":skin})).unwrap();
    assert!(input["detail"].as_str().unwrap().len() > 512 * 1024);
    let value = call(
        &m,
        json!({"action":"wear","name":"HD","account":key,"model":"classic","png":input["detail"]}),
    )
    .unwrap();
    let id = value["active"].as_str().unwrap().to_owned();
    call(
        &m,
        json!({"action":"keep","account":key,"id":id,"name":"HD"}),
    )
    .unwrap();
    call(&m, json!({"action":"setCape","account":key,"png":cape})).unwrap();
    let root = m.data.clone();
    drop(m);
    let m = Manager::open(root.clone()).unwrap();
    let value = status(&m);
    assert_eq!(value["items"][0]["detail"], input["detail"]);
    assert!(value["capeDetail"].as_str().unwrap().len() > 512 * 1024);
    let mut w = m.wardrobe(None).unwrap();
    w.exchange_in_room();
    let wire = w.sharing();
    assert!(wire["skin"].is_object());
    assert!(wire.to_string().len() < 65536 && !wire.to_string().contains("detail"));
    let reset = call(&m, json!({"action":"resetAppearance","account":key})).unwrap();
    assert!(reset["active"].is_null() && reset["cape"].is_null() && reset["capeDetail"].is_null());
    assert_eq!(reset["items"][0]["id"], id);
    assert_eq!(reset["items"][0]["currentOnly"], false);
    assert_eq!(reset["items"][0]["hasDetail"], true);
    assert!(reset["items"][0]["detail"].is_null());
    let portrait = json!({"action":"wardrobePreview","account":key,"id":id});
    assert_eq!(call(&m, portrait.clone()).unwrap(), input["detail"]);
    for bad in [
        json!({"action":"wardrobePreview","account":"other","id":id}),
        json!({"action":"wardrobePreview","account":key,"id":"../cape-v1"}),
    ] {
        assert!(call(&m, bad).is_err());
    }
    assert!(reset.get("consent").is_none());
    assert!(m.wardrobe(None).unwrap().sharing()["skin"].is_null());
    drop(m);
    let m = Manager::open(root.clone()).unwrap();
    assert_eq!(status(&m), reset);
    let restored = call(&m, json!({"action":"select","account":key,"id":id})).unwrap();
    assert_eq!(restored["items"][0]["detail"], input["detail"]);
    assert!(restored["cape"].is_null());
    let wardrobe = root.join("skins").join(&key);
    assert!(!wardrobe.join("cape-v1.bhpreview").exists());
    let preview = wardrobe.join(format!("{id}.bhpreview"));
    fs::write(&preview, b"foreign").unwrap();
    assert!(status(&m)["items"][0]["detail"].is_null());
    assert!(call(&m, portrait).unwrap().is_null());
    call(&m, json!({"action":"delete","account":key,"id":id})).unwrap();
    assert_eq!(fs::read(preview).unwrap(), b"foreign");
}

#[test]
fn reset_appearance_removes_only_current_slots_and_is_idempotent() {
    let (temp, m) = game();
    let (key, id) = add(&m);
    let reset = json!({"action":"resetAppearance","account":key});
    let original = temp.path().join("original.png");
    let png = image(64, 88);
    fs::write(&original, &png).unwrap();
    let dir = m.data.join("skins").join(&key);
    let saved = fs::read(dir.join(format!("{id}.png"))).unwrap();
    let value=call(&m,json!({"action":"wear","account":key,"png":io::import(&original).unwrap()["png"],"name":"Temporary","model":"classic"})).unwrap();
    let current = dir.join(format!("{}.png", value["active"].as_str().unwrap()));
    assert!(current.exists());
    let state = call(&m, reset.clone()).unwrap();
    assert!(state["active"].is_null() && state["cape"].is_null());
    assert_eq!(state["items"].as_array().unwrap().len(), 1);
    assert_eq!(state["items"][0]["id"], id);
    assert!(!current.exists());
    assert_eq!(fs::read(original).unwrap(), png);
    assert_eq!(fs::read(dir.join(format!("{id}.png"))).unwrap(), saved);
    call(
        &m,
        json!({"action":"setCape","account":key,"png":STANDARD.encode(image(32,117))}),
    )
    .unwrap();
    assert_eq!(call(&m, reset.clone()).unwrap(), state);
    assert_eq!(call(&m, reset).unwrap(), state);
    assert!(m.wardrobe(None).unwrap().sharing()["skin"].is_null());
}

#[test]
fn reset_appearance_validates_owner_busy_state_and_rolls_back_failed_commit() {
    let (tmp, m) = game();
    let (key, id) = add(&m);
    let cape = image(32, 122);
    let before = call(
        &m,
        json!({"action":"setCape","account":key,"png":STANDARD.encode(&cape)}),
    )
    .unwrap();
    let reset = json!({"action":"resetAppearance","account":key});
    for op in [
        json!({"action":"resetAppearance","account":"other"}),
        json!({"action":"resetAppearance","account":key,"id":id}),
        json!({"action":"resetAppearance"}),
    ] {
        assert!(call(&m, op).is_err());
    }
    m.job().running = true;
    assert_eq!(call(&m, reset.clone()).unwrap_err(), BUSY);
    m.job().running = false;
    let dir = m.data.join("skins").join(&key);
    let alias = tmp.path().join("link");
    fs::hard_link(dir.join("cape-v1.png"), &alias).unwrap();
    assert!(call(&m, reset).is_err());
    assert_eq!(fs::read(&alias).unwrap(), cape);
    fs::remove_file(&alias).unwrap();
    let mut w = m.wardrobe(Some(&key)).unwrap();
    fs::hard_link(dir.join("index-v1.json"), &alias).unwrap();
    assert!(w.reset_appearance().is_err());
    fs::remove_file(alias).unwrap();
    assert_eq!(status(&m), before);
}

fn hd_fixture(width: u32, height: u32, marker: u8, packed: bool) -> Vec<u8> {
    let mut bytes = vec![];
    let mut enc = png::Encoder::new(&mut bytes, width, height);
    enc.set_color(png::ColorType::Rgba);
    enc.set_depth(png::BitDepth::Eight);
    if !packed {
        enc.set_compression(png::Compression::NoCompression);
    }
    let mut writer = enc.write_header().unwrap();
    let mut pixels = [17, 26, 55, 255].repeat((width * height) as usize);
    // Not sampled at any centre of a 64-wide compatibility pixel.
    pixels[..4].copy_from_slice(&[marker, 13, 22, 87]);
    writer.write_image_data(&pixels).unwrap();
    writer.finish().unwrap();
    bytes
}

#[test]
fn identical_small_textures_keep_distinct_hd_cards_and_arm_models() {
    let (_temp, m) = game();
    let account = status(&m)["account"].clone();
    let first = hd_fixture(1024, 1024, 32, true);
    let second = hd_fixture(1024, 1024, 55, true);
    let add = |bytes: &[u8]| json!({"action":"add", "account":account,
        "name":"A", "model":"classic", "png":STANDARD.encode(bytes)});
    let one = call(&m, add(&first)).unwrap();
    let a = one["items"][0]["id"].clone();
    let two = call(&m, add(&second)).unwrap();
    let b = two["items"][0]["id"].clone();
    assert_ne!(a, b);
    assert_eq!(two["items"][0]["hash"], two["items"][1]["hash"]);
    assert_ne!(two["items"][0]["detailId"], two["items"][1]["detailId"]);
    let cloned = call(&m, add(&first)).unwrap();
    let another=cloned["items"][0]["id"].clone();
    assert_ne!(another,cloned["items"][1]["id"]);
    call(&m,json!({"action":"delete","account":account,"id":another})).unwrap();
    let active = call(&m, json!({"action":"dropWear","name":"B","account":account,
        "model":"classic","png":STANDARD.encode(&second)})).unwrap();
    assert_eq!(active["active"], b);
    assert_eq!(active["items"].as_array().unwrap().len(), 2);
    let arms = |id: &Value, model: &str| json!({"action":"wearModel","account":account,"id":id,"model":model});
    assert!(call(&m, arms(&a, "slim")).is_err());
    let slim = call(&m, arms(&b, "slim")).unwrap();
    assert_eq!(slim["items"][0]["model"], "slim");
    assert_eq!(slim["items"][0]["detailId"], two["items"][0]["detailId"]);
    let classic = call(&m, arms(&slim["active"], "classic")).unwrap();
    assert_eq!(classic["active"], b);
    assert_eq!(classic["items"].as_array().unwrap().len(), 2);
    let root = m.data.clone();
    drop(m);
    let m = Manager::open(root).unwrap();
    for (id, original) in [(a, first), (b, second)] {
        let hd = bh_skin::with_preview(&original).unwrap().preview.unwrap();
        let data = call(&m, json!({"action":"wardrobePreview","account":account,"id":id})).unwrap();
        assert_eq!(data, STANDARD.encode(&hd));
        assert_eq!(m.wardrobe(None).unwrap().export_texture(id.as_str().unwrap()).unwrap(), hd);
    }
}

#[test]
fn big_wardrobe_previews_are_lazy_bound_to_owner_and_safe_after_restart() {
    let (temp, m) = game();
    let key = status(&m)["account"].clone();
    let cape = hd_fixture(2048, 1024, 26, false);
    let path = temp.path().join("large.PNG");
    fs::write(&path, &cape).unwrap();
    let (_, imported) = io::load(&path).unwrap();
    assert_eq!(imported.preview.as_deref(), Some(cape.as_slice()));
    drop(imported);
    let worn = m.skins(Op::DropWear {
        account: key.as_str().unwrap().into(), name: "HD".into(),
        model: Model::Slim, png: STANDARD.encode(&cape),
    }).unwrap();
    let id = worn["active"].clone();
    assert_eq!(worn["items"][0]["model"], "classic");
    assert_eq!(worn["items"][0]["legacy"], true);
    assert_eq!(worn["items"][0]["hasDetail"], true);
    assert!(worn["items"][0]["detail"].is_null());
    let before=call(&m,json!({"action":"setCape","account":key,"png":STANDARD.encode(&cape)})).unwrap();
    assert_eq!(before["hasCapeDetail"], true);
    assert!(before["capeDetail"].is_null());
    assert_eq!(before["capeDetailId"], digest(&cape));
    assert!(before.to_string().len() < 65_536);
    let root = m.data.clone();
    drop(m);
    let m = Manager::open(root).unwrap();
    assert_eq!(before, status(&m));
    let fetch = json!({"action":"capePreview","account":key,"detailId":before["capeDetailId"]});
    assert!(call(&m, json!({"action":"capePreview","account":"wrong",
        "detailId":before["capeDetailId"]})).is_err());
    assert!(call(&m, json!({"action":"capePreview","account":key,
        "detailId":"obsolete"})).unwrap().is_null());
    assert!(call(&m, fetch.clone()).unwrap().as_str() == Some(STANDARD.encode(&cape).as_str()));
    let skin = call(&m, json!({"action":"wardrobePreview","account":key,"id":id})).unwrap();
    assert!(skin.as_str() == Some(STANDARD.encode(&cape).as_str()));
    let mut wardrobe = m.wardrobe(None).unwrap();
    wardrobe.exchange_in_room();
    let wire = wardrobe.sharing().to_string();
    assert!(wardrobe.sharing()["skin"].is_object());
    assert!(wire.len() < 65_536 && !wire.contains("detail") && !wire.contains("Detail"));
    assert!(call(&m,json!({"action":"setCape","account":key,"png":STANDARD.encode(image(64,8))})).is_err());
    assert_eq!(before, status(&m));
    call(&m, json!({"action":"setCape","account":key,"png":null})).unwrap();
    assert!(call(&m, fetch).unwrap().is_null());
}

#[test]
fn failed_cape_commit_restores_hd_even_for_shared_compatibility_bytes() {
    let (temp, m) = game();
    let key = status(&m)["account"].as_str().unwrap().to_owned();
    let dir = m.data.join("skins").join(&key);
    let cape = |marker| json!({"action":"setCape","account":key,
        "png":STANDARD.encode(hd_fixture(128, 64, marker, true))});
    let before = call(&m, cape(5)).unwrap();
    let link = temp.path().join("keep-cape.png");
    fs::hard_link(dir.join("cape-v1.png"), &link).unwrap();
    assert!(call(&m, cape(6)).is_err());
    fs::remove_file(link).unwrap();
    assert_eq!(status(&m), before);
    let after = call(&m, cape(6)).unwrap();
    assert_eq!(after["cape"], before["cape"]);
    assert_ne!(after["capeDetailId"], before["capeDetailId"]);
    assert!(call(&m,json!({"action":"capePreview","account":key,
        "detailId":before["capeDetailId"]})).unwrap().is_null());
}

fn room_profile() -> Profile {
    Profile {
        id:"e".repeat(32), name:"Room HD".into(), loader:"vanilla".into(),
        loader_version:None, version:"1.20.1".into(), favorite:false,
    }
}

fn wait_room(session:&mut Projection, state:&Value, mut done: impl FnMut(&mut Projection) -> bool) {
    for _ in 0..400 {
        session.apply(&mut state.clone());
        if done(session) {return}
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
    panic!("timed out waiting for the current HD selection")
}

#[test]
fn r725_local_hd_staged_in_private_room_and_revoke_while_preparing() {
    let (_temp, m) = game();
    let a=status(&m)["account"].clone();
    let skin=hd_fixture(2048,2048,4,true);
    let next=hd_fixture(2048,2048,51,true);
    let cape=hd_fixture(2048,1024,44,true);
    let wear=|body:&[u8]| call(&m,json!({"action":"wear","name":"HD","account":a,"model":"slim","png":STANDARD.encode(body)})).unwrap();
    wear(&skin);
    call(&m,json!({"action":"setCape","account":a,"png":STANDARD.encode(&cape)})).unwrap();
    let p=room_profile();
    let (cfg,mut room)=m.room_skins(&p);
    let path=std::path::PathBuf::from(cfg["hdDir"].as_str().unwrap());
    assert!(path.file_name().unwrap().to_str().unwrap().starts_with("bh-room-hd-"));
    assert!(cfg["skin"]["hdSkin"].is_null());
    let state=json!({"skins":{"peers":[]}});
    room.apply(&mut state.clone());
    wear(&next);
    call(&m,json!({"action":"setCape","account":a,"png":Value::Null})).unwrap();
    let mut w=m.wardrobe(None).unwrap();
    w.exchange_in_room();
    room.change(&w);
    let immediate=room.configure(w.sharing());
    assert_eq!(cfg["hdDir"], immediate["hdDir"]);
    assert_eq!(cfg["skin"]["png"],immediate["skin"]["png"]);
    assert!(immediate["skin"]["cape"].is_null());
    wait_room(&mut room,&state,|s|{
        let Some(upgrade)=s.pending_config() else {return false};
        assert_eq!(upgrade["skin"]["hdSkin"],digest(&next));
        assert!(upgrade["skin"]["hdCape"].is_null());
        assert_eq!(upgrade["hdDir"],cfg["hdDir"]);
        assert!(upgrade.to_string().len()<65536);
        true
    });
    let staged=path.join(format!("{}.png",digest(&next)));
    assert_eq!(fs::read(staged).unwrap(),next);
    let (second,other)=m.room_skins(&p);
    assert_ne!(second["hdDir"],cfg["hdDir"]);
    drop(other);
    drop(room);
    assert!(!path.exists());
}

#[test]
fn d3_automatic_room_outfit_ignores_legacy_flags_and_keeps_stored_bytes() {
    let (_temp, m) = game();
    let (account, _) = add(&m);
    let cape = STANDARD.encode(image(32, 63));
    call(&m, json!({"action":"setCape","account":account,"png":cape})).unwrap();
    let data = m.data.clone();
    let dir = data.join("skins").join(&account);
    let index = dir.join("index-v1.json");
    let mut record: Value = serde_json::from_slice(&fs::read(&index).unwrap()).unwrap();
    let marker = dir.join("no-room-sharing");
    drop(m);

    for (send, receive, consent) in [
        (true, false, true),
        (false, true, true),
        (true, true, true),
        (false, false, true),
        (false, false, false),
    ] {
        record["send"] = json!(send);
        record["receive"] = json!(receive);
        record["consent"] = json!(consent);
        let saved = serde_json::to_vec(&record).unwrap();
        fs::write(&index, &saved).unwrap();
        if !consent {
            fs::write(&marker, b"BlockHarbor room privacy v1").unwrap();
        }
        let flag = dir.join("room-outfit-v2");
        let v2 = if send { &b"share"[..] } else { &b"private"[..] };
        fs::write(&flag, v2).unwrap();
        let m = Manager::open(data.clone()).unwrap();
        let state = status(&m);
        assert!(["send", "receive", "consent"].iter().all(|k|state.get(*k).is_none()));
        assert!(call(&m, json!({"action":"roomShare","account":account,"enable":true})).is_err());
        assert!(call(&m, json!({"action":"privacy","account":account,
            "send":false,"receive":false,"consent":false})).is_err());

        for _ in 0..2 {
            let local = m.wardrobe(None).unwrap().sharing();
            assert_eq!(local, json!({"nick":"","skin":null,"receive":false}));
            let (cfg, _room) = m.room_skins(&room_profile());
            assert_eq!(cfg["skin"]["png"], STANDARD.encode(image(64, 27)));
            assert_eq!(cfg["skin"]["cape"], cape);
            assert_eq!(cfg["receive"], true);
        }
        assert_eq!(fs::read(&flag).unwrap(), v2);
        assert_eq!(fs::read(&index).unwrap(), saved);
        if !consent {
            assert_eq!(fs::read(&marker).unwrap(), b"BlockHarbor room privacy v1");
        }
    }
}

#[test]
fn r725_vanilla_hd_private_snapshot_upgrades_visible_peer_and_drops_stale_cape() {
    let (_temp,manager)=game();
    let p=room_profile();
    let root=manager.data.join("instances").join(&p.id);
    fs::create_dir_all(&root).unwrap();
    let mut args=vec!["-cp".into(),"libs".into(),"net.minecraft.client.main.Main".into()];
    let _lease=crate::manager::coop::chat::attach(&manager,&p,&root,&mut args).unwrap();
    let file=manager.chat_for(&p.id).unwrap().dir().join("skins");
    let (cfg,mut room)=manager.room_skins(&p);
    let dir=std::path::PathBuf::from(cfg["hdDir"].as_str().unwrap());
    let skin=hd_fixture(1024,1024,88,true);
    let cape=hd_fixture(1024,512,95,true);
    let tiny=bh_skin::import(&skin).unwrap();
    let back=bh_skin::import(&cape).unwrap();
    let mut state=json!({"skins":{"peers":[{"nick":"Guest","model":"classic","hash":digest(&tiny),
        "png":STANDARD.encode(&tiny),"cape":STANDARD.encode(&back),"capeHash":digest(&back),
        "hdSkin":digest(&skin),"hdCape":digest(&cape)}]}});
    for png in [&skin,&cape] {fs::write(dir.join(format!("{}.png",digest(png))),png).unwrap();}
    room.apply(&mut state.clone());
    assert!(fs::read(&file).unwrap().starts_with(b"BHS1"));
    wait_room(&mut room,&state,|_|fs::read(&file).unwrap().starts_with(b"BHS2"));
    let bytes=fs::read(&file).unwrap();
    assert!(bytes.starts_with(b"BHS2\x01\x05Guest\x02\x10"));
    assert_eq!(bytes.len(),14+1024*1536*4);
    let peer=&mut state["skins"]["peers"][0];
    peer["cape"]=Value::Null;
    peer["capeHash"]=Value::Null;
    // A delayed cape ID without a matching compact counterpart is ignored.
    room.apply(&mut state.clone());
    let bytes=fs::read(&file).unwrap();
    assert!(bytes.starts_with(b"BHS2\x01\x05Guest\x00\x10"));
    assert_eq!(bytes.len(),13+1024*1024*4);
    state["skins"]["peers"][0]["hdSkin"]=json!("../local");
    room.apply(&mut state.clone());
    assert!(fs::read(&file).unwrap().starts_with(b"BHS1"));
    state["skins"]["peers"][0]["hdSkin"]=json!(digest(&cape));
    for _ in 0..12 {
        room.apply(&mut state.clone());
        std::thread::sleep(std::time::Duration::from_millis(8));
    }
    assert!(fs::read(&file).unwrap().starts_with(b"BHS1"));
    drop(room);
    assert_eq!(fs::read(&file).unwrap(),b"BHS1\x00");
    assert!(!dir.exists());
}

#[test]
fn d3_default_model_is_local_persistent_and_cannot_replace_custom_or_cape() {
    let (_temp, m) = game();
    let initial = status(&m);
    assert_eq!(initial["defaultModel"], "classic");
    let account = initial["account"].clone();
    let switch = json!({"action":"defaultModel","account":account,"model":"slim"});
    let selected = call(&m, switch.clone()).unwrap();
    assert_eq!(selected["defaultModel"], "slim");
    assert_eq!(selected["items"], json!([]));
    assert!(selected["active"].is_null());
    assert_eq!(status(&m)["defaultModel"], "slim");
    let cape = STANDARD.encode(image(32, 24));
    call(&m, json!({"action":"setCape","account":account,"png":cape})).unwrap();
    let (_, id) = add(&m);
    let custom = m.wardrobe(None).unwrap().active().unwrap().unwrap().0;
    assert!(call(&m, switch.clone()).is_err());
    assert_eq!(status(&m)["active"], id);
    let changed = call(&m, json!({
        "action":"wearModel","account":account,"id":id,"model":"classic"
    })).unwrap();
    assert_eq!(changed["cape"], cape);
    assert_eq!(changed["defaultModel"], "slim");
    assert_eq!(m.wardrobe(None).unwrap().active().unwrap().unwrap(), (custom, Model::Classic));
    assert!(changed["items"].as_array().unwrap().iter().any(|i| i["id"] == id));
    let cleared = call(&m, json!({"action":"select","account":account,"id":null})).unwrap();
    assert_eq!(cleared["defaultModel"], "slim");
    assert_eq!(cleared["cape"], cape);
    m.preferences("AnotherFox".into(), 2048).unwrap();
    assert_eq!(status(&m)["defaultModel"], "classic");
    assert!(call(&m, switch).is_err());
    m.preferences("HarborFox".into(), 2048).unwrap();
    assert_eq!(status(&m)["defaultModel"], "slim");
    assert_eq!(status(&m)["cape"], cape);
}

#[test]
fn d3_unverified_standard_png_never_becomes_a_profile_or_game_texture() {
    let (_temp, m) = game();
    let cache = m.data.join("skins/standard-v1");
    fs::create_dir_all(&cache).unwrap();
    let fake = image(64, 55);
    fs::write(cache.join("classic.png"), &fake).unwrap();
    assert!(m.wardrobe(None).unwrap().active().unwrap().is_none());
    assert_eq!(fs::read(cache.join("classic.png")).unwrap(), fake);
    assert!(m.room_skins(&room_profile()).0["skin"].is_null());
}

// Opt-in external fixture. Never download game assets as part of a cargo test.
#[test]
fn d3_offline_client_presets_drive_profile_room_and_vanilla_lease() {
    use std::io::Write;
    let Some(dir) = std::env::var_os("BH_DEFAULT_SKIN_FIXTURE") else { return };
    let dir = std::path::Path::new(&dir);
    let (_temp, m) = game();
    let client = m.data.join("game/versions/1.19.2");
    fs::create_dir_all(&client).unwrap();
    let mut jar = zip::ZipWriter::new(fs::File::create(client.join("1.19.2.jar")).unwrap());
    let mut expected = Vec::new();
    for (name, hash) in [
        ("steve", "4c7b0468044bfecacc43d00a3a69335a834b73937688292c20d3988cae58248d"),
        ("alex", "83cee5ca6afcdb171285aa00e8049c297b2dbeba0efb8ff970a5677a1b644032"),
    ] {
        let raw = fs::read(dir.join(format!("{hash}.png"))).unwrap();
        assert_eq!(digest(&raw), hash);
        expected.push(bh_skin::normalize(&raw).unwrap());
        jar.start_file(format!("assets/minecraft/textures/entity/{name}.png"),
                       zip::write::SimpleFileOptions::default()).unwrap();
        jar.write_all(&raw).unwrap();
    }
    drop(jar.finish().unwrap());
    defaults::installed(&m.data, "1.19.2");
    assert_eq!(defaults::cached(&m.data, Model::Classic).unwrap(), expected[0]);
    assert_eq!(defaults::cached(&m.data, Model::Slim).unwrap(), expected[1]);
    let view = call(&m, json!({"action":"standardSkins"})).unwrap();
    let account = status(&m)["account"].clone();
    let ctx = crate::Ctx::new(m.data.join("game")).unwrap();
    let p = Profile { version:"1.13.2".into(), ..room_profile() };
    let root = m.data.join("instances").join(&p.id);
    fs::create_dir_all(&root).unwrap();
    for (i, text, model) in [(0, "classic", Model::Classic), (1, "slim", Model::Slim), (0, "classic", Model::Classic)] {
        let state = call(&m, json!({"action":"defaultModel","account":account,"model":text})).unwrap();
        assert_eq!(state["items"], json!([]));
        assert_eq!(STANDARD.encode(&expected[i]), view[text]);
        assert_eq!(m.wardrobe(None).unwrap().active().unwrap().unwrap(), (expected[i].clone(), model));
        let room = m.room_skins(&room_profile()).0;
        assert_eq!(room["skin"]["model"], text);
        assert_eq!(room["skin"]["png"], view[text]);
        let (lease, error) = m.prepare_skins(&ctx, &p, &root, true).unwrap();
        assert!(lease.is_some() && error.is_none(), "{error:?}");
        drop(lease);
        assert!(!root.join("options.txt").exists());

        // Inspect the actual session-private BHS1 data supplied to the
        // client bridge, without starting a Java process or using a save.
        let mut rgba = vec![0; 64 * 64 * 4];
        png::Decoder::new(std::io::Cursor::new(&expected[i])).read_info().unwrap()
            .next_frame(&mut rgba).unwrap();
        for (j, version) in ["1.8.9", "1.20.1", "26.1.2"].into_iter().enumerate() {
            let widget = Profile {
                version: version.into(),
                id: format!("{:032x}", j + 1),
                ..room_profile()
            };
            let folder = m.data.join("instances").join(&widget.id);
            fs::create_dir_all(&folder).unwrap();
            let mut args = vec!["-cp".into(), "libs".into(), "net.minecraft.client.main.Main".into()];
            let _lease = crate::manager::coop::chat::attach(&m, &widget, &folder, &mut args).unwrap();
            let (pack, warning) = m.prepare_skins(&ctx, &widget, &folder, true).unwrap();
            assert!(pack.is_none() && warning.is_none(), "{warning:?}");
            let wire = fs::read(m.chat_for(&widget.id).unwrap().dir().join("skins")).unwrap();
            assert!(wire.starts_with(b"BHS1\x01\x09HarborFox"));
            assert_eq!(wire[15], u8::from(model == Model::Slim));
            for y in 8..16 {
                for x in 8..16 {
                    let off = 4 * (y * 64 + x);
                    let pixel = &rgba[off..off+4];
                    assert_eq!(&wire[16+off..20+off], &[255, pixel[0], pixel[1], pixel[2]]);
                }
            }
        }
    }
}

#[test]
fn independent_outfit_copies_survive_removal_and_restart() {
    let (_temp, m) = game();
    let (a, id) = add(&m);
    let bind = |seed| json!({"action":"setCape","account":a,"png":STANDARD.encode(image(32,seed))});
    let keep = || json!({"action":"keep","account":a,"id":id,"name":"Море"});
    call(&m,bind(88)).unwrap();
    let first=call(&m,keep()).unwrap()["items"][0]["id"].clone();
    let second=call(&m,keep()).unwrap()["items"][0]["id"].clone();
    assert_ne!(first,second);
    call(&m,bind(77)).unwrap();
    let third=call(&m,keep()).unwrap()["items"][0]["id"].clone();
    call(&m,json!({"action":"delete","account":a,"id":second})).unwrap();
    let data=m.data.clone();
    drop(m);
    let m=Manager::open(data).unwrap();
    let sprite=m.wardrobe(None).unwrap().game_outfit(Some(0)).unwrap().unwrap();
    assert_eq!(sprite.3,3);
    assert_eq!(sprite.6,Some(image(32,77)));
    for (entry,expected) in [(first,json!(STANDARD.encode(image(32,88)))),(json!(id),Value::Null),(third,json!(STANDARD.encode(image(32,77))))] {
        let v=call(&m,json!({"action":"select","account":a,"id":entry})).unwrap();
        assert_eq!(v["cape"],expected);
        assert_eq!(v["active"],entry);
    }
}

#[test]
fn d3_local_art_reopen_copy_delete_and_automatic_room_exchange() {
    let (tmp, m) = game();
    let account = status(&m)["account"].as_str().unwrap().to_owned();
    let base = m.data.clone();
    let dir = base.join("skins").join(&account);
    let skin = hd_fixture(101, 101, 173, true);
    let cape = hd_fixture(66, 51, 189, true);
    let input = tmp.path().join("original.png");
    fs::write(&input, &skin).unwrap();
    let (_, prepared) = io::load(&input).unwrap();
    assert_eq!(prepared.original.as_ref(), Some(&skin));
    let worn = call(&m, json!({"action":"dropWear","name":"Smaller","model":"slim",
        "account":account,"png":STANDARD.encode(&skin)})).unwrap();
    let slim = worn["active"].as_str().unwrap();
    let classic = call(&m, json!({"action":"wearModel", "account":account,"id":slim,"model":"classic"})).unwrap();
    let id = classic["active"].as_str().unwrap();
    assert_eq!(classic["items"][0]["model"], "classic");
    assert_eq!(io::read_detail(&dir.join(format!("{id}.bhsource"))).unwrap(), skin);
    let selected = call(&m, json!({"action":"setCape","account":account,"png":STANDARD.encode(&cape)})).unwrap();
    assert!(selected["hasCapeDetail"].as_bool().unwrap());
    assert_eq!(io::read_detail(&dir.join("cape-v1.bhsource")).unwrap(), cape);
    for _ in 0..2 {
        call(&m, json!({"action":"keep","account":account,"id":id,"name":"Copy"})).unwrap();
    }
    let saved = status(&m);
    let copy = saved["items"][0]["id"].as_str().unwrap();
    assert_ne!(copy, id);
    assert_eq!(io::read_detail(&dir.join(format!("{copy}.bhsource"))).unwrap(), skin);
    assert_eq!(io::read_detail(&dir.join(format!("{copy}.bhcoat-source"))).unwrap(), cape);
    assert!(call(&m, json!({"action":"setCape","account":account,"png":STANDARD.encode(&skin)})).is_err());
    assert_eq!(saved, status(&m));
    assert_eq!(m.room_skins(&room_profile()).0["skin"]["cape"], saved["cape"]);
    assert!(!dir.join("room-outfit-v2").exists());
    drop(m);
    let m = Manager::open(base).unwrap();
    let wire = m.room_skins(&room_profile()).0;
    assert_eq!(wire["skin"]["png"], STANDARD.encode(&prepared.canonical));
    assert_eq!(wire["skin"]["cape"], saved["cape"]);
    assert!(!wire.to_string().contains(&STANDARD.encode(&skin)));
    assert!(!wire.to_string().contains(&STANDARD.encode(&cape)));
    assert!(m.wardrobe(None).unwrap().sharing()["skin"].is_null());
    call(&m, json!({"action":"resetAppearance","account":account})).unwrap();
    assert!(m.room_skins(&room_profile()).0["skin"]["cape"].is_null());
    assert!(!dir.join("cape-v1.bhsource").exists());
    let state = call(&m, json!({"action":"select","account":account,"id":copy})).unwrap();
    assert_eq!(state["cape"], saved["cape"]);
    assert_eq!(state["capeDetail"], saved["capeDetail"]);
    assert_eq!(io::read_detail(&dir.join("cape-v1.bhsource")).unwrap(), cape);
    call(&m, json!({"action":"delete","account":account,"id":id})).unwrap();
    assert!(!dir.join(format!("{id}.bhsource")).exists());
    assert!(!dir.join(format!("{id}.bhcoat-source")).exists());
    assert_eq!(io::read_detail(&dir.join(format!("{copy}.bhsource"))).unwrap(), skin);
    assert_eq!(fs::read(input).unwrap(), skin);
    let mut w = m.wardrobe(None).unwrap();
    w.exchange_in_room();
    let outfit = w.game_outfit(None).unwrap().unwrap();
    assert_eq!(outfit.4, prepared.canonical);
    assert_eq!(outfit.5, Model::Classic);
    assert_eq!(outfit.6.unwrap(), bh_skin::local(cape, true).unwrap().canonical);
    assert!(w.may_share());
    assert!(!m.wardrobe(None).unwrap().may_share());
}

// External, disposable test only. The client must be started by the tester using
// this lease. No network access, production paths or game downloads in the test.
#[test]
#[ignore = "requires an external Forge test client, native UI interaction and fixture directory"]
fn development_real_wardrobe_session() {
    let dir = std::path::PathBuf::from(std::env::var_os("BH_OUTFIT_QA").unwrap());
    assert!(dir.is_absolute() && dir.is_dir());
    let (_temp, m) = game();
    let data = m.data.clone();
    let account = status(&m)["account"].clone();
    let lib=m.library(Some(profiles::Op::Create{
        optimize:false,name:"Development Test".into(),version:"1.20.1".into(),
        loader:"forge".into(),loader_version:Some("47.4.32".into()),
    })).unwrap();
    let p=profiles::get(&m.data,&lib.active).unwrap();
    let mut ids=vec![];
    for (name,model) in [("Azure","classic"), ("Amber","slim")] {
        let png=fs::read(dir.join(format!("{name}.png"))).unwrap();
        let state=call(&m,json!({"action":"add","account":account,"name":name,"png":STANDARD.encode(png),"model":model})).unwrap();
        ids.push(state["items"].as_array().unwrap().iter().find(|r| r["name"]==name).unwrap()["id"].clone());
    }
    call(&m,json!({"action":"select","account":account,"id":ids[0]})).unwrap();
    call(&m,json!({"action":"setCape","account":account,"png":STANDARD.encode(fs::read(dir.join("cape.png")).unwrap())})).unwrap();
    let root=m.data.join("instances").join(&p.id);
    let ctx=crate::Ctx::new(m.data.join("game")).unwrap();
    let mut args=vec!["-cp".into(),"libs".into(),"cpw.mods.bootstraplauncher.BootstrapLauncher".into()];
    let lease=crate::manager::coop::chat::attach(&m,&p,&root,&mut args).unwrap();
    let (render,error)=m.prepare_skins(&ctx,&p,&root,true).unwrap();
    assert!(render.is_none() && error.is_none(),"{error:?}");
    assert!(lease.skin_dir().join("local-player").is_file());
    let player=Player::read(&m.data,2048).unwrap();
    { let mut work=m.job(); work.playing=true;work.id=p.id.clone(); }
    m.start_outfits(&p,&player,Some(&lease),None);
    let mut notice=fs::File::create_new(dir.join("lease")).unwrap();
    std::io::Write::write_all(&mut notice,lease.skin_dir().to_str().unwrap().as_bytes()).unwrap();
    drop(notice);
    let mut seen=false;
    let mut before=0;
    for _ in 0..12000 {
        if m.wardrobe_revision()!=before {
            let state=status(&m);
            before=m.wardrobe_revision();
            let index=ids.iter().position(|v|v==&state["active"]);
            eprintln!("revision {before} selected {index:?}, room={}",m.bridge().in_room());
            assert!(!m.bridge().in_room() && !m.wardrobe(None).unwrap().may_share());
            seen |= index==Some(1);
        }
        if lease.skin_dir().join("done").exists() {break;}
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
    assert!(seen);
    let current=status(&m)["active"].clone();
    drop(lease);
    drop(m);
    std::thread::sleep(std::time::Duration::from_millis(300));
    let reopened=Manager::open(data).unwrap();
    assert_eq!(status(&reopened)["active"],current);
    assert_eq!(status(&reopened)["items"].as_array().unwrap().len(),2);
    eprintln!("Selection persisted after reopening the test profile.");
}

// The editor advertises loader previews, not installations. This test exercises
// the actual version gates and attach path without invoking a game download.
#[test]
fn development_routes_match_the_editor() {
    use crate::manager::coop::chat;
    let (_temp, m)=game();
    let mut total=0usize;
    let mut menus=0usize;
    for game in crate::manager::versions().unwrap() {
        for (loader,entry) in [
            ("vanilla","net.minecraft.client.main.Main"),
            ("forge","cpw.mods.bootstraplauncher.BootstrapLauncher"),
            ("fabric","net.fabricmc.loader.impl.launch.knot.KnotClient"),
            ("neoforge","net.neoforged.fml.startup.Client"),
        ] {
            let Ok(options)=m.loader_preview(&game.id,loader) else { continue; };
            if loader!="vanilla" && options.is_empty(){continue}
            let p=Profile{version:game.id.clone(),loader:loader.into(),loader_version:options.first().cloned(),..room_profile()};
            let menu=menu_version(&p);
            let player=projection::mapped_player(&p);
            let vanilla=loader=="vanilla" && widget_version(&game.id);
            let pack=loader=="vanilla" && render::supports_vanilla(&game.id);
            let csl=projection::allowed(&p);
            let mut args=vec!["-cp".into(),"libraries".into(),entry.into(),"--width".into(),"640".into()];
            let original=args.clone();
            let lease=chat::isolated_skin(&p,&mut args);
            assert_eq!(lease.is_some(), menu || vanilla, "{loader} {}",game.id);
            if let Some(lease)=lease {
                assert!(args[0].starts_with("-Dblockharbor.steam.chat="));
                assert_eq!(args[3],"org.blockharbor.widget.ChatButton");
                assert_eq!(args[4],entry);
                assert_eq!(args[6..],original[3..]);
                assert!(lease.outfit_channel().is_some());
            } else {
                assert_eq!(args,original);
            }
            if player { assert!(menu); }
            if loader=="forge" && game.id=="1.20.1" {assert!(player && menu && csl);}
            if let Some(path)=std::env::var_os("BH_REPORT_ROUTES") {
                use std::io::Write;
                let mut out=std::fs::OpenOptions::new().append(true).open(path).unwrap();
                writeln!(out,"{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}",game.id,loader,game.kind,options.len(),
                    options.first().map(String::as_str).unwrap_or(""),menu,player,vanilla,pack,csl).unwrap();
            }
            menus+=usize::from(menu);
            total+=1;
        }
    }
    assert!(menus>=80 && total>=1400,"{menus}/{total}");
    eprintln!("Verified {total} catalog routes, {menus} wardrobe bindings");
}

#[test]
fn development_forge_player_display_respects_provider_and_isolates_the_jvm() {
    let (_temp,m)=game();
    let _=add(&m);
    let ctx=crate::Ctx::new(m.data.join("game")).unwrap();
    let p=Profile{loader:"forge".into(),loader_version:Some("47.4.32".into()),..room_profile()};
    let root=m.data.join("instances").join(&p.id);
    fs::create_dir_all(root.join("mods")).unwrap();
    let other=root.join("mods/CustomSkinLoader.jar.disabled");
    fs::write(&other,b"leave disabled").unwrap();
    assert!(!render::direct_available(&root));
    fs::remove_file(other).unwrap();
    let mut args=vec!["-cp".into(),"libs".into(),"cpw.mods.bootstraplauncher.BootstrapLauncher".into()];
    let lease=crate::manager::coop::chat::attach(&m,&p,&root,&mut args).unwrap();
    let (render,error)=m.prepare_skins(&ctx,&p,&root,true).unwrap();
    assert!(render.is_none() && error.is_none(),"{error:?}");
    let dir=lease.skin_dir().to_owned();
    assert!(dir.join("local-player").is_file());
    assert!(fs::read(dir.join("skins")).unwrap().starts_with(b"BHS1\x01\x09HarborFox"));
    assert_eq!(fs::read_dir(root.join("mods")).unwrap().count(),0);
    assert!(!root.join("CustomSkinLoader").exists());
    drop(lease);
    assert!(!dir.exists());
}
