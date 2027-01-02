use super::{auth, profiles, Manager, Progress};
use crate::{
    mods::{Op, Work},
    Result,
};
use serde_json::Value;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

#[path = "inventory_revision.rs"]
mod inventory_revision;

impl Manager {
    /// Catalog reads have their own cancellation flag. Mutating work reserves
    /// the same writer slot as installing Minecraft, signing in or launching.
    pub fn mods(&self, id: &str, op: Op) -> Result<Value> {
        // Metadata only. Like artwork reads, this must not reserve a writer
        // or disturb an unrelated search, download or pending confirmation.
        if matches!(&op, Op::InventoryRevision {}) {
            profiles::lookup(&self.data, id)?;
            return inventory_revision::read(&self.data.join("instances").join(id));
        }
        // Visible local artwork is read-only. It must not cancel catalog
        // searches, acquire the writer slot or invalidate an install plan.
        if let Op::LocalIcon { kind, file, edge, world } = &op {
            let profile = profiles::lookup(&self.data, id)?;
            let root = self.data.join("instances").join(id);
            let image = crate::mods::local_icon::read(
                &root, &profile.loader, kind, file, world.as_deref(), *edge,
            );
            return Ok(image.map_or(Value::Null, Value::String));
        }
        if let Op::Versions {
            project,
            preview: true,
        } = &op
        {
            // Catalog-only read. Compatibility still comes from the actual
            // profile, but it never needs the launch lock or network settings.
            let (_, profile) = profiles::read_record(&self.data, id)?;
            return crate::mods::api::Api::snapshot(&self.data, Arc::new(AtomicBool::new(false)))?
                .browse()
                .mod_choices(project, &profile.version, &profile.loader, true);
        }
        let query = matches!(op, Op::Search { .. } | Op::Versions { .. });
        let probing = matches!(op, Op::Updates { .. });
        let mut job = if query || probing {
            self.job()
        } else {
            self.writer_slot()
        };
        let inventory = matches!(op, Op::List { .. });
        let blocked = if inventory || probing {
            job.locks_settings()
        } else {
            job.running || job.uses(id)
        };
        if !query && blocked {
            return Err("Дождись завершения операции или выйди из игры.".into());
        }
        let (mut p, mode) = if query || inventory || probing {
            let (db, p) = profiles::read_record(&self.data, id)?;
            (p, auth::network_from(&db)?)
        } else {
            (profiles::get(&self.data, id)?, auth::network(&self.data)?)
        };
        let root = self.data.join("instances").join(id);
        if !query && !probing && !job.running && !job.uses(id) {
            crate::worlds::recover_paxi(&root)?;
            if inventory {
                crate::mods::recover(&root)?;
            }
        }
        // Search and version filters use game and loader, never the pinned
        // engine build. Avoid re-reading the install receipt on each hover.
        if !query {
            if let Some(r) =
                super::previous(&root.join("bh-install.json"), &p).filter(|r| r.complete)
            {
                p.loader_version = r.pin;
            }
        }
        // Release lists belong to the current result page. Hover/focus
        // prefetch and a manual selection can overlap. A new search or a
        // writer cancels the entire previous group, not just its last row.
        let stop = if probing {
            // The update report is independent from catalog search, downloads
            // and a pending mod plan. Only a newer scan supersedes this one.
            let stop = Arc::new(AtomicBool::new(false));
            let mut active = self.update_scan.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(old) = active.replace(stop.clone()) {
                old.store(true, Ordering::Release);
            }
            stop
        } else if inventory {
            Arc::new(AtomicBool::new(false))
        } else {
            let mut search = self.mod_query.lock().unwrap_or_else(|e| e.into_inner());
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
            root,
            p: &p,
            mode,
            stop,
            stage: &|s, d, t| {
                if query || inventory || probing {
                    return;
                }
                let mut j = self.job();
                j.stage = s.into();
                j.done = d;
                j.total = t;
            },
        };
        if let Op::Updates { beta, alpha } = op {
            drop(job);
            return work.probe_updates(beta, alpha, &self.update_scan, &self.mod_pending);
        }
        if inventory {
            drop(job);
            let result = work.inventory()?;
            if let Some(items) = result["items"].as_array() {
                self.reconcile_mod_count(id, items.len());
            }
            return Ok(result);
        }
        if query {
            drop(job);
            return work.browse(op);
        }
        self.stop.store(false, Ordering::Release);
        let old = job.begin_work(Progress {
            kind: "mods".into(),
            running: true,
            id: id.into(),
            stage: "Подготовка".into(),
            ..Default::default()
        });
        drop(job);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let mut pending = self.mod_pending.lock().unwrap_or_else(|e| e.into_inner());
            work.execute_session(op, pending.get_or_insert_with(Default::default))
        }))
        .unwrap_or_else(|_| {
            Err("Не удалось завершить операцию с модами. Проверь состав сборки.".into())
        });
        self.invalidate_home_files(id);
        self.finish_work(old);
        result
    }
}
