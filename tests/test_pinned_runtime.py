import hashlib
import io
import os
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from launcher import pinned_runtime

PLATFORM_ID = pinned_runtime.platform_id


def java_zip(extra=()):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, payload in [("release", 'JAVA_VERSION="25.0.5.1"\n'),
                              ("bin/java", "verified executable"), ("lib/modules", "verified module"), *extra]:
            info = zipfile.ZipInfo("jdk-fixture/" + name)
            info.external_attr = (0o100755 if name == "bin/java" else 0o100644) << 16
            archive.writestr(info, payload)
    return output.getvalue()


class PinnedRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.raw = java_zip()
        self.spec = {"id": "temurin-fixture", "version": "25.0.5.1", "major": 25,
                     "platforms": {"linux-x64": {"name": "java.zip", "url": "https://example.invalid/java.zip",
                                  "size": len(self.raw), "sha256": hashlib.sha256(self.raw).hexdigest(),
                                  "format": "zip", "root": "jdk-fixture"}}}
        self.calls = 0
        self.enterContext(patch.object(pinned_runtime, "platform_id", return_value="linux-x64"))

    def fetch(self, _artifact, destination):
        self.calls += 1
        destination.write_bytes(self.raw)

    def ensure(self):
        return pinned_runtime.ensure(self.root, self.spec, self.fetch)

    def test_exact_runtime_stays_available_offline(self):
        java = self.ensure()
        self.assertEqual(java.read_text(), "verified executable")
        self.assertEqual(self.ensure(), java)
        self.assertEqual(self.calls, 1)
        self.assertTrue(os.access(java, os.X_OK))

    def test_modified_same_size_executable_and_added_agent_are_repaired_from_archive(self):
        java = self.ensure()
        java.write_text("tampered executable")
        agent = java.parent.parent / "lib" / "unasked-agent.jar"
        agent.write_bytes(b"foreign bytecode")
        self.ensure()
        self.assertEqual(java.read_text(), "verified executable")
        self.assertFalse(agent.exists())
        self.assertEqual(self.calls, 1)

    def test_bad_archive_hash_never_publishes_java(self):
        self.spec["platforms"]["linux-x64"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Контрольная сумма"):
            self.ensure()
        self.assertFalse((self.root / "runtime-pinned/temurin-fixture/linux-x64").exists())

    def test_declared_java_version_must_match_archived_release_file(self):
        self.spec["version"] = "17.0.19"
        with self.assertRaisesRegex(ValueError, "Версия внутри"):
            self.ensure()
        self.assertFalse((self.root / "runtime-pinned/temurin-fixture/linux-x64").exists())

    def test_redirected_runtime_never_rewrites_another_directory(self):
        java = self.ensure()
        target = self.root / "external"
        target.mkdir()
        (target / "modules").write_bytes(b"protected")
        modules = java.parent.parent / "lib/modules"
        modules.unlink()
        modules.symlink_to(target / "modules")
        with self.assertRaisesRegex(ValueError, "перенаправлен"):
            self.ensure()
        self.assertEqual((target / "modules").read_bytes(), b"protected")

    def test_archive_traversal_is_rejected_even_with_a_matching_archive_digest(self):
        self.raw = java_zip((("../outside", "unsafe"),))
        self.spec["platforms"]["linux-x64"].update(size=len(self.raw), sha256=hashlib.sha256(self.raw).hexdigest())
        with self.assertRaises(ValueError):
            self.ensure()
        self.assertFalse((self.root / "outside").exists())

    def test_zip_symlinks_are_not_followed_or_materialized(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            link = zipfile.ZipInfo("jdk-fixture/lib/modules")
            link.external_attr = 0o120777 << 16
            archive.writestr(link, "../../outside")
        self.raw = output.getvalue()
        self.spec["platforms"]["linux-x64"].update(size=len(self.raw), sha256=hashlib.sha256(self.raw).hexdigest())
        with self.assertRaisesRegex(ValueError, "тип файла"):
            self.ensure()

    def test_authenticated_tar_legal_links_become_regular_files(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            for name, raw in [("release", b'JAVA_VERSION="25.0.5.1"\n'), ("bin/java", b"java"),
                              ("legal/java.base/LICENSE", b"publisher license")]:
                item = tarfile.TarInfo("jdk-fixture/" + name)
                item.size, item.mode = len(raw), 0o755
                archive.addfile(item, io.BytesIO(raw))
            link = tarfile.TarInfo("jdk-fixture/legal/java.xml/LICENSE")
            link.type, link.linkname = tarfile.SYMTYPE, "../java.base/LICENSE"
            archive.addfile(link)
        self.raw = output.getvalue()
        self.spec["platforms"]["linux-x64"].update(format="tar.gz", size=len(self.raw), sha256=hashlib.sha256(self.raw).hexdigest())
        java = self.ensure()
        notice = java.parent.parent / "legal/java.xml/LICENSE"
        self.assertFalse(notice.is_symlink())
        self.assertEqual(notice.read_bytes(), b"publisher license")
        self.ensure()
        self.assertEqual(self.calls, 1)

    def test_unsupported_platform_is_not_substituted_with_host_java(self):
        with (patch.object(pinned_runtime.platform, "system", return_value="Windows"),
              patch.object(pinned_runtime.platform, "machine", return_value="arm64")):
            with self.assertRaisesRegex(ValueError, "x64"):
                PLATFORM_ID()


if __name__ == "__main__":
    unittest.main()
