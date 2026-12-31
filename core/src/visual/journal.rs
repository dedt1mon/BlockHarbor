//! Same-volume ZIP moves. The only persisted in-flight state is "return
//! every file to its origin". This covers both a failed install and an
//! interrupted undo, including a replacement that reuses the same name.
use super::Kind;
use crate::{
    atomic_write, disk, ensure_real, linked, mods::journal::move_new, packs::archive,
    profiles::one_link, safe_part, Result,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha512};
use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};

const LIMIT: usize = 10;
const MAX_MOVES: usize = 1024;
const MAX_BOOK: u64 = 12 * 1024 * 1024;
const INVALID: &str = "Повреждён журнал пакетов. Проверь папку .bh сборки.";
const UNSAFE: &str = "Изменять можно только обычные файлы ZIP без ссылок.";
const CHANGED: &str = "Состав пакетов изменился. Проверь папку сборки и обнови список.";
const COLLISION: &str = "Имя пакета уже занято. Переименуй один из файлов.";
const EMPTY: &str = "В этом разделе пока нечего отменять.";

pub(super) enum Action {
    Add {
        source: PathBuf,
        file: String,
        sha512: String,
    },
    Change {
        from: String,
        to: Option<String>,
        sha512: String,
    },
}

pub(super) fn valid(name: &str) -> bool {
    if !safe_part(name) || archive::validate(name).is_err() {
        return false;
    }
    let lower = name.to_ascii_lowercase();
    lower
        .strip_suffix(".disabled")
        .unwrap_or(&lower)
        .strip_suffix(".zip")
        .is_some_and(|stem| !stem.trim_matches([' ', '.']).is_empty())
}

fn toggle(from: &str, to: &str) -> bool {
    let split = |name: &str| {
        let lower = name.to_ascii_lowercase();
        let disabled = lower.ends_with(".disabled");
        let suffix = if disabled { ".zip.disabled" } else { ".zip" };
        lower.strip_suffix(suffix).map(|s| (s.len(), disabled))
    };
    matches!((split(from), split(to)), (Some((a, on)), Some((b, off)))
        if on != off && from[..a] == to[..b])
}

fn id_ok(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn regular(path: &Path) -> Result<bool> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_file() && !linked(&m) && one_link(path, &m) => Ok(true),
        Ok(_) => Err(UNSAFE.into()),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(e) => Err(disk(e)),
    }
}

fn directory(path: &Path) -> Result<()> {
    ensure_real(path)?;
    fs::create_dir_all(path).map_err(disk)?;
    ensure_real(path)
}

fn check(path: &Path, expected: &str) -> Result<()> {
    if !regular(path)? {
        return Err(CHANGED.into());
    }
    let mut sha = Sha512::new();
    io::copy(&mut File::open(path).map_err(disk)?, &mut sha).map_err(disk)?;
    if hex::encode(sha.finalize()) != expected {
        return Err(CHANGED.into());
    }
    Ok(())
}

fn checked_move(from: &Path, to: &Path, sha512: &str) -> Result<()> {
    check(from, sha512)?;
    if regular(to)? {
        return Err(COLLISION.into());
    }
    move_new(from, to).map_err(disk)
}

struct Store {
    kind: Kind,
    live: PathBuf,
    vault: PathBuf,
    preview: PathBuf,
}

impl Store {
    fn new(root: &Path, kind: Kind) -> Self {
        Self {
            kind,
            live: root.join(kind.dir()),
            vault: root.join(".bh/visual-history-v1").join(kind.key()),
            preview: root.join(".bh/visual-preview"),
        }
    }

    fn preview_file(&self, path: &Path) -> Result<()> {
        let rel = path.strip_prefix(&self.preview).map_err(|_| UNSAFE)?;
        let mut parts = rel.iter().filter_map(|s| s.to_str());
        let id = parts.next().ok_or(UNSAFE)?;
        let name = parts.next().ok_or(UNSAFE)?;
        if !path.is_absolute()
            || !id_ok(id)
            || !safe_part(name)
            || parts.next().is_some()
            || path != self.preview.join(id).join(name)
            || !regular(path)?
        {
            return Err(UNSAFE.into());
        }
        Ok(())
    }

    fn ledger(&self) -> PathBuf {
        self.vault.join("history.json")
    }

    fn load(&self) -> Result<Book> {
        let path = self.ledger();
        if !regular(&path)? {
            return Ok(Book {
                kind: self.kind,
                history: Vec::new(),
                pending: None,
            });
        }
        let mut raw = Vec::new();
        File::open(path)
            .map_err(disk)?
            .take(MAX_BOOK + 1)
            .read_to_end(&mut raw)
            .map_err(disk)?;
        if raw.len() as u64 > MAX_BOOK {
            return Err(INVALID.into());
        }
        let book: Book = serde_json::from_slice(&raw).map_err(|_| INVALID)?;
        if book.kind != self.kind || book.history.len() > LIMIT {
            return Err(INVALID.into());
        }
        let mut ids = HashSet::new();
        for batch in book.history.iter().chain(&book.pending) {
            if !ids.insert(&batch.id) {
                return Err(INVALID.into());
            }
            batch.validate()?;
        }
        Ok(book)
    }

