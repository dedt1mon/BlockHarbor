//! Optional, manually started two-PC check for the portable Windows build.
//! Use the launcher's actual helper and binary IPC. Only the two Minecraft
//! endpoints are replaced by loopback sockets with fixed diagnostic frames.
use bh_core::{disk, ensure_real, Result};
use serde_json::{json, Value};
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::process::ExitCode;
use std::time::{Duration, Instant};
const UNAVAILABLE: &str = "STEAM_UNAVAILABLE";
#[path = "steam_dual/appearance.rs"]
mod appearance;
#[path = "steam_dual/hd.rs"]
mod hd;
#[path = "../src/manager/coop/pipe.rs"]
mod pipe;
use pipe::Pipe;

const LOCAL: Ipv4Addr = Ipv4Addr::LOCALHOST;
const TIMEOUT: Duration = Duration::from_secs(30);
const INVALID: &str = "Неверный ответ службы Steam.";
const WRONG: &str = "Ответ пришёл из другого канала или потеряны данные.";

fn io_err(e: io::Error) -> String {
    format!("Ошибка канала ({:?})", e.kind())
}

fn line() -> Result<String> {
    let mut input = String::new();
    io::stdin().read_line(&mut input).map_err(io_err)?;
    Ok(input.trim().to_owned())
}

fn status(worker: &mut Pipe, phase: &str) -> Result<Value> {
    let started = Instant::now();
    loop {
        let reply = worker.request(json!({"action":"status"}))?;
        if let Some(error) = reply["error"].as_str() {
            return Err(error.to_owned());
        }
        if reply["phase"] == phase {
            return Ok(reply);
        }
        if started.elapsed() > Duration::from_secs(55) {
            return Err(format!(
                "Время ожидания истекло. Состояние {}",
                reply["phase"]
            ));
        }
        std::thread::sleep(Duration::from_millis(175));
    }
}

fn game() -> Value {
    json!({"minecraft":"1.20.1", "loader":"vanilla","loaderVersion":""})
}

fn bind() -> Result<TcpListener> {
    let l = TcpListener::bind((LOCAL, 0)).map_err(io_err)?;
    l.set_nonblocking(true).map_err(io_err)?;
    Ok(l)
}

fn open(worker: &mut Pipe, listener: &TcpListener, hd:&hd::Check) -> Result<String> {
    let port = listener.local_addr().map_err(io_err)?.port();
    worker.request(json!({"action":"host","game":game(),"private":false,
                  "limit":1,"port":port,"manifest":"","skins":hd.config(true)}))?;
    let state = status(worker, "hosting")?;
    Ok(state["lobby"]
        .as_str()
        .filter(|v| !v.is_empty())
        .ok_or(INVALID)?
        .to_string())
}

fn enter(worker: &mut Pipe, lobby: &str, hd:&hd::Check) -> Result<u16> {
    worker.request(json!({"action":"join","game":game(),"lobby":lobby,"skins":hd.config(true)}))?;
    let state = status(worker, "ready")?;
    if state["lobby"] != lobby {
        return Err(WRONG.into());
    }
    state["port"]
        .as_u64()
        .and_then(|n| u16::try_from(n).ok())
        .filter(|&p| p >= 1024)
        .ok_or_else(|| INVALID.into())
}

fn accept(listener: &TcpListener, until: Instant) -> Result<TcpStream> {
    loop {
        match listener.accept() {
            Ok((socket, addr)) if addr.ip().is_loopback() => return Ok(socket),
            Ok(_) => continue,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock && Instant::now() < until => {
                std::thread::sleep(Duration::from_millis(75));
            }
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                return Err("Истекло время ожидания гостя.".into())
            }
            Err(e) => return Err(io_err(e)),
        }
    }
}

fn frame(stream: &mut TcpStream, host: bool, label: u8) -> Result<()> {
    let mut data = [0u8; 4096];
    let check = |value: u8| (value ^ 0x5a).wrapping_add(7);
    if !host {
        stream.write_all(&[label; 4096]).map_err(io_err)?;
    }
    stream.read_exact(&mut data).map_err(io_err)?;
    if data != [if host { label } else { check(label) }; 4096] {
        return Err(WRONG.into());
    }
    if host {
        stream.write_all(&[check(label); 4096]).map_err(io_err)?;
    }
    Ok(())
}

