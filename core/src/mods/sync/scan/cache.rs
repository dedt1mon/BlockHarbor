//! Only descriptor summaries, file digests and previously resolved sides. The index
//! never supplies a filesystem path. Content is always rehashed before authorizing a change.
use super::{Candidate, Summary};
use crate::{profiles, Result};
use bh_sync::Side;
use rusqlite::{params, Connection, OptionalExtension};
use std::path::Path;

const CACHE: &str = "Не удалось обновить индекс синхронизации модов.";

pub(super) struct Index(Connection);

impl Index {
    pub fn open(data: &Path) -> Result<Self> {
        let db = profiles::open(data)?;
        db.execute_batch(
            "CREATE TABLE IF NOT EXISTS bh11_sync_index(
                profile TEXT NOT NULL, file TEXT NOT NULL, stamp TEXT NOT NULL,
                summary TEXT NOT NULL, PRIMARY KEY(profile,file));
             CREATE TABLE IF NOT EXISTS bh11_sync_sides(
                sha TEXT PRIMARY KEY, side TEXT NOT NULL);",
        )
        .map_err(|_| CACHE)?;
        Ok(Self(db))
    }

    pub fn lookup(&self, profile: &str, item: &Candidate) -> Result<Option<Summary>> {
        let Some(stamp) = &item.stamp else {
            return Ok(None);
        };
        let row: Option<String> = self
            .0
            .prepare_cached(
                "SELECT summary FROM bh11_sync_index
             WHERE profile=?1 AND file=?2 AND stamp=?3 AND length(summary)<=262144",
            )
            .map_err(|_| CACHE)?
            .query_row(params![profile, item.key, stamp], |r| r.get(0))
            .optional()
            .map_err(|_| CACHE)?;
        Ok(row
            .and_then(|s| serde_json::from_str::<Summary>(&s).ok())
            .filter(|s| {
                s.sha512.len() == 128
                    && s.sha1.len() == 40
                    && s.sha512
                        .bytes()
                        .chain(s.sha1.bytes())
                        .all(|b| b.is_ascii_hexdigit())
                    && s.ids.len() + s.embedded.len() <= 1024
            }))
    }

    pub fn store(
        &mut self,
        profile: &str,
        rows: &[(usize, Summary)],
        files: &[Candidate],
    ) -> Result<()> {
        if rows.is_empty() {
            return Ok(());
        }
        let tx = self.0.transaction().map_err(|_| CACHE)?;
        {
            let mut query = tx
                .prepare(
                    "INSERT OR REPLACE INTO bh11_sync_index(profile,file,stamp,summary)
                 VALUES(?1,?2,?3,?4)",
                )
                .map_err(|_| CACHE)?;
            for (index, summary) in rows {
                let item = &files[*index];
                if let Some(stamp) = &item.stamp {
                    query
                        .execute(params![
                            profile,
                            item.key,
                            stamp,
                            serde_json::to_string(summary).map_err(|_| CACHE)?
                        ])
                        .map_err(|_| CACHE)?;
                }
            }
        }
        tx.execute(
            "DELETE FROM bh11_sync_index WHERE rowid IN
             (SELECT rowid FROM bh11_sync_index ORDER BY rowid DESC LIMIT -1 OFFSET 8192)",
            [],
        )
        .map_err(|_| CACHE)?;
        tx.commit().map_err(|_| CACHE.into())
    }

    /// Local Modrinth metadata is optional. Do not query a remote registry just to enter
    /// an existing room. The declared digest, size and project-bound CDN path are
    /// independently checked before a URL can be added to the wire manifest.
    pub fn origin(&self, digest: &str, size: u64) -> Option<crate::mods::api::Version> {
        let raw: String = self
            .0
            .prepare_cached(
                "SELECT version FROM bh5_mod_sources WHERE sha=?1 AND length(version)<=1048576",
            )
            .ok()?
            .query_row([digest], |row| row.get(0))
            .ok()?;
        let version: crate::mods::api::Version = serde_json::from_str(&raw).ok()?;
        version
            .files
            .iter()
            .any(|f| f.sha512.eq_ignore_ascii_case(digest) && f.size == size)
            .then_some(version)
    }

    pub fn side(&self, digest: &str) -> Result<Side> {
        let row: Option<String> = self
            .0
            .prepare_cached("SELECT side FROM bh11_sync_sides WHERE sha=?1 AND length(side)<=16")
            .map_err(|_| CACHE)?
            .query_row([digest], |r| r.get(0))
            .optional()
            .map_err(|_| CACHE)?;
        Ok(row
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default())
    }

    pub fn remember_sides(&mut self, rows: &[(&str, Side)]) -> Result<()> {
        if rows.is_empty() {
            return Ok(());
        }
        let tx = self.0.transaction().map_err(|_| CACHE)?;
        for (sha, side) in rows {
            tx.execute(
                "INSERT OR REPLACE INTO bh11_sync_sides(sha,side) VALUES(?1,?2)",
                params![sha, serde_json::to_string(side).map_err(|_| CACHE)?],
            )
            .map_err(|_| CACHE)?;
        }
        tx.execute(
            "DELETE FROM bh11_sync_sides WHERE rowid IN
             (SELECT rowid FROM bh11_sync_sides ORDER BY rowid DESC LIMIT -1 OFFSET 8192)",
            [],
        )
        .map_err(|_| CACHE)?;
        tx.commit().map_err(|_| CACHE.into())
    }
}
