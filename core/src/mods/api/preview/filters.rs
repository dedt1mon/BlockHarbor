//! Read-only secondary index. Masks use the original search facets: the
//! download resolver still checks the exact file, game and loader separately.
use super::{catalog, Index, Search};
use crate::mods::api::authors::Query;
use std::collections::{HashMap, VecDeque};
use std::sync::{Arc, Mutex, OnceLock};

struct Doc {
    id: &'static str,
    title: &'static str,
    slug: &'static str,
    text: &'static str,
}

impl Doc {
    fn parse(line: &'static str) -> Option<Self> {
        let (id, text) = line.split_once('\t')?;
        let (title, about) = text.split_once('\t')?;
        let (slug, _) = about.split_once('\t')?;
        Some(Self {
            id,
            title,
            slug,
            text,
        })
    }
    fn score(&self, query: &str, words: &[&str], relevance: bool) -> Option<usize> {
        if query.is_empty() {
            return Some(0);
        }
        if self.id.eq_ignore_ascii_case(query) {
            return Some(0);
        }
        if !words.iter().all(|word| self.text.contains(word)) {
            return None;
        }
        Some(if !relevance || self.title == query || self.slug == query {
            0
        } else if self.title.starts_with(query) || self.slug.starts_with(query) {
            1
        } else if words.iter().all(|word| self.title.contains(word)) {
            2
        } else {
            3
        })
    }
}

#[derive(Eq, PartialEq)]
struct Key {
    facets: Vec<String>,
    query: String,
    sort: String,
}
impl Key {
    fn from(q: &Query<'_>) -> Self {
        let mut facets = vec![format!("k/{}", q.kind)];
        if !q.game.is_empty() {
            facets.push(format!("g/{}", q.game));
        }
        for tag in [q.loader.unwrap_or(""), q.category] {
            if !tag.is_empty() {
                facets.push(format!("c/{tag}"));
            }
        }
        Self {
            facets,
            query: q.query.trim().to_lowercase(),
            sort: q.sort.into(),
        }
    }
}

// Each row contains all projects whose title, slug, description or ID
// contains a given ASCII bigram. These masks only prune candidates: keep
// the same full matcher for word boundaries, Unicode and exact ID matches.
// Use the baked masks for both single keystrokes and longer queries.
// Facets and the full scoring pass remain authoritative.
struct Pairs {
    masks: Index,
    stride: usize,
    decoded: Vec<OnceLock<Option<Box<[u8]>>>>,
}
impl Pairs {
    fn symbol(byte: u8) -> Option<usize> {
        match byte.to_ascii_lowercase() {
            c @ b'a'..=b'z' => Some(usize::from(c - b'a')),
            c @ b'0'..=b'9' => Some(26 + usize::from(c - b'0')),
            _ => None,
        }
    }

    fn baked(count: usize) -> Option<Self> {
        let stride = count.div_ceil(8);
        const KEYS: usize = 36 * 36 + 36;
        let masks = Index(crate::catalog_data::get().masks);
        if stride == 0 || stride > (u16::MAX as usize).div_ceil(8) || masks.len()? != KEYS {
            return None;
        }
        Some(Self {
            masks,
            stride,
            decoded: (0..KEYS).map(|_| OnceLock::new()).collect(),
        })
    }

    fn mask(&self, key: usize) -> Option<&[u8]> {
        use flate2::{Decompress, FlushDecompress, Status};
        self.decoded
            .get(key)?
            .get_or_init(|| {
                let start = self.masks.offset(key)?;
                let end = self.masks.offset(key + 1)?;
                let chunk = self.masks.0.get(start..end)?;
                let mut decoder = Decompress::new(true);
                let mut row = vec![0; self.stride + 1];
                let status = decoder
                    .decompress(chunk, &mut row, FlushDecompress::Finish)
                    .ok()?;
                if status != Status::StreamEnd
                    || decoder.total_in() != chunk.len() as u64
                    || decoder.total_out() != self.stride as u64
                {
                    return None;
                }
                row.truncate(self.stride);
                Some(row.into_boxed_slice())
            })
            .as_deref()
    }

