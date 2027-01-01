//! Same-volume swaps. Each displaced world gets a private slot, including
//! the one displaced by Undo. We never recursively remove a saved world.
//! On restart the presence of the source identifies the rename boundary.
use super::*;
use std::time::{SystemTime, UNIX_EPOCH};

const BASE: &str = ".bh/world-restore";
const META: &str = "previous.json";
const JOURNAL: &str = "pending.json";
const STAGE: &str = "incoming";
const INTERRUPTED: &str = concat!(
    "Не удалось завершить восстановление мира. Данные сохранены. ",
    "Закрой игру и проверь доступ к папке сборки."
);
const MISSING: &str = "Предыдущая версия мира недоступна. Обнови список миров.";

impl Previous {
    fn dir(&self, root: &Path) -> PathBuf {
        root.join(BASE).join(&self.token)
    }
    fn held(&self, root: &Path) -> PathBuf {
        let suffix = format!(".before-restore-{}", self.created);
        let mut stem = self.world.as_str();
        while stem.len() + suffix.len() > 255 {
            stem = &stem[..stem.char_indices().next_back().unwrap().0];
        }
        self.dir(root).join(format!("{stem}{suffix}"))
    }
    fn valid(&self) -> bool {
        token_ok(&self.token) && world_name(&self.world)
    }
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Pending {
    event: Previous,
    source: Option<Previous>,
    occupied: bool,
    swapping: bool,
}

fn json<T: serde::de::DeserializeOwned>(path: &Path) -> Result<T> {
    if !file(path)? {
        return Err(INTERRUPTED.into());
    }
    let mut body = Vec::new();
    File::open(path)
        .map_err(disk)?
        .take(8193)
        .read_to_end(&mut body)
        .map_err(disk)?;
    if body.len() > 8192 {
        return Err(INTERRUPTED.into());
    }
    serde_json::from_slice(&body).map_err(|_| INTERRUPTED.into())
}

fn save<T: Serialize>(path: &Path, value: &T) -> Result<()> {
    file(path)?;
    crate::atomic_write(path, &serde_json::to_vec(value).map_err(|_| INTERRUPTED)?)
}

fn read_record(root: &Path, token: &str) -> Result<Previous> {
    if !token_ok(token) {
        return Err(MISSING.into());
    }
    let record: Previous = json(&root.join(BASE).join(token).join(META))?;
    if !record.valid() || record.token != token {
        return Err(INTERRUPTED.into());
    }
    Ok(record)
}

pub(super) fn previous(root: &Path) -> Result<Vec<Previous>> {
    let base = root.join(BASE);
    if !directory(&base)? {
        return Ok(vec![]);
    }
    let mut rows = Vec::new();
    for row in fs::read_dir(base).map_err(disk)? {
        let row = row.map_err(disk)?;
        let Ok(token) = row.file_name().into_string() else {
            continue;
        };
        if !token_ok(&token) || !row.file_type().map_err(disk)?.is_dir() {
            continue;
        }
        // One missing or hand-edited slot must not hide intact alternatives.
        let Ok(record) = read_record(root, &token) else {
            continue;
        };
        if matches!(directory(&record.held(root)), Ok(true)) {
            if rows.len() >= 10_000 {
                return Err(LIMIT.into());
            }
            rows.push(record);
        }
    }
    rows.sort_unstable_by(|a, b| {
        b.created
            .cmp(&a.created)
            .then_with(|| b.token.cmp(&a.token))
    });
    Ok(rows)
}

fn move_dir(src: &Path, dst: &Path) -> Result<()> {
    if !directory(src)? || directory(dst)? {
        return Err(INTERRUPTED.into());
    }
    crate::mods::journal::move_new(src,dst).map_err(|_| {
        "Не удалось переместить папку мира. Закрой игру и приложения, которые используют её файлы.".into()
    })
}

impl Pending {
    fn begin(root: &Path, world: &str, source: Option<Previous>) -> Result<Self> {
        let active = destination(root, world)?;
        let occupied = directory(&active)?;
        make_dir(&root.join("saves"))?;
        let base = root.join(BASE);
        make_dir(&base)?;
        let journal = base.join(JOURNAL);
        if file(&journal)? {
            return Err(INTERRUPTED.into());
        }
        let event = Previous {
            token: uuid::Uuid::new_v4().simple().to_string(),
            world: world.to_owned(),
            created: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis() as u64,
        };
        let dir = event.dir(root);
        fs::create_dir(&dir).map_err(disk)?;
        let op = Self {
            event,
            source,
            occupied,
            swapping: false,
        };
        save(&dir.join(META), &op.event)?;
        save(&journal, &op)?;
        Ok(op)
    }

