//! Only a project id and an opaque filename can cross the UI boundary.
//! Cover downloads never accept a host, a redirect or an arbitrary path.
use super::{authors, endpoint, key, Api, Result, BAD};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde::Deserialize;
use std::time::{Duration, Instant};
use url::Url;

pub(super) const MAX: usize = 512 * 1024;
const PAGE_BUDGET: usize = 1536 * 1024;
const TTL: u64 = 7 * 86400;
const CDN: &str = "https://cdn.modrinth.com/data/";

pub(super) fn asset<'a>(project: &str, url: &'a str) -> Option<&'a str> {
    let name = url
        .strip_prefix(CDN)?
        .strip_prefix(project)?
        .strip_prefix('/')?;
    let (stem, ext) = name.rsplit_once('.')?;
    // The catalog contains mutable legacy icon.png, hashed originals and
    // resized WebP thumbnails. Admit exactly one filename under /data/<id>/.
    // The opaque stem used by the CDN is not necessarily a SHA hex string.
    let stem = match stem.rsplit_once('_') {
        Some((base, "32" | "48" | "64" | "96" | "128" | "256" | "512")) => base,
        _ => stem,
    };
    let stem=stem.strip_suffix("-raw").filter(|v|v.len()>=32).unwrap_or(stem);
    (name.len() <= 144
        && (stem.eq_ignore_ascii_case("icon")
            || ((32..=128).contains(&stem.len())
                && stem.bytes().all(|v| v.is_ascii_alphanumeric())))
        && matches!(
            ext.to_ascii_lowercase().as_str(),
            "png" | "webp" | "jpg" | "jpeg" | "gif"
        ))
    .then_some(name)
}

fn mime(bytes: &[u8]) -> Option<&'static str> {
    if bytes.len() > MAX || bytes.len() < 24 {
        return None;
    }
    if bytes.starts_with(b"\x89PNG\r\n\x1a\n") {
        Some("png")
    } else if bytes.starts_with(b"RIFF") && bytes.get(8..12) == Some(b"WEBP") {
        Some("webp")
    } else if bytes.starts_with(b"\xff\xd8\xff") {
        Some("jpeg")
    } else if bytes.starts_with(b"GIF89a") || bytes.starts_with(b"GIF87a") {
        Some("gif")
    } else {
        None
    }
}

#[cfg(test)]
fn as_image(bytes: &[u8]) -> Option<String> {
    Some(format!(
        "data:image/{};base64,{}",
        mime(bytes)?,
        STANDARD.encode(bytes)
    ))
}

fn immutable(file: &str) -> bool {
    !file
        .get(..4)
        .is_some_and(|prefix| prefix.eq_ignore_ascii_case("icon"))
}

fn decoded_image(encoded: &str) -> Option<String> {
    if encoded.len() > MAX * 4 / 3 + 4 {
        return None;
    }
    let bytes = STANDARD.decode(encoded).ok()?;
    Some(format!("data:image/{};base64,{encoded}", mime(&bytes)?))
}

#[derive(Deserialize)]
struct ProjectArt {
    id: String,
    icon_url: Option<String>,
    raw_icon_url: Option<String>,
}

// Never build a URL by changing the thumbnail suffix. A newer project
// response may refer to a different logo, or an unrelated project's file.
fn detail_asset<'a>(id: &str, file: &str, row: &'a ProjectArt) -> Option<&'a str> {
    if row.id != id || asset(id,row.icon_url.as_deref()?)? != file {
        return None;
    }
    asset(id,row.raw_icon_url.as_deref()?)
}

