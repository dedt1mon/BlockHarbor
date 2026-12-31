//! Two or three real room services with a fake Steam callback queue. Input
//! files have unique full-resolution pixels absent in both compact copies.
use super::*;
use std::fs;
use std::path::PathBuf;
use std::time::{Duration, Instant};

struct RoomDir(PathBuf);
impl RoomDir {
    fn new() -> Self {
        let path=std::env::temp_dir().join(format!("bh-room-hd-{}",uuid::Uuid::new_v4()));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
    fn file(&self,hash:&str)->PathBuf {self.0.join(format!("{hash}.png"))}
    fn input(&self,nick:&str,color:u8,edge:usize)->Value {
        let mut cfg=config(nick,true,true);
        cfg["hdDir"]=json!(self.0);
        for (height,regular,hd) in [(edge,"png","hdSkin"),(edge/2,"cape","hdCape")] {
            let bytes=sheet(edge,height,color);
            let digest=bh_skin::digest(&bytes);
            let compact=bh_skin::import(&bytes).unwrap();
            cfg["skin"][regular]=json!(STANDARD.encode(compact));
            cfg["skin"][hd]=json!(digest);
            fs::write(self.file(&digest),bytes).unwrap();
        }
        cfg
    }
}
impl Drop for RoomDir {
    fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}
}

fn sheet(w:usize,h:usize,marker:u8)->Vec<u8>{
    let mut bytes=vec![];
    let mut pixels=vec![0u8;w*h*4];
    // Downsampling picks the centres of blocks. Every top-left sample
    // remains distinct at full resolution, even if the compact hash matches.
    for (i,p) in pixels.chunks_exact_mut(4).enumerate(){
        let x=i%w;
        let y=i/w;
        let rgba = if x.is_multiple_of(w/64) && y.is_multiple_of(w/64) {
            [marker, (x^y) as u8, 193, 255]
        } else { [24,42,99,255] }; p.copy_from_slice(&rgba);
    }
    let mut encoder=png::Encoder::new(&mut bytes,w as u32,h as u32);
    encoder.set_color(png::ColorType::Rgba);
    encoder.set_depth(png::BitDepth::Eight);
    encoder.set_compression(if w == 512 {
        // Match the native two-PC diagnostic's large uncompressed PNGs.
        png::Compression::NoCompression
    } else {
        png::Compression::Fast
    });
    let mut writer=encoder.write_header().unwrap();
    writer.write_image_data(&pixels).unwrap();
    writer.finish().unwrap();
    bytes
}

fn has(service:&Service<Fake>,cfg:&Value)->bool{
    service.state()["skins"]["peers"].as_array().unwrap().iter().any(|e|{
        e["nick"]==cfg["nick"] && e["hdSkin"]==cfg["skin"]["hdSkin"] && e["hdCape"]==cfg["skin"]["hdCape"] && e["png"]==cfg["skin"]["png"]
    })
}
fn wait(pair:&mut Pair,condition:impl Fn(&Pair)->bool) {
    let start=Instant::now();
    loop {
        pair.pump();
        if condition(pair) {return;}
        if start.elapsed()>Duration::from_secs(8){
            for s in [&pair.host,&pair.guest] {
                let v=s.state();
                eprintln!("phase {:?} error {:?} skin error {:?}",v["phase"],v["error"],v["skins"]["error"]);
                for p in v["skins"]["peers"].as_array().unwrap(){
                    eprintln!("peer {:?} hd {:?} {:?}",p["nick"],p["hdSkin"],p["hdCape"]);
                }
            }
            panic!("HD did not settle");
        }
        std::thread::sleep(Duration::from_millis(5));
    }
}
fn packets(pair:&Pair)->usize{
    pair.host.net.network.borrow().sent.iter().filter(|v|v.starts_with(&[b'C',1,4]) && v[4]==1).count()
}
fn verify(dir:&RoomDir,src:&RoomDir,cfg:&Value,color:u8){
    for key in ["hdSkin","hdCape"] {
        let hash=cfg["skin"][key].as_str().unwrap();
        let blob=fs::read(dir.file(hash)).unwrap();
        assert_eq!(bh_skin::digest(&blob),hash);
        assert_eq!(blob,fs::read(src.file(hash)).unwrap());
        let mut reader=png::Decoder::new(std::io::Cursor::new(blob)).read_info().unwrap();
        let mut px=vec![0;reader.output_buffer_size().unwrap()];
        let frame=reader.next_frame(&mut px).unwrap();
        assert_eq!(frame.width, match color { 67 | 83 => 512, 201.. => 2048, _ => 256 });
        assert_eq!(&px[..4],&[color,0,193,255]);
        assert_eq!(&px[4..8],&[24,42,99,255]);
    }
}

