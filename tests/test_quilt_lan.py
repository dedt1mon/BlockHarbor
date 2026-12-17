"""Only the pinned Development 1.17 kit may switch away from e4steam."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import minecraft_launcher_lib as mc
from launcher import e4steam, game, lan_chat, product, quilt_lan, room_bridge, steam_lan


class QuiltLanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.root / "Мой мир"
        self.mods = self.instance / "mods"
        self.mods.mkdir(parents=True)
        self.cache = self.root / "cache"
        self.client = self.cache / "versions" / "1.17" / "1.17.jar"
        self.client.parent.mkdir(parents=True)
        self.client.write_bytes(b"client")
        meta = json.loads(lan_chat._CATALOG.read_bytes())
        meta["releases"]["1.17"]["sha1"] = hashlib.sha1(self.client.read_bytes()).hexdigest()
        fixture = self.root / "metadata.json"
        fixture.write_text(json.dumps(meta), encoding="utf-8")
        self.enterContext(patch.object(lan_chat, "_CATALOG", fixture))
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "a"*40)))
        self.enterContext(patch.object(steam_lan, "_platform", return_value=True))
        self.enterContext(patch.object(lan_chat, "_stage_overlay", return_value=False))
        self.enterContext(patch.object(game.threading.Thread, "start"))
        self.enterContext(patch.object(mc.natives, "extract_natives"))
        self.base = ["java", "-Xmx2048M", "org.quiltmc.loader.impl.launch.knot.KnotClient"]
        self.enterContext(patch.object(game, "_minecraft_command", return_value=self.base))
        self.pin = {"id":"quilt-loader-0.30.2-1.17", "version":"1.17", "loader":"quilt",
                    "loader_version":"0.30.2","cache":str(self.cache)}
        self.enterContext(patch.object(game, "_record", return_value=self.pin))
        self.proc = self.enterContext(patch.object(subprocess, "Popen", side_effect=lambda *a,**k:
                                                 SimpleNamespace(poll=lambda:0, wait=lambda timeout:0)))
        assets=[]
        self.files = {}
        for row in e4steam._plan("1.17","quilt"):
            data=row.role.encode()
            path=self.mods / row.filename
            self.files[row.role]=path
            path.write_bytes(data)
            assets.append(replace(row,size=len(data),digest=hashlib.new(row.algorithm,data).hexdigest()))
        self.enterContext(patch.object(e4steam,"_plan",return_value=tuple(assets)))
        self.enterContext(patch.object(e4steam,"_mod_info",return_value=(set(),"")))
        (self.mods / "Мой мод.jar").write_bytes(b"user mod")
        (self.mods / "old.jar.disabled").write_bytes(b"disabled")

    def test_quilt_custom_jar_and_fabric_api_are_kept_without_mutating_the_pack(self):
        (self.mods / room_bridge.FILENAME).write_bytes(room_bridge._BUNDLED.read_bytes())
        original={f.name:f.read_bytes() for f in self.mods.iterdir()}
        for version in ("0.29.2","0.30.2"):
            self.pin.update(loader_version=version, id="quilt-loader-"+version+"-1.17")
            child=game.launch_local(self.cache,self.instance,"Guest")
            cmd=self.proc.call_args.args[0]
            channel=child.blockharbor_lan
            self.assertTrue(channel.argument.endswith("=1.17+quilt"))
            self.assertEqual(cmd[1],channel.argument)
            self.assertEqual(cmd[4:],self.base[1:])
            self.assertTrue(cmd[2].startswith("-Dloader.modsDir="))
            self.assertEqual(list((self.instance / cmd[2].split("=",1)[1]).iterdir()),[])
            self.assertTrue(cmd[3].startswith("-Dloader.addMods=@"))
            sources=(self.instance / cmd[3].split("@",1)[1]).read_text("utf8").splitlines()
            self.assertEqual({self.instance / row for row in sources},
                             {self.mods/"Мой мод.jar", self.files["fabric-api"]})
            self.assertEqual({f.name:f.read_bytes() for f in self.mods.iterdir()},original)
            self.assertFalse(hasattr(child,"blockharbor_friend"))

    def test_fallback_never_loads_both_routes_or_enables_disabled_steam(self):
        for scope in ("disabled","unknown","custom","unverified","subfolder"):
            with self.subTest(scope=scope):
                self.pin["loader_version"]="0.30.2"
                self.client.write_bytes(b"client")
                self.files["core"].write_bytes(b"core")
                self.base[:]=["java", "-Xmx2048M", "org.quiltmc.loader.impl.launch.knot.KnotClient"]
                if scope=="disabled": self.files["core"].unlink()
                if scope=="unknown": self.pin["loader_version"]="0.17.0"
                if scope=="custom": self.base.insert(1,"-Dloader.modsDir=custom")
                if scope=="unverified": self.client.write_bytes(b"unexpected")
                if scope=="subfolder": (self.mods/"other").mkdir()
                child=game.launch_local(self.cache,self.instance,"Guest")
                self.assertEqual(self.proc.call_args.args[0],self.base)
                self.assertFalse(hasattr(child,"blockharbor_lan"))

    def test_route_is_scoped(self):
        self.assertTrue(steam_lan.quilt_bridge("1.17","quilt"))
        for loader, v in (("forge","1.20.1"),("quilt","1.17.1"),("fabric","1.17"),("vanilla","1.17")):
            self.assertFalse(steam_lan.quilt_bridge(v,loader))
        with patch.object(product,"_identity",product.make_identity("stable")):
            self.assertFalse(quilt_lan.supported("1.17","quilt"))
