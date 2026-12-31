//! Native client installation. The official installer is treated as data. Only its
//! verified, known client processors run in Java, without invoking the launcher UI.
pub(crate) mod catalog;
mod legacy;
mod processors;

pub fn versions(ctx: &Ctx, game: &str, loader: &str) -> Result<Vec<String>> {
    ctx.check()?;
    if let Some(build) = legacy::find(game, loader)? {
        return Ok(vec![build.pin.clone()]);
    }
    catalog::versions(ctx, game, loader)
}

/// Prefer the reviewed release even if the repository cannot currently
/// serve its metadata. Explicit selection still uses the full online list.
pub fn recommended(ctx: &Ctx, game: &str, loader: &str) -> Result<String> {
    ctx.check()?;
    if let Some(first) = catalog::pins(game, loader).first() {
        return Ok(first.version.clone());
    }
    versions(ctx, game, loader)?
        .into_iter()
        .next()
        .ok_or_else(|| format!("Для Minecraft {game} нет стабильного выпуска {loader}."))
}

pub fn pinned(game: &str, loader: &str, version: &str) -> bool {
    catalog::checksum(game, loader, version).is_some()
        || legacy::find(game, loader)
            .ok()
            .flatten()
            .is_some_and(|p| p.pin == version)
}

/// A pack's own manifest can never attest to an installer. Reuse the
/// independent release pin and the exact records checked at installation.
pub(crate) fn neoforge_inputs(
    game: &str,
    pin: &str,
    path: &std::path::Path,
) -> Result<(Artifact, BTreeMap<String, Artifact>)> {
    let (url, id) = catalog::installer(game, "neoforge", pin)?;
    let sha1 = catalog::checksum(game, "neoforge", pin)
        .ok_or("Для этой версии NeoForge нет встроенной контрольной суммы.")?;
    let bytes = read_file(path, 64 * MIB)?;
    let item = Artifact {
        url,
        path: format!("installers/{id}.jar").into(),
        sha1: Some(hash(sha1)?),
        size: Some(bytes.len() as u64),
    };
    verify(&bytes, &item)?;
    let mut zip =
        ZipArchive::new(Cursor::new(bytes)).map_err(|_| "Повреждён установщик NeoForge.")?;
    let (install, version, _) = profile(&mut zip, game, &id)?;
    Ok((item, library_list(&install, &version)?))
}

use crate::{disk, safe_part, safe_rel, Artifact, Ctx, Result};
use serde_json::Value;
use sha1::{Digest, Sha1};
use std::collections::BTreeMap;
use std::fs::File;
use std::io::{Cursor, Read};
use std::path::{Path, PathBuf};
use zip::ZipArchive;

const MIB: u64 = 1024 * 1024;
type Installer = ZipArchive<Cursor<Vec<u8>>>;
type Libraries = BTreeMap<String, Artifact>;

fn field<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("В профиле загрузчика нет поля {key}."))
}

fn hash(s: &str) -> Result<String> {
    if s.len() == 40 && s.bytes().all(|b| b.is_ascii_hexdigit()) {
        Ok(s.to_ascii_lowercase())
    } else {
        Err("Не удалось проверить контрольную сумму загрузчика.".into())
    }
}

fn read_file(path: &Path, max: u64) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    File::open(path)
        .and_then(|f| f.take(max + 1).read_to_end(&mut bytes))
        .map_err(disk)?;
    if bytes.is_empty() || bytes.len() as u64 > max {
        return Err("Недопустимый размер файла загрузчика.".into());
    }
    Ok(bytes)
}

fn verify(data: &[u8], file: &Artifact) -> Result<()> {
    if file.size.is_some_and(|s| s != data.len() as u64)
        || file
            .sha1
            .as_ref()
            .is_none_or(|h| *h != hex::encode(Sha1::digest(data)))
    {
        return Err(format!(
            "Повреждён файл загрузчика — {}",
            file.path.display()
        ));
    }
    Ok(())
}

fn entry<R: Read + std::io::Seek>(
    zip: &mut ZipArchive<R>,
    name: &str,
    limit: u64,
) -> Result<Vec<u8>> {
    let mut data = Vec::new();
    let f = zip
        .by_name_with_options(
            name,
            zip::ZipReadOptions::new().enforce_header_consistency(true),
        )
        .map_err(|_| format!("Файл {name} отсутствует в архиве загрузчика."))?;
    let size = f.size();
    if size == 0
        || size > limit
        || !f.is_file()
        || !crate::archives::regular(&f.entry())
        || !crate::archives::valid_sizes(&f.entry())
    {
        return Err(format!("Некорректный файл {name} в архиве загрузчика."));
    }
    f.take(size + 1).read_to_end(&mut data).map_err(disk)?;
    if data.len() as u64 != size {
        return Err(format!("Повреждён файл {name} в архиве."));
    }
    Ok(data)
}

