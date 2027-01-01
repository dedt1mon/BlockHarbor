//! Pack import and export. The frontend receives single-use preview tokens.
//! Local paths and catalog download URLs never cross the WebView boundary.
pub(crate) mod archive;
mod catalog;
pub(crate) mod download;
mod legacy;
mod mr;
pub(crate) mod native;

use crate::{disk, ensure_real, manager, profiles, NetworkMode, Result};
use archive::Archive;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};

/// Exact public filter for a disk or speculative read. Older launchers
/// omit it and still receive the unfiltered first result page.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CatalogPage {
    query: String,
    sort: String,
    category: String,
    offset: u32,
}
impl Default for CatalogPage {
    fn default() -> Self {
        Self {
            query: String::new(),
            sort: "relevance".into(),
            category: String::new(),
            offset: 0,
        }
    }
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Featured {},
    Translate { token: String, source: String, target: String },
    Shelf {
        #[serde(default)]
        retained: Vec<(String, String)>,
        kind: String,
        game: String,
        loader: String,
        #[serde(default)]
        page: CatalogPage,
    },
    Warm {
        kind: String,
        game: String,
        loader: String,
        #[serde(default)]
        page: CatalogPage,
    },
    CoverDetail {project:String,asset:String,edge:u16},
    Cover {
        project: String,
        asset: String,
    },
    Search {
        query: String,
        game: String,
        loader: String,
        sort: String,
        offset: u32,
    },
    Versions {
        project: String,
        game: String,
        loader: String,
        #[serde(default)]
        preview: bool,
    },
    Catalog {
        project: String,
        version: String,
    },
    Local {
        #[serde(skip)]
        path: Option<std::path::PathBuf>,
    },
    Import {
        token: String,
        name: String,
        optional: bool,
    },
    Discard {
        token: String,
    },
    Export {
        id: String,
        config: bool,
        #[serde(default)]
        quick: bool,
    },
}

#[derive(Clone, Debug, Default, Serialize, PartialEq, Eq)]
struct Info {
    pub name: String,
    pub version: String,
    pub loader: String,
    pub pin: Option<String>,
    pub files: usize,
    pub bytes: u64,
    pub optional: usize,
    pub warnings: Vec<String>,
}

pub(crate) struct Pending {
    token: String,
    path: PathBuf,
    sha512: String,
    expires: Instant,
    catalog: Option<(String, String)>,
}

pub(crate) struct Work<'a> {
    pub history: crate::transfer::history::History,
    pub data: &'a Path,
    pub mode: NetworkMode,
    pub stop: Arc<AtomicBool>,
    pub stage: &'a (dyn Fn(&str, u64, u64) + Sync),
}

enum Plan {
    Modrinth(mr::Plan),
    Harbor(legacy::Plan),
}

impl Plan {
    fn parse(ar: &mut Archive) -> Result<Self> {
        let contains = |s: &str| ar.entries().iter().any(|entry| entry.name == s);
        let plan = match (
            contains("modrinth.index.json"),
            contains("blockharbor.json"),
        ) {
            (true, false) => Self::Modrinth(mr::parse(ar)?),
            (false, true) => Self::Harbor(legacy::parse(ar)?),
            (true, true) => {
                return Err("В архиве два разных описания сборки. Оставь только одно.".into())
            }
            _ if contains("manifest.json") => return Err(
                "Похоже на архив CurseForge. Выбери сборку Modrinth (.mrpack) или ZIP BlockHarbor."
                    .into(),
            ),
            _ => {
                return Err("В корне архива нужен modrinth.index.json или blockharbor.json.".into())
            }
        };
        let info = plan.info();
        profiles::check_settings(&info.version, &info.loader, info.pin.as_deref())?;
        manager::known(&info.version)?;
        Ok(plan)
    }
    fn info(&self) -> &Info {
        match self {
            Self::Modrinth(p) => &p.info,
            Self::Harbor(p) => &p.info,
        }
    }
}

const EXPIRED: &str = "Предпросмотр устарел. Выбери сборку ещё раз.";
const CHANGED: &str = "Архив изменился. Открой его заново и проверь содержимое.";
const CANCELLED: &str = "Операция отменена.";

