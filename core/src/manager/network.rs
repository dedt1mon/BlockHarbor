use super::*;

const BUSY: &str = "Дождись завершения текущей задачи или выйди из игры.";
impl Manager {
    fn idle(&self) -> Result<MutexGuard<'_, Progress>> {
        let guard = self.job();
        if guard.running || guard.playing {
            return Err(BUSY.into());
        }
        Ok(guard)
    }
    pub fn network(&self, mode: NetworkMode) -> Result<Library> {
        let guard = self.idle()?;
        if let Some(old) = self.listings.lock().map_err(|_| BUSY)?.take() {
            old.store(true, Ordering::Release)
        }
        auth::set_network(&self.data, mode)?;
        drop(guard);
        self.library(None)
    }
}
