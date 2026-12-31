//! Network preferences shared by downloads. R13 neither reads an account
//! for launch nor opens credentials. The old opaque record is retained for
//! rollback, with scoped cleanup only on explicit full uninstallation.
use crate::{profiles, NetworkMode, Result};
use std::path::Path;

pub(crate) const STORE: &str = "bh4:account:1";
const NETWORK: &str = "bh4:connection:1";

pub(crate) fn network(data: &Path) -> Result<NetworkMode> {
    network_from(&profiles::open(data)?)
}
pub(crate) fn network_from(db: &rusqlite::Connection) -> Result<NetworkMode> {
    Ok(match profiles::setting(db, NETWORK)?.as_deref() {
        Some("direct") => NetworkMode::Direct,
        Some("system") => NetworkMode::System,
        None | Some("auto") => NetworkMode::Auto,
        _ => NetworkMode::System,
    })
}
pub(crate) fn set_network(data: &Path, mode: NetworkMode) -> Result<()> {
    profiles::save_key(
        data,
        NETWORK,
        match mode {
            NetworkMode::Auto => "auto",
            NetworkMode::System => "system",
            NetworkMode::Direct => "direct",
        },
    )
}

#[cfg(any(windows, test))]
fn legacy_keys(record: &str) -> Vec<String> {
    // Only the names of a maximum of three BlockHarbor generations. Do not
    // enumerate Windows credentials or deserialize the contents of any blob.
    let mut keys = Vec::new();
    if let Ok(record) = serde_json::from_str::<serde_json::Value>(record) {
        let pending = record["cleanup"].as_array().into_iter().flatten().take(2);
        for slot in pending.chain(std::iter::once(&record["saved"]["credential"])) {
            if let (Some(id), Some(size)) = (slot["generation"].as_str(), slot["size"].as_u64()) {
                if id.len() == 32
                    && id.bytes().all(|c| c.is_ascii_hexdigit())
                    && (1..=65_536).contains(&size)
                {
                    keys.extend((0..size.div_ceil(2560)).map(|i| format!("{id}-{i:02}")));
                }
            }
        }
    }
    keys
}

#[cfg(windows)]
pub(crate) fn forget_legacy(data: &Path) -> Result<()> {
    use sha2::{Digest, Sha256};
    use windows_sys::Win32::{
        Foundation::{GetLastError, ERROR_NOT_FOUND},
        Security::Credentials::{CredDeleteW, CRED_TYPE_GENERIC},
    };
    let Some(record) = profiles::load_key(data, STORE)? else {
        return Ok(());
    };
    let scope = hex::encode(Sha256::digest(data.as_os_str().as_encoded_bytes()));
    for key in legacy_keys(&record) {
        let target: Vec<u16> = format!("BlockHarbor-4/Microsoft/v2/{scope}/{key}")
            .encode_utf16()
            .chain([0])
            .collect();
        // SAFETY: exact NUL-terminated name in the Development data namespace.
        // Missing entries are normal when resuming interrupted cleanup.
        if unsafe { CredDeleteW(target.as_ptr(), CRED_TYPE_GENERIC, 0) } == 0
            && unsafe { GetLastError() } != ERROR_NOT_FOUND
        {
            return Err("Не удалось удалить прежние данные входа BlockHarbor из Windows.".into());
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn uninstall_scopes_old_names_without_accessing_credentials() {
        let id = "11111111222233334444555555555555";
        let reference = serde_json::json!({"generation":id,"size":2561});
        let record = serde_json::json!({"saved":{"credential":reference},"cleanup":[
            {"generation":"../../other","size":64},{"generation":id,"size":999999999}
        ]});
        assert_eq!(
            legacy_keys(&record.to_string()),
            [format!("{id}-00"), format!("{id}-01")]
        );
        assert!(legacy_keys("broken").is_empty());
        assert!(legacy_keys("{}").is_empty());
    }
}
