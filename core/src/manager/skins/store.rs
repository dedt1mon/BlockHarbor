//! The index is the commit point. File names are random IDs. Neither the
//! chosen nickname nor an incoming texture can determine a filesystem path.
use super::{io, Model, ProfileKey, Result, Value, MAX_ITEMS};
use crate::{atomic_write, disk, ensure_real, profiles::one_link};
use base64::{engine::general_purpose::STANDARD, Engine};
use bh_skin::{digest, legacy, normalize, MAX_BYTES};
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::{
    collections::HashSet,
    fs,
    path::{Path, PathBuf},
    time::SystemTime,
};

const INDEX:&str="Не удалось проверить индекс гардероба. Сохрани резервную копию папки skins перед восстановлением.";
const NONE: &str = "Скин больше не найден. Открой гардероб заново.";
const DAMAGED: &str = "Файл скина изменён или повреждён. Добавь его заново.";
pub(super) const CAPE_FORMAT: &str =
    "Для плаща выбери PNG, BMP или TGA до 32 МиБ. Подходит формат 2:1 шириной 16–2048 пикселей или 22×17 с целым масштабом до 32×.";
const CAPE_READ: &str = "Не удалось прочитать плащ. Выбери другой PNG, BMP или TGA.";
const NO_CAPE: &[u8] = b"none";
fn valid_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}
fn printable(c: char) -> bool {
    !c.is_control()
        && !matches!(c,'/'|'\\'|'\u{061c}'|'\u{200b}'..='\u{200f}'|'\u{2028}'..='\u{202e}'|'\u{2060}'..='\u{206f}'|'\u{feff}')
}
pub(super) fn suggestion(s: &str) -> String {
    let mut name = s
        .chars()
        .filter(|c| printable(*c))
        .take(48)
        .collect::<String>()
        .trim()
        .to_owned();
    if name.is_empty() {
        name = "Скин".into();
    }
    name
}
fn checked(s: &str) -> Result<String> {
    let s = s.trim();
    if s.is_empty() || s.chars().count() > 48 || !s.chars().all(printable) {
        return Err(
            "Для названия выбери от 1 до 48 символов без слешей и управляющих знаков.".into(),
        );
    }
    Ok(s.into())
}
// The v1 index is also consumed by earlier Development builds, which reject
// unknown fields. Reserve timestamp zero for the current player texture that
// hasn't yet been saved to the wardrobe. A normal entry has a creation date.
// Old builds still see a usable, editable skin if the launcher is rolled back.
const CURRENT: u64 = 0;
const INLINE_PREVIEW: usize = 2 * 1024 * 1024;
fn timestamp() -> u64 {
    (SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64)
        .max(1)
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Item {
    id: String,
    name: String,
    hash: String,
    pub model: Model,
    created: u64,
}
#[derive(Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Index {
    active: Option<String>,
    // Round-trip v1 fields for older builds. These no longer control a room.
    consent: bool,
    send: bool,
    receive: bool,
    items: Vec<Item>,
}
pub(in crate::manager) struct Wardrobe {
    pub key: ProfileKey,
    data: PathBuf,
    dir: PathBuf,
    index: Index,
    // Transient. Loading a local profile never prepares a network payload.
    room_exchange: bool,
}
fn check_model(model: Model, png: &[u8]) -> Result<()> {
    if legacy(png) && model == Model::Slim {
        return Err("Для скина 64×32 доступна только классическая модель.".into());
    }
    Ok(())
}
impl Wardrobe {
    pub fn load(data: &Path, key: ProfileKey) -> Result<Self> {
        let dir = data.join("skins").join(&key.account);
        let path = dir.join("index-v1.json");
        ensure_real(&path)?;
        let index: Index = if path.try_exists().map_err(disk)? {
            serde_json::from_slice(&io::read(&path, 4 * 1024 * 1024)?).map_err(|_| INDEX)?
        } else {
            Index::default()
        };
        let mut ids = HashSet::new();
        if index.items.len() > MAX_ITEMS || (index.send || index.receive) && !index.consent {
            return Err(INDEX.into());
        }
        for item in &index.items {
            if !valid_id(&item.id)
                || !ids.insert(&item.id)
                || item.hash.len() != 64
                || !item.hash.bytes().all(|b| b.is_ascii_hexdigit())
                || checked(&item.name)? != item.name
            {
                return Err(INDEX.into());
            }
        }
        if index.active.as_ref().is_some_and(|id| !ids.contains(id)) {
            return Err(INDEX.into());
        }
        Ok(Self {
            key,
            data: data.to_owned(),
            dir,
            index,
            room_exchange: false,
        })
    }
    fn commit(&self) -> Result<()> {
        let path = self.dir.join("index-v1.json");
        ensure_real(&path)?;
        if path.try_exists().map_err(disk)? {
            let meta = fs::symlink_metadata(&path).map_err(disk)?;
            if !meta.is_file() || !one_link(&path, &meta) {
                return Err(INDEX.into());
            }
        }
        atomic_write(&path, &serde_json::to_vec(&self.index).map_err(|_| INDEX)?)
    }
    fn file(&self, id: &str) -> PathBuf {
        self.dir.join(format!("{id}.png"))
    }
    fn item(&self, id: &str) -> Result<&Item> {
        self.index
            .items
            .iter()
            .find(|i| i.id == id)
            .ok_or_else(|| NONE.into())
    }
    pub fn bytes(&self, id: &str) -> Result<(Vec<u8>, Model)> {
        let item = self.item(id)?;
        let bytes = io::read(&self.file(&item.id), MAX_BYTES)?;
        if digest(&bytes) != item.hash || normalize(&bytes).map_err(|_| DAMAGED)? != bytes {
            return Err(DAMAGED.into());
        }
        check_model(item.model, &bytes)?;
        Ok((bytes, item.model))
    }
    pub(super) fn is_default(&self) -> bool {
        self.index.active.is_none()
    }
    // Keep D1/D2's strict v1 index and the actual wardrobe unchanged. The
    // preference belongs to the local player and never to a Microsoft account.
    fn default_model(&self) -> Model {
        if io::read(&self.dir.join("default-model-v1"), 16).is_ok_and(|v| v == b"slim") {
            Model::Slim
        } else {
            Model::Classic
        }
    }
    pub(super) fn set_default_model(&self, model: Model) -> Result<()> {
        if !self.is_default() {
            return Err(super::STALE.into());
        }
        let path = self.dir.join("default-model-v1");
        if let Some(old) = super::render::files::read(&path, 16)? {
            if old != b"classic" && old != b"slim" {
                return Err(INDEX.into());
            }
        }
        atomic_write(&path, if model == Model::Slim { b"slim" } else { b"classic" })
    }
    pub fn active(&self) -> Result<Option<(Vec<u8>, Model)>> {
        if self.is_default() {
            let model = self.default_model();
            return Ok(super::defaults::cached(&self.data, model).map(|bytes| (bytes, model)));
        }
        self.index
            .active
            .as_deref()
            .map(|id| self.bytes(id))
            .transpose()
    }
    // Separate single-file slot so an older Development build can read the
    // same v1 index. Only the worn outfit is shared in a room.
    pub(super) fn cape(&self) -> Result<Option<Vec<u8>>> {
        let path = self.dir.join("cape-v1.png");
        let Some(png) = super::render::files::read(&path, MAX_BYTES as u64)? else {
            return Ok(None);
        };
        if !legacy(&png) || normalize(&png).as_deref() != Ok(png.as_slice()) {
            return Err(CAPE_READ.into());
        }
        Ok(Some(png))
    }

