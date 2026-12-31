//! Actual play connections only. The database contains display names and
//! per-installation, account-scoped digests, never Steam IDs, lobby codes,
//! ports or transport handles. A name alone never authorizes an invite.
use super::{json, profiles, Profile, Result, Value, DENIED};
use rusqlite::{params, Connection, OptionalExtension};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    path::{Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

const ERROR: &str = "VISIT_HISTORY";
const LIMIT: usize = 50;
const RECENT_MS: i64 = 24 * 60 * 60 * 1000;
const CHECKPOINT_MS: i64 = 5 * 60 * 1000;

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as i64
}
const GUESTS: usize = bh_tunnel::MAX_GUESTS as usize;
const SERVER: &str = "BlockHarbor · Steam";

// Watchers also run in the tray. Changes to another lobby are reflected in
// the selected room without rescanning SQLite on every UI poll.
static REVISION: AtomicU64 = AtomicU64::new(0);
pub(super) fn revision() -> u64 {
    REVISION.load(Ordering::Relaxed)
}

fn number(value: &str) -> Option<u64> {
    if value.is_empty() || value.starts_with('0') || !value.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    value.parse().ok()
}
fn id(v: &Value) -> Option<u64> {
    number(v.as_str()?)
}

#[derive(Default, Clone)]
pub(super) struct Directory {
    owner: Option<u64>,
    friends: Vec<u64>,
}
impl Directory {
    // Only consume snapshots from our Steam worker. A WebView command cannot
    // substitute its own contacts, account or display-name-to-ID mapping.
    pub(super) fn from_state(state: &Value) -> Self {
        let Some(owner) = id(&state["selfId"]) else {
            return Self::default();
        };
        Self {
            owner: Some(owner),
            friends: state["contacts"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|f| id(&f["id"]))
                .filter(|&peer| peer != owner)
                .collect(),
        }
    }

    pub(super) fn accepts_group(&self, owner: &str, peers: &[String]) -> bool {
        self.owner.is_some()
            && number(owner) == self.owner
            && (1..=GUESTS).contains(&peers.len())
            && peers.iter().all(|peer| number(peer).is_some())
        // The Steam worker checks current membership and friendship again,
        // allowing the other recipients to succeed after a status change.
    }
    fn resolve(&self, account: &str) -> HashMap<String, u64> {
        self.friends
            .iter()
            .map(|&peer| (key(account, peer), peer))
            .collect()
    }
}

fn db(data: &Path) -> Result<Connection> {
    let mut db = profiles::open(data)?;
    // Retry on the next poll rather than delay tunnel and invite controls.
    db.busy_timeout(std::time::Duration::from_millis(25))
        .map_err(|_| ERROR)?;
    db.execute_batch(
        "PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS server_visits(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game TEXT NOT NULL, loader TEXT NOT NULL, profile TEXT NOT NULL,
        server TEXT NOT NULL, host TEXT NOT NULL, guest TEXT NOT NULL, visited INTEGER NOT NULL,
        UNIQUE(game, loader, profile, server, host, guest));
        CREATE TABLE IF NOT EXISTS steam_history_key(
        id INTEGER PRIMARY KEY CHECK(id=1), salt TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS steam_visits(
        id INTEGER PRIMARY KEY AUTOINCREMENT, revision TEXT UNIQUE NOT NULL, account TEXT NOT NULL,
        game TEXT NOT NULL, loader TEXT NOT NULL, profile TEXT NOT NULL, profile_id TEXT NOT NULL,
        host TEXT NOT NULL, visited INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS steam_participants(
        session INTEGER NOT NULL REFERENCES steam_visits(id) ON DELETE CASCADE,
        person TEXT NOT NULL, name TEXT NOT NULL, guest TEXT NOT NULL, eligible INTEGER NOT NULL,
        PRIMARY KEY(session,person));
        CREATE TABLE IF NOT EXISTS steam_pins(
        account TEXT NOT NULL, person TEXT NOT NULL, UNIQUE(account,person));",
    )
    .map_err(|_| ERROR)?;
    // Migrate before the first clear as well as the first read. The table
    // itself marks completion, so expired rows cannot return from history.
    let exists =
        |db: &Connection| {
            db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='table' AND name='steam_recent')",
        [], |r| r.get::<_,bool>(0)).map_err(|_| ERROR)
        };
    if !exists(&db)? {
        let tx = db
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
            .map_err(|_| ERROR)?;
        if !exists(&tx)? {
            tx.execute_batch(
                "CREATE TABLE steam_recent(
                account TEXT NOT NULL, person TEXT NOT NULL, profile_id TEXT NOT NULL,
                played INTEGER NOT NULL, PRIMARY KEY(account,person));
                CREATE INDEX steam_recent_time ON steam_recent(played);",
            )
            .map_err(|_| ERROR)?;
            let now = now_ms();
            tx.execute(
                "INSERT OR IGNORE INTO steam_recent(account,person,profile_id,played)
                SELECT v.account,p.person,v.profile_id,v.visited FROM steam_visits v
                JOIN steam_participants p ON p.session=v.id
                WHERE p.eligible=1 AND v.visited>?1 AND v.visited<=?2
                ORDER BY v.visited DESC, v.id DESC, p.rowid",
                params![now - RECENT_MS, now],
            )
            .map_err(|_| ERROR)?;
        }
        tx.commit().map_err(|_| ERROR)?;
    }
    Ok(db)
}

