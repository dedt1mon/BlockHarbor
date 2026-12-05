"""Checksum preflight compares resolved Windows aliases without widening roots."""

import hashlib
import ntpath
import os
from pathlib import Path, PureWindowsPath
import tempfile
import unittest
from unittest.mock import patch

from launcher import artifact_hashes


class ResolvedWindowsPath(PureWindowsPath):
    """Only filesystem outcomes are simulated; production comparisons run intact."""
    resolutions = {}
    symlinks = set()
    junctions = set()

    def resolve(self):
        return type(self)(self.resolutions.get(str(self), str(self)))

    def is_symlink(self):
        return str(self) in self.symlinks

    def is_junction(self):
        return str(self) in self.junctions


class ArtifactHashWindowsPathTests(unittest.TestCase):
    origin = "https://libraries.minecraft.net"
    relative = "org/lwjgl/lwjgl-stb/3.3.3/lwjgl-stb-3.3.3-natives-windows.jar"
    metadata = {"name": "org.lwjgl:lwjgl-stb:3.3.3", "url": origin}

    def setUp(self):
        self.enterContext(patch.object(artifact_hashes, "Path", ResolvedWindowsPath))
        self.enterContext(patch.object(ResolvedWindowsPath, "resolutions", {}))
        self.enterContext(patch.object(ResolvedWindowsPath, "symlinks", set()))
        self.enterContext(patch.object(ResolvedWindowsPath, "junctions", set()))

    def test_library_urls_accept_normal_and_extended_drive_and_unc_in_both_directions(self):
        aliases = [
            (r"D:\Игры\game-cache", r"\\?\D:\Игры\game-cache"),
            (r"\\server\share\game-cache", r"\\?\UNC\server\share\game-cache"),
        ]
        for roots in aliases:
            for cache in roots:
                for target_root in roots:
                    target = PureWindowsPath(target_root) / "libraries" / self.relative
                    with self.subTest(cache=cache, target=target):
                        self.assertEqual(artifact_hashes.library_url(cache, target, self.metadata),
                                         self.origin + "/" + self.relative)

    def test_outside_roots_and_other_windows_namespaces_remain_rejected(self):
        cases = [
            (r"D:\game-cache", r"\\?\D:\game-cache-other\libraries"),
            (r"\\?\D:\game-cache", r"D:\outside\libraries"),
            (r"D:\game-cache", r"\\?\E:\game-cache\libraries"),
            (r"D:\game-cache", r"\\.\D:\game-cache\libraries"),
            (r"D:\game-cache", r"\\?\Volume{11111111-1111-1111-1111-111111111111}\game-cache\libraries"),
            (r"\\server\share\game-cache", r"\\?\UNC\other-server\share\game-cache\libraries"),
            (r"\\?\UNC\server\share\game-cache", r"\\server\other-share\game-cache\libraries"),
            (r"\\server\share\game-cache", r"\\?\UNC\server\share\game-cache-other\libraries"),
        ]
        for cache, target_root in cases:
            for metadata in (self.metadata, {"url": self.origin + "/" + self.relative}):
                with self.subTest(cache=cache, target_root=target_root, metadata=metadata):
                    with self.assertRaises(ValueError):
                        artifact_hashes.library_url(cache, PureWindowsPath(target_root) / self.relative, metadata)

    def test_resolved_library_redirection_outside_still_fails(self):
        cache = PureWindowsPath(r"D:\game-cache")
        target = cache / "libraries" / self.relative
        ResolvedWindowsPath.resolutions[str(target)] = str(PureWindowsPath(r"\\?\D:\outside") / self.relative)
        with self.assertRaises(ValueError):
            artifact_hashes.library_url(cache, target, self.metadata)

    def test_receipt_alias_comparison_preserves_the_actual_normal_or_extended_path(self):
        url = self.origin + "/" + self.relative
        digest_name = hashlib.sha256(url.encode()).hexdigest() + ".json"
        for normal, extended in (
            (r"D:\game-cache", r"\\?\D:\game-cache"),
            (r"\\server\share\game-cache", r"\\?\UNC\server\share\game-cache"),
        ):
            for actual, resolved in ((normal, extended), (extended, normal)):
                with self.subTest(actual=actual, resolved=resolved):
                    expected = PureWindowsPath(actual) / "artifact-checksums" / digest_name
                    alternate = PureWindowsPath(resolved) / "artifact-checksums" / digest_name
                    ResolvedWindowsPath.resolutions = {
                        str(expected): str(alternate), str(expected.parent): str(alternate.parent),
                    }
                    result = artifact_hashes._receipt(actual, url)
                    self.assertEqual(str(result), str(expected))

    def test_receipt_redirection_symlink_and_junction_are_still_rejected(self):
        cache = r"D:\game-cache"
        url = self.origin + "/" + self.relative
        path = artifact_hashes._receipt(cache, url)
        for target in (path, path.parent):
            for kind in ("resolved-outside", "symlink", "junction"):
                with self.subTest(target=target, kind=kind):
                    ResolvedWindowsPath.resolutions = {}
                    ResolvedWindowsPath.symlinks = set()
                    ResolvedWindowsPath.junctions = set()
                    if kind == "resolved-outside":
                        ResolvedWindowsPath.resolutions[str(target)] = str(PureWindowsPath(r"\\?\D:\outside") / target.name)
                    elif kind == "symlink":
                        ResolvedWindowsPath.symlinks.add(str(target))
                    else:
                        ResolvedWindowsPath.junctions.add(str(target))
                    with self.assertRaisesRegex(ValueError, "перенаправлен"):
                        artifact_hashes._receipt(cache, url)


class ArtifactHashNativeWindowsTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Native Windows resolver regression")
    def test_library_url_survives_missing_parent_becoming_present_during_resolve(self):
        with tempfile.TemporaryDirectory(prefix="bh-checksum-path-") as temporary:
            cache = Path(temporary).resolve()
            (cache / "libraries").mkdir()
            target = cache / "libraries" / ArtifactHashWindowsPathTests.relative
            original = ntpath._getfinalpathname
            errors = []

            def race(value):
                try:
                    return original(value)
                except OSError as error:
                    if ntpath.normcase(os.fspath(value)) == ntpath.normcase(str(target)):
                        errors.append(error.winerror)
                        if len(errors) == 1:
                            self.assertEqual(error.winerror, 3)
                            target.parent.mkdir(parents=True)
                    raise

            with patch.object(ntpath, "_getfinalpathname", side_effect=race):
                address = artifact_hashes.library_url(cache, target, ArtifactHashWindowsPathTests.metadata)
            self.assertEqual(address, ArtifactHashWindowsPathTests.origin + "/" + ArtifactHashWindowsPathTests.relative)
            self.assertEqual(errors[0], 3)
            self.assertIn(2, errors[1:])
            self.assertFalse(target.exists(), "Resolving the download URL must not write an artifact")


if __name__ == "__main__":
    unittest.main()
