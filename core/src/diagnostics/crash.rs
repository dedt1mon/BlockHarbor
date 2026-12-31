//! Classify evidence from one game process. Only embedded text and identifiers
//! supplied by the local mod inventory may leave this module.
#[cfg(test)]
mod tests;

use super::{Evidence, Finding, Severity, Source};
use aho_corasick::AhoCorasick;
use serde::Deserialize;
use std::collections::{BTreeMap, HashSet};
use std::sync::OnceLock;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rule {
    id: String,
    title: String,
    message: String,
    advice: String,
    confidence: String,
    actions: Vec<String>,
    any: Vec<String>,
    #[serde(default)]
    all: Vec<Vec<String>>,
    #[serde(default)]
    except: Vec<String>,
    #[serde(default)]
    codes: Vec<String>,
}

impl Rule {
    fn matches(&self, seen: &HashSet<&str>) -> bool {
        let has = |s: &String| seen.contains(s.as_str());
        !self.except.iter().any(has)
            && (self.any.iter().any(has) || self.all.iter().any(|group| group.iter().all(has)))
    }
}

struct Book {
    rules: Vec<Rule>,
    keys: Vec<String>,
    matcher: AhoCorasick,
}

fn book() -> &'static Book {
    static BOOK: OnceLock<Book> = OnceLock::new();
    BOOK.get_or_init(|| {
        let rules: Vec<Rule> =
            serde_json::from_str(include_str!("crash/rules.json")).expect("embedded crash rules");
        let mut keys: Vec<_> = rules
            .iter()
            .flat_map(|rule| {
                rule.any
                    .iter()
                    .chain(rule.all.iter().flatten())
                    .chain(&rule.except)
            })
            .cloned()
            .collect();
        keys.sort_unstable();
        keys.dedup();
        let matcher = AhoCorasick::new(&keys).expect("embedded crash patterns");
        Book {
            rules,
            keys,
            matcher,
        }
    })
}

fn source_name(source: Source) -> &'static str {
    match source {
        Source::Launcher => "launcher",
        Source::Latest => "latest.log",
        Source::Report => "crash-reports",
        Source::Jvm => "hs_err_pid",
    }
}

fn label(f: &mut Finding, source: Source, confidence: &str) {
    f.params.insert("source".into(), source_name(source).into());
    f.params.insert("confidence".into(), confidence.into());
}

fn fatal(line: &str) -> bool {
    [
        "#@!@# game crashed!",
        "minecraft has crashed!",
        "crash report saved to",
        "---- minecraft crash report ----",
        "a fatal error has been detected by the java runtime environment",
        "there is insufficient memory for the java runtime environment",
        "exception in thread \"main\"",
        "exception in thread \"render thread\"",
        "could not create the java virtual machine",
        "a fatal exception has occurred. program will exit",
        "unreported exception thrown!",
    ]
    .iter()
    .any(|s| line.contains(s))
}

fn noisy(line: &str) -> bool {
    line.contains("[chat]")
        || line.contains("realms notification availability")
        || [
            "/warn]", "[warn]", "/debug]", "[debug]", "/trace]", "[trace]", "/warn/", "/debug/",
            "/trace/",
        ]
        .iter()
        .any(|m| line.contains(m))
}

fn ignored(line: &str) -> bool {
    line.starts_with("at ")
        || line.starts_with("command line:")
        || line.starts_with("jvm flags:")
        || line.starts_with("game arguments:")
        || line.contains("--accesstoken")
        || ((line.contains("/info]") || line.contains("[info]"))
            && !line.contains("[stderr")
            && !line.contains("#@!@# game crashed!"))
}

// A single explicit reference is a hint, never a proof of fault. Return a
// reference to an inventory entry, not a string extracted from the journal.
fn mentioned<'a>(line: &str, known: &HashSet<&'a str>) -> Option<&'a str> {
    for marker in [
        "from mod ",
        "provided by ",
        "requested by:",
        "failure message: mod ",
        "mod id:",
        "modid:",
    ] {
        let Some((_, tail)) = line.split_once(marker) else {
            continue;
        };
        let raw = tail.trim_start().trim_start_matches(['\'', '"']);
        let id = raw.split([' ', '\t', '\'', '"', ':', ',']).next()?;
        if let Some(id) = known.get(id) {
            return Some(*id);
        }
    }
    None
}

#[derive(Clone, Copy)]
struct Hit<'a> {
    source: Source,
    caused: bool,
    mod_id: Option<&'a str>,
}

impl Hit<'_> {
    fn priority(&self) -> (Source, bool, bool) {
        (self.source, self.caused, self.mod_id.is_some())
    }
}

