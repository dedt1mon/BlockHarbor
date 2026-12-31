//! The WebView can only open a picker. This report never copies logs, paths,
//! mod display names, command lines or arbitrary version strings out of a JAR.
use super::{
    history::{self, Event},
    Finding, Scan,
};
use crate::{disk, packs::native, profiles::Profile, Result};
use serde_json::{json, Value};
use std::io::Write;
use std::path::{Path, PathBuf};
use time::{format_description::well_known::Rfc3339, macros::format_description, OffsetDateTime};

fn date(ms: u64) -> OffsetDateTime {
    // Drop fractional seconds only for displayed/exported timestamps.
    OffsetDateTime::from_unix_timestamp((ms / 1000) as i64).unwrap_or(OffsetDateTime::UNIX_EPOCH)
}
fn iso(ms: u64) -> String {
    date(ms)
        .format(&Rfc3339)
        .unwrap_or_else(|_| "1970-01-01T00:00:00Z".into())
}
fn stem() -> Result<String> {
    let stamp = date(history::now())
        .format(format_description!(
            "[year][month][day]-[hour][minute][second]"
        ))
        .map_err(|_| "Не удалось определить дату отчёта.")?;
    Ok(format!("BlockHarbor-errors-{stamp}"))
}
pub(crate) fn pick() -> Result<Option<PathBuf>> {
    native::report_path(&stem()?)
}
pub(crate) fn download(data: &Path, p: &Profile, scan: &Scan, events: &[Event]) -> Result<Value> {
    let dir = crate::manager::media::downloads()?;
    let title = stem()?;
    for n in 0..1000 {
        let name = if n == 0 {
            format!("{title}.json")
        } else {
            format!("{title} ({n}).json")
        };
        let path = dir.join(&name);
        if path.try_exists().map_err(disk)? {
            continue;
        }
        save(&path, data, p, scan, events)?;
        return Ok(json!({"name":name}));
    }
    Err("Не удалось выбрать имя файла отчёта.".into())
}

fn summary(f: &Finding) -> Value {
    let mut params = serde_json::Map::new();
    for key in ["modId", "dependency", "confidence", "source"] {
        if let Some(s) = f.params.get(key).filter(|s| {
            s.len() <= 64
                && s.bytes().all(|c| {
                    c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, b'-' | b'_' | b'.')
                })
        }) {
            params.insert(key.to_owned(), json!(s));
        }
    }
    json!({"id":f.id,"severity":f.severity,"title":f.title,"advice":f.advice,"actions":f.actions,"params":params})
}
fn report(p: &Profile, scan: &Scan, events: &[Event]) -> Value {
    let errors:Vec<_>=events.iter().take(history::LIMIT).filter_map(|e|{
        let first=e.findings.first()?;
        let mut details=vec![format!("{} · Minecraft {}",e.loader,e.game)];
        if let Some(code)=e.exit_code{details.push(format!("Код завершения {code}"))}
        for f in &e.findings{
            if !f.message.is_empty(){details.push(f.message.clone())}
        }
        Some(json!({"time":iso(e.created),"category":first.id,"stage":e.stage,"title":first.title,
            "advice":first.advice,"details":details,"sources":e.sources,"exitCode":e.exit_code,
            "findings":e.findings.iter().map(summary).collect::<Vec<_>>()}))
    }).collect();
    json!({"format":"BlockHarbor.BuildErrors/1","exportedAt":iso(history::now()),
        "launcher":{"version":env!("CARGO_PKG_VERSION"),"channel":"Release","revision":env!("CARGO_PKG_VERSION")},
        "build":{"name":"Сборка","minecraft":p.version,"loader":p.loader},
        "count":errors.len(),"historyLimit":history::LIMIT,"errors":errors,
        "scan":{"active":scan.active,"disabled":scan.disabled,"checked":scan.checked,
                "findings":scan.findings.iter().map(summary).collect::<Vec<_>>()}})
}
pub(crate) fn save(
    dest: &Path,
    data: &Path,
    p: &Profile,
    scan: &Scan,
    events: &[Event],
) -> Result<()> {
    native::check_output(dest, data, "json")?;
    let mut file = tempfile::NamedTempFile::new_in(dest.parent().ok_or("Выбери папку отчёта.")?)
        .map_err(disk)?;
    serde_json::to_writer_pretty(&mut file, &report(p, scan, events))
        .map_err(|_| "Не удалось записать отчёт.")?;
    file.write_all(b"\n").map_err(disk)?;
    file.as_file().sync_all().map_err(disk)?;
    native::check_output(dest, data, "json")?;
    file.persist_noclobber(dest).map_err(|e| disk(e.error))?;
    Ok(())
}
