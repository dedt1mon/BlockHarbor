//! Exact display-only Modrinth shelves. Projects and thumbnails are shared
//! across pages. No file URLs, version IDs or install decisions from here.
pub(super) mod filters;

pub(crate) fn warm_search() {
    filters::prepare();
}
use super::{Hit, Result, Search};
use base64::{engine::general_purpose::STANDARD, Engine};
use std::cmp::Ordering;

// At startup, never parse the whole catalog or allocate an in-memory copy.
// The first offset equals the directory size. The last marks the end of data.
struct Index(&'static [u8]);
impl Index {
    fn offset(&self, n: usize) -> Option<usize> {
        let start = n.checked_mul(4)?;
        let bytes = self.0.get(start..)?.first_chunk::<4>()?;
        Some(u32::from_le_bytes(*bytes) as usize)
    }

    fn len(&self) -> Option<usize> {
        let first = self.offset(0)?;
        if !first.is_multiple_of(4) || first > self.0.len() {
            return None;
        }
        let count = (first / 4).checked_sub(1)?;
        (self.offset(count)? == self.0.len()).then_some(count)
    }

    fn entry(&self, n: usize) -> Option<(&'static [u8], &'static [u8])> {
        let row = self
            .0
            .get(self.offset(n)?..self.offset(n.checked_add(1)?)?)?;
        let sep = row.iter().position(|&b| b == 0)?;
        Some((&row[..sep], &row[sep + 1..]))
    }

    fn find(&self, key: &str) -> Option<&'static [u8]> {
        let (mut lo, mut hi) = (0, self.len()?);
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let (name, data) = self.entry(mid)?;
            match name.cmp(key.as_bytes()) {
                Ordering::Less => lo = mid + 1,
                Ordering::Greater => hi = mid,
                Ordering::Equal => return Some(data),
            }
        }
        None
    }

    fn hit(&self, id: &str) -> Option<Hit> {
        let (name, data) = self.entry(card(id)?.0)?;
        if name.strip_prefix(b"h/")? != id.as_bytes() {
            return None;
        }
        let mut hit: Hit = serde_json::from_slice(data).ok()?;
        if hit.description.is_empty() {
            hit.description = filters::excerpt(id, &hit.author).unwrap_or_default();
        }
        (hit.id == id).then_some(hit)
    }
}

fn card(id: &str) -> Option<(usize, usize)> {
    let key = u64::from_be_bytes(id.as_bytes().try_into().ok()?);
    let (rows, tail) = crate::catalog_data::get().cards.as_chunks::<16>();
    if !tail.is_empty() {
        return None;
    }
    let n = rows
        .binary_search_by_key(&key, |row| {
            u64::from_be_bytes(*row.first_chunk::<8>().unwrap())
        })
        .ok()?;
    let row = &rows[n];
    Some((
        u32::from_le_bytes(row[8..12].try_into().ok()?) as usize,
        u32::from_le_bytes(row[12..].try_into().ok()?) as usize,
    ))
}

fn catalog() -> Index {
    Index(crate::catalog_data::get().shelf)
}

pub(super) fn lookup(kind: &str, game: &str, loader: &str, offset: u32) -> Result<Search> {
    const MISS: &str = "Каталог ещё не загружен.";
    if loader == "quilt" || [kind, game, loader].iter().any(|s| s.contains('/')) {
        return Err(MISS.into());
    }
    let data = catalog();
    let row = data
        .find(&format!("p/{kind}/{game}/{loader}/{offset}"))
        .ok_or(MISS)?;
    let (total, ids): (u32, Vec<&str>) = serde_json::from_slice(row).map_err(|_| MISS)?;
    let hits = ids
        .into_iter()
        .map(|id| data.hit(id))
        .collect::<Option<Vec<_>>>()
        .ok_or(MISS)?;
    Ok(Search {
        hits,
        total,
        offline: true,
    })
}

// Old and new asset names for the same project must never alias.
pub(super) fn icon(project: &str, file: &str) -> Option<String> {
    if project.len() != 8 || project.contains('/') || file.contains('/') {
        return None;
    }
    let data = catalog();
    let default;
    let file = if file.is_empty() {
        default = data.hit(project)?.icon_asset?;
        &default
    } else {
        file
    };
    let (key, bytes) = data.entry(card(project)?.1)?;
    let path = key.strip_prefix(b"i/")?.strip_prefix(project.as_bytes())?;
    if path.strip_prefix(b"/")? != file.as_bytes() {
        return None;
    }
    if !(24..=24576).contains(&bytes.len())
        || !bytes.starts_with(b"RIFF")
        || &bytes[8..12] != b"WEBP"
    {
        return None;
    }
    let mut uri = String::with_capacity(24 + bytes.len().div_ceil(3) * 4);
    uri.push_str("data:image/webp;base64,");
    STANDARD.encode_string(bytes, &mut uri);
    Some(uri)
}

