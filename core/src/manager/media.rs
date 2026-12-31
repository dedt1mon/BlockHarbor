//! Scoped gallery and two-step deletion. The renderer never supplies an
//! absolute path, folder, executable or a list of profile directories.
pub(super) mod purge;
mod shots;
pub(crate) use shots::downloads;
#[cfg(test)]
mod tests;

use super::Manager;
use crate::{disk, ensure_real, linked, profiles, safe_part, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

const CHANGED: &str = "Файлы изменились. Обнови список и проверь выбор ещё раз.";
const INVALID: &str =
    "Проверь файлы. Ссылки, перенаправления и специальные файлы не поддерживаются.";
const BUSY: &str = "Сначала заверши игру и операции со сборками.";
const STALE: &str = "Подтверждение устарело. Открой список заново.";

#[derive(Deserialize)]
#[serde(
    tag = "kind",
    rename_all = "camelCase",
    rename_all_fields = "camelCase",
    deny_unknown_fields
)]
pub enum Op {
    List {
        id: String,
        slot: u8,
        removed: bool,
        page: u32,
    },
    Preview {
        id: String,
        slot: u8,
        image: Image,
        large: bool,
        #[serde(default)]
        edge: Option<u16>,
    },
    Export {
        id: String,
        slot: u8,
        image: Image,
    },
    Download {
        id: String,
        slot: u8,
        image: Image,
    },
    Folder {
        id: String,
        slot: u8,
    },
    PlanImages {
        id: String,
        slot: u8,
        action: Action,
        images: Vec<Image>,
    },
    PlanBuild {
        id: String,
        backups: bool,
    },
    Confirm {
        token: String,
        name: String,
    },
    Discard {
        token: String,
    },
}

#[derive(Deserialize, Clone, Copy)]
#[serde(rename_all = "camelCase")]
pub enum Action {
    Trash,
    Restore,
    Erase,
}

#[derive(Deserialize, serde::Serialize, Clone)]
#[serde(deny_unknown_fields)]
pub struct Image {
    name: String,
    batch: String,
    token: String,
}

enum Task {
    Images {
        id: String,
        slot: u8,
        action: Action,
        images: Vec<Image>,
    },
    Build {
        id: String,
        name: String,
        backups: bool,
        summary: purge::Summary,
    },
}
pub(super) struct Pending {
    task: Task,
    when: Instant,
    token: String,
}

fn directory(path: &Path) -> Result<bool> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_dir() && !linked(&m) => Ok(true),
        Ok(_) => Err(INVALID.into()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(disk(e)),
    }
}

fn leaf(path: &Path) -> Result<fs::Metadata> {
    ensure_real(path)?;
    let m = fs::symlink_metadata(path).map_err(disk)?;
    if linked(&m) || !m.is_file() || !profiles::one_link(path, &m) {
        return Err(INVALID.into());
    }
    Ok(m)
}

fn root(data: &Path, id: &str, slot: u8) -> Result<PathBuf> {
    let p = profiles::lookup(data, id)?;
    let dir = match slot {
        0 => data.join("instances").join(p.id),
        1..=127 => data
            .join("game-runs")
            .join(p.id)
            .join(format!("slot-{slot}")),
        _ => return Err(INVALID.into()),
    };
    if !directory(&dir)? {
        return Err("Папка дополнительного окна не найдена.".into());
    }
    let path = dir.join("screenshots");
    directory(&path)?;
    Ok(path)
}

impl Manager {
    pub fn media(&self, op: Op) -> Result<Value> {
        if let Op::Discard { token } = op {
            let mut store = self.media_pending.lock().unwrap_or_else(|e| e.into_inner());
            if store.as_ref().is_some_and(|s| s.token == token) {
                store.take();
            }
            return Ok(Value::Null);
        }
        let guard = self.job();
        // Screenshot moves verify each image. Purge only operates on
        // profiles that have already been moved out of instances.
        if guard.locks_settings() {
            return Err(BUSY.into());
        }
        let pending = |task: Task, mut details: Value| {
            let token = uuid::Uuid::new_v4().simple().to_string();
            details["token"] = json!(token);
            *self.media_pending.lock().unwrap_or_else(|e| e.into_inner()) = Some(Pending {
                task,
                when: Instant::now(),
                token,
            });
            Ok(details)
        };
        match op {
            Op::List {
                id,
                slot,
                removed,
                page,
            } => {
                let path = root(&self.data, &id, slot)?;
                drop(guard);
                shots::list(&self.data, &id, slot, &path, removed, page)
            }
            Op::Preview {
                id,
                slot,
                image,
                large,
                edge,
            } => {
                let path = root(&self.data, &id, slot)?;
                let raw = shots::read(&path, &image)?;
                drop(guard);
                shots::preview(&raw, large, edge)
            }
            Op::Export { id, slot, image } => {
                let path = root(&self.data, &id, slot)?;
                let raw = shots::read(&path, &image)?;
                drop(guard);
                shots::save(&self.data, &image.name, &raw)
            }
            Op::Download { id, slot, image } => {
                let path = root(&self.data, &id, slot)?;
                let raw = shots::read(&path, &image)?;
                drop(guard);
                shots::download_to(&self.data, &shots::downloads()?, &image.name, &raw)
            }
            Op::Folder { id, slot } => {
                let path = root(&self.data, &id, slot)?;
                if !directory(&path)? {
                    fs::create_dir(&path).map_err(disk)?;
                }
                if !directory(&path)? {
                    return Err(INVALID.into());
                }
                crate::mods::native::folder(&path)?;
                Ok(Value::Null)
            }
            Op::PlanImages {
                id,
                slot,
                action,
                images,
            } => {
                let path = root(&self.data, &id, slot)?;
                let count = images.len();
                let bytes = shots::validate(&path, &images, action)?;
                pending(
                    Task::Images {
                        id,
                        slot,
                        action,
                        images,
                    },
                    json!({"count":count,"bytes":bytes}),
                )
            }
            Op::PlanBuild { id, backups } => {
                let (p, summary) = purge::plan(&self.data, &id, backups)?;
                let details = json!({"name":p.name,"files":summary.files,"bytes":summary.bytes,"backups":summary.backups,"retry":summary.retry});
                pending(
                    Task::Build {
                        id,
                        name: p.name,
                        backups,
                        summary,
                    },
                    details,
                )
            }
            Op::Confirm { token, name } => {
                let plan = self
                    .media_pending
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .take()
                    .filter(|p| p.token == token && p.when.elapsed() < Duration::from_secs(300))
                    .ok_or(STALE)?;
                match plan.task {
                    Task::Images {
                        id,
                        slot,
                        action,
                        images,
                    } => {
                        let path = root(&self.data, &id, slot)?;
                        shots::apply(&path, &images, action)?;
                    }
                    Task::Build {
                        id,
                        name: expected,
                        backups,
                        summary,
                    } => {
                        if name != expected {
                            return Err("Название сборки не совпадает.".into());
                        }
                        purge::confirm(&self.data, &id, &name, backups, &summary)?;
                    }
                }
                Ok(Value::Bool(true))
            }
            Op::Discard { .. } => unreachable!(),
        }
    }
}
