//! Native, visible-only upgrades for installed artwork. The small historical
//! inventory previews remain usable immediately, even with a cold cache.
use super::jar::icon;
use crate::{archives, ensure_real, file_identity, linked, packs::archive::Archive, profiles, safe_part};
use base64::{engine::general_purpose::STANDARD, Engine};
use std::{
    collections::VecDeque,
    fs,
    io::Read,
    path::{Path, PathBuf},
    sync::{atomic::AtomicBool, Mutex},
    time::SystemTime,
};

const MIB: usize = 1024 * 1024;
const LIMIT: usize = 12 * MIB;
const PREFIX: &str = "data:image/png;base64,";

#[derive(PartialEq, Eq)]
struct Key {
    path: PathBuf,
    loader: String,
    edge: usize,
    stamp: Stamp,
}

#[derive(PartialEq, Eq)]
struct Stamp {
    modified: SystemTime,
    length: u64,
    identity: String,
}

fn stamp(path: &Path) -> Option<Stamp> {
    ensure_real(path).ok()?;
    let meta = fs::symlink_metadata(path).ok()?;
    if !meta.is_file() || linked(&meta) || !profiles::one_link(path,&meta) || meta.len() > 512 * MIB as u64 {
        return None;
    }
    Some(Stamp {
        modified: meta.modified().ok()?,
        length: meta.len(),
        identity: file_identity(path,&meta)?,
    })
}

// Store only bounded, re-encoded pixels. No archive bytes, database
// migrations or permanent files. Never hold the mutex during I/O or decode.
static CACHE: Mutex<VecDeque<(Key, Option<String>)>> = Mutex::new(VecDeque::new());

fn cached(key: &Key) -> Option<Option<String>> {
    let mut entries = CACHE.lock().unwrap_or_else(|e| e.into_inner());
    let i = entries.iter().position(|(k,_)| k == key)?;
    let pair = entries.remove(i)?;
    let image = pair.1.clone();
    entries.push_front(pair);
    Some(image)
}

fn remember(key: Key, image: Option<String>) {
    let mut entries = CACHE.lock().unwrap_or_else(|e| e.into_inner());
    entries.retain(|(old,_)| old.path != key.path || (old.stamp == key.stamp && old != &key));
    entries.push_front((key, image));
    let mut total = 0;
    let keep = entries.iter().take(192).take_while(|(_,preview)| {
        total += preview.as_ref().map_or(0, String::len);
        total <= LIMIT
    }).count();
    entries.truncate(keep);
}

fn source(path: &Path, loader: &str, kind: &str, folder: bool, edge: usize) -> Option<Vec<u8>> {
    if kind == "mod" {
        return icon::original(path, loader, edge);
    }
    let cap = (2 * MIB) as u64;
    if folder {
        let (file, meta) = archives::open_local(path, "pack.png").ok()?;
        if meta.len() > cap || !profiles::one_link(path, &meta) {
            return None;
        }
        let mut input = Vec::new();
        file.take(cap + 1).read_to_end(&mut input).ok()?;
        return (input.len() as u64 == meta.len()).then_some(input);
    }
    Archive::open_with_stop(path, &AtomicBool::new(false)).ok()?.read("pack.png", cap).ok()
}

