use super::{auth, profiles, Manager, Progress};
use crate::{
    packs::{Op, Work},
    Result,
};
use serde_json::Value;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

impl Manager {
    /// Catalog requests are independent reads. An import or export owns the
    /// launcher writer slot until all staging or cleanup work has finished.
    pub fn packs(&self, op: Op) -> Result<Value> {
        // Thumbnails and local shelves can arrive dozens at a time. Never
        // serialize them behind the game progress mutex or touch settings
        // for an operation which is guaranteed to remain offline.
        let local = matches!(
            op,
            Op::Featured {} | Op::Shelf { .. } | Op::Versions { preview: true, .. }
        );
        if local || matches!(op, Op::Cover { .. } | Op::CoverDetail {..} | Op::Warm { .. } | Op::Translate { .. }) {
            let mode = if local {
                crate::NetworkMode::System
            } else {
                auth::network(&self.data)?
            };
            return Work {
                history: self.transfers.clone(),
                data: &self.data,
                mode,
                stop: Arc::new(AtomicBool::new(false)),
                stage: &|_, _, _| {},
            }
            .browse(op);
        }
        let query = matches!(op, Op::Search { .. } | Op::Versions { .. });
        let mut job = if query {
            self.job()
        } else {
            self.writer_slot()
        };
        if !query && job.running {
            return Err("Дождись завершения операции или выйди из игры.".into());
        }
        // Release lists belong to the current result page. Hover/focus
        // prefetch and a manual selection can overlap. A new search or a
        // writer cancels the entire previous group, not just its last row.
        let stop = {
            let mut search = self.pack_query.lock().unwrap_or_else(|e| e.into_inner());
            if !matches!(op, Op::Versions { .. }) {
                if let Some(previous) = search.take() {
                    previous.store(true, Ordering::Release);
                }
            }
            if query {
                search
                    .get_or_insert_with(|| Arc::new(AtomicBool::new(false)))
                    .clone()
            } else {
                self.stop.clone()
            }
        };
        let work = Work {
            history: self.transfers.clone(),
            data: &self.data,
            mode: auth::network(&self.data)?,
            stop,
            stage: &|s, d, t| {
                if query {
                    return;
                }
                let mut j = self.job();
                j.stage = s.into();
                j.done = d;
                j.total = t;
            },
        };
        if query {
            drop(job);
            return work.browse(op);
        }
        let export = if let Op::Export { id, .. } = &op {
            let mut profile = profiles::get(&self.data, id)?;
            let root = self.data.join("instances").join(id);
            if !job.uses(id) {
                crate::visual::recover(&root)?;
                crate::worlds::recover_paxi(&root)?;
                crate::mods::recover(&root)?;
            }
            if let Some(r) =
                super::previous(&root.join("bh-install.json"), &profile).filter(|r| r.complete)
            {
                profile.loader_version = r.pin;
            }
            Some(profile)
        } else {
            None
        };
        self.stop.store(false, Ordering::Release);
        let old = job.begin_work(Progress {
            kind: "packs".into(),
            running: true,
            id: export.as_ref().map_or_else(String::new, |p| p.id.clone()),
            stage: "Подготовка".into(),
            ..Default::default()
        });
        drop(job);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let mut pending = self.pack_pending.lock().unwrap_or_else(|e| e.into_inner());
            work.execute(op, &mut pending, export.as_ref())
        }))
        .unwrap_or_else(|_| {
            Err("Не удалось обработать сборку. Проверь архив и доступ к папке.".into())
        });
        self.finish_work(old);
        result
    }
}
