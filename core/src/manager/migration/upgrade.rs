//! One automatic handoff from the stable 3.x library. Only the desktop boot
//! path runs this, with the single-instance lock and before WebView/Steam.
//! The completion record lives in the staged DB, never in the 3.x source.
use super::*;

pub(super) const COMPLETE: &str = "bh4:stable3x:imported:v1";

pub(in crate::manager) fn legacy_present(data: &Path) -> bool {
    data.with_file_name("BlockHarbor").join(DB).is_file()
}

impl Manager {
    pub(in crate::manager) fn upgrade_legacy(&self, indicator: fn(bool)) -> Result<Option<String>> {
        let data = &self.data;
        if !legacy_present(data) {
            return Ok(None);
        }
        let _guard = self.migration.gate.try_write().map_err(|_| BUSY)?;
        if profiles::load_key(data, COMPLETE)?.is_some() {
            return Ok(None);
        }
        if self.progress().playing || self.progress().running || session::unfinished(data)? {
            return Ok(Some("Перенос из 3.x отложен. Закрой Minecraft и перезапусти BlockHarbor.".into()));
        }
        indicator(true);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(
            || operation::automatic(self)
        )).unwrap_or_else(|_| Err("Не удалось завершить подготовку данных.".into()));
        indicator(false);
        self.migration.bytes.store(0, Ordering::Relaxed);
        self.migration.ctl().view = State::default();
        if result.is_err() {
            // Never hand the UI a partially switched filesystem.
            journal::recover(data)?;
            if profiles::load_key(data, COMPLETE)?.is_some() {
                return Ok(None);
            }
        }
        Ok(match result {
            Ok(note) => note,
            Err(e) => Some(format!("Перенос данных 3.x отложен. {e}\nИсходные файлы сохранены. Повторим при следующем запуске.")),
        })
    }
}
