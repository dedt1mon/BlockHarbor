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
    "Для плаща нужен статичный PNG 64×32 с целым масштабом до 32× или шириной 1000 или 2000 пикселей, до 32 МиБ.";
const CAPE_READ: &str = "Не удалось прочитать плащ. Выбери другой PNG.";
const DUPLICATE: &str = "Этот скин с такой моделью уже есть в гардеробе.";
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
            serde_json::from_slice(&io::read(&path, 128 * 1024)?).map_err(|_| INDEX)?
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
    // Keep an old cape recoverable until both files have been published.
    // Validate before touching either file, especially on a square PNG or
    // failed native picker. The small cape is still the compatibility slot.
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
        let target = path.with_extension("bhpreview");
        ensure_real(&target)?;
        fs::create_dir_all(&self.dir).map_err(disk)?;
        let backup = if target.try_exists().map_err(disk)? {
            io::read_detail(&target)?;
            let temp = self.dir.join(format!(".cape-{}.part", uuid::Uuid::new_v4().simple()));
            move_new(&target, &temp).map_err(disk)?;
            Some(temp)
        } else {
            None
        };
        let mut wrote = false;
        let replace = (|| {
            if let Some(hd) = imported.preview.as_deref() {
                io::write_detail(&target, hd)?;
                wrote = true;
            }
            self.set_cape(Some(&imported.canonical))
        })();
        if let Err(error) = replace {
            if wrote {
                Self::remove_detail(&path)?;
            }
            if let Some(temp) = backup {
                move_new(&temp, &target).map_err(disk)?;
            }
            return Err(error);
        }
        Ok(backup.and_then(|temp| fs::remove_file(temp).err()).map(|_| CAPE_READ))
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
    // A room enables both directions, including after an upgrade. Do not
    // rewrite legacy preferences or the old opt-out marker on disk.
    pub(super) fn exchange_in_room(&mut self) {
        self.room_exchange = true;
    }
    pub(super) fn in_room(&self) -> bool {
        self.room_exchange
    }
    pub fn sharing(&self) -> Value {
        let skin = if self.in_room() && bh_skin::valid_nick(&self.key.name) {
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
        json!({"nick":self.key.name,"receive":self.in_room(),"skin":skin})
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
        let target = path.with_extension("bhpreview");
        ensure_real(&target)?;
        if !target.try_exists().map_err(disk)? {
            return Ok(());
        }
        io::read_detail(&target)?;
        fs::remove_file(target).map_err(disk)
    }
    // Status stays bounded even with 128 large skins. Only attach small,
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
            "account":self.key.account,"name":self.key.name,"active":self.index.active,
            "consent":self.index.consent,"send":self.index.send,"receive":self.index.receive});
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
    fn matching(&self, hash: &str, model: Model, hd: Option<&str>, except: Option<&str>) -> Option<String> {
        self.index.items.iter().find_map(|item| {
            if item.hash != hash || item.model != model || Some(item.id.as_str()) == except {
                return None;
            }
            let path = self.file(&item.id);
            let meta = io::detail_info(&path.with_extension("bhpreview")).ok()?;
            if meta.as_ref().map(|(key,_)| key.as_str()) != hd {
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
        self.insert(&name, &png, hd.as_deref(), model, true)
    }
    pub(super) fn import(&mut self, name: &str, input: &bh_skin::Imported, model: Model, wear: bool) -> Result<()> {
        self.insert(name, &input.canonical, input.preview.as_deref(), model, wear)
    }
    pub fn keep(&mut self, id: &str, name: &str) -> Result<()> {
        if self.index.active.as_deref() != Some(id) {
            return Err(NONE.into());
        }
        if self.current_only() != Some(id) {
            return Err(DUPLICATE.into());
        }
        self.bytes(id)?;
        let item = self
            .index
            .items
            .iter_mut()
            .find(|i| i.id == id)
            .ok_or(NONE)?;
        item.name = checked(name)?;
        item.created = timestamp();
        self.commit()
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
            return Ok(None);
        }
        self.delete(id)
    }
    pub fn add(&mut self, name: &str, png: &[u8], model: Model) -> Result<()> {
        self.insert(name, png, None, model, false)
    }
    fn insert(&mut self, name: &str, png: &[u8], detail: Option<&[u8]>, model: Model, wear: bool) -> Result<()> {
        check_model(model, png)?;
        let name = checked(name)?;
        let hash = digest(png);
        let hd = detail.map(digest);
        if let Some(id) = self.matching(&hash, model, hd.as_deref(), None) {
            return if wear { self.select(Some(id)) } else { Err(DUPLICATE.into()) };
        }
        if self.index.items.len() >= MAX_ITEMS && !(wear && self.current_only().is_some()) {
            return Err("В гардеробе уже 128 скинов. Удали ненужный и повтори.".into());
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
        let mut retired = None;
        let created = if wear {
            retired = self.release_current();
            self.index.active = Some(id.clone());
            CURRENT
        } else {
            timestamp()
        };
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
            Self::cleanup(Some(path));
            return Err(e);
        }
        Self::cleanup(retired);
        Ok(())
    }
    pub fn edit(&mut self, id: &str, name: &str, model: Model) -> Result<()> {
        let (png, _) = self.bytes(id)?;
        check_model(model, &png)?;
        let item = self.item(id)?;
        let meta = io::detail_info(&self.file(id).with_extension("bhpreview"))?;
        let hd = meta.as_ref().map(|(key,_)| key.as_str());
        if self.matching(&item.hash, model, hd, Some(id)).is_some() {
            return Err(DUPLICATE.into());
        }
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
        if removable && ensure_real(&path).is_ok() && fs::remove_file(&path).is_ok() {
            let _ = Self::remove_detail(&path);
            return Ok(None);
        }
        Ok(Some(
            "Запись удалена. Файл был недоступен или изменён, поэтому остался без изменений.",
        ))
    }
}