fn render(rule: &Rule, hit: Hit<'_>, code_only: bool) -> Finding {
    let confidence = if code_only {
        "medium"
    } else {
        &rule.confidence
    };
    let severity = if confidence == "low" {
        Severity::Warning
    } else {
        Severity::Error
    };
    let mut f = Finding::new(&rule.id, severity, &rule.title, &rule.message, &rule.advice);
    label(&mut f, hit.source, confidence);
    f.actions.clone_from(&rule.actions);
    if let Some(id) = hit.mod_id {
        f.params.insert("modId".into(), id.into());
        f.message
            .push_str(&format!(" В журнале упомянут мод «{id}»."));
    }
    f
}

// A legacy client can stop before creating crash-reports. Keep the exception
// kind from its terminal trace, never the dynamic message or class names.
fn exception_kind(line: &str, source: Source) -> Option<&'static str> {
    let detail = if let Some(rest) = line.strip_prefix("caused by: ") {
        rest
    } else if let Some(rest) = line.strip_prefix("exception in thread \"") {
        rest.split_once("\" ")?.1
    } else if source == Source::Report {
        line
    } else {
        return None;
    };
    match detail.split(':').next()? {
        "java.lang.illegalargumentexception" => Some("IllegalArgumentException"),
        "java.lang.illegalstateexception" => Some("IllegalStateException"),
        "java.lang.numberformatexception" => Some("NumberFormatException"),
        "java.lang.nullpointerexception" => Some("NullPointerException"),
        "java.lang.exceptionininitializererror" => Some("ExceptionInInitializerError"),
        "java.lang.indexoutofboundsexception" => Some("IndexOutOfBoundsException"),
        "java.lang.arrayindexoutofboundsexception" => Some("ArrayIndexOutOfBoundsException"),
        "java.lang.classcastexception" => Some("ClassCastException"),
        "java.io.filenotfoundexception" => Some("FileNotFoundException"),
        "java.io.ioexception" => Some("IOException"),
        "com.google.gson.jsonsyntaxexception" => Some("JsonSyntaxException"),
        "org.lwjgl.lwjglexception" => Some("LWJGLException"),
        "java.lang.runtimeexception" => Some("RuntimeException"),
        _ => None,
    }
}

// Some old clients only log an INFO milestone before exiting with code 1.
// Report that as context, never as the cause of the failure.
fn milestone(line: &str) -> Option<&'static str> {
    let (_, message) = line.split_once("/info]: ")?;
    [
        ("setting user:", "загрузка профиля"),
        ("lwjgl version:", "подготовка графики"),
        ("backend library:", "подготовка графики"),
        ("reloading resourcemanager:", "загрузка ресурсов"),
        ("created:", "подготовка текстур"),
        (
            "starting integrated minecraft server version",
            "запуск локального мира",
        ),
        ("connecting to ", "подключение к серверу"),
        ("stopping!", "завершение игры"),
    ]
    .into_iter()
    .find_map(|(prefix, step)| {
        (message.starts_with(prefix) && (prefix != "created:" || message.contains("atlas")))
            .then_some(step)
    })
}

