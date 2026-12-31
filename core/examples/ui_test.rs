//! Test-only newline JSON adapter for a native Linux/Windows integration test.
//! Uses a temporary Development directory. The Steam observer round-trip uses a local test helper only.
use bh_core::{
    manager::{versions, Manager},
    Result,
};
use serde_json::{json, Value};
use std::io::{BufRead, Write};
use std::sync::Arc;

fn invoke(m: &Arc<Manager>, request: Value) -> Result<Value> {
    let a = &request["args"];
    let command = request["command"].as_str();
    if command == Some("storage") {
        let op = serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?;
        return Ok(json!(m.storage(op)?));
    }
    if command == Some("migration") {
        let op = serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?;
        return Ok(json!(m.migration(op, || Ok(std::env::var_os(
            "BH_TEST_MIGRATION_PATH"
        )
        .map(Into::into)))?));
    }
    let _read = if matches!(command, Some("progress" | "cancel")) {
        None
    } else {
        Some(m.user_access()?)
    };
    let arg = |k: &str| a[k].as_str().ok_or("missing argument");
    Ok(match request["command"].as_str() {
        Some("network") => {
            json!(m.network(serde_json::from_value(a["mode"].clone()).map_err(|_| "network mode")?)?)
        }
        Some("preferences") => json!(m.preferences(
            arg("nickname")?.into(),
            a["memoryMb"]
                .as_u64()
                .and_then(|v| u32::try_from(v).ok())
                .ok_or("memoryMb")?
        )?),
        Some("close_game") => {
            m.close_game(arg("id")?)?;
            Value::Null
        }
        Some("open_logs") => {
            m.logs(arg("id")?)?;
            Value::Null
        }
        Some("sessions") => m.sessions(
            arg("id")?,
            serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?,
        )?,
        Some("media") => {
            m.media(serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?)?
        }
        // Exercise the production theme codec without a native Windows dialog.
        // No test path or file command is exposed by the application.
        Some("testEncodeTheme") => {
            let theme: bh_core::manager::hub::Theme =
                serde_json::from_value(a["theme"].clone()).map_err(|_| "themeStructure")?;
            json!(String::from_utf8(theme.encode()?).map_err(|_| "themeJson")?)
        }
        Some("testDecodeTheme") => {
            json!(bh_core::manager::hub::Theme::decode(arg("body")?.as_bytes())?)
        }
        Some("hub") => {
            m.hub(serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?)?
        }
        Some("diagnostics") => m.diagnostics(
            arg("id")?,
            serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?,
        )?,
        Some("visual") => m.visual(
            arg("id")?,
            serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?,
        )?,
        Some("worlds") => m.worlds(
            arg("id")?,
            serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?,
        )?,
        Some("file_drop") => {
            m.file_drop(serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?)?
        }
        Some("packs") => {
            m.packs(serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?)?
        }
        Some("mods") => m.mods(
            arg("id")?,
            serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?,
        )?,
        Some("compatibility") => {
            m.compatibility(serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?)?
        }
        Some("maintenance") => {
            m.maintenance(serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?)?
        }
        Some("skins") => {
            m.skins(serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?)?
        }
        Some("coop") => m.coop(
            arg("id")?,
            serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?,
        )?,
        Some("state") => json!(m.library(None)?),
        Some("versions") if a["engine"].is_string() => m.loader_additions(arg("engine")?)?,
        Some("versions") if a["editor"] == true => m.editor_catalog()?,
        Some("versions") => json!(versions()?),
        Some("apply") => json!(m.library(Some(
            serde_json::from_value(a["op"].clone()).map_err(|e| e.to_string())?
        ))?),
        Some("loaders") if a["preview"] == true => {
            json!(m.loader_preview(arg("game")?, arg("loader")?)?)
        }
        Some("loaders") => json!(m.loaders(arg("game")?, arg("loader")?)?),
        Some("progress") => json!(m.progress()),
        Some("launch") => {
            m.launch_request(
                arg("id")?,
                a["approval"].as_str().map(String::from),
                serde_json::from_value(a["join"].clone()).map_err(|e| e.to_string())?,
            )?;
            Value::Null
        }
        Some("install") => {
            if a["beside"] == true {
                m.install_beside_game(arg("id")?)?;
            } else {
                m.start(arg("id")?)?;
            }
            Value::Null
        }
        Some("cancel") => {
            m.cancel();
            Value::Null
        }
        _ => return Err("unknown command".into()),
    })
}

fn main() {
    bh_core::catalog_data::EMBEDDED.install();
    let dir = tempfile::tempdir().unwrap();
    let data = dir.path().join("Новая сборка").join("BlockHarbor-4");
    let mut m = Manager::open(data.clone()).unwrap();
    if std::env::var("BH_TEST_OBSERVE_STEAM").as_deref() == Ok("1") {
        m.observe_steam(
            |lobby| eprintln!("Observed host picker {lobby}"),
            |id| eprintln!("Observed guest launch {id}"),
        );
    }
    let mut output = std::io::stdout().lock();
    writeln!(output, "{}", json!(data)).unwrap();
    output.flush().unwrap();
    for line in std::io::stdin()
        .lock()
        .lines()
        .map_while(std::result::Result::ok)
    {
        let request: Value = serde_json::from_str(&line).unwrap();
        let reply =
            if request["command"] == "restart" && !m.progress().running && !m.progress().playing {
                drop(m);
                m = Manager::open(data.clone()).unwrap();
                Ok(Value::Null)
            } else {
                invoke(&m, request)
            };
        writeln!(output, "{}", json!(reply)).unwrap();
        output.flush().unwrap();
    }
    m.cancel();
    while m.progress().running {
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
}
