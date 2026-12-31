//! Cooperative cancellation for the one seasonal shortcut writer.
//! Never queue a timer ahead of an initial write or a newer request.
use std::sync::{Condvar, Mutex};
use std::time::Duration;

pub(super) struct Wake {
    changed: Condvar,
    lock: Mutex<()>,
}

impl Wake {
    pub(super) const fn new() -> Self {
        Self {
            changed: Condvar::new(),
            lock: Mutex::new(()),
        }
    }

    pub(super) fn signal(&self) {
        // Pair with wait_timeout_while so a new generation arriving between
        // reading the predicate and suspending the worker cannot be lost.
        let _guard = self.lock.lock().unwrap_or_else(|e| e.into_inner());
        self.changed.notify_one();
    }

    pub(super) fn wait(&self, pause: Duration, current: impl Fn() -> bool) -> bool {
        let guard = self.lock.lock().unwrap_or_else(|e| e.into_inner());
        let (_guard, _) = self
            .changed
            .wait_timeout_while(guard, pause, |_| current())
            .unwrap_or_else(|e| e.into_inner());
        current()
    }
}

/// Called under the writer lock. Never wait on the shell or run a job
/// while holding the lock. Each kind of work has a single latest value.
pub(super) struct Queue<J, M> {
    revealed: bool,
    running: bool,
    next: Option<J>,
    finishing: bool,
    pending: Option<M>,
    closing: Option<std::sync::mpsc::Sender<()>>,
}

pub(super) enum Step<J> {
    Publish(J),
    Maintain,
    Stop,
}

impl<J, M> Queue<J, M> {
    pub(super) const fn new() -> Self {
        Self {
            revealed: false,
            running: false,
            next: None,
            finishing: false,
            pending: None,
            closing: None,
        }
    }

    /// Before the first show the native window already has the startup
    /// icon. Hold only the identical renderer echo, not subsequent edits.
    pub(super) fn stage_initial(&mut self, job: J) -> Result<(), J> {
        if self.revealed || self.running || self.next.is_some() {
            return Err(job);
        }
        self.next = Some(job);
        Ok(())
    }

    /// Like submit, true transfers ownership of starting the writer.
    #[must_use]
    pub(super) fn reveal(&mut self) -> bool {
        self.revealed = true;
        self.next.is_some() && !std::mem::replace(&mut self.running, true)
    }

    pub(super) fn when_idle(&mut self, done: std::sync::mpsc::Sender<()>) {
        if self.running || self.finishing {
            self.closing = Some(done);
        } else {
            let _ = done.send(());
        }
    }

    /// True means the caller acquired responsibility for starting the writer.
    #[must_use]
    pub(super) fn submit(&mut self, job: J) -> bool {
        self.next = Some(job);
        !std::mem::replace(&mut self.running, true)
    }

    /// Keep processing clicks before handing off to lower-priority work.
    /// Release the writer slot *before* touching a potentially locked ICO.
    pub(super) fn step(&mut self) -> Step<J> {
        if let Some(job) = self.next.take() {
            return Step::Publish(job);
        }
        self.running = false;
        if self.finishing {
            Step::Stop
        } else {
            self.finishing = true;
            Step::Maintain
        }
    }

    pub(super) fn deferred(&mut self, work: M) {
        self.pending = Some(work);
    }

