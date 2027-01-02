//! A session-private, pull-only outfit picker. Nothing in this protocol can
//! import an image, supply an account, choose a path, or authorize sharing.
//! Every command refers to the previous, one-use snapshot. Previewing a
//! record is local. Only a separate apply goes through the normal skin path.
use super::{hd, render, Manager, Op, Player, Profile, ProfileKey, Projection, Result, Wardrobe};
use crate::manager::coop::chat::Lease;
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;

const INVALID: &str = "Гардероб изменился. Открой его снова.";
const LIMIT: u64 = 25_000;

pub(in crate::manager) fn menu_version(p: &Profile) -> bool {
    if !matches!(p.loader.as_str(), "vanilla" | "fabric" | "forge" | "neoforge") {
        return false;
    }
    let version = p.version.as_str();
    if matches!(version, "26.1" | "26.1.1" | "26.1.2" | "26.2" | "26.3" | "26.4" | "26.4.1") {
        return true;
    }
    // A named entry needs a known native button API as well as a renderer.
    let supported = p.loader == "vanilla" || matches!(version, "1.19.3" | "1.19.4")
        || version.starts_with("1.20") || version.starts_with("1.21");
    supported && include_str!("../coop/chat/wardrobe.tsv")
        .lines().any(|r| r.split_once('\t').is_some_and(|(v,_)| v == version))
}

#[derive(Default)]
struct Page {
    token: [u8; 16],
    id: Option<String>,
    index: usize,
    count: usize,
    revision: u64,
    preview: bool,
}

impl Page {
    fn accepts(&self, bytes: &[u8], rev: u64) -> bool {
        bytes.len() == 17 && self.revision != 0 && rev == self.revision
            && bytes[..16] == self.token
            && (matches!(bytes[16], 0..=3) || (bytes[16] == 4 && self.preview && self.id.is_some()))
    }

    fn cursor(&self, cmd: u8) -> Option<usize> {
        if self.count == 0 {return None;}
        match cmd {
            1 => Some(if self.index < self.count { self.index } else { 0 }),
            2 => Some(if self.index == 0 || self.index >= self.count { self.count-1 } else { self.index-1 }),
            3 => Some(if self.index >= self.count-1 { 0 } else { self.index+1 }),
            _ => None,
        }
    }

    fn publish(&mut self, w: &Wardrobe, dir: &Path, choice: Option<usize>, revision: u64, failed: bool) -> Result<()> {
        let (id, name, index, count, png, model, cape) = w.game_outfit(choice)?.ok_or(INVALID)?;
        let token = *uuid::Uuid::new_v4().as_bytes();
        let pixels = render::outfit_pixels(render::Texture {
            nick: &w.key.name, png:&png, model, cape:cape.as_deref(), hd_skin:None, hd_cape:None,
        })?;
        let mut bytes = b"BHW1".to_vec();
        bytes.extend_from_slice(&token);
        let pos = if index < count { index+1 } else { 0 };
        bytes.extend_from_slice(&u32::try_from(pos).map_err(|_| INVALID)?.to_be_bytes());
        bytes.extend_from_slice(&u32::try_from(count).map_err(|_| INVALID)?.to_be_bytes());
        bytes.push(if failed { 2 } else { u8::from(choice.is_some()) });
        bytes.push(u8::try_from(name.len()).map_err(|_| INVALID)?);
        bytes.extend_from_slice(name.as_bytes());
        bytes.extend_from_slice(&pixels);
        if bytes.len() > LIMIT as usize { return Err(INVALID.into()); }
        let path = dir.join("outfit");
        render::files::read(&path,LIMIT)?;
        crate::atomic_write(&path,&bytes)?;
        *self = Self { token, id, index, count, revision, preview: choice.is_some() };
        Ok(())
    }

    fn tick(&mut self, mgr:&Manager, account:&str, dir:&Path, secondary:Option<&Path>, vanilla:bool) -> Result<()> {
        let cmd = dir.join("outfit.pick");
        let rev = mgr.wardrobe_revision();
        let mut action = 0;
        if let Some(raw) = render::files::read(&cmd,17)? {
            std::fs::remove_file(&cmd).map_err(crate::disk)?;
            if self.accepts(&raw,rev) { action=raw[16]; }
        } else if rev == self.revision {
            return Ok(());
        }
        let failed = action == 4 && mgr.apply_skins(Op::Select {
            account:account.to_string(), id:self.id.clone(),
        }, Some(rev)).is_err();
        let _lock = mgr.wardrobe_lock();
        let w = mgr.wardrobe(Some(account))?;
        let latest = mgr.wardrobe_revision();
        if self.revision != latest {
            if let Some(root) = secondary {
                if vanilla {
                    if let Some((png, model)) = w.active()? {
                        let cape=w.cape()?;
                        let mut hd = hd::Details::selected(&w,&png,cape.as_deref(),false);
                        hd.target(model,true);
                        hd.solo();
                        render::legacy_skins(dir, &[render::Texture{
                            nick:&w.key.name,png:&png,model,cape:cape.as_deref(),
                            hd_skin:hd.get(0),hd_cape:hd.get(1),
                        }])?;
                    } else { render::legacy_skins(dir,&[])?; }
                } else if render::provisioned(root) {
                    Projection::solo(&w,root)?;
                }
            }
        }
        let choice = if rev == latest {self.cursor(action)} else {None};
        if let Some(index) = choice {
            if self.publish(&w,dir,Some(index),latest,false).is_ok() {return Ok(());}
        }
        self.publish(&w,dir,None,latest,failed || choice.is_some())
    }
}

