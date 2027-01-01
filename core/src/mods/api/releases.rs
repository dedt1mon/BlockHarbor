//! Version pickers only. Neither the embedded lists nor the compact pack
//! cache can supply an artifact, a dependency or an installation decision.
use super::{key, target, Api, Result, Version, MISS};
use crate::mods::resolve;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::io::Read;

#[path = "release_row.rs"]
mod release_row;
pub(super) use release_row::Release;

impl Release {
    pub(super) fn new(v: Version, size: u64) -> Self {
        Self {
            id: v.id,
            name: v.name,
            number: v.version_number,
            kind: v.version_type,
            date: v.date_published,
            games: v.game_versions,
            loaders: v.loaders,
            size,
        }
    }

    fn label(self) -> Value {
        Value::Object(
            [
                ("id", self.id),
                ("name", self.name),
                ("number", self.number),
                ("kind", self.kind),
                ("date", self.date),
            ]
            .into_iter()
            .map(|(k, v)| (k.to_owned(), Value::String(v)))
            .collect(),
        )
    }

    pub(super) fn pack_label(mut self) -> Value {
        // Preserve the pack IPC shape, moving strings into the response
        // instead of reserializing and copying every field.
        let games = std::mem::take(&mut self.games);
        let loaders = std::mem::take(&mut self.loaders);
        let size = self.size;
        let mut out = self.label();
        out["games"] = Value::Array(games.into_iter().map(Value::String).collect());
        out["loaders"] = Value::Array(loaders.into_iter().map(Value::String).collect());
        out["size"] = Value::from(size);
        out
    }

    fn supports(name: &str, is_mod: bool) -> bool {
        matches!(name, "forge" | "neoforge" | "fabric")
            || (!is_mod && matches!(name, "vanilla" | "minecraft"))
    }

    pub(super) fn filter(mut rows: Vec<Self>, kind: &str, game: &str, loader: &str) -> Vec<Self> {
        let is_mod = kind == "mod";
        let mut seen = HashSet::new();
        let native = |r: &Self| r.loaders.iter().any(|l| l == loader);
        for r in &mut rows {
            r.loaders.retain(|l| Self::supports(l, is_mod));
        }
        rows.retain(|r| {
            key(&r.id).is_ok()
                && r.eligible(is_mod)
                && (game.is_empty() || r.games.iter().any(|g| g == game))
                && !r.loaders.is_empty()
                && (loader.is_empty() || native(r))
                && seen.insert(r.id.clone())
        });
        rows.sort_by_cached_key(|r| r.order(is_mod));
        rows
    }
}

// Sorted, fixed-width directory built by core/build.rs. Never warm the
// release snapshot at startup, and never cache inflated buffers per project.
fn project_bytes(directory: &[u8], blocks: &[u8], kind: &str, project: &str) -> Option<Vec<u8>> {
    let tag = match kind {
        "mod" => 0u8,
        "modpack" => 1,
        _ => return None,
    };
    if project.len() != 8 || key(project).is_err() {
        return None;
    }
    let (entries, tail) = directory.as_chunks::<21>();
    if !tail.is_empty() {
        return None;
    }
    let n = entries
        .binary_search_by(|row| (row[0], &row[1..9]).cmp(&(tag, project.as_bytes())))
        .ok()?;
    let row = &entries[n];
    let number = |at: usize| u32::from_le_bytes(row[at..at + 4].try_into().unwrap()) as usize;
    let block = blocks.get(number(9)..number(13))?;
    let size = number(17);
    if !(1..=12 * 1024 * 1024).contains(&size) {
        return None;
    }
    // The extra byte forces the decoder to verify the gzip trailer even
    // when the uncompressed size exactly fills the destination.
    let mut data = Vec::with_capacity(size + 1);
    flate2::read::GzDecoder::new(block)
        .take(size as u64 + 1)
        .read_to_end(&mut data)
        .ok()?;
    (data.len() == size).then_some(data)
}

