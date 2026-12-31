//! Vanilla installation for Windows x64. All paths are relative to the shared game root.
//! Only the hash-pinned Mojang chain is allowed to supply extracted DLLs and legacy assets.

use crate::{safe_part, safe_rel, Artifact, Ctx, Result};
use serde_json::Value;
use sha1::{Digest, Sha1};
use std::collections::{BTreeMap, HashSet};
use std::fs::File;
use std::io::{Cursor, Read};
use std::path::{Path, PathBuf};

const LIBRARIES: &str = "https://libraries.minecraft.net";
const MIB: u64 = 1024 * 1024;

fn field<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("В описании Minecraft нет корректного поля {key}"))
}

fn hash(s: &str) -> Result<String> {
    if s.len() != 40 || !s.bytes().all(|c| c.is_ascii_hexdigit()) {
        return Err("Некорректная контрольная сумма SHA-1 в описании Minecraft".into());
    }
    Ok(s.to_ascii_lowercase())
}

fn size(v: &Value) -> Result<u64> {
    v["size"]
        .as_u64()
        .ok_or_else(|| "В описании Minecraft нет размера файла".into())
}

fn download(v: &Value, path: PathBuf, pinned: bool) -> Result<Artifact> {
    let sha1 = if pinned || v.get("sha1").is_some() {
        Some(hash(field(v, "sha1")?)?)
    } else {
        None
    };
    let size = if v.get("size").is_some() {
        Some(size(v)?)
    } else {
        None
    };
    Ok(Artifact {
        url: field(v, "url")?.into(),
        path,
        sha1,
        size,
    })
}

// Recheck the exact bytes that are parsed, unpacked or copied out of the cache.
fn verified(ctx: &Ctx, a: &Artifact, limit: u64) -> Result<Vec<u8>> {
    ctx.check()?;
    let mut data = Vec::new();
    File::open(ctx.resolve(&a.path)?)
        .and_then(|f| f.take(limit + 1).read_to_end(&mut data))
        .map_err(|e| format!("Не удалось прочитать {} — {e}", a.path.display()))?;
    if data.len() as u64 > limit
        || a.size.is_some_and(|n| n != data.len() as u64)
        || a.sha1
            .as_ref()
            .is_none_or(|s| *s != hex::encode(Sha1::digest(&data)))
    {
        return Err(format!("Повреждён файл Minecraft — {}", a.path.display()));
    }
    Ok(data)
}

fn read_json(ctx: &Ctx, a: &Artifact) -> Result<Value> {
    serde_json::from_slice(&verified(ctx, a, 16 * MIB)?)
        .map_err(|e| format!("Ошибка в {} — {e}", a.path.display()))
}

fn version_file(version: &str) -> Result<Artifact> {
    if !safe_part(version) {
        return Err("Недопустимый номер версии Minecraft".into());
    }
    let manifest: Value = serde_json::from_slice(include_bytes!("mojang.json"))
        .map_err(|e| format!("Ошибка встроенного каталога Minecraft — {e}"))?;
    let additional = crate::manager::weekly::entry(version);
    let entry = manifest["versions"]
        .as_array()
        .and_then(|list| list.iter().find(|item| item["id"] == version))
        .or(additional.as_ref())
        .ok_or_else(|| format!("Версии {version} нет в каталоге Minecraft"))?;
    download(
        entry,
        format!("versions/{version}/{version}.json").into(),
        true,
    )
}

pub fn metadata(ctx: &Ctx, version: &str) -> Result<Value> {
    ctx.check()?;
    let a = version_file(version)?;
    crate::bundled::fetch(ctx, &a)?;
    let v = read_json(ctx, &a)?;
    if v["id"] != version {
        return Err("Неверная версия в описании Minecraft".into());
    }
    Ok(v)
}

// A rules list starts denied. Only matching rules change the result, in file order.
// No optional launcher features are enabled while installing libraries.
fn allowed(lib: &Value) -> Result<bool> {
    let Some(rules) = lib.get("rules") else {
        return Ok(true);
    };
    let mut allow = false;
    for rule in rules.as_array().ok_or("Некорректные правила библиотеки")?
    {
        let os = &rule["os"];
        if os.get("name").is_some_and(|s| s != "windows")
            || os
                .get("arch")
                .is_some_and(|s| !matches!(s.as_str(), Some("amd64" | "x86_64" | "x64")))
            || os.get("version").is_some()
            || rule["features"]
                .as_object()
                .is_some_and(|f| f.values().any(|v| v != false))
        {
            continue;
        }
        allow = match field(rule, "action")? {
            "allow" => true,
            "disallow" => false,
            _ => return Err("Неизвестное правило библиотеки Minecraft".into()),
        };
    }
    Ok(allow)
}

