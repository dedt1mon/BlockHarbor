//! Leave the v1 transaction format intact. UUIDv4 identifies an ordinary
//! operation. UUIDv8 identifies an update and binds a small, optional receipt
//! to this exact operation. Paths and file digests always come from the ledger.
use super::{
    commit_batch, prepare_named, regular, undo_checked, Action, Batch, INVALID, MAX_MOVES,
};
use crate::{disk, file_identity, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

const MAX_RECEIPT: u64 = 2 * 1024 * 1024;
pub(super) const EXPIRED: &str =
    "Последняя операция с модами изменилась. Открой список и подтверди откат заново.";

#[derive(Clone, Debug, Serialize, Deserialize, Eq, PartialEq)]
#[serde(deny_unknown_fields)]
pub(in crate::mods) struct Update {
    pub from: String,
    pub to: String,
    pub before: String,
    pub after: String,
}

#[derive(Debug, Serialize)]
pub(in crate::mods) struct Rollback {
    pub token: String,
    pub updates: Vec<Update>,
    pub added: Vec<String>,
    pub enabled: Vec<String>,
    pub reenabled: Vec<String>,
}

// Versions are labels, never filenames or instructions. The nonce keeps
// successive installations of the very same versions distinct.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    nonce: String,
    versions: Vec<(String, String)>,
}

fn label(version: &str) -> String {
    let v = version.trim();
    if v.is_empty()
        || v.chars()
            .any(|c| c.is_control() || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))
    {
        return "—".into();
    }
    v.chars().take(128).collect()
}

fn receipt_id(data: &[u8]) -> String {
    let mut bytes = [0; 16];
    bytes.copy_from_slice(&Sha256::digest(data)[..16]);
    bytes[6] = (bytes[6] & 15) | 0x80;
    bytes[8] = (bytes[8] & 63) | 0x80;
    hex::encode(bytes)
}

// Always pair removed and installed files. This guarantees a complete
// description of the rollback even if a receipt is lost. Remaining actions
// can only add or re-enable dependencies, never remove unrelated files.
fn order(actions: Vec<Action>, updates: &[Update]) -> Result<Vec<Action>> {
    if updates.is_empty() || actions.len() > MAX_MOVES || updates.len() > actions.len() / 2 {
        return Err(INVALID.into());
    }
    let mut removed = BTreeMap::new();
    let mut added = BTreeMap::new();
    for action in actions {
        let (table, name) = match &action {
            Action::Remove { name } => (&mut removed, name),
            Action::Rename { to, .. } => (&mut added, to),
            Action::Add { name, .. } => (&mut added, name),
        };
        if table.insert(name.clone(), action).is_some() {
            return Err(INVALID.into());
        }
    }
    let mut ordered = Vec::new();
    for row in updates {
        ordered.push(removed.remove(&row.from).ok_or(INVALID)?);
        ordered.push(added.remove(&row.to).ok_or(INVALID)?);
    }
    if !removed.is_empty() {
        return Err(INVALID.into());
    }
    ordered.extend(added.into_values());
    Ok(ordered)
}

impl Batch {
    pub(super) fn is_update(&self) -> bool {
        self.id.as_bytes().get(12) == Some(&b'8')
    }

    pub(super) fn validate_update(&self) -> Result<()> {
        let jar = |name: &str| name.to_ascii_lowercase().ends_with(".jar");
        let mut i = 0;
        let mut dependencies = false;
        while i < self.moves.len() {
            let mut item = &self.moves[i];
            if item.to.is_none() {
                if dependencies || !item.from.as_deref().is_some_and(jar) {
                    return Err(INVALID.into());
                }
                i += 1;
                item = self.moves.get(i).ok_or(INVALID)?;
            } else {
                if i == 0 {
                    return Err(INVALID.into());
                }
                dependencies = true;
            }
            let target = item.to.as_deref().filter(|s| jar(s)).ok_or(INVALID)?;
            if item
                .from
                .as_ref()
                .is_some_and(|from| !from.eq_ignore_ascii_case(&format!("{target}.disabled")))
            {
                return Err(INVALID.into());
            }
            i += 1;
        }
        Ok(())
    }

    fn receipt_path(&self, root: &Path) -> PathBuf {
        self.trash(root).join("update-v1.json")
    }