    fn from(&self, root: &Path) -> PathBuf {
        match &self.source {
            Some(record) => record.held(root),
            None => self.event.dir(root).join(STAGE),
        }
    }

    fn publish(mut self, work: &Work<'_>) -> Result<()> {
        let root = work.root;
        if self.occupied {
            // A displaced tree must be eligible for Undo under the same
            // link and file-type rules as any other retained version.
            (work.stage)("Проверяем текущую версию мира", 0, 1);
            check_tree(work, &root.join("saves").join(&self.event.world))?;
        }
        let active = destination(root, &self.event.world)?;
        let held = self.event.held(root);
        let from = self.from(root);
        if directory(&active)? != self.occupied || directory(&held)? {
            return Err(CHANGED.into());
        }
        validate_world(&from)?;
        (work.stage)("Переключаем версию мира", 0, 1);
        work.check()?;
        // No cancellation between renames. The journal and the preserved
        // directory remain available until the second move has succeeded.
        // A game outside the launcher may have acquired the world while
        // extraction and the safety snapshot were running.
        self.swapping = true;
        save(&root.join(BASE).join(JOURNAL), &self)?;
        if self.occupied {
            // Do not retain an open handle inside a directory being moved
            // on Windows. Reject a late lock immediately before the rename.
            scan::check_idle(&active)?;
            move_dir(&active, &held)?;
        }
        move_dir(&from, &active)?;
        self.finish(root, true)?;
        (work.stage)("Мир восстановлен", 1, 1);
        Ok(())
    }

