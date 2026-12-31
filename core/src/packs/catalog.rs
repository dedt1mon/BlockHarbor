//! Catalog IPC returns plain display data only. The caller downloads a selected
//! pack using metadata from the API, never a URL received from the webview.
use super::Work;
use crate::{
    mods::api::{
        authors::{Query, Source},
        Api,
    },
    Result,
};
use serde_json::Value;

fn catalog(work: &Work<'_>) -> Result<Api> {
    Api::new(work.data, work.mode, work.stop.clone())
}

// First paint uses the same local registry and filters as the network query.
// A stale page may be painted during refresh but never supplies install URLs.
pub(super) fn featured(work: &Work<'_>) -> Result<Value> {
    let api = catalog(work)?.browse();
    let mut page = Query {
        kind: "modpack",
        game: "",
        loader: None,
        query: "",
        offset: 0,
        sort: "relevance",
        source: Source::All,
        category: "",
    }
    .run(|| api.cached_packs())?;
    api.attach_cached_covers(&mut page);
    Ok(page)
}

pub(super) fn shelf(
    work: &Work<'_>,
    kind: &str,
    game: &str,
    loader: &str,
    page: &super::CatalogPage,
    retained: Option<&[(String, String)]>,
) -> Result<Value> {
    // Only the offline command accepts hints. Never forward this list
    // over HTTP, derive a URL from it or reuse it for version resolution.
    if retained.is_some_and(|list| {
        list.len() > 32
            || list
                .iter()
                .any(|(id, file)| id.len() > 64 || file.len() > 160)
    }) {
        return Err("Слишком большой список миниатюр.".into());
    }
    let api = if retained.is_some() {
        Api::snapshot(work.data, work.stop.clone())?
    } else {
        catalog(work)?
    };
    api.browse().addon_catalog(
        Query {
            kind,
            game,
            loader: (!loader.is_empty()).then_some(loader),
            query: &page.query,
            offset: page.offset,
            sort: &page.sort,
            category: &page.category,
            source: Source::All,
        },
        retained,
    )
}

pub(super) fn cover_detail(work:&Work<'_>,project:&str,asset:&str,edge:u16)->Result<Value>{
    catalog(work)?.browse().cover_detail(project,asset,edge).map(Value::String)
}

pub(super) fn cover(work: &Work<'_>, project: &str, asset: &str) -> Result<Value> {
    catalog(work)?
        .browse()
        .cover(project, asset)
        .map(Value::String)
}

pub(super) fn search(
    work: &Work<'_>,
    query: &str,
    game: &str,
    loader: &str,
    sort: &str,
    offset: u32,
) -> Result<Value> {
    work.check()?;
    let api = catalog(work)?.browse();
    let mut results = Query {
        kind: "modpack",
        game,
        loader: (!loader.is_empty()).then_some(loader),
        query,
        offset,
        sort,
        source: Source::All,
        category: "",
    }
    .run(|| api.search_packs(game, loader, query, sort, offset))?;
    work.check()?;
    api.attach_cached_covers(&mut results);
    Ok(results)
}

pub(super) fn versions(
    work: &Work<'_>,
    project: &str,
    game: &str,
    loader: &str,
    preview: bool,
) -> Result<Value> {
    // Preview can use the embedded list even while another connection
    // has an exclusive lock. Never make the UI join the writer pool.
    let api = if preview {
        Api::snapshot(work.data, work.stop.clone())?
    } else {
        catalog(work)?
    };
    api.browse().pack_choices(project, game, loader, preview)
}

pub(super) fn file(
    work: &Work<'_>,
    project: &str,
    version: &str,
) -> Result<crate::mods::api::ModFile> {
    catalog(work)?.pack_file(project, version)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::NetworkMode;
    use std::sync::{atomic::AtomicBool, Arc};

    #[test]
    #[ignore = "queries public Modrinth v2 pack metadata"]
    fn live_catalog_v2() {
        let dir = tempfile::tempdir().unwrap();
        let work = Work {
            history: Default::default(),
            data: dir.path(),
            mode: NetworkMode::Auto,
            stop: Arc::new(AtomicBool::new(false)),
            stage: &|_, _, _| {},
        };
        let project = "1KVo5zza";
        let version = "N276l2ON";
        let hits = search(
            &work,
            "Fabulously Optimized",
            "1.21.1",
            "fabric",
            "relevance",
            0,
        )
        .unwrap();
        assert_eq!(hits["offline"], false);
        assert!(hits["hits"]
            .as_array()
            .unwrap()
            .iter()
            .any(|h| h["id"] == project));
        let list = versions(&work, project, "1.21.1", "fabric", false).unwrap();
        assert_eq!(list["offline"], false);
        let release = list["versions"]
            .as_array()
            .unwrap()
            .iter()
            .find(|r| r["id"] == version)
            .unwrap();
        let crate::mods::api::ModFile {
            url,
            sha512: sha,
            size,
            ..
        } = file(&work, project, version).unwrap();
        assert!(url.starts_with("https://cdn.modrinth.com/data/1KVo5zza/versions/N276l2ON/"));
        assert_eq!(sha.len(), 128);
        assert_eq!(size, release["size"]);
        assert!(
            versions(&work, project, "", "", false).unwrap()["versions"]
                .as_array()
                .unwrap()
                .len()
                > 1
        );
        println!(
            "Fabulously Optimized {} • {} bytes • exact client pack metadata verified",
            release["number"], size
        );
    }

    #[test]
    #[ignore = "downloads reviewed .mrpack files and validates archive previews without installing"]
    fn live_github_pack_previews() {
        let dir = tempfile::tempdir().unwrap();
        let work = Work {
            history: Default::default(),
            data: dir.path(),
            mode: NetworkMode::Auto,
            stop: Arc::new(AtomicBool::new(false)),
            stage: &|_, _, _| {},
        };
        let page = Query {
            kind: "modpack",
            game: "",
            loader: None,
            query: "",
            offset: 0,
            sort: "relevance",
            source: Source::Github,
            category: "",
        }
        .run(|| unreachable!())
        .unwrap();
        let hits = page["hits"].as_array().unwrap();
        assert!(!hits.is_empty());
        for hit in hits {
            let project = hit["id"].as_str().unwrap();
            for entry in hit["publisher"]["versions"].as_array().unwrap() {
                let version = entry["id"].as_str().unwrap();
                let mut pending = None;
                let op = super::super::Op::Catalog {
                    project: project.into(),
                    version: version.into(),
                };
                let preview = work.execute(op, &mut pending, None).unwrap();
                assert!(pending.is_some());
                assert_eq!(preview["format"], "mrpack");
                assert_eq!(preview["version"], entry["games"][0]);
                assert_eq!(preview["loader"], entry["loaders"][0]);
                assert!(!preview.to_string().contains("https://"));
                eprintln!(
                    "Verified GitHub pack {project} {version} {}",
                    preview["version"]
                );
            }
        }
    }
}
