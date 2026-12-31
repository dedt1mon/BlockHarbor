use super::{
    inspect,
    journal::{self, Action},
    origin, resolve,
    scan::{self, Item},
    staging::Stage,
    Edit, Kind, Target, Work,
};
use crate::{
    disk, ensure_real,
    mods::{
        self,
        api::{Api, Version},
    },
    packs::archive,
    Result,
};
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};
use uuid::Uuid;

const EXPIRED: &str = "Предпросмотр устарел. Выбери файл или версию заново.";
const CHANGED: &str = "Состав файлов изменился. Обнови список и повтори действие.";
const NAME: &str = "Нужно допустимое имя файла с расширением .zip.";
const DUPLICATE: &str = "Такой пакет уже доступен в игре.";
const COLLISION: &str = "Файл с таким именем уже есть. Проверь раздел «Установленные».";
const STALE_ZIP: &str = "Содержимое ZIP изменилось. Выбери файл ещё раз.";
const MAX_TOTAL: u64 = 2 * 1024 * 1024 * 1024;

#[derive(Serialize)]
struct Change {
    action: &'static str,
    file: String,
    reason: String,
    size: u64,
}

type Snapshot = BTreeMap<String, (String, u64, bool, bool)>;

fn snapshot(items: &[Item]) -> Snapshot {
    items
        .iter()
        .map(|i| {
            (
                i.file.clone(),
                (i.sha512.clone(), i.size, i.folder, i.selected),
            )
        })
        .collect()
}

fn normalized(file: &str) -> Result<String> {
    if !file.to_ascii_lowercase().ends_with(".zip") || !journal::valid(file) {
        return Err(NAME.into());
    }
    let name = format!("{}.zip", &file[..file.len() - 4]);
    Ok(name)
}

fn conflict(items: &[Item], file: &str, skip: Option<&str>) -> Result<()> {
    let want = archive::key(file);
    let disabled = archive::key(&format!("{file}.disabled"));
    if items.iter().any(|entry| {
        if Some(entry.file.as_str()) == skip {
            return false;
        }
        let key = archive::key(&entry.file);
        key == want || key == disabled
    }) {
        return Err(COLLISION.into());
    }
    Ok(())
}

pub(crate) struct Pending {
    linked: Linked,
    id: String,
    game: String,
    loader: String,
    kind: Kind,
    token: String,
    expires: Instant,
    before: Snapshot,
    actions: Vec<Action>,
    origins: Vec<(String, Version)>,
    stage: Option<Stage>,
    local: Option<(PathBuf, String)>,
    pub(super) dropped: bool,
}

impl Pending {
    pub(crate) fn active_drop(&self) -> bool {
        self.dropped && !self.expired()
    }
    pub(super) fn expired(&self) -> bool {
        self.expires <= Instant::now()
    }
    pub(super) fn matches(&self, w: &Work<'_>, kind: Kind, token: &str) -> bool {
        self.token == token
            && self.id == w.p.id
            && self.game == w.p.version
            && self.loader == w.p.loader
            && self.kind == kind
    }
    fn new(w: &Work<'_>, kind: Kind, items: &[Item]) -> Self {
        Self {
            linked: Linked::default(),
            id: w.p.id.clone(),
            game: w.p.version.clone(),
            loader: w.p.loader.clone(),
            kind,
            token: Uuid::new_v4().simple().to_string(),
            expires: Instant::now() + Duration::from_secs(900),
            before: snapshot(items),
            actions: vec![],
            origins: vec![],
            stage: None,
            local: None,
            dropped: false,
        }
    }

    pub(super) fn confirm(
        w: &Work<'_>,
        kind: Kind,
        slot: &mut Option<Self>,
        token: &str,
    ) -> Result<()> {
        if !slot
            .as_ref()
            .is_some_and(|p| p.matches(w, kind, token) && !p.expired())
        {
            return Err(EXPIRED.into());
        }
        let mut plan = slot.take().ok_or(EXPIRED)?;
        std::mem::take(&mut plan.linked).commit(w, || plan.apply(w))
    }

