//! An online miss fills one aligned block of five ordinary search pages.
//! The read path, SQLite keys, source merging and per-kind checks stay page
//! based. A shelf never waits for a network request, even during refresh.
use super::{Api, Hit, Problem, Result, Search, BAD, SEARCH_TTL};
use serde::Deserialize;
use std::collections::HashMap;
use std::sync::{mpsc, Arc, Mutex};
use std::time::Duration;
use url::Url;

const SIZE: u32 = 20;
const WINDOW: u32 = SIZE * 5;

struct Block<'a> {
    prefix: &'a str,
    base: u32,
    index: usize,
}

impl<'a> Block<'a> {
    fn new(url: &'a Url) -> Option<Self> {
        // query_url appends these two fields last. The encoded query and
        // facets are copied verbatim, including reserved characters.
        let (prefix, offset) = url
            .as_str()
            .strip_suffix("&limit=20")?
            .rsplit_once("&offset=")?;
        let offset = offset.parse::<u32>().ok()?;
        if !offset.is_multiple_of(SIZE) || offset >= 100_000 {
            return None;
        }
        Some(Self {
            prefix,
            base: offset / WINDOW * WINDOW,
            index: ((offset % WINDOW) / SIZE) as usize,
        })
    }

    fn url(&self) -> Result<Url> {
        Url::parse(&format!(
            "{}&offset={}&limit={WINDOW}",
            self.prefix, self.base
        ))
        .map_err(|_| BAD.into())
    }

    fn address(&self, index: usize) -> String {
        let offset = self.base + index as u32 * SIZE;
        format!("{}&offset={offset}&limit={SIZE}", self.prefix)
    }

    fn split(&self, response: Wire) -> Reply {
        let Wire {
            offset,
            limit,
            total_hits: total,
            hits,
        } = response;
        let expected = total.saturating_sub(offset).min(WINDOW) as usize;
        if offset != self.base || limit > WINDOW || hits.len() > (limit as usize).min(expected) {
            return Err(Problem::Failed(BAD.into()));
        }
        // Some proxies clamp limit. Never cache synthetic empty pages for
        // a short response while the server still advertises more results.
        if hits.len() < expected {
            return Ok(None);
        }
        // Split *before* removing unsupported projects or adding publishers,
        // otherwise filtering one card shifts every subsequent page.
        let mut pages = Vec::with_capacity((WINDOW / SIZE) as usize);
        let mut entries = hits.into_iter();
        for index in 0..WINDOW / SIZE {
            let hits: Vec<_> = entries.by_ref().take(SIZE as usize).collect();
            if hits.is_empty() && index != 0 {
                break;
            }
            pages.push(Search {
                hits,
                total,
                offline: false,
            });
        }
        Ok(Some(pages))
    }
}

#[derive(Deserialize)]
struct Wire {
    offset: u32,
    limit: u32,
    total_hits: u32,
    hits: Vec<Hit>,
}

type Reply = std::result::Result<Option<Vec<Search>>, Problem>;
type Shared = Arc<Reply>;

// Per open cache, never a global lock on I/O. The first caller owns the
// request. Other offsets in that same block share the result, including
// failures and responses that cannot be persisted to SQLite.
#[derive(Default)]
pub(super) struct Requests(Mutex<HashMap<Url, Vec<mpsc::Sender<Shared>>>>);

struct Owner<'a> {
    requests: &'a Requests,
    url: &'a Url,
    result: Option<Shared>,
}

impl Requests {
    fn join<'a>(&'a self, url: &'a Url) -> std::result::Result<Owner<'a>, mpsc::Receiver<Shared>> {
        let mut active = self.0.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(waiters) = active.get_mut(url) {
            let (send, receive) = mpsc::channel();
            waiters.push(send);
            return Err(receive);
        }
        active.insert(url.clone(), Vec::new());
        Ok(Owner {
            requests: self,
            url,
            result: None,
        })
    }
}

