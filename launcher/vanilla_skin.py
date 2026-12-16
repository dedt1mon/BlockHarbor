"""Pin one local texture to one Vanilla or early Forge game process."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import tempfile
from uuid import UUID

from . import lifecycle, modfiles, product, skins

_CATALOG = json.loads(Path(__file__).with_name("vanilla_skin_catalog.json").read_bytes())
_AGENT = Path(__file__).resolve().parents[1] / "bundled/execution/blockharbor-vanilla-skin.jar"


@dataclass(frozen=True, repr=False)
class LocalSkin:
    pixels: bytes
    model: str


LEGACY_FORGE = frozenset({"1.5.2", "1.6.1", "1.6.2", "1.6.4", "1.7.2", "1.7.10"})


def supported(version, loader):
    return (product.game_features_enabled() and isinstance(version, str)
            and version in _CATALOG["releases"]
            and (loader == "vanilla" or (loader == "forge" and version in LEGACY_FORGE)))


def capture(image, model):
    # Hold immutable bytes, not a path a later profile edit might replace.
    from . import skin_sync
    return LocalSkin(skin_sync._texture(image, model), model)


def legacy_model(version):
    return tuple(map(int, version.split("."))) < (1, 8)


def legacy_texture(pixels, model):
    return skins._encode_png(skins.skin_arms.prepare(
        skins._load_skin(pixels), model, source_model=model, legacy=True))


def _cache_texture(cache, version, pixels, model="classic"):
    # 1.7.x only understands a classic 64x32 texture. Newer versions render
    # independent limbs. The key is private to the image, not a global Steve.
    if version.startswith("1.7."):
        pixels = legacy_texture(pixels, model)
    key = hashlib.sha256(b"BlockHarbor/VanillaSkin/1\0" + pixels).hexdigest()
    legacy = tuple(map(int, version.split("."))) < (1, 13)
    # Guava's hashUnencodedChars hashes a little-endian UTF-16 char sequence.
    slot = key if legacy else hashlib.sha1(key.encode("utf-16le"), usedforsecurity=False).hexdigest()
    dest = cache / "assets" / "skins" / slot[:2] / slot
    if dest.resolve() != dest:
        raise skins.SkinError("Папка скинов перенаправлена.")
    if not dest.exists():
        with lifecycle.guard():
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".bhskin-") as stage:
                path = Path(stage) / "image"
                path.write_bytes(pixels)
                try:
                    modfiles.publish_new(path, dest)
                except FileExistsError:
                    pass  # A simultaneous launch may have published the same PNG.
    if not skins._same_texture(cache, dest, pixels):
        raise skins.SkinError("Кэш скина повреждён.")
    return key


def _check_natives(instance, natives):
    if (natives.parent != instance / ".blockharbor-natives" or natives.resolve() != natives
            or not natives.name.startswith("launch-") or not natives.name.isascii()):
        raise skins.SkinError("Папка игрового окна перенаправлена.")


def argument(cache, instance, natives, version, player_id, selected, *, loader="vanilla"):
    """Build a local JVM argument. The working directory is the game instance."""
    if not supported(version, loader) or not isinstance(selected, LocalSkin):
        return None
    skins._check_model(selected.model)
    _check_natives(instance, natives)
    if not selected.pixels:
        # An all-zero key marks a receive-only local session.
        key = "0" * 64
    elif tuple(map(int, version.split("."))) < (1, 7, 6):
        # Per-name clients predate the asset hash cache and the slim model.
        # Store only this run's immutable torso and limbs beside its agent.
        png = legacy_texture(selected.pixels, selected.model)
        key = hashlib.sha256(png).hexdigest()
        with lifecycle.guard(), (natives / "bh-skin.png").open("xb") as output:
            output.write(png)
    else:
        key = _cache_texture(cache, version, selected.pixels, selected.model)
    target = _CATALOG["releases"][version]
    model = "classic" if legacy_model(version) else selected.model
    args = ":".join((str(UUID(player_id)), model, key, target["class"], target["sha256"]))
    if loader == "forge":
        args += ":forge"
    return agent_argument(instance, natives, "bh-skin.jar", args)


def agent_argument(instance, natives, filename, args):
    """Install only an integrity-checked agent in this process's native directory."""
    if filename not in ("bh-skin.jar", "bh-retro.jar"):
        raise ValueError("Unknown skin agent")
    _check_natives(instance, natives)
    if (_AGENT.resolve() != _AGENT or not _AGENT.is_file()
            or _AGENT.stat().st_size != _CATALOG["size"]):
        raise skins.SkinError("Адаптер скина недоступен.")
    raw = _AGENT.read_bytes()
    if hashlib.sha256(raw).hexdigest() != _CATALOG["sha256"]:
        raise skins.SkinError("Адаптер скина повреждён.")
    # Relative ASCII paths also handle Cyrillic account names on Windows.
    path = natives / filename
    with lifecycle.guard(), path.open("xb") as stream:
        stream.write(raw)
    return "-javaagent:" + str(path.relative_to(instance)) + "=" + args