// Only materialize rows from matching groups. The compiler validated
// project ownership, bounds and uniqueness, then applied the same order()
// as live data. No untrusted cache entries use this path.
fn pick(raw: &[u8], kind: &str, project: &str, game: &str, loader: &str) -> Option<Vec<Release>> {
    fn small(raw: &mut &[u8]) -> Option<usize> {
        Some(u16::from_le_bytes(raw.split_off(..2)?.try_into().ok()?) as usize)
    }
    fn text<'a>(raw: &mut &'a [u8]) -> Option<&'a str> {
        let n = small(raw)?;
        std::str::from_utf8(raw.split_off(..n)?).ok()
    }
    fn list<'a>(raw: &mut &'a [u8], max: usize) -> Option<Vec<&'a str>> {
        let n = small(raw)?;
        if n > max {
            return None;
        }
        (0..n).map(|_| text(raw)).collect()
    }
    let is_mod = kind == "mod";
    let mut raw = raw;
    if *raw.split_off_first()? != u8::from(!is_mod) || raw.split_off(..8)? != project.as_bytes() {
        return None;
    }
    let count = small(&mut raw)?;
    if count > raw.len() / 4 {
        return None;
    }
    let mut groups = Vec::with_capacity(count);
    for _ in 0..count {
        let games = list(&mut raw, 4096)?;
        let mut loaders = list(&mut raw, 128)?;
        loaders.retain(|l| Release::supports(l, is_mod));
        let compatible = game.is_empty() || games.contains(&game);
        let native = loader.is_empty() || loaders.contains(&loader);
        let group = if compatible && native && !loaders.is_empty() {
            Some((games, loaders))
        } else {
            None
        };
        groups.push(group);
    }
    let mut result = Vec::new();
    while !raw.is_empty() {
        let idx = small(&mut raw)?;
        let bytes = small(&mut raw)?;
        let mut row = raw.split_off(..bytes)?;
        let Some((games, loaders)) = groups.get(idx)? else {
            continue;
        };
        let data = Release {
            id: std::str::from_utf8(row.split_off(..8)?).ok()?.into(),
            name: text(&mut row)?.into(),
            number: text(&mut row)?.into(),
            kind: match row.split_off_first()? {
                0 => "release",
                1 => "beta",
                2 => "alpha",
                _ => return None,
            }
            .into(),
            date: text(&mut row)?.into(),
            games: games.iter().map(|&s| s.to_owned()).collect(),
            loaders: loaders.iter().map(|&s| s.to_owned()).collect(),
            size: if is_mod && row.is_empty() {
                0
            } else {
                u32::from_le_bytes(row.try_into().ok()?).into()
            },
        };
        if key(&data.id).is_err() || !data.eligible(is_mod) {
            return None;
        }
        result.push(data);
    }
    Some(result)
}

pub(super) fn indexed_match(kind: &str, project: &str, game: &str, loader: &str) -> Option<bool> {
    let source = crate::catalog_data::get();
    let raw = project_bytes(source.release_directory, source.releases, kind, project)?;
    pick(&raw, kind, project, game, loader).map(|rows| rows.iter().any(|r| r.kind != "alpha"))
}

pub(super) fn snapshot(kind: &str, project: &str, game: &str, loader: &str) -> Vec<Release> {
    let source = crate::catalog_data::get();
    project_bytes(source.release_directory, source.releases, kind, project)
        .and_then(|raw| pick(&raw, kind, project, game, loader))
        .unwrap_or_default()
}

