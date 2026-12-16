import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from launcher import author_packs, pack_hub, modrinth
from launcher.store import Store


class PublisherPackTests(unittest.TestCase):
    def setUp(self):
        self.hub = pack_hub.PackHub(Store(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()))
        self.enterContext(patch.object(modrinth, "_get", side_effect=AssertionError("unexpected external API")))

    def search(self, **extra):
        return self.hub.search({"source": "github", **extra})

    def test_approved_releases_work_locally_and_keep_filters(self):
        results = self.search(loader="fabric", version="1.20.1", category="optimization")
        self.assertEqual({h["title"] for h in results["hits"]}, {"Adrenaline", "Additive"})
        self.assertEqual(self.search(q="SKYWARDMC Adrenaline")["total"], 1)
        self.assertFalse(self.search(loader="forge")["hits"])
        self.assertFalse(self.search(version="1.12.2")["hits"])
        self.assertFalse(self.search(category="magic")["hits"])
        self.assertFalse(self.search(offset=12)["hits"])
        for item in results["hits"]:
            self.assertNotIn("releases", item)
            with self.subTest(project=item["id"]):
                versions = self.hub.versions(item["id"], compact=True)
                self.assertEqual(len(versions["versions"]), 6)
                self.assertNotIn("url", json.dumps(versions))
                for row in versions["versions"]:
                    entry = author_packs.release(item["id"], row["id"])
                    self.assertTrue(entry["files"][0]["url"].startswith("https://github.com/skywardmc/"))

    def test_unlisted_and_mixed_ids_are_rejected_before_download(self):
        with patch.object(pack_hub, "download_verified") as fetch:
            for project, version in (("BHpackUnknown", "hZxFqCCB"), ("BHpackBYN9yKrV", "mdiNKcEK"),
                                     ("BHpackBYN9yKrV", "Unknown")):
                with self.assertRaises(ValueError):
                    self.hub.prepare_release(project, version)
            fetch.assert_not_called()

    def test_pins_cannot_point_to_other_repositories_or_arbitrary_urls(self):
        src = json.loads(Path(author_packs.__file__).with_suffix(".json").read_text("utf-8"))
        url = src["projects"][0]["releases"][0]["url"]
        for field, value in (("url", url + "?x=1"), ("url", url.replace("github.com", "github.com.invalid")),
                             ("url", url.replace("skywardmc", "other")), ("url", url.replace(".mrpack", ".exe")),
                             ("size", -1), ("sha512", "0" * 127)):
            changed = copy.deepcopy(src)
            changed["projects"][0]["releases"][0][field] = value
            with self.assertRaises(ValueError):
                author_packs._checked(changed)
