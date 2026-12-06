"""Fail-closed bundle inspection. Every binary and App ID here is an offline fixture."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from launcher import steam_component as component
from tests.fixtures.steam_production_bundle import bundle, metadata, FIXTURE_APP_ID
from tools.build_steam_component import build


class SteamComponentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.package = Path(temporary.name).resolve()
        self.root, self.receipt, self.config = bundle(self.package)
        root = patch.object(component, "PACKAGE_ROOT", self.package)
        root.start(); self.addCleanup(root.stop)

    def rewrite(self):
        metadata(self.root, self.receipt, self.config)

    def test_fixed_disabled_bundle_and_separate_live_acceptance(self):
        inspected = component.inspect_component()
        self.assertEqual(inspected.app_id, FIXTURE_APP_ID)
        self.assertFalse(inspected.enabled)
        with patch.object(component.sys, "platform", "win32"):
            self.assertEqual(component.capability()["reason"], "steam-component-disabled")
            self.config["enabled"] = True; self.rewrite()
            ready = component.require_component()
            self.assertFalse(ready.production_ready)
            self.assertEqual(ready.two_client_acceptance, "NOT_RUN")
            self.assertTrue(component.capability()["available"])
        with patch.object(component.sys, "platform", "linux"):
            self.assertFalse(component.capability()["available"])
        with self.assertRaises(TypeError):
            component.inspect_component(self.package)

    def test_missing_bundle_and_environment_cannot_enable_it(self):
        with patch.object(component, "PACKAGE_ROOT", self.package / "absent"), \
                patch.object(component.sys, "platform", "win32"), \
                patch.dict("os.environ", {"SteamAppId": str(FIXTURE_APP_ID), "BH_STEAM_ENABLED": "1"}):
            self.assertEqual(component.capability()["reason"], "steam-component-not-bundled")

    def test_test_app_id_bad_types_and_mismatched_identity_are_rejected(self):
        for identity in (480, 0, True, "424242", -1, 2**32):
            with self.subTest(identity=identity):
                self.config["appId"] = identity; self.rewrite()
                with self.assertRaises(component.ComponentUnavailable):
                    component.inspect_component()
        self.config["appId"] = FIXTURE_APP_ID
        self.receipt["appId"] = FIXTURE_APP_ID + 1; self.rewrite()
        with self.assertRaises(component.ComponentUnavailable):
            component.inspect_component()

    def test_changed_receipt_binary_and_extra_app_id_file_fail(self):
        path = self.root / component.RECEIPT
        original = path.read_bytes(); path.write_bytes(original + b" ")
        with self.assertRaisesRegex(component.ComponentUnavailable, "receipt-changed"):
            component.inspect_component()
        path.write_bytes(original)
        path = self.root / component.EXECUTABLE
        original = path.read_bytes(); path.write_bytes(original[:-1] + b"x")
        with self.assertRaisesRegex(component.ComponentUnavailable, "binary-changed"):
            component.inspect_component()
        path.write_bytes(original)
        (self.root / "steam_appid.txt").write_text("480\n")
        with self.assertRaisesRegex(component.ComponentUnavailable, "file-set-invalid"):
            component.inspect_component()

    def test_metadata_cannot_select_paths_and_malformed_values_fail_closed(self):
        for key, value in (("receipt", {"name": "../outside", "sha256": "0" * 64}),
                           ("launchContext", "environment"), ("enabled", 1), ("protocolVersion", True)):
            original = self.config.copy()
            self.config[key] = value
            (self.root / component.CONFIG).write_text(json.dumps(self.config), encoding="utf-8")
            with self.subTest(key=key), self.assertRaises(component.ComponentUnavailable):
                component.inspect_component()
            self.config = original; self.rewrite()
        self.receipt["steamTwoClientAcceptance"] = []; self.rewrite()
        with patch.object(component.sys, "platform", "win32"):
            self.assertFalse(component.capability()["available"])
        (self.root / component.CONFIG).write_text('{"schema":1,"schema":1}', encoding="utf-8")
        with self.assertRaisesRegex(component.ComponentUnavailable, "duplicate-key"):
            component.inspect_component()

    def test_redirected_binary_and_non_pe_bytes_are_rejected(self):
        path = self.root / component.EXECUTABLE
        target = self.package / "elsewhere.exe"; path.replace(target)
        try:
            path.symlink_to(target)
        except (OSError, NotImplementedError):
            target.replace(path)
        else:
            with self.assertRaisesRegex(component.ComponentUnavailable, "path-redirected"):
                component.inspect_component()
            path.unlink(); target.replace(path)
        record = self.receipt["files"][component.EXECUTABLE]
        data = b"not an executable"
        import hashlib
        path.write_bytes(data)
        record.update(size=len(data), sha256=hashlib.sha256(data).hexdigest()); self.rewrite()
        with self.assertRaisesRegex(component.ComponentUnavailable, "windows-x64-required"):
            component.inspect_component()

    def test_builder_rejects_480_before_sdk_or_compiler_access(self):
        with patch("tools.build_steam_component.subprocess.run") as compile_process:
            with self.assertRaises(component.ComponentUnavailable):
                build(self.package / "missing-sdk", self.package / "build", app_id=480)
            compile_process.assert_not_called()

    def test_builder_is_disabled_and_does_not_manufacture_live_results(self):
        sdk = self.package / "sdk"
        for name in ("public/steam/steam_api.h", "public/steam/isteamnetworkingmessages.h",
                     "redistributable_bin/linux64/libsteam_api.so"):
            path = sdk / name; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"handwritten fixture, not an SDK")
        (sdk / "Readme.txt").write_text("v1.65\n", encoding="utf-8")
        output = self.package / "compiled-fixture"
        def compile_fixture(args, **kwargs):
            self.assertIn("-DBLOCKHARBOR_PRODUCTION_APP_ID=" + str(FIXTURE_APP_ID), args)
            Path(args[args.index("-o") + 1]).write_bytes(b"fixture, never execute")
            return subprocess.CompletedProcess(args, 0)
        with patch("tools.build_steam_component.sys.platform", "linux"), \
                patch("tools.build_steam_component.platform.machine", return_value="x86_64"), \
                patch("tools.build_steam_component.subprocess.run", side_effect=compile_fixture):
            receipt = build(sdk, output, app_id=FIXTURE_APP_ID, compiler="fixture-compiler")
        self.assertEqual(set(p.name for p in output.iterdir()),
                         {"blockharbor-steam", "libsteam_api.so", component.RECEIPT, component.CONFIG})
        self.assertFalse(json.loads((output / component.CONFIG).read_text())["enabled"])
        self.assertFalse(receipt["productionReady"])
        for key in ("steamTwoClientAcceptance", "nativeWindowsRuntime", "steamInitialization", "minecraftJoin"):
            self.assertEqual(receipt[key], "NOT_RUN")
