"""Dual-format backports can ship an unused modern descriptor beside mcmod.info."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from launcher import compatibility
from launcher.build_care import BuildCare
from launcher.store import Store


class BackportMetadataTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = Store(root)
        self.pid = self.store.create("Архив", "1.12.2", "forge")
        self.jar = self.store.content_folder(self.pid, "mods") / "renamed.jar"

    def write(self, *mods):
        with ZipFile(self.jar, "w") as z:
            z.writestr("META-INF/mods.toml", """modLoader="javafml"
[[mods]]
modId="entityculling"
version="1.6.3"
[[dependencies.entityculling]]
modId="minecraft"
mandatory=true
versionRange="[1.17.1,)"
side="CLIENT"
""")
            if mods:
                z.writestr("mcmod.info", json.dumps(mods))

    def check(self, version, loader="forge"):
        return compatibility.local_report({"loader": loader, "version": version}, {}, {self.jar.name: self.jar},
                                          strict_versions=True)

    def test_cache_and_inventory_obey_the_target_not_the_filename(self):
        self.write(dict(modid="entityculling", mcversion="1.12.2", name="Backport", version="1.6.3"))
        for version in ("1.16.5", "1.12.2", "1.16.5", "1.12.2"):
            self.assertEqual(bool(self.check(version)["conflicts"]), version == "1.16.5")
        self.assertFalse(compatibility.instance_report(self.store, self.pid, refresh=True)["findings"])
        item = BuildCare(self.store).inventory(self.pid)["mods"][0]
        self.assertEqual(item["title"], "Backport")
        self.assertEqual(item["requires"], [])

    def test_still_checks_legacy_dependencies_and_reports_modern_incompatibility(self):
        self.write(dict(modid="backport", mcversion="1.12.2", useDependencyInformation=True,
                        requiredMods=["example@[2.0,)"]))
        self.assertEqual(self.check("1.12.2")["required"][0]["id"], "example")
        for version, loader in (("1.12.1", "forge"), ("1.12.2", "neoforge"), ("1.16.5", "forge")):
            self.assertTrue(self.check(version, loader)["conflicts"])

    def test_empty_malformed_or_unrelated_metadata_cannot_hide_rules(self):
        for records in ([], [{}], [{"modid": "bad id", "mcversion": "1.12.2"}],
                        [{"modid": "other", "mcversion": "1.7.10"}]):
            self.write(*records)
            self.assertTrue(self.check("1.12.2")["conflicts"])
