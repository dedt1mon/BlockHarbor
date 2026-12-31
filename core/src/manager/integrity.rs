//! Keep the executable inputs of a completed installation outside the game folder.
//! A launch never enumerates arbitrary libraries or trusts JVM arguments found in a mod.
pub(super) mod health;

use super::*;
use crate::{
    launch_plan::{self, LaunchInput, Plan},
    linked,
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};

const REPAIR: &str = "Нажми «Проверить файлы» и повтори запуск.";
#[derive(Serialize, Deserialize)]
struct Index {
    receipt: Receipt,
    files: BTreeMap<String, String>,
}

fn key(id: &str) -> String {
    format!("bh4:launch-index:1:{id}")
}
fn relative(path: &Path) -> Result<String> {
    let s = path
        .to_str()
        .ok_or("Недопустимый путь к файлу игры.")?
        .replace('\\', "/");
    if !safe_rel(&s) {
        return Err("Путь к файлу игры выходит за пределы её папки.".into());
    }
    Ok(s)
}
fn version_json(id: &str) -> String {
    format!("versions/{id}/{id}.json")
}
fn needed(path: &Path) -> bool {
    path.starts_with("versions")
        || path.starts_with("libraries")
        || path.starts_with("assets/log_configs")
        || path.starts_with("assets/indexes")
        || path.starts_with("resources")
}
fn sum(ctx: &Ctx, path: &str) -> Result<String> {
    let path = ctx.resolve(Path::new(path))?;
    let error = || {
        format!(
            "Повреждён или недоступен файл {}. {REPAIR}",
            path.file_name().unwrap_or_default().to_string_lossy()
        )
    };
    let info = fs::symlink_metadata(&path).map_err(|_| error())?;
    if !info.is_file() || linked(&info) || info.len() > 512 * 1024 * 1024 {
        return Err(error());
    }
    let mut f = File::open(&path).map_err(|_| error())?;
    let mut buf = vec![0u8; 128 * 1024];
    let mut digest = Sha256::new();
    let mut count = 0u64;
    loop {
        ctx.check()?;
        let n = f.read(&mut buf).map_err(|_| error())?;
        if n == 0 {
            break;
        }
        count += n as u64;
        if count > info.len() {
            return Err(error());
        }
        digest.update(&buf[..n]);
    }
    if count != info.len() {
        return Err(error());
    }
    Ok(hex::encode(digest.finalize()))
}

pub(super) fn record(data: &Path, ctx: &Ctx, r: &Receipt) -> Result<()> {
    let mut tracked = ctx
        .inventory
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .iter()
        .filter(|s| needed(s))
        .map(|s| relative(s))
        .collect::<Result<BTreeSet<String>>>()?;
    // The Fabric installer can reuse a validated profile without rewriting it.
    tracked.insert(version_json(&r.game));
    tracked.insert(version_json(&r.target));
    tracked.insert(format!("versions/{0}/{0}.jar", r.game));
    let n = tracked.len() as u64;
    let mut files = BTreeMap::new();
    for (i, p) in tracked.into_iter().enumerate() {
        ctx.progress("Сохраняем контрольные суммы", i as u64, n);
        let digest = sum(ctx, &p)?;
        files.insert(p, digest);
    }
    let index = Index {
        receipt: r.clone(),
        files,
    };
    ctx.check()?;
    profiles::save_key(
        data,
        &key(&r.id),
        &serde_json::to_string(&index).map_err(|_| "Не удалось сохранить список файлов.")?,
    )?;
    ctx.progress("Сборка установлена", n, n);
    Ok(())
}

fn read_meta(ctx: &Ctx, id: &str, index: &Index) -> Result<Value> {
    let name = version_json(id);
    let mut bytes = Vec::new();
    File::open(ctx.resolve(Path::new(&name))?)
        .and_then(|f| f.take(16 * 1024 * 1024 + 1).read_to_end(&mut bytes))
        .map_err(disk)?;
    if bytes.len() > 16 * 1024 * 1024
        || index.files.get(&name) != Some(&hex::encode(Sha256::digest(&bytes)))
    {
        return Err(format!("Описание версии изменилось. {REPAIR}"));
    }
    let v: Value = serde_json::from_slice(&bytes)
        .map_err(|_| format!("Ошибка в описании версии. {REPAIR}"))?;
    if v["id"] != id {
        return Err(format!("Не совпадает версия клиента. {REPAIR}"));
    }
    Ok(v)
}

fn check_native_dir(ctx: &Ctx, index: &Index) -> Result<()> {
    let dir = format!("versions/{}/natives", index.receipt.game);
    let path = ctx.resolve(Path::new(&dir))?;
    if !path.exists() {
        return Ok(());
    }
    for item in fs::read_dir(path).map_err(disk)? {
        let item = item.map_err(disk)?;
        let metadata = item.metadata().map_err(disk)?;
        let name = item.file_name().to_string_lossy().to_string();
        if linked(&metadata)
            || !metadata.is_file()
            || (!name.ends_with(".part") && !index.files.contains_key(&format!("{dir}/{name}")))
        {
            return Err(format!(
                "В папке {dir} обнаружен посторонний файл. Проверь содержимое папки."
            ));
        }
    }
    Ok(())
}

