"""Public macOS artifacts must not be inferred from ad-hoc packaging success."""

import copy
import importlib.util
import io
import json
import plistlib
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launcher import macos_window

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("blockharbor_build_macos", PROJECT / "tools" / "build_macos.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class MacOSPromotionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dmg = self.root / "candidate.dmg"
        self.dmg.write_bytes(b"fixture image, not a real disk image")
        self.report = {"schema": 1, "applicationId": build.APP_ID, "architecture": "arm64",
                       "mode": "notarized-candidate", "version": "2.7.2", "sourceDirty": False,
                       "sourceCommit": "a" * 40, "developerIdTeam": "ABCDEFGHIJ",
                       "appNotarization": {"status": "Accepted", "id": "fixture-app"},
                       "dmgNotarization": {"status": "Accepted", "id": "fixture-dmg"},
                       "dmg": {"file": self.dmg.name, "sha256": build.digest(self.dmg),
                               "size": self.dmg.stat().st_size}}
        self.receipt = {"schema": 1, "applicationId": build.APP_ID, "architecture": "arm64",
                        "physicalMac": True, "cleanUserProfile": True, "tester": "Fixture tester",
                        "macModel": "Fixture Apple Silicon Mac", "testedOn": "2026-12-03",
                        "macOS": "15.0", "minecraftVersion": "1.21.1", "loader": "vanilla",
                        "javaVersionAndArchitecture": "Fixture Java 21 arm64",
                        "sourceCommit": self.report["sourceCommit"], "dmgSha256": build.digest(self.dmg),
                        "previousVersion": "2.7.1", "updateMethod": "replace-app-in-Applications",
                        "checks": {key: "PASS" for key in build.ACCEPTANCE_STEPS}}

    def validate(self):
        return build.validate_acceptance(self.report, self.receipt, self.dmg)

    def test_internal_ad_hoc_image_cannot_be_promoted_with_a_filled_form(self):
        self.report.update(mode="internal", developerIdTeam=None, appNotarization=None, dmgNotarization=None)
        with self.assertRaises(build.BuildError):
            self.validate()

    def test_both_app_and_disk_image_need_accepted_notarization(self):
        for key, value in (("appNotarization", None), ("dmgNotarization", {"status": "Rejected"}),
                           ("sourceDirty", True), ("architecture", "x86_64")):
            with self.subTest(key=key):
                original = self.report[key]
                self.report[key] = value
                with self.assertRaises(build.BuildError):
                    self.validate()
                self.report[key] = original

    def test_accepted_notarization_does_not_replace_real_clean_mac_acceptance(self):
        for key, value in (("physicalMac", False), ("cleanUserProfile", False), ("tester", None),
                           ("sourceCommit", "b" * 40), ("architecture", "x86_64"),
                           ("javaVersionAndArchitecture", None), ("macModel", "")):
            with self.subTest(key=key):
                original = self.receipt[key]
                self.receipt[key] = value
                with self.assertRaises(build.BuildError):
                    self.validate()
                self.receipt[key] = original

    def test_every_acceptance_stage_including_update_is_required(self):
        for key in build.ACCEPTANCE_STEPS:
            with self.subTest(key=key):
                self.receipt["checks"][key] = "NOT_RUN"
                with self.assertRaises(build.BuildError):
                    self.validate()
                self.receipt["checks"][key] = "PASS"

    def test_receipt_must_describe_this_exact_disk_image(self):
        self.dmg.write_bytes(b"changed after the receipt")
        with self.assertRaises(build.BuildError):
            self.validate()

    def test_same_version_reinstall_is_not_an_update_acceptance(self):
        self.receipt["previousVersion"] = self.report["version"]
        with self.assertRaises(build.BuildError):
            self.validate()

    def test_unimplemented_auto_updater_cannot_be_claimed(self):
        self.receipt["updateMethod"] = "automatic"
        with self.assertRaises(build.BuildError):
            self.validate()

    def test_promotion_preserves_signed_image_bytes_and_source(self):
        report_file, receipt_file = self.root / "report.json", self.root / "acceptance.json"
        report_file.write_text(json.dumps(self.report))
        receipt_file.write_text(json.dumps(self.receipt))
        result = build.promote(SimpleNamespace(report=report_file, acceptance=receipt_file,
                                               output=self.root / "public"))
        self.assertTrue(result["publicReleaseEligible"])
        self.assertEqual(result["sourceCommit"], self.report["sourceCommit"])
        self.assertEqual((self.root / "public" / result["dmg"]["file"]).read_bytes(), self.dmg.read_bytes())
        self.assertEqual(json.loads(report_file.read_text()), self.report)


class MacOSRecipeTests(unittest.TestCase):
    def test_native_build_fails_before_changes_on_other_operating_systems(self):
        with patch.object(build.sys, "platform", "linux"), patch.object(build.shutil, "which") as which:
            with self.assertRaisesRegex(build.BuildError, "Apple Silicon"):
                build.require_native_arm()
            which.assert_not_called()

    def test_rosetta_or_intel_build_is_not_apple_silicon(self):
        with patch.object(build.sys, "platform", "darwin"), patch.object(build.platform, "machine", return_value="x86_64"):
            with self.assertRaises(build.BuildError):
                build.require_native_arm()

    def test_developer_id_installer_distribution_and_adhoc_identities_are_rejected(self):
        for identity in ("-", "Developer ID Installer: Publisher (ABCDEFGHIJ)",
                         "Apple Distribution: Publisher (ABCDEFGHIJ)", "", None):
            with self.subTest(identity=identity), self.assertRaises(build.BuildError):
                build.validate_identity(identity)
        self.assertEqual(build.validate_identity("Developer ID Application: Publisher (ABCDEFGHIJ)"), "ABCDEFGHIJ")

    def test_entitlements_do_not_disable_runtime_protections(self):
        self.assertEqual(plistlib.loads((build.PACKAGING / "entitlements.plist").read_bytes()), {})

    def test_numeric_loopback_exception_never_disables_ats_for_other_hosts(self):
        policy = build.transport_security()
        self.assertEqual(set(policy["NSExceptionDomains"]), {"127.0.0.1"})
        self.assertTrue(policy["NSExceptionDomains"]["127.0.0.1"]["NSExceptionAllowsInsecureHTTPLoads"])
        self.assertFalse(policy["NSExceptionDomains"]["127.0.0.1"]["NSIncludesSubdomains"])
        self.assertNotIn("NSAllowsArbitraryLoads", policy)
        self.assertNotIn("NSAllowsArbitraryLoadsInWebContent", policy)

    def test_app_symlink_must_not_import_files_outside_the_bundle(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            app = root / "BlockHarbor.app"
            app.mkdir()
            (app / "escaped").symlink_to(root)
            with self.assertRaisesRegex(build.BuildError, "escapes"):
                build.verify_arm_bundle(app)

    def test_bundle_rejects_any_non_arm_binary(self):
        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary) / "BlockHarbor.app"
            main = app / "Contents" / "MacOS" / "BlockHarbor"
            main.parent.mkdir(parents=True)
            main.write_bytes(b"\xcf\xfa\xed\xfe" + b"fixture")
            with patch.object(build, "run", return_value=SimpleNamespace(stdout="x86_64 arm64\n")):
                with self.assertRaisesRegex(build.BuildError, "Non-arm64"):
                    build.verify_arm_bundle(app)

    def test_dependency_hashes_and_versions_cover_all_shared_runtime_requirements(self):
        lock = json.loads((build.PACKAGING / "dependencies.json").read_text())
        entries = {entry["name"]: entry for entry in lock["packages"]}
        requirements = (build.PACKAGING / "requirements.lock.txt").read_text()
        for row in (PROJECT / "requirements.txt").read_text().splitlines():
            if "==" in row:
                name, version = row.split("==")
                self.assertEqual(entries[name]["version"], version)
        for entry in entries.values():
            self.assertIn(entry["name"] + "==" + entry["version"], requirements)
            self.assertTrue(entry["wheels"])
            for wheel in entry["wheels"]:
                self.assertRegex(wheel["sha256"], r"^[a-f0-9]{64}$")
                self.assertIn("--hash=sha256:" + wheel["sha256"], requirements)
                self.assertTrue(wheel["url"].startswith("https://files.pythonhosted.org/"))

    def test_example_acceptance_cannot_accidentally_claim_a_pass(self):
        receipt = json.loads((build.PACKAGING / "acceptance.example.json").read_text())
        self.assertFalse(receipt["physicalMac"])
        self.assertTrue(all(receipt["checks"].get(key) == "NOT_RUN" for key in build.ACCEPTANCE_STEPS))


class CocoaProtocolTests(unittest.TestCase):
    def test_incoming_navigation_block_has_a_callable_void_integer_signature(self):
        index, value_type = macos_window.BLOCK_CALLBACKS["webView:decidePolicyForNavigationAction:decisionHandler:"]
        block = macos_window.block_metadata(index, value_type)["arguments"][4]
        self.assertEqual(block["type"], b"@?")
        self.assertEqual(block["callable"]["retval"]["type"], b"v")
        self.assertEqual(block["callable"]["arguments"], {0: {"type": b"^v"}, 1: {"type": b"q"}})

    def test_delegate_block_positions_include_self_and_cmd(self):
        for selector, (index, value_type) in macos_window.BLOCK_CALLBACKS.items():
            with self.subTest(selector=selector):
                self.assertEqual(index, selector.count(":") + 1)
                callback = macos_window.block_metadata(index, value_type)["arguments"][index]["callable"]
                self.assertEqual(len(callback["arguments"]), 1 if value_type is None else 2)

    def test_delegate_signature_comes_from_its_runtime_protocol(self):
        class Protocol:
            def descriptionForInstanceMethod_(self, selector):
                self.observed = selector
                return selector, b"B@:@"
        protocol = Protocol()
        self.assertEqual(macos_window.protocol_signature(protocol, "applicationShouldTerminateAfterLastWindowClosed:"), b"B@:@")
        self.assertEqual(protocol.observed, b"applicationShouldTerminateAfterLastWindowClosed:")

    def test_missing_native_protocol_method_fails_instead_of_guessing_its_abi(self):
        class Protocol:
            def descriptionForInstanceMethod_(self, selector):
                return None
        with self.assertRaises(RuntimeError):
            macos_window.protocol_signature(Protocol(), "unknown:")

    def test_private_webkit_store_is_stable_but_separate_between_profiles(self):
        self.assertEqual(macos_window.store_identifier("/data/a"), macos_window.store_identifier("/data/a"))
        self.assertNotEqual(macos_window.store_identifier("/data/a"), macos_window.store_identifier("/data/b"))

    def test_commands_ignore_malformed_input_and_close_when_the_parent_exits(self):
        events = []
        macos_window.read_commands(io.StringIO('bad\n{"command":[]}\n{"command":"focus"}\n'), events.append)
        self.assertEqual(events, ["focus", "close"])

    def test_oversized_parent_command_is_not_executed(self):
        events = []
        macos_window.read_commands(io.StringIO("x" * 4097 + '\n{"command":"focus"}\n'), events.append)
        self.assertEqual(events, ["close"])

    def test_external_navigation_does_not_open_file_shell_or_credential_urls(self):
        for url in ("file:///tmp/file", "javascript:alert(1)", "http://example.com",
                    "https://user:secret@example.com/", "https://example.com:invalid/", "https://example.com/\n"):
            with self.subTest(url=url):
                self.assertFalse(macos_window.external_https(url))
        self.assertTrue(macos_window.external_https("https://login.microsoftonline.com/"))


if __name__ == "__main__":
    unittest.main()
