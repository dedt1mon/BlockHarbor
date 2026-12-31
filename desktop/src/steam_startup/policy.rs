//! One launch opportunity per launcher lifetime. The rest of the lifetime
//! is observation only, with bounded SDK probes per process/login transition.
use std::time::Duration;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) enum Stage {
    #[default]
    Initial,
    Missing,
    Starting,
    WaitingLogin,
    Ready,
    Stopped,
    Unavailable,
}

impl Stage {
    /// Only the status of the selected bridge can authorize a Steam action.
    /// A concurrent native transition may already have connected another slot.
    pub(super) fn wire(self, connected: bool) -> &'static str {
        if connected {
            return "ready";
        }
        match self {
            Self::Initial => "initial",
            Self::Missing => "missing",
            Self::Starting | Self::Ready => "starting",
            Self::WaitingLogin => "waitingLogin",
            Self::Stopped => "stopped",
            Self::Unavailable => "unavailable",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Observation {
    Unknown,
    Absent,
    Running(u32, Option<bool>),
    Ready,
}

#[derive(Debug, PartialEq, Eq)]
pub(super) enum Action {
    Launch,
    Connect,
    Wait,
}

#[derive(Default)]
pub(super) struct Monitor {
    pub(super) stage: Stage,
    pid: Option<u32>,
    signed_in: Option<bool>,
    attempts: usize,
    next: Duration,
    login_grace: Duration,
}

const BACKOFF: [u64; 8] = [1, 2, 4, 8, 15, 30, 60, 120];

impl Monitor {
    pub(super) fn interval(&self) -> Duration {
        Duration::from_secs(match self.stage {
            Stage::Starting => 1,
            Stage::Ready | Stage::WaitingLogin => 2,
            _ => 5,
        })
    }

    pub(super) fn launched(&mut self, result: Option<bool>) {
        self.stage = match result {
            None => Stage::Missing,
            Some(false) => Stage::Unavailable,
            Some(true) => Stage::Starting,
        };
    }

    /// Explicit clicks recheck files without repeating CreateProcess. A
    /// rejected installation must never turn into an offer to install Steam.
    pub(super) fn recheck_installation(&mut self, result: Result<bool, ()>) {
        self.stage = match result {
            Ok(false) => Stage::Missing,
            Ok(true) if self.stage != Stage::Unavailable => Stage::Stopped,
            _ => Stage::Unavailable,
        };
    }

    /// A deliberate action allows one more bounded series of SDK probes for
    /// an exhausted, still-running session. Polls never reset the backoff.
    pub(super) fn retry_sdk(&mut self, obs: Observation) -> bool {
        if self.stage == Stage::Unavailable && self.attempts == BACKOFF.len()
            && matches!(obs, Observation::Running(pid, hint)
                if self.pid == Some(pid) && hint != Some(false)
                    // A fresh login already rearms observe(). Let this click wait for it.
                    && (hint != Some(true) || self.signed_in == Some(true)))
        {
            self.attempts = 0;
            self.next = Duration::ZERO;
            return true;
        }
        false
    }

    pub(super) fn observe(&mut self, now: Duration, obs: Observation) -> Action {
        match obs {
            Observation::Ready => {
                self.stage = Stage::Ready;
                self.pid = None;
                self.signed_in = None;
                self.login_grace = Duration::ZERO;
            }
            Observation::Unknown => {
                // Incomplete process enumeration is never proof of absence.
                self.stage = Stage::Unavailable;
            }
            Observation::Absent => {
                // An exhausted client has actually exited. Keep a rejected
                // installation unavailable if no process was ever observed.
                if self.pid.take().is_some() && self.stage == Stage::Unavailable {
                    self.stage = Stage::Stopped;
                }
                self.signed_in = None;
                if self.stage == Stage::Initial {
                    self.stage = Stage::Starting;
                    return Action::Launch;
                }
                if !matches!(self.stage, Stage::Missing | Stage::Unavailable)
                    && (self.stage != Stage::Starting || now >= Duration::from_secs(15))
                {
                    self.stage = Stage::Stopped;
                }
            }
            Observation::Running(pid, hint) => {
                let fresh = self.pid != Some(pid);
                // Count the automatic sign-in grace from the process sighting.
                // Signature verification or a Steam update can delay that PID.
                if fresh && matches!(self.stage, Stage::Starting | Stage::Stopped | Stage::Missing) {
                    self.login_grace = now + Duration::from_secs(8);
                }
                if fresh || (hint == Some(true) && self.signed_in != Some(true)) {
                    self.attempts = 0;
                    self.next = now;
                }
                if fresh || hint.is_some() {
                    self.signed_in = hint;
                }
                self.pid = Some(pid);
                if hint == Some(false) {
                    self.stage = if now < self.login_grace {
                        Stage::Starting
                    } else {
                        Stage::WaitingLogin
                    };
                    return Action::Wait;
                }
                if self.attempts == BACKOFF.len() {
                    self.stage = Stage::Unavailable;
                    return Action::Wait;
                }
                self.stage = Stage::Starting;
                if now >= self.next {
                    self.next = now + Duration::from_secs(BACKOFF[self.attempts]);
                    self.attempts += 1;
                    return Action::Connect;
                }
            }
        }
        Action::Wait
    }
}
