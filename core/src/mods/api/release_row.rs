//! Display-only records. The offline compiler and online catalog must
//! agree on schema, release channel priority, date order and bounds.
use serde::{Deserialize, Serialize};
use std::cmp::Reverse;
use time::OffsetDateTime;

#[derive(Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Release {
    pub id: String,
    pub name: String,
    pub number: String,
    pub kind: String,
    pub date: String,
    pub games: Vec<String>,
    pub loaders: Vec<String>,
    #[serde(default)]
    pub size: u64,
}

impl Release {
    pub fn eligible(&self, is_mod: bool) -> bool {
        !self.id.starts_with("BHghV")
            && self.name.len() <= 4096
            && self.number.len() <= 1024
            && self.loaders.len() <= 128
            && self.games.len() <= 4096
            && matches!(self.kind.as_str(), "release" | "beta" | "alpha")
            && (is_mod || (1..=512 * 1024 * 1024).contains(&self.size))
    }

    // Keep the installed resolver's channel order for mods. Pack cards
    // sort by date across all channels, including release candidates.
    pub fn order(&self, is_mod: bool) -> (u8, Reverse<Option<OffsetDateTime>>) {
        let priority = match (is_mod, self.kind.as_str()) {
            (false, _) | (true, "release") => 0,
            (true, "beta") => 1,
            _ => 2,
        };
        let date =
            time::OffsetDateTime::parse(&self.date, &time::format_description::well_known::Rfc3339)
                .ok();
        (priority, std::cmp::Reverse(date))
    }
}