fn validate(ctx: &Ctx, dir: &Path, index: &Index) -> Result<()> {
    let total = index.files.len() as u64;
    let stage = "Проверяем файлы запуска";
    for (i, (path, expected)) in index.files.iter().enumerate() {
        ctx.check()?;
        ctx.progress(stage, i as u64, total);
        if !needed(Path::new(path)) || !safe_rel(path) || sum(ctx, path)? != *expected {
            return Err(format!("Файл {path} изменён. {REPAIR}"));
        }
        // Versions with map_to_resources resolve assets under their own working directory.
        if path.starts_with("resources/") {
            let local = dir.join(path);
            ensure_real(&local)?;
            if !local.exists() {
                let bytes = fs::read(ctx.resolve(Path::new(path))?).map_err(disk)?;
                atomic_write(&local, &bytes)?;
            }
        }
    }
    check_native_dir(ctx, index)?;
    ctx.progress(stage, total, total);
    Ok(())
}
pub(super) struct Prepared {
    pub java: PathBuf,
    pub major: u64,
    pub dir: PathBuf,
    pub plan: Plan,
    pub quick_play: bool,
}

pub(super) fn prepare_game(
    data: &Path,
    ctx: &Ctx,
    p: &Profile,
    player: &Player,
) -> Result<Prepared> {
    prepare_in(data, ctx, p, player, data.join("instances").join(&p.id))
}

pub(super) fn prepare_in(
    data: &Path,
    ctx: &Ctx,
    p: &Profile,
    player: &Player,
    dir: PathBuf,
) -> Result<Prepared> {
    prepare_at(data, ctx, p, player, dir, marker(data, p, false))
}

// Keep the 1.8 installation untouched. Only this fixed, shared auxiliary
// client uses the reserved non-UUID index. It is never a selectable instance.
// No patching of Minecraft, credentials or server settings is involved.
const LAN_CACHE: &str = "blockharbor-lan-1.8.9";
pub(super) fn prepare_lan_client(
    data: &Path,
    ctx: &Ctx,
    original: &Profile,
    client: &Profile,
    player: &Player,
) -> Result<Prepared> {
    if original.version != "1.8"
        || original.loader != "vanilla"
        || client.id != original.id
        || client.loader != "vanilla"
        || client.version != "1.8.9"
        || client.loader_version.is_some()
        || !previous(&marker(data, original, false), original).is_some_and(|r| r.complete)
    {
        return Err("Сначала установи эту сборку.".into());
    }
    player.validate(true)?;
    let patch = Profile {
        id: LAN_CACHE.into(),
        ..client.clone()
    };
    let receipt = ctx.resolve(Path::new("versions/1.8.9/bh-lan-client.json"))?;
    let dir = data.join("instances").join(&original.id);
    let hit = previous(&receipt, &patch).is_some_and(|r| r.complete && r.target == patch.version);
    if hit {
        if let Ok(game) = prepare_at(data, ctx, &patch, player, dir.clone(), receipt.clone()) {
            return Ok(game);
        }
        ctx.check()?;
    }
    ctx.progress("Minecraft 1.8.9 · LAN", 0, 1);
    install_at(data, ctx, &patch, receipt.clone())?;
    prepare_at(data, ctx, &patch, player, dir, receipt)
}

fn prepare_at(
    data: &Path,
    ctx: &Ctx,
    p: &Profile,
    player: &Player,
    dir: PathBuf,
    receipt_path: PathBuf,
) -> Result<Prepared> {
    player.validate(true)?;
    ensure_real(&dir)?;
    for folder in [
        "logs",
        "crash-reports",
        "saves",
        "mods",
        "config",
        "resourcepacks",
        "shaderpacks",
        "options.txt",
    ] {
        ensure_real(&dir.join(folder))?;
    }
    let receipt = previous(&receipt_path, p)
        .filter(|r| r.complete)
        .ok_or("Сначала установи эту сборку.")?;
    let index = match profiles::load_key(data, &key(&p.id))? {
        Some(raw) => serde_json::from_str::<Index>(&raw)
            .map_err(|_| format!("Повреждён индекс запуска. {REPAIR}"))?,
        None => {
            // A Dev 02 marker is only an installation hint, never permission to execute a path.
            ctx.progress("Подготавливаем сборку Dev 02 к первому запуску", 0, 0);
            install_at(data, ctx, p, receipt_path)?;
            let raw = profiles::load_key(data, &key(&p.id))?.ok_or(REPAIR)?;
            serde_json::from_str(&raw).map_err(|_| REPAIR)?
        }
    };
    if index.receipt != receipt {
        return Err(format!("Параметры установки изменены. {REPAIR}"));
    }
    validate(ctx, &dir, &index)?;
    let base = read_meta(ctx, &p.version, &index)?;
    let child = if p.loader == "vanilla" {
        None
    } else {
        Some(read_meta(ctx, &receipt.target, &index)?)
    };
    // Resolve Java from the approved Mojang component list, verifying DLLs as well as javaw.exe.
    let console = java::install(ctx, &base)?;
    if relative(console.strip_prefix(&ctx.root).map_err(|_| REPAIR)?)? != receipt.java {
        return Err(format!("Версия Java изменилась. {REPAIR}"));
    }
    let java = console.with_file_name("javaw.exe");
    let local_uuid = player.uuid();
    let plan = launch_plan::build(
        ctx,
        LaunchInput {
            base: &base,
            child: child.as_ref(),
            game_dir: &dir,
            nickname: &player.nickname,
            uuid: &local_uuid,
            memory_mb: preferences::game_memory(data, &p.id, player.memory_mb)?,
        },
    )?;
    for path in &plan.files {
        let local = relative(path.strip_prefix(&ctx.root).map_err(|_| REPAIR)?)?;
        if !index.files.contains_key(&local) {
            return Err(format!(
                "Файл {local} отсутствует в проверенной установке. {REPAIR}"
            ));
        }
    }
    ctx.check()?;
    Ok(Prepared {
        java,
        major: receipt.java_major,
        quick_play: join::supports_quick_play(&base),
        dir,
        plan,
    })
}

#[cfg(test)]
mod tests;
