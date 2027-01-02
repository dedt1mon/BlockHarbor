//! Public catalog summaries only. IPC can redeem a short-lived cache entry;
//! it can never submit free-form text, user paths, credentials or endpoints.
use super::{http, NetworkMode};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::{HashMap, VecDeque};
use std::sync::{LazyLock, Mutex};
use std::time::{Duration, Instant};

#[derive(Default)]
struct Captions {
    entries: HashMap<String, String>,
    order: VecDeque<String>,
}
static CAPTIONS: LazyLock<Mutex<Captions>> = LazyLock::new(Default::default);

pub(crate) fn register(rows: &mut [Value], field: &str) {
    let Ok(mut registry) = CAPTIONS.lock() else { return };
    for row in rows.iter_mut().take(64) {
        let Some(raw) = row[field].as_str() else { continue };
        let text = raw.trim();
        if text.is_empty() || text.len() > 500 || text.chars().any(char::is_control)
            || text.contains("://") || text.contains('@') {
            continue;
        }
        let token = hex::encode(&Sha256::digest(text)[..16]);
        if !registry.entries.contains_key(&token) {
            if registry.order.len() >= 4096 {
                if let Some(old) = registry.order.pop_front() {
                    registry.entries.remove(&old);
                }
            }
            registry.entries.insert(token.clone(), text.to_owned());
            registry.order.push_back(token.clone());
        }
        row["translationToken"] = Value::String(token);
    }
}

#[derive(Default)]
struct Budget {
    used: VecDeque<(Instant, usize)>,
    busy: usize,
    pause: Option<Instant>,
    failures: u8,
}
static BUDGET: LazyLock<Mutex<Budget>> = LazyLock::new(Default::default);
const DAY: Duration = Duration::from_secs(86_400);
impl Budget {
    fn finish(&mut self, reply: Result<Value,Duration>, text:&str) -> Option<String> {
        self.busy -= 1;
        let delay = match reply {
            Ok(reply) if reply["quotaFinished"] == true || reply["responseStatus"] == 429 => DAY,
            Ok(reply) => {
                self.failures = 0;
                return parse(&reply, text);
            }
            Err(backoff) if backoff >= DAY => backoff,
            Err(backoff) => {
                // A slow caption must not silence *all* catalogues. Only a
                // run of transport failures indicates a broken connection.
                self.failures = self.failures.saturating_add(1);
                if self.failures < 3 { return None; }
                backoff.min(Duration::from_secs(3 << (self.failures - 3).min(5)))
            }
        };
        let now=Instant::now();
        self.pause=Some(self.pause.unwrap_or(now).max(now+delay));
        None
    }

    fn reserve(&mut self, chars: usize) -> bool {
        let now = Instant::now();
        self.used.retain(|(at, _)| now.duration_since(*at) < DAY);
        if self.busy >= 2 || self.pause.is_some_and(|end| end > now)
            || self.used.iter().map(|(_, n)| *n).sum::<usize>() + chars > 5000 {
            return false;
        }
        self.used.push_back((now, chars));
        self.busy += 1;
        true
    }
}

fn parse(reply: &Value, source: &str) -> Option<String> {
    if reply["responseStatus"] != 200 || reply["quotaFinished"] == true {
        return None;
    }
    let data = &reply["responseData"];
    // A fuzzy translation-memory suggestion can refer to another project.
    let text = data["translatedText"].as_str()?.trim();
    let score = data["match"].as_f64().or_else(|| data["match"].as_str()?.parse().ok());
    let exact = reply["matches"].as_array().is_some_and(|candidates| {
        candidates.iter().any(|entry| {
            entry["segment"].as_str().is_some_and(|segment| segment.trim() == source)
                && entry["translation"].as_str().is_some_and(|value| value.trim() == text)
        })
    });
    if score != Some(1.0) && !exact {
        return None;
    }
    if text.is_empty() || text.len() > 2000 || text.chars().any(char::is_control)
        || text.contains("://") || text.contains(['<','>'])
        || text.to_ascii_uppercase().starts_with("MYMEMORY WARNING") {
        return None;
    }
    Some(text.to_owned())
}

