//! Windows treats archive names differing only in case as one path. Reserve
//! both enabled and disabled forms. The commit still uses no-replace moves.
use crate::{archives::key, Result};
use std::collections::HashSet;

#[derive(Default)]
pub(crate) struct ZipNames(HashSet<String>);

impl ZipNames {
    pub(crate) fn reserve(&mut self, name: &str) {
        let canonical = key(name);
        self.0.insert(
            canonical
                .strip_suffix(".disabled")
                .unwrap_or(&canonical)
                .to_owned(),
        );
    }

    // Only called with a previously validated ZIP basename. Leave enough
    // room for a future .disabled suffix, even with a long Unicode name.
    pub(crate) fn available(&self, file: &str) -> Result<String> {
        let stem = file.strip_suffix(".zip").ok_or("Нужен ZIP.")?;
        // At the byte limit, truncation can make candidate 1 identical to 0.
        for n in 0..=self.0.len() + 1 {
            let suffix = if n == 0 {
                ".zip".to_owned()
            } else {
                format!(" ({n}).zip")
            };
            let limit = 255 - ".disabled".len() - suffix.len();
            let mut end = stem.len().min(limit);
            while !stem.is_char_boundary(end) {
                end -= 1;
            }
            let name = format!("{}{}", &stem[..end], suffix);
            if !self.0.contains(&key(&name))
                && super::journal::valid(&name)
                && super::journal::valid(&format!("{name}.disabled"))
            {
                return Ok(name);
            }
        }
        Err("Нет свободного имени ZIP.".into())
    }
}

#[test]
fn unicode_names_always_leave_room_to_disable() {
    let mut used = ZipNames::default();
    let file = format!("{}.zip", "М".repeat(125));
    let one = used.available(&file).unwrap();
    used.reserve(&format!("{one}.disabled"));
    let two = used.available(&file).unwrap();
    assert_ne!(one, two);
    assert!(two.ends_with(" (1).zip"));
    assert!(super::journal::valid(&format!("{two}.disabled")));
}

#[test]
fn already_numbered_at_the_byte_limit_skips_the_repeated_candidate() {
    let stem = "a".repeat(238);
    let requested = format!("{stem} (1).zip");
    let mut used = ZipNames::default();
    used.reserve(&requested);
    assert_eq!(used.available(&requested).unwrap(), format!("{stem} (2).zip"));
}
