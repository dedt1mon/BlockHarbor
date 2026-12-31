//! New files only. Write the intent before publishing anything. A pending
//! intent is rolled back on restart. Never remove a file merely on the basis
//! of its name or digest: its pre-publication filesystem identity must match.
use super::*;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;

const BOOK: &str = ".bh/paxi-install-v1.json";
const INVALID: &str = "Не удалось проверить журнал установки Paxi. Проверь доступ к папке сборки.";
const LIMIT: u64 = 16 * 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
struct Identity(u64, u64);

#[cfg(unix)]
fn identity(path: &Path) -> Result<Identity> {
    use std::os::unix::fs::MetadataExt;
    let m = file_info(path)?.ok_or(CHANGED)?;
    Ok(Identity(m.dev(), m.ino()))
}
#[cfg(windows)]
fn identity(path: &Path) -> Result<Identity> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{
        GetFileInformationByHandle, BY_HANDLE_FILE_INFORMATION,
    };
    file_info(path)?.ok_or(CHANGED)?;
    let file = File::open(path).map_err(disk)?;
    let mut output = std::mem::MaybeUninit::<BY_HANDLE_FILE_INFORMATION>::uninit();
    // SAFETY: the handle remains live and the full output is only read after success.
    let m = unsafe {
        if GetFileInformationByHandle(file.as_raw_handle(), output.as_mut_ptr()) == 0 {
            return Err(disk(io::Error::last_os_error()));
        }
        output.assume_init()
    };
    Ok(Identity(
        m.dwVolumeSerialNumber as u64,
        (m.nFileIndexHigh as u64) << 32 | m.nFileIndexLow as u64,
    ))
}
#[cfg(not(any(windows, unix)))]
fn identity(_: &Path) -> Result<Identity> {
    Err(UNSAFE.into())
}

#[derive(Deserialize, Serialize, Debug)]
#[serde(deny_unknown_fields)]
pub(super) struct Item {
    name: String,
    sha512: String,
    file: Identity,
}

impl Item {
    pub(super) fn new(local: &Path, sha512: &str) -> Result<Self> {
        let file = identity(local)?;
        File::options()
            .write(true)
            .open(local)
            .map_err(disk)?
            .sync_all()
            .map_err(disk)?;
        let name = local
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or(UNSAFE)?
            .into();
        Ok(Self {
            name,
            sha512: sha512.to_ascii_lowercase(),
            file,
        })
    }

    fn destination(&self, root: &Path) -> PathBuf {
        root.join(if self.name.ends_with(".zip") {
            BASE
        } else {
            "mods"
        })
        .join(&self.name)
    }

    fn remove_if_owned(&self, path: &Path) -> Result<()> {
        // A new file or a user edit at the same path belongs to the user.
        if file_info(path)?.is_some()
            && identity(path)? == self.file
            && hash(path, &AtomicBool::new(false))? == self.sha512
        {
            fs::remove_file(path).map_err(disk)?;
        }
        Ok(())
    }
}

#[derive(Deserialize, Serialize, Debug)]
#[serde(deny_unknown_fields)]
struct Intent {
    stage: String,
    files: Vec<Item>,
}

impl Intent {
    fn validate(&self) -> Result<()> {
        if !self.stage.strip_prefix("paxi-stage-").is_some_and(|s| {
            (6..=32).contains(&s.len()) && s.bytes().all(|c| c.is_ascii_alphanumeric())
        }) || !(1..=3).contains(&self.files.len())
        {
            return Err(INVALID.into());
        }
        let mut used = BTreeSet::new();
        for (i, f) in self.files.iter().enumerate() {
            let valid = if i + 1 == self.files.len() {
                author::zip_name(&f.name)
                    && f.sha512.len() == 128
                    && f.sha512.bytes().all(|c| c.is_ascii_hexdigit())
            } else {
                RELEASES
                    .iter()
                    .any(|r| r.name == f.name && r.hash == f.sha512)
            };
            if !valid || !used.insert(&f.name) {
                return Err(INVALID.into());
            }
        }
        Ok(())
    }

    fn save(&self, root: &Path) -> Result<()> {
        self.validate()?;
        let path = root.join(BOOK);
        if file_info(&path)?.is_some() {
            return Err(INVALID.into());
        }
        let mut temp =
            tempfile::NamedTempFile::new_in(path.parent().ok_or(INVALID)?).map_err(disk)?;
        serde_json::to_writer(&mut temp, self).map_err(|_| INVALID)?;
        temp.as_file().sync_all().map_err(disk)?;
        temp.persist_noclobber(path).map_err(|e| disk(e.error))?;
        Ok(())
    }
}