impl Api {
    pub(crate) fn mod_choices(
        mut self,
        project: &str,
        game: &str,
        loader: &str,
        preview: bool,
    ) -> Result<Value> {
        key(project)?;
        target(game, loader)?;
        self.cache_only = preview;
        let result = self.versions_with_status(project, game, loader);
        self.http.check()?;
        let (rows, stale) = match result {
            Ok((versions, stale)) => {
                let rows = resolve::sorted(versions, game, loader)
                    .into_iter()
                    .filter_map(|v| {
                        let file = resolve::primary(&v)?;
                        Some(json!({"id":v.id, "name":v.name, "number":v.version_number,
                            "kind":v.version_type, "date":v.date_published,
                            "size":file.size, "sha512":file.sha512}))
                    })
                    .collect::<Vec<_>>();
                (rows, stale)
            }
            Err(err) if preview && err == MISS => (
                snapshot("mod", project, game, loader).into_iter().map(Release::label).collect(), true,
            ),
            Err(err) => return Err(err),
        };
        let labels = Value::Array(rows);
        if preview || stale {
            // A failed refresh must not promote expired SQL rows to the
            // WebView's fresh five-minute release cache.
            let mut reply = json!({"offline":stale});
            if preview {
                reply["preview"] = Value::Bool(stale);
            }
            reply["versions"] = labels;
            Ok(reply)
        } else {
            // Preserve the original IPC shape for the normal online query.
            Ok(labels)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn decode(line: &[u8], kind: &str, project: &str) -> Option<Vec<Release>> {
        let (category, owner, versions): (&str, &str, Vec<Release>) =
            serde_json::from_slice(line).ok()?;
        (category == kind && owner == project && key(owner).is_ok()).then_some(versions)
    }

    #[test]
    fn embedded_rows_are_project_scoped_filtered_and_never_treated_as_artifacts() {
        let data = concat!(
            "[\"mod\",\"aa\",[",
            r#"{"id":"f","games":["1.20.1"],"loaders":["fabric"],"name":"one","number":"1","kind":"release","date":"2025-01-02T00:00:00Z"},"#,
            r#"{"id":"q","games":["1.20.1"],"loaders":["quilt"],"name":"two","number":"2","kind":"beta","date":"2025-01-03T00:00:00Z"},"#,
            r#"{"id":"a","games":["1.20.1"],"loaders":["fabric"],"name":"three","number":"3","kind":"alpha","date":"2025-02-01T00:00:00Z"}]]"#,
        ).as_bytes();
        assert!(decode(data, "modpack", "aa").is_none());
        assert!(decode(data, "mod", "bb").is_none());
        assert!(decode(br#"["mod","../ab",[]]"#, "mod", "../ab").is_none());
        let read = |kind, game, loader| {
            let rows = decode(data, "mod", "aa").unwrap();
            Release::filter(rows, kind, game, loader)
                .into_iter()
                .map(|r| r.id)
                .collect::<Vec<_>>()
        };
        assert_eq!(read("mod", "1.20.1", "fabric"), ["f", "a"]);
        assert!(read("mod", "1.20.1", "quilt").is_empty());
        assert!(!read("mod", "1.20.1", "").iter().any(|id| id == "q"));
        assert!(read("mod", "1.21.1", "fabric").is_empty());
        assert!(read("mod", "1.20.1", "forge").is_empty());
        assert!(read("modpack", "", "").is_empty());
    }

    #[test]
    fn every_bundled_release_list_decodes_as_display_only_data() {
        let source = crate::catalog_data::get();
        // The uncompressed reference is linked only into this test executable.
        let raw = include_str!("release_index.jsonl");
        assert_eq!(source.release_directory.len(), raw.lines().count() * 21);
        assert!(source.release_directory.len() + source.releases.len() < raw.len());
        for line in raw.lines() {
            let (kind, id, _): (&str, &str, serde::de::IgnoredAny) =
                serde_json::from_str(line).unwrap();
            let body = project_bytes(source.release_directory, source.releases, kind, id).unwrap();
            let all = decode(line.as_bytes(), kind, id).unwrap();
            let rows = pick(&body, kind, id, "", "").unwrap();
            assert_eq!(rows, Release::filter(all, kind, "", ""), "{kind}/{id}");
            for (game, loader) in [
                ("1.20.1", "forge"),
                ("1.21.1", "quilt"),
                ("", "fabric"),
                ("1.20.1", ""),
                ("no-such-version", "quilt"),
            ] {
                let original = decode(line.as_bytes(), kind, id).unwrap();
                assert_eq!(
                    pick(&body, kind, id, game, loader).unwrap(),
                    Release::filter(original, kind, game, loader),
                    "{kind}/{id}/{game}/{loader}"
                );
            }
            assert!(pick(&body, kind, "mismatch", "", "").is_none());
            assert!(pick(&body[..body.len() - 1], kind, id, "", "").is_none());
            for row in rows {
                assert!(key(&row.id).is_ok(), "{kind}/{id}");
                assert!(!row.id.starts_with("BHghV"));
                if kind == "modpack" {
                    assert!((1..=512 * 1024 * 1024).contains(&row.size), "{id}");
                }
            }
        }
    }

    #[test]
    fn damaged_gzip_or_directory_affects_only_the_requested_project() {
        let source = crate::catalog_data::get();
        let directory = source.release_directory;
        let (first, second) = (&directory[..21], &directory[21..42]);
        let read = |dir: &[u8], data: &[u8], row: &[u8]| {
            let kind = if row[0] == 0 { "mod" } else { "modpack" };
            let id = std::str::from_utf8(&row[1..9]).unwrap();
            project_bytes(dir, data, kind, id)
        };
        let mut blocks = source.releases.to_vec();
        let end = u32::from_le_bytes(first[13..17].try_into().unwrap()) as usize;
        blocks[end - 8] ^= 1; // corrupt the first member's CRC, leave the next intact
        assert!(read(directory, &blocks, first).is_none());
        assert!(read(directory, &blocks, second).is_some());
        assert!(read(directory, &source.releases[..end - 1], first).is_none());
        assert!(read(&directory[..22], source.releases, first).is_none());
        for at in [9, 13, 17] {
            let mut bad = first.to_vec();
            bad[at..at + 4].fill(255);
            assert!(read(&bad, source.releases, first).is_none());
        }
        assert!(project_bytes(directory, source.releases, "shader", "12345678").is_none());
        assert!(project_bytes(directory, source.releases, "mod", "../ab").is_none());
    }

    #[test]
    fn both_legacy_and_preview_requests_are_accepted_by_ipc() {
        use crate::{mods, packs};
        for local in [false, true] {
            let mut query = json!({"action":"versions", "project":"Example1"});
            if local {
                query["preview"] = json!(true);
            }
            assert!(matches!(serde_json::from_value(query.clone()),
                Ok(mods::Op::Versions{preview,..}) if preview == local));
            query["game"] = json!("");
            query["loader"] = json!("");
            assert!(
                matches!(serde_json::from_value(query), Ok(packs::Op::Versions{preview,..}) if preview == local)
            );
        }
    }
}
