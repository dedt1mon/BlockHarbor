//! Render a trusted thumbnail only for an active search result.
use super::*;
pub(super) fn address(value: &Value) -> Option<Url> {
    let raw = value.as_str()?;
    if raw.len() > 1024 {
        return None;
    }
    let url = Url::parse(raw).ok()?;
    if url.scheme() != "https"
        || url.host_str() != Some("media.forgecdn.net")
        || url.port().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.fragment().is_some()
        || url.query().is_some()
    {
        return None;
    }
    let file = url.path().strip_prefix("/avatars/")?;
    if !file
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'/'))
    {
        return None;
    }
    if !matches!(
        file.rsplit_once('.')?.1.to_ascii_lowercase().as_str(),
        "png" | "jpg" | "jpeg" | "gif" | "webp"
    ) {
        return None;
    }
    Some(url)
}
pub(super) fn image(raw: &[u8]) -> Result<String> {
    if raw.len() < 24 || raw.len() > 1024 * 1024 {
        return Err(INVALID.into());
    }
    let mime = if raw.starts_with(b"\x89PNG\r\n\x1a\n") {
        "png"
    } else if raw.starts_with(b"GIF87a") || raw.starts_with(b"GIF89a") {
        "gif"
    } else if raw.starts_with(b"\xff\xd8\xff") {
        "jpeg"
    } else if raw.starts_with(b"RIFF") && raw.get(8..12) == Some(b"WEBP") {
        "webp"
    } else {
        return Err(INVALID.into());
    };
    Ok(format!("data:image/{mime};base64,{}", STANDARD.encode(raw)))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_raster_images_from_official_avatar_paths() {
        let raw = "https://media.forgecdn.net/avatars/thumbnails/12/345/256/256/world.png";
        assert!(address(&json!(raw)).is_some());
        for invalid in [
            raw.replace("https", "http"),
            raw.replace("media.", "media@other."),
            raw.replace("media.", "else."),
            raw.replace("avatars", "files"),
            raw.replace(".png", ".svg"),
            raw.replace("world", "..%2fworld"),
        ] {
            assert!(address(&json!(invalid)).is_none())
        }
        assert!(image(b"<svg onload='test'>anything</svg>").is_err());
    }
}
