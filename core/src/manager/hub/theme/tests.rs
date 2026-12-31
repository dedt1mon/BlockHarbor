//! Real file/SQLite boundaries, independent of Windows picker availability.
use super::super::{tests::fixture, Manager, Op};
use super::*;

fn sample() -> Value {
    json!({
        "format": "BlockHarbor.theme", "version": 1, "season": "auto",
        "scale": 85, "fontFamily": "Segoe UI", "sidebarArt": false, "harborMotion": true,
        "detailColors": {"logo":"#010203","iconNotifications":"#000000","panel":"#FFFFFF"}
    })
}

fn decode(value: &Value) -> Result<Theme> {
    Theme::decode(&serde_json::to_vec(value).unwrap())
}

fn recipient(m: &Manager) {
    m.preferences("Local_684".into(), 1024).unwrap();
    m.hub(serde_json::from_value(json!({"kind":"save","value":{
        "language":"pt-BR","layout":"classic","minimize":true,"reduced":false,
        "windowSize":{"width":1600,"height":900},"fontFamily":"Tahoma",
        "scale":130,"sidebarArt":true,"harborMotion":false,
        "detailColors":{"sidebar":"#445566","iconMaps":"#0055ff","logo":"#112233"}
    }})).unwrap()).unwrap();
    profiles::save_key(&m.data, "uiSeason", "winter").unwrap();
}

#[test]
fn all_55_colors_round_trip_file_and_appear_after_restart() {
    let (dir, m, id) = fixture();
    recipient(&m);
    let mut input = sample();
    let mut colors = ControlColors::new();
    for (i, key) in TONES.into_iter().chain(CONTROL_TONES).enumerate() {
        colors.insert(key.to_owned(), format!("#{i:06x}"));
    }
    assert_eq!(colors.len(), 55);
    assert!(colors.contains_key("iconNotifications"));
    colors.insert("mainText".into(), "#FFFFFF".into());
    input["detailColors"] = json!(colors);
    for key in ["themeColor","surfaceColor","accentColor","textColor"] {
        input[key] = json!("#BbeE44");
    }
    let bytes = decode(&input).unwrap().encode().unwrap();
    let path = dir.path().join("BlockHarbor.bhtheme.json");
    theme_file::write_file(&m.data, &path, &bytes).unwrap();
    let saved = theme_file::read_file(&path).unwrap();
    assert_eq!(saved, bytes);
    assert_eq!(serde_json::from_slice::<Value>(&saved).unwrap(), input);
    let theme = Theme::decode(&saved).unwrap();
    assert_eq!(theme.encode().unwrap(), bytes);
    m.hub(Op::ApplyTheme { theme, language: "de".into() }).unwrap();
    let data = m.data.clone();
    drop(m);
    let next = Manager::open(data).unwrap();
    let settings = next.hub(Op::Preferences {}).unwrap();
    for key in ["detailColors","themeColor","surfaceColor","accentColor","textColor",
                "scale","sidebarArt","harborMotion","fontFamily"] {
        assert_eq!(settings[key], input[key], "{key}");
    }
    assert_eq!(settings["language"], "pt-BR");
    assert_eq!(settings["windowSize"], json!({"width":1600,"height":900}));
    let state = next.library(None).unwrap();
    assert_eq!(state.season, "auto");
    assert_eq!(state.active, id);
    assert_eq!(state.nickname, "Local_684");
    assert_eq!(state.memory_mb, 1024);
}

