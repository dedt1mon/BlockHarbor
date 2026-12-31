//! A single private cache for all links in a room. Only the launcher supplies
//! the root. A digest on a network frame can never supply a path or publish
//! a file. The projection owns the directory and removes it on room teardown.
use bh_tunnel::{HdPair, HdStore, HdWriter};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::{mpsc::{sync_channel, SyncSender}, Arc, Mutex, OnceLock, Weak};
use std::time::{Duration, Instant, SystemTime};

const MIB: usize = 1024 * 1024;
const MAX_TEXTURE: usize = bh_skin::MAX_IMPORT;
const ROOM_BYTES: usize = 256 * MIB;
const MAX_RECORDS: usize = 160;
const MAX_INCOMING: usize = 2;
const RATE: usize = 3 * MIB;
const BURST: usize = 192 * 1024;

pub(super) fn valid(hash: &str) -> bool {
    hash.len() == 64 && hash.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn plain(m: &Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if m.file_attributes() & win_fs::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return false;
        }
    }
    !m.file_type().is_symlink()
}
fn directory(root: &Path) -> bool {
    root.is_absolute() && root.components().all(|c| !matches!(c, Component::ParentDir))
        && root.file_name().and_then(|n| n.to_str()).and_then(|n| n.strip_prefix("bh-room-hd-"))
            .is_some_and(|id| uuid::Uuid::try_parse(id).is_ok())
        && fs::symlink_metadata(root).is_ok_and(|m| m.is_dir() && plain(&m))
}
fn regular(path: &Path) -> Option<File> {
    let before=fs::symlink_metadata(path).ok()?;
    if !plain(&before) || !before.is_file() || before.len() > MAX_TEXTURE as u64 {return None;}
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use win_fs::Win32::Storage::FileSystem::*;
        options.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT).share_mode(FILE_SHARE_READ|FILE_SHARE_DELETE);
    }
    let file=options.open(path).ok()?;
    let m=file.metadata().ok()?;
    if !plain(&m) || !m.is_file() || m.len()!=before.len() {return None;}
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawHandle;
        use win_fs::Win32::Storage::FileSystem::{GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION};
        let mut info=std::mem::MaybeUninit::<BY_HANDLE_FILE_INFORMATION>::uninit();
        // SAFETY: the live file handle and output buffer last through the
        // synchronous call. The structure is read only after success.
        unsafe {
            if GetFileInformationByHandle(file.as_raw_handle(), info.as_mut_ptr()) == 0
                || info.assume_init().nNumberOfLinks != 1 {return None;}
        }
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if m.nlink()!=1 || m.dev()!=before.dev() || m.ino()!=before.ino() {return None;}
    }
    Some(file)
}

struct Ready {
    len: usize,
    compact: String,
    modified: SystemTime,
    used: Instant,
}
#[derive(Default)]
struct Index {
    ready: BTreeMap<String, Ready>,
    pinned: BTreeSet<String>,
    pending: BTreeMap<String, (usize, bool)>,
    refresh: Option<Instant>,
    tokens: Option<(Instant, usize)>,
    waiting: VecDeque<(u8, Instant)>,
}

impl Index {
    fn allow(&mut self, slot:u8, len: usize) -> bool {
        let now=Instant::now();
        // Channels tick in slot order. Give waiting slots the next token
        // before a fast first peer, and expire cancelled requests quickly.
        while self.waiting.front().is_some_and(|(_,at)|now.duration_since(*at)>Duration::from_millis(100)){
            self.waiting.pop_front();
        }
        if let Some((_,at))=self.waiting.iter_mut().find(|(id,_)|*id==slot){
            *at=now;
        } else {
            self.waiting.push_back((slot,now));
        }
        if self.waiting.front().is_none_or(|(id,_)| *id!=slot) {return false;}
        let (at, tokens)=self.tokens.get_or_insert((now,BURST));
        *tokens=(*tokens+(now.duration_since(*at).as_secs_f64()*RATE as f64) as usize).min(BURST);
        *at=now;
        if *tokens < len {return false;}
        self.waiting.pop_front();
        *tokens-=len;
        true
    }

