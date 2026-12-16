"""Per-launch cosmetic exchange for an already admitted Minecraft LAN peer.

The only variable-size content is one 64x64 RGBA canvas. Never open a path,
a URL, a compressed texture or a game profile supplied by the other side.
"""
from __future__ import annotations

import hashlib
import json
import re
from uuid import UUID

from PIL import Image

from . import skins, vanilla_skin

NAME = re.compile(rb"[A-Za-z0-9_]{3,16}")
CANVAS = 64 * 64 * 4
# The stream header and tunnel tag are added by SteamLanLink.
MAX_PLAYERS = 32
_CSL_NAME = "BlockHarbor LAN "
_CSL_PATH = re.compile(r"BlockHarborLAN/launch-[A-Za-z0-9_-]+/(classic|slim)/skin-\{USERNAME\}\.png")


def _owned(item):
    return (isinstance(item, dict) and item.get("type") == "Legacy"
            and item.get("name") in (_CSL_NAME + "classic", _CSL_NAME + "slim")
            and _CSL_PATH.fullmatch(str(item.get("skin", ""))))


def _csl(instance, run, nickname):
    from . import skin_network
    config = instance / "CustomSkinLoader" / "CustomSkinLoader.json"
    if (not config.is_file() or config.resolve() != config or config.stat().st_size > 2 * 1024**2):
        return None
    record = json.loads(config.read_text("utf-8-sig"))
    if not isinstance(record, dict) or not isinstance(record.get("loadlist"), list):
        return None
    sources = [s for s in record["loadlist"] if not _owned(s)]
    # Only join a receiver already managed by this launcher and enabled by its policy.
    if not any(skin_network._managed_shared(s) for s in sources):
        return None
    own = [s for s in sources if skin_network._managed_local(s)
           and s["name"] == "BlockHarbor " + nickname.lower()]
    # Two per-process sources distinguish arm width even on older CSL builds.
    relative = "BlockHarborLAN/" + run.name
    destination = config.parent / relative
    if destination.resolve() != destination or destination.exists():
        raise ValueError("Unexpected LAN texture directory")
    local_sites = [{"name": _CSL_NAME + model, "type": "Legacy", "checkPNG": True,
                    "model": "default" if model == "classic" else "slim",
                    "skin": relative + "/" + model + "/skin-{USERNAME}.png"}
                   for model in ("classic", "slim")]
    record["loadlist"] = own + local_sites + [s for s in sources if s not in own]
    skins._write_inside(instance, config, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode())
    return destination


def _offline(name):
    return UUID(bytes=hashlib.md5(("OfflinePlayer:" + name).encode(), usedforsecurity=False).digest(), version=3)


class PeerSkins:
    def __init__(self, nickname, version, selected, cache, run, csl=None):
        self.owner = skins.validate_nickname(nickname)
        self.version = version
        self.run, self.cache, self.csl = run, cache, csl
        self.players = {}
        self.written = {}
        self.outgoing = self.owner.encode("ascii").ljust(16, b"\x00") + b"-"
        if selected and selected.pixels:
            raw = skins._load_skin(selected.pixels)
            if raw.size != (64, 64) or selected.model not in ("classic", "slim"):
                raise ValueError("Invalid local appearance")
            self.outgoing = self.outgoing[:16] + (b"S" if selected.model == "slim" else b"C") + raw.tobytes()

    def _forget(self, key):
        for path, digest in self.written.pop(key, ()):
            if (path.resolve() == path and path.is_file() and not path.is_symlink()
                    and path.stat().st_size <= 32768 and hashlib.sha256(path.read_bytes()).digest() == digest):
                path.unlink(missing_ok=True)
        self.players.pop(key, None)

    def receive(self, peer_id, frame):
        if type(frame) is not bytes or len(frame) not in (17, 17 + CANVAS):
            return False
        raw = frame[:16].rstrip(b"\0")
        if not NAME.fullmatch(raw):
            return False
        name = raw.decode("ascii")
        key = name.lower()
        mode = frame[16:17]
        if (key == self.owner.lower() or (key in self.players and self.players[key] != peer_id)
                or (key not in self.players and len(self.players) >= MAX_PLAYERS)):
            return False
        if len(frame) == 17:
            if mode != b"-":
                return False
            if key in self.players:
                self._forget(key)
            return True
        if mode not in (b"S", b"C"):
            return False
        model = "slim" if mode == b"S" else "classic"
        pixels = Image.frombytes("RGBA", (64, 64), frame[17:])
        pixels = skins.skin_arms.prepare(pixels, model)
        if self.run.resolve() != self.run or not self.run.is_dir():
            return False
        if key in self.players:
            self._forget(key)
        pending = []
        if self.csl is not None:
            path = self.csl / model / ("skin-" + name + ".png")
            if path.resolve() != path or path.exists() or path.is_symlink():
                return False
            pending.append((path, skins._encode_png(pixels)))
        else:
            stem = self.run / ("bh-peer-" + str(_offline(name)))
            if tuple(map(int, self.version.split("."))) < (1, 7, 6):
                png = vanilla_skin.legacy_texture(skins._encode_png(pixels), model)
                digest = hashlib.sha256(png).hexdigest()
                pending.append((stem.with_suffix(".png"), png))
            else:
                digest = vanilla_skin._cache_texture(self.cache, self.version, skins._encode_png(pixels), model)
            if vanilla_skin.legacy_model(self.version):
                model = "classic"
            pending.append((stem.with_suffix(".skin"), (model + ":" + digest).encode("ascii")))
            # Retro E4Steam assigns the joining guest a Steam-derived UUID.
            # A second, name-bound alias is needed only for pre-CSL Forge.
            if self.version == "1.7.10" and isinstance(peer_id, UUID) and peer_id.version == 3:
                alias = self.run / ("bh-retro-" + str(peer_id) + ".name")
                pending.append((alias, raw))
        self.written[key] = []
        for path, data in pending:
            if path.resolve() != path or path.exists() or path.is_symlink():
                self._forget(key)
                return False
            skins._write_inside(self.run.parent.parent if self.csl else self.run, path, data)
            self.written[key].append((path, hashlib.sha256(data).digest()))
        self.players[key] = peer_id
        return True

    def cleanup(self):
        if self.csl is None or self.csl.resolve() != self.csl:
            return
        for key in tuple(self.written):
            try:
                self._forget(key)
            except OSError:
                continue
        # Leave unrelated files alone even if they look like a player texture.
        for base in (self.csl / "classic", self.csl / "slim", self.csl):
            try:
                if base.resolve() == base and not base.is_symlink():
                    base.rmdir()
            except OSError:
                pass


def prepare(cache, instance, run, version, loader, username, selected):
    if (run.parent != instance / ".blockharbor-natives" or run.resolve() != run
            or not re.fullmatch("launch-[a-zA-Z0-9_-]+", run.name)):
        raise ValueError("Invalid skin launch directory")
    username = skins.validate_nickname(username)
    if vanilla_skin.supported(version, loader):
        return PeerSkins(username, version, selected, cache, run)
    # Never reconstruct outgoing pixels from a previous launch or a mod-owned file.
    csl = _csl(instance, run, username)
    if csl:
        return PeerSkins(username, version, selected, cache, run, csl)