fn parse_json(data: &[u8]) -> Result<Value> {
    serde_json::from_slice(data).map_err(|_| "Профиль загрузчика повреждён.".into())
}

fn profile(archive: &mut Installer, game: &str, id: &str) -> Result<(Value, Value, Vec<u8>)> {
    let install = parse_json(&entry(archive, "install_profile.json", 4 * MIB)?)?;
    let raw = entry(archive, "version.json", 4 * MIB)?;
    let version = parse_json(&raw)?;
    if !matches!(install["spec"].as_u64(), Some(0 | 1))
        || install["minecraft"] != game
        || install["version"] != id
        || version["id"] != id
        || version["inheritsFrom"] != game
        || field(&version, "mainClass").is_err()
        || !install["processors"].is_array()
        || !safe_part(id)
    {
        return Err(format!(
            "Профиль загрузчика не соответствует {id} для Minecraft {game}."
        ));
    }
    Ok((install, version, raw))
}

/// Converts only explicitly supported coordinate forms to a relative Maven path.
fn maven(name: &str) -> Result<String> {
    const ERR: &str = "Некорректная запись Maven в профиле загрузчика.";
    let (main, ext) = name.split_once('@').unwrap_or((name, "jar"));
    let parts = main.split(':').collect::<Vec<_>>();
    let [group, artifact, version, rest @ ..] = parts.as_slice() else {
        return Err(ERR.into());
    };
    let valid = |s: &str| {
        safe_part(s)
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"._+-".contains(&c))
    };
    if rest.len() > 1 || !parts.iter().all(|s| valid(s)) || !valid(ext) {
        return Err(ERR.into());
    }
    let classifier = rest.first().map(|s| format!("-{s}")).unwrap_or_default();
    let path = format!(
        "{}/{artifact}/{version}/{artifact}-{version}{classifier}.{ext}",
        group.replace('.', "/")
    );
    if !safe_rel(&path) {
        return Err(ERR.into());
    }
    Ok(path)
}

fn library_list(install: &Value, version: &Value) -> Result<Libraries> {
    let mut libs = Libraries::new();
    for doc in [install, version] {
        let list = doc["libraries"]
            .as_array()
            .filter(|l| !l.is_empty() && l.len() <= 2048)
            .ok_or("В профиле загрузчика отсутствует список библиотек.")?;
        for lib in list {
            let path = maven(field(lib, "name")?)?;
            let a = &lib["downloads"]["artifact"];
            if a["path"] != path {
                return Err(format!("Неверный путь библиотеки {path}."));
            }
            let url = a["url"]
                .as_str()
                .ok_or("Отсутствует адрес библиотеки.")?
                .to_owned();
            let sha1 = Some(hash(field(a, "sha1")?)?);
            let size = Some(
                a["size"]
                    .as_u64()
                    .filter(|n| *n > 0 && *n <= 512 * MIB)
                    .ok_or("Некорректный размер библиотеки.")?,
            );
            let item = Artifact {
                path: Path::new("libraries").join(&path),
                url,
                sha1,
                size,
            };
            if let Some(old) = libs.get(&path) {
                if old.sha1 != item.sha1 || old.size != item.size {
                    return Err(format!("Конфликт библиотек — {path}."));
                }
            } else {
                libs.insert(path, item);
            }
        }
    }
    Ok(libs)
}

fn prepare_libraries(
    ctx: &Ctx,
    zip: &mut Installer,
    libs: &Libraries,
    patched: Option<&str>,
) -> Result<()> {
    let mut downloads = Vec::new();
    for (path, item) in libs {
        ctx.check()?;
        if Some(path.as_str()) == patched {
            if !item.url.is_empty() {
                return Err("Путь клиента занят библиотекой.".into());
            }
            continue;
        }
        let name = format!("maven/{path}");
        if zip.index_for_name(&name).is_some() {
            let bytes = entry(zip, &name, 128 * MIB)?;
            verify(&bytes, item)?;
            ctx.write(&item.path, &bytes)?;
        } else if !item.url.is_empty() {
            downloads.push(item.clone());
        } else {
            return Err(format!("В установщике отсутствует библиотека {path}."));
        }
    }
    ctx.batch("Библиотеки загрузчика", downloads)
}

