//! Versioned, application-specific BlockHarbor API for Minecraft Java maps.
//! Only scalar filters and identifiers leave the launcher. The service owns
//! the CurseForge credential and checks distribution on every new installation.
mod http;
mod icons;
#[cfg(test)]
mod tests;
use super::{Op, Work};
use crate::{NetworkMode, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use http::Client;
use reqwest::header::HeaderMap;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};
use std::time::{Duration, Instant};
use url::Url;

const PAGE: u32 = 20;
const WINDOW: u32 = 10_000;
const MAX_MAP: u64 = 2 * 1024 * 1024 * 1024;
const INVALID: &str = "CURSE_INVALID";
const OFFLINE: &str = "CURSE_UNAVAILABLE";
const INTEGRITY: &str = "CURSE_INTEGRITY";
const TOO_LARGE: &str = "CURSE_TOO_LARGE";

// Each search replaces the page and cancels outstanding thumbnail work.
// Only URLs of not-yet-displayed icons from that one page are held in memory.
#[derive(Default)]
pub(crate) struct MapPage {
    pub(crate) stop: Arc<AtomicBool>,
    art: Mutex<HashMap<u32, Url>>,
}

fn issue(value: &Value) -> Option<&str> {
    value.as_str().filter(|code| {
        matches!(
            *code,
            INVALID
                | OFFLINE
                | TOO_LARGE
                | INTEGRITY
                | "CURSE_LIMIT"
                | "CURSE_SELECT_FILE"
                | "CURSE_RESTRICTED"
                | "CURSE_INCOMPATIBLE"
        )
    })
}
fn valid_id(id: u32) -> bool {
    (1..=i32::MAX as u32).contains(&id)
}
fn id(value: &Value) -> Result<u32> {
    value
        .as_u64()
        .and_then(|n| u32::try_from(n).ok())
        .filter(|n| valid_id(*n))
        .ok_or_else(|| INVALID.into())
}
fn label(v: &Value, chars: usize) -> String {
    v.as_str()
        .unwrap_or_default()
        .chars()
        .filter(|c| !c.is_control() && !matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))
        .take(chars)
        .collect::<String>()
        .trim()
        .to_string()
}

fn valid_offset(offset: u32) -> bool {
    offset <= WINDOW - PAGE && offset.is_multiple_of(PAGE)
}

fn page(
    raw: &Value,
    offset: u32,
    mut item: impl FnMut(u32, &Value) -> Result<Value>,
) -> Result<Value> {
    let rows = raw["items"].as_array().ok_or(OFFLINE)?;
    if !valid_offset(offset)
        || rows.len() > PAGE as usize
        || raw["offset"] != offset
        || raw["pageSize"] != PAGE
    {
        return Err(INVALID.into());
    }
    let total = raw["total"].as_u64().ok_or(OFFLINE)?;
    let mut ids = HashSet::new();
    let mut items = Vec::new();
    for row in rows {
        let project = id(&row["id"])?;
        if !ids.insert(project) {
            return Err(INVALID.into());
        }
        items.push(item(project, row)?);
    }
    Ok(
        json!({"items":items,"offset":offset,"total":total,"limited":total>WINDOW as u64,
        "more":((offset+PAGE) as u64)<total.min(WINDOW as u64),"pageSize":PAGE}),
    )
}

fn projects(raw: &Value, offset: u32, page_ref: &MapPage) -> Result<Value> {
    let mut urls = HashMap::new();
    let mut result = page(raw, offset, |project, p| {
        let name = label(&p["project"], 128);
        if name.is_empty() {
            return Err(INVALID.into());
        }
        if let Some(url) = icons::address(&p["thumbnailUrl"]) {
            urls.insert(project, url);
        }
        let mut slug = label(&p["slug"], 128);
        if !slug
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        {
            slug.clear();
        }
        Ok(json!({
            "id":project,"project":name,"author":label(&p["author"],80),
            "summary":label(&p["summary"],320),
            "downloads":p["downloads"].as_u64().unwrap_or_default(),
            "allowed":p["allowed"]==true,"slug":slug,"hasIcon":urls.contains_key(&project),
            "icon":null
        }))
    })?;
    let mut categories = Vec::new();
    for c in raw["categories"]
        .as_array()
        .ok_or(OFFLINE)?
        .iter()
        .take(512)
    {
        let name = label(&c["name"], 64);
        if !name.is_empty() {
            categories.push(json!({"id":id(&c["id"])?,"name":name}));
        }
    }
    result["categories"] = Value::Array(categories);
    if let Some(items) = result["items"].as_array_mut() {
        crate::mods::api::descriptions::register(items, "summary");
    }
    if page_ref.stop.load(Ordering::Acquire) {
        return Err(OFFLINE.into());
    }
    *page_ref.art.lock().unwrap_or_else(|e| e.into_inner()) = urls;
    Ok(result)
}

