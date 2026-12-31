use super::{integrity, Manager, Profile, Progress};
use crate::{
    diagnostics::{crash, history, logs, Finding, Op, Run, Scan, Severity},
    mods::{
        diagnose::{report, Report},
        Work,
    },
    profiles, NetworkMode, Result,
};
use serde_json::{json, Value};
use std::path::Path;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};

pub(super) const CHANGED: &str =
    "Состав модов изменился во время проверки. Нажми «Играть» ещё раз.";
pub(super) struct Approval {
    profile: Profile,
    fingerprint: String,
    findings: Vec<Finding>,
    token: String,
    offered: Instant,
}

fn inventory(data: &Path, p: &Profile, stop: Arc<AtomicBool>) -> Result<Report> {
    if p.loader == "vanilla" {
        return Ok(Report {
            fingerprint: String::new(),
            active: 0,
            disabled: 0,
            findings: vec![],
            ids: vec![],
        });
    }
    let root = data.join("instances").join(&p.id);
    report(&Work {
        history: Default::default(),
        data,
        root,
        p,
        mode: NetworkMode::Auto,
        stop,
        stage: &|_, _, _| {},
    })
}

// Only try to attribute a failure to a mod for an actual crash. Quitting
// normally should never trigger another scan of the mods directory.
pub(super) fn explain(
    data: &Path,
    p: Option<&Profile>,
    run: &Run,
    exit: Option<i32>,
    stop: Arc<AtomicBool>,
) -> Vec<Finding> {
    let general = crash::analyze(&run.logs, exit, &[]);
    if !general.is_empty() {
        if let Some(r) = p
            .filter(|p| p.loader != "vanilla")
            .and_then(|p| inventory(data, p, stop).ok())
            .filter(|r| !r.ids.is_empty())
        {
            return crash::analyze(&run.logs, exit, &r.ids);
        }
    }
    general
}