    fn save(&self, book: &Book) -> Result<()> {
        let path = self.ledger();
        regular(&path)?;
        let raw = serde_json::to_vec(book).map_err(|_| INVALID)?;
        if raw.len() as u64 > MAX_BOOK {
            return Err("Слишком много изменений в журнале. Раздели их на группы.".into());
        }
        atomic_write(&path, &raw)
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Book {
    kind: Kind,
    history: Vec<Batch>,
    pending: Option<Batch>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Batch {
    id: String,
    steps: Vec<Step>,
}

// None always maps to a private, numbered ZIP slot within this batch.
// The journal never stores an input path from the native file chooser.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Step {
    from: Option<String>,
    to: Option<String>,
    sha512: String,
}

impl Batch {
    fn paths(&self, store: &Store, i: usize, reverse: bool) -> (PathBuf, PathBuf) {
        let step = &self.steps[i];
        let path = |name: &Option<String>| match name {
            Some(name) => store.live.join(name),
            None => store.vault.join(&self.id).join(format!("{i}.bin")),
        };
        if reverse {
            (path(&step.to), path(&step.from))
        } else {
            (path(&step.from), path(&step.to))
        }
    }

    fn validate(&self) -> Result<()> {
        if !id_ok(&self.id) || self.steps.is_empty() || self.steps.len() > MAX_MOVES {
            return Err(INVALID.into());
        }
        let mut sources = HashMap::new();
        let mut targets = HashSet::new();
        for step in &self.steps {
            if (step.from.is_none() && step.to.is_none())
                || step.sha512.len() != 128
                || !step
                    .sha512
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                || !step.from.iter().chain(&step.to).all(|s| valid(s))
                || matches!((&step.from, &step.to), (Some(a), Some(b)) if !toggle(a,b))
            {
                return Err(INVALID.into());
            }
            if let Some(name) = &step.from {
                let key = archive::key(name);
                if targets.contains(&key) || sources.insert(key, step).is_some() {
                    return Err(COLLISION.into());
                }
            }
            if let Some(name) = &step.to {
                let key = archive::key(name);
                // Only a remove followed by an add may use the same path.
                if sources.get(&key).is_some_and(|prev| {
                    prev.to.is_some() || step.from.is_some() || prev.from != step.to
                }) || !targets.insert(key)
                {
                    return Err(COLLISION.into());
                }
            }
        }
        Ok(())
    }

    // Repeat the exact spelling check during recovery. A newly introduced
    // alias must never stand in for the original file after a restart.
    fn present<'a>(&'a self, store: &Store) -> Result<HashSet<&'a str>> {
        let names: HashMap<_, _> = self
            .steps
            .iter()
            .flat_map(|s| s.from.iter().chain(&s.to))
            .map(|name| (archive::key(name), name.as_str()))
            .collect();
        let mut present = HashSet::new();
        ensure_real(&store.live)?;
        for entry in fs::read_dir(&store.live).map_err(disk)? {
            let Ok(name) = entry.map_err(disk)?.file_name().into_string() else {
                continue;
            };
            if let Some(&expected) = names.get(&archive::key(&name)) {
                if expected != name {
                    return Err(COLLISION.into());
                }
                present.insert(expected);
            }
        }
        #[cfg(windows)]
        for &name in names.values() {
            if !present.contains(name) && regular(&store.live.join(name))? {
                return Err(COLLISION.into());
            }
        }
        Ok(present)
    }

    // Validate the entire change set before the first move.
    fn preflight(&self, store: &Store, reverse: bool) -> Result<()> {
        let mut present = self.present(store)?;
        for step in &self.steps {
            let source = if reverse { &step.to } else { &step.from };
            if source.as_deref().is_some_and(|name| !present.remove(name)) {
                return Err(CHANGED.into());
            }
        }
        if !present.is_empty() {
            return Err(COLLISION.into());
        }
        let mut vacated = HashSet::new();
        for n in 0..self.steps.len() {
            let i = if reverse { self.steps.len() - 1 - n } else { n };
            let (src, dest) = self.paths(store, i, reverse);
            if reverse || self.steps[i].from.is_some() {
                check(&src, &self.steps[i].sha512)?;
            }
            if !vacated.contains(&dest) && regular(&dest)? {
                return Err(COLLISION.into());
            }
            vacated.insert(src);
        }
        Ok(())
    }

    fn forward(&self, store: &Store) -> Result<()> {
        for (i, step) in self.steps.iter().enumerate() {
            let (src, dest) = self.paths(store, i, false);
            checked_move(&src, &dest, &step.sha512)?;
        }
        Ok(())
    }

