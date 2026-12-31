//! One bounded, sequential upload per local WebView. The renderer never passes
//! a path. An opaque ticket is valid only for the selected file and destination.
use super::Manager;
use crate::{disk, ensure_real, mods, packs, safe_part, visual, worlds, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    fs::File,
    io::Write,
    path::PathBuf,
    sync::Arc,
    time::{Duration, Instant},
};
const BAD: &str = "Не удалось прочитать файл. Перетащи его ещё раз.";
const MIB: u64 = 1024 * 1024;
const MAX_CHUNK: usize = 768 * 1024;
#[derive(Deserialize, Clone, Copy, PartialEq)]
#[serde(rename_all = "camelCase")]
pub enum Kind {
    Pack,
    Mod,
    Shader,
    Resource,
    Map,
    Data,
}
#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Begin {
        kind: Kind,
        name: String,
        size: u64,
        id: Option<String>,
        world: Option<String>,
    },
    Append {
        ticket: String,
        offset: u64,
        bytes: String,
    },
    Consume {
        ticket: String,
    },
    Discard {
        ticket: String,
    },
}
struct Input {
    ticket: String,
    kind: Kind,
    id: String,
    world: Option<String>,
    size: u64,
    received: u64,
    last: Instant,
    file: Option<File>,
    path: PathBuf,
    dir: Arc<tempfile::TempDir>,
}
#[derive(Default)]
pub(super) struct Inbox(Option<Input>);
impl Inbox {
    fn begin(
        &mut self,
        kind: Kind,
        name: String,
        size: u64,
        id: Option<String>,
        world: Option<String>,
    ) -> Result<Value> {
        let ext = name.rsplit_once('.').ok_or(BAD)?.1.to_ascii_lowercase();
        let allowed = match kind {
            Kind::Mod => matches!(ext.as_str(), "jar" | "zip"),
            Kind::Pack => matches!(ext.as_str(), "mrpack" | "zip"),
            _ => ext == "zip",
        };
        if !allowed
            || !safe_part(&name)
            || name.starts_with('.')
            || crate::archives::reserved(&name)
        {
            return Err("Проверь название и формат файла для выбранного раздела.".into());
        }
        let limit = match kind {
            Kind::Map | Kind::Pack => 4096,
            Kind::Mod => 512,
            _ => 1024,
        };
        if size == 0 || size > limit * MIB {
            return Err(format!("Нужен непустой файл до {limit} МиБ."));
        }
        let id = id.unwrap_or_default();
        // The picker also supports global packs, but dropping onto Datapacks
        // always names one save. Never silently widen a missing destination.
        if kind == Kind::Data && world.as_deref().is_none_or(str::is_empty) {
            return Err("Выбери мир для установки датапака.".into());
        }
        if (kind != Kind::Pack && !safe_part(&id))
            || world
                .as_ref()
                .is_some_and(|s| kind != Kind::Data || !safe_part(s))
        {
            return Err(BAD.into());
        }
        if self
            .0
            .as_ref()
            .is_some_and(|i| i.last.elapsed() < Duration::from_secs(900))
        {
            return Err("Дождись завершения импорта.".into());
        }
        let dir = Arc::new(
            tempfile::Builder::new()
                .prefix("bh-import-")
                .tempdir()
                .map_err(disk)?,
        );
        let path = dir.path().join(name);
        ensure_real(&path)?;
        let file = Some(File::create_new(&path).map_err(disk)?);
        let ticket = uuid::Uuid::new_v4().simple().to_string();
        self.0 = Some(Input {
            ticket: ticket.clone(),
            kind,
            id,
            world,
            size,
            received: 0,
            last: Instant::now(),
            file,
            path,
            dir,
        });
        Ok(json!(ticket))
    }
    fn input(&mut self, ticket: &str) -> Result<&mut Input> {
        self.0
            .as_mut()
            .filter(|i| i.ticket == ticket && i.file.is_some())
            .ok_or_else(|| BAD.into())
    }
    fn append(&mut self, ticket: &str, offset: u64, bytes: &str) -> Result<Value> {
        let input = self.input(ticket)?;
        if bytes.len() > MAX_CHUNK * 4 / 3 || bytes.is_empty() || input.received != offset {
            return Err(BAD.into());
        }
        let chunk = STANDARD.decode(bytes).map_err(|_| BAD)?;
        if chunk.len() as u64 > input.size - offset {
            return Err(BAD.into());
        }
        input
            .file
            .as_mut()
            .ok_or(BAD)?
            .write_all(&chunk)
            .map_err(disk)?;
        input.received += chunk.len() as u64;
        input.last = Instant::now();
        Ok(json!(input.received))
    }
}
impl Manager {
    pub fn file_drop(&self, op: Op) -> Result<Value> {
        let mut inbox = self.drops.lock().unwrap_or_else(|e| e.into_inner());
        let ticket = match op {
            Op::Begin {
                kind,
                name,
                size,
                id,
                world,
            } => return inbox.begin(kind, name, size, id, world),
            Op::Append {
                ticket,
                offset,
                bytes,
            } => return inbox.append(&ticket, offset, &bytes),
            Op::Discard { ticket } => {
                if inbox.0.as_ref().is_some_and(|i| i.ticket == ticket) {
                    inbox.0.take();
                }
                return Ok(Value::Null);
            }
            Op::Consume { ticket } => ticket,
        };
        let input = inbox.input(&ticket)?;
        if input.received != input.size {
            return Err(BAD.into());
        }
        let f = input.file.take().ok_or(BAD)?;
        f.sync_all().map_err(disk)?;
        drop(f);
        ensure_real(&input.path)?;
        let _lease = input.dir.clone();
        let (kind, id, world, path) = (
            input.kind,
            input.id.clone(),
            input.world.clone(),
            Some(input.path.clone()),
        );
        drop(inbox);
        match kind {
            Kind::Pack => self.packs(packs::Op::Local { path }),
            Kind::Mod => self.mods(&id, mods::Op::Local { path }),
            Kind::Map => self.worlds(&id, worlds::Op::ImportMap { path }),
            Kind::Data => self.worlds(&id, worlds::Op::Local { world, path }),
            Kind::Shader | Kind::Resource => self.visual(
                &id,
                visual::Op::Local {
                    kind: if kind == Kind::Resource {
                        visual::Kind::Resource
                    } else {
                        visual::Kind::Shader
                    },
                    path,
                },
            ),
        }
    }
}

#[cfg(test)]
mod tests;
