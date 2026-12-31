//! Project the entire operation into memory. Downloads land outside mods/,
//! on the same volume. Only a confirmed, fresh plan can reach the journal.
use super::{
    api::{Api, Version},
    check, diagnose, journal, resolve, scan, Action, Cache, Edit, Entry, Pending, Snapshot, Work,
};
use crate::{disk, ensure_real, Result};
use serde_json::{json, Value};
use std::collections::{BTreeSet, HashSet};
use std::fs::{File, OpenOptions};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

const CAP: &str = "Слишком много новых зависимостей. Раздели установку на несколько шагов.";
const COLLISION: &str = "Такое имя уже занято в сборке. Проверь файлы в папке mods.";

pub(super) struct Draft<'a> {
    work: &'a Work<'a>,
    cache: &'a Cache,
    original: Vec<Entry>,
    after: Vec<Entry>,
    dir: Option<tempfile::TempDir>,
    actions: Vec<Action>,
    changes: Vec<Value>,
    warnings: Vec<String>,
    optional: Vec<String>,
    blocked: bool,
    destructive: bool,
    repair_all: bool,
    staged_bytes: u64,
    graphics: Vec<crate::visual::Pick>,
    linked: Vec<Version>,
    updates: Vec<journal::Update>,
    update_channel: Option<super::updates::Channel>,
}

impl<'a> Draft<'a> {
    pub fn new(work: &'a Work<'a>, cache: &'a Cache, entries: Vec<Entry>) -> Self {
        Self {
            work,
            cache,
            original: entries.clone(),
            after: entries,
            dir: None,
            actions: vec![],
            changes: vec![],
            warnings: vec![],
            optional: vec![],
            blocked: false,
            destructive: false,
            repair_all: false,
            staged_bytes: 0,
            graphics: vec![],
            linked: vec![],
            updates: vec![],
            update_channel: None,
        }
    }

    fn destination(&mut self, bytes: u64) -> Result<PathBuf> {
        self.staged_bytes = self.staged_bytes.saturating_add(bytes);
        if bytes > scan::MAX_BYTES
            || self.staged_bytes > 2 * 1024 * 1024 * 1024
            || self.actions.len() >= 256
        {
            return Err(CAP.into());
        }
        let base = self.work.root.join(".bh");
        ensure_real(&base)?;
        std::fs::create_dir_all(&base).map_err(disk)?;
        if self.dir.is_none() {
            self.dir = Some(
                tempfile::Builder::new()
                    .prefix("mod-preview-")
                    .rand_bytes(24)
                    .tempdir_in(&base)
                    .map_err(disk)?,
            );
        }
        let name = format!("{}.part", uuid::Uuid::new_v4().simple());
        Ok(self.dir.as_ref().ok_or(CAP)?.path().join(name))
    }

    fn change(&mut self, item: &Entry, action: &str, reason: &str) {
        self.changes.push(json!({"name":item.name(),"version":item.version(),"file":item.file,"action":action,"reason":reason}));
    }