    fn narrow(&self, text: &str, candidates: &mut [u8]) {
        let keys = text.split_whitespace().flat_map(|word| {
            let first = if word.len() == 1 {
                Self::symbol(word.as_bytes()[0]).map(|v| 36 * 36 + v)
            } else {
                None
            };
            first.into_iter().chain(
                word.as_bytes()
                    .windows(2)
                    .filter_map(|a| Some(Self::symbol(a[0])? * 36 + Self::symbol(a[1])?)),
            )
        });
        for key in keys.take(12) {
            // A malformed or missing mask only disables this shortcut.
            // The authoritative text matcher still runs on the candidates.
            let Some(row) = self.mask(key) else { continue };
            for (dst, src) in candidates.iter_mut().zip(row) {
                *dst &= src;
            }
        }
    }
}

const SORTS: [&str; 3] = ["by/downloads", "by/created", "by/updated"];
const KINDS: [&str; 5] = [
    "k/mod",
    "k/modpack",
    "k/shader",
    "k/resourcepack",
    "k/datapack",
];

// Split each baked ordering once on the startup worker. A shader search no
// longer walks unrelated mods and packs on every key. Use the original masks
// rather than project_type: a mod can also be in the data pack directory.
fn kind_orders(records: &Index, count: usize) -> Option<HashMap<&'static str, [Vec<u16>; 3]>> {
    let mut orders = HashMap::new();
    for kind in KINDS {
        let Some(mask) = records.find(kind) else {
            continue;
        };
        if mask.len() != count.div_ceil(8) {
            return None;
        }
        let size = mask.iter().map(|b| b.count_ones() as usize).sum();
        let mut by_sort: [Vec<u16>; 3] = std::array::from_fn(|_| Vec::with_capacity(size));
        for (name, ordered) in SORTS.into_iter().zip(&mut by_sort) {
            let order = records.find(name)?;
            if order.len() != count * 2 {
                return None;
            }
            for &row in order.as_chunks::<2>().0 {
                let n = u16::from_le_bytes(row);
                let i = n as usize;
                if i >= count {
                    return None;
                }
                if mask[i >> 3] & (1 << (i & 7)) != 0 {
                    ordered.push(n);
                }
            }
        }
        orders.insert(kind, by_sort);
    }
    Some(orders)
}

struct Directory {
    records: Index,
    docs: Vec<Doc>,
    pairs: Option<Pairs>,
    orders: HashMap<&'static str, [Vec<u16>; 3]>,
    // Reuse rankings across pages, without retaining cloned cards or images.
    recent: Mutex<VecDeque<(Key, Arc<[u16]>)>>,
}

impl Directory {
    fn new(raw: &'static [u8]) -> Option<Self> {
        let records = Index(raw);
        let docs = std::str::from_utf8(records.find("rows")?)
            .ok()?
            .lines()
            .map(Doc::parse)
            .collect::<Option<Vec<_>>>()?;
        if docs.is_empty() || docs.len() > u16::MAX as usize {
            return None;
        }
        Some(Self {
            pairs: Pairs::baked(docs.len()),
            orders: kind_orders(&records, docs.len())?,
            records,
            docs,
            recent: Mutex::default(),
        })
    }

