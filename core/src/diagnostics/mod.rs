//! Local, profile-scoped diagnostics. Findings are data, never commands.
//! Raw game text has no serializer and never crosses the WebView boundary.
pub(crate) mod crash;
pub(crate) mod export;
pub(crate) mod history;
pub(crate) mod known;
pub(crate) mod logs;

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Default, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Severity {
    Error,
    Warning,
    Unknown,
    #[default]
    Info,
}

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd, Default, Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub(crate) struct Finding {
    pub id: String,
    pub severity: Severity,
    pub title: String,
    pub message: String,
    pub advice: String,
    pub files: Vec<String>,
    pub params: BTreeMap<String, String>,
    pub actions: Vec<String>,
}
impl Finding {
    pub(crate) fn new(
        id: impl Into<String>,
        severity: Severity,
        title: impl Into<String>,
        message: impl Into<String>,
        advice: impl Into<String>,
    ) -> Self {
        Self {
            id: id.into(),
            severity,
            title: title.into(),
            message: message.into(),
            advice: advice.into(),
            ..Default::default()
        }
    }
}
#[derive(Clone, Copy, Debug, Eq, PartialEq, Ord, PartialOrd, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Source {
    Launcher,
    Latest,
    Report,
    Jvm,
}

pub(crate) struct Evidence {
    pub source: Source,
    pub text: String,
}
pub(crate) struct Run {
    pub key: String,
    pub created: u64,
    pub logs: Vec<Evidence>,
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "camelCase", deny_unknown_fields)]
pub enum Op {
    Scan {},
    Preflight {},
    History {},
    Clear { keys: Vec<String> },
    Download {},
    Analyze {},
    Export {},
}

#[derive(Serialize)]
pub(crate) struct Scan {
    pub findings: Vec<Finding>,
    pub active: usize,
    pub disabled: usize,
    pub checked: usize,
}

#[cfg(test)]
mod tests;
