//! Prime only the EXE pages needed for the first navigation. Tauri's
//! EmbeddedAssets::iter walks a small PHF index of borrowed names and slices.
//! No decompression, copying, custom protocol or replacement of CSP handling.
use std::borrow::Cow;

const OPENING: [&str; 4] = [
    "/opening-harbor-winter.png",
    "/opening-harbor-spring.png",
    "/opening-harbor-summer.png",
    "/opening-harbor-autumn.png",
];

fn selected(path: &str, season: usize) -> bool {
    matches!(path, "/index.html" | "/launcher.css" | "/launcher.js")
        || OPENING.get(season).copied() == Some(path)
}

pub(super) fn warm<'a>(assets: impl Iterator<Item = (Cow<'a, str>, Cow<'a, [u8]>)>, season: usize) {
    for (_, data) in assets.filter(|(path, _)| selected(path, season)).take(4) {
        let Cow::Borrowed(bytes) = data else { continue };
        // Fault in one byte per 4 KiB while WebView2 starts. The linker
        // need not align a slice, so its last byte can be on one more page.
        for page in bytes.chunks(4096) {
            std::hint::black_box(page[0]);
        }
        if let Some(&last) = bytes.last() {
            std::hint::black_box(last);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_opening_frame_for_the_chosen_season() {
        for (season, name) in ["winter", "spring", "summer", "autumn"].iter().enumerate() {
            for path in ["/index.html", "/launcher.css", "/launcher.js"] {
                assert!(selected(path, season));
            }
            assert_eq!(OPENING.iter().filter(|p| selected(p, season)).count(), 1);
            assert!(selected(&format!("/opening-harbor-{name}.png"), season));
            for path in [
                "/build-tools.js",
                "/harbor-winter.png",
                "/map-cf-224139.png",
            ] {
                assert!(!selected(path, season));
            }
        }
    }

    #[test]
    fn stops_after_four_entries_and_accepts_unaligned_or_empty_slices() {
        let data = [1u8; 4098];
        let entries = ["/index.html", "/launcher.css", "/launcher.js", OPENING[0]]
            .into_iter()
            .enumerate()
            .map(|(i, name)| {
                (
                    Cow::Borrowed(name),
                    Cow::Borrowed(&data[1..if i == 0 { 1 } else { data.len() }]),
                )
            });
        warm(
            entries.chain(std::iter::from_fn(|| panic!("past opening set"))),
            0,
        );
    }
}