    fn rank(&self, key: Key) -> Option<Arc<[u16]>> {
        {
            let mut cached = self.recent.lock().ok()?;
            if let Some(i) = cached.iter().position(|(q, _)| q == &key) {
                let record = cached.remove(i)?;
                let ids = Arc::clone(&record.1);
                cached.push_back(record);
                return Some(ids);
            }
        }
        let mut mask = self.records.find(key.facets.first()?)?.to_vec();
        if mask.len() != self.docs.len().div_ceil(8) {
            return None;
        }
        for facet in &key.facets[1..] {
            let other = self.records.find(facet)?;
            if other.len() != mask.len() {
                return None;
            }
            for (dst, src) in mask.iter_mut().zip(other) {
                *dst &= src;
            }
        }
        if key.facets[0] == "k/modpack" {
            let allowed = [
                "c/forge",
                "c/neoforge",
                "c/fabric",
                "c/vanilla",
                "c/minecraft",
            ]
            .map(|k| self.records.find(k));
            for (i, byte) in mask.iter_mut().enumerate() {
                *byte &= allowed
                    .iter()
                    .flatten()
                    .filter_map(|r| r.get(i))
                    .fold(0, |a, b| a | b);
            }
        }
        if let Some(pairs) = self.pairs.as_ref() {
            pairs.narrow(&key.query, &mut mask);
        }
        let sort = match key.sort.as_str() {
            "downloads" | "relevance" => 0,
            "newest" => 1,
            "updated" => 2,
            _ => return None,
        };
        let order = &self.orders.get(key.facets.first()?.as_str())?[sort];
        let words: Vec<_> = key.query.split_whitespace().collect();
        let mut groups: [Vec<u16>; 4] = Default::default();
        for &n in order {
            let i = n as usize;
            if mask.get(i >> 3)? & (1 << (i & 7)) == 0 {
                continue;
            }
            if let Some(score) =
                self.docs
                    .get(i)?
                    .score(&key.query, &words, key.sort == "relevance")
            {
                groups[score].push(n);
            }
        }
        // Unfiltered lists, chronological sorts and single-bucket queries
        // already have the final order. Avoid copying the entire result a
        // second time on every sort or category change.
        let mut ranked = Vec::new();
        for bucket in groups {
            if ranked.is_empty() {
                ranked = bucket;
            } else {
                ranked.extend(bucket);
            }
        }
        let ids: Arc<[u16]> = ranked.into();
        let mut cache = self.recent.lock().ok()?;
        if let Some((_, prior)) = cache.iter().find(|(k, _)| *k == key) {
            return Some(Arc::clone(prior));
        }
        if cache.len() >= 48 {
            cache.pop_front();
        }
        cache.push_back((key, Arc::clone(&ids)));
        Some(ids)
    }

    fn page(&self, q: &Query<'_>) -> Option<Search> {
        if !q.offset.is_multiple_of(20) || q.offset > 100_000 {
            return None;
        }
        let order = self.rank(Key::from(q))?;
        let offset = q.offset as usize;
        let cards = catalog();
        let hits = order
            .get(offset..)?
            .iter()
            .take(20)
            .map(|&n| cards.hit(self.docs.get(n as usize)?.id))
            .collect::<Option<Vec<_>>>()?;
        if hits.is_empty() {
            return None;
        }
        Some(Search {
            hits,
            total: order.len() as u32,
            offline: true,
        })
    }
}

fn directory() -> Option<&'static Directory> {
    static LOCAL: OnceLock<Option<Directory>> = OnceLock::new();
    LOCAL
        .get_or_init(|| Directory::new(crate::catalog_data::get().search))
        .as_ref()
}

// D1 deliberately leaves the public description blank in the artwork index.
// Recover the matching search excerpt only when both ID and author agree.
// The search index stores lower-case text and caps it at 220 characters.
pub(super) fn excerpt(id: &str, author: &str) -> Option<String> {
    let docs = &directory()?.docs;
    let row = docs.get(docs.binary_search_by_key(&id, |d| d.id).ok()?)?;
    let fields = row.text.splitn(3, '\t').nth(2)?;
    let prefix = format!("{} {} ", author.to_lowercase(), id.to_ascii_lowercase());
    let raw = fields.strip_prefix(&prefix)?.trim();
    if raw.is_empty() || raw.contains("://") || raw.chars().any(char::is_control) {
        return None;
    }
    let mut excerpt = raw.to_string();
    if raw.chars().count() == 220 {
        if let Some((head, _)) = raw.rsplit_once(' ') {
            if head.len() > raw.len() / 2 {
                excerpt.truncate(head.len());
            }
        }
        excerpt.push('…');
    }
    Some(excerpt)
}

pub(super) fn prepare() {
    let _ = directory();
}