fn key(scope: &str, id: u64) -> String {
    hex::encode(
        Sha256::new()
            .chain_update(scope.as_bytes())
            .chain_update(id.to_le_bytes())
            .finalize(),
    )
}

fn account(db: &Connection, owner: Option<u64>) -> Result<String> {
    let Some(owner) = owner else {
        return Ok(String::new());
    };
    let read = || {
        db.query_row("SELECT salt FROM steam_history_key WHERE id=1", [], |r| {
            r.get::<_, String>(0)
        })
        .optional()
        .map_err(|_| ERROR)
    };
    let salt = match read()? {
        Some(salt) => salt,
        None => {
            db.execute(
                "INSERT OR IGNORE INTO steam_history_key VALUES (1,hex(randomblob(32)))",
                [],
            )
            .map_err(|_| ERROR)?;
            read()?.ok_or(ERROR)?
        }
    };
    Ok(key(&salt, owner))
}

pub(super) fn pins(
    data: &Path,
    directory: &Directory,
    change: Option<(&str, &str, bool)>,
) -> Result<Value> {
    if directory.owner.is_none() && change.is_none() {
        return Ok(json!([]));
    }
    let db = db(data)?;
    let account = account(&db, directory.owner)?;
    if let Some((owner, peer, pinned)) = change {
        let peer = number(peer).ok_or(DENIED)?;
        if directory.owner.is_none()
            || directory.owner != number(owner)
            || !directory.friends.contains(&peer)
        {
            return Err(DENIED.into());
        }
        let sql = if pinned {
            "INSERT OR IGNORE INTO steam_pins (account,person) VALUES(?1,?2)"
        } else {
            "DELETE FROM steam_pins WHERE account=?1 AND person=?2"
        };
        db.execute(sql, params![account, key(&account, peer)])
            .map_err(|_| ERROR)?;
    }
    let contacts = directory.resolve(&account);
    let mut statement = db
        .prepare("SELECT person FROM steam_pins WHERE account=?1 ORDER BY rowid DESC")
        .map_err(|_| ERROR)?;
    let mut ids = vec![];
    for row in statement
        .query_map([account], |row| row.get::<_, String>(0))
        .map_err(|_| ERROR)?
    {
        if let Some(peer) = contacts.get(&row.map_err(|_| ERROR)?) {
            ids.push(peer.to_string());
        }
    }
    Ok(json!(ids))
}

// No display names, room identifiers or raw Steam IDs are stored in this
// list. Resolve each digest against the current worker's friend directory.
pub(super) fn recent(data: &Path, directory: &Directory, owner: &str) -> Result<Value> {
    if directory.owner.is_none() || number(owner) != directory.owner {
        return Err(DENIED.into());
    }
    recent_at(data, directory, now_ms())
}

