//! Only private generated leaf names are temporary files. Abandoned previews
//! are reclaimable at next open, independently of the undo journal.
use super::{scan, Work};
use crate::{disk, ensure_real, profiles, Result};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use uuid::Uuid;

const BASE: &str = ".bh/visual-preview";
const CHANGED: &str = "ZIP изменился во время проверки. Выбери его заново.";
pub(super) struct Stage(PathBuf);

fn generated(id: &str) -> bool {
    id.len() == 32 && id.bytes().all(|c| c.is_ascii_hexdigit())
}

fn clear(path: &Path) {
    if ensure_real(path).is_err() {
        return;
    }
    if let Ok(files) = fs::read_dir(path) {
        for entry in files.flatten() {
            if entry
                .file_name()
                .to_str()
                .and_then(|f| f.strip_suffix(".zip"))
                .is_some_and(generated)
                && entry.file_type().is_ok_and(|t| t.is_file())
                && ensure_real(&entry.path()).is_ok()
            {
                let _ = fs::remove_file(entry.path());
            }
        }
        let _ = fs::remove_dir(path);
    }
}

pub(crate) fn clean_previews(root: &Path) {
    let base = root.join(BASE);
    if ensure_real(&base).is_err() {
        return;
    }
    if let Ok(dirs) = fs::read_dir(&base) {
        for dir in dirs.flatten() {
            if dir.file_name().to_str().is_some_and(generated)
                && dir.file_type().is_ok_and(|t| t.is_dir())
            {
                clear(&dir.path());
            }
        }
    }
}

impl Drop for Stage {
    fn drop(&mut self) {
        clear(&self.0);
    }
}

impl Stage {
    pub fn new(root: &Path) -> Result<Self> {
        let base = root.join(BASE);
        ensure_real(&base)?;
        fs::create_dir_all(&base).map_err(disk)?;
        ensure_real(&base)?;
        let dir = base.join(Uuid::new_v4().simple().to_string());
        fs::create_dir(&dir).map_err(disk)?;
        Ok(Self(dir))
    }

    pub fn next(&self) -> PathBuf {
        self.0.join(format!("{}.zip", Uuid::new_v4().simple()))
    }

    pub fn local(&self, work: &Work<'_>, src: &Path) -> Result<(PathBuf, u64, String)> {
        work.check()?;
        ensure_real(src)?;
        let meta = fs::symlink_metadata(src).map_err(disk)?;
        if !meta.is_file()
            || !profiles::one_link(src, &meta)
            || !(1..=512 * 1024 * 1024).contains(&meta.len())
        {
            return Err("Выбери обычный непустой ZIP размером до 512 МиБ.".into());
        }
        let size = meta.len();
        let dst = self.next();
        ensure_real(&dst)?;
        let mut input = File::open(src).map_err(disk)?.take(size + 1);
        let mut output = File::create_new(&dst).map_err(disk)?;
        let mut buf = vec![0u8; 128 * 1024];
        let mut done = 0;
        loop {
            work.check()?;
            let n = input.read(&mut buf).map_err(disk)?;
            if n == 0 {
                break;
            }
            done += n as u64;
            if done > size {
                return Err(CHANGED.into());
            }
            output.write_all(&buf[..n]).map_err(disk)?;
            (work.stage)("Копируем ZIP для проверки", done, size);
        }
        drop(output);
        if done != size {
            return Err(CHANGED.into());
        }
        let hash = scan::digest(&dst, &work.stop)?;
        if hash != scan::digest(src, &work.stop)? {
            return Err(CHANGED.into());
        }
        Ok((dst, size, hash))
    }
}