// Preserve literal '+' in Maven path components, e.g. Fabric's sponge-mixin.
pub(crate) fn maven(name: &str, classifier: Option<&str>) -> Result<String> {
    let (coord, ext) = name.split_once('@').unwrap_or((name, "jar"));
    let fields = coord.split(':').collect::<Vec<_>>();
    let component = |s: &str| {
        safe_part(s)
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._+-".contains(&b))
    };
    if !(3..=4).contains(&fields.len())
        || !component(ext)
        || !fields.iter().all(|s| component(s))
        || classifier.is_some_and(|s| !component(s))
    {
        return Err(format!("Некорректная координата Maven — {name}"));
    }
    let group = fields[0].replace('.', "/");
    let (artifact, version) = (fields[1], fields[2]);
    let suffix = classifier
        .or_else(|| fields.get(3).copied())
        .map(|s| format!("-{s}"))
        .unwrap_or_default();
    let path = format!("{group}/{artifact}/{version}/{artifact}-{version}{suffix}.{ext}");
    if !safe_rel(&path) {
        return Err("Недопустимый путь Maven".into());
    }
    Ok(path)
}

#[derive(Default)]
struct Libraries {
    files: BTreeMap<String, Artifact>,
    natives: BTreeMap<String, Vec<String>>,
}

