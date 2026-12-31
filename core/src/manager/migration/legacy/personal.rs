//! Explicit allowlist. No launch flags, executables, login state, account
//! identifiers, telemetry or sharing consent are copied to Development.
use super::*;
use bh_skin::{digest, Model};

const PREFERENCES: &str = "bh16:appearance:1";
const PLAYER: &str = "bh4:player";
pub(super) struct Texture {
    name: String,
    png: Vec<u8>,
    model: Model,
    select: bool,
}

fn color(v: &str) -> bool {
    v.len() == 7 && v.starts_with('#') && v[1..].bytes().all(|c| c.is_ascii_hexdigit())
}

fn appearance(plan: &mut Plan, old: &Connection, dev: &Connection) -> Result<()> {
    if key(dev, "uiSeason")?.is_none() {
        if let Some(season) = key(old, "uiSeason")?.filter(|s| {
            matches!(
                s.as_str(),
                "auto" | "winter" | "spring" | "summer" | "autumn"
            )
        }) {
            plan.set("uiSeason", season);
        }
    }
    if key(dev, PREFERENCES)?.is_some() {
        return Ok(());
    }
    let mut fields = HashMap::new();
    for field in [
        "language",
        "uiTheme",
        "uiAccent",
        "uiThemeColor",
        "uiSurfaceColor",
        "uiAccentColor",
        "uiTextColor",
        "uiScale",
        "uiFont",
        "reducedMotion",
    ] {
        if let Some(value) = key(old, field)? {
            fields.insert(field, value);
        }
    }
    let mut details = BTreeMap::new();
    for tone in manager::hub::TONES {
        if let Some(value) = key(old, &format!("uiDetail:{tone}"))?.filter(|s| color(s)) {
            details.insert(tone, value);
        }
    }
    if fields.is_empty() && details.is_empty() {
        return Ok(());
    }
    let field = |name: &str| fields.get(name).map_or("", String::as_str);
    let lang = match field("language") {
        "zh-CN" => "zh-Hans",
        "en" | "de" | "es" | "fr" | "pt-BR" | "pl" | "ja" | "ar" | "zh-Hans" => field("language"),
        _ => "ru",
    };
    let scale = match field("uiScale") {
        "85" => 85,
        "90" => 90,
        "110" => 110,
        "120" => 120,
        _ => 100,
    };
    let custom = |name: &str| fields.get(name).filter(|v| color(v)).map(String::as_str);
    let theme = field("uiTheme");
    let base = custom("uiThemeColor").or(match theme {
        "dark" => Some("#101516"),
        "midnight" => Some("#0e1523"),
        "violet" => Some("#191420"),
        "light" => Some("#edf1f4"),
        _ => None,
    });
    let accent = custom("uiAccentColor").or_else(|| {
        let pair = match field("uiAccent") {
            "green" => ["#c5f478", "#36703c"],
            "blue" => ["#9bcaff", "#235eae"],
            "purple" => ["#c6afff", "#7146af"],
            "orange" => ["#ffc285", "#965017"],
            "rose" => ["#ffabc5", "#a43b66"],
            _ => return None,
        };
        Some(pair[usize::from(theme == "light")])
    });
    let family = field("uiFont");
    let value = json!({
        "detailColors":details,"fontFamily":if manager::hub::valid_font(family){family}else{""},
        "themeColor":base, "surfaceColor":custom("uiSurfaceColor"), "accentColor":accent,
        "textColor":custom("uiTextColor"),"scale":scale, "reduced": field("reducedMotion")=="1",
        "language":lang,"layout":"classic","minimize":false
    });
    let options: manager::hub::Options = serde_json::from_value(value.clone()).map_err(|_| BAD)?;
    if !options.valid() {
        return Err(BAD.into());
    }
    let (base, extra) = options.records()?;
    plan.set(PREFERENCES, base);
    plan.set(manager::hub::EXTRA, extra);
    Ok(())
}