#[test]
fn r725_both_directions_all_loaders_reuse_after_reconnect(){
    for loader in ["vanilla","fabric","forge","neoforge"] {
        let h=RoomDir::new();
        let g=RoomDir::new();
        let mut pair=Pair::new(loader);
        let (edge,hc,gc)=(2048,236,215);
        let host=h.input("Harbor",hc,edge);
        let guest=g.input("Scout",gc,edge);
        assert_eq!(host["skin"]["png"],guest["skin"]["png"]);
        assert_ne!(host["skin"]["hdSkin"],guest["skin"]["hdSkin"]);
        configure(&mut pair,host.clone(),guest.clone());
        pair.approve(false);
        if loader!="vanilla" {pair.ready();}
        // Entry is already available via the compatible skin.
        assert_eq!(names(&pair.guest),["Harbor"]);
        assert_eq!(names(&pair.host),["Scout"]);
        wait(&mut pair,|p|has(&p.host,&guest) && has(&p.guest,&host));
        verify(&h,&g,&guest,gc);
        verify(&g,&h,&host,hc);
        let sent=packets(&pair);
        assert!(sent>4);
        assert!(pair.host.net.network.borrow().sent.iter().all(|v|!v.windows(11).any(|p|p==b"bh-room-hd-")));
        pair.drop_link();
        assert!(names(&pair.guest).is_empty() && names(&pair.host).is_empty());
        pair.retry_now();
        pair.approve(false);
        if loader!="vanilla" {pair.ready();}
        wait(&mut pair,|p|has(&p.host,&guest) && has(&p.guest,&host));
        assert_eq!(packets(&pair),sent,"cache hit should not retransmit");
        eprintln!("PASS {loader} {edge}px, {sent} HD chunks, bidirectional, zero additional chunks after reconnect");
    }
}

#[test]
fn r725_same_compact_replacement_during_transfer_relay_and_revoke(){
    let h=RoomDir::new();
    let g=RoomDir::new();
    let third=RoomDir::new();
    let mut pair=Pair::new("vanilla");
    let host=json!({"nick":"Harbor","receive":true,"hdDir":h.0});
    let first=g.input("Scout",205,2048);
    let next=g.input("Scout",57,256);
    assert_eq!(first["skin"]["png"],next["skin"]["png"]);
    configure(&mut pair,host,first.clone());
    pair.approve(false);
    wait(&mut pair,|p|packets(p)>0);
    update(&mut pair.guest,next.clone());
    wait(&mut pair,|p|has(&p.host,&next));
    verify(&h,&g,&next,57);
    assert!(!has(&pair.host,&first));
    let before=packets(&pair);
    let mut third_service=extra(&mut pair,1,json!({"nick":"Sailor","receive":true,"hdDir":third.0}));
    let start=Instant::now();
    while !has(&third_service,&next) {
        pump(&mut pair,std::slice::from_mut(&mut third_service));
        assert!(start.elapsed()<Duration::from_secs(6));
        std::thread::sleep(Duration::from_millis(5));
    }
    verify(&third,&g,&next,57);
    assert!(packets(&pair)>before);
    update(&mut pair.guest,json!({"nick":"Scout","receive":true,"hdDir":g.0}));
    pump(&mut pair,std::slice::from_mut(&mut third_service));
    assert!(names(&pair.host).is_empty() && names(&third_service).is_empty());
    assert!(!fs::read_dir(&h.0).unwrap().any(|f| f.unwrap().file_name().to_string_lossy().ends_with(".part")));
}

#[test]
fn r725_legacy_config_invalid_local_png_or_wrong_compact_keep_game_ready(){
    let h=RoomDir::new();
    let g=RoomDir::new();
    let mut pair=Pair::new("vanilla");
    let mut host=h.input("Harbor",120,256);
    let mut guest=g.input("Scout",58,256);
    host["skin"]["png"]=json!(PNG);
    host["skin"]["hdCape"]=json!("../bad");
    fs::write(g.file(guest["skin"]["hdSkin"].as_str().unwrap()),b"bad signature").unwrap();
    guest["skin"]["hdCape"]=Value::Null;
    configure(&mut pair,host.clone(),guest.clone());
    pair.approve(false);
    for _ in 0..15 {pair.pump();std::thread::sleep(Duration::from_millis(12));}
    assert_eq!(packets(&pair),0);
    assert_eq!(names(&pair.guest),["Harbor"]);
    assert_eq!(names(&pair.host),["Scout"]);
    assert_eq!(pair.guest.state()["phase"],"ready");
    let fresh=h.input("Harbor",75,256);
    // Keep the compact texture stable, but opt the recipient out of HD.
    let mut legacy=guest;
    legacy.as_object_mut().unwrap().remove("hdDir");
    update(&mut pair.guest,legacy);
    host["skin"]["hdCape"]=fresh["skin"]["hdCape"].clone();
    update(&mut pair.host,host);
    for _ in 0..15 {pair.pump();std::thread::sleep(Duration::from_millis(12));}
    assert_eq!(packets(&pair),0);
    assert_eq!(names(&pair.guest),["Harbor"]);
}