    fn apply(self, w: &Work<'_>) -> Result<()> {
        let kind = self.kind;
        let plan = self;
        if plan.id != w.p.id
            || plan.game != w.p.version
            || plan.loader != w.p.loader
            || plan.expired()
        {
            return Err(EXPIRED.into());
        }
        if let Some((src, sha)) = &plan.local {
            if scan::digest(src, &w.stop)? != *sha {
                return Err(STALE_ZIP.into());
            }
        }
        let items = scan::list(w, kind)?;
        if plan.before != snapshot(&items) {
            return Err(CHANGED.into());
        }
        w.check()?;
        if plan.actions.is_empty() {
            return origin::remember(w.data, kind, &plan.origins);
        }
        // Never trust a cache hit as evidence for a destructive operation.
        // The journal re-hashes staged sources and every original again.
        (w.stage)("Проверяем файлы перед применением", 0, 0);
        for action in &plan.actions {
            let (path, sha) = match action {
                Action::Add { source, sha512, .. } => (source.clone(), sha512),
                Action::Change { from, sha512, .. } => (w.root.join(kind.dir()).join(from), sha512),
            };
            if &scan::digest(&path, &w.stop)? != sha {
                return Err(STALE_ZIP.into());
            }
        }
        // Cache by content before entering the non-interruptible rename group.
        // A metadata write alone cannot mark an uninstalled package installed.
        origin::remember(w.data, kind, &plan.origins)?;
        w.check()?;
        (w.stage)("Применяем изменения", 0, 0);
        journal::apply(w.root, kind, plan.actions)
    }
}

struct Builder<'a, 'b> {
    w: &'a Work<'b>,
    items: Vec<Item>,
    pending: Pending,
    info: inspect::Info,
    optional: Vec<String>,
    changes: Vec<Change>,
    provider: Option<String>,
}

impl<'a, 'b> Builder<'a, 'b> {
    fn new(w: &'a Work<'b>, kind: Kind) -> Result<Self> {
        let (items, provider) = scan::inventory(w, kind)?;
        let pending = Pending::new(w, kind, &items);
        Ok(Self {
            w,
            items,
            pending,
            info: inspect::Info::default(),
            optional: vec![],
            changes: vec![],
            provider,
        })
    }

    fn details(&mut self, mut info: inspect::Info, file: &str) {
        if self.changes.is_empty() {
            if !info.description.is_empty() {
                self.info.description = info.description
            }
            self.info.icon = info.icon;
            self.info.format = info.format;
        }
        self.info
            .warnings
            .extend(info.warnings.drain(..).map(|s| format!("{file} — {s}")));
    }

    fn change(&mut self, file: &str, mode: Edit, reason: String) -> Result<()> {
        let item = self
            .items
            .iter()
            .find(|i| i.file == file && !i.folder && !i.sha512.is_empty())
            .ok_or(CHANGED)?;
        let kind = self.pending.kind;
        if !journal::valid(file) {
            return Err(CHANGED.into());
        }
        let sha512 = item.sha512.clone();
        let size = item.size;
        let (action, to) = match mode {
            Edit::Disable if item.enabled => {
                let to = format!("{file}.disabled");
                if !journal::valid(&to) {
                    return Err(NAME.into());
                }
                conflict(&self.items, file, Some(file))?;
                ("Отключить", Some(to))
            }
            Edit::Enable if !item.enabled => {
                let to = normalized(&file[..file.len() - ".disabled".len()])?;
                conflict(&self.items, &to, Some(file))?;
                if self
                    .items
                    .iter()
                    .any(|other| other.enabled && other.sha512 == sha512)
                {
                    return Err(DUPLICATE.into());
                }
                let path = self.w.root.join(kind.dir()).join(file);
                let details = inspect::zip(&path, kind, &self.w.p.version, &self.w.stop)?;
                self.details(details, file);
                ("Включить", Some(to))
            }
            Edit::Remove => ("Удалить", None),
            _ => return Err(CHANGED.into()),
        };
        if self.items.iter().any(|i| i.file == file && i.selected) {
            self.info.warnings.push(format!(
                "«{file}» выбран в игре. После изменения проверь настройки графики."
            ));
        }
        self.pending.actions.push(Action::Change {
            from: file.into(),
            to,
            sha512,
        });
        self.changes.push(Change {
            file: file.into(),
            action,
            reason,
            size,
        });
        Ok(())
    }

