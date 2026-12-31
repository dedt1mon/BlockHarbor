// Memory-only byte fixture. Validating actual PNGs belongs to the room store.
use super::*;
use std::collections::BTreeMap;
use std::sync::{Mutex, atomic::{AtomicUsize, Ordering}};

type Files = Arc<Mutex<BTreeMap<String, (String, Vec<u8>)>>>;

#[derive(Default)]
struct Memory {
    files: Files,
    begins: AtomicUsize,
    reads: AtomicUsize,
}
impl Memory {
    fn insert(&self, image: &Skin, cape: bool, value: u8, size: usize) -> String {
        let bytes = vec![value; size];
        let hash = digest(&bytes);
        let compact = if cape { digest(image.cape().unwrap()) } else { image.hash().to_owned() };
        self.files.lock().unwrap().insert(hash.clone(), (compact, bytes));
        hash
    }
}
impl HdStore for Memory {
    fn size(&self, hash: &str, compact: &str) -> Option<usize> {
        let files = self.files.lock().unwrap();
        let (base, bytes) = files.get(hash)?;
        (compact == base).then_some(bytes.len())
    }
    fn read(&self, hash: &str, offset: usize, len: usize) -> Option<Vec<u8>> {
        self.reads.fetch_add(1, Ordering::SeqCst);
        assert!(len <= 16384);
        Some(self.files.lock().unwrap().get(hash)?.1[offset..offset+len].to_vec())
    }
    fn begin(&self, hash: &str, compact: &str, _: usize) -> Option<Box<dyn HdWriter>> {
        self.begins.fetch_add(1, Ordering::SeqCst);
        Some(Box::new(Write(self.files.clone(), hash.into(), compact.into(), vec![])))
    }
}
struct Write(Files, String, String, Vec<u8>);
impl HdWriter for Write {
    fn write(&mut self, data: &[u8]) -> bool {
        self.3.extend_from_slice(data);
        true
    }
    fn finish(self: Box<Self>) {
        assert_eq!(digest(&self.3), self.1);
        self.0.lock().unwrap().insert(self.1, (self.2, self.3));
    }
}

fn advance(from: &mut Link, to: &mut Link, now: Instant) {
    from.skins.tick(from.host, &mut from.out, now).unwrap();
    from.skins.hd_tick(from.host, &mut from.out, now).unwrap();
    deliver(from, to);
}
fn run(a: &mut Link, b: &mut Link) {
    for tick in 1..=24 {
        let t = Instant::now() + Duration::from_millis(150 * tick);
        advance(a, b, t);
        advance(b, a, t);
    }
}
fn setup() -> (Link, Link, Arc<Memory>, Arc<Memory>, Skin, HdPair) {
    let (mut h, mut g) = subscribed();
    let a = Arc::new(Memory::default());
    let b = Arc::new(Memory::default());
    h.hd_store(Some(a.clone()));
    g.hd_store(Some(b.clone()));
    assert!(g.hd_capable() && h.hd_capable());
    let skin = Skin::with_cape("Marine".into(), Model::Slim, &raw(false), Some(&raw(true))).unwrap();
    let pair = HdPair {
        skin: Some(a.insert(&skin, false, 12, 72_185)),
        cape: Some(a.insert(&skin, true, 44, 49_913)),
    };
    (h, g, a, b, skin, pair)
}

#[test]
fn separate_chunks_missing_only_after_consent_and_no_cross_room_claims() {
    let (mut h, mut g, a, b, skin, pair) = setup();
    g.skin_receive(false);
    h.skin_publish(0, Some(skin.clone())).unwrap();
    h.hd_publish(0, pair.clone()).unwrap();
    run(&mut h, &mut g);
    assert_eq!(a.reads.load(Ordering::SeqCst), 0);
    g.skin_receive(true);
    run(&mut h, &mut g);
    assert_eq!(g.hd_at(0), pair);
    assert_eq!(b.begins.load(Ordering::SeqCst), 2);
    assert_eq!(a.reads.load(Ordering::SeqCst), 9);
    g.skin_receive(false);
    assert_eq!(g.hd_at(0), HdPair::default());
    g.skin_receive(true);
    run(&mut h, &mut g);
    assert_eq!(g.hd_at(0), pair);
    assert_eq!(b.begins.load(Ordering::SeqCst), 2);
    assert_eq!(a.reads.load(Ordering::SeqCst), 9);
    let (mut x, mut y) = subscribed();
    y.hd_store(Some(b));
    x.skin_publish(0, Some(skin)).unwrap();
    run(&mut x, &mut y);
    assert_eq!(y.hd_at(0), HdPair::default());
    h.hd_store(None);
    run(&mut h, &mut g);
    assert_eq!(g.hd_at(0), HdPair::default());
    assert!(g.skin_at(0).is_some());
}

