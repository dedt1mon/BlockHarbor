//! Fresh, release-first Modrinth metadata. Local SHA-512 identifies the
//! installed artifact, not the replacement. Never cache the latter under it.
use super::{
    cdn, endpoint, fallback_deadline, hash_ok, key, target, versions_url, Api, ModFile, Problem,
    Version, BAD,
};
use crate::{
    mods::{resolve, updates::Channel},
    Result,
};
use resolve::{newer, published};
use serde_json::json;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::PathBuf;
use std::thread;
use std::time::Instant;
use url::Url;

type Answers = HashMap<String, Version>;
type Known<'a> = BTreeMap<String, &'a Version>;
const BATCH: usize = 100;

impl Api {
    /// An explicit check must never show stale cached data as a fresh result.
    pub(in crate::mods) fn updates(
        &self,
        current: &Answers,
        game: &str,
        loader: &str,
        channel: Channel,
    ) -> Result<Answers> {
        self.http.check()?;
        let mut offers = lookup(
            current,
            game,
            loader,
            channel,
            |url, body| self.http.json(url, Some(body)),
            |url, until| {
                self.http
                    .json_until(url, None, Some(until))
                    .map_err(Problem::message)
            },
        )?;
        offers.retain(|_, v| self.pins_fit(v, game, loader));
        Ok(offers)
    }

    /// Only write to the draft's private staging directory. Its owner removes
    /// all staged files if any worker fails or the user cancels the preview.
    pub(in crate::mods) fn download_batch(
        &self,
        jobs: &[(ModFile, PathBuf)],
        stage: &dyn Fn(&str, u64, u64),
    ) -> Result<()> {
        self.http.check()?;
        let mut destinations = BTreeSet::new();
        for (file, path) in jobs {
            cdn(file)?;
            crate::ensure_real(path)?;
            if !destinations.insert(path) || path.try_exists().map_err(crate::disk)? {
                return Err("Путь временного файла обновления уже занят.".into());
            }
        }
        run_batch(jobs, stage, |(file, dest)| self.download(file, dest))?;
        self.http.check()
    }
}

// Never return while a worker can still write into a TempDir. Each download
// uses the same client, TLS policy, cancellation and retry logic as a single JAR.
pub(in crate::mods) fn run_batch<T: Sync>(
    jobs: &[T],
    stage: &dyn Fn(&str, u64, u64),
    download: impl Fn(&T) -> Result<()> + Sync,
) -> Result<()> {
    const WORKERS: usize = 4;
    let mut done = 0;
    let progress = |n| stage("Загружаем обновления и зависимости", n, jobs.len() as u64);
    if jobs.is_empty() {
        return Ok(());
    }
    progress(done);
    for group in jobs.chunks(WORKERS) {
        thread::scope(|scope| {
            let mut workers = Vec::with_capacity(group.len());
            let mut result = Ok(());
            for job in group {
                match thread::Builder::new()
                    .name("mod-download".into())
                    .spawn_scoped(scope, || download(job))
                {
                    Ok(handle) => workers.push(handle),
                    Err(error) => {
                        result = Err(crate::disk(error));
                        break;
                    }
                }
            }
            for worker in workers {
                let finished = worker
                    .join()
                    .unwrap_or_else(|_| Err("Не удалось завершить загрузку мода.".into()));
                result = result.and(finished);
            }
            result
        })?;
        done += group.len() as u64;
        progress(done);
    }
    Ok(())
}

fn eligible(v: &Version, game: &str, loader: &str) -> bool {
    super::compatible::jar_release(v, &v.project_id, game, loader) && published(v).is_some()
}