    fn add(
        &mut self,
        source: PathBuf,
        file: String,
        sha512: String,
        size: u64,
        reason: String,
        replace: Option<&str>,
    ) -> Result<()> {
        // A name is not a project identity. Never replace an unrelated
        // local archive, including one disabled or staged as a dependency.
        let mut names = super::ZipNames::default();
        for item in &self.items {
            if Some(item.file.as_str()) != replace || item.file != file {
                names.reserve(&item.file);
            }
        }
        if self.pending.kind == Kind::Resource && crate::manager::render::private_pack(&file) {
            names.reserve(&file);
        }
        for action in &self.pending.actions {
            if let Action::Add {
                file: name,
                sha512: hash,
                ..
            } = action
            {
                if hash == &sha512 {
                    return Err(DUPLICATE.into());
                }
                names.reserve(name);
            }
        }
        let file = names.available(&file)?;
        let details = inspect::zip(&source, self.pending.kind, &self.w.p.version, &self.w.stop)?;
        self.details(details, &file);
        if let Some(old) = replace {
            self.change(old, Edit::Remove, "Замена версии этого проекта".into())?;
        }
        self.pending.actions.push(Action::Add {
            source,
            file: file.clone(),
            sha512,
        });
        self.changes.push(Change {
            file,
            reason,
            size,
            action: "Установить",
        });
        Ok(())
    }

    fn publish(mut self, slot: &mut Option<Pending>) -> Result<Value> {
        self.w.check()?;
        if self.changes.is_empty() {
            return Err(DUPLICATE.into());
        }
        if self.pending.kind == Kind::Shader
            && self.provider.is_none()
            && self.pending.actions.iter().any(|a| {
                matches!(a, Action::Add { .. })
                    || matches!(a,Action::Change{to:Some(t),..} if t.ends_with(".zip"))
            })
        {
            self.info.warnings.push(super::SHADER_HINT.into());
        }
        self.info.warnings.dedup();
        self.pending.expires = Instant::now() + Duration::from_secs(900);
        let view = json!({"token":self.pending.token,"changes":self.changes,"optional":self.optional,
            "description":self.info.description,"format":self.info.format,"icon":self.info.icon,"warnings":self.info.warnings});
        *slot = Some(self.pending);
        Ok(view)
    }
}

pub(super) fn local(
    w: &Work<'_>,
    kind: Kind,
    path: &Path,
    slot: &mut Option<Pending>,
) -> Result<Value> {
    let original = path.file_name().and_then(|n| n.to_str()).ok_or(NAME)?;
    let file = normalized(original)?;
    let mut b = Builder::new(w, kind)?;
    let stage = Stage::new(w.root)?;
    let (src, size, sha) = stage.local(w, path)?;
    b.pending.local = Some((path.to_owned(), sha.clone()));
    if let Some(found) = b.items.iter().find(|e| e.sha512 == sha) {
        if found.enabled {
            return Err(DUPLICATE.into());
        }
        let old = found.file.clone();
        b.change(&old, Edit::Enable, "Этот ZIP уже есть в сборке".into())?;
    } else {
        (w.stage)("Проверяем структуру ZIP", 0, 0);
        b.add(src, file, sha.clone(), size, "Локальный ZIP".into(), None)?;
        b.pending.stage = Some(stage);
    }
    // Minecraft's pack.mcmeta does not declare external projects. Trust
    // dependency edges only from the verified release matching these bytes.
    let mut local = [Item {
        sha512: sha.clone(),
        ..Default::default()
    }];
    let mut origin = origin::read(w.data, kind, &mut local)?.remove(&sha);
    if origin.is_none() {
        (w.stage)("Проверяем зависимости выбранного ZIP", 0, 0);
        match w.api()?.selected_zip(&sha) {
            Ok(found) => origin = found,
            Err(_) => {
                w.check()?;
                b.info.warnings.push("Не удалось проверить зависимости выбранного ZIP. Файл будет установлен локально.".into());
            }
        }
    }
    if let Some(v) = origin.as_ref() {
        let matched = crate::mods::api::visual::archive(kind, &w.p.version, &v.project_id, v)
            .is_some_and(|f| f.sha512 == sha && f.size == size);
        if !matched
            && v.dependencies
                .iter()
                .any(|d| d.dependency_type == "required")
        {
            return Err(
                "Для этого ZIP нет совместимого выпуска с проверенными зависимостями.".into(),
            );
        }
        if matched {
            b.pending.origins.push((sha.clone(), v.clone()));
        } else {
            origin = None
        }
    }
    if let Some(origin) = origin.filter(|v| {
        v.dependencies
            .iter()
            .any(|d| matches!(d.dependency_type.as_str(), "required" | "incompatible"))
    }) {
        let api = w.api()?.with_author(
            &origin.project_id,
            &origin.id,
            kind.project_type(),
            &w.p.version,
            None,
        )?;
        let installed = inventory(&mut b)?;
        let (mut plan, linked) = resolve_bundle(
            w,
            &api,
            kind.into(),
            &origin.project_id,
            &origin.id,
            installed,
        )?;
        let index = plan
            .picks
            .iter()
            .position(|p| {
                p.version.project_id == origin.project_id
                    && p.file.sha512 == sha
                    && p.file.size == size
            })
            .ok_or(STALE_ZIP)?;
        if plan.picks.remove(index).replace.is_some() {
            return Err(DUPLICATE.into());
        }
        b.pending.linked = linked;
        b.info.warnings.extend(plan.warnings);
        prepare_zips(&mut b, &api, plan.picks)?;
    }
    b.publish(slot)
}

