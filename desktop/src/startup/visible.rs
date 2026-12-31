//! A renderer can finish reading the library before its native window is
//! shown. Conversely, the eight-second fallback can show an empty or failed
//! page. Both events are required to confirm a trial and retire a moved EXE.
use std::sync::{Condvar, Mutex, Once};
use std::time::Duration;

pub(super) struct Visibility {
    shown: Mutex<bool>,
    wake: Condvar,
    finalized: Once,
}

impl Visibility {
    pub(super) const fn new() -> Self {
        Self {
            shown: Mutex::new(false),
            wake: Condvar::new(),
            finalized: Once::new(),
        }
    }

    // The window thread only publishes a fact. It never waits on the renderer
    // or on the updater, and no disk access occurs while holding this mutex.
    pub(super) fn shown(&self) {
        *self.shown.lock().unwrap_or_else(|e| e.into_inner()) = true;
        self.wake.notify_all();
    }

    // Called only on a blocking worker after the renderer has loaded its data.
    pub(super) fn confirm<T, E>(
        &self,
        timeout: Duration,
        acknowledge: impl FnOnce() -> Result<T, E>,
        finalize: impl FnOnce(),
    ) -> Option<Result<T, E>> {
        let shown = self.shown.lock().unwrap_or_else(|e| e.into_inner());
        let (shown, _) = self
            .wake
            .wait_timeout_while(shown, timeout, |ready| !*ready)
            .unwrap_or_else(|e| e.into_inner());
        if !*shown {
            return None;
        }
        drop(shown);
        let result = acknowledge();
        if result.is_ok() {
            self.finalized.call_once(finalize);
        }
        Some(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn invisible_window_never_confirms_or_retires() {
        let window = Visibility::new();
        let result: Option<Result<(), ()>> =
            window.confirm(Duration::ZERO, || panic!("ack"), || panic!("retire"));
        assert!(result.is_none());
    }

    #[test]
    fn fallback_or_failed_ack_preserves_previous_install_until_successful_retry() {
        let window = Visibility::new();
        window.shown();
        assert!(!window.finalized.is_completed());
        assert_eq!(
            window.confirm(Duration::ZERO, || Err::<(), _>("write"), || panic!("retire")),
            Some(Err("write"))
        );
        assert!(!window.finalized.is_completed());
        assert_eq!(
            window.confirm(Duration::ZERO, || Ok::<_, ()>(71), || {}),
            Some(Ok(71))
        );
        assert!(window.finalized.is_completed());
    }

    #[test]
    fn renderer_before_window_wakes_and_repeated_ready_finalizes_once() {
        let window = Visibility::new();
        let commits = AtomicUsize::new(0);
        std::thread::scope(|scope| {
            for _ in 0..8 {
                scope.spawn(|| {
                    let result = window.confirm(
                        Duration::from_secs(2),
                        || {
                            assert!(*window.shown.lock().unwrap());
                            Ok::<_, ()>(())
                        },
                        || {
                            commits.fetch_add(1, Ordering::SeqCst);
                        },
                    );
                    assert_eq!(result, Some(Ok(())));
                });
            }
            std::thread::sleep(Duration::from_millis(10));
            assert_eq!(commits.load(Ordering::SeqCst), 0);
            window.shown();
        });
        assert_eq!(commits.load(Ordering::SeqCst), 1);
    }
}
