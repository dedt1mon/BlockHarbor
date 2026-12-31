//! One accepted Steam invitation authorizes one attempt at the current LAN
//! world. Never derive an intent from an ordinary ready room or a redial.
use super::*;

#[derive(PartialEq, Eq, Debug)]
struct Ticket {
    token: String,
    serial: u64,
    lobby: String,
    profile: String,
    port: u16,
}

impl Ticket {
    fn from_activity(v: &Value, profile: &str) -> Option<Self> {
        if profile.is_empty() || v["host"] != false || v["phase"] != "ready" {
            return None;
        }
        Some(Self {
            token: v["token"].as_str().filter(|s| !s.is_empty())?.into(),
            serial: v["acceptedJoin"].as_u64().filter(|&n| n > 0)?,
            lobby: v["lobby"]
                .as_str()
                .filter(|s| s.parse::<u64>().is_ok_and(|id| id > 0))?
                .into(),
            profile: profile.into(),
            port: v["guestPort"]
                .as_u64()
                .and_then(|n| u16::try_from(n).ok())
                .filter(|&n| n >= 1024)?,
        })
    }
    fn current(&self, bridge: &mut Bridge) -> Result<bool> {
        bridge.bound(&self.profile)?;
        if bridge.token != self.token || bridge.host.is_some() {
            return Ok(false);
        }
        let v = bridge.send(json!({"action":"activity"}))?;
        Ok(Self::from_activity(&v, &self.profile).as_ref() == Some(self))
    }
}

#[derive(Default)]
pub(super) struct Direct {
    pending: Option<Attempt>,
}
#[derive(Debug, PartialEq)]
enum Phase {
    New,
    Launching,
    Menu(u32),
    Done,
}
struct Attempt {
    ticket: Ticket,
    phase: Phase,
    started: Instant,
    timeout: Duration,
}

impl Direct {
    pub(super) fn waiting(&self) -> bool {
        self.pending
            .as_ref()
            .is_some_and(|a| a.phase != Phase::Done)
    }
    // A ready room can be sampled thousands of times. Hold the spent
    // ticket until its owner changes, even after the game process exits.
    fn receive(&mut self, ticket: Ticket) -> Option<&mut Attempt> {
        let fresh = self
            .pending
            .as_ref()
            .is_none_or(|a| a.ticket.token != ticket.token || a.ticket.serial < ticket.serial);
        if fresh {
            self.pending = Some(Attempt {
                ticket,
                phase: Phase::New,
                started: Instant::now(),
                timeout: Duration::from_secs(45),
            });
        } else if self.pending.as_ref()?.ticket != ticket {
            return None;
        }
        self.pending.as_mut().filter(|a| a.phase != Phase::Done)
    }

    pub(super) fn drive(
        &mut self,
        m: &Arc<Manager>,
        activity: &Value,
        profile: &str,
        channel: Option<&Arc<chat::Channel>>,
        launched: &impl Fn(String),
    ) -> Result<()> {
        let Some(ticket) = Ticket::from_activity(activity, profile) else {
            return Ok(());
        };
        let Some(a) = self.receive(ticket) else {
            return Ok(());
        };
        let action = a.step(&m.job(), a.started.elapsed());
        match action {
            Step::Wait => Ok(()),
            Step::Start => {
                let _access = m.user_access()?;
                if profiles::state(&m.data)?.active != profile
                    || !a.ticket.current(&mut m.bridge_for(profile))?
                {
                    a.phase = Phase::Done;
                    return Ok(());
                }
                // Use the normal integrity, mod, player, skin and launch
                // checks. Neither pick a different build nor grant approval.
                let join = crate::manager::JoinRequest::invitation(&a.ticket.token);
                if let Err(e) = m.launch_request(profile, None, Some(join)) {
                    a.phase = Phase::Done;
                    return Err(e);
                }
                launched(profile.to_owned());
                Ok(())
            }
            Step::Menu(pid) => {
                let Some(c) = channel.filter(|c| c.profile == profile) else {
                    return Ok(());
                };
                if !c.menu_ready()? {
                    return Ok(());
                }
                // The bridge cannot change rooms between final validation
                // and atomic publication. Never write into a successor JVM.
                if !m
                    .job()
                    .game_for(profile)
                    .is_some_and(|g| g.id == profile && g.pid == Some(pid))
                {
                    a.phase = Phase::Done;
                    return Ok(());
                }
                let mut bridge = m.bridge_for(profile);
                if a.ticket.current(&mut bridge)? {
                    c.enter(a.ticket.port)?;
                    a.phase = Phase::Done;
                }
                Ok(())
            }
        }
    }
}

#[derive(Debug, PartialEq)]
enum Step {
    Wait,
    Start,
    Menu(u32),
}