impl Api {
    pub(crate) fn cover_detail(&self,project:&str,file:&str,edge:u16)->Result<String>{
        if project.len()!=8 || !project.bytes().all(|b|b.is_ascii_alphanumeric())
            || file.len()>144 || !matches!(edge,64|96|128|160|192|256|384|512) {
            return Err(BAD.into());
        }
        let listed=format!("{CDN}{project}/{file}");
        asset(project,&listed).ok_or(BAD)?;
        self.http.check()?;
        let deadline=Instant::now()+Duration::from_secs(9);
        let size=file.split_once('.').and_then(|(s,_)|s.rsplit_once('_')).and_then(|(_,s)|s.parse::<u16>().ok());
        let mut sources=Vec::new();
        if size.is_some_and(|n|n<edge) {
            // The separate key invalidates the R71 compact-only entry without
            // clearing the offline catalog. Reuse one original across all DPRs.
            let link=format!("cover-source/v2/{project}/{file}");
            let resolved=match self.cache.read::<String>(&link,TTL) {
                Some((value,true))=>Some(value),
                old=>{
                    let url=endpoint(&format!("project/{project}"));
                    let bound=Instant::now()+Duration::from_secs(4);
                    match self.http.json_until::<ProjectArt>(&url,None,Some(bound)) {
                        Ok(row)=>{
                            let raw=detail_asset(project,file,&row).unwrap_or("").to_owned();
                            self.cache.store(&link,&raw);
                            Some(raw)
                        }
                        Err(_)=>old.map(|(v,_)|v),
                    }
                }
            };
            if let Some(raw)=resolved.filter(|name|!name.is_empty() && name!=file && name.len()<=144) {
                let address=format!("{CDN}{project}/{raw}");
                if asset(project,&address).is_some() {sources.push((address,raw));}
            }
        }
        sources.push((listed,file.to_owned()));
        let mut stale=None;
        for (address,name) in sources {
            if let Some((image,fresh))=self.cached_cover(&address,&name){
                if fresh {return Ok(image);}
                stale.get_or_insert(image);
            }
            self.http.check()?;
            let url=Url::parse(&address).map_err(|_|BAD)?;
            if let Ok(bytes)=self.http.cover(&url,deadline) {
                if let Some(kind)=mime(&bytes){
                    let encoded=STANDARD.encode(bytes);
                    self.cache.store(&address,&encoded);
                    return Ok(format!("data:image/{kind};base64,{encoded}"));
                }
            }
        }
        stale.ok_or_else(||BAD.into())
    }

    fn cached_cover(&self, address: &str, file: &str) -> Option<(String, bool)> {
        let (encoded, fresh) = self.cache.read::<String>(address, TTL)?;
        Some((decoded_image(&encoded)?, fresh || immutable(file)))
    }

    // Serve immutable bundled art by exact project and asset name. For
    // mutable icon.png (or missing artwork) prefer a fresh SQLite snapshot.
    // No HTTP, new filename resolution or one transaction per card here.
    pub(crate) fn attach_cached_covers(&self, page: &mut serde_json::Value) {
        self.attach_new_covers(page, &[]);
    }

