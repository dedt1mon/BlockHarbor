//! Profile identity, user content and the two compatible history tables.
use super::*;

pub(super) struct Archive {
    pub id: String,
    pub pid: String,
    pub scope: String,
    pub world: String,
    pub label: String,
    pub created: f64,
    pub size: u64,
    pub count: u32,
}

fn history(plan: &mut Plan, old: &Connection, dev: &Connection, source: &Path) -> Result<()> {
    let ids: HashMap<_, _> = plan
        .builds
        .iter()
        .filter(|b| !b.archived)
        .map(|b| (b.original.as_str(), b.id.as_str()))
        .collect();
    if ids.is_empty() {
        return Ok(());
    }
    if table(old, "play_activity_days")? {
        let mut stmt = old
            .prepare("SELECT profile,day,first_seen FROM play_activity_days")
            .map_err(db)?;
        let mut rows = stmt.query([]).map_err(db)?;
        let mut count = 0;
        while let Some(row) = rows.next().map_err(db)? {
            count += 1;
            if count > 500_000 {
                return Err(LIMIT.into());
            }
            let pid = text(row, 0, 32).map_err(db)?;
            let Some(&target) = ids.get(pid.as_str()) else {
                continue;
            };
            let day = text(row, 1, 10).map_err(db)?;
            let stamp: f64 = row.get(2).map_err(db)?;
            let iso = time::macros::format_description!("[year]-[month]-[day]");
            if time::Date::parse(&day, iso).is_ok() && (0.0..253_402_300_800.0).contains(&stamp) {
                plan.days.push((target.to_owned(), day, stamp as i64));
            }
        }
    }
    if !table(old, "care_snapshots")? {
        return Ok(());
    }
    let current = table(dev, "care_snapshots")?;
    let mut stmt = old
        .prepare("SELECT id,pid,scope,world,label,created,count FROM care_snapshots")
        .map_err(db)?;
    let mut rows = stmt.query([]).map_err(db)?;
    let mut missing = 0;
    let mut unindexed = 0;
    let mut total = 0;
    while let Some(row) = rows.next().map_err(db)? {
        total += 1;
        if total > 100_000 {
            return Err(LIMIT.into());
        }
        let pid = text(row, 1, 32).map_err(db)?;
        let Some(&target) = ids.get(pid.as_str()) else {
            continue;
        };
        let id = text(row, 0, 32).map_err(db)?;
        if !id_ok(&id) {
            return Err(BAD.into());
        }
        let scope = text(row, 2, 16).map_err(db)?;
        let world = text(row, 3, 1024).map_err(db)?;
        let label = text(row, 4, 1024).map_err(db)?;
        let created: f64 = row.get(5).map_err(db)?;
        let count: u32 = row.get(6).map_err(db)?;
        if !matches!(scope.as_str(), "world" | "build")
            || (scope == "world" && !safe_part(&world))
            || !(0.0..253_402_300_800.0).contains(&created)
        {
            return Err(BAD.into());
        }
        let rel = Path::new("recovery").join(&pid).join(format!("{id}.zip"));
        let Some(meta) = ordinary(&source.join(&rel), false)? else {
            missing += 1;
            continue;
        };
        let dest = Path::new("recovery").join(target).join(format!("{id}.zip"));
        plan.copies.push((rel, dest));
        // A v1 world archive is internally bound to profile.id. Never edit
        // the ZIP or list a snapshot whose restore would fail the binding.
        if target != pid
            || current
                && dev
                    .query_row(
                        "SELECT EXISTS(SELECT 1 FROM care_snapshots WHERE id=?1)",
                        [&id],
                        |r| r.get::<_, bool>(0),
                    )
                    .map_err(db)?
        {
            unindexed += 1;
        } else {
            plan.archives.push(Archive {
                id,
                pid,
                scope,
                world,
                label,
                created,
                count,
                size: meta.len(),
            });
        }
    }
    if missing > 0 {
        plan.notes.push(format!(
            "Нет файлов архивов 3.x на диске — {missing}. Они пропущены."
        ))
    }
    if unindexed > 0 {
        plan.notes.push(format!("Совпали идентификаторы архивов или сборок — {unindexed}. Копии останутся в recovery. Копии миров можно открыть через импорт ZIP."))
    }
    if plan.archives.iter().any(|a| a.scope == "build") {
        plan.notes.push(
            "Архивы сборок 3.x сохранятся в recovery. Для их восстановления потребуется 3.x."
                .into(),
        )
    }
    Ok(())
}

