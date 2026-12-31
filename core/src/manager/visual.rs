use super::{auth, profiles, Manager, Progress};
use crate::{
    visual::{Op, Work},
    Result,
};
use serde_json::Value;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

impl Manager {
    /// Catalog reads have their own cancellation flag. Mutating work reserves
    /// the same writer slot as installing Minecraft, signing in or launching.
    pub fn visual(&self, id: &str, op: Op) -> Result<Value> {
        let query = matches!(op, Op::Search { .. } | Op::Versions { .. });
        let mut job = if query {
            self.job()
        } else {
            self.writer_slot()
        };
        let inventory = matches!(op, Op::List { .. });
        let blocked = if inventory {
            job.locks_settings()
        } else {
            job.running || job.uses(id)
        };
        if !query && blocked {
            return Err("Дождись завершения операции или выйди из игры.".into());
        }
        let (p, mode) = if query || inventory {
            let (db, p) = profiles::read_record(&self.data, id)?;
            (p, auth::network_from(&db)?)
        } else {
            (profiles::get(&self.data, id)?, auth::network(&self.data)?)
        };
        let root = self.data.join("instances").join(id);
        if inventory && !job.running && !job.uses(id) {
            crate::visual::recover(&root)?;
            crate::worlds::recover_paxi(&root)?;
            crate::mods::recover(&root)?;
        }
        // Release lists belong to the current result page. Hover/focus
        // prefetch and a manual selection can overlap. A new search or a
        // writer cancels the entire previous group, not just its last row.
        let stop = if inventory {
            Arc::new(AtomicBool::new(false))
        } else {
            let mut search = self.visual_query.lock().unwrap_or_else(|e| e.into_inner());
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
            root: &root,
            p: &p,
            mode,
            stop,
            stage: &|s, d, t| {
                if query || inventory {
                    return;
                }
                let mut j = self.job();
                j.stage = s.into();
                j.done = d;
                j.total = t;
            },
        };
        if let Op::List { kind } = op {
            drop(job);
            return work.inventory(kind);
        }
        if query {
            drop(job);
            return work.browse(op);
        }
        self.stop.store(false, Ordering::Release);
        let old = job.begin_work(Progress {
            kind: "visual".into(),
            running: true,
            id: id.into(),
            stage: "Подготовка".into(),
            ..Default::default()
        });
        drop(job);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let mut pending = self
                .visual_pending
                .lock()
                .unwrap_or_else(|e| e.into_inner());
            work.execute(op, &mut pending)
        }))
        .unwrap_or_else(|_| {
            Err("Не удалось изменить файлы графики. Проверь папку сборки и доступ к диску.".into())
        });
        self.invalidate_home_files(id);
        self.finish_work(old);
        result
    }
}