fn recent_at(data: &Path, directory: &Directory, now: i64) -> Result<Value> {
    let db = db(data)?;
    let account = account(&db, directory.owner)?;
    let contacts = directory.resolve(&account);
    db.execute(
        "DELETE FROM steam_recent WHERE played<=?1",
        [now - RECENT_MS],
    )
    .map_err(|_| ERROR)?;
    let mut stmt = db
        .prepare(
            "SELECT person,profile_id,played FROM steam_recent
        WHERE account=?1 AND played>?2 ORDER BY played DESC,rowid",
        )
        .map_err(|_| ERROR)?;
    let rows = stmt
        .query_map(params![account, now - RECENT_MS], |r| {
            let peer = r.get::<_, String>(0)?;
            let profile = r.get::<_, String>(1)?;
            let played = r.get::<_, i64>(2)?;
            Ok(contacts.get(&peer).map(|id| {
                json!({"id":id.to_string(),"profileId":profile,
            "expires":played.saturating_add(RECENT_MS)})
            }))
        })
        .map_err(|_| ERROR)?;
    let mut players = Vec::new();
    for row in rows {
        if let Some(value) = row.map_err(|_| ERROR)? {
            players.push(value);
        }
    }
    Ok(Value::Array(players))
}

pub(super) fn list(data: &Path, directory: &Directory) -> Result<Value> {
    let db = db(data)?;
    let owner = account(&db, directory.owner)?;
    let contacts = directory.resolve(&owner);
    // Preserve R53 rows as display-only records. No inference by name,
    // even if a current Steam contact has the same nickname.
    let mut statement = db
        .prepare(
            "SELECT CAST(id AS TEXT),game,loader,profile,server,host,guest,visited,'',NULL
        FROM server_visits
        UNION ALL
        SELECT revision,game,loader,profile,?1,host,'',visited,profile_id,id
        FROM steam_visits WHERE account=?2
        ORDER BY 8 DESC, 10 DESC LIMIT ?3",
        )
        .map_err(|_| ERROR)?;
    let mut participants = db
        .prepare(
            "SELECT person,name,guest,eligible FROM steam_participants
         WHERE session=?1 ORDER BY rowid LIMIT ?2",
        )
        .map_err(|_| ERROR)?;
    let rows = statement
        .query_map(params![SERVER, owner, LIMIT], |row| {
            let mut peers = vec![];
            let mut guest = row.get::<_, String>(6)?;
            if let Some(session) = row.get::<_, Option<i64>>(9)? {
                let mut guests = Vec::new();
                let mut entries = participants.query(params![session, GUESTS])?;
                while let Some(person) = entries.next()? {
                    guests.push(person.get::<_, String>(2)?);
                    if person.get::<_, bool>(3)? {
                        if let Some(peer) = contacts.get(&person.get::<_, String>(0)?) {
                            peers.push(
                                json!({"id":peer.to_string(),"name":person.get::<_,String>(1)?}),
                            );
                        }
                    }
                }
                guest = guests.join(", ");
            }
            Ok(json!({
                "id":row.get::<_,String>(0)?, "version":row.get::<_,String>(1)?,
                "loader":row.get::<_,String>(2)?, "profile":row.get::<_,String>(3)?,
                "server":row.get::<_,String>(4)?, "host":row.get::<_,String>(5)?,
                "guest":guest,"visited":row.get::<_,i64>(7)?,
                "profileId":row.get::<_,String>(8)?, "peers":peers
            }))
        })
        .map_err(|_| ERROR)?;
    Ok(Value::Array(
        rows.collect::<rusqlite::Result<_>>().map_err(|_| ERROR)?,
    ))
}

// Only clear displayed revisions. A new participant joining between the
// render and the click creates a fresh revision which survives the click.
pub(super) fn clear(data: &Path, directory: &Directory, keys: &[String]) -> Result<Value> {
    if keys.is_empty() || keys.len() > LIMIT {
        return Err(ERROR.into());
    }
    let mut db = db(data)?;
    let owner = account(&db, directory.owner)?;
    let tx = db.transaction().map_err(|_| ERROR)?;
    for rev in keys {
        if rev.starts_with('s')
            && rev.len() == 33
            && rev[1..].bytes().all(|b| b.is_ascii_hexdigit())
        {
            tx.execute(
                "DELETE FROM steam_visits WHERE revision=?1 AND account=?2",
                params![rev, owner],
            )
            .map_err(|_| ERROR)?;
        } else {
            let legacy = rev.parse::<i64>().ok().filter(|n| *n > 0).ok_or(ERROR)?;
            tx.execute("DELETE FROM server_visits WHERE id=?1", [legacy])
                .map_err(|_| ERROR)?;
        }
    }
    tx.commit().map_err(|_| ERROR)?;
    REVISION.fetch_add(1, Ordering::Relaxed);
    list(data, directory)
}

