//! Sync operations use the existing journal format and the same ten-entry
//! history as updates. A dedicated tag in the ID distinguishes their wider
//! (but still confined) path grammar and their own confirmation command.
use super::{
    commit_verified, ledger, prepare_named, regular, undo_checked, Action, Batch, Book, Undo,
    CHANGED, INVALID,
};
use crate::{file_identity, safe_rel, Result};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

const TAG: u8 = b'b';

fn new_id() -> String {
    // v4 is reserved for ordinary edits and v8 for release updates. Keep
    // the same 32 lowercase hex characters, with a different tag nibble.
    let mut bytes = *uuid::Uuid::new_v4().as_bytes();
    bytes[6] = 0xb0 | (bytes[6] & 15);
    hex::encode(bytes)
}

pub(super) fn valid(name: &str) -> bool {
    if !safe_rel(name)
        || name.split('/').any(|s| {
            s.split('.')
                .next()
                .unwrap_or_default()
                .trim_end()
                .eq_ignore_ascii_case("clock$")
        })
    {
        return false;
    }
    let leaf = name
        .rsplit('/')
        .next()
        .unwrap_or_default()
        .to_ascii_lowercase();
    let active = leaf.strip_suffix(".disabled").unwrap_or(&leaf);
    active
        .strip_suffix(".jar")
        .or_else(|| active.strip_suffix(".zip"))
        .is_some_and(|stem| !stem.trim_matches([' ', '.']).is_empty())
}

impl Batch {
    pub(super) fn is_sync(&self) -> bool {
        self.id.as_bytes().get(12) == Some(&TAG)
    }

    pub(super) fn validate_sync(&self) -> Result<()> {
        // Only active files can be quarantined or installed. A rename is
        // strictly an enable, never a way to rewrite an unrelated file.
        for step in &self.moves {
            let active = |s: &str| !s.to_ascii_lowercase().ends_with(".disabled");
            match (step.from.as_deref(), step.to.as_deref()) {
                (Some(src), None) if active(src) => {}
                (None, Some(dst)) if active(dst) => {}
                (Some(src), Some(dst))
                    if active(dst)
                        && src
                            .strip_prefix(dst)
                            .is_some_and(|suffix| suffix.eq_ignore_ascii_case(".disabled")) => {}
                _ => return Err(INVALID.into()),
            }
        }
        Ok(())
    }

    pub(super) fn sync_token(&self, root: &Path) -> Result<String> {
        let path = ledger(root);
        let id = fs::metadata(&path)
            .ok()
            .and_then(|m| file_identity(&path, &m));
        let binding = serde_json::to_vec(&("sync-undo-v1", self, id)).map_err(|_| INVALID)?;
        Ok(hex::encode(Sha256::digest(binding)))
    }
}

/// A second pass through every local source binds the filesystem operation
/// to the approved plan, even if a mod was edited while staging downloads.
/// The final scan runs before the transaction becomes visible in history.
pub(in crate::mods) fn apply_sync_checked(
    root: &Path,
    actions: Vec<Action>,
    expected: &HashMap<String, String>,
    verify: impl FnOnce() -> Result<()>,
) -> Result<()> {
    commit_verified(
        root,
        || {
            let batch = prepare_named(root, actions, new_id())?;
            if batch.moves.iter().any(|m| {
                m.from
                    .as_ref()
                    .is_some_and(|name| expected.get(name) != Some(&m.sha512))
            }) {
                batch.discard(root, true);
                return Err(CHANGED.into());
            }
            Ok(batch)
        },
        verify,
    )
}

pub(in crate::mods) fn last_sync(root: &Path) -> Option<String> {
    let book = Book::load(root).ok()?;
    let batch = book.history.last()?;
    if book.pending.is_some() || !batch.is_sync() {
        return None;
    }
    batch.sync_token(root).ok()
}

pub(in crate::mods) fn undo_sync(root: &Path, token: &str) -> Result<()> {
    undo_checked(root, Undo::Sync(token))
}

/// Return committed quarantine records only. Never enumerate unmanaged files
/// or trust a digest from disk for installation: selected slots are copied
/// and rehashed during preparation, leaving the original history untouched.
pub(in crate::mods) fn sync_trash(root: &Path) -> Result<Vec<(String, PathBuf, String)>> {
    let book = Book::load(root)?;
    let mut files = vec![];
    for batch in book.history.iter().rev() {
        for (i, step) in batch.moves.iter().enumerate() {
            if step.to.is_some() {
                continue;
            }
            let name = step.from.as_deref().ok_or(INVALID)?;
            let slot = batch.paths(root, i).1;
            if regular(&slot)? {
                let display = name.rsplit('/').next().ok_or(INVALID)?;
                files.push((display.to_owned(), slot, step.sha512.clone()));
            }
        }
    }
    Ok(files)
}