pub(crate) fn translate(mode: NetworkMode, token: &str, from: &str, to: &str) -> Option<String> {
    const LANGS: &[&str] = &["ru","en","de","es","fr","pt-BR","pl","zh-CN","ja","ar"];
    if token.len() != 32 || from == to || !LANGS.contains(&to)
        || !(LANGS.contains(&from) || ["ko","tr","it","nl","uk","id","vi"].contains(&from)) {
        return None;
    }
    let text = CAPTIONS.lock().ok()?.entries.get(token)?.clone();
    if !BUDGET.lock().ok()?.reserve(text.chars().count()) {
        return None;
    }
    let result = http::public_translation(mode, &text, &format!("{from}|{to}"));
    BUDGET.lock().ok()?.finish(result,&text)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn only_registered_public_captions_can_cross_the_fixed_endpoint() {
        let mut rows = [json!({"description":"Public text","title":"Do not translate"}),
            json!({"description":"x".repeat(501)}), json!({"description":"https://example.net"})];
        register(&mut rows, "description");
        let token = rows[0]["translationToken"].as_str().unwrap();
        assert_eq!(CAPTIONS.lock().unwrap().entries[token],"Public text");
        assert!(rows[1]["translationToken"].is_null() && rows[2]["translationToken"].is_null());
        assert_eq!(translate(NetworkMode::Auto, token, "en", "xx"), None);
        assert_eq!(translate(NetworkMode::Auto, token, "en&data=1", "ru"), None);
        assert_eq!(translate(NetworkMode::Auto, &"X".repeat(32), "en", "ru"), None);
        assert!(serde_json::from_value::<crate::packs::Op>(json!({"action":"translate",
            "token":token,"source":"en","target":"ru","text":"private"})).is_err());
    }

    #[test]
    fn one_timeout_does_not_disable_other_captions_and_quota_stays_global() {
        let mut rate=Budget::default();
        for n in 1..=3 {
            assert!(rate.reserve(20));
            assert_eq!(rate.finish(Err(Duration::from_secs(60)),"Test"), None);
            assert_eq!(rate.busy,0);
            assert_eq!(rate.pause.is_some(),n==3);
        }
        assert!(!rate.reserve(20));
        rate.pause=None;
        assert!(rate.reserve(20));
        assert_eq!(rate.finish(Ok(json!({"responseStatus":200,"responseData":{"match":1,"translatedText":"Проба"}})), "Test").as_deref(),Some("Проба"));
        assert_eq!(rate.failures,0);
        assert!(rate.reserve(20));
        assert!(rate.reserve(20));
        rate.finish(Err(DAY),"Test");
        rate.finish(Ok(json!({"responseStatus":200})), "Test");
        assert!(!rate.reserve(20));
    }

    #[test]
    fn quotas_fuzzy_suggestions_and_markup_fall_back() {
        let mut rate = Budget::default();
        assert!(rate.reserve(500));
        assert!(rate.reserve(400));
        assert!(!rate.reserve(100));
        rate.busy = 0;
        assert!(!rate.reserve(4101));
        let mut reply = json!({"responseStatus":200,"responseData":{"match":1.0,"translatedText":"Горы"}});
        assert_eq!(parse(&reply, "Mountains").as_deref(), Some("Горы"));
        reply["responseData"]["match"] = json!(0.82);
        assert!(parse(&reply, "Mountains").is_none());
        reply["matches"] = json!([{"segment":"Mountains", "translation":"Горы"}]);
        assert_eq!(parse(&reply, "Mountains").as_deref(), Some("Горы"));
        assert!(parse(&reply, "Mountain").is_none());
        reply["responseData"]["translatedText"] = json!("Неизвестный перевод");
        assert!(parse(&reply, "Mountains").is_none());
        reply["responseData"]["match"] = json!(1);
        reply["quotaFinished"] = json!(true);
        assert!(parse(&reply, "Mountains").is_none());
        reply["quotaFinished"] = json!(false);
        reply["responseData"]["translatedText"] = json!("<script>");
        assert!(parse(&reply, "Mountains").is_none());
    }
}