fn exchange(
    host: bool,
    mut a: TcpStream,
    mut b: TcpStream,
    leave_a: impl FnOnce() -> Result<()>,
) -> Result<()> {
    for s in [&a, &b] {
        s.set_nonblocking(false).map_err(io_err)?;
        s.set_read_timeout(Some(TIMEOUT)).map_err(io_err)?;
        s.set_write_timeout(Some(TIMEOUT)).map_err(io_err)?;
    }
    for i in 0..8 {
        frame(&mut a, host, i)?;
        frame(&mut b, host, 0x80 + i)?;
    }
    println!("Оба канала передают данные.");
    // Handshakes on B ensure neither side tears A down before A's final
    // response arrived. The third exchange follows both Leave requests.
    if host {
        let mut ack = [0];
        b.read_exact(&mut ack).map_err(io_err)?;
        if ack != [42] {
            return Err(WRONG.into());
        }
    } else {
        b.write_all(&[42]).map_err(io_err)?;
    }
    drop(a);
    leave_a()?;
    frame(&mut b, host, 0xf0)?;
    // Acknowledge delivery before deallocating the host's second worker.
    let mut ack = [0];
    if host {
        b.read_exact(&mut ack).map_err(io_err)?;
        if ack != [43] {
            return Err(WRONG.into());
        }
    } else {
        b.write_all(&[43]).map_err(io_err)?;
        // Wait for host-side close; do not drop the pipe before it sends ACK.
        match b.read(&mut ack) {
            Ok(0) => {}
            Err(e)
                if matches!(
                    e.kind(),
                    io::ErrorKind::ConnectionReset | io::ErrorKind::ConnectionAborted
                ) => {}
            _ => return Err("Хост не завершил проверку.".into()),
        }
    }
    Ok(())
}

// A separate barrier for each snapshot prevents one side from revoking its
// textures before its peer has actually verified both of them.
fn probe_appearance(host: bool, channel: &mut TcpStream, worker: &mut Pipe, hd:&hd::Check, revoke:bool) -> Result<()> {
    channel.set_nonblocking(false).map_err(io_err)?;
    channel.set_read_timeout(Some(TIMEOUT)).map_err(io_err)?;
    channel.set_write_timeout(Some(TIMEOUT)).map_err(io_err)?;
    for (step, publish, remote) in [
        (0x50, Some(true), true),
        (0x51, host.then_some(false), host),
        (0x52, (!host).then_some(false), false),
    ] {
        if !revoke && step != 0x50 { break }
        if let Some(local) = publish {
            worker.request(json!({"action":"skins","skins":hd.config(local)}))?;
        }
        let until = Instant::now() + Duration::from_secs(23);
        loop {
            let state = worker.request(json!({"action":"status"}))?;
            if !state["error"].is_null() || !state["skins"]["error"].is_null() {
                return Err("Служба отклонила тестовые текстуры.".into());
            }
            if hd.matches(&state, !host, remote) {
                break;
            }
            if Instant::now() >= until {
                return Err(format!(
                    "Не подтверждены скин и плащ на этапе {}. Оба ПК должны использовать v4.2.0.",
                    step - 0x4f
                ));
            }
            std::thread::sleep(Duration::from_millis(125));
        }
        frame(channel, host, step)?;
    }
    println!("Проверены тестовые скины, плащи и раздельный сброс обоих игроков. Отрисовку проверьте в игре.");
    Ok(())
}

// Keep B's original stream alive while A leaves and rejoins. B also serves
// as a barrier so neither side shuts down A before the first reply arrives.
fn reconnect_a(
    host: bool,
    mut a: TcpStream,
    b: &mut TcpStream,
    rejoin: impl FnOnce() -> Result<TcpStream>,
) -> Result<TcpStream> {
    for s in [&mut a, &mut *b] {
        s.set_nonblocking(false).map_err(io_err)?;
        s.set_read_timeout(Some(TIMEOUT)).map_err(io_err)?;
        s.set_write_timeout(Some(TIMEOUT)).map_err(io_err)?;
    }
    frame(&mut a, host, 0x30)?;
    frame(b, host, 0x31)?;
    drop(a);
    let mut again = rejoin()?;
    again.set_nonblocking(false).map_err(io_err)?;
    again.set_read_timeout(Some(TIMEOUT)).map_err(io_err)?;
    again.set_write_timeout(Some(TIMEOUT)).map_err(io_err)?;
    frame(&mut again, host, 0x32)?;
    frame(b, host, 0x33)?;
    Ok(again)
}