    fn read_receipt(&self, root: &Path) -> Option<Receipt> {
        let path = self.receipt_path(root);
        if !regular(&path).ok()? {
            return None;
        }
        let mut bytes = Vec::new();
        File::open(path)
            .ok()?
            .take(MAX_RECEIPT + 1)
            .read_to_end(&mut bytes)
            .ok()?;
        if bytes.len() as u64 > MAX_RECEIPT || receipt_id(&bytes) != self.id {
            return None;
        }
        let receipt: Receipt = serde_json::from_slice(&bytes).ok()?;
        (receipt.versions.len() == self.moves.iter().filter(|m| m.to.is_none()).count())
            .then_some(receipt)
    }

    pub(super) fn discard_update_receipt(&self, root: &Path) {
        if self.read_receipt(root).is_some() {
            let _ = fs::remove_file(self.receipt_path(root));
        }
    }

    fn stage_receipt(&self, root: &Path, bytes: &[u8]) -> Result<()> {
        let mut tmp = tempfile::NamedTempFile::new_in(self.trash(root)).map_err(disk)?;
        tmp.write_all(bytes).map_err(disk)?;
        tmp.as_file().sync_all().map_err(disk)?;
        tmp.persist_noclobber(self.receipt_path(root))
            .map_err(|e| disk(e.error))?;
        Ok(())
    }

    pub(super) fn rollback_preview(&self, root: &Path) -> Result<Rollback> {
        let metadata = self.read_receipt(root);
        let mut preview = Rollback {
            token: String::new(),
            updates: Vec::new(),
            added: Vec::new(),
            enabled: Vec::new(),
            reenabled: Vec::new(),
        };
        let mut moves = self.moves.iter();
        while let Some(step) = moves.next() {
            if let Some(target) = &step.to {
                if step.from.is_some() {
                    preview.enabled.push(target.clone())
                } else {
                    preview.added.push(target.clone())
                }
                continue;
            }
            let target = moves.next().ok_or(INVALID)?;
            if target.from.is_some() {
                preview.reenabled.push(target.to.clone().ok_or(INVALID)?);
            }
            let previous = metadata
                .as_ref()
                .and_then(|r| r.versions.get(preview.updates.len()));
            preview.updates.push(Update {
                from: step.from.clone().ok_or(INVALID)?,
                to: target.to.clone().ok_or(INVALID)?,
                before: previous.map_or_else(|| "—".into(), |v| label(&v.0)),
                after: previous.map_or_else(|| "—".into(), |v| label(&v.1)),
            });
        }
        // A preview cannot be replayed against a later operation, even if a
        // subsequent undo has made the same update topmost again.
        let ledger = super::ledger(root);
        let identity = fs::metadata(&ledger)
            .ok()
            .and_then(|m| file_identity(&ledger, &m));
        let binding = serde_json::to_vec(&(self, identity, &preview)).map_err(|_| INVALID)?;
        preview.token = hex::encode(Sha256::digest(binding));
        Ok(preview)
    }
}

pub(in crate::mods) fn apply_update(
    root: &Path,
    actions: Vec<Action>,
    updates: Vec<Update>,
) -> Result<()> {
    let actions = order(actions, &updates)?;
    let receipt = Receipt {
        nonce: uuid::Uuid::new_v4().simple().to_string(),
        versions: updates
            .iter()
            .map(|u| (label(&u.before), label(&u.after)))
            .collect(),
    };
    let bytes = serde_json::to_vec(&receipt).map_err(|_| INVALID)?;
    if bytes.len() as u64 > MAX_RECEIPT {
        return Err(INVALID.into());
    }
    commit_batch(root, || {
        let batch = prepare_named(root, actions, receipt_id(&bytes))?;
        if let Err(e) = batch.stage_receipt(root, &bytes) {
            batch.discard(root, true);
            return Err(e);
        }
        Ok(batch)
    })
}

pub(in crate::mods) fn last_update(root: &Path) -> Option<Rollback> {
    let book = super::Book::load(root).ok()?;
    let batch = book.history.last()?;
    if book.pending.is_some() || !batch.is_update() {
        return None;
    }
    batch.rollback_preview(root).ok()
}

pub(in crate::mods) fn rollback(root: &Path, token: &str) -> Result<()> {
    undo_checked(root, super::Undo::Update(token))
}
