"""The Development launcher must leave modern e4steam joins to the installed mod."""
from dataclasses import replace
import hashlib
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import minecraft_launcher_lib as mc

from launcher import e4steam, friend_adapter, game, product, steam_lan


class ModernSteamRecovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.root / "instance"
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.mods = self.instance / "mods"
        self.mods.mkdir(parents=True)
        identity = product.make_identity("development", "a" * 40)
        self.enterContext(patch.object(product, "_identity", identity))
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))

    def test_local_and_microsoft_launch_do_not_intercept_native_steam_joins(self):
        # An older launch can have left a staged agent in its own directory.
        previous = self.instance / ".blockharbor-natives" / "launch-previous" / "bh-friend.jar"
        previous.parent.mkdir(parents=True)
        previous.write_bytes(b"old launch")
        command = ["java", "-Xmx2048M", "net.minecraft.client.main.Main"]
        self.enterContext(patch.object(mc.natives, "extract_natives"))
        self.enterContext(patch.object(game, "_minecraft_command", return_value=command))
        self.enterContext(patch.object(friend_adapter, "prepare",
                                      side_effect=AssertionError("Unexpected mod-sync handshake")))
        self.enterContext(patch.object(game.threading.Thread, "start"))  # No cleanup thread for a mock JVM.
        proc = SimpleNamespace(poll=lambda: 0, wait=lambda timeout: 0)
        start = self.enterContext(patch.object(subprocess, "Popen", return_value=proc))
        for loader, version in (("forge", "1.20.1"), ("fabric", "1.20.1"),
                                ("neoforge", "1.21.1"), ("quilt", "1.20.1")):
            self.assertEqual(e4steam.release_info(version, loader)["coreVersion"], "0.3.8")
            self.assertFalse(steam_lan.eligible(version, loader))
            record = dict(id=loader + "-" + version, version=version, loader=loader, cache=str(self.cache))
            for mode in ("local", "direct"):
                with self.subTest(loader=loader, version=version, mode=mode), patch.object(
                        game, "_record", return_value=record):
                    start.reset_mock()
                    if mode == "local":
                        child = game.launch_local(self.cache, self.instance, "Guest")
                    else:
                        session = dict(name="Guest", id="b" * 32, access_token="fixture")
                        child = game.launch(self.cache, self.instance, session)
                    start.assert_called_once()
                    self.assertEqual(start.call_args.args[0], command)
                    env = start.call_args.kwargs.get("env") or {}
                    self.assertFalse(any(k.upper().startswith("BH_SYNC_") for k in env))
                    self.assertFalse(hasattr(child, "blockharbor_friend"))
                    self.assertFalse(hasattr(child, "blockharbor_lan"))
        self.assertEqual(list(self.instance.rglob("bh-friend.jar")), [previous])

    def test_reuse_existing_e4steam_set_without_download_or_replacement(self):
        # Keep the actual catalog selection and fingerprint checks, using tiny fixture bytes.
        assets, paths = [], []
        for asset in e4steam._plan("1.20.1", "forge"):
            payload = asset.role.encode("ascii")
            path = self.mods / asset.filename
            path.write_bytes(payload)
            paths.append(path)
            assets.append(replace(asset, size=len(payload), digest=hashlib.new(asset.algorithm, payload).hexdigest()))
        self.assertIn("core", {asset.role for asset in assets})
        with patch.object(e4steam, "_plan", return_value=tuple(assets)), \
                patch.object(e4steam, "_mod_info", return_value=(set(), "")), \
                patch.object(e4steam, "_obtain", side_effect=AssertionError("Unexpected download")):
            self.assertEqual(e4steam.ensure_if_supported(self.instance, "1.20.1", "forge"), paths)
            self.assertTrue(e4steam.installed(self.instance, "1.20.1", "forge"))
        self.assertEqual(set(self.mods.iterdir()), set(paths))
