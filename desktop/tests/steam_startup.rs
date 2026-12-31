// Exercise the real decision code with a virtual monotonic clock. No live
// Steam, registry mutations, timers, DLLs or user data required.
#[path = "../src/steam_startup/policy.rs"]
mod policy;
use policy::{Action::*, Monitor, Observation::*, Stage};
use std::time::Duration as D;

#[test]
fn one_silent_launch_even_during_long_update_or_failure() {
    for result in [Some(true), Some(false), None] {
        let mut m = Monitor::default();
        assert_eq!(m.observe(D::ZERO, Absent), Launch);
        m.launched(result);
        assert_eq!(m.stage, match result {
            Some(true) => Stage::Starting,
            Some(false) => Stage::Unavailable,
            None => Stage::Missing,
        });
        for i in 1..=3600 {
            assert_eq!(m.observe(D::from_secs(i), Absent), Wait);
            assert!(m.interval() >= D::from_secs(1));
        }
        // Installation or manual client start after BlockHarbor was shown.
        assert_eq!(m.observe(D::from_secs(3601), Running(92, Some(true))), Connect);
    }
}

#[test]
fn failed_snapshot_does_not_authorize_a_second_client() {
    let mut m = Monitor::default();
    assert_eq!(m.observe(D::ZERO, Unknown), Wait);
    assert_eq!(m.stage, Stage::Unavailable);
    assert_eq!(m.observe(D::from_secs(5), Absent), Wait);
    assert_eq!(m.observe(D::from_secs(10), Running(50, None)), Connect);
}

#[test]
fn active_client_connects_once_without_launching_or_stealing_focus() {
    let mut m = Monitor::default();
    assert_eq!(m.observe(D::ZERO, Running(45, Some(true))), Connect);
    for i in 0..=300 {
        assert_eq!(m.observe(D::from_secs(i), Ready), Wait);
        assert_eq!(m.stage, Stage::Ready);
    }
    assert_eq!(m.observe(D::from_secs(301), Absent), Wait);
    assert_eq!(m.stage, Stage::Stopped);
    assert_eq!(m.observe(D::from_secs(302), Absent), Wait);
    assert_eq!(m.observe(D::from_secs(303), Running(79, None)), Connect);
}

#[test]
fn delayed_login_has_no_retry_deadline_and_does_not_spawn_helpers() {
    let mut m = Monitor::default();
    for i in 0..=1800 {
        assert_eq!(m.observe(D::from_secs(i), Running(55, Some(false))), Wait);
        assert_eq!(m.stage, Stage::WaitingLogin);
    }
    assert_eq!(m.observe(D::from_secs(1801), Running(55, Some(true))), Connect);
    assert_eq!(m.observe(D::from_secs(1802), Ready), Wait);
}

#[test]
fn finite_backoff_new_process_or_login_recovers() {
    for hint in [None, Some(true)] {
        let mut m = Monitor::default();
        let times: Vec<_> = (0..=3600).filter(|i| {
            m.observe(D::from_secs(*i), Running(100, hint)) == Connect
        }).collect();
        assert_eq!(times, [0, 1, 3, 7, 15, 30, 60, 120]);
        assert_eq!(m.stage, Stage::Unavailable);
        assert_eq!(m.observe(D::from_secs(3601), Running(100, Some(false))), Wait);
        assert_eq!(m.observe(D::from_secs(3602), Running(100, Some(true))), Connect);
        assert_eq!(m.observe(D::from_secs(3602), Running(101, hint)), Connect);
    }
}

#[test]
fn probe_gaps_do_not_rearm_a_known_session() {
    let mut m = Monitor::default();
    assert_eq!(m.observe(D::ZERO, Running(800, Some(true))), Connect);
    for _ in 0..100 {
        assert_eq!(m.observe(D::ZERO, Unknown), Wait);
        assert_eq!(m.observe(D::ZERO, Running(800, None)), Wait);
        assert_eq!(m.observe(D::ZERO, Running(800, Some(true))), Wait);
    }
    assert_eq!(m.observe(D::from_secs(1), Running(800, Some(true))), Connect);
    assert_eq!(m.observe(D::from_secs(2), Ready), Wait);
    // SDK helper exited while Steam itself stayed up.
    assert_eq!(m.observe(D::from_secs(3), Running(800, Some(true))), Connect);
}

#[test]
fn status_exposes_only_the_bridge_availability_and_public_stage() {
    for (stage, label) in [
        (Stage::Initial, "initial"),
        (Stage::Missing, "missing"),
        (Stage::Starting, "starting"),
        (Stage::WaitingLogin, "waitingLogin"),
        (Stage::Ready, "starting"),
        (Stage::Stopped, "stopped"),
        (Stage::Unavailable, "unavailable"),
    ] {
        assert_eq!(stage.wire(false), label);
        assert_eq!(stage.wire(true), "ready");
    }
}