    fn restore(&self, store: &Store) -> Result<()> {
        self.present(store)?;
        for (i, step) in self.steps.iter().enumerate().rev() {
            let (src, dest) = self.paths(store, i, true);
            if regular(&dest)? {
                // Already reversed, or the forward move never happened.
                check(&dest, &step.sha512)?;
            } else {
                checked_move(&src, &dest, &step.sha512)?;
            }
        }
        Ok(())
    }

    fn discard(&self, store: &Store, reverted: bool) {
        let dir = store.vault.join(&self.id);
        for (i, step) in self.steps.iter().enumerate() {
            if (reverted && step.from.is_none()) || (!reverted && step.to.is_none()) {
                let slot = dir.join(format!("{i}.bin"));
                if check(&slot, &step.sha512).is_ok() {
                    let _ = fs::remove_file(slot);
                }
            }
        }
        // Never delete a directory that still contains files.
        if ensure_real(&dir).is_ok() {
            let _ = fs::remove_dir(dir);
        }
    }
}

fn prepare(store: &Store, actions: Vec<Action>) -> Result<Batch> {
    if actions.is_empty() || actions.len() > MAX_MOVES {
        return Err("Выбери от 1 до 1024 файлов ZIP.".into());
    }
    let mut batch = Batch {
        id: uuid::Uuid::new_v4().simple().to_string(),
        steps: vec![],
    };
    let mut staging = Vec::new();
    for action in actions {
        let step = match action {
            Action::Add {
                source,
                file,
                sha512,
            } => {
                store.preview_file(&source)?;
                staging.push((batch.steps.len(), source));
                Step {
                    from: None,
                    to: Some(file),
                    sha512,
                }
            }
            Action::Change { from, to, sha512 } => Step {
                from: Some(from),
                to,
                sha512,
            },
        };
        batch.steps.push(step);
    }
    batch.validate()?;
    directory(&store.live)?;
    directory(&store.vault)?;
    let dir = store.vault.join(&batch.id);
    fs::create_dir(&dir).map_err(disk)?;
    let stage = || -> Result<()> {
        batch.preflight(store, false)?;
        for (i, src) in staging {
            store.preview_file(&src)?;
            let slot = batch.paths(store, i, false).0;
            let mut file = tempfile::NamedTempFile::new_in(&dir).map_err(disk)?;
            io::copy(&mut File::open(src).map_err(disk)?, &mut file).map_err(disk)?;
            file.as_file().sync_all().map_err(disk)?;
            check(file.path(), &batch.steps[i].sha512)?;
            file.persist_noclobber(slot).map_err(|e| disk(e.error))?;
        }
        Ok(())
    };
    if let Err(e) = stage() {
        batch.discard(store, true);
        return Err(e);
    }
    Ok(batch)
}

impl Book {
    fn recover(&mut self, store: &Store) -> Result<()> {
        if let Some(batch) = self.pending.take() {
            batch.restore(store)?;
            store.save(self)?;
            batch.discard(store, true);
        }
        Ok(())
    }
}

pub(super) fn recover(root: &Path, kind: Kind) -> Result<()> {
    let store = Store::new(root, kind);
    store.load()?.recover(&store)
}

pub(super) fn can_undo(root: &Path, kind: Kind) -> bool {
    Store::new(root, kind)
        .load()
        .is_ok_and(|b| b.pending.is_none() && !b.history.is_empty())
}

pub(super) fn undo(root: &Path, kind: Kind) -> Result<()> {
    let store = Store::new(root, kind);
    let mut book = store.load()?;
    if book.pending.is_some() {
        return book.recover(&store);
    }
    let batch = book.history.pop().ok_or(EMPTY)?;
    batch.preflight(&store, true)?;
    book.pending = Some(batch);
    store.save(&book)?;
    book.recover(&store)
}

pub(super) fn apply(root: &Path, kind: Kind, actions: Vec<Action>) -> Result<()> {
    let store = Store::new(root, kind);
    let mut book = store.load()?;
    book.recover(&store)?;
    book.pending = Some(prepare(&store, actions)?);
    if let Err(e) = store.save(&book) {
        if let Some(batch) = &book.pending {
            batch.discard(&store, true);
        }
        return Err(e);
    }
    let mut commit = || -> Result<()> {
        let batch = book.pending.take().ok_or(INVALID)?;
        batch.forward(&store)?;
        book.history.push(batch);
        let expired = (book.history.len() > LIMIT).then(|| book.history.remove(0));
        store.save(&book)?;
        if let Some(old) = expired {
            old.discard(&store, false);
        }
        Ok(())
    };
    if let Err(e) = commit() {
        recover(root, kind).map_err(|msg| format!("Не удалось вернуть прежние пакеты. {msg}"))?;
        return Err(e);
    }
    Ok(())
}

#[cfg(test)]
mod tests;