#[test]
fn r71_theme_preview_import_and_export_share_the_current_palette() {
    let (_dir, m, _) = fixture();
    recipient(&m);
    let mut legacy = sample();
    legacy["detailColors"] = json!({
        "topBarText":"#112233","topDivider":"#aa3400","mainText":"#222222","divider":"#cccccc",
        "sceneActive":"#446633","sceneActiveInk":"#336699","choice":"#ffff11","choiceText":"#151515",
        "sceneButton":"#121212","sceneButtonInk":"#fefefe","sceneShadow":"#90ffff"
    });
    let mut current = sample();
    current["detailColors"] = json!({
        "topBarIcons":"#112233","mainText":"#222222","divider":"#cccccc",
        "choice":"#ffff11","choiceText":"#151515","sceneButton":"#121212",
        "sceneButtonInk":"#fefefe","sceneShadow":"#90ffff"
    });
    let imported = decode(&legacy).unwrap();
    assert_eq!(json!(&imported), current);
    assert_eq!(imported.encode().unwrap(), decode(&current).unwrap().encode().unwrap());
    imported.apply(&m.data, "ru".into()).unwrap();
    assert_eq!(m.hub(Op::Preferences {}).unwrap()["detailColors"], current["detailColors"]);

    legacy["detailColors"]["topBarIcons"] = json!("#ba44cd");
    current["detailColors"]["topBarIcons"] = json!("#ba44cd");
    let export = serde_json::from_value(json!({"kind":"exportTheme","theme":legacy})).unwrap();
    let Op::ExportTheme { theme } = export else { panic!("unexpected operation") };
    assert_eq!(serde_json::from_slice::<Value>(&theme.encode().unwrap()).unwrap(), current);
    legacy["detailColors"] = json!({"topDivider":"#123456","sceneActive":"#654321","sceneActiveInk":"#123457"});
    assert!(decode(&legacy).unwrap().detail_colors.is_empty());
}

#[test]
fn empty_overrides_restore_inheritance_and_preserve_receiver_language() {
    let (_dir, m, _) = fixture();
    let mut v = sample();
    v["season"] = json!("autumn");
    v["accentColor"] = json!("#abcdef");
    decode(&v).unwrap().apply(&m.data, "ja".into()).unwrap();
    let mut clean = sample();
    clean["detailColors"] = json!({});
    clean["fontFamily"] = json!("");
    clean["scale"] = json!(150);
    decode(&clean).unwrap().apply(&m.data, "en".into()).unwrap();
    let prefs = m.hub(Op::Preferences {}).unwrap();
    assert!(prefs["detailColors"].is_null() && prefs["accentColor"].is_null());
    assert!(prefs["fontFamily"].is_null());
    assert_eq!(prefs["scale"], 150);
    assert_eq!(prefs["language"], "ja");
}