#[test]
fn game_and_compact_precede_bulk_and_partials_do_not_survive_substitution() {
    let (mut h, mut g, a, b, skin, mut pair) = setup();
    h.skin_publish(0, Some(skin.clone())).unwrap();
    h.hd_publish(0, pair.clone()).unwrap();
    for _ in 0..15 {
        h.tick().unwrap();
        if h.outgoing().is_some_and(|v| v.starts_with(b"C\x01\x04\x00\x01")) {break;}
        deliver(&mut h, &mut g);
        g.tick().unwrap();
        deliver(&mut g, &mut h);
    }
    assert_eq!(g.skin_at(0), Some(&skin));
    let stale = h.outgoing().unwrap().to_vec();
    assert_eq!(&stale[..5], b"C\x01\x04\x00\x01");
    h.out.game(1, 1, b"game").unwrap();
    assert_eq!(h.outgoing().unwrap()[0], b'G');
    h.sent();
    assert_eq!(h.outgoing(), Some(stale.as_slice()));
    let old = pair.skin.take().unwrap();
    pair.skin = Some(a.insert(&skin, false, 43, 87_651));
    h.hd_publish(0, pair.clone()).unwrap();
    assert!(h.outgoing().is_none());
    advance(&mut h, &mut g, Instant::now());
    g.receive(&stale).unwrap();
    run(&mut h, &mut g);
    assert_eq!(g.hd_at(0), pair);
    assert!(!b.files.lock().unwrap().contains_key(&old));
    h.skin_publish(0, None).unwrap();
    run(&mut h, &mut g);
    g.receive(&stale).unwrap();
    assert_eq!(g.hd_at(0), HdPair::default());
    assert_eq!(g.skin_at(0), None);
}

#[test]
fn relay_slot_and_independent_cape_change_during_skin_download() {
    let (mut h, mut g, _, b, skin, pair) = setup();
    h.skin_publish(63, Some(skin.clone())).unwrap();
    h.hd_publish(63, HdPair{skin:pair.skin.clone(),cape:None}).unwrap();
    assert!(g.hd_publish(63, pair.clone()).is_err());
    spin(&mut h, &mut g);
    assert_eq!(b.begins.load(Ordering::SeqCst), 1);
    h.hd_publish_ref(63, &pair).unwrap();
    run(&mut h, &mut g);
    assert_eq!(g.hd_at(63), pair);
    assert_eq!(b.begins.load(Ordering::SeqCst), 2);
    assert_eq!(g.hd_at(0), HdPair::default());
    h.skin_publish(63, Some(image("Marine"))).unwrap();
    h.hd_publish(63, HdPair{skin:pair.skin.clone(),cape:None}).unwrap();
    run(&mut h, &mut g);
    assert!(g.skin_at(63).unwrap().cape().is_none());
    assert_eq!(g.hd_at(63).skin, pair.skin);
    assert_eq!(g.hd_at(63).cape, None);
    assert_eq!(b.begins.load(Ordering::SeqCst), 2);
}

#[test]
fn corrupted_hd_payload_falls_back_to_compact_without_link_failure() {
    let (mut h, mut g, _, b, skin, pair) = setup();
    h.skin_publish(0, Some(skin.clone())).unwrap();
    h.hd_publish(0, pair.clone()).unwrap();
    let mut broken = false;
    for tick in 1..=25 {
        let now = Instant::now() + Duration::from_millis(150 * tick);
        h.skins.tick(true, &mut h.out, now).unwrap();
        h.skins.hd_tick(true, &mut h.out, now).unwrap();
        while let Some(frame) = h.outgoing() {
            let mut data = frame.to_vec();
            if !broken && data.starts_with(b"C\x01\x04\x00\x01") {
                broken = true;
                data[21] ^= 1;
            }
            g.receive(&data).unwrap();
            h.sent();
        }
        advance(&mut g, &mut h, now);
    }
    assert!(broken);
    assert_eq!(g.skin_at(0), Some(&skin));
    assert_eq!(g.hd_at(0).skin, None);
    assert_eq!(g.hd_at(0).cape, pair.cape);
    assert_eq!(b.files.lock().unwrap().len(), 1);
    assert_eq!(g.phase(), Phase::Ready);
}

#[test]
fn r727_reselecting_inflight_hd_before_next_tick_renews_only_its_offer() {
    for cape in [false, true] {
        let (mut h, mut g, a, b, skin, pair) = setup();
        h.skin_publish(0, Some(skin.clone())).unwrap();
        h.hd_publish_ref(0, &pair).unwrap();
        let other = a.insert(&skin, cape, 35, 83_105);
        let mut replacement = pair.clone();
        if cape {
            replacement.cape = Some(other.clone());
        } else {
            replacement.skin = Some(other.clone());
        }
        let start = Instant::now();
        for tick in 1..=16 {
            let at = start + Duration::from_millis(tick * 150);
            advance(&mut h, &mut g, at);
            advance(&mut g, &mut h, at);
            // The skin has five chunks. The sixth read starts the cape.
            if a.reads.load(Ordering::SeqCst) == if cape { 6 } else { 1 } {
                break;
            }
        }
        assert_eq!(a.reads.load(Ordering::SeqCst), if cape { 6 } else { 1 });
        h.hd_publish_ref(0, &replacement).unwrap();
        h.hd_publish_ref(0, &pair).unwrap();
        for tick in 17..=40 {
            let at = start + Duration::from_millis(tick * 150);
            advance(&mut h, &mut g, at);
            advance(&mut g, &mut h, at);
        }
        assert_eq!(g.hd_at(0), pair);
        assert_eq!(g.skin_at(0), Some(&skin));
        assert_eq!(b.begins.load(Ordering::SeqCst), 3);
        assert!(!b.files.lock().unwrap().contains_key(&other));
        assert_eq!(g.phase(), Phase::Ready);
    }
}
