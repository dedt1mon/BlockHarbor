//! Session-local file transfers. Callers pass only validated local filenames,
//! never network addresses, request headers, account names or error messages.
//! A worker owns one ticket across redirects and retries. Dropping the ticket
//! closes the row even when a request short-circuits on cancellation or I/O.
use super::safe_part;
use serde::Serialize;
use std::collections::VecDeque;
use std::path::Path;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex, MutexGuard,
};
use std::time::{SystemTime, UNIX_EPOCH};

const LIMIT: usize = 50;
#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "lowercase")]
enum State {
    Queued,
    Downloading,
    Verifying,
    Done,
    Failed,
    Cancelled,
}
impl State {
    fn active(self) -> bool {
        matches!(self, Self::Queued | Self::Downloading | Self::Verifying)
    }
}
#[derive(Clone, Serialize)]
pub(crate) struct Row {
    title: String,
    state: State,
    bytes: u64,
    total: u64,
    at: u64,
}
type Entry = Arc<Mutex<Row>>;

#[derive(Clone, Default)]
pub(crate) struct History(Arc<Mutex<VecDeque<Entry>>>);

fn lock<T>(value: &Mutex<T>) -> MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|e| e.into_inner())
}

pub(crate) struct Ticket<'a> {
    row: Option<Entry>,
    stop: &'a AtomicBool,
}
impl History {
    pub(crate) fn snapshot(&self) -> Vec<Row> {
        let mut rows: Vec<_> = lock(&self.0).iter().map(|r| lock(r).clone()).collect();
        // Preserve insertion order inside each group even within one second.
        rows.sort_by_key(|r| !r.state.active());
        rows
    }
    pub(crate) fn clear(&self) {
        lock(&self.0).retain(|r| lock(r).state.active());
    }
    pub(crate) fn begin<'a>(&self, path: &Path, total: u64, stop: &'a AtomicBool) -> Ticket<'a> {
        let mut ticket = Ticket { row: None, stop };
        // Minecraft assets are thousands of opaque hashes. Overall progress
        // still counts every object, without displacing named downloads.
        if path.starts_with("assets/objects") {
            return ticket;
        }
        let Some(name) = path
            .file_name()
            .and_then(|v| v.to_str())
            .filter(|v| safe_part(v) && !v.contains(['@', '#', '=']))
        else {
            return ticket;
        };
        let mut rows = lock(&self.0);
        if rows.len() == LIMIT {
            let Some(i) = rows.iter().rposition(|r| !lock(r).state.active()) else {
                return ticket;
            };
            rows.remove(i);
        }
        let row = Arc::new(Mutex::new(Row {
            title: name.into(),
            state: State::Queued,
            bytes: 0,
            total,
            at: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs(),
        }));
        rows.push_front(row.clone());
        ticket.row = Some(row);
        ticket
    }
}
impl Ticket<'_> {
    pub(crate) fn start(&self, offset: u64, total: u64) {
        if let Some(row) = &self.row {
            let mut r = lock(row);
            r.state = State::Downloading;
            r.bytes = offset;
            r.total = total;
        }
    }
    pub(crate) fn received(&self, count: usize) {
        if let Some(row) = &self.row {
            lock(row).bytes += count as u64;
        }
    }
    pub(crate) fn verify(&self) {
        if let Some(row) = &self.row {
            lock(row).state = State::Verifying;
        }
    }
    pub(crate) fn done(mut self) {
        if let Some(row) = self.row.take() {
            let mut r = lock(&row);
            r.state = State::Done;
            r.total = r.bytes;
        }
    }
}
impl Drop for Ticket<'_> {
    fn drop(&mut self) {
        if let Some(row) = &self.row {
            lock(row).state = if self.stop.load(Ordering::Acquire) {
                State::Cancelled
            } else {
                State::Failed
            };
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn bounded_active_first_private_and_session_local() {
        let stop = AtomicBool::new(false);
        let history = History::default();
        let other = History::default();
        let ticket = history.begin(Path::new("instance/secret/мод.jar"), 16, &stop);
        let first = json!(history.snapshot());
        assert_eq!(first[0]["state"], "queued");
        assert!(first[0]["at"].as_u64().unwrap() > 0);
        assert_eq!(first[0].as_object().unwrap().len(), 5);
        assert!(!first.to_string().contains("secret"));
        ticket.start(0, 16);
        ticket.received(3);
        for n in 0..120 {
            history
                .begin(Path::new(&format!("lib/{n}.jar")), 0, &stop)
                .done();
        }
        let view = json!(history.snapshot());
        assert_eq!(view.as_array().unwrap().len(), 50);
        assert_eq!(view[0]["title"], "мод.jar");
        assert_eq!(view[0]["bytes"], 3);
        assert_eq!(view[0]["state"], "downloading");
        assert_eq!(view[1]["title"], "119.jar");
        assert_eq!(view[49]["title"], "71.jar");
        history.clear();
        assert_eq!(history.snapshot().len(), 1);
        assert!(other.snapshot().is_empty());
        ticket.verify();
        assert_eq!(json!(history.snapshot())[0]["state"], "verifying");
        drop(ticket);
        assert_eq!(json!(history.snapshot())[0]["state"], "failed");
        history.clear();
        for input in [
            "assets/objects/ff/object",
            "https://host/foo.jar?key=private",
            "invalid#text",
            "token=invalid",
            "bidi\u{202e}.jar",
        ] {
            history.begin(Path::new(input), 7, &stop).done();
        }
        assert!(history.snapshot().is_empty());
    }
}
