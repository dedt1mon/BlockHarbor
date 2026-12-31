//! Fixed, metadata-free test vectors. Neither machine reads real wardrobe files.
//! Also compiled by the Steam session tests to check the same peer snapshots.
use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value};
const HOST: &str = "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAeklEQVR4nO3PUQkAIBTAwNfEOha2nyH8OITBAtzm7PV1wwUNaEEDWtCAFjSgBQ1oQQNa0IAWNKAFDWhBA1rQgBY0oAUNaEEDWtCAFjSgBQ1oQQNa0IAWNKAFDWhBA1rQgBY0oAUNaEEDWtCAFjSgBQ1oQQNa0IAWPHYBqYbBAP/qGs0AAAAASUVORK5CYII=";
const GUEST: &str = "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAe0lEQVR4nO3PUQkAIBTAwFfBSvYvYgtD+HEIgwW4zdrn64YLGtCCBrSgAS1oQAsa0IIGtKABLWhACxrQgga0oAEtaEALGtCCBrSgAS1oQAsa0IIGtKABLWhACxrQgga0oAEtaEALGtCCBrSgAS1oQAsa0IIGtKABLXjsApwawR5ubVURAAAAAElFTkSuQmCC";
const HOST_CAPE: &str = "iVBORw0KGgoAAAANSUhEUgAAAEAAAAAgCAIAAAAt/+nTAAAATklEQVR4nO3PUQkAIBTAwFfBVna3lCH8OITBAtxmnf11wwUNaEEDWtCAFjSgBQ1oQQNa0IAWNKAFDWhBA1rQgBY0oAUNaEEDWtCAFjx2AdNqIIjPtQSfAAAAAElFTkSuQmCC";
const GUEST_CAPE: &str = "iVBORw0KGgoAAAANSUhEUgAAAEAAAAAgCAIAAAAt/+nTAAAATklEQVR4nO3PUQkAIBTAwJfF9HayjCH8OITBAtzmrP11wwUNaEEDWtCAFjSgBQ1oQQNa0IAWNKAFDWhBA1rQgBY0oAUNaEEDWtCAFjx2AX0zKMSJp70kAAAAAElFTkSuQmCC";
pub fn outfit(host: bool, equipped: bool) -> Value {
    let (nick, model, png, cape) = if host {
        ("BHHost62", "classic", HOST, HOST_CAPE)
    } else {
        ("BHGuest62", "slim", GUEST, GUEST_CAPE)
    };
    json!({"nick":nick,"receive":true,"skin":equipped.then(|| json!({
        "model":model,"png":png,"cape":cape
    }))})
}

pub fn matches(snapshot: &Value, remote_host: bool, equipped: bool) -> bool {
    let skins = &snapshot["skins"];
    let Some(peers) = skins["peers"].as_array() else {
        return false;
    };
    if skins["supported"] != true || !skins["error"].is_null() {
        return false;
    }
    if !equipped {
        return peers.is_empty();
    }
    let [peer] = peers.as_slice() else {
        return false;
    };
    let expected = outfit(remote_host, true);
    if peer["nick"] != expected["nick"] || peer["model"] != expected["skin"]["model"] {
        return false;
    }
    for (key, hash) in [("png", "hash"), ("cape", "capeHash")] {
        let Ok(bytes) = bh_skin::normalize_base64(expected["skin"][key].as_str().unwrap()) else {
            return false;
        };
        if peer[key] != STANDARD.encode(&bytes) || peer[hash] != bh_skin::digest(&bytes) {
            return false;
        }
    }
    true
}