    pub(super) fn attach_new_covers(
        &self,
        page: &mut serde_json::Value,
        retained: &[(String, String)],
    ) {
        let Some(rows) = page["hits"].as_array_mut() else {
            return;
        };
        super::descriptions::register(rows, "description");
        let mut pictures = vec![None; rows.len().min(32)];
        let mut missing = Vec::new();
        let mut reused = Vec::new();
        for (index, row) in rows.iter().take(32).enumerate() {
            let (Some(id), Some(file)) = (row["id"].as_str(), row["iconAsset"].as_str()) else {
                continue;
            };
            let address = format!("{CDN}{id}/{file}");
            if key(id).is_err() || asset(id, &address).is_none() {
                continue;
            }
            if immutable(file) {
                if retained
                    .iter()
                    .any(|(project, asset)| project == id && asset == file)
                {
                    reused.push(index);
                    continue;
                }
                if let Some(image) = super::preview::icon(id, file) {
                    pictures[index] = Some(image);
                    continue;
                }
            }
            missing.push((index, address, id, file));
        }
        if !missing.is_empty() {
            let cached = self.cache.read_many::<String>(
                missing.iter().map(|(_, address, _, _)| address.as_str()),
                TTL,
                MAX * 4 / 3 + 8,
                PAGE_BUDGET * 2,
            );
            for (index, address, id, file) in &missing {
                pictures[*index] = cached
                    .get(address.as_str())
                    .filter(|(_, fresh)| *fresh || immutable(file))
                    .and_then(|(encoded, _)| decoded_image(encoded))
                    .or_else(|| {
                        if immutable(file) {
                            None
                        } else {
                            super::preview::icon(id, file)
                        }
                    });
            }
        }
        // Preserve the original ordering and IPC ceiling even if the same
        // image occurs more than once or a mutable cover is unusually big.
        for index in reused {
            rows[index]["retainedIcon"] = serde_json::Value::Bool(true);
        }
        let mut budget = PAGE_BUDGET;
        for (row, image) in rows.iter_mut().zip(pictures) {
            if let Some(image) = image {
                if image.len() <= budget && image.len() <= MAX * 4 / 3 + 40 {
                    budget -= image.len();
                    row["cachedIcon"] = serde_json::Value::String(image);
                }
            }
        }
    }

