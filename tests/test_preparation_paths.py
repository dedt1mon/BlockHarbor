"""Download containment retains filesystem resolution across Windows aliases.

No network is used. Pure Windows cases run on every platform; the native race
uses the real Windows path resolver inside Download.__call__.
"""
import ntpath
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from launcher import preparation


class CanonicalComparisonTests(unittest.TestCase):
    def contains(self, target, root):
        normal = preparation._canonical_comparison_path
        return normal(PureWindowsPath(target)).is_relative_to(normal(PureWindowsPath(root)))

    def test_drive_aliases_are_equivalent_in_both_directions(self):
        roots = [r"C:\Игры\Minecraft", r"\\?\C:\Игры\Minecraft"]
        targets = [r"c:\игры\minecraft\assets\objects\ab\object", r"\\?\c:\игры\minecraft\assets\objects\ab\object"]
        for root in roots:
            for target in targets:
                with self.subTest(root=root, target=target):
                    self.assertTrue(self.contains(target, root))
                    self.assertTrue(self.contains(root, root))

    def test_unc_aliases_are_equivalent_in_both_directions(self):
        roots = [r"\\server\share\Minecraft", r"\\?\UNC\server\share\Minecraft"]
        targets = [r"\\SERVER\SHARE\minecraft\assets\object", r"\\?\UNC\SERVER\SHARE\minecraft\assets\object"]
        for root in roots:
            for target in targets:
                with self.subTest(root=root, target=target):
                    self.assertTrue(self.contains(target, root))

    def test_outside_paths_remain_outside_in_every_namespace(self):
        cases = [
            (r"C:\Minecraft-other\object", r"C:\Minecraft"),
            (r"\\?\C:\Minecraft-other\object", r"C:\Minecraft"),
            (r"C:\outside\object", r"\\?\C:\Minecraft"),
            (r"D:\Minecraft\object", r"C:\Minecraft"),
            (r"\\?\D:\Minecraft\object", r"\\?\C:\Minecraft"),
            (r"\\server\other-share\Minecraft\object", r"\\server\share\Minecraft"),
            (r"\\?\UNC\other-server\share\Minecraft\object", r"\\server\share\Minecraft"),
            (r"\\server\share\Minecraft-other\object", r"\\?\UNC\server\share\Minecraft"),
            (r"\\.\C:\Minecraft\object", r"C:\Minecraft"),
            (r"\\?\Volume{11111111-1111-1111-1111-111111111111}\Minecraft\object", r"C:\Minecraft"),
        ]
        for target, root in cases:
            with self.subTest(target=target, root=root):
                self.assertFalse(self.contains(target, root))

    def test_extended_device_guid_relative_and_posix_inputs_are_not_rewritten(self):
        paths = [
            PureWindowsPath(r"\\?\C:\Minecraft"),
            PureWindowsPath(r"\\?\UNC\server\share\Minecraft"),
            PureWindowsPath(r"\\?\Volume{11111111-1111-1111-1111-111111111111}\Minecraft"),
            PureWindowsPath(r"\\.\C:\Minecraft"),
            PureWindowsPath(r"C:Minecraft"),
            PureWindowsPath(r"relative\Minecraft"),
            PurePosixPath("/games/Minecraft"),
        ]
        for value in paths:
            with self.subTest(path=value):
                self.assertIs(preparation._canonical_comparison_path(value), value)


class DownloadContainmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="bh-path-guard-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.root = self.directory / "Minecraft"
        self.root.mkdir()
        self.digest = "ab" * 20
        self.url = "https://resources.download.minecraft.net/ab/" + self.digest
        self.progress = Mock()
        self.download = preparation.Download(self.progress)
        self.addCleanup(self.download.close)

    def check_target(self, target, *, allowed):
        with (patch.object(self.download, "fetch", return_value=True) as fetch,
              patch.object(preparation, "_valid", return_value=False)):
            if allowed:
                self.assertTrue(self.download(self.url, target, sha1=self.digest, minecraft_directory=self.root))
                fetch.assert_called_once_with(self.url, target, self.digest, False)
            else:
                with self.assertRaisesRegex(ValueError, "вне каталога установки"):
                    self.download(self.url, target, sha1=self.digest, minecraft_directory=self.root)
                fetch.assert_not_called()
        return fetch

    def test_missing_nested_target_is_allowed_without_rewriting_the_write_path(self):
        target = self.root / "assets" / "objects" / "ab" / self.digest
        self.check_target(target, allowed=True)
        self.assertFalse(target.parent.exists(), "The containment check must not create target directories")

    def test_real_filesystem_traversal_and_sibling_are_rejected(self):
        targets = [
            self.root / ".." / "outside" / self.digest,
            self.directory / "Minecraft-other" / self.digest,
        ]
        for target in targets:
            with self.subTest(target=target):
                self.check_target(target, allowed=False)
        self.progress.start.assert_not_called()

    def test_resolved_directory_link_to_outside_is_rejected(self):
        outside = self.directory / "outside"
        outside.mkdir()
        link = self.root / "assets"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as error:
            if os.name != "nt":
                raise
            result = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                capture_output=True, text=True, check=False,
            )
            if result.returncode:
                self.skipTest(f"Neither directory symlinks nor junctions are available: {error}")
        self.assertEqual(link.resolve(), outside.resolve())
        self.check_target(link / self.digest, allowed=False)
        self.progress.start.assert_not_called()

    def windows_parent_creation(self, target, *, allowed):
        original = ntpath._getfinalpathname
        canonical = preparation._canonical_comparison_path
        requested = ntpath.normcase(str(target))
        errors, resolved = [], []
        created = False

        def race(value):
            nonlocal created
            is_target = ntpath.normcase(os.fspath(value)) == requested
            try:
                return original(value)
            except OSError as error:
                if is_target:
                    errors.append(error.winerror)
                    if not created:
                        self.assertEqual(error.winerror, 3, "The missing parent must produce real ERROR_PATH_NOT_FOUND")
                        target.parent.mkdir(parents=True)
                        created = True
                raise

        def compare(value):
            resolved.append(value)
            return canonical(value)

        # Do not resolve target before this call: that would consume the race
        # outside the production guard. Only the Win32 interleaving is injected.
        with (patch.object(ntpath, "_getfinalpathname", side_effect=race),
              patch.object(preparation, "_canonical_comparison_path", side_effect=compare)):
            self.check_target(target, allowed=allowed)
        self.assertTrue(created)
        self.assertEqual(errors[0], 3)
        self.assertIn(2, errors[1:], "Creating the parent must change the real Win32 error to FILE_NOT_FOUND")
        target_resolved = next(value for value in resolved if value.name == target.name)
        root_resolved = next(value for value in resolved if value.name == self.root.name)
        self.assertTrue(str(target_resolved).startswith("\\\\?\\"))
        self.assertFalse(str(root_resolved).startswith("\\\\?\\"))
        self.assertFalse(target_resolved.is_relative_to(root_resolved), "This scenario must reproduce rejection by the old guard")

    @unittest.skipUnless(os.name == "nt", "Native Windows resolver regression")
    def test_native_parent_creation_race_allows_only_the_canonical_inside_target(self):
        target = self.root / "assets" / "objects" / "ab" / self.digest
        self.windows_parent_creation(target, allowed=True)

    @unittest.skipUnless(os.name == "nt", "Native Windows resolver regression")
    def test_native_parent_creation_race_still_rejects_an_outside_sibling(self):
        target = self.directory / "Minecraft-other" / "assets" / "objects" / "ab" / self.digest
        self.windows_parent_creation(target, allowed=False)

    @unittest.skipUnless(os.name == "nt", "Native Windows junction regression")
    def test_native_junction_to_outside_is_rejected(self):
        outside = self.directory / "outside"
        outside.mkdir()
        link = self.root / "assets"
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True, text=True, check=False,
        )
        if result.returncode:
            self.skipTest("Directory junction creation is unavailable: " + result.stderr.strip())
        self.assertTrue(link.is_junction())
        self.assertEqual(link.resolve(), outside.resolve())
        self.check_target(link / self.digest, allowed=False)
        self.progress.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
