use super::*;
use std::io::Read;
const WIDE: &[u8] = include_bytes!("../../../../../docs/Dev13-Classic-64x32.png");
const SLIM: &[u8] = include_bytes!("../../../../../docs/Dev13-Slim-64x64.png");
const HARBOR: &str = "69646194c8de3215909028027f4c1393";
fn mount(path: &Path) -> Lease {
    begin(path, "1.20.1", HARBOR, WIDE, Model::Classic).unwrap()
}

#[test]
fn slot_matches_java_hash_sign_and_vanilla_transition() {
    for (id, name, modern, old) in [
        (HARBOR, "HarborFox", "slim/alex", "steve"),
        (
            "5627dd98e6be3c21b8a8e92344183641",
            "Steve",
            "wide/efe",
            "alex",
        ),
        (
            "59176d339e8e3c62934f2886c82a622b",
            "DedTimon",
            "slim/zuri",
            "steve",
        ),
        (
            "2909d27fffcf336baf7ab29b8807ba30",
            "aa0",
            "slim/noor",
            "alex",
        ),
    ] {
        let uuid = uuid::Uuid::parse_str(id).unwrap();
        let player = crate::manager::Player {
            nickname: name.into(),
            memory_mb: 2048,
        };
        assert_eq!(player.uuid(), id);
        assert_eq!(slot(uuid, 9).0, old);
        assert_eq!(slot(uuid, 12).0, format!("player/{modern}"));
    }
    assert!(!supported("1.7.10"));
    assert!(!supported("future"));
}

#[test]
fn one_local_texture_and_exact_pack_format_for_each_generation() {
    for (v, format, slot) in [
        ("1.8.9", 1, "steve"),
        ("1.12.2", 3, "steve"),
        ("1.13.2", 4, "steve"),
        ("1.19.2", 9, "steve"),
        ("1.19.3", 12, "player/slim/alex"),
        ("1.20.1", 15, "player/slim/alex"),
        ("1.21.1", 34, "player/slim/alex"),
        ("1.21.11", 75, "player/slim/alex"),
        ("26.1.2", 84, "player/slim/alex"),
    ] {
        let t = tempfile::tempdir().unwrap();
        let root = t.path();
        let lease = begin(root, v, HARBOR, SLIM, Model::Slim).unwrap();
        let m = Mount::read(root).unwrap().unwrap();
        let mut zip =
            zip::ZipArchive::new(fs::File::open(root.join("resourcepacks").join(&m.file)).unwrap())
                .unwrap();
        assert_eq!(zip.len(), 2);
        let meta: Value = serde_json::from_reader(zip.by_name("pack.mcmeta").unwrap()).unwrap();
        if format >= 65 {
            assert_eq!(meta["pack"]["min_format"], json!([format, 0]));
            assert_eq!(meta["pack"]["max_format"], json!([format, 0]));
        } else {
            assert_eq!(meta["pack"]["pack_format"], format);
        }
        let mut tex = vec![];
        zip.by_name(&format!("assets/minecraft/textures/entity/{slot}.png"))
            .unwrap()
            .read_to_end(&mut tex)
            .unwrap();
        assert!(!legacy(&normalize(&tex).unwrap()));
        drop(zip);
        let id = if format <= 3 {
            m.file.clone()
        } else {
            format!("file/{}", m.file)
        };
        assert_eq!(
            options(root).unwrap().unwrap(),
            format!("resourcePacks:[\"{id}\"]\n")
        );
        drop(lease);
        assert!(!root.join("options.txt").exists());
        assert!(!root.join("resourcepacks").join(m.file).exists());
        assert!(!root.join(MARKER).exists());
    }
}

#[test]
fn options_roundtrip_without_replacing_user_packs_or_unrelated_settings() {
    for before in [
        "",
        "gamma:0.7",
        "\u{feff}music:0\r\n",
        "lang:ru_ru\nresourcePacks:[ ]",
        "resourcePacks:[ \"vanilla\", \"file/Пак.zip\" ]\r\nfov:0.1\r\n",
    ] {
        let t = tempfile::tempdir().unwrap();
        let root = t.path();
        fs::create_dir(root.join("resourcepacks")).unwrap();
        let user = root.join("resourcepacks/Пак.zip");
        fs::write(&user, b"user pack").unwrap();
        fs::write(root.join("options.txt"), before).unwrap();
        let lease = mount(root);
        let copy = root.join("copy");
        fs::copy(root.join("options.txt"), &copy).unwrap();
        clean_seed(root, &copy).unwrap();
        assert_eq!(fs::read_to_string(&copy).unwrap(), before);
        assert!(begin(root, "1.20.1", HARBOR, SLIM, Model::Slim).is_err());
        drop(lease);
        assert_eq!(
            fs::read_to_string(root.join("options.txt")).unwrap(),
            before
        );
        assert_eq!(fs::read(&user).unwrap(), b"user pack");
    }
}

