//! Compact weekly additions to the embedded picker. No installer URLs, pins,
//! profile state or running game are changed by an availability request.
use super::{auth, bundled, due, now, previews, valid_versions, versions, Manager, Preview};
use crate::{atomic_write, ensure_real, Ctx, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashSet;
use std::sync::{atomic::AtomicBool, Arc};

const SNAPSHOT: u64 = 1_797_638_400; // 2026-12-19, oldest of four indexes.
const BAD: &str = "Нет свежего каталога загрузчика.";

#[derive(Deserialize, Serialize)]
struct Delta {
    checked: u64,
    covered: Vec<String>,
    additions: Vec<Preview>,
}

fn valid(delta: &Delta) -> bool {
    !due(delta.checked, now())
        && delta.covered.len() <= 4096
        && delta
            .additions
            .iter()
            .all(|group| valid_versions(&group.choices))
}

fn refresh(ctx: &Ctx, engine: &str, games: &HashSet<&str>) -> Result<Vec<Preview>> {
    if matches!(engine, "forge" | "neoforge") {
        return Ok(crate::forge::catalog::picker(ctx, engine)?
            .into_iter()
            .filter(|(game, _)| games.contains(game.as_str()) && bundled(game, engine).is_none())
            .map(|(game, choices)| Preview {
                games: vec![game],
                choices,
            })
            .collect());
    }
    let url = match engine {
        "fabric" => "https://meta.fabricmc.net/v2/versions/game",
        _ => return Err(BAD.into()),
    };
    let entries = ctx.json(url)?;
    let rows = entries.as_array().ok_or(BAD)?;
    if rows.len() < 100 || !rows.iter().any(|g| g["version"] == "1.20.1") {
        return Err(BAD.into());
    }
    let ids = rows
        .iter()
        .filter_map(|row| row["version"].as_str())
        .filter(|id| {
            games.contains(id) && crate::fabric::token(id) && bundled(id, engine).is_none()
        })
        .map(str::to_owned)
        .collect();
    let common = previews().get(engine).and_then(|v| v.first()).ok_or(BAD)?;
    Ok(vec![Preview {
        games: ids,
        choices: common.choices.clone(),
    }])
}

impl Manager {
    pub fn loader_additions(&self, engine: &str) -> Result<Value> {
        if !matches!(engine, "forge" | "neoforge" | "fabric") {
            return Err(BAD.into());
        }
        let games = self.game_versions(false)?;
        let extra = games.len() - versions()?.len();
        if extra == 0 && !due(SNAPSHOT, now()) {
            return Ok(Value::Null);
        }
        let root = self.data.join("game");
        let file = root
            .join("loader-lists")
            .join(format!("updates-{engine}-v1.json"));
        ensure_real(&file)?;
        if file
            .metadata()
            .is_ok_and(|m| m.is_file() && m.len() <= 1024 * 1024)
        {
            if let Some(delta) = std::fs::read(&file)
                .ok()
                .and_then(|b| serde_json::from_slice::<Delta>(&b).ok())
                .filter(valid)
            {
                return Ok(serde_json::json!(delta));
            }
        }
        let ctx = Ctx::with_network(
            root,
            Arc::new(AtomicBool::new(false)),
            auth::network(&self.data)?,
            |_, _, _| {},
        )?;
        let ids = games.iter().map(|g| g.id.as_str()).collect();
        let delta = Delta {
            checked: now(),
            covered: games[..extra].iter().map(|g| g.id.clone()).collect(),
            additions: refresh(&ctx, engine, &ids)?,
        };
        if !valid(&delta) {
            return Err(BAD.into());
        }
        if let Ok(bytes) = serde_json::to_vec(&delta) {
            let _ = atomic_write(&file, &bytes);
        }
        Ok(serde_json::json!(delta))
    }
}