pub(super) fn actionable(f: &Finding) -> bool {
    matches!(f.severity, Severity::Error | Severity::Warning) || f.id == "unreadable_mods"
}
impl Manager {
    fn diagnostic_stage(&self, s: &str, d: u64, t: u64) {
        let mut job = self.job();
        job.stage = s.into();
        job.done = d;
        job.total = t;
    }
    fn check_cancelled(&self) -> Result<()> {
        if self.stop.load(Ordering::Acquire) {
            Err("Проверка отменена.".into())
        } else {
            Ok(())
        }
    }
    fn mod_report(&self, p: &Profile) -> Result<Report> {
        self.diagnostic_stage("Проверяем совместимость модов", 0, 0);
        let root = self.data.join("instances").join(&p.id);
        crate::worlds::recover_paxi(&root)?;
        crate::mods::recover(&root)?;
        let result = inventory(&self.data, p, self.stop.clone());
        self.check_cancelled()?;
        result.or_else(|reason| crate::mods::diagnose::fallback(&root, reason))
    }
    fn offer(&self, p: &Profile) -> Result<Value> {
        let mut report = self.mod_report(p)?;
        report.findings.retain(actionable);
        let token =
            (!report.findings.is_empty()).then(|| uuid::Uuid::new_v4().simple().to_string());
        let reply = json!({"findings":report.findings,"active":report.active,"disabled":report.disabled,"approval":token});
        *self
            .diagnostic_approval
            .lock()
            .unwrap_or_else(|e| e.into_inner()) = token.map(|token| Approval {
            profile: p.clone(),
            fingerprint: report.fingerprint,
            findings: report.findings,
            token,
            offered: Instant::now(),
        });
        Ok(reply)
    }
    pub(super) fn check_launch(&self, p: &Profile, token: Option<&str>) -> Result<()> {
        let offered = self
            .diagnostic_approval
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .take();
        let mut report = self.mod_report(p)?;
        report.findings.retain(actionable);
        if report.findings.is_empty()
            || offered.is_some_and(|o| {
                token == Some(o.token.as_str())
                    && o.offered.elapsed() < Duration::from_secs(300)
                    && o.profile == *p
                    && o.fingerprint == report.fingerprint
                    && o.findings == report.findings
            })
        {
            // Launch continues for the exact verified set. Keep advisory
            // evidence even if Minecraft opens without a crash. A locked
            // history store must never become a new launch veto.
            if !report.findings.is_empty() {
                let _ =
                    history::mod_conflicts(&self.data, p, &report.fingerprint, &report.findings);
            }
            self.remember_checked(p, report.fingerprint, report.findings);
            Ok(())
        } else {
            Err(CHANGED.into())
        }
    }
    fn full_scan(&self, p: &Profile) -> Result<Scan> {
        let (mut findings, active, disabled) = if profiles::check_instance(&self.data, p).is_ok() {
            let r = self.mod_report(p)?;
            (r.findings, r.active, r.disabled)
        } else {
            // The read-only health check below identifies the inaccessible folder.
            (vec![], 0, 0)
        };
        let (mut health, checked) =
            integrity::health::check(&self.data, p, &self.stop, &|s, d, t| {
                self.diagnostic_stage(s, d, t)
            })?;
        self.check_cancelled()?;
        findings.append(&mut health);
        findings.sort_by_key(|f| f.severity);
        Ok(Scan {
            findings,
            active,
            disabled,
            checked,
        })
    }
    fn analyze_latest(&self, p: &Profile) -> Result<Value> {
        let Some(run) = logs::latest(&self.data.join("instances").join(&p.id))? else {
            return Ok(Value::Null);
        };
        if let Some(old) = history::find(&self.data, p, &run.key)? {
            return Ok(json!(old));
        }
        let findings = explain(&self.data, Some(p), &run, None, self.stop.clone());
        self.check_cancelled()?;
        if findings.is_empty() {
            return Ok(Value::Null);
        }
        let event = history::from_run(p, run, None, findings);
        history::save(&self.data, p, &event)?;
        Ok(json!(event))
    }
    pub fn diagnostics(&self, id: &str, op: Op) -> Result<Value> {
        let mut job = self.writer_slot();
        let history = matches!(op, Op::History {} | Op::Clear { .. });
        if job.locks_settings() || (job.running && !history) {
            return Err("Дождись завершения операции или выйди из игры.".into());
        }
        if history {
            // Fixed keys let Clear preserve any new failure recorded later.
            let p = profiles::record(&self.data, id)?;
            drop(job);
            return if let Op::Clear { keys } = op {
                Ok(json!(history::clear(&self.data, &p, &keys)?))
            } else {
                Ok(json!(history::list(&self.data, &p)?))
            };
        }
        let p = match op {
            Op::Download {} | Op::Scan {} | Op::Export {} => profiles::record(&self.data, id)?,
            _ => profiles::get(&self.data, id)?,
        };
        self.stop.store(false, Ordering::Release);
        let old = job.begin_work(Progress {
            kind: "diagnostics".into(),
            running: true,
            id: id.into(),
            stage: "Диагностика сборки".into(),
            ..Default::default()
        });
        drop(job);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| match op {
            Op::History {} | Op::Clear { .. } => unreachable!(),
            Op::Download {} => {
                let events = history::list(&self.data, &p)?;
                if events.is_empty() {
                    return Err("Пока нет записанных ошибок.".into());
                }
                let scan = self.full_scan(&p).unwrap_or_else(|_| Scan {
                    findings: vec![],
                    active: 0,
                    disabled: 0,
                    checked: 0,
                });
                self.check_cancelled()?;
                crate::diagnostics::export::download(&self.data, &p, &scan, &events)
            }
            Op::Preflight {} => self.offer(&p),
            Op::Scan {} => Ok(json!(self.full_scan(&p)?)),
            Op::Analyze {} => self.analyze_latest(&p),
            Op::Export {} => self.export_errors(&p),
        }))
        .unwrap_or_else(|_| {
            Err("Не удалось завершить диагностику. Проверь доступ к папке сборки.".into())
        });
        self.finish_work(old);
        result
    }
    fn export_errors(&self, p: &Profile) -> Result<Value> {
        let Some(path) = crate::diagnostics::export::pick()? else {
            return Ok(Value::Null);
        };
        self.check_cancelled()?;
        let scan = self.full_scan(p)?;
        let events = history::list(&self.data, p)?;
        self.check_cancelled()?;
        crate::diagnostics::export::save(&path, &self.data, p, &scan, &events)?;
        Ok(Value::Bool(true))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    fn fixture() -> (tempfile::TempDir, Arc<Manager>, Profile) {
        let dir = tempfile::tempdir().unwrap();
        let data = dir.path().join("BlockHarbor-4");
        let m = Manager::open(data.clone()).unwrap();
        let lib = m
            .library(Some(profiles::Op::Create {
                optimize: true,
                name: "Check".into(),
                version: "1.20.1".into(),
                loader: "fabric".into(),
                loader_version: None,
            }))
            .unwrap();
        let p = lib
            .profiles
            .into_iter()
            .find(|p| p.profile.name == "Check")
            .unwrap()
            .profile;
        (dir, m, p)
    }
    #[test]
    fn preflight_consent_is_bound_to_files_profile_and_time_and_consumed() {
        let (_dir, m, p) = fixture();
        let mods = m.data.join("instances").join(&p.id).join("mods");
        fs::create_dir_all(&mods).unwrap();
        fs::write(mods.join("off.jar.disabled"), b"broken").unwrap();
        let ask = || m.diagnostics(&p.id, Op::Preflight {}).unwrap();
        assert!(ask()["approval"].is_null());
        m.check_launch(&p, None).unwrap();
        fs::write(mods.join("test.jar"), b"not a zip").unwrap();
        let scan = m.diagnostics(&p.id, Op::Scan {}).unwrap();
        assert_eq!(scan["active"], 1);
        assert_eq!(scan["disabled"], 1);
        assert_eq!(scan["findings"][0]["id"], "damaged_jar");
        let token = || ask()["approval"].as_str().unwrap().to_owned();
        assert_eq!(m.check_launch(&p, None).unwrap_err(), CHANGED);
        let grant = token();
        m.check_launch(&p, Some(&grant)).unwrap();
        assert!(m.check_launch(&p, Some(&grant)).is_err());
        let grant = token();
        let mut changed = p.clone();
        changed.version = "1.21.1".into();
        assert!(m.check_launch(&changed, Some(&grant)).is_err());
        let grant = token();
        m.diagnostic_approval
            .lock()
            .unwrap()
            .as_mut()
            .unwrap()
            .offered -= Duration::from_secs(301);
        assert!(m.check_launch(&p, Some(&grant)).is_err());
        let grant = token();
        fs::write(mods.join("test.jar"), b"changed content").unwrap();
        assert_eq!(m.check_launch(&p, Some(&grant)).unwrap_err(), CHANGED);
        assert_eq!(fs::read(mods.join("test.jar")).unwrap(), b"changed content");
        let events = history::list(&m.data, &p).unwrap();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].stage, "launch");
        assert_eq!(events[0].findings[0].id, "damaged_jar");
        assert!(events[0].exit_code.is_none());
        assert!(events[0].findings[0].files.contains(&"test.jar".into()));
        fs::write(mods.join("test.jar"), b"not a zip").unwrap();
        m.check_launch(&p, Some(&token())).unwrap();
        assert_eq!(history::list(&m.data, &p).unwrap().len(), 1);
    }
    #[test]
    fn scan_respects_active_job_and_cancel_without_losing_previous_message() {
        let (_dir, m, p) = fixture();
        m.job().playing = true;
        assert_eq!(m.diagnostics(&p.id, Op::History {}).unwrap(), json!([]));
        m.job().playing = false;
        m.job().running = true;
        assert!(m.diagnostics(&p.id, Op::Scan {}).is_err());
        m.job().running = false;
        m.job().error = Some("previous".to_string());
        m.stop.store(true, Ordering::Release);
        assert!(m.check_launch(&p, None).is_err());
        m.diagnostics(&p.id, Op::Scan {}).unwrap();
        assert!(!m.progress().running);
        assert_eq!(m.progress().error.as_deref(), Some("previous"));
    }

    #[test]
    fn clear_keeps_later_failures_and_other_profiles() {
        let (_dir, m, p) = fixture();
        history::failure(&m.data, &p, "Первый сбой", "network").unwrap();
        let first = history::list(&m.data, &p).unwrap().remove(0);
        let mut other = p.clone();
        other.id = "other".to_owned();
        history::save(&m.data, &other, &first).unwrap();
        history::failure(&m.data, &p, "Второй сбой", "memory").unwrap();
        let count = m
            .diagnostics(
                &p.id,
                Op::Clear {
                    keys: vec![first.id],
                },
            )
            .unwrap();
        assert_eq!(count, json!(1));
        assert_eq!(history::list(&m.data, &other).unwrap().len(), 1);
        assert_eq!(history::list(&m.data, &p).unwrap().len(), 1);
        assert!(history::clear(&m.data, &p, &[]).is_err());
    }
}