#[test]
fn recovery_removes_only_our_entry_after_game_rewrites_and_reorders_options() {
    let t = tempfile::tempdir().unwrap();
    let root = t.path();
    let lease = mount(root);
    let m = Mount::read(root).unwrap().unwrap();
    let changed=format!("gamma:1.0\r\nresourcePacks:[\"file/{}\",\"file/Custom.zip\"]\r\nincompatibleResourcePacks:[\"file/Custom.zip\",\"{}\"]\r\n",m.file,m.file);
    fs::write(root.join("options.txt"), changed).unwrap();
    remove_stale(root).unwrap();
    drop(lease);
    assert_eq!(options(root).unwrap().unwrap(),"gamma:1.0\r\nresourcePacks:[\"file/Custom.zip\"]\r\nincompatibleResourcePacks:[\"file/Custom.zip\"]\r\n");
    assert!(!root.join(MARKER).exists());
    assert!(!root.join("resourcepacks").join(m.file).exists());
}

#[test]
fn malformed_settings_and_external_changes_are_preserved() {
    let t = tempfile::tempdir().unwrap();
    let root = t.path();
    for raw in [
        "resourcePacks:not-json",
        "resourcePacks:[]\nresourcePacks:[]",
        "incompatibleResourcePacks:{}",
    ] {
        fs::write(root.join("options.txt"), raw).unwrap();
        assert!(begin(root, "1.20.1", HARBOR, SLIM, Model::Slim).is_err());
        assert_eq!(options(root).unwrap().unwrap(), raw);
        assert!(!root.join(MARKER).exists());
    }
    fs::remove_file(root.join("options.txt")).unwrap();
    let lease = mount(root);
    let m = Mount::read(root).unwrap().unwrap();
    let zip = root.join("resourcepacks").join(m.file);
    fs::write(&zip, b"external").unwrap();
    drop(lease);
    assert!(remove_stale(root).is_err());
    assert_eq!(fs::read(&zip).unwrap(), b"external");
    assert!(root.join(MARKER).exists());
}

#[test]
fn legacy_limb_mirroring_and_arm_uv_conversion_preserve_faces() {
    let mut src = vec![0u8; 64 * 32 * 4];
    for y in 0..32 {
        for x in 0..64 {
            let p = 4 * (y * 64 + x);
            src[p..p + 4].copy_from_slice(&[x as u8, y as u8, 0, 255]);
        }
    }
    let mut buf = vec![];
    let mut enc = png::Encoder::new(&mut buf, 64, 32);
    enc.set_color(png::ColorType::Rgba);
    enc.set_depth(png::BitDepth::Eight);
    let mut writer = enc.write_header().unwrap();
    writer.write_image_data(&src).unwrap();
    writer.finish().unwrap();
    let slim = texture::adapt(&buf, Model::Classic, Model::Slim).unwrap();
    let wide = texture::adapt(&slim, Model::Slim, Model::Classic).unwrap();
    for (png, arm) in [(slim, 3usize), (wide, 4usize)] {
        let mut out = vec![0; 64 * 64 * 4];
        png::Decoder::new(Cursor::new(png))
            .read_info()
            .unwrap()
            .next_frame(&mut out)
            .unwrap();
        let red = |x: usize, y: usize| out[(y * 64 + x) * 4];
        assert_eq!(red(20, 52), 7); // left leg is mirrored
        assert_eq!(red(36, 52), 47);
        assert_eq!(red(44, 20), 44);
        assert_eq!(red(44 + arm, 20), 48);
        assert_eq!(red(48 + arm, 20), 52);
        assert_eq!(out[(8 * 64 + 40) * 4 + 3], 0);
    }
}

fn skin_pixels(pixels: &[[u8; 4]]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut enc = png::Encoder::new(&mut out, 64, 64);
    enc.set_color(png::ColorType::Rgba);
    enc.set_depth(png::BitDepth::Eight);
    let mut w = enc.write_header().unwrap();
    w.write_image_data(pixels.as_flattened()).unwrap();
    w.finish().unwrap();
    normalize(&out).unwrap()
}