    // File names are labels, not project identities. A legitimate JAR
    // from another project can have exactly the same name (including a
    // Windows case alias). Preserve it, and reserve a stable alternate leaf
    // in the projected inventory before committing anything to the journal.
    fn target_name(&self, requested: &str, sha: &str, adding: bool) -> Result<String> {
        if !journal::valid(requested) {
            return Err(COLLISION.into());
        }
        let occupied = |name: &str| {
            let lower = name.to_lowercase();
            self.after.iter().any(|e| e.file.to_lowercase() == lower)
                || self.actions.iter().any(|a| match a {
                    Action::Remove { name: prev } => {
                        prev.to_lowercase() == lower && (!adding || prev != name)
                    }
                    Action::Rename { from, .. } => from.to_lowercase() == lower,
                    Action::Add { .. } => false,
                })
        };
        let disabled = requested.to_ascii_lowercase().ends_with(".disabled");
        if !occupied(requested) && (disabled || requested.len() <= 246) {
            return Ok(requested.into());
        }
        if sha.len() != 128 || !sha.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(COLLISION.into());
        }
        let suffix = if disabled { ".jar.disabled" } else { ".jar" };
        let stem = &requested[..requested.len() - suffix.len()];
        let mut end = stem.len().min(185);
        while !stem.is_char_boundary(end) {
            end -= 1;
        }
        let stem = &stem[..end];
        for n in 0..=64 {
            let extra = if n == 0 {
                String::new()
            } else {
                format!("-{n}")
            };
            let name = format!("{stem}-bh-{}{extra}{suffix}", &sha[..12]);
            if journal::valid(&name) && !occupied(&name) {
                return Ok(name);
            }
        }
        Err(COLLISION.into())
    }

    fn take(&mut self, file: &str) -> Result<Entry> {
        let i = self
            .after
            .iter()
            .position(|e| e.file == file)
            .ok_or(scan::CHANGED)?;
        Ok(self.after.remove(i))
    }

    fn toggle(&mut self, mut e: Entry, reason: &str) -> Result<()> {
        let enabled = e.enabled();
        let to = if enabled {
            format!("{}.disabled", e.file)
        } else {
            e.file[..e.file.len() - ".disabled".len()].to_owned()
        };
        // An update receipt must preserve its exact disabled -> active pair.
        let target = self.target_name(&to, &e.sha, false)?;
        if self.update_channel.is_some() && target != to {
            return Err(COLLISION.into());
        }
        let to = target;
        self.change(
            &e,
            if enabled {
                "Отключить"
            } else {
                "Включить"
            },
            reason,
        );
        self.actions.push(Action::Rename {
            from: e.file,
            to: to.clone(),
        });
        e.file = to;
        self.after.push(e);
        Ok(())
    }

    pub fn edit(&mut self, files: Vec<String>, mode: Edit) -> Result<()> {
        if files.is_empty() || files.len() > 4096 {
            return Err("Выбери моды из списка.".into());
        }
        let mut unique = HashSet::new();
        self.destructive = mode != Edit::Enable;
        for file in files {
            if !unique.insert(file.clone()) || !self.original.iter().any(|e| e.file == file) {
                return Err(scan::CHANGED.into());
            }
            let e = self.take(&file)?;
            if mode == Edit::Remove {
                self.change(&e, "Убрать", "Сохраним в корзине сборки");
                self.actions.push(Action::Remove { name: e.file });
            } else if e.enabled() == (mode == Edit::Enable) {
                self.after.push(e);
            } else {
                self.toggle(e, "Выбрано вручную")?;
            }
        }
        if mode == Edit::Enable {
            let previous = diagnose::analyze(&self.original, self.work);
            if diagnose::analyze_linked(&self.after, self.work, &self.linked)
                .difference(&previous)
                .any(|f| f.missing.is_some() || f.project.is_some())
            {
                self.fill(&self.work.api()?)?;
            }
        }
        Ok(())
    }

    fn known(&mut self, api: &Api, extra: &mut [(PathBuf, Entry)]) -> Result<()> {
        let mut hashes: Vec<_> = self
            .after
            .iter()
            .filter(|e| e.origin.is_none() && !e.sha.is_empty())
            .map(|e| e.sha.clone())
            .collect();
        hashes.extend(
            extra
                .iter()
                .filter(|(_, e)| e.origin.is_none())
                .map(|(_, e)| e.sha.clone()),
        );
        if hashes.is_empty() {
            return Ok(());
        }
        (self.work.stage)("Сверяем SHA-512 с Modrinth", 0, 0);
        let versions = match api.hashes(&hashes) {
            Ok(map) => map,
            Err(e) => {
                check(&self.work.stop)?;
                self.warnings.push(format!("Не удалось опознать часть файлов через Modrinth. Проверены локальные метаданные. {e}"));
                return Ok(());
            }
        };
        for (sha, v) in &versions {
            self.cache.remember(sha, v)?;
        }
        for e in self.after.iter_mut().chain(self.original.iter_mut()) {
            if let Some(v) = versions.get(&e.sha) {
                e.origin = Some(v.clone());
            }
        }
        for (_, e) in extra {
            if e.origin.is_none() {
                e.origin = versions.get(&e.sha).cloned();
            }
        }
        Ok(())
    }

    fn add(
        &mut self,
        src: PathBuf,
        mut e: Entry,
        replacing: Option<&str>,
        why: &str,
    ) -> Result<()> {
        if let Some(err) = &e.error {
            return Err(format!("{} · {err}", e.file));
        }
        if !e.enabled() {
            return Err("Ожидается файл с расширением .jar.".into());
        }
        if let Some(old) = replacing {
            let removed = self.take(old)?;
            self.change(&removed, "Заменить", "Предыдущий файл останется в корзине");
            self.actions.push(Action::Remove { name: removed.file });
        }
        e.file = self.target_name(&e.file, &e.sha, true)?;
        if let Some(update) = self
            .updates
            .iter_mut()
            .find(|u| Some(u.from.as_str()) == replacing)
        {
            update.to = e.file.clone();
        }
        if self.after.iter().any(|x| x.sha == e.sha) {
            return Err("Этот JAR уже есть в сборке.".into());
        }
        self.change(&e, "Установить", why);
        self.actions.push(Action::Add {
            src,
            name: e.file.clone(),
            sha512: e.sha.clone(),
        });
        self.after.push(e);
        Ok(())
    }

    fn installed(&self) -> Vec<resolve::Installed> {
        self.after
            .iter()
            .filter_map(|e| {
                e.origin.clone().map(|version| resolve::Installed {
                    file: e.file.clone(),
                    enabled: e.enabled(),
                    version,
                })
            })
            .collect()
    }

    pub fn updates(&mut self, roots: &[Version], channel: super::updates::Channel) -> Result<()> {
        check(&self.work.stop)?;
        self.update_channel = Some(channel);
        let api = self.work.api()?;
        (self.work.stage)("Сверяем общие зависимости и закреплённые версии", 0, 0);
        let r = resolve::updates(
            &api,
            self.work,
            roots,
            &self.installed(),
            &self.after,
            channel,
        )?;
        // Never turn an update of one project into an implicit replacement
        // of a different installed project, even through descriptor repair.
        for root in roots {
            let replaced = r
                .chosen
                .iter()
                .find(|c| c.version.id == root.id && c.version.project_id == root.project_id)
                .and_then(|c| c.replace.as_deref())
                .ok_or(scan::CHANGED)?;
            let old = self
                .original
                .iter()
                .find(|e| {
                    e.enabled()
                        && e.file == replaced
                        && e.origin
                            .as_ref()
                            .is_some_and(|v| v.project_id == root.project_id)
                })
                .ok_or(scan::CHANGED)?;
            if scan::digest(
                &self.work.root.join("mods").join(&old.file),
                &self.work.stop,
            )? != old.sha
            {
                return Err(scan::CHANGED.into());
            }
        }
        if r.chosen.iter().filter(|c| c.replace.is_some()).count() != roots.len() {
            return Err("Для этого набора нужно обновить ещё один установленный мод. Выбери его в списке обновлений.".into());
        }
        self.stage(&api, r, None, true)?;
        self.fill(&api)
    }

    fn project(&mut self, api: &Api, id: &str, version: &str, why: Option<&str>) -> Result<()> {
        check(&self.work.stop)?;
        (self.work.stage)("Подбираем обязательные зависимости", 0, 0);
        let installed = self.installed();
        let manual_update = why.is_some()
            && version.is_empty()
            && installed
                .iter()
                .any(|e| e.enabled && e.version.project_id == id);
        let solver = if why.is_some() && !manual_update {
            resolve::required
        } else {
            resolve::resolve
        };
        let r = solver(api, self.work, id, version, &installed, &self.after)?;
        self.stage(api, r, why.map(|why| (id, why)), false)
    }

    fn check_replacement(&self, from: Option<&str>, next: &Entry) -> Result<()> {
        if self.update_channel.is_none() {
            return Ok(());
        }
        let Some(file) = from else { return Ok(()) };
        let old = self
            .original
            .iter()
            .find(|e| e.file == file && e.enabled())
            .ok_or(scan::CHANGED)?;
        if let Some(reason) = &next.error {
            return Err(format!("{} · {reason}", next.file));
        }
        if !old.primary().any(|a| next.primary().any(|b| a.id == b.id)) {
            return Err(format!(
                "У нового файла «{}» другой идентификатор мода. Проверь выпуск вручную.",
                next.file
            ));
        }
        Ok(())
    }

    // Only selected update batches use parallel transfers. The native
    // resolution stays in the same order as the preview, independent of
    // download completion order. No worker touches the instance's mods/.
    fn fetch_updates(
        &mut self,
        api: &Api,
        choices: &mut [resolve::Choice],
    ) -> Result<std::collections::BTreeMap<String, PathBuf>> {
        let mut files = std::collections::BTreeMap::new();
        let Some(channel) = self.update_channel else {
            return Ok(files);
        };
        let mut jobs = vec![];
        for c in choices {
            check(&self.work.stop)?;
            if !channel.accepts(&c.version.version_type) {
                return Err("Один из выбранных модов требует предварительный выпуск. Сверь доступные версии в каталоге.".into());
            }
            super::api::cdn(&c.file)?;
            // A disabled file copied in Explorer may have no catalog record.
            // Compare against the known target locally without submitting it.
            if c.enable.is_none() {
                c.enable = self
                    .after
                    .iter()
                    .find(|e| {
                        !e.enabled()
                            && e.error.is_none()
                            && e.size == c.file.size
                            && e.sha.eq_ignore_ascii_case(&c.file.sha512)
                    })
                    .map(|e| e.file.clone());
            }
            if c.enable.is_some() {
                continue;
            }
            let dest = self.destination(c.file.size)?;
            if files
                .insert(c.version.project_id.clone(), dest.clone())
                .is_some()
            {
                return Err(scan::CHANGED.into());
            }
            jobs.push((c.file.clone(), dest));
        }
        if !jobs.is_empty() {
            crate::space::mod_updates(&self.work.root, jobs.iter().map(|(f, _)| f.size).sum())?;
            api.download_batch(&jobs, self.work.stage)?;
        }
        Ok(files)
    }

    fn stage(
        &mut self,
        api: &Api,
        mut r: resolve::Resolution,
        why: Option<(&str, &str)>,
        roots: bool,
    ) -> Result<()> {
        let p = self.work.p;
        if self.update_channel.is_some() && !roots && r.chosen.iter().any(|c| c.replace.is_some()) {
            return Err("Зависимость требует замены установленного мода. Добавь его в обновление или проверь версии вручную.".into());
        }
        for pick in r.graphics {
            if let Some(previous) = self
                .linked
                .iter()
                .find(|v| v.project_id == pick.version.project_id)
            {
                if previous.id != pick.version.id {
                    return Err(format!("Для «{}» нужны разные версии.", pick.version.name));
                }
                continue;
            }
            self.staged_bytes = self.staged_bytes.saturating_add(pick.file.size);
            if self.staged_bytes > 2 * 1024 * 1024 * 1024 || self.graphics.len() >= 128 {
                return Err(CAP.into());
            }
            self.linked.push(pick.version.clone());
            self.graphics.push(pick);
        }
        let mut fetched = self.fetch_updates(api, &mut r.chosen)?;
        self.optional.append(&mut r.optional);
        self.warnings.append(&mut r.warnings);
        let count = r.chosen.len() as u64;
        for (i, mut c) in r.chosen.into_iter().enumerate() {
            check(&self.work.stop)?;
            super::api::authors::annotate(&c.version, &c.file, &mut c.reason)?;
            let reason = why
                .filter(|(id, _)| *id == c.version.project_id)
                .map_or(c.reason.as_str(), |(_, text)| text);
            // A previous file may have no project record when the reverse
            // hash lookup is offline. A verified digest is stronger than a
            // filename and also recognises locally renamed dependencies.
            if self.update_channel.is_none() && c.enable.is_none() && c.file.sha512.len() == 128 {
                if let Some(existing) = self
                    .after
                    .iter_mut()
                    .filter(|e| {
                        e.error.is_none()
                            && e.size == c.file.size
                            && e.sha.eq_ignore_ascii_case(&c.file.sha512)
                            && e.origin
                                .as_ref()
                                .is_none_or(|v| v.project_id == c.version.project_id)
                    })
                    .max_by_key(|e| e.enabled())
                {
                    // The installed Modrinth and GitHub IDs can differ for
                    // exactly the same bytes. Keep the current source record.
                    if existing.enabled() && c.replace.as_ref() == Some(&existing.file) {
                        continue;
                    }
                    if existing.enabled() && c.replace.is_none() {
                        self.cache.remember(&existing.sha, &c.version)?;
                        existing.origin = Some(c.version);
                        continue;
                    }
                    if !existing.enabled() {
                        c.enable = Some(existing.file.clone());
                    }
                }
            }
            if roots {
                if let Some(from) = c.replace.as_ref() {
                    let old = self
                        .original
                        .iter()
                        .find(|e| e.file == *from)
                        .and_then(|e| e.origin.as_ref())
                        .ok_or(scan::CHANGED)?;
                    let to = c
                        .enable
                        .as_ref()
                        .map(|name| name[..name.len() - ".disabled".len()].to_owned())
                        .unwrap_or_else(|| c.file.filename.clone());
                    if c.enable.is_some() && from.eq_ignore_ascii_case(&to) {
                        return Err("Включённый и выключенный JAR имеют одинаковое имя. Переименуй выключенную копию и повтори проверку.".into());
                    }
                    self.updates.push(journal::Update {
                        from: from.clone(),
                        to,
                        before: old.version_number.clone(),
                        after: c.version.version_number.clone(),
                    });
                }
            }
            if let Some(disabled) = c.enable {
                let mut e = self.take(&disabled)?;
                if e.enabled()
                    || e.error.is_some()
                    || !e.sha.eq_ignore_ascii_case(&c.file.sha512)
                    || e.size != c.file.size
                {
                    return Err("Отключённый JAR не совпадает с основным файлом выпуска. Проверь папку модов.".into());
                }
                self.check_replacement(c.replace.as_deref(), &e)?;
                if let Some(file) = c.replace {
                    let old = self.take(&file)?;
                    self.change(&old, "Заменить", "Предыдущая версия останется в корзине");
                    self.actions.push(Action::Remove { name: old.file });
                }
                self.cache.remember(&e.sha, &c.version)?;
                e.origin = Some(c.version);
                self.toggle(e, reason)?;
                continue;
            }
            (self.work.stage)(&format!("Проверяем {}", c.file.filename), i as u64, count);
            let dest = if self.update_channel.is_some() {
                fetched.remove(&c.version.project_id).ok_or(scan::CHANGED)?
            } else {
                let dest = self.destination(c.file.size)?;
                api.download(&c.file, &dest)?;
                dest
            };
            let mut item = Entry::inspect(&dest, c.file.filename, p, &self.work.stop)?;
            if !item.sha.eq_ignore_ascii_case(&c.file.sha512) {
                return Err("Не совпадает SHA-512 загруженного мода.".into());
            }
            self.check_replacement(c.replace.as_deref(), &item)?;
            self.cache.remember(&item.sha, &c.version)?;
            item.origin = Some(c.version);
            self.add(dest, item, c.replace.as_deref(), reason)?;
        }
        Ok(())
    }

    // A manually downloaded Sodium or Iris may not declare Fabric API as
    // required. Include it as a companion only when a compatible file exists.
    // An explicitly disabled or locally renamed API must not get a duplicate.
    fn fabric_companion(&mut self, api: &Api) -> Result<()> {
        use super::starter::{FABRIC_API, IRIS, SODIUM};
        if self.work.p.loader != "fabric"
            || self.after.iter().any(|e| {
                e.has("fabric-api")
                    || e.has("fabric")
                    || e.origin
                        .as_ref()
                        .is_some_and(|v| v.project_id == FABRIC_API)
            })
            || !self.after.iter().any(|e| {
                e.enabled()
                    && e.origin
                        .as_ref()
                        .is_some_and(|v| matches!(v.project_id.as_str(), SODIUM | IRIS))
                    && !self
                        .original
                        .iter()
                        .any(|old| old.enabled() && old.sha == e.sha)
            })
        {
            return Ok(());
        }
        let game = &self.work.p.version;
        if api.versions(FABRIC_API, game, "fabric")?.iter().any(|v| {
            v.project_id == FABRIC_API
                && v.version_type != "alpha"
                && resolve::eligible(v, game, "fabric")
        }) {
            self.project(api, FABRIC_API, "", Some("Библиотека Fabric API"))?;
        }
        Ok(())
    }

    pub fn catalog(&mut self, project: &str, version: &str) -> Result<()> {
        let api = self.work.api()?;
        let profile = self.work.p;
        let pin = if version.is_empty() {
            super::api::authors::automatic_pin(project, &profile.version, &profile.loader, || {
                api.versions(project, &profile.version, &profile.loader)
            })
        } else {
            None
        };
        // A cancelled lookup must never start a fallback download.
        check(&self.work.stop)?;
        let version = pin.as_deref().unwrap_or(version);
        let api = api.with_author(
            project,
            version,
            "mod",
            &self.work.p.version,
            Some(&self.work.p.loader),
        )?;
        self.known(&api, &mut [])?;
        let info = api.project(project)?;
        if info.id != project || info.project_type != "mod" || info.client_side == "unsupported" {
            return Err("Проект не подходит для установки на клиент Minecraft.".into());
        }
        self.project(&api, project, version, None)?;
        self.fabric_companion(&api)?;
        self.fill(&api)
    }

    // Never expand relative paths from an archive in the user's mods folder.
    // Every JAR goes through the same inspector and a single staged edit.
    pub fn local_archive(&mut self, path: &Path) -> Result<()> {
        let mut ar = crate::packs::archive::Archive::open_with_stop(path, &self.work.stop)?;
        let mut total = 0u64;
        let mut entries = Vec::new();
        let mut names = HashSet::new();
        for entry in ar.entries() {
            if !entry.name.to_ascii_lowercase().ends_with(".jar") {
                continue;
            }
            let file = entry.name.rsplit('/').next().unwrap_or_default();
            if !journal::valid(file) || !names.insert(file.to_lowercase()) {
                return Err(COLLISION.into());
            }
            total = total.saturating_add(entry.size);
            if total > 512 * 1024 * 1024 || entries.len() >= 64 {
                return Err(CAP.into());
            }
            entries.push((entry.name.clone(), file.to_owned()));
        }
        if entries.is_empty() {
            return Err("В архиве не найдено файлов модов JAR.".into());
        }
        let dir = tempfile::tempdir().map_err(disk)?;
        let mut staged = Vec::with_capacity(entries.len());
        for (entry, name) in entries {
            ar.extract(&entry, dir.path(), &name, &self.work.stop)?;
            staged.push(self.stage_local(&dir.path().join(name))?);
        }
        drop(dir);
        self.install_local(staged)
    }

    pub fn local(&mut self, path: &Path) -> Result<()> {
        let item = self.stage_local(path)?;
        self.install_local(vec![item])
    }

    fn stage_local(&mut self, path: &Path) -> Result<(PathBuf, Entry)> {
        let file = path
            .file_name()
            .and_then(|s| s.to_str())
            .filter(|s| journal::valid(s) && s.to_ascii_lowercase().ends_with(".jar"))
            .ok_or("Выбери файл мода с расширением .jar.")?
            .to_owned();
        let size = scan::regular(path)?.len();
        let dest = self.destination(size)?;
        let mut out = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&dest)
            .map_err(disk)?;
        let copied = std::io::copy(
            &mut File::open(path).map_err(disk)?.take(size + 1),
            &mut out,
        )
        .map_err(disk)?;
        if copied != size {
            return Err(scan::CHANGED.into());
        }
        out.sync_all().map_err(disk)?;
        drop(out);
        let mut e = Entry::inspect(&dest, file, self.work.p, &self.work.stop)?;
        if let Some(err) = &e.error {
            return Err(err.clone());
        }
        e.origin = super::api::authors::by_hash(&e.sha, "mod");
        Ok((dest, e))
    }

    // Resolve the entire selection together. An earlier JAR may depend on a
    // library at the end of the ZIP. Looking it up before staging every file
    // could fetch the wrong release or reject a complete offline bundle.
    fn install_local(&mut self, mut staged: Vec<(PathBuf, Entry)>) -> Result<()> {
        let api = self.work.api()?;
        if staged
            .iter()
            .any(|(_, e)| e.origin.is_none() && !self.after.iter().any(|f| f.sha == e.sha))
        {
            self.known(&api, &mut staged)?;
        }
        let before = self.actions.len();
        for (dest, e) in staged {
            if let Some(current) = self.after.iter().find(|f| f.sha == e.sha) {
                if !current.enabled() {
                    let file = current.file.clone();
                    let entry = self.take(&file)?;
                    self.toggle(entry, "Выбрано вручную")?;
                }
                continue;
            }
            self.add_local(dest, e)?;
        }
        if self.actions.len() == before {
            return Ok(());
        }
        self.fabric_companion(&api)?;
        self.fill(&api)
    }

    fn add_local(&mut self, dest: PathBuf, e: Entry) -> Result<()> {
        let mut replace = None;
        if let Some(v) = &e.origin {
            let p = self.work.p;
            if !v.game_versions.contains(&p.version) || !v.loaders.contains(&p.loader) {
                return Err(
                    "По данным каталога этот файл не подходит для версии игры или загрузчика."
                        .into(),
                );
            }
            replace = self
                .after
                .iter()
                .find(|f| {
                    f.enabled()
                        && f.origin
                            .as_ref()
                            .is_some_and(|a| a.project_id == v.project_id)
                })
                .map(|f| f.file.clone());
        } else {
            self.warnings.push("Источник JAR не подтверждён Modrinth. Устанавливай мод только от знакомого автора.".into());
        }
        self.add(dest, e, replace.as_deref(), "Выбран локальный JAR")
    }

    pub fn repair(&mut self) -> Result<()> {
        let api = self.work.api()?;
        self.repair_all = true;
        self.known(&api, &mut [])?;
        self.fill(&api)
    }

    // A disabled file may belong to another game, loader or version
    // range. Simulate each plausible activation in the projected inventory.
    // Reuse the launcher's diagnostics so that loader rules, duplicate IDs
    // and both directions of incompatibility agree with the final check.
    fn disabled_provider(
        &mut self,
        finding: &diagnose::Finding,
        current: &BTreeSet<diagnose::Finding>,
    ) -> Result<Option<String>> {
        let p = self.work.p;
        let mut checked = 0;
        for index in 0..self.after.len() {
            let entry = &self.after[index];
            if entry.enabled() || entry.error.is_some() {
                continue;
            }
            let matches = if let Some((project, pin)) = &finding.project {
                // Explicit pins and replacements always go through the solver.
                pin.is_empty()
                    && !project.is_empty()
                    && entry
                        .origin
                        .as_ref()
                        .is_some_and(|v| &v.project_id == project)
                    && !self.after.iter().any(|e| {
                        e.enabled() && e.origin.as_ref().is_some_and(|v| &v.project_id == project)
                    })
            } else {
                finding.missing.as_deref().is_some_and(|id| entry.has(id))
            };
            if !matches
                || entry.origin.as_ref().is_some_and(|v| {
                    !self
                        .update_channel
                        .unwrap_or(super::updates::Channel::Beta)
                        .accepts(&v.version_type)
                        || !resolve::eligible(v, &p.version, &p.loader)
                })
            {
                continue;
            }
            check(&self.work.stop)?;
            checked += 1;
            if checked > 16 {
                break;
            }
            let active = &entry.file[..entry.file.len() - ".disabled".len()];
            let target = self.target_name(active, &entry.sha, false)?;
            if self.update_channel.is_some() && target != active {
                continue;
            }
            let previous = std::mem::replace(&mut self.after[index].file, target);
            let projected = diagnose::analyze_linked(&self.after, self.work, &self.linked);
            self.after[index].file = previous;
            if projected.contains(finding) {
                continue;
            }
            // Missing transitive libraries are resolved on subsequent
            // iterations. A wrong version of a present library is not a
            // missing edge and must not shadow the next eligible copy.
            if projected
                .difference(current)
                .any(|f| f.hard() && f.missing.is_none() && f.detail.id != "modrinth_missing")
            {
                continue;
            }
            return Ok(Some(self.after[index].file.clone()));
        }
        Ok(None)
    }

    // Fill missing *declared* edges. Never turn a textual search match into
    // an install. Every addition is re-inspected and appears in the preview.
    fn fill(&mut self, api: &Api) -> Result<()> {
        let previous = diagnose::analyze(&self.original, self.work);
        let mut attempted = BTreeSet::new();
        for _ in 0..128 {
            check(&self.work.stop)?;
            let current = diagnose::analyze_linked(&self.after, self.work, &self.linked);
            let candidate = current
                .iter()
                .filter(|f| self.repair_all || !previous.contains(f))
                .filter(|f| f.missing.is_some() || f.project.is_some())
                .filter(|f| !attempted.contains(*f))
                .min_by_key(|f| f.project.is_none());
            let Some(f) = candidate else {
                return Ok(());
            };
            attempted.insert(f.clone());
            let owner = self
                .after
                .iter()
                .find(|e| e.file == f.owner())
                .map_or(f.owner(), |e| e.name());
            let why = format!("Требуется для «{owner}»");
            if let Some(file) = self.disabled_provider(f, &current)? {
                let e = self.take(&file)?;
                self.toggle(e, &why)?;
                continue;
            }
            let from_pin;
            let (id, version) =
                if let Some((id, pin)) = &f.project {
                    if id.is_empty() {
                        from_pin = api.version(pin)?.project_id;
                        (from_pin.as_str(), pin.as_str())
                    } else {
                        (id.as_str(), pin.as_str())
                    }
                } else if let Some(need) = &f.missing {
                    let Some(id) = diagnose::library(need) else {
                        continue;
                    };
                    if self.after.iter().any(|e| {
                        e.enabled() && e.origin.as_ref().is_some_and(|v| v.project_id == id)
                    }) {
                        continue;
                    }
                    (id, "")
                } else {
                    continue;
                };
            // Never replace a newly selected file (or a user-selected pin)
            // as a side effect of a second requirement. Stop on disagreement.
            if let Some(active) = self
                .after
                .iter()
                .find(|e| e.enabled() && e.origin.as_ref().is_some_and(|v| v.project_id == id))
            {
                if self.update_channel.is_some()
                    || !self
                        .original
                        .iter()
                        .any(|e| e.enabled() && e.file == active.file && e.sha == active.sha)
                {
                    self.warnings.push(f.detail.message.clone());
                    self.blocked = true;
                    continue;
                }
            }
            self.project(api, id, version, Some(&why))?;
        }
        Err(CAP.into())
    }

    pub fn finish(mut self, before: Snapshot, slot: &mut Option<Pending>) -> Result<Value> {
        let prev = diagnose::analyze(&self.original, self.work);
        let now = diagnose::analyze_linked(&self.after, self.work, &self.linked);
        for f in &now {
            let new = !prev.contains(f);
            if new || self.repair_all {
                self.warnings.push(f.detail.message.clone());
                if new && f.hard() && !self.destructive {
                    self.blocked = true;
                }
            }
        }
        let graphics = if self.graphics.is_empty() || self.blocked {
            crate::visual::Linked::default()
        } else {
            (self.work.stage)("Подготавливаем обязательные ZIP-пакеты", 0, 0);
            crate::visual::Linked::for_mods(
                &self.work.graphics(),
                &self.work.api()?,
                self.graphics,
                &mut self.changes,
                &mut self.warnings,
            )?
        };
        if self.changes.is_empty() && self.warnings.is_empty() {
            self.warnings
                .push("Все необходимые моды уже установлены.".into());
        }
        // A release title can contain just a version number. Once all JARs
        // are inspected use the actual parent names in the dependency reasons.
        let titles: std::collections::BTreeMap<_, _> = self
            .after
            .iter()
            .filter_map(|e| e.origin.as_ref().map(|v| (resolve::name(v), e.name())))
            .collect();
        for change in &mut self.changes {
            if let Some(reason) = change["reason"]
                .as_str()
                .and_then(|s| s.strip_prefix("Требуется для "))
            {
                let names = reason
                    .split(", ")
                    .map(|label| titles.get(label).copied().unwrap_or(label))
                    .collect::<Vec<_>>()
                    .join(", ");
                change["reason"] = json!(format!("Требуется для {names}"));
            }
        }
        let mut seen = HashSet::new();
        self.warnings.retain(|s| seen.insert(s.clone()));
        self.optional.sort();
        self.optional.dedup();
        let mut token = String::new();
        if !self.blocked && (!self.actions.is_empty() || graphics.has_changes()) {
            token = uuid::Uuid::new_v4().simple().to_string();
            let touched = self
                .actions
                .iter()
                .filter_map(|a| {
                    let name = match a {
                        Action::Add { .. } => return None,
                        Action::Rename { from, .. } => from,
                        Action::Remove { name } => name,
                    };
                    self.original
                        .iter()
                        .find(|e| &e.file == name)
                        .map(|e| (e.file.clone(), e.sha.clone()))
                })
                .collect();
            *slot = Some(Pending {
                graphics: Box::new(graphics),
                profile: self.work.p.clone(),
                updates: self.updates.clone(),
                token: token.clone(),
                expires: Instant::now() + Duration::from_secs(900),
                _dir: self.dir,
                actions: self.actions,
                before,
                touched,
            });
        }
        Ok(
            json!({"token":token,"updates":self.updates,"changes":self.changes,"optional":self.optional,"warnings":self.warnings,"blocked":self.blocked}),
        )
    }
}