pub(in crate::mods::api) fn find(q: &Query<'_>) -> Option<Search> {
    directory()?.page(q)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mods::api::authors::Source;

    #[test]
    fn preview_restores_public_description_only_for_matching_author() {
        let page = super::super::lookup("modpack", "", "", 0).unwrap();
        let example = page.hits.iter().find(|hit| hit.id == "5FFgwNNP").unwrap();
        assert!(example.description.contains("cobblemon"));
        assert!(excerpt("5FFgwNNP", "Other").is_none());
        assert!(excerpt("l9m9tuPN", "FlameFire").unwrap().contains("僵尸"));
        assert!(excerpt("1KVo5zza", "robotkoer").unwrap().contains("graphics"));
    }

    fn sample() -> Query<'static> {
        Query {
            kind: "mod",
            game: "1.20.1",
            loader: Some("fabric"),
            source: Source::All,
            query: " SODIUM ",
            sort: "relevance",
            category: "optimization",
            offset: 0,
        }
    }

    #[test]
    fn lazy_masks_match_every_source_bit_and_reject_bad_offsets() {
        let rows = Index(crate::catalog_data::get().search)
            .find("rows")
            .unwrap();
        let text = std::str::from_utf8(rows).unwrap();
        let mut index = Pairs::baked(text.lines().count()).unwrap();
        assert!(index.decoded.iter().all(|v| v.get().is_none()));
        let mut candidates = vec![255; index.stride];
        index.narrow("sodium", &mut candidates);
        assert_eq!(
            index.decoded.iter().filter(|v| v.get().is_some()).count(),
            5
        );
        let mut expected = vec![vec![0u8; index.stride]; 36 * 36 + 36];
        for (n, line) in text.lines().enumerate() {
            let mut set = |key: usize| expected[key][n / 8] |= 1 << (n % 8);
            for v in line.bytes().filter_map(Pairs::symbol) {
                set(36 * 36 + v);
            }
            for v in line.as_bytes().windows(2) {
                if let (Some(x), Some(y)) = (Pairs::symbol(v[0]), Pairs::symbol(v[1])) {
                    set(x * 36 + y);
                }
            }
        }
        for (key, row) in expected.iter().enumerate() {
            assert_eq!(index.mask(key), Some(row.as_slice()), "mask {key}");
        }
        assert!(index.mask(usize::MAX).is_none());
        index.masks = Index(&[8, 0, 0, 0, 5, 0, 0, 0]);
        index.decoded[0] = OnceLock::new();
        assert!(index.mask(0).is_none());
        index.masks = Index(&[8, 0, 0, 0, 10, 0, 0, 0, 1, 2]);
        index.decoded[0] = OnceLock::new();
        assert!(index.mask(0).is_none());
        let mut all = vec![255; index.stride];
        index.narrow("aa", &mut all);
        assert!(all.iter().all(|&n| n == 255));
    }

    #[test]
    fn accelerated_queries_preserve_all_ids_and_order() {
        let source = crate::catalog_data::get().search;
        let mut plain = Directory::new(source).unwrap();
        plain.pairs = None;
        let fast = Directory::new(source).unwrap();
        assert!(fast.pairs.is_some());
        let mut fewer = false;
        for input in [
            "",
            "a",
            "so",
            "Sodium",
            "faBRic api",
            "AANobbMI",
            "1.20.1",
            "世界",
            "hd",
            "qué",
            "x x",
            "X-ray",
            "mod:sky",
            "ü",
            "NONE 123456",
        ] {
            let mut mask = vec![255; fast.docs.len().div_ceil(8)];
            fast.pairs.as_ref().unwrap().narrow(input, &mut mask);
            fewer |=
                mask.iter().map(|n| n.count_ones() as usize).sum::<usize>() < fast.docs.len() / 10;
            for kind in ["mod", "shader", "resourcepack", "datapack", "modpack"] {
                for order in ["relevance", "downloads", "newest", "updated"] {
                    let filter = Query {
                        kind,
                        query: input,
                        game: "",
                        loader: None,
                        category: "",
                        sort: order,
                        ..sample()
                    };
                    assert_eq!(
                        plain.rank(Key::from(&filter)),
                        fast.rank(Key::from(&filter)),
                        "{kind} {order} {input}"
                    );
                }
            }
        }
        assert!(fewer);
    }

    #[test]
    fn exact_title_loader_category_and_unsaved_results() {
        let q = sample();
        let page = find(&q).unwrap();
        assert_eq!(page.hits[0].id, "AANobbMI");
        assert!(page.offline);
        assert!(find(&Query {
            query: "AANobbMI",
            ..q
        })
        .is_some());
        assert!(find(&Query {
            query: "AANobbMI",
            loader: Some("forge"),
            ..q
        })
        .is_none());
        assert!(find(&Query {
            query: "AANobbMI",
            game: "0.0.0",
            ..q
        })
        .is_none());
        assert!(find(&Query {
            category: "unknown-category",
            ..q
        })
        .is_none());
        assert!(find(&Query { offset: 1, ..q }).is_none());
        assert!(find(&Query {
            query: "!impossible query!",
            ..q
        })
        .is_none());
    }

    #[test]
    fn separate_kind_orders_match_full_catalog_including_overlaps() {
        let data = directory().unwrap();
        for kind in KINDS {
            let mask = data.records.find(kind).unwrap();
            for (sort, ids) in SORTS.into_iter().zip(&data.orders[kind]) {
                let expected = data
                    .records
                    .find(sort)
                    .unwrap()
                    .as_chunks::<2>()
                    .0
                    .iter()
                    .map(|&row| u16::from_le_bytes(row))
                    .filter(|&n| mask[n as usize / 8] & (1 << (n % 8)) != 0);
                assert!(ids.iter().copied().eq(expected), "{kind} {sort}");
                assert!(!ids.is_empty() && ids.len() < data.docs.len());
            }
        }
    }

    #[test]
    fn filters_and_pagination_preserve_facets_and_sort() {
        let q = sample();
        for (kind, game, loader, tag) in [
            ("mod", "1.20.1", Some("forge"), "utility"),
            ("modpack", "1.20.1", Some("forge"), ""),
            ("resourcepack", "1.20.1", None, "16x"),
            ("shader", "1.20.1", None, "iris"),
            ("datapack", "1.20.1", None, "adventure"),
        ] {
            let filter = Query {
                kind,
                game,
                loader,
                category: tag,
                query: "",
                sort: "downloads",
                ..q
            };
            let first = find(&filter).unwrap();
            let next = find(&Query {
                offset: 20,
                ..filter
            })
            .unwrap();
            assert!(first.total > 20);
            assert_eq!(first.total, next.total);
            let mut rows = first.hits;
            rows.extend(next.hits);
            assert!(rows.windows(2).all(|p| p[0].downloads >= p[1].downloads));
            assert_eq!(
                rows.iter()
                    .map(|h| &h.id)
                    .collect::<std::collections::HashSet<_>>()
                    .len(),
                rows.len()
            );
            assert!(
                rows.iter()
                    .all(|h| h.project_type == kind
                        || (kind == "datapack" && h.project_type == "mod"))
            );
            for sort in ["newest", "updated", "relevance"] {
                assert!(find(&Query { sort, ..filter }).is_some());
            }
        }
    }

    #[test]
    fn index_is_complete_and_matches_the_display_data() {
        let data = directory().unwrap();
        assert!(Directory::new(b"").is_none());
        for doc in &data.docs {
            assert!(catalog().hit(doc.id).is_some());
        }
        for name in ["by/downloads", "by/created", "by/updated"] {
            let mut values: Vec<_> = data
                .records
                .find(name)
                .unwrap()
                .as_chunks::<2>()
                .0
                .iter()
                .map(|b| u16::from_le_bytes([b[0], b[1]]) as usize)
                .collect();
            values.sort_unstable();
            assert!(values.into_iter().eq(0..data.docs.len()));
        }
    }
}