    pub(crate) fn cover(&self, project: &str, file: &str) -> Result<String> {
        key(project)?;
        self.http.check()?;
        // Images load outside the UI task. A first TLS handshake via the
        // Windows proxy can take longer than five seconds on a cold socket.
        let deadline = Instant::now() + Duration::from_secs(12);
        let mut file = file.to_owned();
        let reference = format!("cover-ref/{project}");
        let remembered = self.cache.read::<String>(&reference, TTL);
        if file.is_empty() {
            // Installed archives often lack an icon. Reuse an already loaded
            // catalog image even offline. On a miss only resolve a public
            // Modrinth project ID or a reviewed publisher. No local paths.
            if let Some((cached, _)) = &remembered {
                file = cached.clone();
            } else if let Some(image) = super::preview::icon(project, "") {
                return Ok(image);
            } else {
                if !(project.len() == 8 && project.bytes().all(|c| c.is_ascii_alphanumeric()))
                    && authors::project(project).is_none()
                {
                    return Err(BAD.into());
                }
                #[derive(Deserialize)]
                struct Logo {
                    id: String,
                    icon_url: String,
                }
                let url = endpoint(&format!("project/{project}"));
                let row: Logo = self
                    .http
                    .json_until(&url, None, Some(deadline))
                    .map_err(|e| e.message())?;
                if row.id != project {
                    return Err(BAD.into());
                }
                file = asset(project, &row.icon_url).ok_or(BAD)?.to_owned();
            }
        }
        if file.len() > 144 {
            return Err(BAD.into());
        }
        let address = format!("{CDN}{project}/{file}");
        asset(project, &address).ok_or(BAD)?;
        let url = Url::parse(&address).map_err(|_| BAD)?;
        let missing_reference = !matches!(&remembered, Some((old, true)) if old == &file);
        let fallback = match self.cached_cover(&address, &file) {
            Some((image, true)) => {
                if missing_reference {
                    self.cache.store(&reference, &file);
                }
                return Ok(image);
            }
            Some((image, false)) => Some(image),
            None => {
                if let Some(image) = super::preview::icon(project, &file) {
                    return Ok(image);
                }
                None
            }
        };
        let bytes = match self.http.cover(&url, deadline) {
            Ok(bytes) => bytes,
            Err(e)
                if e.temporary()
                    && !self.http.stop().load(std::sync::atomic::Ordering::Acquire) =>
            {
                return fallback.ok_or_else(|| e.message());
            }
            Err(e) => return Err(e.message()),
        };
        let kind = mime(&bytes).ok_or(BAD)?;
        let encoded = STANDARD.encode(bytes);
        if missing_reference {
            self.cache
                .store_batch([(address.as_str(), &encoded), (reference.as_str(), &file)]);
        } else {
            self.cache.store(&address, &encoded);
        }
        Ok(format!("data:image/{kind};base64,{encoded}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn detail_is_bounded_and_resolves_only_the_matching_project(){
        let root=tempfile::tempdir().unwrap();
        let mut api=Api::new(root.path(),crate::NetworkMode::Auto,Default::default()).unwrap();
        api.http.offline=true;
        let id="Ab123Cd4";
        let file="0123456789abcdef0123456789abcdef_96.webp";
        let raw="0123456789abcdef0123456789abcdef-raw.png";
        let mut row=ProjectArt{id:id.to_owned(),icon_url:Some(format!("{CDN}{id}/{file}")),raw_icon_url:Some(format!("{CDN}{id}/{raw}"))};
        assert_eq!(detail_asset(id,file,&row),Some(raw));
        assert_eq!(detail_asset(id,"icon.png",&row),None);
        row.raw_icon_url=Some(format!("{CDN}Ab123Cd5/{raw}"));
        assert_eq!(detail_asset(id,file,&row),None);
        let a=STANDARD.encode([b"\x89PNG\r\n\x1a\n".as_slice(),&[7;32]].concat());
        let b=STANDARD.encode([b"\x89PNG\r\n\x1a\n".as_slice(),&[8;32]].concat());
        api.cache.store(&format!("{CDN}{id}/{file}"),&a);
        api.cache.store(&format!("{CDN}{id}/{raw}"),&b);
        let link=format!("cover-source/v2/{id}/{file}");
        api.cache.store(&link,&raw);
        assert!(api.cover_detail(id,file,96).unwrap().ends_with(&a));
        assert!(api.cover_detail(id,file,192).unwrap().ends_with(&b));
        api.cache.store(&link,&"../unsafe.png");
        assert!(api.cover_detail(id,file,256).unwrap().ends_with(&a));
        assert!(api.cover_detail(id,"../unsafe.png",256).is_err());
        assert!(api.cover_detail("wrong",file,192).is_err());
        assert!(api.cover_detail(id,file,65535).is_err());
    }
    #[test]
    fn shelf_thumbnails_are_checked_and_bounded() {
        let root = tempfile::tempdir().unwrap();
        let mut api = Api::new(root.path(), crate::NetworkMode::Auto, Default::default()).unwrap();
        api.http.offline = true;
        let mut bytes = vec![0; MAX];
        bytes[..8].copy_from_slice(b"\x89PNG\r\n\x1a\n");
        let url = format!("{CDN}Ab123Cd4/icon.png");
        let encoded = STANDARD.encode(bytes);
        api.cache.store(&url, &encoded);
        api.cache
            .store(&format!("{CDN}Ab123Cd4/other.png"), &encoded);
        api.cache.store(&format!("{CDN}Ab123Cd5/icon.png"), &"bad");
        let mut page = serde_json::json!({"hits":[
            {"id":"Ab123Cd4","iconAsset":"other.png"},
            {"id":"Ab123Cd5","iconAsset":"icon.png"},
            {"id":"Ab123Cd4","iconAsset":"icon.png"},
            {"id":"Ab123Cd4","iconAsset":"icon.png"},
            {"id":"Ab123Cd4","iconAsset":"icon.png"}
        ]});
        api.attach_cached_covers(&mut page);
        let rows = page["hits"].as_array().unwrap();
        assert_eq!(
            rows.iter().filter(|r| r["cachedIcon"].is_string()).count(),
            2
        );
        assert!(rows[0]["cachedIcon"].is_null() && rows[1]["cachedIcon"].is_null());
        assert!(rows[2]["cachedIcon"]
            .as_str()
            .unwrap()
            .starts_with("data:image/png;base64,"));
        assert!(rows[4]["cachedIcon"].is_null());
    }

    #[test]
    fn retention_requires_both_an_exact_project_and_an_immutable_filename() {
        let dir = tempfile::tempdir().unwrap();
        let api = Api::snapshot(dir.path(), Default::default()).unwrap();
        let file = "c33446e3b066da7fab64d6a5b739e69485180257_96.webp";
        let other = "c33446e3b066da7fab64d6a5b739e69485180257.webp";
        let mut page = serde_json::json!({"hits":[
            {"id":"Ab123Cd4","iconAsset":file},
            {"id":"Ab123Cd4","iconAsset":other},
            {"id":"Ab123Cd5","iconAsset":file},
            {"id":"Ab123Cd4","iconAsset":"icon.png"}
        ]});
        api.attach_new_covers(
            &mut page,
            &[
                ("Ab123Cd4".into(), file.into()),
                ("Ab123Cd4".into(), "icon.png".into()),
            ],
        );
        assert_eq!(page["hits"][0]["retainedIcon"], true);
        assert!(page["hits"][0]["cachedIcon"].is_null());
        for index in 1..4 {
            assert!(page["hits"][index]["retainedIcon"].is_null());
        }
    }

    #[test]
    fn installed_project_receives_the_stored_catalog_image_offline() {
        let root = tempfile::tempdir().unwrap();
        let mut api = Api::new(root.path(), crate::NetworkMode::Auto, Default::default()).unwrap();
        api.http.offline = true;
        let name = "c33446e3b066da7fab64d6a5b739e69485180257_96.webp";
        let url = format!("{CDN}Ab123Cd4/{name}");
        let bytes = "UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA";
        api.cache.store(&url, &bytes);
        let image = api.cover("Ab123Cd4", name).unwrap();
        assert_eq!(api.cover("Ab123Cd4", "").unwrap(), image);
        assert!(api.cover("Ab123Cd5", "").is_err());
        assert!(api.cover("A/123Cd4", "").is_err());
        assert!(api.cover("Ab123Cd4", "../bogus.png").is_err());
    }
    #[test]
    fn only_a_matching_modrinth_project_image_can_enter_the_catalog() {
        let file = "c33446e3b066da7fab64d6a5b739e69485180257_96.webp";
        let url = format!("{CDN}Ab123/{file}");
        assert_eq!(asset("Ab123", &url), Some(file));
        for name in [
            "icon.png",
            "icon_96.webp",
            "ICON.JPG",
            "b46513nd83hb4792a9a0e1fn28fgi6090c1842639.png",
            "fca12b0590bf753631fca7aaf56124b278b2b988_256.webp",
        ] {
            assert_eq!(asset("Ab123", &format!("{CDN}Ab123/{name}")), Some(name));
        }
        for other in [
            url.replace(file, "icon.php.png"),
            url.replace(file, "versions/icon.png"),
            url.replace(file, "icon.png?other=x"),
            url.replace(file, "icon.svg"),
            url.replace("Ab123", "X"),
            url.replace("https:", "http:"),
            url.replace("cdn.modrinth.com", "example.org"),
            url.replace(".webp", ".svg"),
            format!("{url}?x"),
            url.replace(file, "../icon.png"),
        ] {
            assert!(asset("Ab123", &other).is_none());
        }
        assert!(as_image(b"<svg xmlns='http://www.w3.org/2000/svg'/>").is_none());
        assert!(as_image(&vec![1; MAX + 1]).is_none());
        let page:crate::mods::api::Search=serde_json::from_value(serde_json::json!({"hits":[{"project_id":"Ab123","project_type":"modpack","icon_url":url,"author":"A","title":"B","description":"C","downloads":20}],"total_hits":1})).unwrap();
        let reply = serde_json::to_value(Api::clean_page(page, "modpack")).unwrap();
        assert_eq!(reply["hits"][0]["iconAsset"], file);
        assert!(!reply.to_string().contains("https://"));
    }
}