impl Attempt {
    fn step(&mut self, job: &Progress, elapsed: Duration) -> Step {
        if self.phase == Phase::Done {
            return Step::Wait;
        }
        // Heavy mod packs may take minutes to reach their first menu.
        // A running client gets a much shorter window. Never interrupt play.
        if elapsed > self.timeout {
            self.phase = Phase::Done;
        } else if let Some(g) = job.game_for(&self.ticket.profile) {
            if let Some(pid) = g.pid.filter(|_| g.id == self.ticket.profile) {
                if matches!(self.phase, Phase::New | Phase::Launching)
                    || self.phase == Phase::Menu(pid)
                {
                    self.phase = Phase::Menu(pid);
                    return Step::Menu(pid);
                }
            }
            self.phase = Phase::Done;
        } else if matches!(self.phase, Phase::Menu(_)) {
            self.phase = Phase::Done;
        } else if job.running {
            if job.kind == "launch" && job.id == self.ticket.profile {
                self.phase = Phase::Launching;
                self.timeout = Duration::from_secs(300);
            } else if self.phase == Phase::Launching || elapsed > Duration::from_secs(45) {
                self.phase = Phase::Done;
            }
        } else if self.phase == Phase::New && elapsed <= Duration::from_secs(45) {
            self.phase = Phase::Launching;
            self.timeout = Duration::from_secs(300);
            return Step::Start;
        } else {
            // Failed, cancelled or finished while WebView2 was parked.
            self.phase = Phase::Done;
        }
        Step::Wait
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const NOW: Duration = Duration::ZERO;
    fn guest() -> Value {
        json!({"host":false,"lobby":"87654321012345678","phase":"ready","token":"room","guestPort":50412,"acceptedJoin":1,"connection":1})
    }
    fn game(id: &str, pid: u32) -> Progress {
        Progress {
            playing: true,
            kind: "launch".into(),
            id: id.into(),
            pid: Some(pid),
            ..Progress::default()
        }
    }
    fn receive(d: &mut Direct, n: u64) -> Option<&mut Attempt> {
        let mut v = guest();
        v["acceptedJoin"] = json!(n);
        d.receive(Ticket::from_activity(&v, "local").unwrap())
    }
    #[test]
    fn passive_manual_or_unready_activity_has_no_entry_authority() {
        for (field, value) in [
            ("acceptedJoin", Value::Null),
            ("acceptedJoin", json!(0)),
            ("acceptedJoin", json!("1")),
            ("host", json!(true)),
            ("token", json!("")),
            ("lobby", json!("x")),
            ("phase", json!("compare")),
            ("phase", json!("reconnecting")),
            ("guestPort", json!(80)),
            ("guestPort", json!(65536)),
            ("guestPort", json!("host:55000")),
        ] {
            let mut v = guest();
            v[field] = value;
            assert!(Ticket::from_activity(&v, "local").is_none(), "{field}");
        }
        assert!(Ticket::from_activity(&guest(), "").is_none());
    }
    #[test]
    fn one_boot_per_invitation_and_same_room_reentry_without_second_jvm() {
        let mut d = Direct::default();
        let idle = Progress::default();
        let a = receive(&mut d, 1).unwrap();
        assert_eq!(a.step(&idle, NOW), Step::Start);
        let mut starting = game("local", 73);
        starting.playing = false;
        starting.running = true;
        starting.pid = None;
        assert_eq!(a.step(&starting, NOW), Step::Wait);
        let live = game("local", 73);
        assert_eq!(a.step(&live, Duration::from_secs(125)), Step::Menu(73));
        a.phase = Phase::Done;
        let mut redial = guest();
        redial["connection"] = json!(2);
        assert!(d
            .receive(Ticket::from_activity(&redial, "local").unwrap())
            .is_none());
        assert!(receive(&mut d, 1).is_none());
        assert_eq!(receive(&mut d, 2).unwrap().step(&live, NOW), Step::Menu(73));
        assert!(receive(&mut d, 1).is_none());
        assert_eq!(receive(&mut d, 2).unwrap().step(&idle, NOW), Step::Wait);
        assert!(receive(&mut d, 2).is_none());
        assert_eq!(receive(&mut d, 3).unwrap().step(&idle, NOW), Step::Start);
    }
    #[test]
    fn wrong_profile_pid_changed_port_cancel_or_timeout_never_relaunch() {
        let idle = Progress::default();
        let mut d = Direct::default();
        let live = game("local", 91);
        // An unrelated running build no longer blocks the selected one.
        // It must never receive the connection request for the invited profile.
        let mut foreign = game("other", 83);
        assert_eq!(receive(&mut d, 1).unwrap().step(&foreign, NOW), Step::Start);
        foreign.other_games.push(live.clone());
        assert_eq!(
            receive(&mut d, 1).unwrap().step(&foreign, NOW),
            Step::Menu(91)
        );
        let a = receive(&mut d, 2).unwrap();
        assert_eq!(a.step(&live, NOW), Step::Menu(91));
        assert_eq!(a.step(&game("local", 92), NOW), Step::Wait);
        assert!(receive(&mut d, 2).is_none());
        assert_eq!(
            receive(&mut d, 3)
                .unwrap()
                .step(&live, Duration::from_secs(46)),
            Step::Wait
        );
        assert!(receive(&mut d, 3).is_none());
        let a = receive(&mut d, 4).unwrap();
        assert_eq!(a.step(&idle, NOW), Step::Start);
        assert_eq!(a.step(&idle, NOW), Step::Wait);
        assert!(receive(&mut d, 4).is_none());
        receive(&mut d, 5).unwrap();
        let mut v = guest();
        v["acceptedJoin"] = json!(5);
        v["guestPort"] = json!(50001);
        assert!(d
            .receive(Ticket::from_activity(&v, "local").unwrap())
            .is_none());
    }
}