pub(super) fn inspect(
    plan: &mut Plan,
    old: &Connection,
    dev: &Connection,
    source: &Path,
    current: &Path,
) -> Result<()> {
    appearance(plan, old, dev)?;
    let default_mb = manager::preferences::recommended();
    let previous = key(dev, PLAYER)?
        .map(|s| Player::parse_preference(&s, default_mb).map_err(|_| BAD))
        .transpose()?;
    let nick = key(old, "nickname")?.unwrap_or_default();
    let nick = nick.trim();
    let memory = key(old, "memory")?.and_then(|v| match v.as_str() {
        "auto" => Some((default_mb, true)),
        _ => v
            .parse::<u32>()
            .ok()
            .filter(|n| (1024..=manager::preferences::MAX_MB).contains(n) && n % 256 == 0)
            .map(|mb| (mb, false)),
    });
    let (memory_mb, auto) = previous
        .as_ref()
        .map(|(p, auto)| (p.memory_mb, *auto))
        .or(memory)
        .unwrap_or((default_mb, true));
    let nickname = if bh_skin::valid_nick(nick) {
        nick.to_owned()
    } else {
        String::new()
    };
    if nickname.is_empty() && !nick.is_empty() {
        plan.notes
            .push("Ник 3.x не соответствует формату локального профиля. Выбери его вручную.".into())
    }
    let change = previous.as_ref().is_none_or(|(p, _)| p.nickname.is_empty())
        && !nickname.is_empty()
        || previous.is_none() && memory.is_some();
    let player = Player {
        nickname,
        memory_mb,
    };
    player.validate(false)?;
    if change {
        plan.set(PLAYER, player.preference_json(auto).map_err(|_| BAD)?);
    }
    if old
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM settings WHERE key GLOB 'launcherPlayer:*:nickname')",
            [],
            |row| row.get::<_, bool>(0),
        )
        .map_err(db)?
    {
        plan.notes.push("Из дополнительных окон переносятся игровые файлы. Ники и гардеробы других игроков останутся в 3.x.".into());
    }
    let mut candidates = Vec::new();
    if let Some(hash) = key(old, "skinDigest")?.filter(|s| !s.is_empty()) {
        let model = key(old, "model")?.unwrap_or_else(|| "classic".into());
        candidates.push(("Скин 3.x".to_owned(), hash, model, true));
    } else if ordinary(&source.join("skin.png"), false)?.is_some() {
        candidates.push((
            "Скин 3.x".to_owned(),
            String::new(),
            key(old, "model")?.unwrap_or_else(|| "classic".into()),
            true,
        ));
    }
    if table(old, "wardrobe")? {
        let sql = if table(old, "wardrobe_players")? {
            "SELECT w.name,w.digest,w.model FROM wardrobe w LEFT JOIN wardrobe_players p ON w.id=p.skin WHERE COALESCE(p.player,1)=1 ORDER BY w.created DESC LIMIT 80"
        } else {
            "SELECT name,digest,model FROM wardrobe ORDER BY created DESC LIMIT 80"
        };
        let mut stmt = old.prepare(sql).map_err(db)?;
        let mut rows = stmt.query([]).map_err(db)?;
        while let Some(row) = rows.next().map_err(db)? {
            let name = text(row, 0, 240).map_err(db)?;
            let hash = text(row, 1, 128).map_err(db)?;
            let model = text(row, 2, 20).map_err(db)?;
            if hash.is_empty() {
                continue;
            }
            if let Some(active) = candidates
                .first_mut()
                .filter(|v| v.3 && v.1 == hash && v.2 == model)
            {
                active.0 = name;
            } else {
                candidates.push((name, hash, model, false))
            }
        }
    }
    if candidates.is_empty() {
        return Ok(());
    }
    if player.nickname.is_empty() {
        plan.notes
            .push("Для переноса гардероба задай корректный ник в профиле 3.x.".into());
        return Ok(());
    }
    let wardrobe = manager::skins::local_wardrobe(current, &player)?;
    let view = wardrobe.view();
    let entries = view["items"].as_array().ok_or(BAD)?;
    let mut invalid = 0;
    for (name, hash, model, select) in candidates {
        let rel = if hash.is_empty() {
            PathBuf::from("skin.png")
        } else if hash.len() == 64
            && hash
                .bytes()
                .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
        {
            PathBuf::from("skins").join(format!("{hash}.png"))
        } else {
            invalid += 1;
            continue;
        };
        let Some(png) = plan
            .observe(source, rel)?
            .filter(|b| hash.is_empty() || digest(b) == hash)
            .and_then(|b| bh_skin::normalize(&b).ok())
        else {
            invalid += 1;
            continue;
        };
        let model = match model.as_str() {
            "classic" => Model::Classic,
            "slim" if !bh_skin::legacy(&png) => Model::Slim,
            _ => {
                invalid += 1;
                continue;
            }
        };
        let canonical = digest(&png);
        if entries
            .iter()
            .any(|e| e["hash"] == canonical && e["model"] == json!(model))
            || plan
                .textures
                .iter()
                .any(|t| t.model == model && t.png == png)
        {
            continue;
        }
        if entries.len() + plan.textures.len() >= 128 {
            invalid += 1;
            continue;
        }
        let clean=name.chars().filter(|c|!c.is_control()&&!matches!(c,'/'|'\\'|'\u{061c}'|'\u{200b}'..='\u{200f}'|'\u{2028}'..='\u{202e}'|'\u{2060}'..='\u{206f}'|'\u{feff}')).take(48).collect::<String>();
        let name = if clean.trim().is_empty() {
            "Скин 3.x".into()
        } else {
            clean.trim().to_owned()
        };
        plan.textures.push(Texture {
            name,
            png,
            model,
            select: select && entries.is_empty(),
        });
    }
    if invalid > 0 {
        plan.notes.push(format!(
            "Пропущены недоступные, повреждённые или не поместившиеся скины — {invalid}."
        ))
    }
    if !plan.textures.is_empty() {
        if previous
            .as_ref()
            .is_some_and(|(p, _)| !p.nickname.is_empty() && p.nickname != player.nickname)
        {
            plan.notes.push("Текущий ник сохранится. Для доступа к перенесённому гардеробу выбери локальный ник из 3.x.".into());
        }
        plan.player = Some(player);
    }
    Ok(())
}

pub(super) fn apply(plan: &Plan, staging: &Path) -> Result<()> {
    let Some(player) = &plan.player else {
        return Ok(());
    };
    let mut wardrobe = manager::skins::local_wardrobe(staging, player)?;
    for item in plan.textures.iter().rev() {
        wardrobe.add(&item.name, &item.png, item.model)?;
        if item.select {
            let value = wardrobe.view();
            let id = value["items"][0]["id"].as_str().ok_or(WRITE)?;
            wardrobe.select(Some(id.to_owned()))?;
        }
    }
    Ok(())
}
