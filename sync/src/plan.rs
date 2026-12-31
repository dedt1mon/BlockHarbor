use crate::{
    validation::validate_fields, Game, Item, Local, Manifest, ModFile, Plan, Role, Side, State,
};
use std::collections::{HashMap, HashSet};

/// An omitted loaderVersion is a host wildcard. A pinned host must be matched
/// explicitly by the guest, even if its own installer would pick a default.
pub fn compatible(manifest: &Manifest, game: &Game) -> bool {
    let host = &manifest.game;
    host.minecraft == game.minecraft
        && host.loader == game.loader
        && (host.loader_version.is_empty() || host.loader_version == game.loader_version)
}

#[derive(Default)]
struct Rules {
    forbidden_ids: HashSet<String>,
    forbidden_hashes: HashSet<String>,
    allowed_clients: HashSet<String>,
    optional: HashMap<String, usize>,
    optional_client: HashMap<usize, String>,
    server: HashSet<String>,
}

impl Rules {
    fn new(m: &Manifest) -> Self {
        let mut rules = Self::default();
        for entry in &m.forbidden {
            if !entry.mod_id.is_empty() {
                rules
                    .forbidden_ids
                    .insert(entry.mod_id.to_ascii_lowercase());
            } else {
                rules
                    .forbidden_hashes
                    .insert(entry.sha512.to_ascii_lowercase());
            }
        }
        for (i, file) in m.files.iter().enumerate() {
            let id = file.mod_id.to_ascii_lowercase();
            if file.role == Role::Forbidden {
                rules.forbidden_ids.insert(id);
                rules
                    .forbidden_hashes
                    .insert(file.hashes.sha512.to_ascii_lowercase());
            } else if file.side == Side::Server {
                rules.server.insert(id);
            } else if file.role == Role::Optional {
                rules.optional.insert(id, i);
                if file.side == Side::Client {
                    rules.optional_client.insert(i, file.hashes.sha512.clone());
                }
            }
        }
        rules.allowed_clients.extend(
            m.policy
                .allowed_client_mods
                .iter()
                .map(|s| s.to_ascii_lowercase()),
        );
        rules
    }

    fn banned(&self, local: &Local) -> bool {
        self.forbidden_hashes
            .contains(&local.sha512.to_ascii_lowercase())
            || local
                .ids
                .iter()
                .chain(&local.embedded)
                .any(|id| self.forbidden_ids.contains(&id.to_ascii_lowercase()))
    }

    fn server_only(&self, local: &Local) -> bool {
        local.side == Side::Server
            || local
                .ids
                .iter()
                .any(|id| self.server.contains(&id.to_ascii_lowercase()))
    }

    /// Keep client-side files, optional mods and tolerated unknowns. A host may
    /// override an uncertain JAR descriptor, but never a ban or a server mod.
    fn keep(&self, local: &Local, strict: bool) -> Option<(&'static str, Option<usize>)> {
        if self.server_only(local) {
            return None;
        }
        if let Some(target) = local
            .ids
            .iter()
            .find_map(|id| self.optional.get(&id.to_ascii_lowercase()))
        {
            // A shared or unrecognised JAR cannot inherit an optional client's
            // exemption merely by advertising the same mod ID. An identical
            // artifact may be classified by the host's installed metadata.
            if strict
                && local.side != Side::Client
                && self
                    .optional_client
                    .get(target)
                    .is_some_and(|hash| !hash.eq_ignore_ascii_case(&local.sha512))
            {
                return None;
            }
            return Some(("optional", Some(*target)));
        }
        if local.side == Side::Client
            || local
                .ids
                .iter()
                .any(|id| self.allowed_clients.contains(&id.to_ascii_lowercase()))
        {
            return Some(("client-only", None));
        }
        if local.side == Side::Unknown && !strict {
            return Some(("unknown", None));
        }
        None
    }
}

fn item(status: &str, action: &str, local: Option<usize>, target: Option<usize>) -> Item {
    Item {
        status: status.into(),
        action: action.into(),
        local,
        target,
    }
}

fn required(file: &ModFile) -> bool {
    file.side != Side::Server && file.role == Role::Required
}

fn verify_copy(local: &Local, target: &ModFile, rules: &Rules) -> Result<(), String> {
    if target.size != local.size
        || local.ids.first() != Some(&target.mod_id)
        || target.version != local.version
    {
        return Err("Данные мода в манифесте не совпадают с описанием локального файла.".into());
    }
    if rules.banned(local) || rules.server_only(local) {
        return Err(
            "Обязательный файл содержит запрещённый или серверный мод. Проверь правила хоста."
                .into(),
        );
    }
    Ok(())
}

/// An active file is always preferred over a disabled copy, and a disabled
/// copy over a history file. The scanner supplies stable order within each
/// tier, so repeated comparisons cannot reshuffle the same set of candidates.
fn best_copies(local: &[Local]) -> HashMap<String, usize> {
    let mut by_hash = HashMap::new();
    for state in [State::Active, State::Disabled, State::Trash] {
        for (i, file) in local.iter().enumerate().filter(|(_, l)| l.state == state) {
            by_hash.entry(file.sha512.to_ascii_lowercase()).or_insert(i);
        }
    }
    by_hash
}

