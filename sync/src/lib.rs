//! Version-one BlockHarbor manifests and pure client-side reconciliation.
//! The planner returns indices, never executable paths or URLs from the manifest.
use serde::{Deserialize, Serialize};

mod plan;
mod validation;
pub use plan::{compatible, diff};
pub use validation::{parse, valid_path, validate, validate_path, validate_source};

pub const MAX_BYTES: usize = 4 * 1024 * 1024;
pub const MAX_FILES: usize = 2000;
pub const FORMAT: &str = "blockharbor.sync";

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Manifest {
    pub format: String,
    pub format_version: u32,
    pub game: Game,
    #[serde(default)]
    pub policy: Policy,
    pub files: Vec<ModFile>,
    #[serde(default)]
    pub forbidden: Vec<Forbidden>,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Game {
    pub minecraft: String,
    pub loader: String,
    #[serde(default)]
    pub loader_version: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Policy {
    #[serde(default = "warn")]
    pub extra_mods: String,
    #[serde(default)]
    pub allowed_client_mods: Vec<String>,
}

fn warn() -> String {
    "warn-unless-client-only".into()
}
impl Default for Policy {
    fn default() -> Self {
        Self {
            extra_mods: warn(),
            allowed_client_mods: Vec::new(),
        }
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Forbidden {
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub mod_id: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub sha512: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct ModFile {
    pub path: String,
    pub mod_id: String,
    pub version: String,
    #[serde(default)]
    pub side: Side,
    #[serde(default)]
    pub role: Role,
    pub size: u64,
    pub hashes: Hashes,
    #[serde(default)]
    pub sources: Vec<Source>,
}

#[derive(Clone, Copy, Default, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Side {
    Both,
    Client,
    Server,
    #[default]
    Unknown,
}

#[derive(Clone, Copy, Default, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    #[default]
    Required,
    Optional,
    Forbidden,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Hashes {
    pub sha512: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub sha1: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Source {
    #[serde(rename = "type")]
    pub kind: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub version_id: String,
    pub url: String,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Local {
    pub path: String,
    /// Primary IDs advertised by this one archive, in descriptor order.
    pub ids: Vec<String>,
    /// Bundled IDs and aliases are checked against bans, but not duplicate rules.
    pub embedded: Vec<String>,
    pub version: String,
    pub side: Side,
    pub size: u64,
    pub sha512: String,
    pub state: State,
}

#[derive(Clone, Copy, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum State {
    Active,
    Disabled,
    Trash,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Plan {
    pub items: Vec<Item>,
    pub download_bytes: u64,
    pub allowed: bool,
    pub can_fix: bool,
}

#[derive(Clone, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Item {
    pub status: String,
    pub local: Option<usize>,
    pub target: Option<usize>,
    pub action: String,
}
