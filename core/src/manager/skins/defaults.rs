//! Standard Java presets. Only Mojang's exact, authenticated PNGs are used.
//! These are never wardrobe entries or account operations. No game files or
//! assets are distributed with the application. Fetching is exclusive to the
//! profile view. Starting a game only consults local resources.
use super::{io, render, Model, Value};
use crate::{ensure_real, profiles::one_link, NetworkMode};
use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::json;
use std::{fs, io::Read, path::{Path,PathBuf}, time::Duration};

const LIMIT: usize = 8192;
// SHA-256 of the resources in the Java 1.19.2 client. These are also the
// immutable resource IDs on textures.minecraft.net.
const STEVE: &str = "4c7b0468044bfecacc43d00a3a69335a834b73937688292c20d3988cae58248d";
const ALEX: &str = "83cee5ca6afcdb171285aa00e8049c297b2dbeba0efb8ff970a5677a1b644032";
const MODELS:[Model;2]=[Model::Classic,Model::Slim];

fn hashes(model:Model) -> &'static [&'static str] {
    // Also accept the installed 26.1.2, 1.21.1, 1.20.1 and 1.8.9 client variants.
    match model {
        Model::Classic => &[STEVE,
            "090da8d92c9f54fcbea87e6a2fb94125604a5a92a9ed6a52c10ee61c3b84bb79",
            "06628f9cef88520da742ab280a01677ce17c99717f964ed89ed791673121094c",
            "d876e0c88f4b3de71040966ed94a614f315b888592b520b993399fd2738418d0"],
        Model::Slim => &[ALEX,
            "052f3084767df1d22b45850ca9668d7263106b619c79f932f539cd314f93a0fd",
            "99391ed9dff9581ec88daf23b9b028adc9ac91f52889edcff1c982d0923c0cff",
            "df8ed96c557d441a63e7b6a4a911ab84fa453b42fc2ae6b01c3e1b02e138168c"],
    }
}
fn cache(data:&Path, model:Model) -> PathBuf {
    data.join("skins/standard-v1").join(match model {
        Model::Classic=>"classic.png",
        Model::Slim=>"slim.png",
    })
}
fn validate(raw:&[u8], model:Model) -> Option<Vec<u8>> {
    if raw.len()>LIMIT || !hashes(model).contains(&bh_skin::digest(raw).as_str()) {
        return None;
    }
    let png=bh_skin::normalize(raw).ok()?;
    (!bh_skin::legacy(&png)).then_some(png)
}
pub(super) fn cached(data:&Path, model:Model) -> Option<Vec<u8>> {
    validate(&io::read(&cache(data,model),LIMIT).ok()?,model)
}
fn publish(data:&Path, model:Model, raw:&[u8]) {
    if validate(raw,model).is_some(){
        // A pre-existing unrelated file must never be overwritten.
        let _=render::files::create(&cache(data,model),raw);
    }
}
fn complete(data:&Path)->bool {
    MODELS.iter().all(|&m|cached(data,m).is_some())
}
pub(super) fn installed(data:&Path, version:&str) {
    if complete(data) || !crate::safe_part(version) || crate::manager::known(version).is_err() {return}
    let path=data.join("game/versions").join(version).join(format!("{version}.jar"));
    if ensure_real(&path).is_err(){return}
    let Ok(meta)=fs::symlink_metadata(&path) else {return};
    if !meta.is_file() || meta.len()>96*1024*1024 || !one_link(&path,&meta) {return}
    let Ok(f)=fs::File::open(&path) else {return};
    let Ok(mut archive)=zip::ZipArchive::new(f) else {return};
    for model in MODELS {
        if cached(data,model).is_some(){continue}
        let names=match model {
            Model::Classic=>["player/wide/steve","steve"],
            Model::Slim=>["player/slim/alex","alex"],
        };
        for name in names {
            let Ok(entry)=archive.by_name(&format!("assets/minecraft/textures/entity/{name}.png")) else {continue};
            if !entry.is_file() || entry.size()>LIMIT as u64 || entry.compressed_size()>LIMIT as u64 {continue}
            let mut bytes=vec![];
            if entry.take(LIMIT as u64+1).read_to_end(&mut bytes).is_ok() {
                publish(data,model,&bytes);
            }
        }
    }
}
pub(super) fn preview(data:&Path)->Value {
    if !complete(data) {
        if let Ok(state)=crate::profiles::state(data) {
            // No directory walks, stale profiles or arbitrary JAR paths.
            let active=state.profiles.iter().find(|p|p.id==state.active);
            for p in active.into_iter().chain(state.profiles.iter().filter(|p|p.id!=state.active)).take(4) {
                installed(data,&p.version);
                if complete(data){break}
            }
        }
    }
    if !complete(data) {
        let _=download(data);
    }
    json!({
        "classic":cached(data,Model::Classic).map(|p|STANDARD.encode(p)),
        "slim":cached(data,Model::Slim).map(|p|STANDARD.encode(p))
    })
}
fn download(data:&Path)->Option<()> {
    let mut client=reqwest::Client::builder().https_only(true)
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(4));
    if crate::auth::network(data).ok()?==NetworkMode::Direct {client=client.no_proxy()}
    let client=client.build().ok()?;
    let rt=tokio::runtime::Builder::new_current_thread().enable_all().build().ok()?;
    rt.block_on(async {
        let mut tasks=tokio::task::JoinSet::new();
        for model in MODELS {
            if cached(data,model).is_some(){continue}
            let client=client.clone();
            tasks.spawn(async move {
                let id=hashes(model)[0];
                let mut res=client.get(format!("https://textures.minecraft.net/texture/{id}")).send().await.ok()?;
                if res.status()!=reqwest::StatusCode::OK || res.content_length().unwrap_or(0)>LIMIT as u64 {return None}
                let mut raw=Vec::new();
                while let Some(chunk)=res.chunk().await.ok()? {
                    if raw.len()+chunk.len()>LIMIT{return None}
                    raw.extend_from_slice(&chunk);
                }
                (bh_skin::digest(&raw)==id).then_some((model,raw))
            });
        }
        while let Some(item)=tasks.join_next().await {
            if let Ok(Some((model,raw)))=item {publish(data,model,&raw)}
        }
    });
    Some(())
}