    fn reserve(&mut self, root:&Path, hash: &str, len:usize, local:bool) -> bool {
        if self.ready.contains_key(hash) || self.pending.contains_key(hash)
            || self.pending.len() >= 6
            || !local && self.pending.values().filter(|(_,l)| !*l).count() >= MAX_INCOMING {return false;}
        let budget=if local { ROOM_BYTES+2*MAX_TEXTURE } else { ROOM_BYTES };
        let mut needed=len + self.pending.values().map(|(n,_)|n).sum::<usize>()
            + self.ready.values().map(|r| r.len).sum::<usize>();
        while needed > budget || self.ready.len()+self.pending.len()>=MAX_RECORDS {
            let victim=self.ready.iter()
                .filter(|(k,r)| !self.pinned.contains(*k) && r.used.elapsed()>=Duration::from_secs(1))
                .min_by_key(|(_,r)| r.used).map(|(k,_)| k.clone());
            let Some(victim)=victim else { return false; };
            let path=root.join(format!("{victim}.png"));
            if !directory(root) || fs::remove_file(path).is_err_and(|e|e.kind()!=std::io::ErrorKind::NotFound) {
                return false;
            }
            if let Some(old)=self.ready.remove(&victim) {needed-=old.len;}
        }
        self.pending.insert(hash.to_owned(),(len,local));
        true
    }
}

pub(super) struct Room {
    pub(super) root: PathBuf,
    links: Box<[OnceLock<Arc<Endpoint>>]>,
    index: Arc<Mutex<Index>>,
    jobs: SyncSender<Job>,
}

impl Room {
    pub(super) fn open(root: PathBuf) -> Option<Arc<Self>> {
        if !directory(&root) { return None; }
        let (jobs, worker)=sync_channel::<Job>(6);
        let links=(0..bh_tunnel::MAX_PLAYERS).map(|_|OnceLock::new()).collect();
        let room=Arc::new(Self{root,index:Arc::default(),jobs,links});
        // Only one PNG is decoded at a time, never on a Steam callback.
        std::thread::Builder::new().name("bh-room-textures".into()).spawn(move || {
            while let Ok(mut job)=worker.recv() {
                if job.index.strong_count()==0 {continue;}
                let Some(ready)=job.check() else {continue};
                let Some(index)=job.index.upgrade() else {continue};
                let Ok(mut index)=index.lock() else {continue};
                if !directory(&job.root) {continue;}
                if let Some(tmp)=job.temp.as_ref() {
                    let file=job.path();
                    if !matches!(file.try_exists(),Ok(false)) || fs::rename(tmp,file).is_err() {continue;}
                    job.temp=None;
                }
                index.ready.insert(job.hash.clone(),ready);
                index.pending.remove(&job.hash);
                job.index=Weak::new();
            }
        }).ok()?;
        Some(room)
    }

    pub(super) fn endpoint(self:&Arc<Self>,slot:u8)->Arc<dyn HdStore> {
        self.links[usize::from(slot)].get_or_init(||Arc::new(Endpoint{room:Arc::downgrade(self),slot})).clone()
    }

    fn existing(&self, hash:&str, local:bool) -> bool {
        if !valid(hash) || !directory(&self.root) {return true;}
        let file=self.root.join(format!("{hash}.png"));
        let meta=match fs::symlink_metadata(file) {
            Ok(m)=>m,
            Err(e)=>return e.kind()!=std::io::ErrorKind::NotFound,
        };
        if !plain(&meta)||!meta.is_file() || meta.len()==0 || meta.len()>MAX_TEXTURE as u64 {return true;}
        let len=meta.len() as usize;
        if self.index.lock().is_ok_and(|mut i|i.reserve(&self.root,hash,len,local)) {
            let _=self.jobs.try_send(Job::new(self,hash,len));
        }
        true
    }

    pub(super) fn local(&self, pair:&HdPair) {
        if let Ok(mut index)=self.index.lock(){
            index.refresh=None;
            index.pinned.extend(pair.skin.iter().chain(&pair.cape).cloned());
        }
        for hash in pair.skin.iter().chain(&pair.cape) {self.existing(hash,true);}
    }

    pub(super) fn retain<'a>(&self, mut pairs:impl Iterator<Item=&'a HdPair>) {
        let Some(local)=pairs.next() else{return};
        if let Ok(mut index)=self.index.lock() {
            if index.refresh.is_some_and(|t|t.elapsed()<Duration::from_millis(500)) {return;}
            index.refresh=Some(Instant::now());
            index.pinned.clear();
            for pair in std::iter::once(local).chain(pairs) {
                index.pinned.extend(pair.skin.iter().chain(&pair.cape).cloned());
            }
        }
        for hash in local.skin.iter().chain(&local.cape) {
            if self.index.lock().is_ok_and(|i| !i.ready.contains_key(hash) && !i.pending.contains_key(hash)) {
                self.existing(hash,true);
            }
        }
    }
}