    pub(super) fn take_deferred(&mut self) -> Option<M> {
        if let Some(task) = self.pending.take() {
            return Some(task);
        }
        self.finishing = false;
        if !self.running {
            if let Some(done) = self.closing.take() {
                let _ = done.send(());
            }
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::mpsc::channel;

    #[test]
    fn startup_echo_runs_once_even_if_reveal_and_publication_trade_places() {
        let mut queue = Queue::<_, ()>::new();
        queue.stage_initial("winter").unwrap();
        assert!(queue.reveal());
        assert!(!queue.reveal());
        assert!(matches!(queue.step(), Step::Publish("winter")));
        assert!(matches!(queue.step(), Step::Maintain));
        assert_eq!(queue.take_deferred(), None);
        let mut queue = Queue::<_, ()>::new();
        assert!(!queue.reveal());
        let job = queue.stage_initial("summer").unwrap_err();
        assert!(queue.submit(job));
        assert!(matches!(queue.step(), Step::Publish("summer")));
    }

    #[test]
    fn edit_before_reveal_supersedes_staged_work_and_close_still_drains() {
        let mut queue = Queue::<_, ()>::new();
        queue.stage_initial("winter").unwrap();
        assert!(queue.submit("spring"));
        assert!(!queue.reveal());
        let (tx, rx) = channel();
        queue.when_idle(tx);
        assert!(rx.try_recv().is_err());
        assert!(matches!(queue.step(), Step::Publish("spring")));
        assert!(matches!(queue.step(), Step::Maintain));
        assert_eq!(queue.take_deferred(), None);
        rx.try_recv().unwrap();
    }

    #[test]
    fn slow_legacy_icon_does_not_hold_the_desktop_or_lose_the_final_auto_choice() {
        let mut queue = Queue::new();
        assert!(queue.submit("winter"));
        assert!(matches!(queue.step(), Step::Publish("winter")));
        queue.deferred("winter");
        assert!(matches!(queue.step(), Step::Maintain));
        assert_eq!(queue.take_deferred(), Some("winter"));
        // The original maintenance worker still owns the old shared icon.
        assert!(queue.submit("spring"));
        assert!(matches!(queue.step(), Step::Publish("spring")));
        queue.deferred("spring");
        assert!(matches!(queue.step(), Step::Stop));
        assert!(queue.submit("summer"));
        for _ in 0..100 {
            for choice in ["autumn", "winter", "spring", "summer", "auto"] {
                assert!(!queue.submit(choice));
            }
        }
        let (tx, rx) = channel();
        queue.when_idle(tx);
        assert!(matches!(queue.step(), Step::Publish("auto")));
        queue.deferred("auto");
        assert!(matches!(queue.step(), Step::Stop));
        assert!(rx.try_recv().is_err());
        assert_eq!(queue.take_deferred(), Some("auto"));
        assert!(rx.try_recv().is_err());
        assert_eq!(queue.take_deferred(), None);
        rx.try_recv().unwrap();
    }

    #[test]
    fn old_maintenance_exits_before_new_writer_finishes() {
        let mut queue = Queue::new();
        let (tx, rx) = channel();
        queue.when_idle(tx);
        rx.try_recv().unwrap();
        assert!(queue.submit(1));
        assert!(matches!(queue.step(), Step::Publish(1)));
        queue.deferred(1);
        assert!(matches!(queue.step(), Step::Maintain));
        assert_eq!(queue.take_deferred(), Some(1));
        assert!(queue.submit(2));
        let (tx, rx) = channel();
        queue.when_idle(tx);
        assert_eq!(queue.take_deferred(), None);
        assert!(rx.try_recv().is_err());
        assert!(matches!(queue.step(), Step::Publish(2)));
        queue.deferred(2);
        assert!(matches!(queue.step(), Step::Maintain));
        assert_eq!(queue.take_deferred(), Some(2));
        assert!(rx.try_recv().is_err());
        assert_eq!(queue.take_deferred(), None);
        rx.try_recv().unwrap();
    }

    #[test]
    fn newer_click_interrupts_retry_without_waiting_for_timeout() {
        let current = AtomicBool::new(true);
        let wake = Wake::new();
        let (start, entered) = channel();
        let (done, finished) = channel();
        std::thread::scope(|scope| {
            scope.spawn(|| {
                done.send(wake.wait(Duration::from_secs(5), || {
                    let live = current.load(Ordering::Acquire);
                    start.send(()).unwrap();
                    live
                }))
                .unwrap();
            });
            entered.recv().unwrap();
            current.store(false, Ordering::Release);
            wake.signal();
            assert!(!finished.recv_timeout(Duration::from_secs(1)).unwrap());
        });
    }

    #[test]
    fn already_replaced_work_never_waits_and_live_work_can_retry() {
        let wake = Wake::new();
        wake.signal();
        assert!(!wake.wait(Duration::from_secs(1), || false));
        assert!(wake.wait(Duration::from_millis(1), || true));
    }
}