fn files(raw: &Value, offset: u32, game: &str) -> Result<Value> {
    page(raw, offset, |file, f| {
        let name = label(&f["name"], 128);
        let versions: Vec<_> = f["versions"]
            .as_array()
            .ok_or(INVALID)?
            .iter()
            .take(256)
            .map(|v| label(v, 48))
            .filter(|v| !v.is_empty())
            .collect();
        let size = f["size"].as_u64().unwrap_or_default();
        let reason = issue(&f["reason"]);
        Ok(
            json!({"id":file,"name":name,"versions":versions,"size":size,
            "release":f["release"].as_u64().unwrap_or_default(),
            "compatible":f["compatible"]==true && versions.iter().any(|v|v==game),
            "allowed":f["allowed"]==true && reason.is_none() && (1..=MAX_MAP).contains(&size),
            "reason":reason}),
        )
    })
}

impl Op {
    pub(crate) fn curse_browse(
        self,
        mode: NetworkMode,
        page: Arc<MapPage>,
        game: &str,
    ) -> Result<Value> {
        let api = Client::new(mode, page.stop.clone());
        if matches!(self, Self::CurseAccess {}) {
            return Ok(json!({"managed":true,"configured":api.is_ok_and(|a|a.ready())}));
        }
        let api = api?;
        match self {
            Self::CurseSearch {
                query,
                category,
                sort,
                offset,
                compatible: _,
            } => {
                if !valid_offset(offset)
                    || query.chars().count() > 128
                    || query.chars().any(char::is_control)
                    || !matches!(sort, 1..=6 | 8)
                    || category > i32::MAX as u32
                {
                    return Err(INVALID.into());
                }
                let raw = api.page(
                    "/v1/maps/search",
                    &json!({"query":query.trim(),"category":category,
                    "sort":sort,"offset":offset,"compatible":true,"game":game}),
                )?;
                projects(&raw, offset, &page)
            }
            Self::CurseFiles {
                project,
                offset,
                compatible: _,
            } => {
                if !valid_offset(offset) || !valid_id(project) {
                    return Err(INVALID.into());
                }
                let raw = api.page(
                    "/v1/maps/files",
                    &json!({"project":project,"offset":offset,
                    "compatible":true,"game":game}),
                )?;
                files(&raw, offset, game)
            }
            Self::CurseIcon { project } => {
                let url = page
                    .art
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .remove(&project)
                    .ok_or(INVALID)?;
                icons::image(&api.image(&url)?).map(Value::String)
            }
            _ => Err(INVALID.into()),
        }
    }
}

#[derive(Debug)]
struct Archive {
    name: String,
    file: u32,
    size: u64,
    sha1: [u8; 20],
}