#[derive(Default)]
struct Used {
    ids: HashSet<String>,
    names: HashSet<String>,
    previous: HashSet<String>,
}
impl Used {
    fn read(dev: &Connection) -> Result<Self> {
        let mut used = Self::default();
        for (table_name, sql) in [
            ("profiles", "SELECT id,name FROM profiles"),
            ("deleted_profiles", "SELECT id,name FROM deleted_profiles"),
            ("build_purges", "SELECT id,'' FROM build_purges"),
            ("build_details", "SELECT profile,'' FROM build_details"),
            (
                "play_activity_days",
                "SELECT DISTINCT profile,'' FROM play_activity_days",
            ),
            (
                "care_snapshots",
                "SELECT DISTINCT pid,'' FROM care_snapshots",
            ),
            (
                "bh4_legacy_profiles",
                "SELECT target,origin FROM bh4_legacy_profiles",
            ),
        ] {
            if !table(dev, table_name)? {
                continue;
            }
            let mut stmt = dev.prepare(sql).map_err(db)?;
            let mut rows = stmt.query([]).map_err(db)?;
            while let Some(row) = rows.next().map_err(db)? {
                let id = text(row, 0, 32).map_err(db)?;
                let name = text(row, 1, 256).map_err(db)?;
                used.ids.insert(id);
                if used.ids.len() > 100_000 {
                    return Err(LIMIT.into());
                }
                if table_name == "bh4_legacy_profiles" {
                    used.previous.insert(name);
                } else if !name.is_empty() {
                    used.names.insert(crate::archives::key(name.trim()));
                }
            }
        }
        Ok(used)
    }
    fn allocate(&mut self, original: &str, current: &Path) -> Result<String> {
        let mut id = original.to_owned();
        for n in 1..=64 {
            let mut free = !self.ids.contains(&id);
            if free {
                for root in ["instances", "deleted-instances", "game-runs", "recovery"] {
                    if current.join(root).join(&id).try_exists().map_err(disk)? {
                        free = false;
                        break;
                    }
                }
            }
            if free {
                self.ids.insert(id.clone());
                return Ok(id);
            }
            id = bh_skin::digest(format!("BlockHarbor/3/{original}/{n}").as_bytes())[..32]
                .to_owned();
        }
        Err("Не удалось подобрать свободный идентификатор сборки.".into())
    }
    fn name(&mut self, original: &str) -> Result<String> {
        if self.names.insert(crate::archives::key(original)) {
            return Ok(original.to_owned());
        }
        for n in 1..=100_000 {
            let suffix = if n == 1 {
                " (3.x)".into()
            } else {
                format!(" (3.x {n})")
            };
            let head = original.chars().take(48 - suffix.len()).collect::<String>();
            let title = format!("{}{suffix}", head.trim_end());
            if self.names.insert(crate::archives::key(&title)) {
                return Ok(title);
            }
        }
        Err(LIMIT.into())
    }
}

fn details(old: &Connection, id: &str) -> Result<Details> {
    let d = old
        .query_row(
            "SELECT description,group_name,favorite,color FROM build_details WHERE profile=?1",
            [id],
            |r| {
                Ok(Details {
                    description: text(r, 0, 4800)?,
                    group: text(r, 1, 160)?,
                    favorite: r.get(2)?,
                    color: text(r, 3, 32)?,
                    cover: String::new(),
                })
            },
        )
        .optional()
        .map_err(db)?;
    let mut d = d.unwrap_or_default();
    if !matches!(
        d.color.as_str(),
        "green" | "blue" | "purple" | "orange" | "rose"
    ) {
        d.color = "green".into()
    }
    // Older multiline descriptions can have Windows line endings.
    for field in [&mut d.description, &mut d.group] {
        field.retain(|c| !c.is_control() || matches!(c, '\n' | '\t'));
    }
    Ok(d)
}

