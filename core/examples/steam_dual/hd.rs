//! Synthetic 512 px outfits for the two-PC diagnostics. Each room uses
//! different unsampled texels. The same compact PNG must work on its own.
use super::{appearance, io_err, Result, INVALID};
use serde_json::{json, Value};
use std::io::Cursor;
use tempfile::TempDir;

pub(super) struct Check {
    dir: TempDir,
    mine: Value,
    expected: [String; 2],
}

fn fixture(host: bool, cloak: bool, room: u8) -> Result<Vec<u8>> {
    let source = appearance::outfit(host, true);
    let key = if cloak { "cape" } else { "png" };
    let compact = bh_skin::normalize_base64(source["skin"][key].as_str().ok_or(INVALID)?)?;
    let mut reader = png::Decoder::new(Cursor::new(&compact)).read_info().map_err(|_| INVALID)?;
    let mut small = vec![0; reader.output_buffer_size().ok_or(INVALID)?];
    let frame = reader.next_frame(&mut small).map_err(|_| INVALID)?;
    if frame.color_type != png::ColorType::Rgba || frame.width != 64 { return Err(INVALID.into()); }
    let h = frame.height as usize * 8;
    let mut pixels = Vec::with_capacity(h * 512 * 4);
    for y in 0..h {
        for x in 0..512 {
            let at = (y / 8 * 64 + x / 8) * 4;
            if x % 8 == 1 && y % 8 == 1 {
                pixels.extend_from_slice(&[room, if host { 243 } else { 77 }, if cloak { 33 } else { 200 }, 255]);
            } else {
                pixels.extend_from_slice(&small[at..at + 4]);
            }
        }
    }
    let mut out = vec![];
    let mut enc = png::Encoder::new(&mut out, 512, h as u32);
    enc.set_color(png::ColorType::Rgba);
    enc.set_depth(png::BitDepth::Eight);
    enc.set_compression(png::Compression::NoCompression);
    let mut w = enc.write_header().map_err(|_| INVALID)?;
    w.write_image_data(&pixels).map_err(|_| INVALID)?;
    w.finish().map_err(|_| INVALID)?;
    if bh_skin::import(&out)? != compact { return Err(INVALID.into()); }
    Ok(out)
}

impl Check {
    pub fn new(host: bool, room: u8) -> Result<Self> {
        let name = format!("bh-room-hd-{}", uuid::Uuid::new_v4());
        let dir = tempfile::Builder::new().prefix(&name).rand_bytes(0).tempdir().map_err(io_err)?;
        let mut mine = appearance::outfit(host, true);
        let mut expected = [String::new(), String::new()];
        for (i,key) in ["hdSkin","hdCape"].iter().enumerate() {
            let data = fixture(host, i == 1, room)?;
            let id = bh_skin::digest(&data);
            std::fs::write(dir.path().join(format!("{id}.png")),data).map_err(io_err)?;
            mine["skin"][*key] = json!(id);
            expected[i] = bh_skin::digest(&fixture(!host, i == 1, room)?);
        }
        mine["hdDir"] = json!(dir.path());
        Ok(Self {dir,mine,expected})
    }

    pub fn config(&self, active: bool) -> Value {
        let mut result = self.mine.clone();
        if !active { result["skin"] = Value::Null; }
        result
    }

    pub fn matches(&self, state:&Value, remote_host:bool, equipped:bool) -> bool {
        if !appearance::matches(state, remote_host, equipped) {return false;}
        if !equipped {return true;}
        let peer = &state["skins"]["peers"][0];
        ["hdSkin","hdCape"].iter().zip(&self.expected).all(|(key,id)| {
            peer[*key] == id.as_str() && std::fs::read(self.dir.path().join(format!("{id}.png")))
                .is_ok_and(|bytes| bh_skin::digest(&bytes) == *id)
        })
    }
}

#[test]
fn hd_pair_requires_both_files_and_the_right_room_even_when_compacts_match() {
    let one = Check::new(true, 1).unwrap();
    let other = Check::new(false, 1).unwrap();
    let second = Check::new(true, 2).unwrap();
    let mut peer = other.config(true)["skin"].clone();
    peer["nick"] = other.mine["nick"].clone();
    for (name, hash) in [("png","hash"),("cape","capeHash")] {
        use base64::{engine::general_purpose::STANDARD,Engine};
        let bytes = bh_skin::normalize_base64(peer[name].as_str().unwrap()).unwrap();
        peer[hash] = json!(bh_skin::digest(&bytes));
        peer[name] = json!(STANDARD.encode(bytes));
    }
    let state = json!({"skins":{"supported":true,"peers":[peer]}});
    assert!(!one.matches(&state,false,true));
    for id in &one.expected {
        let name = format!("{id}.png");
        std::fs::copy(other.dir.path().join(&name),one.dir.path().join(&name)).unwrap();
        std::fs::copy(other.dir.path().join(&name),second.dir.path().join(&name)).unwrap();
    }
    assert!(one.matches(&state,false,true));
    assert!(!second.matches(&state,false,true));
    assert!(one.config(false)["skin"].is_null());
}
