use super::*;
#[cfg(test)]
use std::fs;

impl Runtime {
    /// The running launcher might itself be a managed version. Promote once
    /// under the manager's exclusive gate, then hand off directly to the
    /// authenticated slot. Normal startup will still verify it and require
    /// the ready acknowledgement before clearing the attempt counter.
    #[cfg(any(windows, test))]
    pub(crate) fn restart_staged(&self, data: &Path, launch: impl FnOnce(&Path) -> Result<()>) -> Result<()> {
        let root = data.join("updates");
        let before = Ledger::read(&root)?;
        let version = self.online_pending(data)?.ok_or(NO_NEW)?;
        let pending = before.pending.as_ref().ok_or(NO_NEW)?;
        let target = &pending.target;
        if pending.rollback || version != target.version || !newer(&version, running_version()) {
            return Err(STALE.into());
        }
        let id = target.id.as_deref().ok_or(STATE)?;
        let dir = root.join("versions").join(id);
        package::check_slot(&dir, &version, id)?;
        if Ledger::read(&root)? != before {
            return Err(STALE.into());
        }
        let mut next = before.clone();
        next.transition(false, |slot| slot == target);
        if next.active != *target || next.attempts != 1 {
            return Err(STATE.into());
        }
        next.save(&root)?;
        if let Err(error) = launch(&dir) {
            before.save(&root)?;
            return Err(error);
        }
        Ok(())
    }

    pub(crate) fn check_idle(&mut self, data: &Path) -> Result<()> {
        if self.candidate.is_some() {
            return Ok(());
        }
        let root = data.join("updates");
        let mut state = Ledger::read(&root)?;
        if state.active.version == running_version()
            && state.automatic
            && state.pending.is_none()
            && state.attempts == 0
        {
            let before = state.clone();
            state.check_inbox(&root);
            if state != before {
                state.save(&root)?;
            }
        }
        Ok(())
    }
}

impl Ledger {
    // The portable EXE can be reinstalled without changing the displayed
    // version. A signed slot with that version may still contain older files.
    // Apply the same version boundary as staging, including on rollback.
    fn prefer_base(&mut self) {
        let stale = |s: &Slot| s.id.is_some() && !newer(&s.version, &self.base);
        if stale(&self.active) {
            self.active = Slot::base(&self.base);
            self.previous = None;
            self.attempts = 0;
            self.notice = None;
            self.pending = self
                .pending
                .take()
                .filter(|p| !p.rollback && !stale(&p.target));
        } else if self.previous.as_ref().is_some_and(stale) {
            self.previous = self.active.id.as_ref().map(|_| Slot::base(&self.base));
            if self.pending.as_ref().is_some_and(|p| p.rollback) {
                self.pending = self.previous.clone().map(|target| Pending {
                    target,
                    rollback: true,
                });
            }
        }
    }

