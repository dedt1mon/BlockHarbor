import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from launcher import aliases, builtin_pack, e4steam, game_wardrobe, product, skin_components
from tools.build_builtin_pack import pins, write


class BuiltinPackTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(root).resolve()
        self.pack = self.root / 'test.bin'
        self.enterContext(patch.object(product, "_identity", product.make_identity("development", "1" * 40)))
        self.enterContext(patch.object(builtin_pack, "PACK", self.pack))
        self.records = []
        for i, alg in enumerate(("sha256", "sha512")):
            file = self.root / f"{i}.jar"
            with zipfile.ZipFile(file, "w", zipfile.ZIP_STORED) as z:
                z.writestr("main.class", bytes([i]) * 512)
                z.writestr("common", bytes(range(256)) * 32)
            self.records.append((file, file.stat().st_size, hashlib.new(alg, file.read_bytes()).hexdigest(), alg))
        write(self.records, self.pack)

    def test_each_original_restored_exactly_without_network(self):
        self.assertLess(self.pack.stat().st_size, sum(size for _, size, *_ in self.records))
        core, size, digest, alg = self.records[0]
        asset = e4steam.Asset("core", core.name, size, alg, digest, ())
        with patch.object(e4steam, "urlopen", side_effect=AssertionError):
            self.assertEqual(e4steam._obtain(asset, self.root / "cache", lambda _: None).read_bytes(), core.read_bytes())
        csl, size, digest, alg = self.records[1]
        skin = aliases.ModRelease("CustomSkinLoader", frozenset(), "https://invalid.test/csl.jar", size, digest)
        with patch.object(aliases, "urlopen", side_effect=AssertionError):
            self.assertEqual(aliases._download(skin), csl.read_bytes())
        with patch.object(product, "_identity", product.make_identity("stable")):
            self.assertIsNone(builtin_pack.lookup(size, digest, alg))

    def test_bad_index_truncation_hash_or_wrong_source_are_never_accepted(self):
        file, size, digest, alg = self.records[0]
        self.assertIsNone(builtin_pack.lookup(size - 1, digest, alg))
        original = self.pack.read_bytes()
        for damaged in (b"", original[:8], original[:128], original[:12] + b"*" * 45 + original[57:],
                        original[:500] + bytes([original[500] ^ 1]) + original[501:]):
            self.pack.write_bytes(damaged)
            self.assertIsNone(builtin_pack.lookup(size, digest, alg))
        file.write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            write(self.records, self.root / 'untrusted.bin')

    def test_every_wardrobe_architectury_dependency_is_pinned_once_but_not_quick_skin(self):
        packed = [digest for _, _, digest, algo in pins() if algo == "sha512"]
        for pair in skin_components.CATALOG["quickskin"]:
            loader, version = pair.split("/")
            with self.subTest(pair=pair):
                assets, _ = game_wardrobe._quickskin_assets(version, loader)
                arch, = (a for a in assets if "architectury" in a.mod_ids)
                self.assertEqual(packed.count(arch.sha512), 1)
                self.assertNotIn(game_wardrobe.quickskin_release(version, loader).sha512, packed)

    def test_architectury_works_offline_but_cannot_bypass_transaction_or_integrity(self):
        file, size, digest, _ = self.records[1]
        asset = aliases.ModRelease("Architectury API", frozenset({"architectury"}),
                                   "https://cdn.modrinth.com/data/test/version/mod.jar", size, digest)
        with patch.object(aliases, "urlopen", side_effect=AssertionError("unexpected network")):
            self.assertEqual(aliases._download(asset), file.read_bytes())
            token = aliases._prepared.set({})
            try:
                with self.assertRaisesRegex(ValueError, "Состав сборки изменился"):
                    aliases._download(asset)
            finally:
                aliases._prepared.reset(token)
        self.pack.write_bytes(b"broken pack")
        with patch.object(aliases, "urlopen", side_effect=OSError("offline")):
            with self.assertRaisesRegex(ValueError, "Не удалось скачать Architectury API"):
                aliases._download(asset)
