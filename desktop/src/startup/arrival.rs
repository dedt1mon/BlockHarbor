//! One producer and one window. The second arrival gets both values.
//! File access, callback dispatch and window messages are always outside
//! the lock, whichever side finishes first.
use std::sync::Mutex;

pub(super) struct Arrival<T, W>(Mutex<(Option<T>, Option<W>)>);

impl<T, W> Arrival<T, W> {
    pub(super) fn new() -> Self {
        Self(Mutex::new((None, None)))
    }

    pub(super) fn prepared(&self, resource: T) -> Option<(W, T)> {
        let mut state = self.0.lock().ok()?;
        if let Some(window) = state.1.take() {
            Some((window, resource))
        } else {
            state.0 = Some(resource);
            None
        }
    }

    pub(super) fn attach(&self, window: W) -> Option<T> {
        let mut state = self.0.lock().ok()?;
        let ready = state.0.take();
        if ready.is_none() {
            state.1 = Some(window);
        }
        ready
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ready_before_or_after_window() {
        let early = Arrival::new();
        assert_eq!(early.prepared("winter"), None);
        assert_eq!(early.attach(14), Some("winter"));
        let late = Arrival::new();
        assert_eq!(late.attach(14), None);
        assert_eq!(late.prepared("summer"), Some((14, "summer")));
    }

    #[test]
    fn simultaneous_completion_has_exactly_one_publisher() {
        for i in 0..48 {
            let pair = Arrival::new();
            std::thread::scope(|scope| {
                let worker = scope.spawn(|| pair.prepared(i));
                let during_attach = pair.attach(28);
                let during_worker = worker.join().unwrap();
                assert!(matches!((during_attach, during_worker),
                    (None, Some((28, id))) | (Some(id), None) if id == i));
            });
        }
    }
}