    /// Called by the original launcher at startup or by a fully initialized
    /// process during idle handoff. A child never redirects during startup.
    fn transition(&mut self, busy: bool, valid: impl Fn(&Slot) -> bool) {
        let mut failure = None;
        let mut promoted = false;
        if !busy && self.attempts >= 2 {
            failure = Some(Notice::Recovery);
        } else if !busy {
            if let Some(pending) = self.pending.take() {
                if valid(&pending.target) {
                    self.previous = if pending.rollback {
                        None
                    } else {
                        Some(self.active.clone())
                    };
                    self.active = pending.target;
                    promoted = true;
                    self.attempts = 0;
                    self.notice = Some(if pending.rollback {
                        Notice::Reverted
                    } else {
                        Notice::Applied
                    });
                } else {
                    self.notice = Some(Notice::Invalid);
                    self.automatic = false;
                }
            } else if self.attempts == 1 {
                self.notice = Some(Notice::ReadyFailed);
            }
        } else if self.pending.is_some() {
            self.notice = Some(Notice::Deferred);
        }
        // A promoted slot has just passed the same full inventory check.
        // The child still authenticates its own files on entry.
        if failure.is_none() && !promoted && !valid(&self.active) {
            failure = Some(Notice::Invalid)
        }
        if let Some(reason) = failure {
            self.active = self
                .previous
                .take()
                .filter(|v| valid(v))
                .unwrap_or_else(|| Slot::base(&self.base));
            self.automatic = false;
            self.pending = None;
            self.notice = Some(reason);
            self.attempts = 0;
        }
        if !busy && self.active.id.is_some() {
            self.attempts += 1
        }
    }
    fn check_inbox(&mut self, root: &Path) {
        if let Err(error)=self.auto_stage(root) {
            report("error",0,0,&error);
            self.notice = Some(Notice::AutoFailed);
        }
    }
    fn auto_stage(&mut self, root: &Path) -> Result<()> {
        if let Some(path) = inbox(root, self.channel)? {
            let b = Bundle::from_inbox(&path)?;
            if self.channel != b.channel {
                return Err(BAD.into());
            }
            if newer(&b.version, &self.active.version) {
                report("install",0,0,&b.version);
                self.prepare(root, &b)?;
                self.notice = Some(Notice::Staged);
            } else {
                report("clear",0,0,"");
            }
        }
        Ok(())
    }
}
pub(crate) fn managed(root: &Path, current: &Path) -> bool {
    let versions = root.join("versions");
    current.parent().is_some_and(|p| {
        p == versions
            || p.canonicalize()
                .ok()
                .zip(versions.canonicalize().ok())
                .is_some_and(|(a, b)| a == b)
    })
}
// Do not consume a new inbox package before the UI and its observers
// exist. Activation and rollback of already staged slots still run now.
pub(crate) fn launch_target(root: &Path, current: &Path, busy: bool) -> Result<Option<PathBuf>> {
    select_impl(root,current,busy,false)
}
#[cfg(test)]
pub(crate) fn select(root: &Path, current: &Path, busy: bool) -> Result<Option<PathBuf>> {
    select_impl(root,current,busy,true)
}
fn select_impl(root: &Path, current: &Path, busy: bool, scan:bool) -> Result<Option<PathBuf>> {
    let version = running_version();
    let versions = root.join("versions");
    let mut s = Ledger::read(root)?;
    let before = s.clone();
    s.prefer_base();
    // Canonical paths also handle Windows extended-length prefixes.
    if managed(root, current) {
        let id = s.active.id.as_ref().ok_or(STATE)?;
        if s.active.version != version || current.file_name().and_then(|n| n.to_str()) != Some(id) {
            return Err(STATE.into());
        }
        package::check_slot(current, version, id)?;
        return Ok(None);
    }
    if s.base != version {
        // A newly unpacked release takes precedence over an older bootstrap.
        // Never load a package for a different root release.
        if !newer(version, &s.base) {
            return Err(STATE.into());
        }
        Ledger {
            channel: s.channel,
            automatic: s.automatic,
            ..Ledger::new(version)
        }
        .save(root)?;
        return Ok(None);
    }
    let had_pending = s.pending.is_some();
    let mut verified = None;
    let valid = |slot: &Slot| match &slot.id {
        Some(id) => package::check_slot(&versions.join(id), &slot.version, id).is_ok(),
        None => slot.version == version,
    };
    s.transition(busy, valid);
    if let Some(id) = &s.active.id {
        verified = Some(versions.join(id).join(package::EXE));
    }
    // The inbox can already contain a package before the first settings
    // change creates a journal. Leave an empty profile untouched.
    if scan && !busy && !had_pending && s.automatic && s.attempts <= 1 {
        s.check_inbox(root);
    }
    if s != before {
        s.save(root)?;
    }
    Ok(verified)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn next() -> Slot {
        Slot {
            version: "4.0.0-alpha.15".into(),
            id: Some("a".repeat(64)),
        }
    }
    fn ledger() -> Ledger {
        let mut s = Ledger::new("4.0.0-alpha.14");
        s.pending = Some(Pending {
            target: next(),
            rollback: false,
        });
        s.automatic = true;
        s
    }
    #[test]
    fn promotion_checks_once_and_each_subsequent_launch_revalidates() {
        let mut s = ledger();
        let checks = std::cell::Cell::new(0);
        let verify = |slot: &Slot| {
            assert_eq!(slot, &next());
            checks.set(checks.get() + 1);
            true
        };
        s.transition(false, verify);
        assert_eq!(checks.get(), 1);
        s.transition(true, verify);
        assert_eq!(checks.get(), 2);
    }

    #[test]
    fn stale_slot_never_overrides_a_reinstall_or_discards_a_real_update() {
        for version in ["3.1.0", "3.1.0-alpha.1", "4.0.0-alpha.19"] {
            let mut s = Ledger::new("3.1.0");
            let stale = Slot {
                id: Some("a".repeat(64)),
                version: version.into(),
            };
            let next = Slot {
                id: Some("b".repeat(64)),
                version: "3.1.1-beta.1".into(),
            };
            s.channel = Channel::Beta;
            s.automatic = true;
            s.active = stale.clone();
            s.previous = Some(Slot::base(&s.base));
            s.attempts = 2;
            s.pending = Some(Pending {
                target: next.clone(),
                rollback: false,
            });
            s.prefer_base();
            s.transition(true, |_| true);
            assert_eq!(s.active, Slot::base(&s.base));
            assert_eq!(s.attempts, 0);
            assert!(s.previous.is_none());
            assert!(s.automatic && s.channel == Channel::Beta);
            s.transition(false, |_| true);
            assert_eq!(s.active, next);
            assert_eq!(s.previous, Some(Slot::base(&s.base)));

            s.previous = Some(stale.clone());
            s.pending = Some(Pending {
                target: stale,
                rollback: true,
            });
            s.prefer_base();
            s.transition(false, |_| true);
            assert_eq!(s.active, Slot::base(&s.base));
            assert!(s.previous.is_none() && s.pending.is_none());
            assert!(matches!(s.notice, Some(Notice::Reverted)));
        }
    }

    #[test]
    fn two_attempts_without_ui_ack_restore_original_and_pause_automation() {
        let mut s = ledger();
        let base = s.active.clone();
        s.transition(false, |_| true);
        assert_eq!(s.active, next());
        assert_eq!(s.attempts, 1);
        s.transition(false, |_| true);
        assert_eq!(s.active, next());
        assert_eq!(s.attempts, 2);
        s.transition(false, |_| true);
        assert_eq!(s.active, base);
        assert!(s.previous.is_none() && !s.automatic && matches!(s.notice, Some(Notice::Recovery)));
    }
    #[test]
    fn rollback_and_busy_game_do_not_trigger_auto_reinstall() {
        let mut s = ledger();
        let base = s.active.clone();
        s.transition(true, |_| true);
        assert!(s.pending.is_some());
        assert_eq!(s.active, base);
        s.transition(false, |_| true);
        assert_eq!(s.previous, Some(base.clone()));
        s.attempts = 0;
        s.pending = Some(Pending {
            target: base.clone(),
            rollback: true,
        });
        s.automatic = false;
        s.transition(false, |_| true);
        assert_eq!(s.active, base);
        assert!(s.previous.is_none() && s.pending.is_none());
    }
    #[test]
    fn invalid_pending_and_tampered_active_never_displace_known_good_base() {
        let mut s = ledger();
        let base = s.active.clone();
        s.transition(false, |v| v.id.is_none());
        assert_eq!(s.active, base);
        assert!(!s.automatic);
        s.active = next();
        s.previous = Some(Slot {
            version: "4.0.0-alpha.14.1".into(),
            id: Some("b".repeat(64)),
        });
        s.transition(false, |v| v.id.is_none());
        assert_eq!(s.active, base);
    }
    #[test]
    fn four_clean_profile_is_independent_of_the_development_journal() {
        let temp = tempfile::tempdir().unwrap();
        let other = temp.path().join("BlockHarbor-Dev4/updates");
        let root = temp.path().join("BlockHarbor-4/updates");
        fs::create_dir_all(&other).unwrap();
        let file = other.join("state-310-v1.json");
        let previous = serde_json::to_vec(&Ledger::new("3.1.0")).unwrap();
        fs::write(&file, &previous).unwrap();
        assert!(select(&root, temp.path(), false).unwrap().is_none());
        let release = Ledger::read(&root).unwrap();
        assert_eq!(release.active, Slot::base(CURRENT));
        assert!(release.automatic && release.pending.is_none());
        assert!(!root.join("state-400-v1.json").exists());
        release.save(&root).unwrap();
        assert!(root.join("state-400-v1.json").is_file());
        assert_eq!(fs::read(file).unwrap(), previous);
    }

    #[test]
    fn boot_never_promotes_a_cross_major_slot_or_rewrites_another_major() {
        for (base, target) in [("3.1.0", "4.0.0"), ("4.0.0", "3.1.1")] {
            let temp = tempfile::tempdir().unwrap();
            let root = temp.path().join("updates");
            let mut s = Ledger::new(base);
            s.pending = Some(Pending {
                target: Slot {
                    version: target.into(),
                    id: Some("a".repeat(64)),
                },
                rollback: false,
            });
            s.save(&root).unwrap();
            assert!(Ledger::read(&root).is_err());
            s.pending = None;
            s.active = Slot {
                version: target.into(),
                id: Some("b".repeat(64)),
            };
            s.prefer_base();
            assert_eq!(s.active, Slot::base(base));
        }
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("updates");
        Ledger::new("3.1.0").save(&root).unwrap();
        assert!(select(&root, temp.path(), false).is_err());
        assert_eq!(Ledger::read(&root).unwrap().base, "3.1.0");
    }

    #[test]
    fn corrupt_state_cannot_name_an_arbitrary_program() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path();
        let mut s = ledger();
        s.pending.as_mut().unwrap().target.id = Some("../bad".into());
        s.save(path).unwrap();
        assert!(Ledger::read(path).is_err());
        fs::write(path.join("state-400-v1.json"), br#"{"schema":999}"#).unwrap();
        assert!(Ledger::read(path).is_err());
    }
}
