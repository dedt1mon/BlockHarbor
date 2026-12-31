//! Only the launcher (and its UI test adapter) references EMBEDDED. The
//! installer and the command-line checker don't need a second catalog.
use std::sync::OnceLock;

#[derive(Default)]
pub struct CatalogData {
    pub(crate) cards: &'static [u8],
    pub(crate) masks: &'static [u8],
    pub(crate) search: &'static [u8],
    pub(crate) shelf: &'static [u8],
    pub(crate) release_directory: &'static [u8],
    pub(crate) releases: &'static [u8],
}

static DATA: OnceLock<CatalogData> = OnceLock::new();
pub const EMBEDDED: CatalogData = CatalogData {
    cards: include_bytes!(concat!(env!("OUT_DIR"), "/catalog-cards.bin")),
    masks: include_bytes!(concat!(env!("OUT_DIR"), "/catalog-masks.bin")),
    search: include_bytes!("mods/api/addon-search.bin"),
    shelf: include_bytes!("mods/api/addon-catalog.bin"),
    release_directory: include_bytes!(concat!(env!("OUT_DIR"), "/release-directory.bin")),
    releases: include_bytes!(concat!(env!("OUT_DIR"), "/release-blocks.gz")),
};

impl CatalogData {
    pub fn install(self) {
        let warm = !self.search.is_empty();
        if DATA.set(self).is_ok() && warm {
            // No download and no blocking startup when the first query
            // has not yet been entered. OnceLock also covers an early keypress.
            let _ = std::thread::Builder::new()
                .name("bh-local-index".into())
                .spawn(crate::mods::api::preview::warm_search);
        }
    }
}

pub(crate) fn get() -> &'static CatalogData {
    #[cfg(test)]
    return DATA.get_or_init(|| EMBEDDED);
    #[cfg(not(test))]
    DATA.get_or_init(CatalogData::default)
}