#[test]
fn padded_legacy_canvas_repairs_base_holes_preserves_black_and_transparent_overlays() {
    let mut src = vec![[0; 4]; 64 * 64];
    let color = [182, 144, 91, 255];
    let black = [0, 0, 0, 255];
    for y in 16..32 {
        src[y * 64 + 40..y * 64 + 56].fill(color);
    }
    src[29 * 64 + 45] = [0; 4];
    src[31 * 64 + 46] = black;
    src[36 * 64 + 45] = [50, 70, 80, 90];
    let png = skin_pixels(&src);
    for model in [Model::Classic, Model::Slim] {
        let image = texture::rgba(&png, Model::Classic, model).unwrap();
        let (pixels, _) = image.as_chunks::<4>();
        assert_eq!(pixels[29 * 64 + 45], color);
        assert_eq!(pixels[29 * 64 + 36], color);
        assert_eq!(
            pixels[31 * 64 + 44 + if model == Model::Slim { 1 } else { 2 }],
            black
        );
        assert_eq!(pixels[37 * 64 + 45], [0; 4]);
        if model == Model::Classic {
            assert_eq!(pixels[36 * 64 + 45], [50, 70, 80, 90]);
        }
    }
    // The canonical wardrobe and Steam images stay unchanged.
    assert_eq!(normalize(&png).unwrap(), skin_pixels(&src));
}

#[test]
fn slim_layout_has_consistent_uv_in_the_projected_png_and_java_frame() {
    let mut src = vec![[0; 4]; 64 * 64];
    for (x, y) in [(40, 16), (32, 48)] {
        for j in 4..16 {
            for i in 0..14 {
                src[(y + j) * 64 + x + i] = [150 + i as u8, 40, 30, 255];
            }
        }
    }
    let png = skin_pixels(&src);
    let wide = texture::adapt(&png, Model::Classic, Model::Classic).unwrap();
    let colors = texture::rgba(&wide, Model::Classic, Model::Classic).unwrap();
    for (x, y) in [(40, 16), (32, 48)] {
        for (dst, source) in [(4, 4), (8, 7), (12, 11), (15, 13)] {
            assert_eq!(colors[4 * ((y + 8) * 64 + x + dst)], 150 + source);
        }
    }
    let file = tempfile::tempdir().unwrap();
    let root = file.path();
    let row = Texture {
        cape: None,
        hd_skin: None,
        hd_cape: None,
        nick: "TestHost",
        png: &png,
        model: Model::Classic,
    };
    // The local texture provider is not installed in this fixture. Check
    // the exact render data shared by both paths, including the Java frame.
    legacy_skins(root, &[row]).unwrap();
    let frame = fs::read(root.join("skins")).unwrap();
    let index = 5 + 1 + 8 + 1 + 4 * (24 * 64 + 55);
    assert_eq!(&frame[index..index + 4], &[255, 163, 40, 30]);
    assert_eq!(normalize(&wide).unwrap(), wide);
}

#[test]
fn hd_legacy_limbs_use_the_whole_face_and_never_fill_clothing_alpha() {
    const S: usize = 4;
    const W: usize = 64*S;
    let mut image = [0x12,0x24,0x55,0xff].repeat(W*W/2);
    let at = |x:usize,y:usize| 4*(y*W+x);
    let from = at(44*S,20*S);
    image[from..from+4].copy_from_slice(&[0x21,0x43,0x65,0xff]);
    let png = texture::encode(&image,W as u32).unwrap();
    let canonical = bh_skin::import(&png).unwrap();
    let prepared = prewarm(&png, &canonical, Some(Model::Classic), true).unwrap();
    let mut budget = W*W*4;
    let (scale, skin)=display(&canonical,Some(Model::Classic),Some(&prepared),true,&mut budget).unwrap();
    assert_eq!(scale,S);
    assert_eq!(budget,0);
    let to=at(40*S-1,52*S);
    assert_eq!(&skin[to..to+4],&[255,0x21,0x43,0x65]);
    assert_eq!(skin[at(48*S,52*S)],0);
    // Insufficient budget for the next row must leave its compact skin.
    assert_eq!(display(&canonical,Some(Model::Classic),Some(&prepared),true,&mut budget).unwrap().0,1);
}