    pub(super) fn set_cape(&self, data: Option<&[u8]>) -> Result<()> {
        let path = self.dir.join("cape-v1.png");
        ensure_real(&path)?;
        let exists = path.try_exists().map_err(disk)?;
        if exists {
            let meta = fs::symlink_metadata(&path).map_err(disk)?;
            if !meta.is_file() || !one_link(&path, &meta) {
                return Err(CAPE_READ.into());
            }
        }
        match data {
            Some(png) if legacy(png) && normalize(png).as_deref() == Ok(png) => {
                atomic_write(&path, png)
            }
            Some(_) => Err(CAPE_FORMAT.into()),
            None if exists => fs::remove_file(path).map_err(disk),
            None => Ok(()),
        }
    }
    // Originals never become textures, UI payloads or network offers. Only
    // locally imported bytes that differ from both published PNGs need this.
    fn optional_blob(path: &Path) -> Result<Option<Vec<u8>>> {
        ensure_real(path)?;
        if path.try_exists().map_err(disk)? {
            io::read_detail(path).map(Some)
        } else {
            Ok(None)
        }
    }

    // Stage both sidecars under the wardrobe lock. The 64px slot commits
    // last. A failed operation puts back the previous appearance intact.
    pub(super) fn replace_cape(&self, imported: Option<&bh_skin::Imported>) -> Result<Option<&'static str>> {
        use crate::mods::journal::move_new;
        let path = self.dir.join("cape-v1.png");
        let Some(imported) = imported else {
            self.set_cape(None)?;
            return Ok(Self::remove_detail(&path).err().map(|_| CAPE_READ));
        };
        if !legacy(&imported.canonical) {
            return Err(CAPE_FORMAT.into());
        }
        fs::create_dir_all(&self.dir).map_err(disk)?;
        let mut backups = Vec::new();
        let mut written = Vec::new();
        let replace = (|| {
            for (ext, bytes) in [
                ("bhpreview", &imported.preview),
                ("bhsource", &imported.original),
            ] {
                let target = path.with_extension(ext);
                if Self::optional_blob(&target)?.is_some() {
                    let temp = self.dir.join(format!(".cape-{}.part", uuid::Uuid::new_v4().simple()));
                    move_new(&target, &temp).map_err(disk)?;
                    backups.push((temp, target.clone()));
                }
                if let Some(raw) = bytes {
                    io::write_detail(&target, raw)?;
                    written.push(target);
                }
            }
            self.set_cape(Some(&imported.canonical))
        })();
        if let Err(error) = replace {
            for target in written {
                io::read_detail(&target)?;
                fs::remove_file(target).map_err(disk)?;
            }
            for (temp, target) in backups {
                move_new(&temp, &target).map_err(disk)?;
            }
            return Err(error);
        }
        let mut warning = None;
        for (temp, _) in backups {
            if fs::remove_file(temp).is_err() { warning = Some(CAPE_READ); }
        }
        Ok(warning)
    }
    // Called under the wardrobe lock. The v1 cape and skin index are separate
    // files. Retain the cape until the new selection has been committed so an
    // index write error can restore it without allocating more disk space.
    pub(super) fn reset_appearance(&mut self) -> Result<Option<&'static str>> {
        use crate::mods::journal::move_new;
        let Some(cape) = self.cape()? else {
            self.select(None)?;
            return Ok(None);
        };
        let path = self.dir.join("cape-v1.png");
        let staged = self
            .dir
            .join(format!(".cape-{}.part", uuid::Uuid::new_v4().simple()));
        move_new(&path, &staged).map_err(disk)?;
        if let Err(error) = self.select(None) {
            ensure_real(&path)?;
            move_new(&staged, &path).map_err(disk)?;
            return Err(error);
        }
        // The two slots are now empty. Report cleanup failures as warnings,
        // since a stale local preview must never prevent revocation in a room.
        let owned = super::render::files::read(&staged, MAX_BYTES as u64)
            .is_ok_and(|bytes| bytes.as_ref() == Some(&cape));
        let cleaned = owned && fs::remove_file(&staged).is_ok();
        if Self::remove_detail(&path).is_err() || !cleaned {
            return Ok(Some(
                "Внешность сброшена. Не удалось очистить временный файл плаща.",
            ));
        }
        Ok(None)
    }
    // Only the transient wardrobe bound by room creation or a live bridge
    // can stage an outfit. Historical switches stay on disk for rollback.
    pub(super) fn may_share(&self) -> bool {
        self.in_room() && bh_skin::valid_nick(&self.key.name)
    }
    pub(super) fn exchange_in_room(&mut self) {
        self.room_exchange = true;
    }
    pub(super) fn in_room(&self) -> bool {
        self.room_exchange
    }
    pub fn sharing(&self) -> Value {
        let skin = if self.may_share() {
            self.active().ok().flatten().map(|(bytes, model)| {
                let mut value = json!({"png":STANDARD.encode(bytes),"model":model});
                if let Ok(Some(cape)) = self.cape() {
                    value["cape"] = json!(STANDARD.encode(cape));
                }
                value
            })
        } else {
            None
        };
        let nick = if self.may_share() { self.key.name.as_str() } else { "" };
        json!({"nick":nick,"receive":self.in_room(),"skin":skin})
    }
    pub(super) fn detail_sources(&self) -> (Option<PathBuf>, PathBuf) {
        (self.index.active.as_ref().map(|id|self.file(id).with_extension("bhpreview")),
            self.dir.join("cape-v1.bhpreview"))
    }
    // Local detail files are optional. Compact imports and exports remain independent.
    // A stale, mismatched or altered preview cannot replace the owned texture.
    fn detail_bytes(path: &Path, canonical: &[u8]) -> Option<Vec<u8>> {
        let path = path.with_extension("bhpreview");
        let data = io::read_detail(&path).ok()?;
        let imported = bh_skin::with_preview(&data).ok()?;
        (imported.canonical == canonical).then_some(imported.preview).flatten()
    }
    pub(super) fn export_texture(&self, id: &str) -> Result<Vec<u8>> {
        let (png, _) = self.bytes(id)?;
        Ok(Self::detail_bytes(&self.file(id), &png).unwrap_or(png))
    }
    pub(super) fn portrait(&self, id: &str) -> Result<Value> {
        // bytes() requires an indexed item, checks the digest and validates
        // the model before we ever derive the optional preview path.
        let (png, _) = self.bytes(id)?;
        Ok(Self::detail_bytes(&self.file(id), &png)
            .map(|bytes| Value::String(STANDARD.encode(bytes)))
            .unwrap_or(Value::Null))
    }
    pub(super) fn cape_preview(&self, detail_id: &str) -> Result<Value> {
        let Some(png) = self.cape()? else { return Ok(Value::Null) };
        let path = self.dir.join("cape-v1.png");
        let Some((id,_)) = io::detail_info(&path.with_extension("bhpreview")).ok().flatten() else {
            return Ok(Value::Null);
        };
        if id != detail_id {
            return Ok(Value::Null);
        }
        Ok(Self::detail_bytes(&path, &png)
            .filter(|hd| digest(hd) == id)
            .map(|hd| Value::String(STANDARD.encode(hd)))
            .unwrap_or(Value::Null))
    }
    fn remove_detail(path: &Path) -> Result<()> {
        for ext in ["bhpreview", "bhsource"] {
            let target = path.with_extension(ext);
            if Self::optional_blob(&target)?.is_some() {
                fs::remove_file(target).map_err(disk)?;
            }
        }
        Ok(())
    }
    // Status stays bounded even with large skins. Only attach small,
    // active images eagerly. Cards and larger active textures fetch by ID.
    fn show_detail(path: &Path, png: &[u8], active: bool, out: &mut Value, cape: bool) {
        let Ok(Some((id, len))) = io::detail_info(&path.with_extension("bhpreview")) else {
            return;
        };
        let (flag, key, field) = if cape {
            ("hasCapeDetail", "capeDetailId", "capeDetail")
        } else {
            ("hasDetail", "detailId", "detail")
        };
        if active && len <= INLINE_PREVIEW {
            let Some(data) = Self::detail_bytes(path, png) else { return };
            out[field] = Value::String(STANDARD.encode(data));
        }
        out[flag] = Value::Bool(true);
        out[key] = Value::String(id);
    }
    pub fn view(&self) -> Value {
        let mut error = None;
        let current = self.current_only();
        let items: Vec<_> = self.index.items.iter().map(|item| {
            let mut value = json!(item);
            value["currentOnly"] = json!(current == Some(item.id.as_str()));
            if item.created!=CURRENT {
                match self.saved_cape(&item.id) {
                    Ok(Some(cape)) => value["cape"]=json!(cape.map(|png|STANDARD.encode(png))),
                    Ok(None) => (),
                    Err(_) => {value["invalid"]=json!(true);error=Some(CAPE_READ);return value}
                }
            }
            if let Ok((png, _)) = self.bytes(&item.id) {
                value["legacy"] = json!(legacy(&png));
                let active = self.index.active.as_deref() == Some(item.id.as_str());
                Self::show_detail(&self.file(&item.id), &png, active, &mut value, false);
                value["png"] = Value::String(STANDARD.encode(png));
                value["invalid"] = Value::Bool(false);
            } else {
                value["invalid"] = Value::Bool(true);
                value["png"] = Value::Null;
                error = Some(DAMAGED);
            }
            value
        }).collect();
        let mut state = json!({"capeDetail":null,"cape":null,"wearModel":true,
            "account":self.key.account,"name":self.key.name,"active":self.index.active});
        state["items"] = Value::Array(items);
        state["defaultModel"] = json!(self.default_model());
        match self.cape() {
            Ok(Some(png)) => {
                Self::show_detail(&self.dir.join("cape-v1.png"), &png, true, &mut state, true);
                state["cape"] = Value::String(STANDARD.encode(png));
            }
            Err(_) => error = Some(CAPE_READ),
            Ok(None) => {}
        }
        state["error"] = json!(error);
        state
    }
    fn current_only(&self) -> Option<&str> {
        let id = self.index.active.as_deref()?;
        self.item(id)
            .ok()
            .filter(|item| item.created == CURRENT)
            .map(|i| i.id.as_str())
    }
    // Return a path only after checking the exact normalized image owned by
    // this account. The caller must commit the new index before cleanup.
    fn release_current(&mut self) -> Option<PathBuf> {
        let id = self.current_only()?.to_owned();
        let file = self.bytes(&id).is_ok().then(|| self.file(&id));
        self.index.items.retain(|i| i.id != id);
        file
    }
    fn cleanup(file: Option<PathBuf>) {
        if let Some(path) = file {
            if ensure_real(&path).is_ok() {
                let _ = Self::remove_detail(&path);
                let _ = fs::remove_file(path);
            }
        }
    }
    // v1 indexes intentionally keep the canonical hash. Two different HD
    // textures can have identical sampled pixels. Compare the independent
    // preview identity before reusing a saved card or rejecting a duplicate.
    fn matching(&self, hash: &str, model: Model, hd: Option<&str>, original: Option<&[u8]>) -> Option<String> {
        self.index.items.iter().find_map(|item| {
            if item.hash != hash || item.model != model {
                return None;
            }
            let path = self.file(&item.id);
            let meta = io::detail_info(&path.with_extension("bhpreview")).ok()?;
            if meta.as_ref().map(|(key,_)| key.as_str()) != hd {
                return None;
            }
            if Self::optional_blob(&path.with_extension("bhsource")).ok()?.as_deref() != original {
                return None;
            }
            let (png, _) = self.bytes(&item.id).ok()?;
            if hd.is_some() && Self::detail_bytes(&path, &png).is_none() {
                return None;
            }
            Some(item.id.clone())
        })
    }
    pub(super) fn wear_model(&mut self, id: &str, model: Model) -> Result<()> {
        if self.index.active.as_deref() != Some(id) {
            return Err(NONE.into());
        }
        let (png, old) = self.bytes(id)?;
        check_model(model, &png)?;
        if old == model {
            return Ok(());
        }
        let name = self.item(id)?.name.clone();
        let path = self.file(id);
        let hd = if path.with_extension("bhpreview").try_exists().map_err(disk)? {
            Some(Self::detail_bytes(&path, &png).ok_or(DAMAGED)?)
        } else {
            None
        };
        let original = Self::optional_blob(&path.with_extension("bhsource"))?;
        self.insert(&name, &png, hd.as_deref(), original.as_deref(), model, true)
    }
    pub(super) fn import(&mut self, name: &str, input: &bh_skin::Imported, model: Model, wear: bool) -> Result<()> {
        self.insert(name, &input.canonical, input.preview.as_deref(), input.original.as_deref(), model, wear)
    }
    // Per-entry snapshots are independent of the currently worn cape. Keep
    // v1 indexes readable. A missing sidecar means an old skin-only card;
    // an explicit "none" is a saved outfit without a cape.
    fn snapshot(&self, id: &str) -> Result<()> {
        let path = self.dir.join(format!("{id}.bhcape"));
        let cape = self.cape()?;
        let current = self.dir.join("cape-v1.png");
        let mut created = Vec::new();
        let result = (|| {
            if let Some(png) = &cape {
                if let Some(detail) = Self::detail_bytes(&current, png) {
                    let dest = path.with_extension("bhcoat");
                    io::write_detail(&dest, &detail)?;
                    created.push(dest);
                }
                if let Some(source) = Self::optional_blob(&current.with_extension("bhsource"))? {
                    let dest = path.with_extension("bhcoat-source");
                    io::write_detail(&dest, &source)?;
                    created.push(dest);
                }
            }
            io::write_detail(&path, cape.as_deref().unwrap_or(NO_CAPE))
        })();
        if result.is_err() {
            for file in created { let _ = fs::remove_file(file); }
        }
        result
    }
    fn remove_snapshot(&self, id: &str) {
        for ext in ["bhcape","bhcoat","bhcoat-source"] {
            let path=self.dir.join(format!("{id}.{ext}"));
            if io::read_detail(&path).is_ok() { let _=fs::remove_file(path); }
        }
    }
    fn saved_cape(&self,id:&str)->Result<Option<Option<Vec<u8>>>> {
        let path=self.dir.join(format!("{id}.bhcape"));
        ensure_real(&path)?;
        if !path.try_exists().map_err(disk)? { return Ok(None) }
        if fs::symlink_metadata(&path).map_err(disk)?.len()>MAX_BYTES as u64+256 { return Err(CAPE_READ.into()) }
        let raw=io::read_detail(&path)?;
        if raw==NO_CAPE { return Ok(Some(None)) }
        if !legacy(&raw) || normalize(&raw).as_deref()!=Ok(raw.as_slice()) {return Err(CAPE_READ.into())}
        Ok(Some(Some(raw)))
    }
    fn saved_import(&self, id:&str,png:Vec<u8>)->Result<bh_skin::Imported>{
        let path=self.dir.join(format!("{id}.bhcoat"));
        let preview = if let Some(bytes) = Self::optional_blob(&path)? {
            let item = bh_skin::with_preview(&bytes).map_err(|_| CAPE_READ)?;
            if item.canonical != png { return Err(CAPE_READ.into()); }
            item.preview
        } else { None };
        let original = Self::optional_blob(&path.with_extension("bhcoat-source"))?;
        Ok(bh_skin::Imported { canonical: png, preview, original })
    }
    #[allow(clippy::type_complexity)]
    pub(super) fn game_outfit(&self, requested:Option<usize>)->Result<Option<(Option<String>,String,usize,usize,Vec<u8>,Model,Option<Vec<u8>>)>> {
        let saved=||self.index.items.iter().filter(|v|v.created!=CURRENT);
        let count=saved().count();
        if let Some(i)=requested {
            let v=saved().nth(i).ok_or(NONE)?;
            let (png,model)=self.bytes(&v.id)?;
            let cape=match self.saved_cape(&v.id)? {Some(c)=>c,None=>self.cape()?};
            return Ok(Some((Some(v.id.clone()),v.name.clone(),i,count,png,model,cape)));
        }
        let Some((png,model))=self.active()? else {return Ok(None)};
        let current=self.index.active.as_deref().and_then(|id|self.item(id).ok());
        let index=current.and_then(|v|saved().position(|s|s.id==v.id));
        Ok(Some((index.and(self.index.active.clone()),current.map(|v|v.name.clone()).unwrap_or_else(||self.key.name.clone()),
            index.unwrap_or(usize::MAX),count,png,model,self.cape()?)))
    }
    pub fn keep(&mut self, id: &str, name: &str) -> Result<()> {
        if self.index.active.as_deref() != Some(id) { return Err(NONE.into()); }
        let name=checked(name)?;
        let (png,model)=self.bytes(id)?;
        if self.current_only()!=Some(id) {
            let path=self.file(id);
            let detail=if path.with_extension("bhpreview").try_exists().map_err(disk)? {
                Some(Self::detail_bytes(&path,&png).ok_or(DAMAGED)?)
            } else {None};
            let original = Self::optional_blob(&path.with_extension("bhsource"))?;
            return self.insert(&name, &png, detail.as_deref(), original.as_deref(), model, false)
        }
        self.snapshot(id)?;
        let item=self.index.items.iter_mut().find(|i|i.id==id).ok_or(NONE)?;
        item.name=name;
        item.created=timestamp();
        let result=self.commit();
        if result.is_err() {self.remove_snapshot(id)}
        result
    }
    // In the 3.x layout the worn texture and its saved card are independent.
    // Removing the latter must not clear the player's skin or their sharing.
    pub fn unlist(&mut self, id: &str) -> Result<Option<&'static str>> {
        if self.index.active.as_deref() == Some(id) && self.bytes(id).is_ok() {
            if self.current_only() == Some(id) {
                return Err(NONE.into());
            }
            self.index
                .items
                .iter_mut()
                .find(|i| i.id == id)
                .ok_or(NONE)?
                .created = CURRENT;
            self.commit()?;
            self.remove_snapshot(id);
            return Ok(None);
        }
        self.delete(id)
    }
    pub fn add(&mut self, name: &str, png: &[u8], model: Model) -> Result<()> {
        self.insert(name, png, None, None, model, false)
    }
    fn insert(&mut self, name: &str, png: &[u8], detail: Option<&[u8]>, original: Option<&[u8]>, model: Model, wear: bool) -> Result<()> {
        check_model(model, png)?;
        let name = checked(name)?;
        let hash = digest(png);
        let hd = detail.map(digest);
        // Wearing a file is not a request to create a new card. Preserve the
        // worn cape when changing arms or dropping a previously used skin.
        if wear {
            if let Some(id) = self.matching(&hash, model, hd.as_deref(), original) {
                return self.select_texture(Some(id));
            }
        }
        if self.index.items.len() >= MAX_ITEMS && !(wear && self.current_only().is_some()) {
            return Err("Слишком много записей для безопасного открытия гардероба.".into());
        }
        let id = uuid::Uuid::new_v4().simple().to_string();
        let path = self.file(&id);
        ensure_real(&path)?;
        if path.try_exists().map_err(disk)? {
            return Err(INDEX.into());
        }
        atomic_write(&path, png)?;
        if let Some(hd) = detail {
            if let Err(error) = io::write_detail(&path.with_extension("bhpreview"), hd) {
                let _ = fs::remove_file(path);
                return Err(error);
            }
        }
        if let Some(source) = original {
            if let Err(error) = io::write_detail(&path.with_extension("bhsource"), source) {
                if detail.is_some() { let _ = fs::remove_file(path.with_extension("bhpreview")); }
                let _ = fs::remove_file(path);
                return Err(error);
            }
        }
        if !wear {
            if let Err(e)=self.snapshot(&id){Self::cleanup(Some(path));return Err(e)}
        }
        let mut retired = None;
        let created = if wear {
            retired = self.release_current();
            self.index.active = Some(id.clone());
            CURRENT
        } else {
            timestamp()
        };
        let new_id=id.clone();
        self.index.items.insert(
            0,
            Item {
                id,
                name,
                hash,
                model,
                created,
            },
        );
        if let Err(e) = self.commit() {
            if !wear {self.remove_snapshot(&new_id)}
            Self::cleanup(Some(path));
            return Err(e);
        }
        Self::cleanup(retired);
        Ok(())
    }
    pub fn edit(&mut self, id: &str, name: &str, model: Model) -> Result<()> {
        let (png, _) = self.bytes(id)?;
        check_model(model, &png)?;
        let target = self
            .index
            .items
            .iter_mut()
            .find(|i| i.id == id)
            .ok_or(NONE)?;
        target.name = checked(name)?;
        target.model = model;
        if target.created == CURRENT {
            target.created = timestamp();
        }
        self.commit()
    }
    pub fn select(&mut self, id: Option<String>) -> Result<()> {
        let Some(key)=id.as_deref() else {return self.select_texture(None)};
        self.bytes(key)?;
        let Some(saved)=self.saved_cape(key)? else {return self.select_texture(id)};
        let cape=saved.map(|png|self.saved_import(key,png)).transpose()?;
        let previous = if let Some(png) = self.cape()? {
            let preview = Self::detail_bytes(&self.dir.join("cape-v1.png"), &png);
            let original = Self::optional_blob(&self.dir.join("cape-v1.bhsource"))?;
            Some(bh_skin::Imported { canonical: png, preview, original })
        } else { None };
        self.replace_cape(cape.as_ref())?;
        if let Err(e)=self.select_texture(id) {
            self.replace_cape(previous.as_ref())?;
            return Err(e);
        }
        Ok(())
    }
    fn select_texture(&mut self, id: Option<String>) -> Result<()> {
        if let Some(id) = &id {
            self.bytes(id)?;
        }
        if self.index.active == id {
            return Ok(());
        }
        let retired = self.release_current();
        self.index.active = id;
        self.commit()?;
        Self::cleanup(retired);
        Ok(())
    }
    pub fn delete(&mut self, id: &str) -> Result<Option<&'static str>> {
        let item = self.item(id)?;
        let path = self.file(&item.id);
        let removable = self.bytes(id).is_ok();
        if self.index.active.as_deref() == Some(id) {
            self.index.active = None;
        }
        self.index.items.retain(|i| i.id != id);
        self.commit()?;
        self.remove_snapshot(id);
        if removable && ensure_real(&path).is_ok() && fs::remove_file(&path).is_ok() {
            let _ = Self::remove_detail(&path);
            return Ok(None);
        }
        Ok(Some(
            "Запись удалена. Файл был недоступен или изменён, поэтому остался без изменений.",
        ))
    }
}