impl Manager {
    pub fn wardrobe_revision(&self) -> u64 { self.outfit_revision.load(Ordering::Acquire) }

    pub(in crate::manager) fn start_outfits(self:&Arc<Self>, p:&Profile, player:&Player, lease:Option<&Lease>, private:Option<PathBuf>) {
        if !menu_version(p) || !bh_skin::valid_nick(&player.nickname) {return;}
        let Some(channel)=lease.and_then(Lease::outfit_channel) else {return;};
        let owner=Arc::downgrade(self);
        let account=ProfileKey::local(player).account;
        let vanilla=p.loader=="vanilla";
        let _=std::thread::Builder::new().name("bh-outfit".into()).spawn(move || {
            let mut page=Page::default();
            loop {
                // Both leases are released before sleeping. Closing this JVM
                // invalidates its channel independently of all other windows.
                {
                    let (Some(mgr),Some(ch))=(owner.upgrade(),channel.upgrade()) else {return;};
                    if page.tick(&mgr,&account,ch.dir(),private.as_deref(),vanilla).is_err() {
                        let _=std::fs::remove_file(ch.dir().join("outfit"));
                        break;
                    }
                }
                std::thread::sleep(Duration::from_millis(85));
            }
        });
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn one_use_preview_is_bound_to_session_and_revision() {
        let mut page=Page{token:[7;16], revision:9, count:3, index:usize::MAX, ..Default::default()};
        let mut raw=vec![7u8;16]; raw.push(1);
        assert!(page.accepts(&raw,9));
        assert_eq!(page.cursor(1),Some(0));
        assert_eq!(page.cursor(2),Some(2));
        assert_eq!(page.cursor(3),Some(0));
        raw[16]=4;
        assert!(!page.accepts(&raw,9));
        page.id=Some("pinned".into());
        page.preview=true;
        assert!(page.accepts(&raw,9));
        assert!(!page.accepts(&raw,10));
        raw[0]=1;
        assert!(!page.accepts(&raw,9));
        assert!(!page.accepts(&raw[..9],9));
        page.count=0;
        assert_eq!(page.cursor(1),None);
    }

    #[test]
    fn only_a_current_preview_applies_and_other_windows_refresh() {
        let data = tempfile::tempdir().unwrap();
        let mgr = Manager::open(data.path().join("BlockHarbor-4")).unwrap();
        mgr.preferences("HarborFox".into(), 2048).unwrap();
        let account = mgr.wardrobe(None).unwrap().key.account;
        let mut ids = Vec::new();
        for seed in [42u8, 151] {
            let mut raw = vec![];
            let mut enc = png::Encoder::new(&mut raw, 64, 64);
            enc.set_color(png::ColorType::Rgba);
            enc.set_depth(png::BitDepth::Eight);
            enc.write_header().unwrap().write_image_data(&[seed,157,191,255].repeat(4096)).unwrap();
            let record = mgr.skins(Op::Add {
                account:account.clone(), name:format!("Look {seed}"), model:bh_skin::Model::Slim,
                png:base64::Engine::encode(&super::super::STANDARD,raw)
            }).unwrap();
            let item = record["items"].as_array().unwrap().iter()
                .find(|it| it["name"]==format!("Look {seed}")).unwrap();
            ids.push(item["id"].as_str().unwrap().to_string());
        }
        mgr.skins(Op::Select { account:account.clone(), id:Some(ids[0].clone()) }).unwrap();
        let mut a=Page::default();
        let mut b=Page::default();
        let left=tempfile::tempdir().unwrap();
        let right=tempfile::tempdir().unwrap();
        let tick=|page:&mut Page,dir:&Path,cmd:Option<u8>| {
            if let Some(action)=cmd {
                let mut bytes=page.token.to_vec();
                bytes.push(action);
                std::fs::write(dir.join("outfit.pick"),bytes).unwrap();
            }
            page.tick(&mgr,&account,dir,None,true).unwrap();
            let data=std::fs::read(dir.join("outfit")).unwrap();
            assert!(data.starts_with(b"BHW1") && data.len()<25_000);
            assert_eq!(data[4..20],page.token);
        };
        tick(&mut a,left.path(),None);
        tick(&mut b,right.path(),None);
        assert_ne!(a.token,b.token);
        tick(&mut a,left.path(),Some(3));
        assert_eq!(a.id.as_ref(),Some(&ids[1]));
        assert_eq!(mgr.skins(Op::Status{}).unwrap()["active"],ids[0]);
        tick(&mut b,right.path(),Some(1));
        tick(&mut a,left.path(),Some(4));
        // A delayed apply from the other window must not undo the fresh choice.
        tick(&mut b,right.path(),Some(4));
        assert!(!b.preview);
        assert_eq!(b.id.as_ref(),Some(&ids[1]));
        let state=mgr.skins(Op::Status{}).unwrap();
        assert_eq!(state["active"],ids[1]);
        assert_eq!(state["wardrobeRevision"],mgr.wardrobe_revision());
    }
}