pub(super) fn edit(
    w: &Work<'_>,
    kind: Kind,
    mode: Edit,
    files: &[Target],
    slot: &mut Option<Pending>,
) -> Result<Value> {
    if !(1..=1024).contains(&files.len()) {
        return Err("Выбери от 1 до 1024 файлов.".into());
    }
    let mut seen = HashSet::new();
    let mut hashes = HashSet::new();
    let mut b = Builder::new(w, kind)?;
    for target in files {
        w.check()?;
        if !seen.insert(archive::key(&target.file))
            || target.sha512.len() != 128
            || !b
                .items
                .iter()
                .any(|it| it.file == target.file && it.sha512 == target.sha512)
        {
            return Err(CHANGED.into());
        }
        if mode == Edit::Enable && !hashes.insert(&target.sha512) {
            return Err("Выбрано несколько копий одного ZIP.".into());
        }
        b.change(
            &target.file,
            mode,
            match mode {
                Edit::Enable => "Сделать доступным в игре",
                Edit::Disable => "Оставить в сборке отключённым",
                Edit::Remove => "Сохранить для отмены действия",
            }
            .into(),
        )?;
    }
    b.publish(slot)
}

pub(super) fn catalog(
    w: &Work<'_>,
    kind: Kind,
    project: &str,
    version: &str,
    slot: &mut Option<Pending>,
) -> Result<Value> {
    let mut b = Builder::new(w, kind)?;
    (w.stage)("Проверяем версии и зависимости", 0, 0);
    let api = w
        .api()?
        .with_author(project, version, kind.project_type(), &w.p.version, None)?;
    let installed = inventory(&mut b)?;
    let (plan, linked) = resolve_bundle(w, &api, kind.into(), project, version, installed)?;
    b.pending.linked = linked;
    b.info.description = plan.description;
    b.info.warnings = plan.warnings;
    b.optional = plan.optional;
    if plan.picks.is_empty() {
        // A queued request can arrive after the same version was committed.
        // Reuse the exact enabled bytes and still repair linked dependencies.
        let root = plan
            .selected
            .iter()
            .find(|v| v.project_id == project)
            .ok_or(CHANGED)?;
        let file =
            crate::mods::api::visual::archive(kind, &w.p.version, project, root).ok_or(CHANGED)?;
        let item = b
            .items
            .iter()
            .find(|i| i.enabled && !i.folder && i.sha512 == file.sha512 && i.size == file.size)
            .ok_or(CHANGED)?;
        b.changes.push(Change {
            action: "Оставить",
            file: item.file.clone(),
            reason: "Этот выпуск уже есть в сборке".into(),
            size: item.size,
        });
        b.pending.origins.push((file.sha512.clone(), root.clone()));
    } else {
        prepare_zips(&mut b, &api, plan.picks)?;
    }
    b.publish(slot)
}

fn inventory(b: &mut Builder<'_, '_>) -> Result<Vec<resolve::Installed>> {
    let w = b.w;
    let kind = b.pending.kind;
    let known = origin::read(w.data, kind, &mut b.items)?;
    Ok(b.items
        .iter()
        .filter(|i| !i.sha512.is_empty())
        .map(|i| resolve::Installed {
            dest: kind.into(),
            file: i.file.clone(),
            sha512: i.sha512.clone(),
            enabled: i.enabled,
            origin: known.get(&i.sha512).cloned(),
        })
        .collect())
}

