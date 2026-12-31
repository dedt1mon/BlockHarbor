//! Pack local assets in HTML order. The optional build-time compressor
//! never runs in the application. Keep the original CSP and script scopes.
use std::{
    collections::BTreeSet,
    fs,
    io::Write,
    path::Path,
    process::{Command, Stdio},
};

fn compact(input: String, loader: &str) -> String {
    let Some(tool) = std::env::var_os("BH_ESBUILD") else {
        return input;
    };
    assert!(
        Path::new(&tool).is_absolute(),
        "BH_ESBUILD must be an absolute path"
    );
    let version = Command::new(&tool)
        .arg("--version")
        .output()
        .expect("run BH_ESBUILD");
    assert!(
        version.status.success() && String::from_utf8_lossy(&version.stdout).trim() == "0.25.10",
        "Expected esbuild 0.25.10"
    );
    // Classic scripts share globals with later controllers. Do not bundle
    // or change module format. CSS must preserve the exact cascade.
    let option = if loader == "css" {
        "--minify-whitespace"
    } else {
        "--minify"
    };
    let mut child = Command::new(tool)
        .arg(format!("--loader={loader}"))
        .args([
            option,
            "--target=chrome110",
            "--charset=utf8",
            "--legal-comments=inline",
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("start esbuild");
    let feed = child.stdin.take().unwrap().write_all(input.as_bytes());
    let output = child.wait_with_output().expect("esbuild did not finish");
    feed.expect("esbuild input");
    assert!(
        output.status.success() && !output.stdout.is_empty(),
        "esbuild failed for {loader}"
    );
    String::from_utf8(output.stdout).expect("compressed UTF-8 asset")
}

/// Keep stable navigation targets in the document, but construct their
/// descendants together with the code that uses them. The input here
/// consists exclusively of static HTML checked into this repository.
fn split_panels(html: &mut String, tools: &mut String) {
    let mut mount = String::from("\"use strict\";\n");
    for id in ["mods", "visual", "maps", "worlds"] {
        let tag = format!("      <section id=\"{id}\" ");
        let at = html.find(&tag).expect("Missing build panel");
        let start = at + html[at..].find('>').unwrap() + 1;
        assert!(html[at..start].ends_with(" hidden>"));
        let end = start
            + html[start..]
                .find("\n      </section>")
                .expect("Unclosed build panel");
        let body = &html[start..end];
        assert!(!body.contains("<script") && !body.contains("\n      <section id="));
        // Rust debug escaping produces a quoted JS string, including for
        // newlines, backslashes, double quotes and Unicode separators.
        mount.push_str(&format!(
            "document.getElementById({id:?}).innerHTML={body:?};\n"
        ));
        html.replace_range(start..end, "");
    }
    mount.push_str("ensurePanel(\"modPlan\");\nmountStaticIcons();\nClassic.setupActions();\n");
    tools.insert_str(0, &mount);
}

// The other views need synchronous access on the first click (including
// while the WebView is hidden). Keep their inert markup in a lazily parsed
// function in the main script. Only a fixed set of literal, trusted source
// fragments is permitted. There is no template substitution at runtime.
fn split_secondary(html: &mut String, js: &mut String) {
    let mut code = String::from("\n;function mountSecondary(id) {\n  switch (id) {\n");
    for (id, tag, indent) in [
        ("packCatalog", "div", 8),
        ("packPlan", "dialog", 4),
        ("mediaAlbum", "section", 6),
        ("diagnostics", "section", 6),
        ("modPlan", "dialog", 4),
    ] {
        let pad = " ".repeat(indent);
        let anchor = format!("{pad}<{tag} id=\"{id}\"");
        let at = html.find(&anchor).expect("Missing secondary panel");
        let start = at + html[at..].find('>').unwrap() + 1;
        let end = start
            + html[start..]
                .find(&format!("\n{pad}</{tag}>"))
                .expect("Missing closing tag");
        let body = &html[start..end];
        assert!(!body.contains("<script") && !body.contains("<style") && !body.is_empty());
        code.push_str(&format!("case {id:?}: return {body:?};\n"));
        html.replace_range(start..end, "");
    }
    code.push_str("default:throw new Error('Unknown panel');}}\n");
    js.push_str(&code);
}

pub fn pack(src: &Path, out: &Path) {
    let source = fs::read_to_string(src.join("index.html")).unwrap();
    let mut html = String::new();
    let mut css = String::new();
    let mut js = String::new();
    let mut tools = String::new();
    let mut translation_base = String::new();
    // The create dialog is interactive on the first frame. Keep the lazy
    // editor snapshot function in its entry script even when the add-on
    // modules and native catalog are both still in flight.
    const TOOLS: [&str; 7] = [
        "sync.js",
        "updates.js",
        "mods.js",
        "curse.js",
        "maps.js",
        "worlds.js",
        "visual.js",
    ];
    let mut included = BTreeSet::new();
    for line in source.lines() {
        let tag = line.trim();
        let stylesheet = tag
            .strip_prefix("<link rel=\"stylesheet\" href=\"")
            .and_then(|v| v.strip_suffix("\">"));
        let script = tag
            .strip_prefix("<script defer src=\"")
            .and_then(|v| v.strip_suffix("\"></script>"));
        let Some(name) = stylesheet.or(script) else {
            html.push_str(line);
            html.push('\n');
            continue;
        };
        assert!(name
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'-' | b'_')));
        assert!(included.insert(name), "Repeated UI asset {name}");
        let contents = fs::read_to_string(src.join(name)).unwrap();
        if script.is_some() {
            assert!(name.ends_with(".js"));
            if TOOLS.contains(&name) {
                if !tools.is_empty() {
                    tools.push_str("\n;\n");
                }
                tools.push_str(&contents);
                continue;
            }
            if js.is_empty() {
                html.push_str(
                    "    <script defer blocking=\"render\" fetchpriority=\"high\" src=\"launcher.js\"></script>\n",
                );
            } else {
                js.push_str("\n;\n");
            }
            if name == "languages-data.js" {
                // The default captions are in the HTML and controllers.
                // Only non-default translations need the reverse lookup.
                let at = contents
                    .find("function sourceLabels() {")
                    .expect("source labels");
                js.push_str(&contents[..at]);
                translation_base.push_str(&contents[at..]);
            } else {
                js.push_str(&contents);
            }
        } else {
            assert!(name.ends_with(".css"));
            if css.is_empty() {
                html.push_str(
                    "    <link rel=\"stylesheet\" fetchpriority=\"high\" href=\"launcher.css\">\n",
                );
            }
            css.push_str(&contents);
            css.push('\n');
        }
    }
    assert!(TOOLS.iter().all(|name| included.contains(*name)));
    assert!(js.contains("function bundledEditorPreview("));
    assert!(!js.is_empty() && !css.is_empty() && !tools.is_empty());
    html = html.replacen("data-native-host", "data-native-host data-split-tools", 1);
    split_panels(&mut html, &mut tools);
    split_secondary(&mut html, &mut js);
    fs::create_dir_all(out).unwrap();
    for season in ["winter", "spring", "summer", "autumn"] {
        for name in [
            format!("harbor-{season}.png"),
            format!("opening-harbor-{season}.png"),
        ] {
            let bytes = fs::read(src.join(&name)).unwrap();
            assert_eq!(&bytes[..8], b"\x89PNG\r\n\x1a\n");
            let path = out.join(name);
            if fs::read(&path).ok().as_deref() != Some(bytes.as_slice()) {
                fs::write(path, bytes).unwrap();
            }
        }
    }
    // Each optional translation is a separate same-origin script. Keep the
    // allowlist strict and package every language even in offline builds.
    let languages = ["en", "de", "es", "fr", "pt-BR", "pl", "zh-Hans", "ja", "ar"]
        .map(|lang| format!("locale-{lang}.js"));
    for name in &languages {
        assert!(included.insert(name.as_str()), "Preloaded language {name}");
        let bytes = fs::read(src.join(name)).unwrap();
        let dest = out.join(name);
        if fs::read(&dest).ok().as_deref() != Some(bytes.as_slice()) {
            fs::write(dest, bytes).unwrap();
        }
    }
    for entry in fs::read_dir(src).unwrap() {
        let path = entry.unwrap().path();
        let name = path.file_name().unwrap().to_str().unwrap();
        if name.starts_with("map-")
            && name
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'-'))
        {
            let bytes = fs::read(&path).unwrap();
            assert!(bytes.len() <= 256 * 1024);
            let image = match path.extension().and_then(|ext| ext.to_str()) {
                Some("png") => bytes.starts_with(b"\x89PNG\r\n\x1a\n"),
                Some("gif") => bytes.starts_with(b"GIF89a") || bytes.starts_with(b"GIF87a"),
                Some("jpg") => bytes.starts_with(b"\xff\xd8\xff"),
                _ => false,
            };
            assert!(image, "Invalid packaged map thumbnail {name}");
            let dest = out.join(name);
            if fs::read(&dest).ok().as_deref() != Some(bytes.as_slice()) {
                fs::write(dest, bytes).unwrap();
            }
            continue;
        }
        assert!(
            name == "index.html"
                || included.contains(name)
                || (name.ends_with(".png") && out.join(name).is_file()),
            "Unbundled UI asset {name}"
        );
    }
    for (name, data) in [
        ("index.html", html),
        ("launcher.css", compact(css, "css")),
        ("launcher.js", compact(js, "js")),
        ("build-tools.js", tools),
        ("translation-base.js", translation_base),
    ] {
        let path = out.join(name);
        if fs::read(&path).ok().as_deref() != Some(data.as_bytes()) {
            fs::write(path, data).unwrap();
        }
    }
}
