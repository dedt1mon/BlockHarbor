"""Reproduce the two in-memory R71 / R72.5 C1 handshakes with actual sources.

Pass the extracted R71 source directory. No launcher, Steam login or GUI needed.
Only the crate names of the legacy copies change to prevent a Cargo collision.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

qa = Path(__file__).resolve().parent
old = Path(sys.argv[1]).resolve(strict=True)
new = qa.parents[1]
assert "R71" in (old / "README.md").read_text().splitlines()[0]
with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    for project, version in ((old, "71"), (new, "727")):
        for lib in ("sync", "skin", "tunnel"):
            dest = root / version / lib
            shutil.copytree(project / lib / "src", dest / "src")
            spec = (project / lib / "Cargo.toml").read_text()
            if version == "71":
                spec = spec.replace(f'name = "bh-{lib}"', f'name = "old-{lib}"')
                for dep in ("sync", "skin"):
                    spec = spec.replace(f'bh-{dep}={{path=', f'bh-{dep}={{package="old-{dep}",path=')
            (dest / "Cargo.toml").write_text(spec)
    shutil.copyfile(new / "Cargo.lock", root / "Cargo.lock")
    shutil.copyfile(qa / "mixed.rs", root / "mixed.rs")
    (root / "Cargo.toml").write_text("""
[package]
name = "mixed"
version = "0.1.0"
edition = "2021"
publish = false
[[bin]]
name = "mixed"
path = "mixed.rs"
[workspace]
resolver = "3"
[profile.release]
opt-level = "s"
debug = false
strip = true
codegen-units = 8
[dependencies]
hex = "0.4"
old-tunnel = { path = "71/tunnel" }
old-sync = { path = "71/sync" }
old-skin = { path = "71/skin" }
bh-tunnel = { path = "727/tunnel" }
bh-sync = { path = "727/sync" }
bh-skin = { path = "727/skin" }
""")
    subprocess.run(["cargo", "run", "--release", "--offline", "--quiet", "-p", "mixed"], cwd=root, check=True)