fn prepare_zips(b: &mut Builder<'_, '_>, api: &Api, picks: Vec<resolve::Pick>) -> Result<()> {
    let w = b.w;
    let kind = b.pending.kind;
    let total = picks.iter().map(|p| p.file.size).sum();
    let stage = match b.pending.stage.take() {
        Some(stage) => stage,
        None => Stage::new(w.root)?,
    };
    let mut done = 0;
    for mut pick in picks {
        w.check()?;
        crate::mods::api::authors::annotate(&pick.version, &pick.file, &mut pick.reason)?;
        let sha = pick.file.sha512.clone();
        let file = normalized(&pick.file.filename)?;
        if kind == Kind::Shader {
            if let Some(provider) = &b.provider {
                let target = match provider.as_str() {
                    "Oculus" | "Iris" => "iris",
                    _ => "optifine",
                };
                if !pick.version.loaders.iter().any(|v| v == target) {
                    b.info.warnings.push(format!(
                        "Автор «{file}» не указал поддержку {provider}. Проверь совместимость."
                    ));
                }
            }
        }
        let already = b
            .items
            .iter()
            .filter(|i| i.sha512 == sha)
            .max_by_key(|i| i.enabled);
        if let Some(found) = already {
            let existing = found.file.clone();
            if !found.enabled {
                if let Some(old) = pick.replace.as_deref() {
                    b.change(old, Edit::Remove, "Замена версии этого проекта".into())?;
                }
                b.change(&existing, Edit::Enable, pick.reason)?;
            }
        } else {
            let path = stage.next();
            (w.stage)(&format!("Загружаем {file}"), done, total);
            api.visual_download(&pick.file, &path)?;
            (w.stage)(&format!("Проверяем {file}"), done, total);
            ensure_real(&path)?;
            if std::fs::metadata(&path).map_err(disk)?.len() != pick.file.size {
                return Err(STALE_ZIP.into());
            }
            b.add(
                path,
                file,
                sha.clone(),
                pick.file.size,
                pick.reason,
                pick.replace.as_deref(),
            )?;
        }
        done += pick.file.size;
        b.pending.origins.push((sha, pick.version));
    }
    b.pending.stage = Some(stage);
    Ok(())
}

#[derive(Default)]
pub(crate) struct Linked {
    visuals: Vec<Pending>,
    mods: Option<mods::Required>,
}

fn mod_work<'a>(w: &'a Work<'_>) -> mods::Work<'a> {
    mods::Work {
        data: w.data,
        root: w.root.to_owned(),
        p: w.p,
        mode: w.mode,
        stop: w.stop.clone(),
        history: w.history.clone(),
        stage: w.stage,
    }
}

fn resolve_bundle(
    w: &Work<'_>,
    api: &Api,
    root: resolve::Destination,
    project: &str,
    version: &str,
    mut installed: Vec<resolve::Installed>,
) -> Result<(resolve::Plan, Linked)> {
    // Discover additional destinations lazily so single-category downloads
    // never scan unrelated directories. Re-solve with their installed versions
    // and constraints before downloading anything.
    let mut extra: Vec<Builder<'_, '_>> = vec![];
    let mut plan = loop {
        let plan = resolve::plan(api, root, &w.p.version, project, version, &installed)?;
        let missing = plan.picks.iter().find_map(|p| match p.dest {
            resolve::Destination::Visual(kind)
                if p.dest != root && !extra.iter().any(|b| b.pending.kind == kind) =>
            {
                Some(kind)
            }
            _ => None,
        });
        let Some(kind) = missing else {
            break plan;
        };
        let mut b = Builder::new(w, kind)?;
        installed.extend(inventory(&mut b)?);
        extra.push(b);
    };
    let (mods, graphics) = mod_work(w).prepare_required(&plan.mods, &plan.selected)?;
    // A mod brought in by this ZIP can itself require another resource pack.
    // Merge into the existing per-directory journal, never stage two writes
    // against the same snapshot.
    for pick in &graphics {
        let resolve::Destination::Visual(kind) = pick.dest else {
            return Err(CHANGED.into());
        };
        if pick.dest != root && !extra.iter().any(|b| b.pending.kind == kind) {
            let mut b = Builder::new(w, kind)?;
            installed.extend(inventory(&mut b)?);
            extra.push(b);
        }
    }
    append_graphics(&mut plan.picks, graphics, &installed, &plan.selected)?;
    let mut linked = Linked {
        mods,
        ..Default::default()
    };
    for mut b in extra {
        let dest = resolve::Destination::Visual(b.pending.kind);
        let (picks, rest) = std::mem::take(&mut plan.picks)
            .into_iter()
            .partition(|p| p.dest == dest);
        plan.picks = rest;
        prepare_zips(&mut b, api, picks)?;
        linked.visuals.push(b.pending);
    }
    Ok((plan, linked))
}