// Titles up to 48 characters are supported for existing databases. New
// creations use a smaller limit, which must not invalidate an old save.
fn bounded_title(value: &str) -> String {
    let clean: String = value.trim().chars()
        .filter(|&c| !c.is_control() && !matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))
        .take(48).collect();
    profiles::title(&clean).unwrap_or("Сборка 3.x").to_owned()
}

// A fresh installation already has a starter profile. Preserve it exactly,
// but prefer the user's previous selection until they have used Development.
fn pristine(dev: &Connection, current: &Path, used: &Used) -> Result<bool> {
    if used.ids.is_empty() {
        return Ok(true);
    }
    let Some(active) = key(dev, "active")? else {
        return Ok(false);
    };
    if used.ids.len()!=1 || !id_ok(&active) || !used.previous.is_empty() || key(dev,"bh4:player")?.is_some() ||
       !dev.query_row("SELECT EXISTS(SELECT 1 FROM profiles WHERE id=?1 AND name='Моя сборка' AND version='1.20.1' AND loader='forge' AND NOT EXISTS(SELECT 1 FROM build_details WHERE profile=?1))",[&active],|r|r.get::<_,bool>(0)).map_err(db)? {
        return Ok(false)
    }
    if table(dev, "play_activity_days")?
        && dev
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM play_activity_days WHERE profile=?1)",
                [&active],
                |r| r.get::<_, bool>(0),
            )
            .map_err(db)?
    {
        return Ok(false);
    }
    let path = current.join("instances").join(active);
    if ordinary(&path, true)?.is_none() {
        return Ok(false);
    }
    for entry in fs::read_dir(path).map_err(disk)? {
        let entry = entry.map_err(disk)?;
        if !matches!(
            entry.file_name().to_str(),
            Some("mods" | "resourcepacks" | "shaderpacks")
        ) || ordinary(&entry.path(), true)?.is_none()
            || fs::read_dir(entry.path()).map_err(disk)?.next().is_some()
        {
            return Ok(false);
        }
    }
    Ok(true)
}

