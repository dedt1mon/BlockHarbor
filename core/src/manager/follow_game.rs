//! The WebView never chooses a PID. Only an owned process can cause the
//! launcher to hide, and only after its game window is actually visible.
#[cfg(any(windows, test))]
use super::Progress;

/// None ends the watch. Some(false) keeps waiting or, after hiding,
/// simply keeps the launcher in the tray without another Win32 enumeration.
#[cfg(any(windows, test))]
fn sample(
    id: &str,
    job: &Progress,
    has_games: bool,
    waiting_for_window: bool,
    visible: impl FnOnce() -> bool,
) -> Option<bool> {
    if job.kind == "launch" && job.id != id && !job.uses(id) {
        return None;
    }
    if has_games {
        // A manual backup can temporarily replace the primary progress
        // record. The process registry still owns the original game(s).
        return Some(waiting_for_window && visible());
    }
    // On exit a potentially long automatic backup can still report
    // running=true. Restore the launcher so its progress is visible.
    (waiting_for_window && job.kind == "launch" && !job.finalizing && (job.running || job.playing))
        .then_some(false)
}

#[cfg(any(windows, test))]
/// A running download can replace the visible job while the game continues.
/// A backup after the final process has exited must not park the UI again.
fn tray_profile(job: &Progress) -> Option<&str> {
    job.game().map(|g| g.id.as_str()).or_else(|| {
        (job.kind == "launch" && job.running && !job.finalizing).then_some(job.id.as_str())
    })
}

// The newest watcher replaces earlier watchers, including those for other
// builds. Progress can briefly contain a finished JVM during its backup.
// Only a verified live handle should keep the launcher parked.
#[cfg(any(windows, test))]
fn remaining_game<T>(
    job: &Progress,
    watched: &str,
    mut probe: impl FnMut(&str) -> Option<T>,
) -> Option<T> {
    std::iter::once(watched)
        .chain(job.games().map(|g| g.id.as_str()).filter(|id| *id != watched))
        .find_map(&mut probe)
}

#[cfg(any(windows, test))]
impl super::Manager {
    pub fn tray_profile(&self) -> Option<String> {
        tray_profile(&self.job()).map(str::to_owned)
    }
}

#[cfg(windows)]
impl super::Manager {
    /// A pending Steam response must never block a Windows close event.
    pub fn try_close_steam(&self) -> Option<bool> {
        let mut bridge = match self.coop.try_lock() {
            Ok(bridge) => bridge,
            Err(std::sync::TryLockError::Poisoned(e)) => e.into_inner(),
            Err(std::sync::TryLockError::WouldBlock) => return None,
        };
        if bridge.in_room() {
            return Some(false);
        }
        bridge.shutdown();
        Some(true)
    }

    pub fn wait_for_steam_room(&self) -> bool {
        self.bridge().in_room()
    }

    pub fn follow_game(&self, id: &str, check_window: bool) -> Option<bool> {
        let job = self.progress();
        sample(id, &job, self.has_games_for(id), check_window, || {
            self.find_game(id, |pid, started, path| {
                crate::process::window_ready(pid, started, path).then_some(())
            })
            .is_some()
        })
    }

    /// The group can contain up to 128 slots. Waiting on one live JVM
    /// and rechecking the remainder avoids Windows' 64-handle wait limit.
    pub fn game_exit_handle(&self, id: &str) -> Option<std::os::windows::io::OwnedHandle> {
        self.find_game(id, crate::process::wait_handle)
    }

    /// Called only by the background watcher. Release the progress lock
    /// before asking Windows to check process identity and lifetime.
    pub fn remaining_game_exit_handle(
        &self,
        watched: &str,
    ) -> Option<std::os::windows::io::OwnedHandle> {
        remaining_game(&self.progress(), watched, |id| self.game_exit_handle(id))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn job(running: bool, playing: bool) -> Progress {
        Progress {
            id: "profile".into(),
            kind: "launch".into(),
            running,
            playing,
            ..Default::default()
        }
    }

    #[test]
    fn tray_tracks_launch_and_game_during_other_work_but_not_post_game_cleanup() {
        let mut active = job(true, false);
        assert_eq!(tray_profile(&active), Some("profile"));
        active = job(false, true);
        assert_eq!(tray_profile(&active), Some("profile"));
        active.begin_work(Progress {
            kind: "install".into(),
            id: "other".into(),
            running: true,
            ..Default::default()
        });
        assert_eq!(tray_profile(&active), Some("profile"));
        let mut backup = job(true, false);
        backup.finalizing = true;
        assert_eq!(tray_profile(&backup), None);
        assert_eq!(tray_profile(&job(false, false)), None);
    }

    #[test]
    fn launcher_waits_for_a_verified_game_window() {
        let start = job(true, false);
        assert_eq!(
            sample("profile", &start, false, true, || unreachable!()),
            Some(false)
        );
        let active = job(false, true);
        assert_eq!(
            sample("profile", &active, true, true, || false),
            Some(false)
        );
        assert_eq!(sample("profile", &active, true, true, || true), Some(true));
        assert_eq!(
            sample("other", &active, true, true, || unreachable!()),
            None
        );
    }

    #[test]
    fn sibling_exit_must_not_interrupt_the_visible_game_watcher() {
        let mut finishing = job(true, false);
        finishing.finalizing = true;
        let mut live = job(false, true);
        live.id = "second".into();
        finishing.session = Some(Box::new(live));
        assert_eq!(
            sample("second", &finishing, true, true, || true),
            Some(true)
        );
        assert_eq!(
            sample("second", &finishing, true, false, || unreachable!()),
            Some(false)
        );
    }

    #[test]
    fn closing_newest_build_waits_for_older_games_even_during_backup() {
        let mut newest = job(false, true);
        newest.id = "second".into();
        newest.other_games.push(job(false, true));
        let mut backup = job(true, false);
        backup.finalizing = true;
        backup.session = Some(Box::new(newest));
        let mut checked = Vec::new();
        let live = remaining_game(&backup, "second", |id| {
            checked.push(id.to_owned());
            (id == "profile").then_some(42)
        });
        assert_eq!(live, Some(42));
        assert_eq!(checked, ["second", "profile"]);
        assert_eq!(remaining_game(&backup, "second", |_| None::<u32>), None);
    }

    #[test]
    fn failed_launch_does_not_forget_previous_build_or_wait_for_backup() {
        let mut failed = job(true, false);
        failed.finalizing = true;
        assert_eq!(sample("profile", &failed, false, true, || unreachable!()), None);
        let mut older = job(false, true);
        older.id = "older".into();
        failed.session = Some(Box::new(older));
        assert_eq!(
            remaining_game(&failed, "profile", |id| (id == "older").then_some(9)),
            Some(9)
        );
        // An extra window of the same build takes priority.
        assert_eq!(
            remaining_game(&failed, "profile", |id| {
                assert_eq!(id, "profile");
                Some(11)
            }),
            Some(11)
        );
    }

    #[test]
    fn backup_and_last_game_control_restore() {
        let mut backup = job(true, false);
        backup.kind = "worlds".into();
        assert_eq!(
            sample("profile", &backup, true, false, || unreachable!()),
            Some(false)
        );
        assert_eq!(
            sample("profile", &backup, false, false, || unreachable!()),
            None
        );
        let finishing = job(true, false);
        assert_eq!(
            sample("profile", &finishing, false, false, || unreachable!()),
            None
        );
        let mut exit = job(false, false);
        for code in [0, 1, -1] {
            exit.exit_code = Some(code);
            assert_eq!(
                sample("profile", &exit, false, false, || unreachable!()),
                None
            );
        }
    }
}