fn append_graphics(
    picks: &mut Vec<resolve::Pick>,
    requested: Vec<resolve::Pick>,
    installed: &[resolve::Installed],
    external: &[Version],
) -> Result<()> {
    for pick in requested {
        let v = &pick.version;
        if let Some(selected) = picks
            .iter()
            .map(|p| &p.version)
            .chain(external)
            .find(|a| a.project_id == v.project_id)
        {
            if selected.id != v.id {
                return Err(format!("Для «{}» требуются разные версии.", v.name));
            }
            continue;
        }
        if let Some(other) = external
            .iter()
            .chain(picks.iter().map(|p| &p.version))
            .find(|other| conflicts(v, other) || conflicts(other, v))
        {
            return Err(format!(
                "«{}» и «{}» несовместимы по данным Modrinth.",
                v.name, other.name
            ));
        }
        // Never silently replace another active ZIP on a mod's behalf.
        for item in installed.iter().filter(|i| i.enabled) {
            let Some(other) = item.origin.as_ref() else {
                continue;
            };
            if other.project_id == v.project_id
                && (item.sha512 != pick.file.sha512 || item.dest != pick.dest)
            {
                return Err(format!(
                    "В сборке уже есть другая версия «{}». Сначала отключи «{}».",
                    v.name, item.file
                ));
            }
            // Only keep constraints belonging to active, non-superseded files.
            if external.iter().any(|e| e.project_id == other.project_id) {
                continue;
            }
            if conflicts(v, other) || conflicts(other, v) {
                return Err(format!(
                    "«{}» и «{}» несовместимы по данным Modrinth.",
                    v.name, other.name
                ));
            }
        }
        picks.push(pick);
    }
    let total = picks
        .iter()
        .try_fold(0u64, |sum, p| sum.checked_add(p.file.size))
        .unwrap_or(u64::MAX);
    if total > MAX_TOTAL || picks.len() > 128 {
        return Err("План превышает лимит в 2 ГиБ или 128 пакетов.".into());
    }
    Ok(())
}

fn conflicts(a: &Version, b: &Version) -> bool {
    a.dependencies.iter().any(|d| {
        d.dependency_type == "incompatible"
            && (d.project_id.is_some() || d.version_id.is_some())
            && d.project_id.as_ref().is_none_or(|id| *id == b.project_id)
            && d.version_id.as_ref().is_none_or(|id| *id == b.id)
    })
}

impl Linked {
    pub(crate) fn for_mods(
        w: &Work<'_>,
        api: &Api,
        requested: Vec<resolve::Pick>,
        changes: &mut Vec<Value>,
        warnings: &mut Vec<String>,
    ) -> Result<Self> {
        super::recover(w.root)?;
        let mut linked = Self::default();
        for kind in [Kind::Resource, Kind::Shader] {
            let dest = resolve::Destination::Visual(kind);
            if !requested.iter().any(|p| p.dest == dest) {
                continue;
            }
            let mut b = Builder::new(w, kind)?;
            let installed = inventory(&mut b)?;
            let mut picks = Vec::new();
            append_graphics(
                &mut picks,
                requested
                    .iter()
                    .filter(|p| p.dest == dest)
                    .cloned()
                    .collect(),
                &installed,
                &[],
            )?;
            prepare_zips(&mut b, api, picks)?;
            for item in &b.changes {
                changes.push(json!(item));
            }
            warnings.extend(b.info.warnings);
            linked.visuals.push(b.pending);
        }
        Ok(linked)
    }

    pub(crate) fn has_changes(&self) -> bool {
        self.visuals.iter().any(|p| !p.actions.is_empty())
    }

    pub(crate) fn installed(w: &Work<'_>, kind: Kind) -> Result<Vec<(bool, Version)>> {
        let mut rows = scan::list(w, kind)?;
        let known = origin::read(w.data, kind, &mut rows)?;
        let mut out = vec![];
        for item in rows.iter().filter(|item| !item.folder) {
            if let Some(v) = known.get(&item.sha512).filter(|v| {
                crate::mods::api::visual::archive(kind, &w.p.version, &v.project_id, v)
                    .is_some_and(|file| file.sha512 == item.sha512 && file.size == item.size)
            }) {
                out.push((item.enabled, v.clone()));
            }
        }
        Ok(out)
    }