pub(super) fn builds(
    plan: &mut Plan,
    old: &Connection,
    dev: &Connection,
    source: &Path,
    current: &Path,
) -> Result<()> {
    let mut used = Used::read(dev)?;
    let mut seen = HashSet::new();
    let mut unsupported = 0;
    let mut missing = 0;
    let mut purging = 0;
    let mut remapped = 0;
    let metadata = table(old, "build_details")?;
    let covers = metadata && old.query_row(
        "SELECT EXISTS(SELECT 1 FROM pragma_table_info('build_details') WHERE name='cover')",
        [], |row| row.get::<_,bool>(0)).map_err(db)?;
    let purge = table(old, "build_purges")?;
    let active = key(old, "active")?.unwrap_or_default();
    let fresh = pristine(dev, current, &used)?;
    for (deleted, sql) in [
        (
            false,
            "SELECT id,name,version,loader FROM profiles ORDER BY rowid",
        ),
        (
            true,
            "SELECT id,name,version,loader FROM deleted_profiles ORDER BY rowid",
        ),
    ] {
        if deleted && !table(old, "deleted_profiles")? {
            continue;
        }
        let mut stmt = old.prepare(sql).map_err(db)?;
        let mut rows = stmt.query([]).map_err(db)?;
        while let Some(row) = rows.next().map_err(db)? {
            let original = text(row, 0, 32).map_err(db)?;
            if !id_ok(&original) || !seen.insert(original.clone()) {
                return Err(BAD.into());
            }
            if seen.len() > PROFILES {
                return Err(LIMIT.into());
            }
            if used.previous.contains(&original) {
                plan.skipped += 1;
                continue;
            }
            if purge
                && old
                    .query_row(
                        "SELECT EXISTS(SELECT 1 FROM build_purges WHERE id=?1)",
                        [&original],
                        |r| r.get::<_, bool>(0),
                    )
                    .map_err(db)?
            {
                purging += 1;
                plan.skipped += 1;
                continue;
            }
            let original_name = text(row, 1, 4096).map_err(db)?;
            let title = bounded_title(&original_name);
            let version = text(row, 2, 720).map_err(db)?;
            let loader = text(row, 3, 128).map_err(db)?;
            let root = if deleted { "deleted-instances" } else { "instances" };
            if ordinary(&source.join(root).join(&original), true)?.is_none() {
                missing += 1;
                plan.skipped += 1;
                continue;
            }
            // Never make a 3.x-only build launchable by changing its loader.
            // Retain its complete user data outside the active 4.x library.
            let archived = profiles::check_settings(&version, &loader, None).is_err();
            let id = used.allocate(&original, current)?;
            if id != original {
                remapped += 1;
            }
            let name = if archived { title } else { used.name(&title)? };
            if name != original_name {
                plan.renamed += 1
            }
            if fresh && !archived && !deleted && active == original {
                plan.set("active", id.clone());
                plan.set("bh4:homeProfile", id.clone());
            }
            let mut preferences = BTreeMap::new();
            for setting in ["performanceMemory", "performancePreset", "careAutoWorldBackup"] {
                if let Some(value) = key(old, &format!("{setting}:{original}"))? {
                    if value.len() <= 64 && value.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-')) {
                        preferences.insert(setting.to_owned(), value);
                    }
                }
            }
            if !archived {
                // In 3.0.1 backup_after_game was on by default. Keep the 4.x
                // retention policy, and never replace settings of another ID.
                let backup = format!("bh4:worlds:manual_settings_v2:{id}");
                if key(dev, &backup)?.is_none() {
                    let after = preferences.get("careAutoWorldBackup").map(String::as_str) != Some("0");
                    plan.set(&backup, json!({"before":false,"after":after,"keep":10}).to_string());
                }
                let memory = format!("bh4:legacyMemory:{id}");
                if let Some(raw) = preferences.get("performanceMemory") {
                    if key(dev, &memory)?.is_none() && (raw == "auto" ||
                        raw.parse::<u32>().is_ok_and(|mb| (1024..=32768).contains(&mb))) {
                        plan.set(&memory, raw.clone());
                    }
                }
            }
            let mut b = Build {
                original_name, archived, preferences,
                original,
                id,
                name,
                version,
                loader,
                deleted,
                details: Details::default(),
            };
            if metadata {
                b.details = details(old, &b.original)?;
                if covers {
                    let hash = old.query_row(
                        "SELECT cover FROM build_details WHERE profile=?1",
                        [&b.original], |row| text(row, 0, 128)).optional().map_err(db)?;
                    if let Some(h) = hash.filter(|h| h.len() == 64 && h.bytes().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())) {
                        b.details.cover = h;
                    }
                }
            } else {
                b.details.color = "green".into()
            }
            collect(plan, &b, source)?;
            if !archived {
                pin(plan, &b, source, &Path::new(b.root()).join(&b.original))?;
            }
            if archived {
                unsupported += 1;
                plan.skipped += 1;
            } else if deleted {
                plan.deleted += 1
            } else {
                plan.profiles += 1
            }
            plan.builds.push(b);
        }
    }
    if unsupported > 0 {
        plan.notes.push(format!(
            "Несовместимых сборок — {unsupported}. Их данные сохранены в recovery/<ID>/legacy-3x рядом с описанием profile.json."
        ))
    }
    if missing > 0 {
        plan.notes.push(format!("Папок сборок нет в 3.x — {missing}. Записи не перенесены."))
    }
    if purging > 0 {
        plan.notes.push(format!(
            "Пропущены сборки с незавершённым удалением — {purging}."
        ))
    }
    if remapped > 0 {
        plan.notes.push(format!("Для совпавших идентификаторов созданы новые — {remapped}. Существующие сборки сохранятся."))
    }
    history(plan, old, dev, source)?;
    plan.copies.sort();
    Ok(())
}