fn connect(port: u16) -> Result<TcpStream> {
    TcpStream::connect_timeout(&(LOCAL, port).into(), TIMEOUT).map_err(io_err)
}

fn valid_codes(codes: &[&str]) -> bool {
    codes.len() == 2 && codes[0] != codes[1] && codes.iter().all(|code| {
        code.len() <= 20 && !code.starts_with('0')
            && code.bytes().all(|b| b.is_ascii_digit())
            && code.parse::<u64>().is_ok()
    })
}

// The guest limit is one. An empty value, a second guest or a different
// peer on reconnect must never count as a successful two-channel check.
fn only_guest(state: &Value) -> Result<u64> {
    let [guest] = state["guests"].as_array().ok_or(INVALID)?.as_slice() else {
        return Err(INVALID.into());
    };
    let raw = guest["id"].as_str().ok_or(INVALID)?;
    let id = raw.parse::<u64>().map_err(|_| INVALID)?;
    if id.to_string() != raw || id >> 56 != 1 || (id >> 52) & 15 != 1 || id as u32 == 0 {
        return Err(INVALID.into());
    }
    Ok(id)
}

fn check_peer(a: &mut Pipe, b: &mut Pipe, original: Option<u64>) -> Result<u64> {
    let guest = only_guest(&status(a, "hosting")?)?;
    if guest != only_guest(&status(b, "hosting")?)? || original.is_some_and(|id| id != guest) {
        return Err("В лобби разные гости.".into());
    }
    Ok(guest)
}

// Pair only these two reports using a fresh, non-identifying number.
// Deliver on A and echo on B. No lobby code or Steam ID enters the file.
fn pair_reports(host: bool, a: &mut TcpStream, b: &mut TcpStream) -> Result<String> {
    b.set_nonblocking(false).map_err(io_err)?;
    b.set_read_timeout(Some(TIMEOUT)).map_err(io_err)?;
    b.set_write_timeout(Some(TIMEOUT)).map_err(io_err)?;
    let mut tag = [0u8; 16];
    if host {
        getrandom::fill(&mut tag).map_err(|_| INVALID)?;
        a.write_all(&tag).map_err(io_err)?;
        let mut echo = [0u8; 16];
        b.read_exact(&mut echo).map_err(io_err)?;
        if tag != echo {
            return Err(WRONG.into());
        }
    } else {
        a.read_exact(&mut tag).map_err(io_err)?;
        b.write_all(&tag).map_err(io_err)?;
    }
    Ok(hex::encode(tag))
}

enum Endpoint {
    Host(TcpListener, u64),
    Guest(String),
}

#[derive(Default)]
struct Probe {
    host: Option<bool>,
    run: Option<String>,
    stage: &'static str,
}

impl Probe {
    fn report(&self, ok: bool) -> Option<Value> {
        let role = if self.host? { "host" } else { "guest" };
        // Never serialize the Steam reply, lobby codes, names or error details.
        let mut body = json!({
            "build":"4.2.0", "test":"steam-dual", "role":role,
            "status":if ok && self.stage=="complete" && self.run.is_some() {"PASS"} else {"FAIL"},
            "stage":self.stage
        });
        if let Some(run) = &self.run {
            body["runId"] = json!(run);
        }
        Some(body)
    }
}

fn save_report(data: Value) -> Result<()> {
    let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default().as_millis();
    let name = format!("BlockHarbor-v4.2.0-Steam-{}-{stamp}.json", data["role"].as_str().ok_or(INVALID)?);
    let body = serde_json::to_vec_pretty(&data).map_err(|_| INVALID)?;
    let save = |path: std::path::PathBuf| -> io::Result<()> {
        let mut file = std::fs::File::create_new(&path)?;
        file.write_all(&body)?;
        file.sync_all()?;
        println!("Отчёт сохранён в {}", path.display());
        Ok(())
    };
    std::env::current_exe().and_then(|p| save(p.with_file_name(&name)))
        .or_else(|_| save(std::env::temp_dir().join(name)))
        .map_err(|_| "Не удалось сохранить отчёт.".to_owned())
}

