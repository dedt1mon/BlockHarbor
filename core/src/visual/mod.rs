//! Profile-scoped resource packs and shaders. Only Rust owns paths, URLs
//! and the staged contents of an installation preview.
mod inspect;
pub(crate) use inspect::resource_version;
mod journal;
mod zip_names;
pub(crate) use zip_names::ZipNames;
mod resolve;
mod scan;

use crate::{profiles::Profile, NetworkMode, Result};
use serde::{Deserialize, Serialize};
use std::path::Path;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

#[derive(Clone, Copy, PartialEq, Eq, Debug, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Kind {
    Resource,
    Shader,
}

impl Kind {
    pub(crate) fn project_type(self) -> &'static str {
        match self {
            Self::Resource => "resourcepack",
            Self::Shader => "shader",
        }
    }
    fn dir(self) -> &'static str {
        match self {
            Self::Resource => "resourcepacks",
            Self::Shader => "shaderpacks",
        }
    }
    fn key(self) -> &'static str {
        match self {
            Self::Resource => "resource",
            Self::Shader => "shader",
        }
    }
}

pub(crate) struct Work<'a> {
    pub history: crate::transfer::history::History,
    pub data: &'a Path,
    pub root: &'a Path,
    pub p: &'a Profile,
    pub mode: NetworkMode,
    pub stop: Arc<AtomicBool>,
    pub stage: &'a (dyn Fn(&str, u64, u64) + Sync),
}

impl Work<'_> {
    pub(crate) fn shader_provider(&self) -> Result<Option<String>> {
        scan::shader_mod(self)
    }

    fn check(&self) -> Result<()> {
        if self.stop.load(Ordering::Acquire) {
            Err("Операция отменена.".into())
        } else {
            Ok(())
        }
    }
}

mod origin;
mod plan;
mod staging;
#[cfg(test)]
mod tests;
pub(crate) use plan::{Linked, Pending};
pub(crate) use resolve::{Destination, Installed, Pick};
pub(crate) use staging::clean_previews;

use crate::{
    disk, ensure_real,
    mods::{
        api::{self, Api},
        native,
    },
};
use serde_json::{json, Value};

const SHADER_HINT:&str="В сборке не найден активный Iris, Oculus или OptiFine. ZIP можно установить сейчас. Для использования шейдеров потребуется совместимый мод.";

#[derive(Deserialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Edit {
    Enable,
    Disable,
    Remove,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Target {
    file: String,
    sha512: String,
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    List {
        kind: Kind,
    },
    Folder {
        kind: Kind,
    },
    Search {
        #[serde(default)]
        source: crate::mods::Source,
        kind: Kind,
        query: String,
        sort: String,
        category: String,
        offset: u32,
    },
    Versions {
        kind: Kind,
        project: String,
    },
    Plan {
        kind: Kind,
        project: String,
        #[serde(default)]
        version: String,
    },
    Local {
        #[serde(skip)]
        path: Option<std::path::PathBuf>,
        kind: Kind,
    },
    Edit {
        kind: Kind,
        mode: Edit,
        files: Vec<Target>,
    },
    Confirm {
        kind: Kind,
        token: String,
    },
    Discard {
        kind: Kind,
        token: String,
    },
    Undo {
        kind: Kind,
    },
}

pub(crate) fn recover(root: &Path) -> Result<()> {
    ensure_real(root)?;
    for kind in [Kind::Resource, Kind::Shader] {
        journal::recover(root, kind)?;
    }
    Ok(())
}

impl Work<'_> {
    fn api(&self) -> Result<Api> {
        Ok(Api::new(self.data, self.mode, self.stop.clone())?.with_history(&self.history))
    }

    pub fn browse(&self, op: Op) -> Result<Value> {
        self.check()?;
        let api = self.api()?.browse();
        let game = &self.p.version;
        match op {
            Op::Search {
                source,
                kind,
                query,
                sort,
                category,
                offset,
            } => {
                let mut result = api::authors::Query {
                    kind: kind.project_type(),
                    game,
                    loader: None,
                    source,
                    query: &query,
                    sort: &sort,
                    category: &category,
                    offset,
                }
                .run(|| api.visual_search(kind, game, &query, &sort, &category, offset))?;
                self.check()?;
                api.attach_cached_covers(&mut result);
                Ok(result)
            }
            Op::Versions { kind, project } => {
                let (rows, offline) = api.visual_versions_with_status(kind, game, &project)?;
                let versions:Vec<_>=rows.iter().filter_map(|v|{
                    let file=api::visual::archive(kind,game,&project,v)?;
                    Some(json!({"id":v.id,"name":v.name,"number":v.version_number,"kind":v.version_type,
                        "date":v.date_published,"loaders":v.loaders,"size":file.size,"sha512":file.sha512}))
                }).collect();
                Ok(json!({"versions":versions,"offline":offline}))
            }
            _ => Err("Неизвестный запрос каталога.".into()),
        }
    }

    pub(crate) fn inventory(&self, kind: Kind) -> Result<Value> {
        let (mut items, provider) = scan::inventory(self, kind)?;
        origin::read(self.data, kind, &mut items)?;
        let mut warnings = Vec::new();
        if kind == Kind::Shader && provider.is_none() {
            warnings.push(SHADER_HINT)
        }
        self.check()?;
        Ok(
            json!({"items":items,"shaderMod":provider,"warnings":warnings,"canUndo":journal::can_undo(self.root,kind)}),
        )
    }

    pub fn execute(&self, op: Op, slot: &mut Option<Pending>) -> Result<Value> {
        if slot.as_ref().is_some_and(Pending::expired) {
            *slot = None
        }
        if let Op::Discard { kind, token } = op {
            if slot.as_ref().is_some_and(|p| p.matches(self, kind, &token)) {
                *slot = None
            }
            return Ok(json!(true));
        }
        self.check()?;
        recover(self.root)?;
        crate::worlds::recover_paxi(self.root)?;
        crate::mods::recover(self.root)?;
        self.check()?;
        match op {
            Op::List { kind } => return self.inventory(kind),
            Op::Folder { kind } => {
                let path = self.root.join(kind.dir());
                ensure_real(&path)?;
                std::fs::create_dir_all(&path).map_err(disk)?;
                ensure_real(&path)?;
                if !path.is_dir() {
                    return Err("Папка пакетов недоступна.".into());
                }
                native::folder(&path)?;
            }
            Op::Plan {
                kind,
                project,
                version,
            } => {
                *slot = None;
                return plan::catalog(self, kind, &project, &version, slot);
            }
            Op::Local { kind, path } => {
                *slot = None;
                let dropped = path.is_some();
                let picker = match kind {
                    Kind::Resource => native::Picker::Resource,
                    Kind::Shader => native::Picker::Shader,
                };
                let Some(path) = (match path {
                    Some(path) => Some(path),
                    None => native::pick(picker)?,
                }) else {
                    return Ok(Value::Null);
                };
                let plan = plan::local(self, kind, &path, slot)?;
                if let Some(pending) = slot.as_mut() {
                    pending.dropped = dropped;
                }
                return Ok(plan);
            }
            Op::Edit { kind, mode, files } => {
                *slot = None;
                return plan::edit(self, kind, mode, &files, slot);
            }
            Op::Confirm { kind, token } => Pending::confirm(self, kind, slot, &token)?,
            Op::Undo { kind } => {
                *slot = None;
                (self.stage)("Возвращаем файлы", 0, 0);
                self.check()?;
                journal::undo(self.root, kind)?;
            }
            _ => return Err("Неизвестная операция с файлами графики.".into()),
        }
        Ok(json!(true))
    }
}
