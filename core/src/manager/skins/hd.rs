//! Private data between this launcher and its paired Steam helper. No remote
//! path is accepted. A worker validates optional detail outside the bridge
//! lock; the current snapshot alone decides which completed work is visible.
use super::{io, render, Model, Wardrobe};
use bh_skin::{digest, with_preview, MAX_IMPORT};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{mpsc, Arc};
use tempfile::TempDir;
use uuid::Uuid;

const RETAINED: usize = 80 * 1024 * 1024;
type Bytes = Arc<render::Prepared>;

#[derive(Clone, Hash, Eq, PartialEq)]
pub(super) struct Key {
    id: String,
    compact: String,
    // Only a local wardrobe lookup ever produces Some. A remote digest
    // cannot cause a wardrobe read or be published as a local offer.
    source: Option<PathBuf>,
    send: bool,
    slim: Option<bool>,
    widget: bool,
}
impl Key {
    pub fn remote(value: &Value, compact: &str) -> Option<Self> {
        let id = value.as_str()?;
        if id.len() != 64 || !id.bytes().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()) {
            return None;
        }
        Some(Self {id:id.into(),compact:compact.into(),source:None,send:false,slim:None,widget:false})
    }
    fn local(file: PathBuf, compact: &[u8], send: bool) -> Option<Self> {
        let (id, _) = io::detail_info(&file).ok()??;
        Some(Self {id,compact:digest(compact),source:Some(file),send,slim:None,widget:false})
    }
    fn load(&self, dir: Option<&Path>) -> Option<Bytes> {
        let data = if let Some(file)=&self.source {
            io::read_detail(file).ok()?
        } else {
            io::read(&dir?.join(format!("{}.png", self.id)), MAX_IMPORT).ok()?
        };
        if digest(&data) != self.id { return None }
        let decoded=with_preview(&data).ok()?;
        if digest(&decoded.canonical) != self.compact || decoded.preview.as_deref()!=Some(&data[..]) {
            return None;
        }
        let model=self.slim.map(|slim| if slim {Model::Slim} else {Model::Classic});
        let compact=decoded.canonical;
        drop(decoded.preview);
        if self.send {
            let dir=dir?;
            let path=dir.join(format!("{}.png", self.id));
            crate::ensure_real(&path).ok()?;
            let mut placed=false;
            if !path.try_exists().ok()? {
                let mut file=tempfile::NamedTempFile::new_in(dir).ok()?;
                file.write_all(&data).ok()?;
                file.flush().ok()?;
                placed=file.persist_noclobber(&path).is_ok();
            }
            if !placed && io::read(&path,MAX_IMPORT).ok()? != data {return None}
        }
        render::prewarm(&data,&compact,model,self.widget).map(Arc::new)
    }
}
#[derive(Default)]
pub(super) struct Details {
    pub keys:[Option<Key>;2],
    images:[Option<Bytes>;2],
}
impl Details {
    pub fn remote(keys: [Option<Key>; 2]) -> Self { Self { keys, ..Self::default() } }
    pub fn selected(w:&Wardrobe, png:&[u8], cape:Option<&[u8]>,send:bool) -> Self {
        let (skin, back)=w.detail_sources();
        let keys=[skin.and_then(|path|Key::local(path,png,send)),cape.and_then(|b|Key::local(back,b,send))];
        Self {keys,..Self::default()}
    }
    pub fn target(&mut self, model:Model, widget:bool) {
        for (i,key) in self.keys.iter_mut().enumerate() {
            if let Some(key)=key {
                key.slim=(i==0).then_some(model==Model::Slim);
                key.widget=widget;
            }
        }
    }
    pub fn solo(&mut self) {
        self.images=std::array::from_fn(|i|self.keys[i].as_ref()?.load(None));
    }
    pub fn get(&self, i:usize) -> Option<&render::Prepared> {
        self.images[i].as_deref()
    }
    pub fn id(&self, i:usize)->&str {
        self.keys[i].as_ref().filter(|_|self.images[i].is_some()).map(|k|k.id.as_str()).unwrap_or("")
    }
}

type Batch=Vec<(Key,Option<Bytes>)>;
pub(super) struct Room {
    dir:Arc<TempDir>,
    cache:HashMap<Key,Option<Bytes>>,
    task:Option<mpsc::Receiver<Batch>>,
    config:Value,
    changed:bool,
}
impl Room {
    pub fn open() -> Option<Self> {
        let name=format!("bh-room-hd-{}",Uuid::new_v4());
        let dir=tempfile::Builder::new().prefix(&name).rand_bytes(0).tempdir().ok()?;
        if !dir.path().is_absolute() || dir.path().to_str().is_none() {return None}
        crate::ensure_real(dir.path()).ok()?;
        Some(Self {dir:Arc::new(dir),cache:HashMap::new(),task:None,config:Value::Null,changed:false})
    }
    pub fn configure(&mut self,mut cfg:Value) -> Value {
        cfg["hdDir"]=json!(self.dir.path());
        self.config=cfg.clone();
        self.changed=false;
        cfg
    }
    pub fn take_update(&mut self) -> Option<Value> {
        std::mem::take(&mut self.changed).then(||self.config.clone())
    }
    pub fn refresh<'a>(&mut self, own:Option<&mut Details>, others:impl Iterator<Item=&'a mut Details>) {
        if let Some(task)=self.task.take() {
            match task.try_recv() {
                Ok(items)=> self.cache.extend(items),
                Err(mpsc::TryRecvError::Empty)=>self.task=Some(task),
                Err(mpsc::TryRecvError::Disconnected)=>{}
            }
        }
        let mut wanted=HashSet::new();
        let mut queue=vec![];
        let mut remaining=RETAINED;
        let mut overflow=HashSet::new();
        let mut visit=|item:&mut Details| {
            for i in 0..2 {
                let Some(key)=item.keys[i].as_ref() else {continue};
                item.images[i]=None;
                let first=wanted.insert(key.clone());
                if let Some(hit)=self.cache.get(key) {
                    if let Some(raw)=hit {
                        if overflow.contains(key) { continue }
                        if first {
                            if raw.len()>remaining {overflow.insert(key.clone());continue}
                            remaining-=raw.len();
                        }
                        item.images[i]=Some(raw.clone());
                    }
                } else if first && queue.len()<2 {
                    queue.push(key.clone());
                }
            }
        };
        if let Some(outfit)=own {
            visit(outfit);
            if self.config["skin"].is_object() {
                for (i,key) in ["hdSkin","hdCape"].iter().enumerate() {
                    let id=outfit.id(i);
                    if !id.is_empty() && outfit.keys[i].as_ref().is_some_and(|k| k.send) && self.config["skin"][*key]!=id {
                        self.config["skin"][*key]=json!(id);
                        self.changed=true;
                    }
                }
            }
        }
        for item in others {visit(item)}
        self.cache.retain(|key,_|wanted.contains(key));
        // At capacity keep the compact texture. Do not retry a rejected
        // image on every status event while the roster remains unchanged.
        for key in overflow { self.cache.insert(key,None); }
        if self.task.is_none() && !queue.is_empty() {
            let (tx,rx)=mpsc::sync_channel(1);
            let dir=self.dir.clone();
            let worker=std::thread::Builder::new().name("room-textures".into()).spawn(move||{
                let mut results=vec![];
                for key in queue {
                    let data=key.load(Some(dir.path()));
                    results.push((key,data));
                }
                let _=tx.send(results);
            });
            if worker.is_ok(){self.task=Some(rx)}
        }
    }
}