impl Libraries {
    fn add(&mut self, a: Artifact, native: bool, lib: &Value) -> Result<()> {
        let key = a.path.to_string_lossy().to_ascii_lowercase();
        if native {
            let exclude = lib["extract"]["exclude"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .map(str::to_owned)
                .collect();
            self.natives.insert(key.clone(), exclude);
        }
        if let Some(old) = self.files.get(&key) {
            if old.path != a.path || old.sha1 != a.sha1 || old.url != a.url || old.size != a.size {
                return Err(format!("Конфликт библиотек — {}", a.path.display()));
            }
        } else {
            self.files.insert(key, a);
        }
        Ok(())
    }
}

fn plan_libraries(meta: &Value, base: &str, pinned: bool) -> Result<Libraries> {
    let mut plan = Libraries::default();
    let list = meta["libraries"]
        .as_array()
        .ok_or("Отсутствует список библиотек Minecraft")?;
    for lib in list {
        if !allowed(lib)? {
            continue;
        }
        let name = field(lib, "name")?;
        let classifier = name.split('@').next().and_then(|s| s.split(':').nth(3));
        // New LWJGL releases use an ordinary artifact per architecture. Their OS
        // rules alone would download ARM and x86 DLLs as well.
        let native = classifier.is_some_and(|s| s.starts_with("natives-"));
        if native
            && !matches!(
                classifier,
                Some(
                    "natives-windows"
                        | "natives-windows-64"
                        | "natives-windows-x86_64"
                        | "natives-windows-x64"
                )
            )
        {
            continue;
        }
        let artifact = |value: &Value, suffix: Option<&str>| -> Result<Artifact> {
            let path = if let Some(s) = value.get("path") {
                s.as_str()
                    .filter(|s| safe_rel(s))
                    .ok_or("Недопустимый путь библиотеки")?
                    .into()
            } else {
                maven(name, suffix)?
            };
            download(value, Path::new("libraries").join(path), pinned)
        };
        let downloads = &lib["downloads"];
        if let Some(value) = downloads.get("artifact") {
            plan.add(artifact(value, None)?, native, lib)?;
        } else if downloads.is_null() && !pinned {
            let path = maven(name, None)?;
            let base = lib.get("url").and_then(Value::as_str).unwrap_or(base);
            let mut spec = lib.clone();
            spec["url"] = format!("{}/{path}", base.trim_end_matches('/')).into();
            plan.add(artifact(&spec, None)?, native, lib)?;
        } else if !lib["natives"].is_object() {
            return Err(format!("Нет файла библиотеки — {name}"));
        }
        // Older versions use a classifier, sometimes with no ordinary artifact.
        if let Some(s) = lib["natives"].get("windows") {
            let key = s
                .as_str()
                .ok_or("Некорректный классификатор Windows")?
                .replace("${arch}", "64");
            let value = downloads["classifiers"]
                .get(&key)
                .ok_or_else(|| format!("Нет {key} для {name}"))?;
            plan.add(artifact(value, Some(&key))?, true, lib)?;
        }
    }
    Ok(plan)
}

pub(crate) fn loader_files(meta: &Value, default_base: &str) -> Result<Vec<Artifact>> {
    let plan = plan_libraries(meta, default_base, false)?;
    Ok(plan.files.into_values().collect())
}

pub fn libraries(ctx: &Ctx, meta: &Value, default_base: &str) -> Result<()> {
    ctx.check()?;
    ctx.batch("Библиотеки загрузчика", loader_files(meta, default_base)?)
}

// Reinstallation should also work when a running JVM has the existing DLL locked.
fn write_changed(ctx: &Ctx, path: &Path, data: &[u8]) -> Result<()> {
    ctx.track(path);
    ctx.check()?;
    if let Ok(f) = File::open(ctx.resolve(path)?) {
        let mut current = Vec::new();
        if f.take(data.len() as u64 + 1)
            .read_to_end(&mut current)
            .is_ok()
            && current == data
        {
            return Ok(());
        }
    }
    ctx.write(path, data)
}

fn unpack_dlls(
    data: &[u8],
    excludes: &[String],
    mut write: impl FnMut(&str, &[u8]) -> Result<()>,
) -> Result<()> {
    let mut jar = zip::ZipArchive::new(Cursor::new(data))
        .map_err(|_| "Не удалось открыть архив нативной библиотеки")?;
    if jar.len() > 4096 {
        return Err("Слишком много записей в архиве Windows".into());
    }
    let mut left = 128 * MIB;
    for i in 0..jar.len() {
        let file = jar
            .by_index(i)
            .map_err(|_| "Повреждена запись в архиве Windows")?;
        let path = file
            .name()
            .map_err(|_| "Неверное имя записи в архиве Windows")?;
        if !path.to_ascii_lowercase().ends_with(".dll")
            || path.starts_with("META-INF/")
            || excludes.iter().any(|prefix| path.starts_with(prefix))
        {
            continue;
        }
        if !safe_rel(&path) || file.is_symlink() || !file.is_file() {
            return Err("Опасная запись DLL в библиотеке Minecraft".into());
        }
        // LWJGL 2 uses the root of the archive. LWJGL 3 places DLLs below
        // windows/x64/org/lwjgl/...; only their safe file names are materialized.
        if path.contains('/') && !path.starts_with("windows/x64/") {
            continue;
        }
        let name = path.rsplit('/').next().ok_or("Нет имени DLL")?.to_owned();
        let size = file.size();
        if size == 0 || size > 32 * MIB || size > left {
            return Err("Некорректный размер DLL в Minecraft".into());
        }
        let mut buf = Vec::new();
        file.take(size + 1)
            .read_to_end(&mut buf)
            .map_err(|_| format!("Ошибка распаковки {name}"))?;
        if buf.len() as u64 != size {
            return Err(format!("Повреждён файл {name}"));
        }
        left -= size;
        write(&name, &buf)?;
    }
    Ok(())
}

fn install_natives(ctx: &Ctx, version: &str, libs: &Libraries) -> Result<()> {
    let dir = Path::new("versions").join(version).join("natives");
    let mut seen = HashSet::new();
    let total = libs.natives.len() as u64;
    let stage = "Библиотеки Windows";
    ctx.progress(stage, 0, total);
    for (i, (key, excludes)) in libs.natives.iter().enumerate() {
        let a = libs
            .files
            .get(key)
            .ok_or("Нет архива нативной библиотеки")?;
        let data = verified(ctx, a, 64 * MIB)?;
        unpack_dlls(&data, excludes, |file, bytes| {
            if !seen.insert(file.to_ascii_lowercase()) {
                return Err(format!("Конфликт имён DLL — {file}"));
            }
            write_changed(ctx, &dir.join(file), bytes)
        })?;
        ctx.progress(stage, i as u64 + 1, total);
    }
    Ok(())
}

struct Assets {
    objects: BTreeMap<String, Artifact>,
    copies: Vec<(PathBuf, String)>,
}

fn plan_assets(index: &Value, id: &str) -> Result<Assets> {
    let mut roots = Vec::new();
    if index["virtual"] == true {
        roots.push(PathBuf::from("assets/virtual").join(id));
    }
    if index["map_to_resources"] == true {
        roots.push(PathBuf::from("resources"));
    }
    let list = index["objects"]
        .as_object()
        .ok_or("Не найден список ресурсов Minecraft")?;
    if list.is_empty() || list.len() > 100_000 {
        return Err("Некорректный список ресурсов Minecraft".into());
    }
    let mut names = HashSet::new();
    let mut plan = Assets {
        objects: BTreeMap::new(),
        copies: Vec::new(),
    };
    for (name, obj) in list {
        let h = hash(field(obj, "hash")?)?;
        let size = size(obj)?;
        if let Some(old) = plan.objects.get(&h) {
            if old.size != Some(size) {
                return Err("Конфликт размеров ресурса Minecraft".into());
            }
        } else {
            let path = format!("{}/{h}", &h[..2]);
            plan.objects.insert(
                h.clone(),
                Artifact {
                    url: format!("https://resources.download.minecraft.net/{path}"),
                    path: Path::new("assets/objects").join(path),
                    sha1: Some(h.clone()),
                    size: Some(size),
                },
            );
        }
        if !roots.is_empty() {
            if !safe_rel(name) || !names.insert(name.to_lowercase()) {
                return Err("Некорректное имя старого ресурса Minecraft".into());
            }
            for root in &roots {
                plan.copies.push((root.join(name), h.clone()));
            }
        }
    }
    Ok(plan)
}

fn install_assets(ctx: &Ctx, index: &Artifact, id: &str) -> Result<()> {
    let plan = plan_assets(&read_json(ctx, index)?, id)?;
    ctx.batch(
        "Ресурсы Minecraft",
        plan.objects.values().cloned().collect(),
    )?;
    if !plan.copies.is_empty() {
        let total = plan.copies.len() as u64;
        let stage = "Ресурсы старых версий";
        ctx.progress(stage, 0, total);
        for (i, (path, hash)) in plan.copies.iter().enumerate() {
            let a = plan.objects.get(hash).ok_or("Не найден ресурс Minecraft")?;
            write_changed(ctx, path, &verified(ctx, a, 64 * MIB)?)?;
            ctx.progress(stage, i as u64 + 1, total);
        }
    }
    Ok(())
}

fn client_files(meta: &Value, version: &str) -> Result<(Vec<Artifact>, Artifact)> {
    let jar = format!("versions/{version}/{version}.jar");
    let mut files = vec![download(&meta["downloads"]["client"], jar.into(), true)?];
    if let Some(log) = meta["logging"].get("client") {
        let spec = &log["file"];
        let name = field(spec, "id")?;
        if !safe_part(name) {
            return Err("Некорректный путь конфигурации журнала Minecraft".into());
        }
        files.push(download(
            spec,
            Path::new("assets/log_configs").join(name),
            true,
        )?);
    }
    let spec = &meta["assetIndex"];
    let id = field(spec, "id")?;
    if !safe_part(id) {
        return Err("Некорректный индекс ресурсов Minecraft".into());
    }
    let index = download(spec, format!("assets/indexes/{id}.json").into(), true)?;
    Ok((files, index))
}

pub fn install(ctx: &Ctx, version: &str) -> Result<Value> {
    ctx.progress("Описание Minecraft", 0, 1);
    let meta = metadata(ctx, version)?;
    ctx.progress("Описание Minecraft", 1, 1);
    let (files, index) = client_files(&meta, version)?;
    let libs = plan_libraries(&meta, LIBRARIES, true)?;
    ctx.progress("Индекс ресурсов Minecraft", 0, 1);
    crate::bundled::fetch(ctx, &index)?;
    ctx.progress("Индекс ресурсов Minecraft", 1, 1);
    ctx.batch("Клиент Minecraft", files)?;
    ctx.batch(
        "Библиотеки Minecraft",
        libs.files.values().cloned().collect(),
    )?;
    install_natives(ctx, version, &libs)?;
    install_assets(ctx, &index, field(&meta["assetIndex"], "id")?)?;
    ctx.check()?;
    Ok(meta)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::io::Write;

    #[test]
    fn bundled_release_and_asset_metadata_match_all_pins() {
        let manifest: Value = serde_json::from_slice(include_bytes!("mojang.json")).unwrap();
        let mut count = 0;
        let mut indexes = HashSet::new();
        for game in manifest["versions"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|v| v["type"] == "release")
        {
            let version = game["id"].as_str().unwrap();
            let a = download(
                game,
                format!("versions/{version}/{version}.json").into(),
                true,
            )
            .unwrap();
            let data = crate::bundled::lookup(&a).unwrap_or_else(|| panic!("Missing {version}"));
            let meta: Value = serde_json::from_slice(&data).unwrap();
            assert_eq!(meta["id"], version);
            let (_, index) = client_files(&meta, version).unwrap();
            if indexes.insert(index.sha1.clone().unwrap()) {
                let raw = crate::bundled::lookup(&index)
                    .unwrap_or_else(|| panic!("Missing index for {version}"));
                let json: Value = serde_json::from_slice(&raw).unwrap();
                assert!(!json["objects"].as_object().unwrap().is_empty());
            }
            count += 1;
        }
        assert!(count >= 105);
        assert!(indexes.len() >= 35);
    }

    #[test]
    fn only_known_versions_can_supply_metadata() {
        let v = version_file("1.20.1").unwrap();
        assert_eq!(v.path, Path::new("versions/1.20.1/1.20.1.json"));
        assert!(v.url.starts_with("https://piston-meta.mojang.com/"));
        assert_eq!(v.sha1.unwrap().len(), 40);
        assert!(version_file("../1.20.1").is_err());
        assert!(version_file("unknown").is_err());
    }

    #[test]
    fn last_matching_rule_selects_windows_x64() {
        assert!(allowed(&json!({})).unwrap());
        assert!(!allowed(&json!({"rules":[]})).unwrap());
        let mut lib = json!({"rules":[
            {"action":"allow"},
            {"action":"disallow","os":{"name":"windows"}},
            {"action":"allow","os":{"name":"linux"}},
            {"action":"allow","os":{"arch":"x86"}},
            {"action":"allow","features":{"is_demo_user":true}}
        ]});
        assert!(!allowed(&lib).unwrap());
        lib["rules"].as_array_mut().unwrap().push(json!({
            "action":"allow","os":{"name":"windows","arch":"amd64"}
        }));
        assert!(allowed(&lib).unwrap());
    }

    #[test]
    fn maven_paths_support_loader_versions_classifiers_and_extension() {
        assert_eq!(
            maven("org.quiltmc:quilt-json5:1.0.4+final", None).unwrap(),
            "org/quiltmc/quilt-json5/1.0.4+final/quilt-json5-1.0.4+final.jar"
        );
        assert_eq!(
            maven("org.example:artifact:1.2:client@zip", None).unwrap(),
            "org/example/artifact/1.2/artifact-1.2-client.zip"
        );
        for bad in [
            "org..example:a:1",
            "g:../bad:2",
            "g:AUX:1",
            "g:a:%20",
            "a:b:1@../jar",
        ] {
            assert!(maven(bad, None).is_err());
        }
    }

    #[test]
    fn library_plan_filters_other_architectures_and_keeps_native_only_jars() {
        let meta = json!({"libraries":[
            {"name":"o:a:1:natives-windows-arm64"},
            {"name":"o:a:1:natives-windows-x86"},
            {"name":"o:a:1:natives-windows"},
            {"name":"o:b:2", "natives":{"windows":"natives-windows-${arch}"}, "downloads":{
                "classifiers":{"natives-windows-64":{
                    "url":"https://libraries.minecraft.net/o/b/2/b-2-natives-windows-64.jar"
                }}
            }}
        ]});
        let p = plan_libraries(&meta, LIBRARIES, false).unwrap();
        assert_eq!(p.files.len(), 2);
        assert_eq!(p.natives.len(), 2);
        assert!(p
            .files
            .values()
            .any(|a| a.path == Path::new("libraries/o/b/2/b-2-natives-windows-64.jar")));
        assert!(p
            .files
            .values()
            .any(|a| a.path == Path::new("libraries/o/a/1/a-1-natives-windows.jar")));
    }

    #[test]
    fn libraries_require_mojang_hashes_and_reject_conflicts_and_bad_paths() {
        let mut spec = json!({"name":"g:a:1","downloads":{"artifact":{
            "path":"g/a/1/a-1.jar","url":"https://libraries.minecraft.net/g/a/1/a-1.jar"
        }}});
        assert!(plan_libraries(&json!({"libraries":[spec]}), LIBRARIES, true).is_err());
        spec["downloads"]["artifact"]["sha1"] = json!("a".repeat(40));
        let copy = spec.clone();
        let same = json!({"libraries":[spec,copy]});
        assert_eq!(
            plan_libraries(&same, LIBRARIES, true).unwrap().files.len(),
            1
        );
        spec["downloads"]["artifact"]["sha1"] = json!("b".repeat(40));
        assert!(plan_libraries(&json!({"libraries":[spec,copy]}), LIBRARIES, true).is_err());
        spec["downloads"]["artifact"]["path"] = json!("../bad.jar");
        assert!(plan_libraries(&json!({"libraries":[spec]}), LIBRARIES, true).is_err());
    }

    #[test]
    fn assets_are_unique_but_keep_every_legacy_name() {
        let h = "a".repeat(40);
        let mut index = json!({"virtual":true,"map_to_resources":true,"objects":{
           "sound/a.ogg":{"hash":h,"size":8},"sound/b.ogg":{"hash":h,"size":8}
        }});
        let plan = plan_assets(&index, "legacy").unwrap();
        assert_eq!(plan.objects.len(), 1);
        assert_eq!(
            plan.objects[&h].path,
            Path::new(&format!("assets/objects/aa/{h}"))
        );
        assert_eq!(plan.copies.len(), 4);
        assert!(plan
            .copies
            .contains(&("assets/virtual/legacy/sound/b.ogg".into(), h.clone())));
        assert!(plan
            .copies
            .contains(&("resources/sound/a.ogg".into(), h.clone())));
        index["objects"]["sound/b.ogg"]["size"] = json!(9);
        assert!(plan_assets(&index, "legacy").is_err());
        index["objects"]["sound/b.ogg"]["hash"] = json!("ab");
        assert!(plan_assets(&index, "legacy").is_err());
        assert!(plan_assets(
            &json!({"virtual":true,"objects":{"../file":{"hash":h,"size":2}}}),
            "legacy"
        )
        .is_err());
    }

    fn jar(files: &[&str]) -> Vec<u8> {
        let mut z = zip::ZipWriter::new(Cursor::new(Vec::new()));
        for &name in files {
            z.start_file(name, zip::write::SimpleFileOptions::default())
                .unwrap();
            z.write_all(b"test").unwrap();
        }
        z.finish().unwrap().into_inner()
    }

    #[test]
    fn unpacks_only_windows_dlls() {
        let data = jar(&[
            "META-INF/fake.dll",
            "windows/x64/org/lwjgl/glfw/glfw.dll",
            "windows/arm64/org/lwjgl/glfw/glfw.dll",
            "legacy.dll",
            "ignored.dll",
            "text.txt",
        ]);
        let mut names = Vec::new();
        unpack_dlls(&data, &["ignored.dll".into()], |name, bytes| {
            assert_eq!(bytes, b"test");
            names.push(name.to_owned());
            Ok(())
        })
        .unwrap();
        assert_eq!(names, ["glfw.dll", "legacy.dll"]);
        assert!(unpack_dlls(&jar(&["../bad.dll"]), &[], |_, _| panic!()).is_err());
        assert!(unpack_dlls(b"invalid", &[], |_, _| panic!()).is_err());
    }

    #[test]
    fn legacy_copy_recovers_from_corruption_without_network() {
        let tmp = tempfile::tempdir().unwrap();
        let ctx = Ctx::new(tmp.path().to_owned()).unwrap();
        let h = hex::encode(Sha1::digest(b"sound"));
        let index = json!({"virtual":true,"objects":{"music/test.ogg":{"hash":h,"size":5}}});
        let bytes = serde_json::to_vec(&index).unwrap();
        let a = Artifact {
            url: String::new(),
            path: "assets/indexes/legacy.json".into(),
            sha1: Some(hex::encode(Sha1::digest(&bytes))),
            size: Some(bytes.len() as u64),
        };
        ctx.write(&a.path, &bytes).unwrap();
        let p = plan_assets(&index, "legacy").unwrap();
        ctx.write(&p.objects[&h].path, b"sound").unwrap();
        let copy = &p.copies[0].0;
        ctx.write(copy, b"wrong").unwrap();
        install_assets(&ctx, &a, "legacy").unwrap();
        assert_eq!(std::fs::read(ctx.resolve(copy).unwrap()).unwrap(), b"sound");
        ctx.write(&a.path, b"bad").unwrap();
        assert!(install_assets(&ctx, &a, "legacy").is_err());
    }
}
