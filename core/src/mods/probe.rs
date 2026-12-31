//! Check for updates without starting a writer, clearing a review or
//! interrupting the user's search. Only a completed report carries an offer.
use super::{check, updates, Cache, Session, Work, VANILLA};
use crate::{ensure_real, Result};
use serde_json::Value;
use std::sync::{atomic::AtomicBool, Arc, Mutex};

impl Work<'_> {
    pub(crate) fn probe_updates(
        &self,
        beta: bool,
        alpha: bool,
        active: &Mutex<Option<Arc<AtomicBool>>>,
        pending: &Mutex<Option<Session>>,
    ) -> Result<Value> {
        if self.p.loader == "vanilla" {
            return Err(VANILLA.into());
        }
        ensure_real(&self.root)?;
        let mut cache = Cache::open(self.data)?;
        let (snapshot, entries) = cache.scan(&self.root, self.p, &self.stop)?;
        let (offer, report) = updates::query(
            self,
            &cache,
            snapshot,
            entries,
            updates::Channel::from_flags(beta, alpha),
        )?;
        // The writer owns the staged files. Never wait on it while holding
        // the scan mutex and never replace preview, sync or progress.
        let mut owner = active.lock().unwrap_or_else(|e| e.into_inner());
        check(&self.stop)?;
        if !owner.as_ref().is_some_and(|s| Arc::ptr_eq(s, &self.stop)) {
            return Err("Список обновлений устарел.".into());
        }
        let mut session = pending
            .try_lock()
            .map_err(|_| "Дождись завершения текущей операции.")?;
        session.get_or_insert_with(Default::default).offer = offer;
        owner.take();
        Ok(report)
    }
}