#[test]
fn r725_parked_rooms_same_nick_distinct_outfits_and_tcp_survive_other_lobby_exit(){
    use crate::{shell,tray,Win32::UI::WindowsAndMessaging::WM_DESTROY};
    use std::net::UdpSocket;
    let a_host=RoomDir::new();
    let a_guest=RoomDir::new();
    let b_host=RoomDir::new();
    let b_guest=RoomDir::new();
    let first=a_host.input("Harbor",221,2048);
    let second=b_host.input("Harbor",222,2048);
    let _guard=shell::start();
    let receiver=UdpSocket::bind((Ipv4Addr::LOCALHOST,0)).unwrap();
    let mut a=Pair::at("vanilla",LOBBY);
    let mut b=Pair::at("neoforge",LOBBY+1);
    let (_,ca,wa)=simultaneous::join(&mut a,LOBBY,&receiver);
    let (_,cb,wb)=simultaneous::join(&mut b,LOBBY+1,&receiver);
    tray::hide(7,true);
    update(&mut a.guest,json!({"nick":"Scout","receive":true,"hdDir":a_guest.0}));
    update(&mut b.guest,json!({"nick":"Scout","receive":true,"hdDir":b_guest.0}));
    update(&mut a.host,first.clone());
    update(&mut b.host,second.clone());
    let start=Instant::now();
    loop {
        a.pump();
        b.pump();
        if packets(&a)>0 && packets(&b)>0 {break;}
        assert!(start.elapsed()<Duration::from_secs(8));
        std::thread::sleep(Duration::from_millis(5));
    }
    parked::exchange(&mut a,&ca,&wa,1);
    parked::exchange(&mut b,&cb,&wb,2);
    wait(&mut a,|p|has(&p.guest,&first));
    verify(&a_guest,&a_host,&first,221);
    assert!(!has(&a.guest,&second));
    a.host.request(Request::Leave).unwrap();
    a.pump();
    assert!(a.guest.room.is_none());
    wait(&mut b,|p|has(&p.guest,&second));
    assert!(!has(&b.guest,&first));
    verify(&b_guest,&b_host,&second,222);
    parked::exchange(&mut b,&cb,&wb,3);
    assert!(tray::is_parked());
    tray::event(7,WM_DESTROY,0,0);
}

#[test]
fn r725_receive_only_waits_for_late_hd_config_and_respects_opt_out() {
    let host_dir = RoomDir::new();
    let guest_dir = RoomDir::new();
    let mut pair = Pair::new("vanilla");
    let listener = json!({"nick":"Scout", "receive":true, "hdDir":guest_dir.0});
    let detailed = host_dir.input("Harbor", 67, 512);
    let mut compact = detailed.clone();
    let fields = compact["skin"].as_object_mut().unwrap();
    fields.remove("hdSkin");
    fields.remove("hdCape");
    configure(&mut pair, compact, listener.clone());
    pair.approve(false);
    assert_eq!(names(&pair.guest), ["Harbor"]);
    assert!(names(&pair.host).is_empty());
    assert_eq!(packets(&pair), 0);
    // The launcher stages the two PNGs on its own worker, then sends a
    // second IPC message containing the identical skin with HD hashes.
    update(&mut pair.host, detailed.clone());
    wait(&mut pair, |p| has(&p.guest, &detailed));
    verify(&guest_dir, &host_dir, &detailed, 67);
    assert!(names(&pair.host).is_empty());
    let before = packets(&pair);
    assert!(before > 96);
    let mut off = listener.clone();
    off["receive"] = json!(false);
    update(&mut pair.guest, off);
    pair.pump();
    assert!(names(&pair.guest).is_empty());
    let replacement = host_dir.input("Harbor", 83, 512);
    update(&mut pair.host, replacement.clone());
    for _ in 0..15 {
        pair.pump();
        std::thread::sleep(Duration::from_millis(12));
    }
    assert_eq!(packets(&pair), before);
    assert!(names(&pair.guest).is_empty());
    update(&mut pair.guest, listener);
    wait(&mut pair, |p| has(&p.guest, &replacement));
    verify(&guest_dir, &host_dir, &replacement, 83);
    assert!(!has(&pair.guest, &detailed));
}
