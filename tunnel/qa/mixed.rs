// Both old and new sides are actual tunnel and PNG implementations.
// Only Steam delivery is replaced by a reliable in-memory message queue.
macro_rules! transfer {
    ($from:ident, $to:ident) => {
        while let Some(bytes) = $from.outgoing() {
            assert_ne!(&bytes[..3], b"C\x01\x04");
            $to.receive(bytes).unwrap();
            $from.sent();
        }
    };
}
macro_rules! mix {
    ($host:ident, $guest:ident, $new:ident, $h:ident, $g:ident) => {{
        let mut $h = $host::Link::host(480, 34, game!($host), Default::default(), 25565).unwrap();
        let mut $g = $guest::Link::guest(480, 34, game!($guest), None).unwrap();
        $h.skin_receive(true);
        $g.skin_receive(true);
        transfer!($g, $h);
        $h.approve().unwrap();
        transfer!($h, $g);
        $g.ready().unwrap();
        transfer!($g, $h);
        let host = appearance!($host, "Host");
        let guest = appearance!($guest, "Guest");
        $h.skin_publish(0, Some(host.clone())).unwrap();
        $g.skin_publish(0, Some(guest.clone())).unwrap();
        $new.hd_publish(0, bh_tunnel::HdPair {
            skin: Some("a".repeat(64)), cape: Some("b".repeat(64)),
        }).unwrap();
        for _ in 0..15 {
            $h.tick().unwrap();
            transfer!($h, $g);
            $g.tick().unwrap();
            transfer!($g, $h);
        }
        assert!(!$new.hd_capable());
        assert_eq!($h.skin_at(0).unwrap().png(), guest.png());
        assert_eq!($g.skin_at(0).unwrap().png(), host.png());
        assert_eq!($h.skin_at(0).unwrap().cape(), guest.cape());
        assert_eq!($g.skin_at(0).unwrap().cape(), host.cape());
        assert_eq!($h.skin_at(0).unwrap().nick(), "Guest");
        assert_eq!($g.skin_at(0).unwrap().nick(), "Host");
        println!("PASS host {} and guest {} exchanged exact compact skins and capes. Zero HD frames.",
                 stringify!($host), stringify!($guest));
    }};
}
mod r71 {
    pub use old_skin::Model;
    pub use old_sync::Game;
    pub use old_tunnel::{Link, Skin};
}
mod r727 {
    pub use bh_skin::Model;
    pub use bh_sync::Game;
    pub use bh_tunnel::{Link, Skin};
}
macro_rules! game {
    ($side:ident) => {
        $side::Game { minecraft: "1.20.1".into(), loader: "vanilla".into(), loader_version: String::new() }
    };
}
macro_rules! appearance {
    ($side:ident, $nick:expr) => {{
        let png = hex::decode("89504e470d0a1a0a0000000d4948445200000040000000400802000000250be6890000004f4944415478daedcf410900000804b08b6022fbb7d208be85c10a2cd5f35a04040404040404040404040404040404040404040404040404040404040404040404040404040404040404040404042e0bac98d12d0c8966bc0000000049454e44ae426082").unwrap();
        let cape = hex::decode("89504e470d0a1a0a0000000d49484452000000400000002008020000002dffe9d3000000374944415478daedcf410900000804b08b6022fbb7d20c3e85c10a2cd5f35a0404040404040404040404040404040404040404040404ae167afa6897760e68ba0000000049454e44ae426082").unwrap();
        $side::Skin::with_cape($nick.into(), $side::Model::Slim, &png, Some(&cape)).unwrap()
    }};
}
fn main() {
    mix!(r71, r727, g, h, g);
    mix!(r727, r71, h, h, g);
}