/// Plan one row per required file, plus at most one action for each remaining
/// active local file. A replacement has a source action and a separate
/// quarantine action, so the journal need not infer actions from display labels.
pub fn diff(m: &Manifest, game: &Game, local: &[Local]) -> Result<Plan, String> {
    validate_fields(m)?;
    if !compatible(m, game) {
        return Err(
            "Версия Minecraft или загрузчик не совпадают. Создай сборку с параметрами хоста."
                .into(),
        );
    }
    let rules = Rules::new(m);
    let copies = best_copies(local);
    let mut items = Vec::with_capacity(m.files.len() + local.len());
    let mut reserved = HashMap::new();
    let mut matched = HashSet::new();
    let mut active_ids = HashSet::new();
    let mut download_bytes = 0;
    for file in local.iter().filter(|f| f.state == State::Active) {
        active_ids.extend(file.ids.iter().map(|s| s.to_ascii_lowercase()));
    }

    // Reserve all exact required copies before classifying extras. Matching
    // by mod ID first would remove a renamed correct copy in some file orders.
    for (i, file) in m.files.iter().enumerate() {
        if !required(file) {
            if file.role != Role::Forbidden && file.side == Side::Server {
                items.push(item("server", "none", None, Some(i)));
            }
            continue;
        }
        let id = file.mod_id.to_ascii_lowercase();
        if reserved.insert(id.clone(), i).is_some() {
            return Err("Два обязательных файла предоставляют один и тот же мод.".into());
        }
        let copy = copies
            .get(&file.hashes.sha512.to_ascii_lowercase())
            .copied();
        let mismatched = active_ids.contains(&id);
        let (status, action) = if let Some(index) = copy {
            let current = &local[index];
            verify_copy(current, file, &rules)?;
            for other in current.ids.iter().skip(1) {
                if reserved.insert(other.to_ascii_lowercase(), i).is_some() {
                    return Err("Два обязательных файла предоставляют один и тот же мод.".into());
                }
            }
            matched.insert(index);
            match current.state {
                State::Active => ("ok", "none"),
                State::Disabled => ("enable", "enable"),
                State::Trash => ("enable", "restore"),
            }
        } else {
            let action = if file.sources.is_empty() {
                "manual"
            } else {
                download_bytes += file.size;
                "download"
            };
            (if mismatched { "mismatch" } else { "missing" }, action)
        };
        items.push(item(status, action, copy, Some(i)));
    }

    let mut replaced = HashSet::new();
    let mut remaining_ids = HashSet::new();
    let mut remaining_hashes = HashSet::new();
    let mut present_optional = HashSet::new();
    // Reserve the host's optional copies before older versions can claim any
    // of their IDs. Keep scanner indices intact and reserve IDs only after
    // checking bans and overlaps with required mods below.
    let (preferred, others): (Vec<_>, Vec<_>) = local
        .iter()
        .enumerate()
        .filter(|(i, file)| file.state == State::Active && !matched.contains(i))
        .partition(|(_, file)| {
            file.ids
                .first()
                .and_then(|id| rules.optional.get(&id.to_ascii_lowercase()))
                .is_some_and(|&j| file.sha512.eq_ignore_ascii_case(&m.files[j].hashes.sha512))
        });
    for (i, file) in preferred.into_iter().chain(others) {
        let index = Some(i);
        if rules.banned(file) {
            items.push(item("forbidden", "quarantine", index, None));
            continue;
        }
        if let Some(&j) = file
            .ids
            .iter()
            .find_map(|s| reserved.get(&s.to_ascii_lowercase()))
        {
            let target = &m.files[j];
            let has_active_match = copies
                .get(&target.hashes.sha512.to_ascii_lowercase())
                .is_some_and(|&n| local[n].state == State::Active);
            let status = if has_active_match || !replaced.insert(j) {
                "duplicate"
            } else {
                "mismatch"
            };
            items.push(item(status, "quarantine", index, Some(j)));
            continue;
        }
        let Some((status, optional)) = rules.keep(file, m.policy.extra_mods == "strict") else {
            items.push(item("extra", "quarantine", index, None));
            continue;
        };
        let sha = file.sha512.to_ascii_lowercase();
        if remaining_hashes.contains(&sha)
            || file
                .ids
                .iter()
                .any(|s| remaining_ids.contains(&s.to_ascii_lowercase()))
        {
            items.push(item("duplicate", "quarantine", index, optional));
            continue;
        }
        remaining_hashes.insert(sha);
        remaining_ids.extend(file.ids.iter().map(|s| s.to_ascii_lowercase()));
        if let Some(j) = optional {
            present_optional.insert(j);
        }
        items.push(item(status, "none", index, optional));
    }
    for (i, file) in m.files.iter().enumerate() {
        if file.role == Role::Optional
            && file.side != Side::Server
            && !present_optional.contains(&i)
        {
            items.push(item("optional", "none", None, Some(i)));
        }
    }
    let allowed = items.iter().all(|i| i.action == "none");
    let can_fix = !allowed && items.iter().all(|i| i.action != "manual");
    Ok(Plan {
        items,
        download_bytes,
        allowed,
        can_fix,
    })
}