impl Work<'_> {
    fn check(&self) -> Result<()> {
        if self.stop.load(Ordering::Acquire) {
            Err(CANCELLED.into())
        } else {
            Ok(())
        }
    }

    pub(crate) fn browse(&self, op: Op) -> Result<Value> {
        match op {
            Op::Featured {} => catalog::featured(self),
            Op::Translate { token, source, target } => Ok(json!(
                crate::mods::api::descriptions::translate(self.mode, &token, &source, &target)
            )),
            Op::Shelf {
                retained,
                kind,
                game,
                loader,
                page,
            } => catalog::shelf(self, &kind, &game, &loader, &page, Some(&retained)),
            Op::Warm {
                kind,
                game,
                loader,
                page,
            } => catalog::shelf(self, &kind, &game, &loader, &page, None),
            Op::CoverDetail { project, asset,edge } => catalog::cover_detail(self, &project,&asset,edge),
            Op::Cover { project, asset } => catalog::cover(self, &project, &asset),
            Op::Search {
                query,
                game,
                loader,
                sort,
                offset,
            } => catalog::search(self, &query, &game, &loader, &sort, offset),
            Op::Versions {
                project,
                game,
                loader,
                preview,
            } => catalog::versions(self, &project, &game, &loader, preview),
            _ => Err("Неизвестный запрос каталога.".into()),
        }
    }

    fn preview(
        &self,
        path: PathBuf,
        expected: Option<&str>,
        pending: &mut Option<Pending>,
    ) -> Result<Value> {
        self.check()?;
        (self.stage)("Проверяем архив сборки", 0, 1);
        let mut archive = Archive::open_with_stop(&path, &self.stop)?;
        let sha512 = archive.digest(&self.stop)?;
        if expected.is_some_and(|hash| !hash.eq_ignore_ascii_case(&sha512)) {
            return Err(CHANGED.into());
        }
        let plan = Plan::parse(&mut archive)?;
        let format = match &plan {
            Plan::Modrinth(_) => "mrpack",
            Plan::Harbor(_) if expected.is_none() => "zip",
            Plan::Harbor(_) => return Err("В выбранной версии нет сборки Modrinth.".into()),
        };
        self.check()?;
        let info = plan.info();
        let name: String = info.name.trim().chars().take(24).collect();
        let name = profiles::title(&name).unwrap_or("Новая сборка");
        let token = uuid::Uuid::new_v4().simple().to_string();
        let mut preview = json!(info);
        preview["name"] = json!(name);
        preview["format"] = json!(format);
        // A .zip can also contain a Modrinth manifest. Only .mrpack
        // exposes a separate choice about downloading optional content.
        preview["chooseOptional"] = json!(info.optional > 0 && path.extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("mrpack")));
        preview["token"] = json!(token);
        *pending = Some(Pending {
            token,
            path,
            sha512,
            catalog: None,
            expires: Instant::now() + Duration::from_secs(900),
        });
        Ok(preview)
    }

    fn import(&self, pending: &Pending, name: &str, optional: bool) -> Result<Value> {
        let name = profiles::new_title(name)?;
        (self.stage)("Сверяем архив с предпросмотром", 0, 1);
        let mut archive = Archive::open_with_stop(&pending.path, &self.stop)?;
        if archive.digest(&self.stop)? != pending.sha512 {
            return Err(CHANGED.into());
        }
        let mut plan = Plan::parse(&mut archive)?;
        if let Plan::Modrinth(p) = &mut plan {
            p.manifest.archive_sha512.clone_from(&pending.sha512);
            p.manifest.catalog.clone_from(&pending.catalog);
        }
        let info = plan.info();
        self.check()?;
        let import = profiles::importing::Import::begin(self.data)?;
        match &plan {
            Plan::Modrinth(p) => p.install(&mut archive, self, &import.root, optional)?,
            Plan::Harbor(p) => p.install(&mut archive, self, &import.root)?,
        }
        self.check()?;
        (self.stage)("Сохраняем новую сборку", 1, 1);
        let (id, name) = import.finish(name, &info.version, &info.loader, info.pin.as_deref())?;
        Ok(json!({"id":id,"name":name}))
    }

    fn export_download(&self, profile: &profiles::Profile, dir: &Path) -> Result<Value> {
        let title = profile.name.trim_matches([' ', '.']);
        let stem = if crate::safe_part(title) && title.len() <= 240 {
            title
        } else {
            "BlockHarbor"
        };
        for i in 0..=999 {
            self.check()?;
            let name = if i == 0 {
                format!("{stem}.zip")
            } else {
                format!("{stem} ({i}).zip")
            };
            let dest = dir.join(name);
            ensure_real(&dest)?;
            if !dest.try_exists().map_err(disk)? {
                return self.export(profile, true, &dest);
            }
        }
        Err("Слишком много одноимённых архивов в папке загрузок.".into())
    }

    fn export(&self, profile: &profiles::Profile, config: bool, dest: &Path) -> Result<Value> {
        self.check()?;
        let filename = native::check_output(dest, self.data, "zip")?;
        let parent = dest.parent().ok_or("Выбери папку для сохранения архива.")?;
        let mut temp = tempfile::Builder::new()
            .prefix(".bh-export-")
            .suffix(".part")
            .tempfile_in(parent)
            .map_err(disk)?;
        let info = legacy::export(self, profile, config, temp.as_file_mut())?;
        self.check()?;
        temp.as_file().sync_all().map_err(disk)?;
        let temp = temp.into_temp_path();
        (self.stage)("Проверяем готовый ZIP", 0, 1);
        let mut archive = Archive::open_with_stop(&temp, &self.stop)?;
        let plan = Plan::parse(&mut archive)?;
        if !matches!(plan, Plan::Harbor(_))
            || plan.info().version != profile.version
            || plan.info().loader != profile.loader
            || plan.info().pin != profile.loader_version
        {
            return Err("Не удалось проверить параметры внутри ZIP. Архив не сохранён.".into());
        }
        drop(archive);
        let size = fs::metadata(&temp).map_err(disk)?.len();
        self.check()?;
        ensure_real(dest)?;
        // Never replace an unrelated file if the destination was taken while writing.
        temp.persist_noclobber(dest).map_err(|e| {
            if e.error.kind() == std::io::ErrorKind::AlreadyExists {
                "Такой файл уже существует. Выбери новое имя ZIP.".to_string()
            } else {
                disk(e.error)
            }
        })?;
        Ok(json!({"filename":filename,"files":info.files,"bytes":size,"warnings":info.warnings}))
    }

    pub(crate) fn execute(
        &self,
        op: Op,
        pending: &mut Option<Pending>,
        export: Option<&profiles::Profile>,
    ) -> Result<Value> {
        if pending
            .as_ref()
            .is_some_and(|p| p.expires <= Instant::now())
        {
            *pending = None;
        }
        match op {
            Op::Catalog { project, version } => {
                *pending = None;
                (self.stage)("Проверяем версию сборки", 0, 1);
                let crate::mods::api::ModFile {
                    url,
                    sha512: sha,
                    size,
                    filename,
                    ..
                } = catalog::file(self, &project, &version)?;
                (self.stage)("Скачиваем архив сборки", 0, 1);
                let mut http = download::Downloader::new(self.data, self.mode, self.stop.clone())?;
                if version.starts_with("BHghV") {
                    http = http.with_redirect_filter(crate::mods::api::authors::pack_redirect);
                }
                let path =
                    http.fetch_named(&[url], &sha, size, &self.history, Path::new(&filename))?;
                let preview = self.preview(path, Some(&sha), pending)?;
                if let Some(p) = pending {
                    p.catalog = Some((project, version));
                }
                Ok(preview)
            }
            Op::Local { path } => {
                *pending = None;
                let Some(path) = (match path {
                    Some(path) => Some(path),
                    None => {
                        (self.stage)("Выбери сборку в окне Windows", 0, 0);
                        native::choose(None)?
                    }
                }) else {
                    return Ok(Value::Null);
                };
                self.preview(path, None, pending)
            }
            Op::Import {
                token,
                name,
                optional,
            } => {
                let p = pending
                    .as_ref()
                    .filter(|p| p.token == token)
                    .ok_or(EXPIRED)?;
                let result = self.import(p, &name, optional)?;
                *pending = None;
                Ok(result)
            }
            Op::Discard { token } => {
                if pending.as_ref().is_some_and(|p| p.token == token) {
                    *pending = None;
                }
                Ok(Value::Null)
            }
            Op::Export { config, quick, .. } => {
                let p = export.ok_or("Выбери сборку для экспорта.")?;
                if quick {
                    return self.export_download(p, &manager::media::downloads()?);
                }
                (self.stage)("Выбери новое имя ZIP", 0, 0);
                let Some(dest) = native::choose(Some(&p.name))? else {
                    return Ok(Value::Null);
                };
                self.export(p, config, &dest)
            }
            _ => Err("Неизвестная операция со сборками.".into()),
        }
    }
}

#[cfg(test)]
mod tests;
#[cfg(test)]
mod validation_fuzz;
