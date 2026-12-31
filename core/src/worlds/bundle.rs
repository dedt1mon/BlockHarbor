//! Download and verify the whole graph before publishing any world file.
//! A datapack belongs to exactly one selected save. Graphics and JARs retain
//! their own profile destinations, metadata checks, and recovery journals.
use super::{datapacks, scan, PackTarget, Pending, Work, CHANGED, EXPIRED};
use crate::{disk, mods::api::Api, profiles::Profile, visual, Result};
use serde_json::Value;
use std::{
    path::{Path, PathBuf},
    sync::{atomic::AtomicBool, Arc},
};

type Snapshot = Vec<(String, String, bool)>;

fn snapshot(items: &[datapacks::Item]) -> Snapshot {
    items
        .iter()
        .map(|i| (i.file.clone(), i.sha512.clone(), i.enabled))
        .collect()
}

pub(super) struct Prepared {
    profile: Profile,
    before: Snapshot,
    linked: visual::Linked,
    extra: Vec<(PathBuf, datapacks::Plan)>,
    enable: Vec<PackTarget>,
}

impl Work<'_> {
    fn graphics(&self) -> visual::Work<'_> {
        visual::Work {
            data: self.data,
            root: self.root,
            p: self.p,
            mode: self.mode,
            stop: self.stop.clone(),
            history: self.history.clone(),
            stage: self.stage,
        }
    }

    pub(super) fn selected_pack(
        &self,
        world: String,
        path: PathBuf,
        slot: &mut Option<Pending>,
    ) -> Result<Value> {
        let plan = datapacks::preview(self, Some(&world), &path)?;
        let hash = &plan.sha512;
        let api = Api::new(self.data, self.mode, self.stop.clone())?.with_history(&self.history);
        let mut warning = false;
        let known =
            crate::mods::api::datapacks::Origins::open(self.data).and_then(|db| db.get(hash));
        let cached = api.cached_data(hash);
        let origin = if let Some((project, pin)) = known {
            match cached {
                Some(row)
                    if row.project_id == project
                        && row.id == pin
                        && !row.dependencies.iter().any(|d| {
                            matches!(d.dependency_type.as_str(), "required" | "incompatible")
                        }) =>
                {
                    None
                }
                _ => Some((project, pin)),
            }
        } else {
            (self.stage)("Проверяем зависимости выбранного датапака", 0, 0);
            match api.selected_zip(hash) {
                Ok(Some(row)) => {
                    let file = crate::mods::api::datapacks::archive(
                        &row,
                        &row.project_id,
                        &self.p.version,
                    )
                    .filter(|f| f.sha512 == *hash && f.size == plan.bytes);
                    if let Some(file) = file {
                        if row.dependencies.iter().any(|d| {
                            matches!(d.dependency_type.as_str(), "required" | "incompatible")
                        }) {
                            Some((row.project_id, row.id))
                        } else {
                            Api::new(self.data, self.mode, self.stop.clone())?
                                .remember_data(file, &row);
                            None
                        }
                    } else if row
                        .dependencies
                        .iter()
                        .any(|d| d.dependency_type == "required")
                    {
                        return Err(
                            "Для датапака нет совместимого выпуска с проверенными зависимостями."
                                .into(),
                        );
                    } else {
                        None
                    }
                }
                Ok(None) => None,
                Err(_) => {
                    self.check()?;
                    warning = true;
                    None
                }
            }
        };
        if let Some((id, pin)) = origin {
            return self.remote(world, &id, &pin, Some(path), slot);
        }
        let mut view = self.preview(path, super::Input::Datapack(Some(world)), slot)?;
        if view["sha512"] != *hash {
            *slot = None;
            return Err(CHANGED.into());
        }
        if warning {
            if let Some(notes) = view["warnings"].as_array_mut() {
                notes.push(Value::String(
                    "Не удалось проверить зависимости датапака. Файл будет установлен локально."
                        .into(),
                ))
            }
        }
        Ok(view)
    }
    pub(super) fn remote(
        &self,
        world: String,
        project: &str,
        version: &str,
        local: Option<PathBuf>,
        slot: &mut Option<Pending>,
    ) -> Result<Value> {
        scan::check_idle(&scan::world(self.root, &world)?)?;
        (self.stage)("Выбираем версию датапака", 0, 0);
        let api = Api::new(self.data, self.mode, self.stop.clone())?.with_history(&self.history);
        let rows = datapacks::list(self, Some(&world))?;
        let mut installed = vec![];
        for item in &rows {
            let (Some(id), Some(pin)) = (&item.project, &item.version) else {
                continue;
            };
            if id == project {
                return Err("Датапак уже установлен в этом мире.".into());
            }
            // R9 recorded only the project/version pair. A complete cached
            // release avoids network calls for files installed by R10.
            let origin = match api.cached_data(&item.sha512) {
                Some(v) => v,
                None => api.version(pin)?,
            };
            if origin.project_id != *id
                || origin.id != *pin
                || !origin.files.iter().any(|f| f.sha512 == item.sha512)
            {
                return Err(CHANGED.into());
            }
            installed.push(visual::Installed {
                dest: visual::Destination::Data,
                file: item.file.clone(),
                sha512: item.sha512.clone(),
                enabled: item.enabled,
                origin: Some(origin),
            });
        }
        let (linked, picks, warnings) =
            visual::Linked::for_world(&self.graphics(), &api, project, version, installed)?;
        let mut bundle = Prepared {
            profile: self.p.clone(),
            before: snapshot(&rows),
            linked,
            extra: vec![],
            enable: vec![],
        };
        let staging = tempfile::Builder::new()
            .prefix(".bh-datapack-")
            .tempdir_in(self.data)
            .map_err(disk)?;
        let mut root = None;
        let mut dependencies = vec![];
        for (i, pick) in picks.into_iter().enumerate() {
            self.check()?;
            if pick.dest != visual::Destination::Data || pick.replace.is_some() {
                return Err(format!(
                    "В мире установлена другая версия «{}». Проверь совместимость датапаков.",
                    pick.version.name
                ));
            }
            let main = pick.version.project_id == project;
            let file = &pick.file;
            if !main {
                if let Some(found) = rows.iter().find(|row| row.sha512 == file.sha512) {
                    if !found.enabled {
                        bundle.enable.push(PackTarget {
                            file: found.file.clone(),
                            sha512: found.sha512.clone(),
                        });
                    }
                    continue;
                }
            }
            let path = if let Some(source) = local.as_ref().filter(|_| main) {
                source.clone()
            } else {
                let folder = staging.path().join(i.to_string());
                std::fs::create_dir(&folder).map_err(disk)?;
                let dest = folder.join(&file.filename);
                (self.stage)(&format!("Скачиваем {}", file.filename), 0, file.size);
                api.visual_download(file, &dest)?;
                dest
            };
            if main {
                root = Some((path, pick));
            } else {
                dependencies.push((path, pick));
            }
        }
        let (path, root) = root.ok_or(CHANGED)?;
        // The primary keeps its preferred name. Use an unpublished local
        // slot until all siblings have passed validation too.
        let mut staged = None;
        let view = self.stage_pack(
            world.clone(),
            path,
            staging,
            &root.file.sha512,
            warnings,
            &mut staged,
        )?;
        let mut reserved = vec![view["file"].as_str().ok_or(CHANGED)?.to_owned()];
        for (dependency, pick) in dependencies {
            let plan = datapacks::preview_scoped(self, Some(&world), &dependency, &reserved)?;
            if plan.sha512 != pick.file.sha512 || plan.bytes != pick.file.size {
                return Err(CHANGED.into());
            }
            reserved.push(plan.file.clone());
            api.remember_data(&pick.file, &pick.version);
            bundle.extra.push((dependency, plan));
        }
        api.remember_data(&root.file, &root.version);
        staged.as_mut().ok_or(EXPIRED)?.bundle = Some(bundle);
        *slot = staged;
        Ok(view)
    }
}

