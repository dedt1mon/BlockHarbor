use super::{Dep, Meta, LIMIT};
use crate::Result;
use serde_json::Value;

const INVALID: &str = "Некорректное описание мода в JAR.";

fn json(bytes: &[u8]) -> Result<Value> {
    serde_json::from_slice(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes))
        .map_err(|_| INVALID.into())
}

fn list(value: &Value) -> Result<&[Value]> {
    if value.is_null() {
        return Ok(&[]);
    }
    value
        .as_array()
        .map(Vec::as_slice)
        .ok_or_else(|| INVALID.into())
}

fn text(value: &Value, fallback: &str) -> String {
    let v = value.as_str().unwrap_or("").trim();
    if v.is_empty()
        || v.len() > 512
        || v.chars()
            .any(|c| c.is_control() || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'))
    {
        fallback.into()
    } else {
        v.into()
    }
}

fn id(value: &str) -> Result<String> {
    if value.is_empty()
        || value.len() > 128
        || !value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.$+".contains(&b))
    {
        return Err(INVALID.into());
    }
    Ok(value.into())
}

fn identifier(value: &Value) -> Result<String> {
    id(value.as_str().ok_or(INVALID)?)
}

fn qualified(value: &Value) -> Result<String> {
    let raw = value.as_str().ok_or(INVALID)?;
    id(raw.rsplit(':').next().ok_or(INVALID)?)
}

fn push(m: &mut Meta, dep: String, range: String, kind: &str) -> Result<()> {
    if m.deps.len() >= 1024 {
        return Err(LIMIT.into());
    }
    m.deps.push(Dep {
        id: dep,
        range,
        kind: kind.into(),
    });
    Ok(())
}

fn add(mods: &mut Vec<Meta>, m: Meta) -> Result<()> {
    if mods.len() >= 512 {
        return Err(LIMIT.into());
    }
    mods.push(m);
    Ok(())
}

fn child(children: &mut Vec<String>, path: &Value) -> Result<()> {
    let path = path.as_str().ok_or(INVALID)?;
    if path.len() > 4096 || children.len() >= 256 {
        return Err(LIMIT.into());
    }
    children.push(path.to_owned());
    Ok(())
}

pub(super) fn jarjar(bytes: &[u8], children: &mut Vec<String>) -> Result<()> {
    let data = json(bytes)?;
    for v in list(&data["jars"])? {
        child(children, &v["path"])?;
    }
    Ok(())
}

// Preserve common Quilt "all" / "any" groups. If representing an expression
// would require distributing OR over AND, report unknown instead of guessing.
fn version_range(v: &Value) -> String {
    if v.is_null() {
        return "*".into();
    }
    if v.is_string() {
        return text(v, "?");
    }
    let (a, sep) = if v.is_array() {
        (v, " || ")
    } else if v["all"].is_array() {
        (&v["all"], " ")
    } else {
        (&v["any"], " || ")
    };
    let Some(arr) = a.as_array() else {
        return "?".into();
    };
    if arr.is_empty() || arr.len() > 64 {
        return "?".into();
    }
    let mut result = String::new();
    for x in arr {
        let term = text(x, "?");
        if term == "?"
            || (sep == " " && term.contains("||"))
            || result.len() + term.len() + sep.len() > 1024
        {
            return "?".into();
        }
        if !result.is_empty() {
            result.push_str(sep);
        }
        result.push_str(&term);
    }
    result
}

fn json_deps(v: &Value, quilt: bool, m: &mut Meta) -> Result<()> {
    if quilt {
        for (key, kind) in [("depends", "required"), ("breaks", "incompatible")] {
            for dep in list(&v[key])? {
                // A disjunction is not a set of independently required mods.
                // Conditional rules also cannot be flattened safely.
                if dep.is_array() || !dep["unless"].is_null() {
                    continue;
                }
                let target = if dep.is_string() { dep } else { &dep["id"] };
                let kind = if dep["optional"] == true {
                    "optional"
                } else {
                    kind
                };
                push(m, qualified(target)?, version_range(&dep["versions"]), kind)?;
            }
        }
    } else {
        for (key, kind) in [
            ("depends", "required"),
            ("requires", "required"),
            ("recommends", "optional"),
            ("suggests", "optional"),
            ("breaks", "incompatible"),
            ("conflicts", "discouraged"),
        ] {
            if v[key].is_null() {
                continue;
            }
            for (name, range) in v[key].as_object().ok_or(INVALID)? {
                push(m, id(name)?, version_range(range), kind)?;
            }
        }
    }
    Ok(())
}

// A few published Fabric files contain literal line breaks in the human
// description. Only normalize that field, in memory, after strict parsing
// failed. Never repair identifiers, paths, dependencies or other fields.
fn fabric_json(bytes: &[u8]) -> Result<Value> {
    if let Ok(value) = json(bytes) {
        return Ok(value);
    }
    let mut scratch = bytes.to_vec();
    let mut quoted = false;
    let mut escaped = false;
    let mut description = false;
    let mut changed = false;
    for (i, byte) in bytes.iter().copied().enumerate() {
        if escaped {
            escaped = false;
        } else if quoted && byte == b'\\' {
            escaped = true;
        } else if byte == b'"' {
            quoted = !quoted;
            description = quoted
                && bytes[..i]
                    .trim_ascii_end()
                    .strip_suffix(b":")
                    .is_some_and(|label| label.trim_ascii_end().ends_with(br#""description""#));
        } else if description && matches!(byte, b'\r' | b'\n' | b'\t') {
            scratch[i] = b' ';
            changed = true;
        }
    }
    if !changed {
        return Err(INVALID.into());
    }
    json(&scratch)
}

pub(super) fn json_mod(bytes: &[u8], quilt: bool, children: &mut Vec<String>) -> Result<Vec<Meta>> {
    let data = if quilt {
        json(bytes)?
    } else {
        fabric_json(bytes)?
    };
    let v = if quilt { &data["quilt_loader"] } else { &data };
    let key = identifier(&v["id"])?;
    let name = if quilt {
        &v["metadata"]["name"]
    } else {
        &v["name"]
    };
    let env = if quilt {
        &data["minecraft"]["environment"]
    } else {
        &v["environment"]
    };
    let mut m = Meta {
        name: text(name, &key),
        id: key,
        loader: if quilt { "quilt" } else { "fabric" }.into(),
        side: match env.as_str().unwrap_or("*") {
            "client" => "client",
            "server" | "dedicated_server" => "server",
            "*" | "both" => "both",
            _ => "unknown",
        }
        .into(),
        version: text(&v["version"], ""),
        ..Meta::default()
    };
    if m.version.is_empty() {
        return Err(INVALID.into());
    }
    json_deps(v, quilt, &mut m)?;
    for entry in list(&v["jars"])? {
        child(
            children,
            if entry.is_string() {
                entry
            } else {
                &entry["file"]
            },
        )?;
    }
    let mut mods = vec![m];
    for alias in list(&v["provides"])? {
        let original = &mods[0];
        let key = qualified(if alias.is_string() {
            alias
        } else {
            &alias["id"]
        })?;
        let m = Meta {
            id: key,
            name: original.name.clone(),
            version: text(&alias["version"], &original.version),
            loader: original.loader.clone(),
            side: original.side.clone(),
            embedded: true,
            deps: vec![],
        };
        add(&mut mods, m)?;
    }
    Ok(mods)
}

pub(super) fn fml(bytes: &[u8], neo: bool, preferred: &str) -> Result<Vec<Meta>> {
    let toml = std::str::from_utf8(bytes).map_err(|_| INVALID)?;
    let v: Value = toml::from_str(toml.trim_start_matches('\u{feff}')).map_err(|_| INVALID)?;
    let mut mods = Vec::new();
    let mut explicit_neo = neo;
    let mut explicit_forge = false;
    let mut keys = std::collections::BTreeSet::new();
    for info in list(&v["mods"])? {
        let key = identifier(&info["modId"])?;
        if !keys.insert(key.clone()) {
            return Err(INVALID.into());
        }
        let mut m = Meta {
            name: text(&info["displayName"], &key),
            id: key,
            side:
                if v["clientSideOnly"] == true || info["displayTest"] == "IGNORE_SERVER_VERSION" {
                    "client"
                } else {
                    "unknown"
                }
                .into(),
            version: text(&info["version"], "?"),
            ..Meta::default()
        };
        for d in list(&v["dependencies"][&m.id])? {
            let name = identifier(&d["modId"])?;
            if d["side"]
                .as_str()
                .is_some_and(|s| s.eq_ignore_ascii_case("server"))
            {
                continue;
            }
            let ty = text(&d["type"], "").to_ascii_lowercase();
            let kind = match ty.as_str() {
                "required" => "required",
                "incompatible" => "incompatible",
                "optional" => "optional",
                "discouraged" => "discouraged",
                "" if d["mandatory"] == false => "optional",
                "" => "required",
                _ => continue,
            };
            if kind == "required" {
                explicit_neo |= name == "neoforge";
                explicit_forge |= name == "forge";
            }
            let range = if d["versionRange"].is_null() || d["versionRange"] == "" {
                "*".into()
            } else {
                super::ranges::fml_spec(text(&d["versionRange"], "?"))
            };
            push(&mut m, name, range, kind)?;
        }
        // FML declares minimum/maximum Java separately from mod dependencies.
        // Reuse the installed-runtime check. Java is never a mod to download.
        let java = &v["features"][&m.id]["javaVersion"];
        if !java.is_null() {
            push(
                &mut m,
                "java".into(),
                super::ranges::fml_spec(text(java, "?")),
                "required",
            )?;
        }
        if v["modLoader"] == "kotlinforforge"
            && m.id != "kotlinforforge"
            && !m
                .deps
                .iter()
                .any(|d| d.id == "kotlinforforge" && d.kind == "required")
        {
            push(
                &mut m,
                "kotlinforforge".into(),
                super::ranges::fml_spec(text(&v["loaderVersion"], "*")),
                "required",
            )?;
        }
        add(&mut mods, m)?;
    }
    // Early NeoForge versions used mods.toml. Respect an explicit loader pin.
    let loader = if explicit_neo || (preferred == "neoforge" && !explicit_forge) {
        "neoforge"
    } else {
        "forge"
    };
    for m in &mut mods {
        m.loader = loader.into();
    }
    Ok(mods)
}

pub(super) fn resolve_manifest(mods: &mut [Meta], manifest: &[u8]) {
    let content = String::from_utf8_lossy(manifest);
    let version = content
        .lines()
        .take_while(|line| !line.is_empty())
        .find_map(|line| {
            let (key, value) = line.split_once(':')?;
            (key.eq_ignore_ascii_case("Implementation-Version")
                && value.len() <= 256
                && !value.trim().is_empty()
                && !value.chars().any(char::is_control))
            .then(|| value.trim())
        })
        .unwrap_or("?");
    for m in mods
        .iter_mut()
        .filter(|m| m.version == "${file.jarVersion}")
    {
        m.version = version.into();
    }
}

pub(super) fn legacy(bytes: &[u8], game: Option<&str>) -> Result<Vec<Meta>> {
    let data = json(bytes)?;
    let array = if data.is_array() {
        &data
    } else {
        &data["modList"]
    };
    let mut mods = Vec::new();
    for v in list(array)? {
        if game.is_some_and(|target| v["mcversion"].as_str() != Some(target)) {
            continue;
        }
        let key = identifier(&v["modid"])?;
        let mut m = Meta {
            name: text(&v["name"], &key),
            id: key,
            version: text(&v["version"], "?"),
            side: "unknown".into(),
            loader: "forge".into(),
            ..Meta::default()
        };
        if let Some(game) = v["mcversion"]
            .as_str()
            .filter(|g| !g.is_empty() && g.len() < 128)
        {
            push(&mut m, "minecraft".into(), game.into(), "required")?;
        }
        for field in ["requiredMods", "dependencies"] {
            for item in list(&v[field])? {
                let Some(raw) = item.as_str() else { continue };
                let (rule, target) = raw.split_once(':').unwrap_or(("", raw));
                let (dep, range) = target.split_once('@').unwrap_or((target, "*"));
                if dep == "*" || range.len() > 1024 {
                    continue;
                }
                let kind = if field == "requiredMods" || rule.starts_with("required") {
                    "required"
                } else {
                    // Legacy "after:" / "before:" are ordering hints. They
                    // are not the optional constraints of a modern mods.toml.
                    "ordering"
                };
                push(&mut m, id(dep)?, range.into(), kind)?;
            }
        }
        add(&mut mods, m)?;
    }
    Ok(mods)
}