// The old install stamp contains paths and launch data. Only a strictly
// validated loader version matching this exact profile may survive migration.
fn pin(plan: &mut Plan, b: &Build, source: &Path, rel: &Path) -> Result<()> {
    if b.loader == "vanilla" {
        return Ok(());
    }
    let path = rel.join(".blockharbor-install.json");
    let Some(bytes) = plan.observe(source, path)? else {
        return Ok(());
    };
    let Ok(data) = serde_json::from_slice::<Value>(&bytes) else {
        return Ok(());
    };
    if data["loader"] == b.loader && data["version"] == b.version {
        if let Some(loader) = data["loader_version"].as_str() {
            if profiles::check_settings(&b.version, &b.loader, Some(loader)).is_ok() {
                plan.changes
                    .insert(format!("bh4:loaderVersion:{}", b.id), loader.to_string());
            }
        }
    }
    Ok(())
}

const STATIC: &[&str] = &[
    "mods",
    "resourcepacks",
    "shaderpacks",
    "datapacks",
    "defaultconfigs",
    "kubejs",
    "scripts",
    "resources",
    "patchouli_books",
    "openloader",
    "global_packs",
    "globalpacks",
    "texturepacks",
];
const USER: &[&str] = &[
    "config",
    "saves",
    "screenshots",
    "backups",
    "schematics",
    "litematica",
    "replay_recordings",
    "journeymap",
    "xaerominimap",
    "xaeroworldmap",
    "xaeromaps",
    "voxelmap",
    "Distant_Horizons",
    "maps",
    "stats",
    "local",
    "serverconfig",
    "worldedit",
    "fancymenu",
    "essential_screenshots",
    ".blockharbor-config-backups",
];
const FILES: &[&str] = &[
    "options.txt",
    "optionsof.txt",
    "optionsshaders.txt",
    "optionsvivecraft.txt",
    "servers.dat",
    "servers.dat_old",
    "hotbar.nbt",
    "realms_persistence.json",
    "keys.txt",
];

/// A preview must also detect the creation of a previously absent root
/// (for example the very first save) and the removal of empty profiles.
pub(super) fn same_sections(plan: &Plan, source: &Path) -> Result<()> {
    let mut actual = Plan::default();
    for build in &plan.builds {
        collect(&mut actual, build, source)?;
    }
    actual.copies.sort();
    let expected = plan
        .copies
        .iter()
        .filter(|(from, _)| !from.starts_with("recovery") || from.components().count() == 2);
    if !actual.copies.iter().eq(expected) {
        return Err(CHANGED.into());
    }
    Ok(())
}

fn worlds_closed(saves: &Path) -> Result<()> {
    for (n, item) in fs::read_dir(saves).map_err(disk)?.enumerate() {
        if n > 60_000 {
            return Err(LIMIT.into());
        }
        let entry = item.map_err(disk)?;
        if !entry.file_type().map_err(disk)?.is_dir() {
            continue;
        }
        let lock = entry.path().join("session.lock");
        if ordinary(&lock, false)?.is_some() {
            File::open(lock)
                .map_err(disk)?
                .try_lock()
                .map_err(|_| BUSY)?;
        }
    }
    Ok(())
}