struct Job {
    root:PathBuf,
    hash:String,
    compact:Option<String>,
    len:usize,
    temp:Option<PathBuf>,
    index:Weak<Mutex<Index>>,
}
impl Job {
    fn new(store:&Room,hash:&str,len:usize)->Self{
        Self{root:store.root.clone(),hash:hash.to_owned(),compact:None,len,temp:None,index:Arc::downgrade(&store.index)}
    }
    fn path(&self)->PathBuf{self.root.join(format!("{}.png",self.hash))}
    fn check(&self)->Option<Ready> {
        if !directory(&self.root) {return None;}
        let mut file=regular(&self.temp.clone().unwrap_or_else(||self.path()))?;
        let modified=file.metadata().ok()?.modified().ok()?;
        let mut bytes=Vec::with_capacity(self.len);
        (&mut file).take((self.len+1) as u64).read_to_end(&mut bytes).ok()?;
        if bytes.len()!=self.len || bh_skin::digest(&bytes)!=self.hash {return None;}
        // Require an already sanitized PNG and exact canonical downsample.
        // Ancillary metadata, APNG and implicit resampling are disallowed.
        let image=bh_skin::with_preview(&bytes).ok()?;
        if image.preview.as_deref()!=Some(&bytes[..]) {return None;}
        let compact=bh_skin::digest(&image.canonical);
        if self.compact.as_ref().is_some_and(|wanted| wanted!=&compact) {return None;}
        if file.metadata().ok()?.modified().ok()?!=modified {return None;}
        Some(Ready{len:self.len,compact,modified,used:Instant::now()})
    }
}
impl Drop for Job {
    fn drop(&mut self){
        if let Some(path)=self.temp.take().filter(|_| directory(&self.root)) {
            let _=fs::remove_file(path);
        }
        if let Some(index)=self.index.upgrade() {
            if let Ok(mut i)=index.lock(){ i.pending.remove(&self.hash); }
        }
    }
}

struct Writer {
    stream: Option<BufWriter<File>>,
    job: Option<Job>,
    remaining:usize,
    jobs:SyncSender<Job>,
}
impl HdWriter for Writer {
    fn write(&mut self,bytes:&[u8])->bool{
        if bytes.is_empty() || bytes.len()>self.remaining || bytes.len()>16*1024
            || !self.stream.as_mut().is_some_and(|f| f.write_all(bytes).is_ok()) {return false;}
        self.remaining-=bytes.len();
        true
    }
    fn finish(mut self:Box<Self>){
        if self.remaining!=0 || !self.stream.take().is_some_and(|mut file| file.flush().is_ok()) {return;}
        if let Some(job)=self.job.take(){ let _=self.jobs.try_send(job); }
    }
}

struct Endpoint {room:Weak<Room>,slot:u8}
impl HdStore for Endpoint {
    fn size(&self,hash:&str,compact:&str)->Option<usize>{
        self.room.upgrade()?.size(hash,compact)
    }
    fn read(&self,hash:&str,offset:usize,len:usize)->Option<Vec<u8>> {
        self.room.upgrade()?.read(self.slot,hash,offset,len)
    }
    fn begin(&self,hash:&str,compact:&str,size:usize)->Option<Box<dyn HdWriter>>{
        self.room.upgrade()?.begin(hash,compact,size)
    }
}

