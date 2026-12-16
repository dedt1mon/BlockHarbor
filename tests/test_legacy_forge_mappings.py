import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from launcher import legacy_forge as forge, lifecycle, modfiles, preparation, product


class ForgeMappingsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.instance = self.root / "Моя сборка"
        self.target = self.instance / "lib" / "deobfuscation_data_1.5.2.zip"
        self.profile = self.enterContext(patch.object(product, "profile", return_value=product.get_profile("development")))
        self.receive = self.enterContext(patch.object(preparation, "_receive"))
        self.data = b"synthetic test mappings"
        self.enterContext(patch.multiple(forge, _MAPPING_SIZE=len(self.data),
            _MAPPING_SHA1=hashlib.sha1(self.data, usedforsecurity=False).hexdigest(),
            _MAPPING_SHA256=hashlib.sha256(self.data).hexdigest()))

    def prepare(self, version="1.5.2", loader="forge"):
        forge.prepare_mappings(self.instance, version, loader, lambda _: None)

    def test_development_152_forge_only(self):
        self.prepare(loader="vanilla")
        self.prepare(version="1.6.1")
        self.profile.return_value = product.get_profile("stable")
        self.prepare()
        self.receive.assert_not_called()
        self.assertFalse(self.instance.exists())

    def test_secondary_mirror_and_offline_reuse(self):
        def receive(url, output, limit, *, quick_catalog):
            self.assertEqual(limit, len(self.data))
            self.assertTrue(quick_catalog)
            if url.startswith("https://files.prismlauncher.org/"):
                raise TimeoutError
            self.assertEqual(url, "https://files.multimc.org/fmllibs/" + self.target.name)
            output.write(self.data)

        self.receive.side_effect = receive
        self.prepare()
        self.prepare()
        self.assertEqual(self.receive.call_count, 2)
        self.assertEqual(self.target.read_bytes(), self.data)

    def test_both_digests_required_and_cancel_does_not_retry(self):
        self.receive.side_effect = lambda _, output, *a, **kw: output.write(self.data)
        for key, length in (("_MAPPING_SHA1", 40), ("_MAPPING_SHA256", 64)):
            with patch.object(forge, key, "0" * length), self.assertRaises(preparation.DownloadError):
                self.prepare()
        self.receive.reset_mock()
        self.receive.side_effect = lifecycle.OperationCancelled()
        with self.assertRaises(lifecycle.OperationCancelled):
            self.prepare()
        self.receive.assert_called_once()
        self.assertEqual(list(self.instance.iterdir()), [])

    def test_existing_or_concurrent_user_file_is_never_replaced(self):
        def concurrent_write(_, target):
            target.write_bytes(b"user file")
            raise FileExistsError

        self.receive.side_effect = lambda _, output, *a, **kw: output.write(self.data)
        with patch.object(modfiles, "publish_new", concurrent_write), self.assertRaises(ValueError):
            self.prepare()
        with self.assertRaises(ValueError):
            self.prepare()
        self.receive.assert_called_once()
        self.assertEqual(self.target.read_bytes(), b"user file")

    def test_redirected_lib_cannot_publish_outside_instance(self):
        self.instance.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        try:
            self.target.parent.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ValueError):
            self.prepare()
        self.receive.assert_not_called()
        self.assertEqual(list(outside.iterdir()), [])