#[test]
fn explicit_recheck_distinguishes_uninstalled_stopped_and_unverifiable() {
    let mut m = Monitor::default();
    assert_eq!(m.observe(D::ZERO, Absent), Launch);
    m.launched(None);
    m.recheck_installation(Ok(false));
    assert_eq!(m.stage, Stage::Missing);
    m.recheck_installation(Ok(true));
    assert_eq!(m.stage, Stage::Stopped);
    m.recheck_installation(Err(()));
    assert_eq!(m.stage, Stage::Unavailable);
    m.recheck_installation(Ok(false));
    assert_eq!(m.stage, Stage::Missing);
    m.launched(Some(false));
    m.recheck_installation(Ok(true));
    assert_eq!(m.stage, Stage::Unavailable);
    assert!(!m.retry_sdk(Absent));
    assert_eq!(m.observe(D::from_secs(5), Absent), Wait);
    assert_eq!(m.observe(D::from_secs(6), Running(455, Some(true))), Connect);
}

#[test]
fn autologin_gets_time_to_complete_before_requesting_login() {
    let mut m = Monitor::default();
    assert_eq!(m.observe(D::ZERO, Absent), Launch);
    m.launched(Some(true));
    let client = Running(12, Some(false));
    for sec in 0..8 {
        assert_eq!(m.observe(D::from_secs(sec), client), Wait);
        assert_eq!(m.stage, Stage::Starting);
    }
    assert_eq!(m.observe(D::from_secs(8), client), Wait);
    assert_eq!(m.stage, Stage::WaitingLogin);
    assert_eq!(m.observe(D::from_secs(9), Running(12, Some(true))), Connect);
    assert_eq!(m.observe(D::from_secs(10), Ready), Wait);
    assert_eq!(m.stage, Stage::Ready);
}

#[test]
fn a_new_manual_start_is_detected_without_a_second_launch() {
    for initial in [None, Some(true)] {
        let mut m = Monitor::default();
        assert_eq!(m.observe(D::ZERO, Absent), Launch);
        m.launched(initial);
        assert_eq!(m.observe(D::from_secs(60), Absent), Wait);
        assert_eq!(m.observe(D::from_secs(61), Running(333, Some(false))), Wait);
        assert_eq!(m.stage, Stage::Starting);
        assert_eq!(m.observe(D::from_secs(62), Running(333, Some(true))), Connect);
        assert_eq!(m.observe(D::from_secs(63), Ready), Wait);
        assert_eq!(m.stage, Stage::Ready);
    }
}

#[test]
fn deliberate_retry_can_only_rearm_an_exhausted_running_session() {
    let mut m = Monitor::default();
    let client = Running(11, Some(true));
    let mut attempts = 0;
    for sec in 0..=300 {
        if m.observe(D::from_secs(sec), client) == Connect {
            attempts += 1;
        }
    }
    assert_eq!(attempts, 8);
    assert_eq!(m.stage, Stage::Unavailable);
    assert!(!m.retry_sdk(Unknown));
    assert!(!m.retry_sdk(Absent));
    assert!(!m.retry_sdk(Running(11, Some(false))));
    assert!(!m.retry_sdk(Running(99, Some(true))));
    assert!(m.retry_sdk(client));
    assert!(!m.retry_sdk(client));
    assert_eq!(m.observe(D::from_secs(301), client), Connect);
    assert!(!m.retry_sdk(client));
    for sec in 302..=3600 {
        if m.observe(D::from_secs(sec), client) == Connect {
            attempts += 1;
        }
    }
    assert_eq!(attempts, 15);
    assert_eq!(m.stage, Stage::Unavailable);
}

#[test]
fn slow_start_and_updater_restart_get_the_full_sign_in_grace() {
    let mut m = Monitor::default();
    assert_eq!(m.observe(D::ZERO, Absent), Launch);
    m.launched(Some(true));
    for sec in 1..=11 {
        assert_eq!(m.observe(D::from_secs(sec), Absent), Wait);
    }
    for sec in 12..24 {
        let pid = if sec < 16 { 81 } else { 82 };
        assert_eq!(m.observe(D::from_secs(sec), Running(pid, Some(false))), Wait);
        assert_eq!(m.stage, Stage::Starting);
    }
    assert_eq!(m.observe(D::from_secs(24), Running(82, Some(false))), Wait);
    assert_eq!(m.stage, Stage::WaitingLogin);
}

#[test]
fn closed_process_does_not_inherit_the_previous_sdk_failure() {
    let mut m = Monitor::default();
    for sec in 0..=180 {
        m.observe(D::from_secs(sec), Running(11, Some(true)));
    }
    assert_eq!(m.stage, Stage::Unavailable);
    assert_eq!(m.observe(D::from_secs(181), Absent), Wait);
    m.recheck_installation(Ok(true));
    assert_eq!(m.stage, Stage::Stopped);
}

#[test]
fn fresh_login_at_click_is_not_an_exhausted_session() {
    let mut m = Monitor::default();
    for sec in 0..=180 {
        m.observe(D::from_secs(sec), Running(11, None));
    }
    assert_eq!(m.stage, Stage::Unavailable);
    let logged_in = Running(11, Some(true));
    assert!(!m.retry_sdk(logged_in));
    assert_eq!(m.observe(D::from_secs(181), logged_in), Connect);
    assert_eq!(m.stage, Stage::Starting);
}
