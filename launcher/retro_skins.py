"""Per-run skin handoff for the pinned Retro E4Steam transport.

These Forge and Fabric releases own their Steam connections and therefore never start
SteamLanLink. Use the existing optional addon lane only. The game requests
one frame for each admitted bridge, without receiving store access or keys.
"""
import os
import re
import sqlite3
from uuid import UUID

from . import e4steam, lan_skins, product, skins, vanilla_skin


_MESSAGE = re.compile(r"(ask|in)-([0-9a-f]{32})-([0-9a-f]{32})")


class Exchange:
    def __init__(self, receiver):
        self.receiver = receiver
        self.allow_exchange = None
        self.mail = receiver.run / "bh-retro"
        self.mail.mkdir()

    def poll(self):
        if self.allow_exchange is None:
            return
        try:
            if self.mail.resolve() != self.mail:
                return
            with os.scandir(self.mail) as inbox:
                for index, entry in enumerate(inbox):
                    if index >= 4 * lan_skins.MAX_PLAYERS:
                        break
                    match = _MESSAGE.fullmatch(entry.name)
                    if match and entry.is_file(follow_symlinks=False):
                        self._handle(self.mail / entry.name, *match.groups())
        except (OSError, RuntimeError, ValueError, TypeError, sqlite3.Error):
            pass  # Neither a full disk nor a locked profile may interrupt the game.

    def _handle(self, path, kind, peer, ticket):
        # Both IDs are generated locally by the agent. Only the fixed-length
        # RGBA frame is remote. Never accept paths, URLs or PNGs from a bridge.
        identity = UUID(hex=peer)
        if identity.version != 3 or path.resolve() != path:
            return
        try:
            if self.allow_exchange() is not True:
                return
            if kind == "ask":
                response = self.mail / ("out-" + peer + "-" + ticket)
                if not response.exists() and not response.is_symlink() and path.stat().st_size == 0:
                    skins._write_inside(self.mail, response, self.receiver.outgoing)
            elif path.stat().st_size in (17, 17 + lan_skins.CANVAS):
                with path.open("rb") as source:
                    frame = source.read(18 + lan_skins.CANVAS)
                self.receiver.receive(identity, frame)
        finally:
            path.unlink(missing_ok=True)


def prepare(cache, instance, run, version, loader, username, selected, *, revision=None):
    if loader not in ("forge", "fabric") or not product.game_features_enabled():
        return None
    info = e4steam.release_info(version, loader)
    if info["family"] != "retro" or info["coreVersion"] != "0.3.2":
        return None
    # Never attach to an arbitrary user mod, renamed fork, or disabled JAR.
    core = next(a for a in e4steam._plan(version, loader) if a.role == "core")
    if revision is not None and revision.mod_inputs:
        from . import execution_mods, execution_revision
        mods = revision.directory / execution_revision.INPUTS / execution_mods.DIRECTORY
    else:
        mods = e4steam._mods_folder(instance)
    if mods.resolve() != mods or not e4steam._verified(mods / core.filename, core):
        return None
    receiver = lan_skins.prepare(cache, instance, run, version, loader, username, selected)
    if receiver is None:
        return None
    exchange = Exchange(receiver)
    exchange.argument = vanilla_skin.agent_argument(instance, run, "bh-retro.jar", "retro")
    return exchange