impl Room {
    fn size(&self,hash:&str,compact:&str)->Option<usize>{
        let mut index=self.index.lock().ok()?;
        let ready=index.ready.get_mut(hash)?;
        if ready.compact!=compact {return None;}
        ready.used=Instant::now();
        Some(ready.len)
    }
    fn read(&self,slot:u8,hash:&str,offset:usize,len:usize)->Option<Vec<u8>> {
        if len==0 || len>16*1024 {return None;}
        let (size,modified)={
            let mut index=self.index.lock().ok()?;
            if !index.allow(slot,len){return None;}
            let r=index.ready.get_mut(hash)?;
            if offset.checked_add(len)?>r.len {return None;}
            r.used=Instant::now();
            (r.len,r.modified)
        };
        if !directory(&self.root){return None;}
        let mut file=regular(&self.root.join(format!("{hash}.png")))?;
        let info=file.metadata().ok()?;
        if info.len()!=size as u64 || info.modified().ok()?!=modified {return None;}
        file.seek(SeekFrom::Start(offset as u64)).ok()?;
        let mut out=vec![0;len];
        file.read_exact(&mut out).ok()?;
        Some(out)
    }
    fn begin(&self,hash:&str,compact:&str,size:usize)->Option<Box<dyn HdWriter>>{
        if !valid(hash) || !valid(compact) || !(1..=MAX_TEXTURE).contains(&size) {return None;}
        {
            let index=self.index.lock().ok()?;
            if index.pending.contains_key(hash) || index.ready.contains_key(hash) {return None;}
        }
        if self.existing(hash,false) || !self.index.lock().ok()?.reserve(&self.root,hash,size,false){return None;}
        let mut job=Job::new(self,hash,size);
        job.compact=Some(compact.into());
        let path=self.root.join(format!("{}.part",uuid::Uuid::new_v4()));
        let mut options=OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let file=options.open(&path).ok()?;
        job.temp=Some(path);
        Some(Box::new(Writer{
            stream:Some(BufWriter::with_capacity(64*1024,file)),job:Some(job),
            remaining:size,jobs:self.jobs.clone(),
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    struct Sandbox(PathBuf);
    impl Sandbox {
        fn new()->Self{
            let path=std::env::temp_dir().join(format!("bh-room-hd-{}",uuid::Uuid::new_v4()));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Sandbox {
        fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}
    }

    #[test]
    fn r725_inflight_budget_dedup_writer_limits_partial_drop(){
        let dir=Sandbox::new();
        let cache=Room::open(dir.0.clone()).unwrap();
        let a=cache.endpoint(1);
        let b=cache.endpoint(2);
        let (first,second,third)=(bh_skin::digest(b"1"),bh_skin::digest(b"2"),bh_skin::digest(b"3"));
        assert!(a.begin(&first,&third,MAX_TEXTURE+1).is_none());
        assert!(a.begin(&first,&third,0).is_none());
        assert!(a.begin("../",&third,64).is_none());
        let mut writer=a.begin(&first,&third,MAX_TEXTURE).unwrap();
        assert!(writer.write(&[9;16*1024]));
        assert!(!writer.write(&[4;16*1024+1]));
        assert!(b.begin(&first,&third,MAX_TEXTURE).is_none());
        let other=b.begin(&second,&first,6).unwrap();
        assert!(a.begin(&third,&second,6).is_none());
        assert_eq!(fs::read_dir(&dir.0).unwrap().count(),2);
        drop(writer);
        drop(other);
        assert!(a.begin(&third,&second,6).is_some());
        assert_eq!(fs::read_dir(&dir.0).unwrap().count(),0);
    }

    #[test]
    fn r725_cache_root_and_links_refuse_redirection(){
        let dir=Sandbox::new();
        assert!(Room::open(dir.0.parent().unwrap().to_path_buf()).is_none());
        let cache=Room::open(dir.0.clone()).unwrap();
        let target=dir.0.join("file");
        fs::write(&target,b"unrelated").unwrap();
        let hash=bh_skin::digest(b"unrelated");
        let alias=dir.0.join(format!("{hash}.png"));
        fs::hard_link(&target,&alias).unwrap();
        assert!(regular(&alias).is_none());
        #[cfg(unix)]{
            fs::remove_file(&alias).unwrap();
            std::os::unix::fs::symlink(&target,&alias).unwrap();
            assert!(regular(&alias).is_none());
        }
        assert!(cache.begin(&hash,&hash,10).is_none());
        assert_eq!(fs::read(&target).unwrap(),b"unrelated");
    }

    #[test]
    fn r725_invalid_digest_or_invalid_png_never_becomes_visible(){
        let dir=Sandbox::new();
        let cache=Room::open(dir.0.clone()).unwrap();
        for bytes in [b"invalid".as_slice(), b"broken"] {
            let hash=bh_skin::digest(b"invalid");
            let mut writer=cache.begin(&hash,&hash,bytes.len()).unwrap();
            assert!(writer.write(bytes));
            writer.finish();
            let start=Instant::now();
            while !cache.index.lock().unwrap().pending.is_empty(){
                assert!(start.elapsed()<Duration::from_secs(3));
                std::thread::sleep(Duration::from_millis(3));
            }
            assert!(cache.size(&hash,&hash).is_none());
            assert!(cache.read(0,&hash,0,bytes.len()).is_none());
            assert_eq!(fs::read_dir(&dir.0).unwrap().count(),0);
        }
    }

    #[test]
    fn r725_room_budget_fairness_and_pinned_eviction(){
        let dir=Sandbox::new();
        let mut index=Index::default();
        for n in 0..8 {
            let key=bh_skin::digest(&[n]);
            index.pinned.insert(key.clone());
            index.ready.insert(key.clone(),Ready{
                len:MAX_TEXTURE,compact:key.clone(),modified:SystemTime::now(),used:Instant::now()-Duration::from_secs(5)
            });
            fs::write(dir.0.join(format!("{key}.png")),[n]).unwrap();
        }
        let next=bh_skin::digest(b"next");
        assert!(!index.reserve(&dir.0,&next,1,false));
        let old=bh_skin::digest(&[2]);
        index.pinned.remove(&old);
        assert!(index.reserve(&dir.0,&next,MAX_TEXTURE,false));
        assert!(!dir.0.join(format!("{old}.png")).exists());
        assert!(index.allow(1,BURST));
        assert!(!index.allow(2,BURST));
        index.tokens=Some((Instant::now(),BURST));
        assert!(!index.allow(1,BURST));
        assert!(index.allow(2,BURST));
    }
}
