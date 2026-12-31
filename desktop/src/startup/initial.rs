//! Single-use reads for the very first render. Any write, unknown IPC,
//! expiry or worker failure falls back to the normal live read.
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc::Receiver,
        Mutex,
    },
    time::{Duration, Instant},
};

type Slot<T> = Mutex<Option<Receiver<T>>>;

pub(super) struct Initial<L, P> {
    expires: Instant,
    closed: AtomicBool,
    library: Slot<L>,
    preferences: Slot<P>,
}

impl<L, P> Initial<L, P> {
    pub(super) fn new(library: Receiver<L>, preferences: Receiver<P>) -> Self {
        Self {
            expires: Instant::now() + Duration::from_secs(2),
            closed: AtomicBool::new(false),
            library: Mutex::new(Some(library)),
            preferences: Mutex::new(Some(preferences)),
        }
    }

    pub(super) fn closed(&self) -> bool {
        self.closed.load(Ordering::Acquire)
    }

    pub(super) fn open(&self) -> bool {
        !self.closed() && Instant::now() < self.expires
    }

    pub(super) fn close(&self) {
        if !self.closed.swap(true, Ordering::AcqRel) {
            self.library
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .take();
            self.preferences
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .take();
        }
    }

    // Most starts already have both results when WebView2 asks. Never
    // wait on the async runtime or consume a still-empty receiver here.
    fn ready<T>(&self, slot: &Slot<T>) -> Option<T> {
        if !self.open() {
            return None;
        }
        let mut pending = slot.try_lock().ok()?;
        let value = pending.as_ref()?.try_recv().ok()?;
        pending.take();
        self.open().then_some(value)
    }
    pub(super) fn ready_library(&self) -> Option<L> {
        self.ready(&self.library)
    }
    pub(super) fn ready_preferences(&self) -> Option<P> {
        self.ready(&self.preferences)
    }

    // Skip a queued speculative read once the live IPC path has taken
    // responsibility for that query. No lock is held while reading SQLite.
    pub(super) fn needs_library(&self) -> bool {
        self.open() && self.library.lock().is_ok_and(|rx| rx.is_some())
    }

    pub(super) fn needs_preferences(&self) -> bool {
        self.open() && self.preferences.lock().is_ok_and(|rx| rx.is_some())
    }

    fn take<T>(&self, slot: &Slot<T>) -> Option<T> {
        // Expiration is about freshness. It must not become the latency
        // budget for an optional prefetch on an overloaded machine.
        self.wait_for(slot, Duration::from_millis(8))
    }

    fn wait_for<T>(&self, slot: &Slot<T>, budget: Duration) -> Option<T> {
        if !self.open() {
            return None;
        }
        // Never hold the lock across a wait. A write must be able to
        // invalidate the result even if the startup read is still running.
        let rx = slot.lock().ok()?.take()?;
        let value = rx
            .recv_timeout(budget.min(self.expires.saturating_duration_since(Instant::now())))
            .ok()?;
        self.open().then_some(value)
    }

    pub(super) fn library(&self) -> Option<L> {
        self.take(&self.library)
    }

    pub(super) fn preferences(&self) -> Option<P> {
        self.take(&self.preferences)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{mpsc, Arc};

    #[test]
    fn one_response_per_request_and_no_implicit_default_on_failure() {
        let (lib, l) = mpsc::channel();
        let (prefs, p) = mpsc::channel::<bool>();
        let init = Initial::new(l, p);
        drop(prefs);
        lib.send(81).unwrap();
        assert!(init.preferences().is_none());
        assert_eq!(init.library(), Some(81));
        assert_eq!(init.library(), None);
    }

    #[test]
    fn expired_and_invalidated_values_never_reappear() {
        for expired in [false, true] {
            let (lib, l) = mpsc::channel();
            let (prefs, p) = mpsc::channel();
            let mut init = Initial::new(l, p);
            prefs.send(2).unwrap();
            lib.send(8).unwrap();
            if expired {
                init.expires = Instant::now();
            } else {
                init.close();
            }
            assert_eq!(init.library(), None);
            assert_eq!(init.preferences(), None);
        }
    }

    #[test]
    fn fast_path_leaves_unfinished_reads_available_and_respects_invalidation() {
        for close in [false, true] {
            let (lib, l) = mpsc::channel();
            let (prefs, p) = mpsc::channel();
            let init = Initial::new(l, p);
            assert_eq!(init.ready_library(), None);
            assert_eq!(init.ready_preferences(), None);
            prefs.send("ru").unwrap();
            lib.send(8).unwrap();
            if close {
                init.close();
            }
            assert_eq!(init.ready_preferences(), (!close).then_some("ru"));
            assert_eq!(init.preferences(), None);
            assert_eq!(init.library(), (!close).then_some(8));
        }
    }

    #[test]
    fn concurrent_write_discards_a_read_in_progress() {
        let (lib, l) = mpsc::channel();
        let (_prefs, p) = mpsc::channel::<String>();
        let init = Arc::new(Initial::new(l, p));
        let reader = Arc::clone(&init);
        let worker =
            std::thread::spawn(move || reader.wait_for(&reader.library, Duration::from_secs(2)));
        while init.library.lock().unwrap().is_some() {
            assert!(init.open());
            std::thread::yield_now();
        }
        init.close();
        lib.send(4).unwrap();
        assert_eq!(worker.join().unwrap(), None);
    }

    #[test]
    fn stalled_optional_read_releases_only_its_own_request() {
        let (lib, l) = mpsc::channel();
        let (prefs, p) = mpsc::channel();
        let init = Initial::new(l, p);
        assert!(init.needs_library() && init.needs_preferences());
        assert_eq!(init.library(), None);
        assert!(!init.needs_library());
        assert!(lib.send(42).is_err());
        assert!(init.needs_preferences());
        prefs.send("de").unwrap();
        assert_eq!(init.ready_preferences(), Some("de"));
        assert!(!init.needs_preferences());
    }
}