fn test(probe: &mut Probe) -> Result<()> {
    println!("BlockHarbor v4.2.0 · Проверка Steam на двух ПК");
    println!("Закрой BlockHarbor на обоих ПК. На каждом открой Steam с отдельным аккаунтом. Добавьте друг друга в друзья.");
    println!(
        "Хост создаст два временных лобби для друзей Steam. Для обмена используются тестовые скины и плащи. Проверка не отправляет приглашений."
    );
    println!("1 — хост, 2 — гость, Enter — выход");
    let host = match line()?.as_str() {
        "1" => true,
        "2" => false,
        _ => return Ok(()),
    };
    probe.host = Some(host);
    probe.stage = "steam-start";
    // Deliberately reverse local worker order for the guest. Steam routes must
    // be determined by the host metadata, never by the guest's worker index.
    let mut hd_a = hd::Check::new(host,1)?;
    let hd_b = hd::Check::new(host,2)?;
    let mut wa = Pipe::spawn(if host { 0 } else { 1 })?;
    let mut wb = Pipe::spawn(if host { 1 } else { 0 })?;
    wa.request(json!({"action":"status"}))?;
    wb.request(json!({"action":"status"}))?;
    probe.stage = "open-lobbies";
    let (mut a, mut b, endpoint) = if host {
        let la = bind()?;
        let lb = bind()?;
        let ca = open(&mut wa, &la, &hd_a)?;
        let cb = open(&mut wb, &lb, &hd_b)?;
        if ca == cb {
            return Err(WRONG.into());
        }
        println!("Передай другу оба кода по порядку. Не публикуй их.");
        println!("{ca} {cb}");
        probe.stage = "await-guest";
        let until = Instant::now() + Duration::from_secs(180);
        let a = accept(&la, until)?;
        let b = accept(&lb, until)?;
        let guest = check_peer(&mut wa, &mut wb, None)?;
        (a, b, Endpoint::Host(la, guest))
    } else {
        probe.stage = "codes";
        println!("Введи коды A и B через пробел.");
        let input = line()?;
        let codes: Vec<_> = input.split_whitespace().collect();
        if !valid_codes(&codes) {
            return Err("Нужны два разных кода.".into());
        }
        probe.stage = "join-lobbies";
        let pa = enter(&mut wa, codes[0], &hd_a)?;
        let pb = enter(&mut wb, codes[1], &hd_b)?;
        if pa == pb {
            return Err(WRONG.into());
        }
        (connect(pa)?, connect(pb)?, Endpoint::Guest(codes[0].to_owned()))
    };
    probe.stage = "hd-a";
    probe_appearance(host, &mut a, &mut wa, &hd_a, false)?;
    probe.stage = "pair-reports";
    probe.run = Some(pair_reports(host, &mut a, &mut b)?);
    probe.stage = "hd-b-revoke";
    probe_appearance(host, &mut b, &mut wb, &hd_b, true)?;
    println!("HD-скины и плащи сверены в обеих комнатах. Снятие в B подтверждено.");
    probe.stage = "rejoin-a";
    let mut a = reconnect_a(host, a, &mut b, || match endpoint {
        Endpoint::Host(listener, original) => {
            let stream = accept(&listener, Instant::now() + Duration::from_secs(80))?;
            check_peer(&mut wa, &mut wb, Some(original))?;
            Ok(stream)
        }
        Endpoint::Guest(code) => {
            wa.request(json!({"action":"leave"}))?;
            status(&mut wa, "idle")?;
            hd_a = hd::Check::new(host,1)?;
            connect(enter(&mut wa, &code, &hd_a)?)
        }
    })?;
    probe.stage = "hd-a-rejoin";
    probe_appearance(host, &mut a, &mut wa, &hd_a, false)?;
    println!("Повторный вход в A прошёл. Канал B продолжает работать.");
    probe.stage = "parallel-transfer";
    exchange(host, a, b, || {
        wa.request(json!({"action":"leave"}))?;
        status(&mut wa, "idle")?;
        Ok(())
    })?;
    probe.stage = "close-b";
    wb.request(json!({"action":"leave"}))?;
    status(&mut wb, "idle")?;
    probe.stage = "complete";
    Ok(())
}
fn main() -> ExitCode {
    let mut probe = Probe::default();
    let mut outcome = test(&mut probe);
    if let Some(data) = probe.report(outcome.is_ok()) {
        let saved = save_report(data);
        outcome = outcome.and(saved);
    }
    if let Err(e) = &outcome {
        eprintln!("FAIL · {e}");
    } else if probe.host.is_some() && probe.stage == "complete" && probe.run.is_some() {
        println!("PASS · После закрытия A комната B сохранила поток и передала контрольные данные.");
    }
    println!("Для выхода нажми Enter.");
    let _ = line();
    if outcome.is_ok() {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn codes_and_reports_never_expose_lobby_ids() {
        assert!(valid_codes(&["109775243377001234", "109775243377001235"]));
        for codes in [["1","1"],["1","01"],["0","2"],["1","+"],["2","18446744073709551616"]] {
            assert!(!valid_codes(&codes));
        }
        let mut p = Probe::default();
        assert!(p.report(true).is_none());
        p.host = Some(false);
        p.stage = "rejoin-a";
        let body = p.report(true).unwrap();
        assert_eq!(body, json!({"build":"4.2.0","test":"steam-dual","role":"guest","status":"FAIL","stage":"rejoin-a"}));
        p.stage = "complete";
        assert_eq!(p.report(true).unwrap()["status"], "FAIL");
        p.run = Some("d7501b80ede66abb61e736d9076ca82e".to_string());
        assert_eq!(p.report(true).unwrap()["runId"], "d7501b80ede66abb61e736d9076ca82e");
        assert_eq!(p.report(false).unwrap()["status"], "FAIL");
        assert_eq!(p.report(true).unwrap()["status"], "PASS");
    }
    #[test]
    fn guest_must_be_one_real_individual_account() {
        let guest = json!({"id":"76561198000000001"});
        assert_eq!(only_guest(&json!({"guests":[guest]})).unwrap(), 76561198000000001);
        for bad in [json!([]), json!([guest, guest]), json!([{}]), json!([{"id":""}]),
            json!([{"id":"0"}]), json!([{"id":"76561197960265728"}]),
            json!([{"id":"+76561198000000001"}]), json!([{"id":"109775243377001235"}])] {
            assert!(only_guest(&json!({"guests":bad})).is_err());
        }
    }
    #[test]
    fn rejoin_requires_another_socket_and_surviving_second_channel() {
        let la = bind().unwrap();
        let lb = bind().unwrap();
        let addr = la.local_addr().unwrap();
        let a = TcpStream::connect(addr).unwrap();
        let mut b = TcpStream::connect(lb.local_addr().unwrap()).unwrap();
        let server = std::thread::spawn(move || {
            let until = Instant::now() + Duration::from_secs(5);
            let first = accept(&la, until).unwrap();
            let mut live = accept(&lb, until).unwrap();
            let peer = first.peer_addr().unwrap();
            let other = live.peer_addr().unwrap();
            let next = reconnect_a(true, first, &mut live, || accept(&la, until)).unwrap();
            assert_ne!(next.peer_addr().unwrap(), peer);
            assert_eq!(live.peer_addr().unwrap(), other);
            exchange(true, next, live, || Ok(()))
        });
        let next = reconnect_a(false, a, &mut b, || TcpStream::connect(addr).map_err(io_err)).unwrap();
        exchange(false, next, b, || Ok(())).unwrap();
        server.join().unwrap().unwrap();
    }
    #[test]
    fn two_local_clients_keep_b_through_a_teardown() {
        let a = TcpListener::bind((LOCAL, 0)).unwrap();
        let b = TcpListener::bind((LOCAL, 0)).unwrap();
        let ca = TcpStream::connect(a.local_addr().unwrap()).unwrap();
        let cb = TcpStream::connect(b.local_addr().unwrap()).unwrap();
        let server = std::thread::spawn(move || {
            exchange(
                true,
                a.accept().unwrap().0,
                b.accept().unwrap().0,
                || Ok(()),
            )
        });
        exchange(false, ca, cb, || Ok(())).unwrap();
        server.join().unwrap().unwrap();
    }
}
