import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import minecraft_launcher_lib as mc

from launcher import aliases, csl_26, game, prism, product


class OverlayTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / "Сборка 26.4"
        mods = self.folder / "mods"
        mods.mkdir(parents=True)
        self.mod = mods / "renamed.jar"
        self.mod.write_bytes(b"fixture")
        self.profile = self.enterContext(patch.object(product, "profile",
            return_value=product.get_profile("development")))

    def fixture(self):
        self.enterContext(patch.object(aliases, "skin_release", return_value=aliases.ModRelease(
            "CustomSkinLoader", frozenset(), "", 7, hashlib.sha512(b"fixture").hexdigest())))

    def test_overlay_exact_development_target(self):
        for loader in ("forge", "neoforge", "fabric"):
            release = aliases.skin_release("26.4", loader)
            self.assertEqual(release.filename, "CustomSkinLoader_Universal-15.1.jar")
            self.assertEqual(release, aliases.skin_release("26.3", loader))
            self.assertFalse(csl_26.required(self.folder, "26.4", loader))
        for loader in ("quilt", "vanilla", "cleanroom", "bta"):
            self.assertIsNone(aliases.skin_release("26.4", loader))
        self.fixture()
        for version in ("26.3", "26.4-rc-1", "26.5", "a1.2"):
            self.assertFalse(csl_26.required(self.folder, version, "forge"))
        self.assertTrue(csl_26.required(self.folder, "26.4", "forge"))
        self.mod.write_bytes(b"changed")
        self.assertFalse(csl_26.required(self.folder, "26.4", "forge"))
        self.mod.write_bytes(b"fixture")
        self.mod.rename(self.mod.with_suffix(".jar.disabled"))
        self.assertFalse(csl_26.required(self.folder, "26.4", "forge"))
        self.profile.return_value = product.get_profile("stable")
        self.assertFalse(csl_26.supported("26.4", "forge"))

    def test_prism_wrapper_does_not_change_prior_profile(self):
        self.fixture()
        data = self.root / "Профили Prism #2"
        with patch.object(prism, "_components", return_value=[]):
            def wrapper():
                return data / "instances" / prism._instance(data, self.folder, "Игра", "26.4", "fabric", 3072)
            profile = wrapper()
            self.assertEqual(profile, wrapper())
            agent = profile / csl_26.FILENAME
            self.assertEqual(csl_26.verify(agent), csl_26.verify(csl_26._AGENT))
            config = (profile / "instance.cfg").read_text("utf-8")
            self.assertIn('OverrideJavaArgs=true\nJvmArgs=', config)
            value = config.split("JvmArgs=")[1].strip()
            self.assertIn(r"\#", value)
            parsed = value.replace(r"\#", "#").replace('\\"', '"')[1:-1]
            self.assertEqual(parsed, '"-javaagent:' + agent.as_posix() + '=26.4"')
            agent.write_bytes(b"unverified")
            with self.assertRaises(ValueError):
                wrapper()
            self.mod.unlink()
            other = wrapper()
            self.assertNotEqual(profile, other)
            self.assertNotIn("JvmArgs", (other / "instance.cfg").read_text("utf-8"))
            self.assertFalse((other / csl_26.FILENAME).exists())

    def test_direct_argument_is_isolated_and_does_not_rewrite_mod(self):
        self.fixture()
        cache = self.root / "cache"
        record = {"id": "26.4", "version": "26.4", "loader": "neoforge", "cache": str(cache)}
        with (patch.object(game, "_record", return_value=record), patch.object(mc.natives, "extract_natives"),
              patch.object(game, "_minecraft_command", return_value=["java", "-Xmx2G", "test.Game"]),
              patch.object(subprocess, "Popen") as launch):
            # An exited mock JVM allows the cleanup thread to remove its directory
            # immediately. Verify the exact JAR while it is handed to the JVM.
            def verify_before_spawn(command, **kwargs):
                arg = command[1]
                self.assertTrue(arg.startswith("-javaagent:.blockharbor-natives") and arg.endswith("=26.4"))
                agent = self.folder / arg.removeprefix("-javaagent:").removesuffix("=26.4")
                self.assertEqual(csl_26.verify(agent), csl_26.verify(csl_26._AGENT))
                return launch.return_value

            launch.side_effect = verify_before_spawn
            game.launch_local(cache, self.folder, "Steve")
            launch.assert_called_once()
            launch.side_effect = None
            self.assertEqual(self.mod.read_bytes(), b"fixture")
            self.mod.unlink()
            game.launch_local(cache, self.folder, "Alex")
            self.assertEqual(launch.call_args.args[0], ["java", "-Xmx2G", "test.Game"])

    def test_no_unpinned_or_redirected_agent(self):
        with patch.object(csl_26, "_AGENT", self.mod):
            with self.assertRaises(ValueError):
                csl_26.stage(self.root)
        with self.assertRaises(ValueError):
            csl_26.prism_options(self.root / 'bad"=profile')
        with self.assertRaises(ValueError):
            csl_26.argument(self.folder, self.root)