/// A graph of mandatory JARs staged for a visual pack or a datapack. Keep
/// the snapshot even if every required JAR was already present.
pub(crate) struct Required {
    before: Snapshot,
    pending: Option<Pending>,
}

impl Required {
    // A background migration is never allowed to replace, rename or enable
    // existing files, even if a future release adds new dependency edges.
    pub(super) fn add_only(self, work: &Work<'_>, verified: &Snapshot) -> Result<bool> {
        if verified != &self.before {
            return Err(scan::CHANGED.into());
        }
        if self.pending.as_ref().is_some_and(|plan| {
            !plan.actions.iter().all(|a| matches!(a, Action::Add { .. }))
                || !plan.updates.is_empty()
                || plan.graphics.has_changes()
        }) {
            return Ok(false);
        }
        self.apply(work)
    }

    pub(crate) fn apply(self, work: &Work<'_>) -> Result<bool> {
        if let Some(pending) = self.pending {
            work.apply_pending(pending)?;
            Ok(true)
        } else if scan::snapshot(&work.root)? == self.before {
            Ok(false)
        } else {
            Err(scan::CHANGED.into())
        }
    }

    pub(crate) fn undo(root: &Path) -> Result<()> {
        journal::undo(root)
    }
}

fn conflicts(left: &Version, right: &Version) -> bool {
    left.dependencies.iter().any(|d| {
        d.dependency_type == "incompatible"
            && (d.project_id.is_some() || d.version_id.is_some())
            && d.project_id.as_ref().is_none_or(|p| p == &right.project_id)
            && d.version_id.as_ref().is_none_or(|v| v == &right.id)
    })
}