    pub(crate) fn active(w: &Work<'_>) -> Result<BTreeMap<String, String>> {
        let mut out = BTreeMap::new();
        for kind in [Kind::Resource, Kind::Shader] {
            for (enabled, v) in Self::installed(w, kind)? {
                if enabled {
                    out.insert(v.project_id, v.id);
                }
            }
        }
        Ok(out)
    }

    pub(crate) fn for_world(
        w: &Work<'_>,
        api: &Api,
        project: &str,
        version: &str,
        installed: Vec<resolve::Installed>,
    ) -> Result<(Self, Vec<resolve::Pick>, Vec<String>)> {
        super::recover(w.root)?;
        let (plan, linked) = resolve_bundle(
            w,
            api,
            resolve::Destination::Data,
            project,
            version,
            installed,
        )?;
        Ok((linked, plan.picks, plan.warnings))
    }

    /// The caller holds the profile writer. A failed operation must never
    /// undo pre-existing entries, only journals advanced by this commit.
    pub(crate) fn commit(self, w: &Work<'_>, finish: impl FnOnce() -> Result<()>) -> Result<()> {
        w.check()?;
        let applied_mods = match self.mods {
            Some(required) => required.apply(&mod_work(w))?,
            None => false,
        };
        let mut changed = vec![];
        let result = (|| {
            for p in self.visuals {
                let kind = p.kind;
                let writing = !p.actions.is_empty();
                p.apply(w)?;
                if writing {
                    changed.push(kind);
                }
            }
            w.check()?;
            finish()
        })();
        if let Err(e) = result {
            let mut failed = false;
            for kind in changed.into_iter().rev() {
                failed |= journal::undo(w.root, kind).is_err();
            }
            if applied_mods {
                failed |= mods::Required::undo(w.root).is_err();
            }
            if failed {
                return Err(format!("{e} Не все зависимости удалось вернуть в исходное состояние. Проверь состав сборки."));
            }
            return Err(e);
        }
        Ok(())
    }
}

#[test]
fn failed_parent_rolls_back_only_newly_linked_graphics() {
    let _offline = crate::mods::api::fixture::offline();
    super::tests::fixture(|_, w| {
        let source = w.data.join("required.zip");
        std::fs::write(
            &source,
            include_bytes!("../../../docs/BlockHarbor-Menu-1.21.1.zip"),
        )
        .unwrap();
        let dest = w.root.join("resourcepacks/required.zip");
        let original = w.root.join("resourcepacks/readme.txt");
        std::fs::create_dir_all(original.parent().unwrap()).unwrap();
        std::fs::write(&original, b"preserve").unwrap();
        let prepare = || {
            let mut slot = None;
            local(&w, Kind::Resource, &source, &mut slot).unwrap();
            Linked {
                visuals: vec![slot.unwrap()],
                mods: None,
            }
        };
        let failed = prepare().commit(&w, || {
            assert!(dest.exists());
            Err("parent failed".into())
        });
        assert_eq!(failed.unwrap_err(), "parent failed");
        assert!(!dest.exists());
        assert_eq!(std::fs::read(&original).unwrap(), b"preserve");
        prepare().commit(&w, || Ok(())).unwrap();
        assert!(dest.exists());
    });
}

#[test]
fn reverse_incompatibility_across_zip_jar_zip_bridge_is_rejected() {
    let extra = Version {
        id: "B1".into(),
        project_id: "B".into(),
        ..Default::default()
    };
    let selected = Version {
        id: "A1".into(),
        project_id: "A".into(),
        dependencies: vec![crate::mods::api::Dependency {
            project_id: Some("B".into()),
            version_id: Some("B1".into()),
            dependency_type: "incompatible".into(),
        }],
        ..Default::default()
    };
    let input = resolve::Pick {
        dest: Kind::Resource.into(),
        version: extra,
        file: Default::default(),
        reason: String::new(),
        replace: None,
    };
    let mut picks = vec![];
    assert!(append_graphics(&mut picks, vec![input], &[], &[selected])
        .unwrap_err()
        .contains("несовместимы"));
    assert!(picks.is_empty());
}
