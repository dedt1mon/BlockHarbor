//! Import is a single-writer operation under the Development tree lock.
//! Record our random id before touching the filesystem. Rename a complete
//! instance, then commit the profile, active selection and intent removal
//! together. A failure at either boundary never points a row at a partial pack.
use super::*;
use crate::{disk, ensure_real};
use std::io::{Read, Write};

const INTENT: &str = "bh4:importIntent";
const BASE: &str = ".bh-import";
const OWNER: &str = ".bh-import-owner";
const DAMAGED:&str="Не удалось проверить незавершённый импорт. Папки сохранены. Проверь доступ к папке .bh-import.";

fn owned(folder: &Path, id: &str) -> Result<bool> {
    let mark = folder.join(OWNER);
    if !present(&mark, false)? {
        return Ok(false);
    }
    let mut tag = String::new();
    fs::File::open(mark)
        .map_err(disk)?
        .take(33)
        .read_to_string(&mut tag)
        .map_err(disk)?;
    Ok(tag == id)
}

pub(crate) fn recover(data: &Path) -> Result<()> {
    let db = open(data)?;
    let Some(id) = setting(&db, INTENT)? else {
        return Ok(());
    };
    if !valid_id(&id) {
        return Err(DAMAGED.into());
    }
    let tracked=db.query_row(
        "SELECT EXISTS(SELECT 1 FROM profiles WHERE id=?1 UNION ALL SELECT 1 FROM deleted_profiles WHERE id=?1)",
        [&id],|r|r.get::<_,bool>(0)).map_err(db_error)?;
    let stage = data.join(BASE).join(&id);
    let dst = data.join(ACTIVE).join(&id);
    ensure_real(&stage)?;
    let staged = present(&stage, true)?;
    if tracked || present(&data.join(TRASH).join(&id), true)? {
        return Err(DAMAGED.into());
    }
    if present(&dst, true)? {
        if staged || !owned(&dst, &id)? {
            return Err(DAMAGED.into());
        }
        ensure_dir(&data.join(BASE))?;
        fs::rename(&dst, &stage).map_err(disk)?;
    }
    if present(&stage, true)? {
        // A crash between mkdir and writing the marker can leave an empty
        // directory. Do not recursively erase any unrecognised contents.
        if owned(&stage, &id)? {
            fs::remove_dir_all(&stage).map_err(disk)?;
        } else {
            fs::remove_dir(&stage).map_err(|_| DAMAGED)?;
        }
    }
    db.execute(
        "DELETE FROM settings WHERE key=?1 AND value=?2",
        [INTENT, &id],
    )
    .map_err(db_error)?;
    Ok(())
}

pub(crate) struct Import<'a> {
    data: &'a Path,
    id: String,
    pub root: PathBuf,
    finished: bool,
    initial_selection: Option<String>,
}

impl<'a> Import<'a> {
    pub fn begin(data: &'a Path) -> Result<Self> {
        recover(data)?;
        let base = data.join(BASE);
        ensure_dir(&base)?;
        let id = Uuid::new_v4().simple().to_string();
        let root = base.join(&id);
        if present(&root, true)?
            || present(&data.join(ACTIVE).join(&id), true)?
            || present(&data.join(TRASH).join(&id), true)?
        {
            return Err(REDIRECT.into());
        }
        let db = open(data)?;
        let initial_selection = setting(&db, "active")?;
        set(&db, INTENT, &id)?;
        let import = Self {
            data,
            id,
            root,
            finished: false,
            initial_selection,
        };
        fs::create_dir(&import.root).map_err(disk)?;
        let mut marker = fs::File::create_new(import.root.join(OWNER)).map_err(disk)?;
        marker.write_all(import.id.as_bytes()).map_err(disk)?;
        marker.sync_all().map_err(disk)?;
        Ok(import)
    }
    pub fn finish(
        mut self,
        name: &str,
        version: &str,
        loader: &str,
        pin: Option<&str>,
    ) -> Result<(String, String)> {
        ensure_real(&self.root)?;
        if !owned(&self.root, &self.id)? {
            return Err(DAMAGED.into());
        }
        for kind in KINDS {
            ensure_dir(&self.root.join(kind))?;
        }
        let mut db = open(self.data)?;
        let tx = db
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(db_error)?;
        // A user can select or create another build during extraction. Keep
        // their latest choice when committing the new profile atomically.
        let current = setting(&tx, "active")?;
        let name = insert_profile(&tx, self.data, &self.id, name, version, loader, pin)?;
        if let Some(selected) =
            current.filter(|id| !id.is_empty() && Some(id) != self.initial_selection.as_ref())
        {
            set(&tx, "active", &selected)?;
        }
        if tx
            .execute(
                "DELETE FROM settings WHERE key=?1 AND value=?2",
                [INTENT, &self.id],
            )
            .map_err(db_error)?
            != 1
        {
            return Err(DAMAGED.into());
        }
        let dst = self.data.join(ACTIVE).join(&self.id);
        fs::rename(&self.root, &dst).map_err(disk)?;
        tx.commit().map_err(db_error)?;
        self.finished = true;
        let _ = fs::remove_file(dst.join(OWNER));
        Ok((self.id.clone(), name))
    }
}
impl Drop for Import<'_> {
    fn drop(&mut self) {
        if !self.finished {
            let _ = recover(self.data);
        }
    }
}