fn lookup(
    current: &Answers,
    game: &str,
    loader: &str,
    channel: Channel,
    mut post: impl FnMut(&Url, &str) -> std::result::Result<Answers, Problem>,
    get: impl FnMut(&Url, Instant) -> Result<Vec<Version>>,
) -> Result<Answers> {
    target(game, loader)?;
    if current.len() > 10_000 {
        return Err(BAD.into());
    }
    let mut known = Known::new();
    for (sha, v) in current {
        let hash = sha.to_ascii_lowercase();
        if !hash_ok(&hash)
            || !v.files.iter().any(|f| f.sha512.eq_ignore_ascii_case(&hash))
            || key(&v.project_id).is_err()
            || key(&v.id).is_err()
            || known.insert(hash, v).is_some()
        {
            return Err(BAD.into());
        }
    }
    // Validate the complete request *before* separating publisher-only IDs.
    // Never send a private namespace to the public hash or version endpoint.
    let mut out = Answers::new();
    known.retain(|sha, old| {
        if !old.project_id.starts_with("BHghP") {
            return true;
        }
        let rows = super::authors::versions(&old.project_id, game, loader);
        let rows = resolve::sorted(rows, game, loader);
        let mut allowed = rows.iter().filter(|v| channel.accepts(&v.version_type));
        let best = allowed.clone().find(|v| newer(v, old)).or_else(|| allowed.next());
        if let Some(v) = best {
            out.insert(sha.clone(), v.clone());
        }
        false
    });
    let mut retry = BTreeSet::new();
    let url = endpoint("version_files/update");
    let channels = channel.kinds();
    'loaders: {
        let requested = loader;
        let mut pending: Vec<_> = known
            .keys()
            .filter(|h| !out.contains_key(*h) && !retry.contains(*h))
            .cloned()
            .collect();
        for &channel in channels {
            for batch in pending.chunks(BATCH) {
                let body=json!({"hashes":batch,"algorithm":"sha512","loaders":[requested],"game_versions":[game],"version_types":[channel]}).to_string();
                let rows = match post(&url, &body) {
                    Ok(rows) => rows,
                    Err(Problem::Status(403 | 405 | 501)) => {
                        // A successful POST for an earlier batch doesn't make
                        // a subsequent incomplete check a clean bill of health.
                        retry = known.keys().cloned().collect();
                        break 'loaders;
                    }
                    Err(e) => return Err(e.message()),
                };
                let mut seen = BTreeSet::new();
                for (raw, v) in rows {
                    let hash = raw.to_ascii_lowercase();
                    if batch.binary_search(&hash).is_err() || !seen.insert(hash.clone()) {
                        return Err(BAD.into());
                    }
                    let installed = known[&hash];
                    if installed.project_id != v.project_id {
                        return Err(BAD.into());
                    }
                    if v.version_type != channel
                        || !v.loaders.iter().any(|l| l == requested)
                        || !eligible(&v, game, requested)
                    {
                        // Proxies and older servers can ignore channel or loader
                        // filters. Verify only those projects via a fresh list.
                        retry.insert(hash);
                    } else if channel == "release"
                        || !out.contains_key(&hash)
                        || newer(&v, installed)
                    {
                        out.insert(hash, v);
                    }
                }
            }
            pending.retain(|hash| {
                !retry.contains(hash) && !out.get(hash).is_some_and(|v| newer(v, known[hash]))
            });
        }
    }
    // A verified GitHub file can belong to a Modrinth project without
    // having a hash entry there. Ask for that exact project/game/loader.
    for (sha, v) in &known {
        if !out.contains_key(sha) && v.id.starts_with("BHghV")
            && resolve::primary(v).is_some_and(|f| {
                f.sha512 == *sha && super::authors::trusted(f, Some(v))
            })
        {
            retry.insert(sha.clone());
        }
    }
    if !retry.is_empty() {
        for hash in &retry {
            out.remove(hash);
        }
        out.extend(fresh_projects(&known, &retry, game, loader, channel, get)?);
        for sha in retry {
            let old = known[&sha];
            if old.id.starts_with("BHghV") && !out.contains_key(&sha) {
                if let Some(v) = super::authors::versions(&old.project_id, game, loader)
                    .into_iter().find(|v| v.id == old.id
                        && resolve::primary(v).is_some_and(|f| f.sha512 == sha))
                {
                    out.insert(sha, v);
                }
            }
        }
    }
    Ok(out)
}

fn fresh_projects(
    known: &Known<'_>,
    retry: &BTreeSet<String>,
    game: &str,
    loader: &str,
    channel: Channel,
    mut get: impl FnMut(&Url, Instant) -> Result<Vec<Version>>,
) -> Result<Answers> {
    let mut grouped: BTreeMap<&str, Vec<&String>> = BTreeMap::new();
    for hash in retry {
        grouped
            .entry(&known[hash].project_id)
            .or_default()
            .push(hash);
    }
    let until = fallback_deadline(grouped.len())?;
    let loaders = std::slice::from_ref(&loader);
    let mut out = Answers::new();
    for (project, hashes) in grouped {
        let mut rows = get(&versions_url(project, game, loaders)?, until)?;
        if rows.iter().any(|v| v.project_id != project) {
            return Err(BAD.into());
        }
        rows.retain(|v| channel.accepts(&v.version_type) && eligible(v, game, loader));
        let rows = resolve::sorted(rows, game, loader);
        if rows.is_empty() {
            continue;
        }
        for hash in hashes {
            let installed = known[hash];
            let preferred = rows
                .iter()
                .find(|v| newer(v, installed))
                .unwrap_or(&rows[0]);
            out.insert(hash.clone(), preferred.clone());
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests;