    fn finish(&self, root: &Path, committed: bool) -> Result<()> {
        if !committed && self.swapping {
            // Mark the failed publication as rolled back before removing
            // any staging data. Cleanup may itself be interrupted.
            let reset = Pending {
                event: self.event.clone(),
                source: self.source.clone(),
                occupied: self.occupied,
                swapping: false,
            };
            save(&root.join(BASE).join(JOURNAL), &reset)?;
        }
        if !committed && self.source.is_none() {
            // The one disposable path is fixed in a private staging slot,
            // never a path from the archive or a previous version.
            let temp = self.event.dir(root).join(STAGE);
            if directory(&temp)? {
                fs::remove_dir_all(&temp).map_err(disk)?;
            }
        }
        fs::remove_file(root.join(BASE).join(JOURNAL)).map_err(disk)?;
        let discard = |record: &Previous| {
            let slot = record.dir(root);
            if matches!(directory(&record.held(root)), Ok(false))
                && matches!(file(&slot.join(META)), Ok(true))
            {
                let _ = fs::remove_file(slot.join(META));
                let _ = fs::remove_dir(slot);
            }
        };
        if !self.occupied || !committed {
            discard(&self.event);
        }
        if let Some(record) = self.source.as_ref().filter(|_| committed) {
            discard(record);
        }
        Ok(())
    }
}

pub(super) fn recover(root: &Path) -> Result<()> {
    let path = root.join(BASE).join(JOURNAL);
    if !file(&path)? {
        return Ok(());
    }
    let op: Pending = json(&path)?;
    if !op.event.valid() || read_record(root, &op.event.token)? != op.event {
        return Err(INTERRUPTED.into());
    }
    if let Some(prev) = &op.source {
        if !prev.valid()
            || prev.world != op.event.world
            || prev.token == op.event.token
            || read_record(root, &prev.token)? != *prev
        {
            return Err(INTERRUPTED.into());
        }
    }
    let held = op.event.held(root);
    let active = root.join("saves").join(&op.event.world);
    let has_held = directory(&held)?;
    if !op.swapping {
        if has_held {
            return Err(INTERRUPTED.into());
        }
        return op.finish(root, false);
    }
    let started = directory(&active)?;
    let source = directory(&op.from(root))?;
    match (op.occupied, has_held, started, source) {
        // First move done; return the original without disturbing a saved
        // Undo source, even if extraction data has vanished in the meantime.
        (true, true, false, _) => {
            validate_world(&held)?;
            move_dir(&held, &active)?;
            op.finish(root, false)
        }
        // Both moves completed, or the only move if the world was missing.
        (true, true, true, false) | (false, false, true, false) => op.finish(root, true),
        // The original was never moved, or recovery has put it back.
        (true, false, true, true) | (false, false, _, true) => op.finish(root, false),
        _ => Err(INTERRUPTED.into()),
    }
}

fn complete(root: &Path, result: Result<()>) -> Result<()> {
    if result.is_err() && recover(root).is_err() {
        return Err(INTERRUPTED.into());
    }
    result
}

pub(super) fn apply(work: &Work<'_>, pack: archive::Pack, protect: bool) -> Result<()> {
    work.check()?;
    recover(work.root)?;
    let op = Pending::begin(work.root, &pack.world, None)?;
    let staging = op.from(work.root);
    let operation = || {
        fs::create_dir(&staging).map_err(disk)?;
        pack.extract(work, &staging)?;
        if protect {
            // Extraction verifies every CRC and payload hash before any copy
            // is published. Check the remaining quota on the backup volume
            // via the usual writer; a failed backup must abort the swap.
            if !op.occupied {
                return Err(MISSING.into());
            }
            let world = &op.event.world;
            scan::check_idle(&scan::world(work.root, world)?)?;
            let safety = backup::create(work, world, "restore", 1)?;
            let (_, archive) = backup::path(work, &safety.id)?;
            if !super::matches_copy(work, &archive, &safety, safety.files, |_, _, _, _| Ok(true))? {
                return Err(INVALID.into());
            }
            work.check()?;
        }
        op.publish(work)
    };
    complete(work.root, operation())
}

/// A previously preserved copy can have been edited outside the launcher.
/// Don't turn it back into an active world if it now has links or devices.
fn check_tree(work: &Work<'_>, path: &Path) -> Result<()> {
    let mut dirs = vec![path.to_owned()];
    let mut entries = 0usize;
    while let Some(dir) = dirs.pop() {
        work.check()?;
        if !directory(&dir)? {
            return Err(MISSING.into());
        }
        for row in fs::read_dir(dir).map_err(disk)? {
            work.check()?;
            entries += 1;
            if entries > 500_000 {
                return Err(LIMIT.into());
            }
            let p = row.map_err(disk)?.path();
            let m = fs::symlink_metadata(&p).map_err(disk)?;
            if linked(&m) {
                return Err(UNSAFE.into());
            }
            if m.is_dir() {
                dirs.push(p);
            } else if !m.is_file() || !one_link(&p, &m) {
                return Err(UNSAFE.into());
            }
        }
    }
    Ok(())
}

pub(super) fn rollback(work: &Work<'_>, world: &str, token: &str) -> Result<()> {
    work.check()?;
    recover(work.root)?;
    let source = read_record(work.root, token)?;
    if world != source.world {
        return Err(MISMATCH.into());
    }
    let held = source.held(work.root);
    validate_world(&held)?;
    (work.stage)("Проверяем предыдущую версию мира", 0, 1);
    check_tree(work, &held)?;
    let op = Pending::begin(work.root, world, Some(source))?;
    complete(work.root, op.publish(work))
}