fn metadata(headers: &HeaderMap, project: u32, requested: u32) -> Result<Archive> {
    let header = |key: &str| {
        let mut values = headers.get_all(key).iter();
        let value = values
            .next()
            .and_then(|v| v.to_str().ok())
            .ok_or(INTEGRITY)?;
        if values.next().is_some() {
            return Err(INTEGRITY);
        }
        Ok(value)
    };
    if !header("content-type")?.eq_ignore_ascii_case("application/zip")
        || headers.contains_key("transfer-encoding")
        || headers.contains_key("content-encoding")
        || header("x-bh-project")?.parse::<u32>().ok() != Some(project)
    {
        return Err(INTEGRITY.into());
    }
    let size = header("content-length")?
        .parse::<u64>()
        .map_err(|_| INTEGRITY)?;
    if size > MAX_MAP {
        return Err(TOO_LARGE.into());
    }
    let file = header("x-bh-file")?.parse::<u32>().map_err(|_| INTEGRITY)?;
    if !valid_id(file) || (requested != 0 && requested != file) || size == 0 {
        return Err(INTEGRITY.into());
    }
    let mut sha1 = [0; 20];
    hex::decode_to_slice(header("x-bh-sha1")?, &mut sha1).map_err(|_| INTEGRITY)?;
    let raw = STANDARD
        .decode(header("x-bh-name")?)
        .map_err(|_| INTEGRITY)?;
    let name = String::from_utf8(raw).map_err(|_| INTEGRITY)?;
    if name.is_empty() || label(&Value::String(name.clone()), 128) != name {
        return Err(INTEGRITY.into());
    }
    Ok(Archive {
        name,
        file,
        size,
        sha1,
    })
}

pub(super) fn install(work: &Work<'_>, project: u32, file: u32) -> Result<Value> {
    use std::io::Write;
    if !valid_id(project) || (file != 0 && !valid_id(file)) {
        return Err(INVALID.into());
    }
    work.check()?;
    let installed = super::scan::maps::installed_curse(work, project)?;
    if file != 0 && installed.contains(&file) {
        return Err(super::scan::maps::DUPLICATE.into());
    }
    let api = Client::new(work.mode, work.stop.clone())?;
    // "Latest" is not an identity. Resolve it before requesting any archive
    // if this profile already contains a file from the project.
    let file = if file == 0 && !installed.is_empty() {
        let raw = api.page("/v1/maps/files", &json!({
            "project":project, "offset":0, "compatible":true, "game":work.p.version
        }))?;
        let page = files(&raw, 0, &work.p.version)?;
        let row = page["items"].as_array().ok_or(INVALID)?.iter()
            .filter(|r| r["allowed"] == true && r["compatible"] == true)
            .min_by_key(|r| match r["release"].as_u64() {
                Some(n @ 1..=3) => n,
                _ => 4,
            })
            .ok_or("CURSE_SELECT_FILE")?;
        let resolved = id(&row["id"])?;
        if installed.contains(&resolved) {
            return Err(super::scan::maps::DUPLICATE.into());
        }
        resolved
    } else {
        file
    };
    work.check()?;
    let mut response =
        api.archive(&json!({"project":project,"file":file,"game":work.p.version}))?;
    let record = metadata(response.headers(), project, file)?;
    work.check()?;
    crate::ensure_real(work.data)?;
    super::backup::check_space(work.data, record.size)?;
    let stage = tempfile::Builder::new()
        .prefix(".bh-cf-map-")
        .tempdir_in(work.data)
        .map_err(crate::disk)?;
    let path = stage.path().join("map.zip");
    let mut output = std::fs::File::create_new(&path).map_err(crate::disk)?;
    let title = format!("CurseForge-{project}-{}.zip", record.file);
    let ticket = work
        .history
        .begin(std::path::Path::new(&title), record.size, &work.stop);
    ticket.start(0, record.size);
    let mut received = 0u64;
    (work.stage)("Скачиваем карту", 0, record.size);
    api.run(async {
        let mut last = Instant::now();
        while let Some(bytes) = response.chunk().await.map_err(|_| OFFLINE)? {
            work.check()?;
            received += bytes.len() as u64;
            if received > record.size {
                return Err(INTEGRITY.into());
            }
            output.write_all(&bytes).map_err(crate::disk)?;
            ticket.received(bytes.len());
            if last.elapsed() >= Duration::from_millis(80) || received == record.size {
                (work.stage)("Скачиваем карту", received, record.size);
                last = Instant::now();
            }
        }
        if received != record.size {
            return Err(INTEGRITY.into());
        }
        Ok(())
    })?;
    output.sync_all().map_err(crate::disk)?;
    drop(output);
    ticket.verify();
    // Verify the exact handle used for unpacking, including a recheck of SHA-1.
    let installed =
        super::scan::maps::install_online(work, &path, &record.name, record.size, record.sha1,
            project, record.file)?;
    ticket.done();
    Ok(installed)
}