fn sections(plan: &mut Plan, source: &Path, from: &Path, to: &Path, slot: bool) -> Result<()> {
    let path = source.join(from);
    if ordinary(&path, true)?.is_none() {
        return Err("Не найдена папка сборки 3.x. Проверь instances и deleted-instances, затем повтори перенос.".into());
    }
    for (i, entry) in fs::read_dir(path).map_err(disk)?.enumerate() {
        if i >= 8192 {
            return Err(LIMIT.into());
        }
        let entry = entry.map_err(disk)?;
        let name = entry.file_name().into_string().map_err(|_| UNSAFE)?;
        let matching = |names: &[&str]| names.iter().any(|n| name.eq_ignore_ascii_case(n));
        // From 3.0.1 a game slot can have a junction pointing to the
        // main world's folder. It is already in the primary copy. Read
        // only the link itself and never walk its target or recreate it.
        if slot && name.eq_ignore_ascii_case("saves")
            && linked(&fs::symlink_metadata(entry.path()).map_err(disk)?) {
            let target = fs::read_link(entry.path()).map_err(disk)?;
            let pid = from.parent().and_then(Path::file_name).ok_or(UNSAFE)?;
            let expected = source.join("instances").join(pid).join("saves");
            #[cfg(windows)]
            let exact = |p:&Path| {
                let s = p.to_string_lossy();
                s.strip_prefix(r"\\?\").or_else(||s.strip_prefix(r"\??\")).unwrap_or(&s).to_ascii_lowercase()
            };
            #[cfg(windows)]
            let same = exact(&target) == exact(&expected);
            #[cfg(not(windows))]
            let same = target == expected;
            if !target.is_absolute() || !same {
                return Err(UNSAFE.into());
            }
            continue;
        }
        let private_saves = slot && name.strip_prefix("saves-before-sharing-").is_some_and(id_ok);
        let dir = matching(USER) || private_saves || !slot && matching(STATIC);
        if !dir && !matching(FILES) {
            continue;
        }
        ordinary(&entry.path(), dir)?.ok_or(CHANGED)?;
        if name.eq_ignore_ascii_case("saves") || private_saves {
            worlds_closed(&entry.path())?
        }
        if plan.copies.len() >= 500_000 {
            return Err(LIMIT.into());
        }
        plan.copies.push((from.join(&name), to.join(&name)));
    }
    Ok(())
}

fn collect(plan: &mut Plan, b: &Build, source: &Path) -> Result<()> {
    let from = Path::new(b.root()).join(&b.original);
    sections(plan, source, &from, &b.destination(), false)?;
    if !b.details.cover.is_empty() {
        let cover = Path::new("media-cache").join(format!("{}.png",b.details.cover));
        if ordinary(&source.join(&cover), false)?.is_some_and(|m| m.len() <= 12 * 1024 * 1024) {
            plan.copies.push((cover, b.archive().join("cover.png")));
        }
    }
    if b.archived {
        let history = Path::new("recovery").join(&b.original);
        if ordinary(&source.join(&history), true)?.is_some() {
            plan.copies.push((history, b.archive().join("recovery")));
        }
    }

    let slots = Path::new("game-runs").join(&b.original);
    let path = source.join(&slots);
    if ordinary(&path, true)?.is_none() {
        return Ok(());
    }
    for (i, entry) in fs::read_dir(path).map_err(disk)?.enumerate() {
        if i >= 4096 {
            return Err(LIMIT.into());
        }
        let name = entry
            .map_err(disk)?
            .file_name()
            .into_string()
            .map_err(|_| UNSAFE)?;
        let Some(slot) = name
            .strip_prefix("slot-")
            .and_then(|s| s.parse::<u8>().ok())
        else {
            continue;
        };
        if !(1..=127).contains(&slot) || format!("slot-{slot}") != name {
            continue;
        }
        let to = if b.archived {
            b.archive().join("game-runs").join(&name)
        } else {
            Path::new("game-runs").join(&b.id).join(&name)
        };
        let before = plan.copies.len();
        sections(plan, source, &slots.join(&name), &to, true)?;
        if !b.archived && plan.copies.len() != before {
            plan.markers.push((to, b.id.clone(), slot))
        }
    }
    Ok(())
}