impl Work<'_> {
    pub(crate) fn prepare_required(
        &self,
        roots: &std::collections::BTreeMap<String, String>,
        selected: &[Version],
    ) -> Result<(Option<Required>, Vec<crate::visual::Pick>)> {
        self.prepare_batch(roots, selected, false)
    }
    pub(super) fn prepare_batch(
        &self,
        roots: &std::collections::BTreeMap<String, String>,
        selected: &[Version],
        starter: bool,
    ) -> Result<(Option<Required>, Vec<crate::visual::Pick>)> {
        self.prepare_checked_batch(roots, selected, starter, |_| Ok(()))
    }
    pub(super) fn prepare_checked_batch(
        &self,
        roots: &std::collections::BTreeMap<String, String>,
        selected: &[Version],
        starter: bool,
        validate: impl FnOnce(&[Entry]) -> Result<()>,
    ) -> Result<(Option<Required>, Vec<crate::visual::Pick>)> {
        if self.p.loader == "vanilla" {
            return if roots.is_empty() {
                Ok((None, vec![]))
            } else {
                Err(super::VANILLA.into())
            };
        }
        if roots.is_empty()
            && !selected.iter().any(|v| {
                v.dependencies
                    .iter()
                    .any(|d| d.dependency_type == "incompatible")
            })
        {
            return Ok((None, vec![]));
        }
        super::recover(&self.root)?;
        let dir = self.root.join("mods");
        ensure_real(&dir)?;
        let mut cache = Cache::open(self.data)?;
        let (before, entries) = cache.scan(&self.root, self.p, &self.stop)?;
        let mut draft = Draft::new(self, &cache, entries);
        if starter && !before.is_empty() {
            return Err(scan::CHANGED.into());
        }
        draft.linked.extend_from_slice(selected);
        if !roots.is_empty() {
            std::fs::create_dir_all(&dir).map_err(disk)?;
            ensure_real(&dir)?;
            let api = self.api()?;
            for id in roots.keys() {
                let info = api.project(id)?;
                if info.id != *id || info.project_type != "mod" || info.client_side == "unsupported"
                {
                    return Err(format!(
                        "Обязательный проект {id} не подходит для установки на клиент Minecraft."
                    ));
                }
            }
            draft.known(&api, &mut [])?;
            let resolved = resolve::required_batch(
                &api,
                self,
                roots,
                &draft.installed(),
                &draft.after,
                selected,
            )?;
            draft.stage(&api, resolved, None, false)?;
            draft.fill(&api)?;
        }
        for (project, pin) in roots {
            if !draft.after.iter().any(|e| {
                e.enabled()
                    && e.error.is_none()
                    && e.origin.as_ref().is_some_and(|v| {
                        &v.project_id == project
                            && (pin.is_empty() || &v.id == pin)
                            && resolve::eligible(v, &self.p.version, &self.p.loader)
                    })
            }) {
                return Err(format!(
                    "Нет совместимой версии обязательного мода {project}."
                ));
            }
        }
        for e in draft.after.iter().filter(|e| e.enabled()) {
            if let Some(v) = &e.origin {
                if let Some(pack) = selected
                    .iter()
                    .find(|pack| conflicts(pack, v) || conflicts(v, pack))
                {
                    return Err(format!(
                        "«{}» и «{}» несовместимы по данным Modrinth.",
                        pack.name,
                        e.name()
                    ));
                }
            }
        }
        if starter {
            // Never let a dependency install a second renderer or a different
            // shader stack. A fork may provide compatibility aliases inside
            // its own JAR, so compare distinct project identities here.
            if draft.after.iter().any(|e| {
                e.origin.as_ref().is_none_or(|v| {
                    super::starter::is_optimizer(&v.project_id)
                        && !roots.contains_key(&v.project_id)
                })
            }) || !draft.graphics.is_empty()
            {
                return Err("Набор оптимизации требует другого рендерера.".into());
            }
        }
        validate(&draft.after)?;
        let linked_graphics = std::mem::take(&mut draft.graphics);
        let mut pending = None;
        let view = draft.finish(before.clone(), &mut pending)?;
        if view["blocked"] == true {
            return Err(view["warnings"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .collect::<Vec<_>>()
                .join(" "));
        }
        Ok((Some(Required { before, pending }), linked_graphics))
    }
}