pub fn install(
    ctx: &Ctx,
    game: &str,
    loader: &str,
    version: Option<&str>,
    java: &Path,
) -> Result<String> {
    ctx.check()?;
    ctx.progress("Проверка версии загрузчика", 0, 1);
    if let Some(build) = legacy::find(game, loader)? {
        return legacy::install(ctx, game, version, build);
    }
    let pin = match version {
        Some(pin) => pin.to_owned(),
        None => recommended(ctx, game, loader)?,
    };
    let (url, id) = catalog::installer(game, loader, &pin)?;
    let sha1 = if let Some(expected) = catalog::checksum(game, loader, &pin) {
        hash(expected)?
    } else {
        let checksum = ctx.bytes(&format!("{url}.sha1"), 4096)?;
        hash(
            std::str::from_utf8(&checksum)
                .ok()
                .and_then(|s| s.split_ascii_whitespace().next())
                .unwrap_or_default(),
        )?
    };
    let item = Artifact {
        url,
        path: format!("installers/{id}.jar").into(),
        sha1: Some(sha1),
        size: None,
    };
    ctx.progress("Получение установщика", 0, 1);
    ctx.fetch(&item)?;
    let bytes = read_file(&ctx.resolve(&item.path)?, 64 * MIB)?;
    verify(&bytes, &item)?;
    let mut zip = ZipArchive::new(Cursor::new(bytes))
        .map_err(|_| "Установщик не является корректным JAR.")?;
    let (install, version, raw) = profile(&mut zip, game, &id)?;
    let libs = library_list(&install, &version)?;
    let patched = processors::target(&install)?;
    prepare_libraries(ctx, &mut zip, &libs, patched.as_deref())?;
    if let Some(target) = patched {
        processors::process(ctx, game, java, &install, &libs, &mut zip, &target)?;
    } else if install["spec"] != 0
        || !install["processors"].as_array().is_some_and(Vec::is_empty)
        || !libs.contains_key(&maven(field(&install, "path")?)?)
    {
        return Err("В профиле загрузчика не указан клиент.".into());
    }
    ctx.progress("Сохранение профиля загрузчика", 0, 1);
    ctx.write(&PathBuf::from(format!("versions/{id}/{id}.json")), &raw)?;
    ctx.progress("Загрузчик установлен", 1, 1);
    Ok(id)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reject_profile_for_another_game_or_pin() {
        use std::io::Write;
        let mut writer = zip::ZipWriter::new(Cursor::new(Vec::new()));
        for (name, doc) in [
            (
                "install_profile.json",
                serde_json::json!({"spec":1, "version":"neoforge-21.1.268", "minecraft":"1.21.1", "processors":[]}),
            ),
            (
                "version.json",
                serde_json::json!({"id":"neoforge-21.1.268", "inheritsFrom":"1.21.1", "mainClass":"test.Main"}),
            ),
        ] {
            writer
                .start_file(name, zip::write::SimpleFileOptions::default())
                .unwrap();
            writer
                .write_all(&serde_json::to_vec(&doc).unwrap())
                .unwrap();
        }
        let mut archive = ZipArchive::new(writer.finish().unwrap()).unwrap();
        assert!(profile(&mut archive, "1.21.1", "neoforge-21.1.268").is_ok());
        assert!(profile(&mut archive, "1.21.1", "neoforge-21.1.267").is_err());
        assert!(profile(&mut archive, "1.21.2", "neoforge-21.1.268").is_err());
    }

    #[test]
    fn coordinates_are_relative() {
        assert_eq!(
            maven("net.neoforged:neoform:1.21.1:mappings@tsrg.lzma").unwrap(),
            "net/neoforged/neoform/1.21.1/neoform-1.21.1-mappings.tsrg.lzma"
        );
        for bad in [
            "..:a:1",
            "a:b:../x",
            "a:b:1@../x",
            "a..c:lib:1",
            "test:CON:1",
            "x:y:z:0:f",
            "a:b:c@jar@x",
        ] {
            assert!(maven(bad).is_err());
        }
        assert!(hash("abc").is_err());
    }
    #[test]
    fn reject_inconsistent_library() {
        let doc = serde_json::json!({"libraries":[{"name":"a:b:1","downloads":{"artifact":{
            "path":"a/other/1/other-1.jar","url":"https://libraries.minecraft.net/b.jar","sha1":"a".repeat(40),"size":9
        }}}]});
        assert!(library_list(&doc, &doc).is_err());
    }
}

pub(crate) fn starter_pin(game: &str) -> Option<&'static str> {
    catalog::pins(game, "forge")
        .first()
        .map(|p| p.version.as_str())
        .or_else(|| {
            legacy::find(game, "forge")
                .ok()
                .flatten()
                .map(|r| r.pin.as_str())
        })
}