fn unknown(source: Source, exception: Option<(Source, &'static str)>) -> Finding {
    let mut f = Finding::new(
        "process-exit", Severity::Unknown, "Причина завершения Minecraft не установлена",
        "Игра завершилась с ошибкой. В доступных данных нет однозначного указания на причину.",
        "Проверь файлы сборки. Открой папку журналов и сравни последние ошибки с недавними изменениями.",
    );
    if let Some((origin, class)) = exception {
        f.message =
            format!("В журнале обнаружено исключение Java {class}. Точная причина не установлена.");
        label(&mut f, origin, "unknown");
    } else {
        label(&mut f, source, "unknown");
    }
    f.actions = vec!["logs".into(), "verify".into()];
    f
}

pub(crate) fn analyze(logs: &[Evidence], exit: Option<i32>, known_ids: &[String]) -> Vec<Finding> {
    let book = book();
    let known: HashSet<_> = known_ids
        .iter()
        .map(String::as_str)
        .filter(|id| {
            (2..=64).contains(&id.len())
                && id.as_bytes()[0].is_ascii_lowercase()
                && id.bytes().all(|b| {
                    b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'-' | b'_')
                })
        })
        .collect();
    let mut hits = BTreeMap::<usize, Hit>::new();
    let mut seen = HashSet::new();
    let source = logs
        .iter()
        .map(|log| log.source)
        .max()
        .unwrap_or(Source::Launcher);
    let mut crashed = source >= Source::Report || exit.is_some_and(|code| code != 0);
    let mut inferred = false;
    let mut stopped = false;
    let mut exception = None;
    let mut last_step = None;

    for log in logs {
        // The JVM report header contains the error. The rest can include a
        // history of unrelated exceptions and a full list of mapped libraries.
        let limit = if log.source == Source::Jvm {
            32
        } else {
            usize::MAX
        };
        let mut in_warning = false;
        for raw in log.text.lines().take(limit) {
            let line = raw.trim().to_lowercase();
            if log.source == Source::Report && line.starts_with("-- system details --") {
                break;
            }
            if noisy(&line) {
                in_warning = true;
                continue;
            }
            // A logged WARN can have an unprefixed Java trace attached.
            if in_warning {
                if line.starts_with('[') || fatal(&line) {
                    in_warning = false;
                } else {
                    continue;
                }
            }
            stopped |= line.ends_with("stopping!")
                || line.ends_with("java has been asked to exit (code 0)");
            if matches!(log.source, Source::Launcher | Source::Latest) {
                if let Some(step) = milestone(&line) {
                    last_step = Some(step);
                }
            }
            if line.is_empty() || ignored(&line) {
                continue;
            }
            crashed |= fatal(&line);
            if let Some(kind) = exception_kind(&line, log.source) {
                if exception.is_none_or(|(previous, _)| previous <= log.source) {
                    exception = Some((log.source, kind));
                }
            }
            seen.clear();
            for m in book.matcher.find_overlapping_iter(&line) {
                seen.insert(book.keys[m.pattern().as_usize()].as_str());
            }
            if seen.is_empty() {
                continue;
            }
            for (index, rule) in book.rules.iter().enumerate() {
                if !rule.matches(&seen) {
                    continue;
                }
                let mod_id = if matches!(
                    rule.id.as_str(),
                    "mixin"
                        | "dependencies"
                        | "incompatible"
                        | "duplicate"
                        | "classpath"
                        | "mod-init"
                ) {
                    mentioned(&line, &known)
                } else {
                    None
                };
                let hit = Hit {
                    source: log.source,
                    caused: line.contains("caused by:"),
                    mod_id,
                };
                if hits
                    .get(&index)
                    .is_none_or(|old| old.priority() < hit.priority())
                {
                    hits.insert(index, hit);
                }
                crashed |= rule.confidence != "low"
                    && (line.contains("/fatal]") || line.contains("[fatal]"));
                // Manual history scans can lack the real exit code. Only
                // infer a failure for specific symptoms or a loader abort.
                inferred |= rule.confidence == "high"
                    || matches!(
                        rule.id.as_str(),
                        "mixin" | "mod-init" | "dependencies" | "incompatible"
                    );
            }
        }
    }
    if crashed || (exit.is_none() && inferred && !stopped) {
        let mut result = summarize(&hits, source, exit, exception);
        if let (Some(finding), Some(step)) = (result.first_mut(), last_step) {
            if finding.id == "process-exit" {
                finding
                    .message
                    .push_str(&format!(" Последний этап в журнале — {step}."));
            }
        }
        result
    } else {
        Vec::new()
    }
}

fn summarize(
    hits: &BTreeMap<usize, Hit<'_>>,
    source: Source,
    exit: Option<i32>,
    exception: Option<(Source, &'static str)>,
) -> Vec<Finding> {
    let book = book();
    // Only specific OS codes carry diagnostic context. A generic exit 1 or -1
    // provides no evidence for a particular failure.
    let code = exit.map(|c| format!("{:08x}", c as u32));
    let code_rule = code.and_then(|c| book.rules.iter().find(|r| r.codes.contains(&c)));
    let has = |id: &str| hits.keys().any(|&i| book.rules[i].id == id);
    let specific_mod_error =
        has("dependencies") || has("duplicate") || has("mixin") || has("java") || has("mod-init");
    let strong = hits.keys().any(|&i| book.rules[i].confidence != "low");
    let mut ranked: Vec<_> = hits
        .iter()
        .filter_map(|(&i, &hit)| {
            let rule = &book.rules[i];
            match rule.id.as_str() {
                "incompatible" if specific_mod_error => None,
                "network" if has("network-reset") => None,
                // A failed native allocation often appears as OutOfMemoryError
                // in a second log. Avoid advising both more and less heap.
                "memory" if has("native-memory") => None,
                "jvm-fatal" if has("native-memory") || has("stack") => None,
                _ if rule.confidence == "low"
                    && (strong
                        || code_rule.is_some()
                        || hit.source < source && source >= Source::Report) =>
                {
                    None
                }
                _ => Some((rule, hit)),
            }
        })
        .collect();
    ranked.sort_by_key(|(_, hit)| std::cmp::Reverse(hit.priority()));
    if !ranked.is_empty() {
        return ranked
            .into_iter()
            .take(3)
            .map(|(r, h)| render(r, h, false))
            .collect();
    }
    if let Some(rule) = code_rule {
        return vec![render(
            rule,
            Hit {
                source: Source::Launcher,
                caused: false,
                mod_id: None,
            },
            true,
        )];
    }
    vec![unknown(source, exception)]
}
