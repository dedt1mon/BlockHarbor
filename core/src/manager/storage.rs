//! Disk accounting is on demand, on a blocking worker. The WebView can request
//! a category but can never provide paths, profile ids or a deletion manifest.
mod catalog;
mod changes;
pub(super) use changes::Totals;
mod inventory;
mod runtimes;
#[cfg(test)]
mod tests;

use super::{media::purge, session, Manager};
use crate::{profiles, Result};
use serde::{Deserialize, Serialize};
use std::{
    path::Path,
    time::{Duration, Instant},
};

const BUSY: &str = "STORAGE_BUSY";
const STALE: &str = "STORAGE_STALE";
const FAILED: &str = "STORAGE_FAILED";
const LIFETIME: Duration = Duration::from_secs(300);

#[derive(Deserialize, Debug)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Stats {},
    Clean { category: Category },
    DeleteInstances { token: String, count: usize },
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum Category {
    Cache,
    Logs,
    Runtimes,
}

#[derive(Default, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Stats {
    total: u64,
    free: Option<u64>,
    capacity: Option<u64>,
    instances: u64,
    count: usize,
    deleted_count: usize,
    cache: u64,
    runtimes: Option<u64>,
    logs: u64,
    skipped: u64,
    token: String,
    locked: bool,
    removed: u64,
    removed_files: u64,
    removed_count: usize,
    removed_ids: Vec<String>,
}

pub(super) struct Preview {
    token: String,
    when: Instant,
    builds: Vec<inventory::BuildStamp>,
}

fn read_state(data: &Path) -> Result<profiles::State> {
    // Do not run profile creation or interrupted move recovery during a scan.
    let db = profiles::open(data).map_err(|_| FAILED)?;
    let tx = db.unchecked_transaction().map_err(|_| FAILED)?;
    profiles::storage_snapshot(&tx).map_err(|_| FAILED.into())
}

impl Manager {
    fn storage_locked(&self) -> bool {
        !self.can_uninstall() || session::unfinished(&self.data).unwrap_or(true)
    }

    pub fn storage(&self, op: Op) -> Result<Stats> {
        // Serialise reviews and consume them before mutation, also on failure.
        let mut review = self.storage_preview.try_lock().map_err(|_| BUSY)?;
        let previous = review.take();
        let mut report = Stats::default();
        if !matches!(op, Op::Stats {}) {
            // Share the migration/relocation barrier. No reader, download,
            // LAN session, additional game window or restored JVM may race.
            let _exclusive = self.storage_write()?;
            if self.storage_locked() {
                return Err(BUSY.into());
            }
            let state = read_state(&self.data)?;
            match op {
                Op::DeleteInstances { token, count } => {
                    let receipt = previous
                        .filter(|p| {
                            !token.is_empty()
                                && p.token == token
                                && p.when.elapsed() < LIFETIME
                                && count > 0
                                && count == p.builds.len()
                        })
                        .ok_or(STALE)?;
                    let now = inventory::builds(&self.data, &state, &mut Stats::default());
                    if now != receipt.builds || now.iter().any(|p| !p.safe) {
                        return Err(STALE.into());
                    }
                    self.erase_reviewed(now, &mut report);
                }
                Op::Clean { category } => {
                    if !matches!(category, Category::Logs) {
                        *self
                            .storage_totals
                            .lock()
                            .unwrap_or_else(|e| e.into_inner()) = Totals::default();
                    }
                    inventory::clean(&self.data, &state, category, &mut report)?;
                }
                Op::Stats {} => unreachable!(),
            }
        }
        // Never keep the write gate for the full post-cleanup disk scan.
        let _read = self.user_access().map_err(|_| BUSY)?;
        let state = read_state(&self.data)?;
        let mut totals = self
            .storage_totals
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let stamps = inventory::measure(&self.data, &state, &mut report, &mut totals)?;
        drop(totals);
        report.locked = self.storage_locked();
        if !report.locked && !stamps.is_empty() && stamps.iter().all(|p| p.safe) {
            report.token = uuid::Uuid::new_v4().simple().to_string();
            *review = Some(Preview {
                token: report.token.clone(),
                when: Instant::now(),
                builds: stamps,
            });
        }
        Ok(report)
    }

    fn erase_reviewed(&self, builds: Vec<inventory::BuildStamp>, report: &mut Stats) {
        // Keep the same recovery semantics as removing an individual build.
        // Interrupted operations remain in the trash, never replayed on boot.
        macro_rules! reset { ($($key:ident),*) => {$(
            *self.$key.lock().unwrap_or_else(|e|e.into_inner())=Default::default();
        )*}; }
        reset!(
            media_pending,
            mod_pending,
            visual_pending,
            diagnostic_approval,
            world_pending,
            pack_pending,
            home_cache,
            game_windows
        );
        for build in builds {
            let id = &build.profile.id;
            let erase = || -> Result<_> {
                if !build.deleted {
                    profiles::apply(&self.data, profiles::Op::Delete { id: id.clone() })?;
                }
                // Paths in the stamp are relative so that a move into the
                // trash can be verified without accepting new world data.
                let current =
                    inventory::stamp(&self.data, &build.profile, true, &mut Stats::default());
                if !current.safe || current.digest != build.digest {
                    return Err(STALE.into());
                }
                let (_, plan) = purge::plan(&self.data, id, false)?;
                purge::confirm(&self.data, id, &build.profile.name, false, &plan)?;
                Ok(plan)
            };
            match erase() {
                Ok(plan) => {
                    report.removed = report.removed.saturating_add(plan.bytes);
                    report.removed_files += plan.files;
                    report.removed_ids.push(id.clone());
                    report.removed_count += 1;
                }
                Err(_) => report.skipped += 1,
            }
        }
    }
}