impl Prepared {
    pub(super) fn commit(
        self,
        w: &Work<'_>,
        world: &str,
        source: &Path,
        primary: &datapacks::Plan,
    ) -> Result<()> {
        if !self.profile.same_target(w.p)
            || self.before != snapshot(&datapacks::list(w, Some(world))?)
        {
            return Err(CHANGED.into());
        }
        let mut names = vec![primary.file.clone()];
        for (path, plan) in &self.extra {
            if &datapacks::preview_scoped(w, Some(world), path, &names)? != plan {
                return Err(CHANGED.into());
            }
            names.push(plan.file.clone());
        }
        self.linked.commit(&w.graphics(), || {
            let mut written = vec![];
            let result = (|| {
                for (path, plan) in self
                    .extra
                    .iter()
                    .map(|(p, plan)| (p.as_path(), plan))
                    .chain(std::iter::once((source, primary)))
                {
                    datapacks::install(w, world, path, plan)?;
                    written.push(plan);
                }
                // This is the last step. Its own transaction reverses any
                // partial enablement before propagating an error.
                if !self.enable.is_empty() {
                    datapacks::edit(w, Some(world), visual::Edit::Enable, self.enable)?;
                }
                Ok(())
            })();
            if let Err(e) = result {
                // User cancellation must not cancel recovery. Re-check each
                // exact name and SHA-512 before moving only our new files.
                let recovery = Work {
                    stop: Arc::new(AtomicBool::new(false)),
                    history: w.history.clone(),
                    ..*w
                };
                let mut failed = false;
                for plan in written.into_iter().rev() {
                    failed |= datapacks::remove(&recovery, Some(world), &plan.file, &plan.sha512)
                        .is_err();
                }
                if failed {
                    return Err(format!(
                        "{e} Не все файлы удалось вернуть. Проверь папку датапаков."
                    ));
                }
                return Err(e);
            }
            Ok(())
        })
    }
}

#[test]
fn failed_primary_restores_world_after_dependency_publication() {
    use std::fs;
    use std::io::Write;
    use zip::{write::SimpleFileOptions, ZipWriter};
    super::tests::fixture(|_, w, dir| {
        let world = dir.file_name().unwrap().to_str().unwrap();
        let create = |name: &str| {
            let path = w.data.join(name);
            let mut out = ZipWriter::new(fs::File::create(&path).unwrap());
            for (file, contents) in [
                (
                    "pack.mcmeta",
                    r#"{"pack":{"description":"test","pack_format":48}}"#,
                ),
                ("data/test/functions/main.mcfunction", name),
            ] {
                out.start_file(file, SimpleFileOptions::default()).unwrap();
                out.write_all(contents.as_bytes()).unwrap();
            }
            out.finish().unwrap();
            let plan = datapacks::preview(&w, Some(world), &path).unwrap();
            (path, plan)
        };
        let prepare = || Prepared {
            profile: w.p.clone(),
            before: vec![],
            linked: visual::Linked::default(),
            extra: vec![create("base.zip")],
            enable: vec![],
        };
        let (source, plan) = create("main.zip");
        let dependency = dir.join("datapacks/base.zip");
        let staged = prepare();
        fs::write(&source, b"tampered").unwrap();
        assert!(staged.commit(&w, world, &source, &plan).is_err());
        assert!(!dependency.exists() && !plan.dest.exists());
        assert!(dir.join("level.dat").exists());
        let (source, plan) = create("main.zip");
        prepare().commit(&w, world, &source, &plan).unwrap();
        assert!(dependency.exists() && plan.dest.exists());
    });
}