#[cfg(test)]
mod tests {
    use super::super::{covers, key};
    use super::*;

    #[test]
    fn exact_preview_has_ids_and_labels_only() {
        for (kind, engine) in [
            ("mod", "forge"),
            ("mod", "fabric"),
            ("mod", "neoforge"),
            ("shader", ""),
            ("resourcepack", ""),
            ("datapack", ""),
        ] {
            for offset in [0, 20, 40, 400] {
                assert!(
                    lookup(kind, "1.21.1", engine, offset).is_ok(),
                    "{kind}/{engine}/{offset}"
                );
            }
        }
        let packs = lookup("modpack", "", "", 0).unwrap();
        assert_ne!(
            packs.hits[0].id,
            lookup("modpack", "", "", 980).unwrap().hits[0].id
        );
        assert!(lookup("mod", "1.21.1", "vanilla", 0).is_err());
        assert!(lookup("mod", "1.21.1", "", 0).is_err());
        assert!(lookup("shader", "1.21.1", "forge", 0).is_err());
        assert!(lookup("datapack", "0.0.0", "", 0).is_err());
        assert!(lookup("modpack", "", "", 1).is_err());
        let index = catalog();
        let mut previous: &[u8] = &[];
        for n in 0..index.len().unwrap() {
            let (name, bytes) = index.entry(n).unwrap();
            assert!(name > previous);
            previous = name;
            let name = std::str::from_utf8(name).unwrap();
            if name.starts_with("i/") {
                continue;
            }
            let serialized = std::str::from_utf8(bytes).unwrap();
            for blocked in ["versionId", "files", "sha512", "publisher", "url"] {
                assert!(!serialized.contains(&format!("\"{blocked}\":")));
            }
            assert!(!serialized.contains("://"));
            if let Some(id) = name.strip_prefix("h/") {
                key(id).unwrap();
                if let Some(asset) = index.hit(id).unwrap().icon_asset {
                    let url = format!("https://cdn.modrinth.com/data/{id}/{asset}");
                    assert!(covers::asset(id, &url).is_some(), "{asset}");
                }
            } else {
                let page = name.strip_prefix("p/").unwrap();
                let (_, ids): (u32, Vec<&str>) = serde_json::from_slice(bytes).unwrap();
                assert!((1..=20).contains(&ids.len()));
                for id in ids {
                    let hit = index.hit(id).unwrap();
                    assert!(
                        page.starts_with(&format!("{}/", hit.project_type))
                            || (page.starts_with("datapack/") && hit.project_type == "mod")
                    );
                }
            }
        }
    }

    #[test]
    fn preview_images_are_exact_and_bounded() {
        let index = catalog();
        let mut count = 0;
        for n in 0..index.len().unwrap() {
            let (name, bytes) = index.entry(n).unwrap();
            let Some(name) = std::str::from_utf8(name).unwrap().strip_prefix("i/") else {
                continue;
            };
            let (id, file) = name.split_once('/').unwrap();
            let encoded = icon(id, file).unwrap();
            assert!(encoded.starts_with("data:image/webp;base64,"));
            assert_eq!(encoded, icon(id, "").unwrap());
            assert!(icon(id, "different.png").is_none());
            assert_eq!(
                STANDARD.decode(encoded.split_once(',').unwrap().1).unwrap(),
                bytes
            );
            count += 1;
        }
        assert!(count > 100);
        assert!(icon("unknown", "").is_none());
    }

    #[test]
    fn compact_index_preserves_every_card_and_cover_identity() {
        let data = catalog();
        let mut cards = 0;
        for n in 0..data.len().unwrap() {
            let (key, _) = data.entry(n).unwrap();
            if let Some(id) = key.strip_prefix(b"h/") {
                let id = std::str::from_utf8(id).unwrap();
                let (project, icon) = card(id).unwrap();
                assert_eq!(project, n);
                if icon != u32::MAX as usize {
                    let (image, _) = data.entry(icon).unwrap();
                    assert!(image.starts_with(format!("i/{id}/").as_bytes()));
                }
                cards += 1;
            }
        }
        assert_eq!(crate::catalog_data::get().cards.len(), cards * 16);
        assert!(card("../").is_none());
        assert!(card("ZZZZZZZ!").is_none());
    }

    #[test]
    fn malformed_catalog_is_a_cache_miss() {
        for bytes in [
            &[][..],
            &[0xff; 8],
            &[8, 0, 0, 0, 9, 0, 0, 0, 65],
            &[4, 0, 0, 0],
        ] {
            assert!(Index(bytes).find("A").is_none());
        }
    }
}
