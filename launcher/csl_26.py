"""Adapt only the pinned CSL Universal 15.1 on Minecraft 26.4 in Development."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import lifecycle, product

_CATALOG = json.loads(Path(__file__).with_name("csl_26_catalog.json").read_bytes())
_AGENT = Path(__file__).resolve().parents[1] / "bundled/execution/blockharbor-csl-26.jar"
DIGEST = _CATALOG["sha256"]
FILENAME = "bh-csl.jar"


def supported(version, loader):
    return (version == "26.4" and loader in ("fabric", "forge", "neoforge")
            and product.game_features_enabled())


def required(instance, version, loader):
    if not supported(version, loader):
        return False
    from . import aliases, skin_components
    mods = instance / "mods"
    if not mods.is_dir() or not skin_components.ordinary(mods):
        return False
    asset = aliases.skin_release(version, loader)
    # Renaming the original jar is fine. Never activate for disabled, replaced
    # or unrelated jars. The Java agent also checks the exact loaded class.
    return bool(asset and any(
        path.suffix.lower() == ".jar" and skin_components.matches(path, asset)
        for path in mods.iterdir()
    ))


def verify(path):
    if (path.resolve() != path or not path.is_file()
            or path.stat().st_size != _CATALOG["size"]):
        raise ValueError("Адаптер скинов для 26.4 недоступен.")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != DIGEST:
        raise ValueError("Адаптер скинов для 26.4 повреждён.")
    return data


def stage(directory):
    raw = verify(_AGENT)
    path = directory / FILENAME
    if path.resolve() != path:
        raise ValueError("Папка адаптера скинов перенаправлена.")
    with lifecycle.guard(), path.open("xb") as stream:
        stream.write(raw)
    return path


def argument(instance, natives):
    if (natives.parent != instance / ".blockharbor-natives" or natives.resolve() != natives
            or not natives.name.startswith("launch-") or not natives.name.isascii()):
        raise ValueError("Папка игрового окна перенаправлена.")
    return "-javaagent:" + str(stage(natives).relative_to(instance)) + "=26.4"


def prism_options(destination):
    target = (destination / FILENAME).as_posix()
    if any(c in target for c in '"\r\n='):
        raise ValueError("Неподходящее имя папки профиля Prism.")
    # The legacy Prism reader first strips comments, then unescapes and
    # removes the outer quotes. Keep a second pair for its argument splitter.
    target = target.replace("#", r"\#")
    return f'OverrideJavaArgs=true\nJvmArgs="\\"-javaagent:{target}=26.4\\""\n'