pub(super) fn recover(root: &Path) -> Result<()> {
    let path = root.join(BOOK);
    let Some(info) = file_info(&path)? else {
        return Ok(());
    };
    if info.len() > LIMIT {
        return Err(INVALID.into());
    }
    let book: Intent = serde_json::from_reader(File::open(&path).map_err(disk)?.take(LIMIT + 1))
        .map_err(|_| INVALID)?;
    book.validate()?;
    let stage = root.join(".bh").join(&book.stage);
    let mut failure = None;
    for f in book.files.iter().rev() {
        // Even a locked destination must not prevent rolling back the
        // remaining files. Keep the intent to retry the locked one later.
        for candidate in [f.destination(root), stage.join(&f.name)] {
            if let Err(e) = f.remove_if_owned(&candidate) {
                failure = Some(e);
            }
        }
    }
    if let Some(e) = failure {
        return Err(e);
    }
    ensure_real(&stage)?;
    let _ = fs::remove_dir(stage); // Only ever remove an empty staging directory.
    fs::remove_file(path).map_err(disk)
}

pub(super) fn apply(work: &Work<'_>, stage: &Path, files: Vec<Item>) -> Result<()> {
    let name = stage.file_name().and_then(|s| s.to_str()).ok_or(INVALID)?;
    if stage != work.root.join(".bh").join(name) {
        return Err(INVALID.into());
    }
    let book = Intent {
        files,
        stage: name.into(),
    };
    book.validate()?;
    for f in &book.files {
        work.check()?;
        let dest = f.destination(work.root);
        if file_info(&dest)?.is_some() {
            return Err(CHANGED.into());
        }
        fs::create_dir_all(dest.parent().ok_or(INVALID)?).map_err(disk)?;
        ensure_real(&dest)?;
    }
    book.save(work.root)?;
    let result = (|| -> Result<()> {
        for (i, f) in book.files.iter().enumerate() {
            (work.stage)(
                "Устанавливаем общие датапаки",
                i as u64,
                book.files.len() as u64,
            );
            work.check()?;
            let src = stage.join(&f.name);
            if identity(&src)? != f.file || hash(&src, &work.stop)? != f.sha512 {
                return Err(CHANGED.into());
            }
            let dest = f.destination(work.root);
            ensure_real(&dest)?;
            tempfile::TempPath::try_from_path(src)
                .map_err(disk)?
                .persist_noclobber(&dest)
                .map_err(|e| disk(e.error))?;
            if identity(&dest)? != f.file {
                return Err(CHANGED.into());
            }
        }
        work.check()?;
        // The journal is removed only after every destination exists.
        fs::remove_file(work.root.join(BOOK)).map_err(disk)
    })();
    if result.is_err() {
        recover(work.root).map_err(|_| {
            "Установка прервана. Закрой приложения, использующие файлы сборки, и перезапусти лаунчер для отката."
        })?;
    }
    result
}

#[test]
fn restart_removes_only_the_unmodified_files_created_by_this_operation() {
    let content = b"staged zip";
    let digest = hex::encode(Sha512::digest(content));
    for action in ["staged", "published", "edited", "replaced"] {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let stage = root.join(".bh/paxi-stage-Test07");
        fs::create_dir_all(&stage).unwrap();
        let src = stage.join("test.zip");
        fs::write(&src, content).unwrap();
        let item = Item::new(&src, &digest).unwrap();
        let dest = item.destination(root);
        fs::create_dir_all(dest.parent().unwrap()).unwrap();
        Intent {
            stage: "paxi-stage-Test07".into(),
            files: vec![item],
        }
        .save(root)
        .unwrap();
        match action {
            "staged" => (),
            "published" => fs::rename(&src, &dest).unwrap(),
            "edited" => {
                fs::rename(&src, &dest).unwrap();
                fs::write(&dest, b"modified by user").unwrap();
            }
            "replaced" => {
                fs::copy(&src, &dest).unwrap();
            }
            _ => unreachable!(),
        }
        recover(root).unwrap();
        recover(root).unwrap();
        assert!(!stage.exists() && !root.join(BOOK).exists());
        match action {
            "edited" => assert_eq!(fs::read(dest).unwrap(), b"modified by user"),
            "replaced" => assert_eq!(fs::read(dest).unwrap(), content),
            _ => assert!(!dest.exists()),
        }
    }
}