impl Drop for Owner<'_> {
    fn drop(&mut self) {
        let waiters = self
            .requests
            .0
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(self.url)
            .unwrap_or_default();
        // On cancellation or panic, disconnect and allow an active reader
        // to take over. One abandoned search must not cancel another page.
        if let Some(answer) = &self.result {
            for waiter in waiters {
                let _ = waiter.send(Arc::clone(answer));
            }
        }
    }
}

impl Api {
    pub(super) fn search_response(&self, url: Url) -> Result<(Search, bool)> {
        self.search_with(url, |url| self.http.json(url, None))
    }

    fn search_with(
        &self,
        url: Url,
        fetch: impl FnOnce(&Url) -> std::result::Result<Wire, Problem>,
    ) -> Result<(Search, bool)> {
        if self.cache_only || !self.http.browsing {
            return self.get(url, SEARCH_TTL);
        }
        let Some(block) = Block::new(&url) else {
            return self.get(url, SEARCH_TTL);
        };
        let request = block.url()?;
        'join: loop {
            self.http.check()?;
            // Register before the read so a completed neighbor cannot race
            // this cache miss and cause a second request.
            let ticket = self.cache.requests().join(&request);
            let old = self.cache.read::<Search>(url.as_str(), SEARCH_TTL);
            if let Some((page, true)) = old {
                return Ok((page, false));
            }
            let answer = match ticket {
                Ok(mut owner) => {
                    let result = match fetch(&request) {
                        Ok(data) => block.split(data),
                        Err(Problem::Status(400 | 422)) => Ok(None),
                        Err(problem) => Err(problem),
                    };
                    self.http.check()?;
                    if let Ok(Some(pages)) = &result {
                        let keys: Vec<_> = (0..pages.len()).map(|i| block.address(i)).collect();
                        self.cache
                            .store_batch(keys.iter().map(String::as_str).zip(pages));
                    }
                    let answer = Arc::new(result);
                    owner.result = Some(Arc::clone(&answer));
                    answer
                }
                Err(receiver) => loop {
                    self.http.check()?;
                    match receiver.recv_timeout(Duration::from_millis(50)) {
                        Ok(answer) => break answer,
                        Err(mpsc::RecvTimeoutError::Disconnected) => continue 'join,
                        Err(mpsc::RecvTimeoutError::Timeout) => continue,
                    }
                },
            };
            self.http.check()?;
            return match answer.as_ref() {
                Ok(Some(pages)) => {
                    let page = pages.get(block.index).cloned().unwrap_or_else(|| Search {
                        total: pages[0].total,
                        ..Search::default()
                    });
                    Ok((page, false))
                }
                Ok(None) => self.get(url, SEARCH_TTL),
                Err(problem) if problem.temporary() => old
                    .map(|(page, _)| (page, true))
                    .ok_or_else(|| problem.clone().message()),
                Err(problem) => Err(problem.clone().message()),
            };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::NetworkMode;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Barrier;

    fn url(offset: u32) -> Url {
        super::super::search_url(
            "1.20.1",
            "forge",
            "маяк &offset=10&limit=1 + #",
            "downloads",
            "utility",
            offset,
        )
        .unwrap()
    }

    fn wire(base: u32, total: u32) -> Wire {
        let hits = (base..(base + WINDOW).min(total))
            .map(|index| Hit {
                id: format!("P{index:07}"),
                project_type: "mod".into(),
                icon_asset: Some(format!(
                    "https://cdn.modrinth.com/data/P{index:07}/icon.png"
                )),
                ..Hit::default()
            })
            .collect();
        Wire {
            offset: base,
            limit: WINDOW,
            total_hits: total,
            hits,
        }
    }

    fn api(dir: &tempfile::TempDir) -> Api {
        let mut api = Api::new(dir.path(), NetworkMode::Auto, Default::default())
            .unwrap()
            .browse();
        api.http.offline = true;
        api
    }

    #[test]
    fn one_block_populates_pages_21_to_25_and_preserves_filters() {
        let dir = tempfile::tempdir().unwrap();
        let db = api(&dir);
        let (page, stale) = db
            .search_with(url(460), |request| {
                assert_eq!(
                    request.as_str(),
                    url(400).as_str().replace("&limit=20", "&limit=100")
                );
                let mut answer = wire(400, 8000);
                answer.hits[1].client_side = "unsupported".into();
                Ok(answer)
            })
            .unwrap();
        assert_eq!(page.hits[0].id, "P0000460");
        assert!(!stale);
        drop(db);
        // Reopen the DB to prove the entries are independently readable and
        // not retained by the in-flight response.
        let mut reader = api(&dir);
        reader.cache_only = true;
        for offset in (400..500).step_by(20) {
            let page = reader.page(url(offset), "mod").unwrap();
            assert_eq!(page.hits.len(), if offset == 400 { 19 } else { 20 });
            assert_eq!(page.hits[0].id, format!("P{offset:07}"));
            assert_eq!(page.hits[0].icon_asset.as_deref(), Some("icon.png"));
            assert_eq!(page.total, 8000);
            assert!(!page.offline);
        }
        for offset in [380, 401, 500] {
            assert!(reader.page(url(offset), "mod").is_err());
        }
        let other = super::super::search_url(
            "1.20.1",
            "fabric",
            "маяк &offset=10&limit=1 + #",
            "downloads",
            "utility",
            460,
        )
        .unwrap();
        assert!(reader.page(other, "mod").is_err());
    }

    #[test]
    fn all_five_shelves_return_the_exact_deep_page_with_images_offline() {
        use super::super::{authors, client_sides, query_url};
        let dir = tempfile::tempdir().unwrap();
        let db = api(&dir);
        let asset = "UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA";
        let icons: Vec<_> = (1180..1200)
            .map(|index| format!("https://cdn.modrinth.com/data/P{index:07}/icon.png"))
            .collect();
        db.cache
            .store_batch(icons.iter().map(|name| (name.as_str(), &asset)));
        for kind in ["mod", "modpack", "shader", "resourcepack", "datapack"] {
            let loader = matches!(kind, "mod" | "modpack").then_some("forge");
            let mut facets = vec![
                vec![if kind == "datapack" {
                    "categories:datapack".into()
                } else {
                    format!("project_type:{kind}")
                }],
                vec!["versions:1.20.1".into()],
            ];
            if let Some(loader) = loader {
                facets.push(vec![format!("categories:{loader}")]);
            }
            if kind != "datapack" {
                facets.push(client_sides());
            }
            let request = query_url("harbor", "updated", 1120, facets).unwrap();
            db.search_with(request, |_| {
                let mut answer = wire(1100, 9000);
                for hit in &mut answer.hits {
                    hit.project_type = kind.into();
                    hit.versions = Some(vec!["1.20.1".into()]);
                    hit.categories = Some(vec![match kind {
                        "shader" => "iris",
                        "resourcepack" => "minecraft",
                        "datapack" => "datapack",
                        _ => "forge",
                    }
                    .into()]);
                    {
                        let ext = match kind {
                            "mod" => "jar",
                            "modpack" => "mrpack",
                            _ => "zip",
                        };
                        let engine = match kind {
                            "shader" => "iris",
                            "resourcepack" => "minecraft",
                            "datapack" => "datapack",
                            _ => "forge",
                        };
                        // Model a previous successful batch verification.
                        // Project facets alone are not an installable release.
                        use super::super::{endpoint, ModFile, Version};
                        let id = format!("V{}", &hit.id[1..]);
                        let file = ModFile {
                            url: format!(
                                "https://cdn.modrinth.com/data/{}/versions/{id}/example.{ext}",
                                hit.id
                            ),
                            filename: format!("example.{ext}"),
                            size: 1024,
                            sha512: "1".repeat(128),
                            primary: true,
                        };
                        let version = Version {
                            id: id.clone(),
                            project_id: hit.id.clone(),
                            version_type: "release".into(),
                            game_versions: vec!["1.20.1".into()],
                            loaders: vec![engine.into()],
                            files: vec![file],
                            ..Default::default()
                        };
                        db.cache
                            .store(endpoint(&format!("version/{id}")).as_str(), &version);
                        hit.latest_version = Some(id);
                    }
                }
                Ok(answer)
            })
            .unwrap();
            let page = api(&dir)
                .addon_catalog(
                    authors::Query {
                        kind,
                        game: "1.20.1",
                        loader,
                        query: "harbor",
                        sort: "updated",
                        category: "",
                        source: authors::Source::All,
                        offset: 1180,
                    },
                    Some(&[]),
                )
                .unwrap();
            let hits = page["hits"].as_array().unwrap();
            assert_eq!(hits.len(), 20);
            for (index, hit) in hits.iter().enumerate() {
                assert_eq!(hit["id"], format!("P{:07}", 1180 + index));
                assert_eq!(hit["projectType"], kind);
                assert_eq!(hit["cachedIcon"], format!("data:image/webp;base64,{asset}"));
            }
            assert_eq!(page["offline"], false);
        }
    }

    #[test]
    fn final_page_and_clamped_responses_never_manufacture_neighbors() {
        let dir = tempfile::tempdir().unwrap();
        let db = api(&dir);
        let (last, _) = db.search_with(url(1260), |_| Ok(wire(1200, 1267))).unwrap();
        assert_eq!(last.hits.len(), 7);
        assert!(db
            .cache
            .read::<Search>(url(1280).as_str(), SEARCH_TTL)
            .is_none());
        let target = url(580);
        let range = Block::new(&target).unwrap();
        let mut partial = wire(500, 9899);
        partial.hits.truncate(20);
        partial.limit = 20;
        assert!(matches!(range.split(partial), Ok(None)));
        assert!(range.split(wire(400, 9899)).is_err());
        assert!(Block::new(&url(501)).is_none());
        assert!(Block::new(&url(100_000)).is_none());
    }

    #[test]
    fn neighboring_concurrent_requests_share_one_fetch_but_keep_their_own_offsets() {
        let dir = tempfile::tempdir().unwrap();
        let start = Barrier::new(5);
        let calls = AtomicUsize::new(0);
        std::thread::scope(|scope| {
            for offset in (9800..9900).step_by(20) {
                let reader = api(&dir);
                let (start, calls) = (&start, &calls);
                scope.spawn(move || {
                    start.wait();
                    let (page, stale) = reader
                        .search_with(url(offset), |_| {
                            calls.fetch_add(1, Ordering::SeqCst);
                            Ok(wire(9800, 20000))
                        })
                        .unwrap();
                    assert!(!stale);
                    assert_eq!(page.hits[0].id, format!("P{offset:07}"));
                });
            }
        });
        assert_eq!(calls.load(Ordering::SeqCst), 1);
    }

    #[test]
    fn only_temporary_failures_may_return_the_requested_stale_page() {
        let dir = tempfile::tempdir().unwrap();
        let db = api(&dir);
        db.search_with(url(600), |_| Ok(wire(600, 8000))).unwrap();
        rusqlite::Connection::open(dir.path().join("modrinth.sqlite3"))
            .unwrap()
            .execute("UPDATE responses_v1 SET created=0", [])
            .unwrap();
        let (page, stale) = db
            .search_with(url(640), |_| Err(Problem::Status(429)))
            .unwrap();
        assert_eq!(page.hits[0].id, "P0000640");
        assert!(stale);
        assert!(db
            .search_with(url(640), |_| Err(Problem::Status(403)))
            .is_err());
        assert!(db.search_with(url(640), |_| Ok(wire(700, 8000))).is_err());
        db.http.stop().store(true, Ordering::Release);
        assert!(db
            .search_with(url(640), |_| panic!("cancelled fetch"))
            .is_err());
    }

    #[test]
    fn owner_cancellation_releases_waiters_and_disjoint_ranges_do_not_block() {
        let pending = Requests::default();
        let first = url(400);
        let owner = pending.join(&first).ok().unwrap();
        let waiter = pending.join(&first).err().unwrap();
        assert!(pending.join(&url(500)).is_ok());
        drop(owner);
        assert!(matches!(
            waiter.try_recv(),
            Err(mpsc::TryRecvError::Disconnected)
        ));
        assert!(pending.join(&first).is_ok());
    }
}
