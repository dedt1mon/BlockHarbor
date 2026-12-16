"""Offline integrity/decoder tests for the actual committed native bundle.

These tests never launch the executable, initialize Steam or manufacture a
native runtime result. Synthetic completed dictionaries exercise only the
strict report decoder; the Windows CI verifier owns the real loader probe.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest

from tools import verify_steam_room_runtime as verifier


class SteamRoomRuntimeVerifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Missing/stale committed bytes are a failure, never a platform skip.
        cls.bundle = verifier.validate_bundle()
        cls.originals = {name: (verifier.ROOT / name).read_bytes()
                         for name in verifier.SOURCES | {
                             verifier.DIRECTORY + "/" + name
                             for name in verifier.FILES | {verifier.RECEIPT}}}

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # Windows TEMP may use an alias; canonicalize only our owned test root.
        self.root = Path(self.temporary.name).resolve()
        for name, raw in self.originals.items():
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        self.folder = self.root / verifier.DIRECTORY

    def receipt(self, value):
        (self.folder / verifier.RECEIPT).write_text(json.dumps(value), encoding="utf-8")

    def report(self):
        return {"schema": 1, "format": verifier.FORMAT, "status": "passed",
                "sourceCommit": "a" * 40, "sourceSha256": verifier._source_hashes(),
                "platform": "win32", "pythonVersion": "3.13.17", "bundle": copy.deepcopy(self.bundle),
                "nativeRuntime": dict(verifier.PROBE),
                "checks": [{"name": name, "status": "passed"} for name in verifier.CHECKS],
                "liveSteam": "NOT_RUN", "twoClientAcceptance": "NOT_RUN", "minecraftJoin": "NOT_RUN"}

    def test_actual_committed_bundle_has_exact_sources_and_pinned_sdk_runtime(self):
        self.assertEqual(verifier.validate_bundle(self.root), self.bundle)
        self.assertEqual(set(self.bundle["sources"]), verifier.SOURCES)
        self.assertEqual(len(self.bundle["sdkFiles"]), 46)
        self.assertEqual(self.bundle["files"][verifier.DLL], verifier.SDK_DLL)
        self.assertEqual((self.folder / "steam_appid.txt").read_bytes(), b"480\n")
        for name in verifier.SOURCES:
            self.assertEqual(hashlib.sha256((self.root / name).read_bytes()).hexdigest(),
                             self.bundle["sources"][name])

    def test_changed_source_or_runtime_and_rebound_non_x64_pe_are_rejected(self):
        for name in sorted(verifier.SOURCES | {verifier.DIRECTORY + "/" + verifier.EXE,
                                               verifier.DIRECTORY + "/" + verifier.DLL}):
            with self.subTest(member=name):
                target = self.root / name
                original = target.read_bytes()
                target.write_bytes(original + b"changed")
                with self.assertRaises(ValueError):
                    verifier.validate_bundle(self.root)
                target.write_bytes(original)
        # A new self-consistent file hash still cannot turn an x86 PE into the
        # required x64 image or turn another SDK DLL into the pinned runtime.
        raw = bytearray((self.folder / verifier.EXE).read_bytes())
        offset = struct.unpack_from("<I", raw, 0x3c)[0]
        struct.pack_into("<H", raw, offset + 4, 0x14c)
        (self.folder / verifier.EXE).write_bytes(raw)
        changed = copy.deepcopy(self.bundle)
        changed["files"][verifier.EXE] = {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        self.receipt(changed)
        with self.assertRaisesRegex(ValueError, "x64"):
            verifier.validate_bundle(self.root)

    def test_missing_extra_or_duplicate_bundle_members_fail_pack_validation(self):
        receipt_path = self.folder / verifier.RECEIPT
        original = receipt_path.read_bytes()
        receipt_path.unlink()
        with self.assertRaises(ValueError):
            verifier.validate_bundle(self.root)
        receipt_path.write_bytes(original)
        extra = self.folder / "other-steam.dll"
        extra.write_bytes(b"foreign")
        with self.assertRaises(ValueError):
            verifier.validate_bundle(self.root)
        extra.unlink()
        receipt_path.write_bytes(b'{"schema":1,' + original.lstrip()[1:])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            verifier.validate_bundle(self.root)
        empty = self.root / "no-bundle"
        empty.mkdir()
        with self.assertRaises(ValueError):
            verifier.validate_bundle(empty)

    def test_sdk_shape_pins_and_exact_receipt_types_are_required(self):
        mutations = [
            lambda value: value.update(schema=True),
            lambda value: value.update(protocol=True),
            lambda value: value.update(appId=True),
            lambda value: value.update(target="linux-x86_64"),
            lambda value: value.update(sdkVersion="1.64"),
            lambda value: value["sources"].pop("tools/build_steam_room.py"),
            lambda value: value["sdkFiles"].pop("public/steam/isteamnetworkingmessages.h"),
            lambda value: value["sdkFiles"]["public/steam/steam_api.h"].update(sha256="b" * 64),
            lambda value: value["sdkFiles"]["redistributable_bin/win64/steam_api64.lib"].update(size=1),
            lambda value: value["files"][verifier.DLL].update(sha256="c" * 64),
            lambda value: value["sdkFiles"].update({"../steam_api64.dll": dict(verifier.SDK_DLL)}),
            lambda value: value["files"][verifier.EXE].update(size=True),
        ]
        for index, mutate in enumerate(mutations):
            value = copy.deepcopy(self.bundle)
            mutate(value)
            with self.subTest(index=index), self.assertRaises(ValueError):
                verifier._receipt(value)

    def test_completed_decoder_rejects_live_claims_missing_sources_and_false_platform(self):
        report = self.report()
        self.assertIs(verifier._completed(report), report)
        mutations = [
            lambda value: value.update(liveSteam="PASS"),
            lambda value: value.update(twoClientAcceptance="PASS"),
            lambda value: value.update(minecraftJoin="PASS"),
            lambda value: value["nativeRuntime"].update(steamInitialized=True),
            lambda value: value["nativeRuntime"].update(runtimeLoaded=False),
            lambda value: value["nativeRuntime"].update(protocol=True),
            lambda value: value["nativeRuntime"].update(appId=True),
            lambda value: value["sourceSha256"].pop("launcher/steam_room_provider.py"),
            lambda value: value["sourceSha256"].update({"foreign/source.py": "d" * 64}),
            lambda value: value.update(sourceCommit=None),
            lambda value: value.update(platform="linux"),
            lambda value: value["checks"].pop(),
            lambda value: value.update(steamIdentity="private value"),
        ]
        for index, mutate in enumerate(mutations):
            changed = copy.deepcopy(report)
            mutate(changed)
            with self.subTest(index=index), self.assertRaises(ValueError):
                verifier._completed(changed)


if __name__ == "__main__":
    unittest.main()