#[test]
fn codec_rejects_damaged_ambiguous_and_positional_input() {
    let valid = serde_json::to_vec(&sample()).unwrap();
    let mut marked = b"\xef\xbb\xbf".to_vec();
    marked.extend_from_slice(&valid);
    assert_eq!(json!(Theme::decode(&marked).unwrap()), sample());
    let mut bad = valid.clone();
    bad.pop();
    assert_eq!(Theme::decode(&bad).unwrap_err(), "themeJson");
    bad.push(0xff);
    assert!(Theme::decode(&bad).is_err());
    assert_eq!(Theme::decode(&vec![b' '; theme_file::MAX_BYTES+1]).unwrap_err(), "themeSize");
    let text = String::from_utf8(valid).unwrap();
    for duplicate in [
        text.replacen('{', r#"{"version":1,"#, 1),
        text.replace(r#""detailColors":{"#, r##""detailColors":{"logo":"#fff000","##),
        text.replace(r#""detailColors":{"#, r##""detailColors":{"\u006cogo":"#fff000","##),
        text.replace(r#""detailColors":{"#, r##""detailColors":{"sceneActive":"#fff000","sceneActive":"#aaaaaa","##),
    ] {
        assert_ne!(duplicate, text);
        assert_eq!(Theme::decode(duplicate.as_bytes()).unwrap_err(), INVALID);
    }
    let array = json!(["BlockHarbor.theme",1,"auto","",100,true,false,{},
                       "#abc123","#abc123","#abc123","#abc123"]);
    assert!(decode(&array).is_err());
    assert!(Theme::decode(format!("{text} {text}").as_bytes()).is_err());
}

#[test]
fn codec_rejects_unrelated_settings_and_untrusted_values() {
    for (field, value, expected) in [
        ("version", json!(2), "themeVersion"),
        ("version", json!(0), "themeVersion"),
        ("version", json!("1"), INVALID),
        ("format", json!("BlockHarbor.pack"), INVALID),
        ("season", json!("midnight"), INVALID),
        ("scale", json!(105), "themeScale"),
        ("scale", json!(0), "themeScale"),
        ("harborMotion", json!(1), INVALID),
        ("sidebarArt", Value::Null, INVALID),
        ("textColor", Value::Null, INVALID),
        ("themeColor", json!("red"), "themeColors"),
        ("detailColors", json!({"activeTab":"#00ffff"}), "themeColors"),
        ("detailColors", json!({"topBarText":"#invalid"}), "themeColors"),
        ("detailColors", json!({"topBarText":"#abcdef","topBarIcons":"#bad"}), "themeColors"),
        ("detailColors", json!({"sceneActiveExtra":"#ffffff"}), "themeColors"),
        ("detailColors", json!({"iconMods":"#f00"}), "themeColors"),
        ("detailColors", json!({"mainText":"#12gg44"}), "themeColors"),
        ("detailColors", json!({"logo":"#aabbccff"}), "themeColors"),
        ("detailColors", json!({"iconNotifications":"url(x)"}), "themeColors"),
        ("language", json!("de"), INVALID),
        ("nickname", json!("Other"), INVALID),
        ("windowSize", json!({"width":640,"height":360}), INVALID),
        ("profiles", json!([]), INVALID),
        ("background", json!("C:\\Users\\Other\\private.jpg"), INVALID),
        ("crop", json!({"zoom":2}), INVALID),
        ("path", json!("../other.json"), INVALID),
        ("extra", Value::Null, INVALID),
    ] {
        let mut v = sample();
        v[field] = value;
        assert_eq!(decode(&v).unwrap_err(), expected, "{field}");
    }
    for name in [" name", "name ", "a\nfont", "x;url(x)", "C:\\Fonts\\a.ttf",
                 "/home/test/font", "https://host/font", "x\u{202e}y", &"a".repeat(129)] {
        let mut v = sample();
        v["fontFamily"] = json!(name);
        assert_eq!(decode(&v).unwrap_err(), "themeFont");
    }
    for key in sample().as_object().unwrap().keys() {
        let mut v = sample();
        v.as_object_mut().unwrap().remove(key);
        assert_eq!(decode(&v).unwrap_err(), INVALID, "missing {key}");
    }
}

#[test]
fn application_revalidates_after_font_resolution() {
    let (_dir, m, _) = fixture();
    recipient(&m);
    let before = m.hub(Op::Preferences {}).unwrap();
    let mut changed = decode(&sample()).unwrap();
    changed.font_family = "../unexpected.ttf".into();
    assert_eq!(changed.encode().unwrap_err(), "themeFont");
    assert_eq!(changed.apply(&m.data, "ru".into()).unwrap_err(), "themeFont");
    assert_eq!(m.hub(Op::Preferences {}).unwrap(), before);
    assert_eq!(m.library(None).unwrap().season, "winter");
}

#[test]
fn season_failure_rolls_back_every_appearance_record() {
    let (_dir, m, _) = fixture();
    recipient(&m);
    let db = profiles::open(&m.data).unwrap();
    let snapshot = || {
        let mut stmt = db.prepare("SELECT key, value FROM settings ORDER BY key").unwrap();
        let rows = stmt.query_map([], |row| {
            Ok((row.get::<_,String>(0)?, row.get::<_,String>(1)?))
        }).unwrap();
        rows.collect::<rusqlite::Result<Vec<_>>>().unwrap()
    };
    let before = snapshot();
    // Fail on the last write, after base, 85% flag, font, colour maps and motion.
    db.execute_batch("CREATE TRIGGER reject_theme BEFORE UPDATE ON settings
        WHEN NEW.key='uiSeason' BEGIN SELECT RAISE(ABORT,'simulated write error'); END;").unwrap();
    let apply = || decode(&sample()).unwrap().apply(&m.data, "de".into());
    assert_eq!(apply().unwrap_err(), COMMIT);
    assert_eq!(snapshot(), before);
    db.execute_batch("DROP TRIGGER reject_theme;").unwrap();
    assert_eq!(apply().unwrap(), json!(true));
    assert_ne!(snapshot(), before);
    assert_eq!(profiles::setting(&db, "uiSeason").unwrap().as_deref(), Some("auto"));
}
