//! Pre-spec Forge. One verified client installer per listed Minecraft release.
//! The pinned installer contains the universal JAR. Every other client dependency
//! has a pinned digest from the profile or its official Maven .sha1 sidecar.
use super::*;
use serde::Deserialize;
use std::sync::OnceLock;

#[derive(Deserialize)]
struct Catalog {
    games: BTreeMap<String, Release>,
    libraries: BTreeMap<String, Library>,
}
#[derive(Deserialize)]
pub(super) struct Release {
    release: String,
    pub pin: String,
    sha1: String,
}
#[derive(Deserialize)]
struct Library {
    forge: bool,
    sha1: String,
}

fn catalog() -> Result<&'static Catalog> {
    static CATALOG: OnceLock<Result<Catalog>> = OnceLock::new();
    CATALOG
        .get_or_init(|| {
            serde_json::from_slice(include_bytes!("legacy.json"))
                .map_err(|_| "Не удалось прочитать список старых версий Forge.".to_owned())
        })
        .as_ref()
        .map_err(Clone::clone)
}
pub(super) fn find(game: &str, loader: &str) -> Result<Option<&'static Release>> {
    if loader != "forge" {
        return Ok(None);
    }
    Ok(catalog()?.games.get(game))
}

fn dependencies(version: &mut Value, coordinate: &str) -> Result<Vec<Artifact>> {
    let pins = &catalog()?.libraries;
    let libs = version["libraries"]
        .as_array_mut()
        .filter(|l| !l.is_empty() && l.len() < 128)
        .ok_or("Список библиотек старого Forge повреждён.")?;
    libs.retain(|l| l["clientreq"] != false);
    let mut files = Vec::new();
    let mut embedded = false;
    for lib in libs {
        let name = field(lib, "name")?;
        if name == coordinate {
            if embedded {
                return Err("Повторная библиотека Forge в профиле.".into());
            }
            embedded = true;
            continue;
        }
        let pin = pins
            .get(name)
            .ok_or_else(|| format!("Нет проверенной суммы для {name}."))?;
        let sha = hash(&pin.sha1)?;
        if let Some(sums) = lib["checksums"].as_array() {
            if !sums.iter().any(|v| v == &sha) {
                return Err(format!("В профиле Forge изменилась библиотека {name}."));
            }
        }
        let host = if pin.forge {
            "maven.minecraftforge.net"
        } else {
            "libraries.minecraft.net"
        };
        let path = maven(name)?;
        files.push(Artifact {
            url: format!("https://{host}/{path}"),
            path: Path::new("libraries").join(path),
            sha1: Some(sha),
            size: None,
        });
    }
    if !embedded {
        return Err("Универсальная библиотека Forge отсутствует в профиле.".into());
    }
    Ok(files)
}

pub(super) fn install(ctx: &Ctx, game: &str, pin: Option<&str>, build: &Release) -> Result<String> {
    if pin.is_some_and(|p| p != build.pin) {
        return Err("Указанный старый выпуск Forge пока не проверен.".into());
    }
    let release = &build.release;
    let filename = format!("forge-{release}-installer.jar");
    let item = Artifact {
        url: format!(
            "https://maven.minecraftforge.net/net/minecraftforge/forge/{release}/{filename}"
        ),
        path: Path::new("installers").join(&filename),
        sha1: Some(hash(&build.sha1)?),
        size: None,
    };
    ctx.progress("Получение установщика Forge", 0, 1);
    ctx.fetch(&item)?;
    let bytes = read_file(&ctx.resolve(&item.path)?, 64 * MIB)?;
    verify(&bytes, &item)?;
    let mut zip = ZipArchive::new(Cursor::new(bytes)).map_err(|_| "Повреждён установщик Forge.")?;
    let data = parse_json(&entry(&mut zip, "install_profile.json", 4 * MIB)?)?;
    let install = &data["install"];
    let mut version = data["versionInfo"].clone();
    let universal = format!("forge-{release}-universal.jar");
    let coordinate = format!("net.minecraftforge:forge:{release}");
    let id = field(install, "target")?;
    if !safe_part(id)
        || !id.starts_with(&format!("{game}-"))
        || !id.contains(&build.pin)
        || install["minecraft"] != game
        || install["path"] != coordinate
        || install["filePath"] != universal
        || version["id"] != id
        || version["inheritsFrom"] != game
        || version.get("jar").is_some_and(|v| v != game)
        || version["mainClass"] != "net.minecraft.launchwrapper.Launch"
    {
        return Err("Версия старого Forge не соответствует выбранной сборке.".into());
    }
    let libs = dependencies(&mut version, &coordinate)?;
    let jar = entry(&mut zip, &universal, 32 * MIB)?;
    let check =
        ZipArchive::new(Cursor::new(jar.as_slice())).map_err(|_| "Повреждена библиотека Forge.")?;
    if check
        .index_for_name("net/minecraftforge/common/MinecraftForge.class")
        .is_none()
    {
        return Err("Клиентская библиотека Forge не найдена.".into());
    }
    ctx.batch("Библиотеки Forge", libs)?;
    ctx.write(&Path::new("libraries").join(maven(&coordinate)?), &jar)?;
    let content =
        serde_json::to_vec(&version).map_err(|_| "Не удалось сохранить описание версии.")?;
    ctx.write(Path::new(&format!("versions/{id}/{id}.json")), &content)?;
    ctx.progress("Forge установлен", 1, 1);
    Ok(id.into())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn exact_pins_and_dependencies() {
        assert_eq!(
            find("1.7.10", "forge").unwrap().unwrap().pin,
            "10.13.4.1614"
        );
        assert!(find("1.7.10", "neoforge").unwrap().is_none());
        assert!(find("1.12.2", "forge").unwrap().is_none());
        for v in catalog().unwrap().games.values() {
            assert!(hash(&v.sha1).is_ok())
        }
        let mut v = json!({"libraries":[{"name":"universal"},{"name":"skip","clientreq":false},{"name":"net.minecraft:launchwrapper:1.12"}]});
        let files = dependencies(&mut v, "universal").unwrap();
        assert_eq!(files.len(), 1);
        assert!(files[0].url.starts_with("https://libraries.minecraft.net/"));
        v["libraries"][1]["checksums"] = json!(["bad"]);
        assert!(dependencies(&mut v, "universal").is_err());
    }
    #[test]
    #[ignore = "downloads all supported legacy installers and client libraries"]
    fn all_legacy_releases() {
        let dir = tempfile::tempdir().unwrap();
        let ctx = Ctx::new(dir.path().into()).unwrap();
        for game in catalog().unwrap().games.keys() {
            let id = super::super::install(&ctx, game, "forge", None, Path::new("unused")).unwrap();
            let version = ctx
                .resolve(Path::new(&format!("versions/{id}/{id}.json")))
                .unwrap();
            assert!(version.is_file());
            println!("{game} {id} OK")
        }
    }
}