pub(super) struct Tracker {
    data: PathBuf,
    profile: Profile,
    owner: Option<u64>,
    seen: HashSet<String>,
    playing: HashSet<u64>,
    checkpoint: i64,
    revoked: HashSet<u64>,
    session: Option<i64>,
}

struct Play {
    peer: u64,
    name: String,
    guest: String,
}

fn display(value: &Value) -> String {
    value
        .as_str()
        .unwrap_or_default()
        .trim()
        .chars()
        .filter(|c| !c.is_control())
        .take(128)
        .collect()
}
impl Tracker {
    pub(super) fn new(data: &Path, profile: &Profile) -> Self {
        Self {
            data: data.into(),
            profile: super::super::join::lan_client(profile, true, None)
                .unwrap_or_else(|| profile.clone()),
            owner: None,
            seen: HashSet::new(),
            playing: HashSet::new(),
            checkpoint: 0,
            revoked: HashSet::new(),
            session: None,
        }
    }

    pub(super) fn observe(&mut self, state: &mut Value) {
        let visits = state.as_object_mut().and_then(|obj| obj.remove("_visits"));
        let (Some(Value::Array(visits)), Some(owner)) = (visits, id(&state["selfId"])) else {
            return;
        };
        if *self.owner.get_or_insert(owner) != owner {
            return;
        }
        let host = display(&state["name"]);
        let revoked: HashSet<u64> = state["removed"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(id)
            .collect();
        let removed: Vec<u64> = revoked.difference(&self.revoked).copied().collect();
        let mut active = HashSet::new();
        let mut newcomers = Vec::new();
        let mut present = HashSet::new();
        for entry in visits {
            let Some(stream) = entry["stream"].as_str().filter(|s| !s.is_empty()) else {
                continue;
            };
            let Some(peer) = id(&entry["peer"]) else {
                continue;
            };
            let guest = display(&entry["guest"]);
            let name = display(&entry["name"]);
            if peer == owner
                || revoked.contains(&peer)
                || host.is_empty()
                || guest.is_empty()
                || name.is_empty()
                || !active.insert(stream.to_owned())
            {
                continue;
            }
            present.insert(peer);
            if !self.seen.contains(stream) {
                newcomers.push(Play { peer, name, guest });
            }
        }
        // An unchanged status poll is not a new visit. For long games only
        // checkpoint real play streams and record the end of a session.
        let now = now_ms();
        if !newcomers.is_empty()
            || !removed.is_empty()
            || self.playing != present
            || (!present.is_empty() && now - self.checkpoint >= CHECKPOINT_MS)
        {
            let Ok(session) = self.record(owner, &host, newcomers, &removed, &present) else {
                return;
            };
            self.session = session;
            self.playing = present;
            self.checkpoint = now;
            REVISION.fetch_add(1, Ordering::Relaxed);
        }
        self.seen = active;
        self.revoked = revoked;
    }

    fn record(
        &self,
        owner: u64,
        host: &str,
        guests: Vec<Play>,
        removed: &[u64],
        present: &HashSet<u64>,
    ) -> Result<Option<i64>> {
        let mut db = db(&self.data)?;
        let account = account(&db, Some(owner))?;
        let tx = db.transaction().map_err(|_| ERROR)?;
        let now = now_ms();
        // UPDATE only. A stale room must never restore a kicked player.
        for &peer in &self.playing {
            tx.execute(
                "UPDATE steam_recent SET played=max(played,?1)
                WHERE account=?2 AND person=?3 AND profile_id=?4",
                params![now, account, key(&account, peer), self.profile.id],
            )
            .map_err(|_| ERROR)?;
        }
        tx.execute(
            "DELETE FROM steam_recent WHERE played<=?1",
            [now - RECENT_MS],
        )
        .map_err(|_| ERROR)?;
        for &peer in removed {
            tx.execute(
                "DELETE FROM steam_recent WHERE account=?1 AND person=?2",
                params![account, key(&account, peer)],
            )
            .map_err(|_| ERROR)?;
            // Never let a past group invitation undo a kick, even after restart.
            // Old display names remain historical facts only.
            tx.execute(
                "UPDATE steam_participants SET eligible=0 WHERE person=?1 AND session IN
                (SELECT id FROM steam_visits WHERE account=?2)",
                params![key(&account, peer), account],
            )
            .map_err(|_| ERROR)?;
        }
        if guests.is_empty() {
            tx.commit().map_err(|_| ERROR)?;
            return Ok(self.session);
        }
        let revision = format!("s{}", uuid::Uuid::new_v4().simple());
        let active = tx
            .execute(
                "UPDATE steam_visits SET revision=?1, visited=?2, host=?3
            WHERE id=?4 AND account=?5",
                params![revision, now, host, self.session, account],
            )
            .map_err(|_| ERROR)?;
        let session = if active == 1 {
            self.session.ok_or(ERROR)?
        } else {
            let p = &self.profile;
            tx.execute(
                "INSERT INTO steam_visits(revision,account,game,loader,profile,profile_id,host,visited)
                VALUES(?1,?2,?3,?4,?5,?6,?7,?8)",
                params![revision, account, p.version, p.loader, p.name, p.id, host, now],
            ).map_err(|_| ERROR)?;
            tx.last_insert_rowid()
        };
        for play in guests {
            let person = key(&account, play.peer);
            tx.execute(
                "INSERT OR REPLACE INTO steam_recent(account,person,profile_id,played)
                VALUES(?1,?2,?3,?4)",
                params![account, person, self.profile.id, now],
            )
            .map_err(|_| ERROR)?;
            tx.execute(
                "INSERT OR REPLACE INTO steam_participants(session,person,name,guest,eligible)
                VALUES(?1,?2,?3,?4,1)",
                params![session, person, play.name, play.guest],
            )
            .map_err(|_| ERROR)?;
        }
        // A world can outlive several shifts of players. Keep current players
        // first, then the most recent departures. A returning player gets a
        // new rowid. Never reinsert a stream that the user already cleared.
        let mut roster = tx
            .prepare("SELECT rowid,person FROM steam_participants WHERE session=?1 ORDER BY eligible DESC,rowid DESC")
            .map_err(|_| ERROR)?
            .query_map([session], |r| Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?)))
            .map_err(|_| ERROR)?
            .collect::<rusqlite::Result<Vec<_>>>().map_err(|_| ERROR)?;
        if roster.len() > GUESTS {
            let active: HashSet<_> = present.iter().map(|&peer| key(&account, peer)).collect();
            roster.sort_by_key(|(_, person)| !active.contains(person));
            for (row, _) in &roster[GUESTS..] {
                tx.execute("DELETE FROM steam_participants WHERE rowid=?1", [row])
                    .map_err(|_| ERROR)?;
            }
        }
        tx.execute(
            "DELETE FROM steam_visits WHERE account=?1 AND id NOT IN
            (SELECT id FROM steam_visits WHERE account=?1 ORDER BY visited DESC, id DESC LIMIT ?2)",
            params![account, LIMIT],
        )
        .map_err(|_| ERROR)?;
        // The previous format used a single 50-row, accountless list.
        // Retire the oldest legacy records as their slots are taken so
        // clearing the visible list cannot reveal hidden R53 rows.
        tx.execute(
            "DELETE FROM server_visits WHERE id NOT IN
             (SELECT id FROM server_visits ORDER BY visited DESC,id DESC LIMIT
                (SELECT max(0, ?2-count(*)) FROM steam_visits WHERE account=?1))",
            params![account, LIMIT],
        )
        .map_err(|_| ERROR)?;
        tx.commit().map_err(|_| ERROR)?;
        Ok(Some(session))
    }
}

impl Drop for Tracker {
    fn drop(&mut self) {
        // Closing the room can detach the tracker before an empty snapshot.
        if let Some(owner) = self.owner {
            if !self.playing.is_empty()
                && self.data.is_dir()
                && self
                    .record(owner, "", Vec::new(), &[], &self.playing)
                    .is_ok()
            {
                REVISION.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}

#[cfg(test)]
mod tests;
