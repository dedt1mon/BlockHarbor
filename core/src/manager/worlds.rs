use super::{auth, profiles, Manager, Profile, Progress};
use crate::{
    worlds::{self, Op, Work},
    Result,
};
use serde_json::Value;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

impl Manager {
    /// The same gate protects handover from a running game to its exit
    /// backup. A manual copy never races the monitor's final status update.
    pub fn worlds(&self, id: &str, op: Op) -> Result<Value> {
        // A static catalogue refresh must not hold the game or the save writer lock.
        if matches!(op, Op::RefreshMaps {}) {
            let (db, _) = profiles::read_record(&self.data, id)?;
            let mode = auth::network_from(&db)?;
            drop(db);
            return worlds::refresh_maps(&self.data, mode);
        }
        // Keep API lookups out of the write gate. Changing a query invalidates
        // only the map results and thumbnails, never an approved installation.
        if matches!(
            op,
            Op::CurseAccess {}
                | Op::CurseSearch { .. }
                | Op::CurseFiles { .. }
                | Op::CurseIcon { .. }
        ) {
            let (db, p) = profiles::read_record(&self.data, id)?;
            let mode = auth::network_from(&db)?;
            drop(db);
            let page = {
                let mut token = self.map_query.lock().unwrap_or_else(|e| e.into_inner());
                if matches!(op, Op::CurseSearch { .. } | Op::CurseAccess {}) {
                    if let Some(old) = token.take() {
                        old.stop.store(true, Ordering::Release);
                    }
                }
                Arc::clone(token.get_or_insert_with(Arc::default))
            };
            return op.curse_browse(mode, page, &p.version);
        }
        // Browsing cannot hold the save gate or publish game progress. Hover
        // prefetch shares the current page group, just like the mod catalog.
        if matches!(op, Op::Search { .. } | Op::Versions { .. }) {
            let (db, p) = profiles::read_record(&self.data, id)?;
            let mode = auth::network_from(&db)?;
            drop(db);
            let stop = {
                let mut query = self.world_query.lock().unwrap_or_else(|e| e.into_inner());
                if matches!(op, Op::Search { .. }) {
                    if let Some(old) = query.take() {
                        old.store(true, Ordering::Release);
                    }
                }
                query
                    .get_or_insert_with(|| Arc::new(AtomicBool::new(false)))
                    .clone()
            };
            let api = crate::mods::api::Api::new(&self.data, mode, stop)?;
            return op.browse(api.browse(), &p.version);
        }
        if matches!(
            op,
            Op::Maps {}
                | Op::MapCatalog {}
                | Op::MapIcons { .. }
                | Op::InstalledWorlds {}
                | Op::DatapackTarget { .. }
                | Op::WorldBackups { .. }
                | Op::Datapacks { .. }
                | Op::List {}
        ) {
            // The read-only path never touches the pending plan or writer stop
            // flag. Skip journal recovery while a download owns that tree.
            let job = self.job();
            if job.locks_settings() {
                return Err("Дождись завершения операции или выйди из игры.".into());
            }
            let p = profiles::lookup(&self.data, id)?;
            let root = self.data.join("instances").join(id);
            // The shelf never touches saves. Thumbnail reads validate each
            // folder independently and must not replay journals per scroll.
            if !matches!(op, Op::MapCatalog {} | Op::MapIcons { .. } | Op::DatapackTarget { .. })
                && !job.running
                && !job.uses(id)
            {
                worlds::recover(&root)?;
                crate::mods::recover(&root)?;
            }
            drop(job);
            let work = Work {
                data: &self.data,
                root: &root,
                p: &p,
                history: self.transfers.clone(),
                mode: crate::NetworkMode::Auto,
                stop: Arc::new(AtomicBool::new(false)),
                stage: &|_, _, _| {},
            };
            return work.read_inventory(op);
        }
        if !op.read_only() {
            if let Some(old) = self
                .world_query
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .take()
            {
                old.store(true, Ordering::Release);
            }
        }
        let mut pending = self.world_pending.lock().unwrap_or_else(|e| e.into_inner());
        let mut job = self.writer_slot();
        if job.running {
            return Err("Дождись завершения операции или выйди из игры.".into());
        }
        let playing = job.uses(id);
        op.permitted(playing)?;
        let mut p = profiles::get(&self.data, id)?;
        let root = self.data.join("instances").join(id);
        if let Some(record) =
            super::previous(&root.join("bh-install.json"), &p).filter(|r| r.complete)
        {
            p.loader_version = record.pin;
        }
        let mode = auth::network(&self.data)?;
        let read = op.read_only();
        let old = job.begin_work(Progress {
            kind: "worlds".into(),
            running: true,
            id: id.into(),
            stage: "Подготовка".into(),
            ..Default::default()
        });
        self.stop.store(false, Ordering::Release);
        drop(job);
        let work = Work {
            history: self.transfers.clone(),
            data: &self.data,
            root: &root,
            p: &p,
            mode,
            stop: self.stop.clone(),
            stage: &|s, d, t| {
                if !read {
                    let mut j = self.job();
                    j.stage = s.into();
                    j.done = d;
                    j.total = t;
                }
            },
        };
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            if matches!(op, Op::Confirm { .. }) {
                self.mod_pending
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .take();
            }
            work.execute(op, &mut pending, playing)
        }))
        .unwrap_or_else(|_| {
            Err("Не удалось выполнить операцию с миром. Проверь файлы и доступ к диску.".into())
        });
        if !read {
            self.invalidate_home_files(id);
        }
        self.finish_work(old);
        result
    }

    pub(super) fn automatic(&self, p: &Profile, before: bool) -> Result<()> {
        let root = self.data.join("instances").join(&p.id);
        worlds::recover(&root)?;
        let work = Work {
            history: self.transfers.clone(),
            data: &self.data,
            root: &root,
            p,
            mode: crate::NetworkMode::Auto,
            stop: self.stop.clone(),
            stage: &|s, d, t| {
                let mut j = self.job();
                j.stage = if before {
                    format!("До запуска · {s}")
                } else {
                    format!("После выхода · {s}")
                };
                j.done = d;
                j.total = t;
            },
        };
        let result =
            std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| work.automatic(before)))
                .unwrap_or_else(|_| Err("Не удалось создать автокопию.".to_string()));
        if let Err(e) = result {
            let message = if before {
                format!("Запуск остановлен. {e} Проверь миры и свободное место. Параметры автокопий находятся в разделе «Миры».")
            } else {
                format!("Автокопирование после выхода не завершено. {e}")
            };
            work.notice(&message);
            return Err(message);
        }
        Ok(())
    }
}
