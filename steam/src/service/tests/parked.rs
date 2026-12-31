//! Exercise the exact desktop X decision and tray handlers with both ends
//! of a live loopback tunnel. Only the Windows shell and Steam SDK are fakes.
use super::*;
use crate::{
    shell,
    tray::{self, close_request, Close},
    Win32::UI::WindowsAndMessaging::{WM_DESTROY, WM_HOTKEY, WM_LBUTTONUP},
};

fn reopen() {
    assert!(tray::is_parked());
    assert!(tray::event(
        7,
        0xc002,
        0,
        ((0x42 << 16) | WM_LBUTTONUP) as isize
    ));
    assert!(!tray::is_parked());
}

// Partial reads and writes are legal. Send more than one tunnel frame, and
// verify every byte on the original sockets without a WebView status request.
pub(super) fn exchange(pair: &mut Pair, client: &TcpStream, world: &TcpStream, seq: u8) {
    for (mut sender, mut receiver, tag) in [(client, world, seq), (world, client, !seq)] {
        let bytes: Vec<_> = (0..65537).map(|i| (i as u8).wrapping_add(tag)).collect();
        let mut sent = 0;
        while sent < bytes.len() {
            let n = pair.until(|_| sender.write(&bytes[sent..]));
            assert!(n > 0);
            sent += n;
        }
        let mut read = 0;
        let mut received = vec![0; bytes.len()];
        while read < bytes.len() {
            let n = pair.until(|_| receiver.read(&mut received[read..]));
            assert!(n > 0);
            read += n;
        }
        assert!(bytes == received, "game stream corrupted at step {seq}");
    }
}

#[test]
fn invited_host_and_guest_keep_the_same_stream_when_parked_on_all_loaders() {
    let _shell = shell::start();
    for loader in ["vanilla", "forge", "fabric", "neoforge"] {
        let mut pair = Pair::new(loader);
        pair.host.request(Request::Leave).unwrap();
        pair.open_with_privacy(true);
        let port = invitations::accept(&mut pair, false);
        // A lobby may already be active before the JVM starts. Check both roles.
        for side in [&pair.host, &pair.guest] {
            let action = close_request(false, || false, || false, || Some(side.room.is_none()));
            assert_eq!(action, Close::Park);
            tray::hide(7, true);
            pair_check(&pair);
            reopen();
        }
        let client = invitations::client(port);
        let (world, _) = pair.until(TcpListener::accept);
        world.set_nonblocking(true).unwrap();
        let conn = pair.host.net.network.borrow().next;
        let tokens = [
            pair.host.state()["token"].clone(),
            pair.guest.state()["token"].clone(),
        ];
        exchange(&mut pair, &client, &world, 0);
        for (step, host) in [(1, true), (6, false)] {
            // The game window appears, then the player restores BlockHarbor
            // and clicks X. The simulated desktop has one HWND per turn.
            let side = if host { &pair.host } else { &pair.guest };
            assert_eq!(side.room.as_ref().unwrap().host, host);
            tray::hide(7, true);
            exchange(&mut pair, &client, &world, step);
            reopen();
            let action = close_request(
                true,
                || unreachable!(),
                || unreachable!(),
                || panic!("must not try to shut down Steam while playing"),
            );
            assert_eq!(action, Close::Park);
            tray::hide(7, true);
            exchange(&mut pair, &client, &world, step + 1);
            pair_check(&pair);
            reopen();
            exchange(&mut pair, &client, &world, step + 2);
            // Repeat via the registered launcher hotkey, without another
            // close request or any WebView event in either direction.
            tray::bind_hotkey(7);
            assert!(tray::event(7, WM_HOTKEY, 0x424c, 0x420006));
            pair_check(&pair);
            exchange(&mut pair, &client, &world, step + 3);
            assert!(tray::event(7, WM_HOTKEY, 0x424c, 0x420006));
            assert!(!tray::is_parked());
            exchange(&mut pair, &client, &world, step + 4);
        }
        assert_eq!(pair.host.net.network.borrow().next, conn, "redial");
        assert_eq!(pair.host.state()["token"], tokens[0]);
        assert_eq!(pair.guest.state()["token"], tokens[1]);
        assert_eq!(pair.guest.state()["port"], port);
        assert_eq!(pair.host.state()["guests"][0]["streams"], 1);
        assert!(pair.server.accept().is_err());
        pair.guest.request(Request::Leave).unwrap();
        pair.pump();
        assert!(pair.guest.room.is_none());
        assert_eq!(pair.host.state()["guests"], json!([]));
        println!("PASS {loader}: X and Ctrl+Shift+B preserve lobby, channel, port and TCP stream");
    }
    tray::event(7, WM_DESTROY, 0, 0);
}

fn pair_check(pair: &Pair) {
    assert!(tray::is_parked());
    let net = pair.host.net.network.borrow();
    assert!(net.listener && net.members.contains(&HOST) && net.members.contains(&GUEST));
}

#[test]
fn busy_steam_is_deferred_and_only_an_idle_launcher_can_exit() {
    assert_eq!(
        close_request(false, || false, || false, || None),
        Close::Defer
    );
    assert_eq!(
        close_request(false, || true, || unreachable!(), || unreachable!()),
        Close::Migration
    );
    assert_eq!(
        close_request(false, || false, || true, || unreachable!()),
        Close::Busy
    );
    assert_eq!(
        close_request(false, || false, || false, || Some(true)),
        Close::Exit
    );
}