#[test]
fn hd_projection_preserves_one_texel_on_both_game_paths_and_clears_the_cape() {
    const WIDTH: usize=2048;
    let mut skin=[13,101,220,255].repeat(WIDTH*WIDTH);
    let face=4*(8*32*WIDTH+8*32);
    let mark=[91,246,177,255];
    skin[face..face+4].copy_from_slice(&mark);
    let png=texture::encode(&skin,WIDTH as u32).unwrap();
    drop(skin);
    let mut cloak=[5,173,29,255].repeat(WIDTH*WIDTH/2);
    let back=4*(32*WIDTH+32);
    let translucent=[190,8,90,66];
    cloak[back..back+4].copy_from_slice(&translucent);
    let cape=texture::encode(&cloak,WIDTH as u32).unwrap();
    drop(cloak);
    let base=bh_skin::import(&png).unwrap();
    let compact_cape=bh_skin::import(&cape).unwrap();
    let skin_detail = prewarm(&png, &base, Some(Model::Slim), true).unwrap();
    let cape_detail = prewarm(&cape, &compact_cape, None, true).unwrap();
    assert!(skin_detail.len() >= WIDTH * WIDTH * 4);
    let wearer=|| Texture {
        nick:"Alice", png:&base, cape:Some(&compact_cape), model:Model::Slim,
        hd_skin:Some(&skin_detail), hd_cape:Some(&cape_detail),
    };
    let guest=|| Texture {
        nick:"Bobby", png:&base, cape:None, model:Model::Classic,
        hd_skin:None, hd_cape:Some(&cape_detail),
    };
    let temp=tempfile::tempdir().unwrap();
    let dir=temp.path();
    legacy_skins(dir,&[wearer(),guest()]).unwrap();
    let frame=fs::read(dir.join("skins")).unwrap();
    assert_eq!(&frame[..13],b"BHS2\x02\x05Alice\x03\x20");
    assert_eq!(&frame[13+face..17+face], &[255,91,246,177]);
    let p=13+WIDTH*WIDTH*4;
    assert_eq!(frame[p],32);
    assert_eq!(&frame[p+1+back..p+5+back], &[66,190,8,90]);
    let guest_at=p+1+WIDTH*WIDTH*2;
    assert_eq!(&frame[guest_at..guest_at+8],b"\x05Bobby\x00\x01");
    assert_eq!(frame.len(),guest_at+8+64*64*4);
    drop(frame);
    legacy_skins(dir,&[]).unwrap();
    assert_eq!(&fs::read(dir.join("skins")).unwrap(),b"BHS1\0");
    super::super::configure_local(dir,true).unwrap();
    let publish=|root:&Path, rows:&[Texture<'_>]| super::super::refresh(root,rows,|_|Ok(()));
    let mod_skin = prewarm(&png, &base, Some(Model::Slim), false).unwrap();
    let mod_cape = prewarm(&cape, &compact_cape, None, false).unwrap();
    let provider = Texture {
        hd_skin: Some(&mod_skin), hd_cape: Some(&mod_cape),
        ..wearer()
    };
    project_using(dir,&[provider,guest()],publish).unwrap();
    let site=dir.join(SITE);
    let data: Value=serde_json::from_slice(&fs::read(site.join("Alice.json")).unwrap()).unwrap();
    for (name,index,expected,height) in [
        (&data["skins"]["slim"],face,mark,2048),
        (&data["cape"],back,translucent,1024),
    ] {
        let contents=fs::read(site.join("textures").join(name.as_str().unwrap())).unwrap();
        let mut reader=png::Decoder::new(Cursor::new(&contents)).read_info().unwrap();
        assert_eq!((reader.info().width,reader.info().height),(2048,height));
        let mut pixels=vec![0;reader.output_buffer_size().unwrap()];
        reader.next_frame(&mut pixels).unwrap();
        assert_eq!(&pixels[index..index+4],&expected);
    }
    let old_cape=site.join("textures").join(data["cape"].as_str().unwrap());
    project_using(dir,&[guest()],publish).unwrap();
    assert!(!old_cape.exists() && !site.join("Alice.json").exists());
    project_using(dir,&[],publish).unwrap();
    assert_eq!(fs::read_dir(site.join("textures")).unwrap().count(),0);
}

#[test]
fn hd_mismatch_keeps_standard_and_corrupt_detail_cannot_replace_it() {
    let source=texture::encode(&[244,15,7,255].repeat(128*128),128).unwrap();
    let another=normalize(SLIM).unwrap();
    let mut budget=HD_BYTES;
    let model=Some(Model::Slim);
    let base=bh_skin::import(&source).unwrap();
    let detail=prewarm(&source,&base,model,true).unwrap();
    assert!(prewarm(&source,&another,model,true).is_none());
    assert!(prewarm(&source[..26],&base,model,true).is_none());
    assert!(!detail.matches(&base,model,false));
    assert!(!detail.matches(&base,Some(Model::Classic),true));
    assert!(!detail.matches(&base,None,true));
    let (scale,argb)=display(&another,model,Some(&detail),true,&mut budget).unwrap();
    assert_eq!(scale,1);
    let mut expected=texture::rgba(&another,Model::Slim,Model::Slim).unwrap();
    for px in expected.as_chunks_mut::<4>().0 {
        px.rotate_right(1);
    }
    assert_eq!(argb.as_ref(),expected);
    assert_eq!(budget,HD_BYTES);
}
