use super::*;
use ::zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};
use std::io::Write;

const META: &str = r#"{"pack":{"pack_format":34,"description":[{"text":"§bЗимний "},{"text":"порт","extra":[{"text":" 🌊"}]}]}}"#;
const ASSET: &str = "assets/minecraft/lang/ru_ru.json";
static IDLE: AtomicBool = AtomicBool::new(false);

fn archive(path: &Path, entries: &[(&str, &[u8])]) {
    let mut writer = ZipWriter::new(File::create(path).unwrap());
    for (name, data) in entries {
        writer
            .start_file(
                *name,
                SimpleFileOptions::default().compression_method(CompressionMethod::Stored),
            )
            .unwrap();
        writer.write_all(data).unwrap();
    }
    writer.finish().unwrap();
}

fn parse(fields: &str, game: &str) -> Result<Info> {
    resource::parse(
        format!(r#"{{"pack":{{"description":"Проверка",{fields}}}}}"#).as_bytes(),
        game,
    )
}

#[test]
fn legacy_and_current_game_versions_use_resource_not_data_format() {
    for (game, n) in [
        ("1.8.9", 1),
        ("1.12.2", 3),
        ("1.16.5", 6),
        ("1.18.2", 8),
        ("1.19.2", 9),
        ("1.19.3", 12),
        ("1.19.4", 13),
        ("1.20.1", 15),
        ("1.20.4", 22),
        ("1.20.6", 32),
        ("1.21.1", 34),
        ("1.21.2", 42),
        ("1.21.4", 46),
        ("1.21.5", 55),
        ("1.21.6", 63),
        ("1.21.8", 64),
    ] {
        let info = parse(&format!(r#""pack_format":{n}"#), game).unwrap();
        assert_eq!(info.format, n.to_string());
        assert!(info.warnings.is_empty(), "{game}");
    }
    let data = parse(r#""pack_format":48"#, "1.21.1").unwrap();
    assert!(data.warnings[0].contains("34"));
    let range = r#""pack_format":34,"supported_formats":[15,46]"#;
    assert!(!parse(range, "1.20.1").unwrap().warnings.is_empty());
    assert!(parse(range, "1.21.4").unwrap().warnings.is_empty());
    let range = r#""pack_format":34,"supported_formats":{"min_inclusive":18,"max_inclusive":46}"#;
    assert_eq!(parse(range, "1.21.1").unwrap().format, "18–46");
    assert!(!parse(range, "unknown").unwrap().warnings.is_empty());
}

#[test]
fn modern_inclusive_ranges_keep_minor_version_and_warn_on_mismatch() {
    for (game, major, minor) in [
        ("1.21.9", 69, 0),
        ("1.21.11", 75, 0),
        ("26.1.2", 84, 0),
        ("26.2", 88, 0),
        ("26.3", 97, 1),
        ("26.4.1", 104, 0),
    ] {
        let fields = format!(r#""min_format":[{major},{minor}],"max_format":[{major},{minor}]"#);
        let info = parse(&fields, game).unwrap();
        assert!(info.warnings.is_empty(), "{game}");
        assert_eq!(info.format, format!("{major}.{minor}"));
    }
    assert!(parse(r#""min_format":97,"max_format":97"#, "26.3")
        .unwrap()
        .warnings
        .is_empty());
    assert!(!parse(r#""min_format":[97,2],"max_format":97"#, "26.3")
        .unwrap()
        .warnings
        .is_empty());
    let mixed = r#""pack_format":34,"supported_formats":[15,64],"min_format":15,"max_format":84"#;
    assert!(parse(mixed, "26.1").unwrap().warnings.is_empty());
    assert!(parse(mixed, "1.21.1").unwrap().warnings.is_empty());
    assert!(!parse(r#""pack_format":34"#, "1.21.11")
        .unwrap()
        .warnings
        .is_empty());
}

#[test]
fn ambiguous_metadata_and_invalid_ranges_refused() {
    for fields in [
        r#""pack_format":0"#,
        r#""pack_format":"34""#,
        r#""pack_format":34,"pack_format":48"#,
        r#""min_format":84"#,
        r#""min_format":97,"max_format":84"#,
        r#""pack_format":34,"supported_formats":[47,34]"#,
        r#""min_format":[],"max_format":104"#,
    ] {
        assert!(parse(fields, "1.21.1").is_err(), "{fields}");
    }
    for raw in [
        r#"{}"#,
        r#"{"pack":{"pack_format":34}}"#,
        r#"{"pack":{},"pack":{"description":"test","pack_format":34}}"#,
    ] {
        assert!(resource::parse(raw.as_bytes(), "1.21.1").is_err());
    }
}

#[test]
fn metadata_is_rendered_as_plain_text_and_icon_reencoded() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("Мой зимний порт.zip");
    let mut image = vec![];
    let mut encoder = png::Encoder::new(&mut image, 2, 2);
    encoder.set_color(png::ColorType::Grayscale);
    encoder.set_depth(png::BitDepth::Eight);
    encoder
        .add_text_chunk("Tag".into(), "hidden!".into())
        .unwrap();
    let mut writer = encoder.write_header().unwrap();
    writer.write_image_data(&[100; 4]).unwrap();
    writer.finish().unwrap();
    archive(
        &path,
        &[
            ("pack.mcmeta", META.as_bytes()),
            (ASSET, b"{}"),
            ("pack.png", &image),
        ],
    );
    let info = zip(&path, Kind::Resource, "1.21.1", &IDLE).unwrap();
    assert_eq!(info.description, "Зимний порт 🌊");
    assert!(info.warnings.is_empty());
    let thumb = info.icon.unwrap();
    let bytes = STANDARD
        .decode(thumb.strip_prefix("data:image/png;base64,").unwrap())
        .unwrap();
    assert!(!bytes.windows(7).any(|s| s == b"hidden!"));
    assert!(zip(&path, Kind::Shader, "1.21.1", &IDLE).is_err());
}

#[test]
fn custom_entity_models_in_an_overlay_have_a_dependency_hint() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("Модели.zip");
    archive(
        &path,
        &[
            ("pack.mcmeta", META.as_bytes()),
            ("21-2/assets/minecraft/optifine/cem/bat.jem", b"{}"),
            ("21-2/assets/minecraft/optifine/cem/bat.jpm", b"{}"),
        ],
    );
    let info = zip(&path, Kind::Resource, "1.21.1", &IDLE).unwrap();
    assert_eq!(info.warnings.len(), 1);
    assert!(info.warnings[0].contains("Entity Model Features"));
}

#[test]
fn shader_must_have_root_shaders_but_not_mcmeta() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("Рассвет.zip");
    archive(
        &path,
        &[
            ("shaders/world0/main.fsh", b"fragment"),
            ("shaders/main.csh", b"compute"),
            ("shaders/lib/light.glsl", b"light"),
        ],
    );
    let found = zip(&path, Kind::Shader, "1.21.1", &IDLE).unwrap();
    assert!(found.format.is_empty() && found.warnings.is_empty());
    assert!(zip(&path, Kind::Resource, "1.21.1", &IDLE).is_err());
    for name in [
        "pack/shaders/main.fsh",
        "assets/minecraft/shaders/core/xyz.fsh",
        "README.txt",
    ] {
        archive(&path, &[(name, b"file")]);
        assert!(zip(&path, Kind::Shader, "1.21.1", &IDLE).is_err());
    }
    archive(&path, &[("shaders/main.fsh", b"")]);
    assert!(zip(&path, Kind::Shader, "1.21.1", &IDLE).is_err());
}

#[test]
fn zip_rejects_nested_metadata_datapacks_mods_ambiguous_names_and_programs() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("Example.zip");
    for name in [
        "../escape.json",
        "assets/./path",
        "assets/Aux.txt",
        "assets/test:stream",
        "installer.ExE",
        "folder/module.dll",
        "mods/Some.JaR.disabled",
        "assets/path/v.ps1",
        "start.cmd",
        "Run.VBS",
        "test.docm",
        "modrinth.index.json",
        "fabric.mod.json",
        "assets/MINECRAFT/lang/ru_ru.json",
    ] {
        archive(
            &path,
            &[
                ("pack.mcmeta", META.as_bytes()),
                (ASSET, b"{}"),
                (name, b"x"),
            ],
        );
        assert!(
            zip(&path, Kind::Resource, "1.21.1", &IDLE).is_err(),
            "{name}"
        );
    }
    archive(
        &path,
        &[
            ("outer/pack.mcmeta", META.as_bytes()),
            ("outer/assets/a/test", b"x"),
        ],
    );
    assert!(zip(&path, Kind::Resource, "1.21.1", &IDLE)
        .unwrap_err()
        .contains("вложенной"));
    archive(
        &path,
        &[
            ("pack.mcmeta", META.as_bytes()),
            ("data/demo/functions/test.mcfunction", b"say hi"),
        ],
    );
    assert!(zip(&path, Kind::Resource, "1.21.1", &IDLE)
        .unwrap_err()
        .contains("Датапаки"));
    let mut writer = ZipWriter::new(File::create(&path).unwrap());
    writer
        .start_file("shaders/main.vsh", SimpleFileOptions::default())
        .unwrap();
    writer.write_all(b"shader").unwrap();
    writer
        .add_symlink("shaders/link", "outside", SimpleFileOptions::default())
        .unwrap();
    writer.finish().unwrap();
    assert!(zip(&path, Kind::Shader, "1.21.1", &IDLE).is_err());
}

#[test]
fn crc_checked_for_asset_bodies_limits_and_cancellation() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("Example.zip");
    archive(
        &path,
        &[("pack.mcmeta", META.as_bytes()), (ASSET, b"content-unique")],
    );
    let mut data = fs::read(&path).unwrap();
    let pos = data
        .windows(14)
        .position(|w| w == b"content-unique")
        .unwrap();
    data[pos] ^= 1;
    fs::write(&path, data).unwrap();
    assert!(zip(&path, Kind::Resource, "1.21.1", &IDLE).is_err());
    assert_eq!(
        zip(&path, Kind::Resource, "1.21.1", &AtomicBool::new(true)).unwrap_err(),
        CANCELLED
    );
    let oversize = vec![b' '; MAX_META as usize + 1];
    archive(&path, &[("pack.mcmeta", &oversize), (ASSET, b"file")]);
    assert!(zip(&path, Kind::Resource, "1.21.1", &IDLE).is_err());
    let many = vec![
        Entry {
            name: "x".into(),
            size: MAX_FILE
        };
        5
    ];
    assert!(Contents::inspect(&many, &IDLE).is_err());
}

#[test]
fn folder_and_zip_match_even_for_unicode_with_spaces() {
    let temp = tempfile::tempdir().unwrap();
    let dir = temp.path().join("Порт 雪");
    fs::create_dir_all(dir.join("assets/minecraft/lang")).unwrap();
    fs::write(dir.join("pack.mcmeta"), META).unwrap();
    fs::write(dir.join(ASSET), b"{}").unwrap();
    let (info, size) = folder(&dir, Kind::Resource, "1.21.1", &IDLE).unwrap();
    assert_eq!(size, META.len() as u64 + 2);
    assert_eq!(info.description, "Зимний порт 🌊");
    let path = temp.path().join("Порт.zip");
    archive(&path, &[("pack.mcmeta", META.as_bytes()), (ASSET, b"{}")]);
    assert_eq!(info, zip(&path, Kind::Resource, "1.21.1", &IDLE).unwrap());
    fs::hard_link(dir.join(ASSET), temp.path().join("linked")).unwrap();
    assert!(folder(&dir, Kind::Resource, "1.21.1", &IDLE).is_err());
}

#[cfg(unix)]
#[test]
fn linked_folder_never_follows_the_target() {
    let temp = tempfile::tempdir().unwrap();
    let dir = temp.path().join("Sky");
    fs::create_dir_all(dir.join("shaders")).unwrap();
    fs::write(dir.join("shaders/final.vsh"), b"source").unwrap();
    assert!(folder(&dir, Kind::Shader, "1.21.1", &IDLE).is_ok());
    std::os::unix::fs::symlink(temp.path(), dir.join("shaders/shared")).unwrap();
    assert!(folder(&dir, Kind::Shader, "1.21.1", &IDLE).is_err());
}