pub(crate) fn read(
    root: &Path, loader: &str, kind: &str, file: &str, world: Option<&str>, edge: usize,
) -> Option<String> {
    if !matches!(edge, 64|96|128|160|192|256|384|512) || !safe_part(file) || archives::reserved(file) {
        return None;
    }
    // The caller can supply only one filename in the selected inventory,
    // never a path to a different profile or to a deleted build.
    let dir = match (kind, world) {
        ("mod", None) if loader != "vanilla" => root.join("mods"),
        ("resource", None) if !crate::manager::render::private_pack(file) => root.join("resourcepacks"),
        ("shader", None) => root.join("shaderpacks"),
        ("data", Some(world)) => crate::worlds::datapacks::icon_directory(root,world).ok()?,
        _ => return None,
    };
    let mut path = dir.join(file);
    ensure_real(&path).ok()?;
    if kind == "mod" && (!super::journal::valid(file) || crate::manager::render::managed(&path)) {return None;}
    let folder = fs::symlink_metadata(&path).ok()?.is_dir();
    if folder {
        if kind == "mod" { return None; }
        let marker = path.join(if kind == "shader" {"shaders"} else {"pack.mcmeta"});
        ensure_real(&marker).ok()?;
        let metadata = fs::symlink_metadata(marker).ok()?;
        if (kind == "shader" && !metadata.is_dir()) || (kind != "shader" && !metadata.is_file()) {
            return None;
        }
        path.push("pack.png");
    } else {
        let lower = file.to_ascii_lowercase();
        let name = lower.strip_suffix(".disabled").unwrap_or(&lower);
        if !name.ends_with(if kind == "mod" {".jar"} else {".zip"}) {
            return None;
        }
    }
    let key = Key { stamp: stamp(&path)?, path, loader: loader.to_owned(), edge };
    if let Some(found) = cached(&key) { return found; }
    let image = source(&key.path, loader, kind, folder, edge)
        .and_then(|input| icon::resize_to(&input, edge))
        .filter(|v| PREFIX.len() + v.len().div_ceil(3) * 4 <= 2 * MIB)
        .map(|bytes| format!("{PREFIX}{}", STANDARD.encode(bytes)));
    if stamp(&key.path)? != key.stamp { return None; }
    remember(key, image.clone());
    image
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use zip::{write::SimpleFileOptions, ZipWriter};

    fn image(side:u32) -> Vec<u8> {
        let mut data=Vec::new();
        let mut encoder=png::Encoder::new(&mut data, side, side);
        encoder.set_color(png::ColorType::Grayscale);
        encoder.set_depth(png::BitDepth::Eight);
        let mut writer=encoder.write_header().unwrap();
        writer.write_image_data(&vec![85; (side*side) as usize]).unwrap();
        writer.finish().unwrap();
        data
    }

    fn width(value:Option<String>) -> u32 {
        let data=STANDARD.decode(value.unwrap().strip_prefix(PREFIX).unwrap()).unwrap();
        u32::from_be_bytes(data[16..20].try_into().unwrap())
    }

    #[test]
    fn visible_variants_are_scoped_bounded_and_invalidated() {
        let dir=tempfile::tempdir().unwrap();
        let root=dir.path();
        let path=root.join("resourcepacks/Example");
        fs::create_dir_all(&path).unwrap();
        fs::write(path.join("pack.mcmeta"),b"{}").unwrap();
        fs::write(path.join("pack.png"),image(256)).unwrap();
        let get=|file, edge| read(root,"fabric","resource",file,None,edge);
        assert_eq!(width(get("Example",96)),96);
        assert_eq!(width(get("Example",192)),192);
        assert_eq!(width(get("Example",96)),96);
        fs::write(path.join("pack.png"),image(32)).unwrap();
        assert_eq!(width(get("Example",192)),32);
        assert!(get("Example",4096).is_none());
        assert!(get("../resourcepacks/Example",192).is_none());
        assert!(get("Example/pack.png",192).is_none());
        assert!(read(root,"fabric","data","Example",Some("../"),192).is_none());
        fs::hard_link(path.join("pack.png"),root.join("link.png")).unwrap();
        assert!(get("Example",192).is_none());
    }

    #[test]
    fn physical_sizes_for_installed_archives() {
        let dir=tempfile::tempdir().unwrap();
        let root=dir.path();
        for (kind,location,file) in [("mod","mods","One.jar.disabled"),("resource","resourcepacks","Two.zip"),("shader","shaderpacks","Three.zip.disabled"),("data","saves/Test/datapacks","Four.zip")] {
            let path=root.join(location);
            fs::create_dir_all(&path).unwrap();
            if kind=="data" {fs::write(root.join("saves/Test/level.dat"),b"world").unwrap();}
            let mut zip=ZipWriter::new(fs::File::create(path.join(file)).unwrap());
            if kind=="mod" {
                zip.start_file("fabric.mod.json", SimpleFileOptions::default()).unwrap();
                zip.write_all(br#"{"id":"demo","version":"1","icon":{"64":"small.png","256":"pack.png"}}"#).unwrap();
                zip.start_file("small.png", SimpleFileOptions::default()).unwrap();
                zip.write_all(&image(64)).unwrap();
            }
            zip.start_file("pack.png", SimpleFileOptions::default()).unwrap();
            zip.write_all(&image(256)).unwrap();
            drop(zip.finish().unwrap());
            let world=(kind=="data").then_some("Test");
            assert_eq!(width(read(root,"fabric",kind,file,world,192)),192);
        }
    }
}
