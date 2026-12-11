"""SignPath may add a verified signature, never substitute a different build."""

from pathlib import Path
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from tools import signpath_release as release
from tools import smoke_windows_release as smoke
from tools.windows_signing import Signer


class SignPathConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / "LICENSE").write_text("Author-approved license fixture")
        self.environment = {
            "BLOCKHARBOR_SIGN_MODE": "signpath", "BLOCKHARBOR_SIGN_SUBJECT": "CN=Test Publisher",
            "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
            "GITHUB_REPOSITORY": "dedt1mon/BlockHarbor", "GITHUB_REF": "refs/heads/main",
            "GITHUB_EVENT_NAME": "push", "GITHUB_SHA": "a" * 40,
            "SIGNPATH_ORGANIZATION_ID": "13f71a92-d8dc-4211-929e-5d7d3f9a8189",
            "SIGNPATH_PROJECT_SLUG": "blockharbor", "SIGNPATH_SIGNING_POLICY_SLUG": "release-signing",
            "SIGNPATH_API_TOKEN": "SECRET_TEST_TOKEN",
        }

    def test_publisher_configuration_accepts_only_trusted_main_builds(self):
        release.check_configuration(self.environment, self.root)
        for key, value in (
            ("GITHUB_ACTIONS", "false"), ("RUNNER_ENVIRONMENT", "self-hosted"),
            ("GITHUB_REPOSITORY", "other/project"), ("GITHUB_REF", "refs/pull/1/merge"),
            ("GITHUB_EVENT_NAME", "pull_request_target"), ("GITHUB_SHA", "latest"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "GitHub-hosted main"):
                release.check_configuration({**self.environment, key: value}, self.root)

    def test_explicit_mode_requires_actual_configuration_without_disclosing_token(self):
        for name in ("SIGNPATH_ORGANIZATION_ID", "SIGNPATH_PROJECT_SLUG", "SIGNPATH_SIGNING_POLICY_SLUG",
                     "SIGNPATH_API_TOKEN", "BLOCKHARBOR_SIGN_SUBJECT"):
            with self.subTest(name=name), self.assertRaises(ValueError) as caught:
                release.check_configuration({k: v for k, v in self.environment.items() if k != name}, self.root)
            self.assertNotIn("SECRET_TEST_TOKEN", str(caught.exception))
        for key, value in (("SIGNPATH_ORGANIZATION_ID", "00000000-0000-0000-0000-000000000000"),
                           ("SIGNPATH_ORGANIZATION_ID", "your-id"), ("SIGNPATH_PROJECT_SLUG", "../other"),
                           ("SIGNPATH_SIGNING_POLICY_SLUG", "policy\nsecond")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                release.check_configuration({**self.environment, key: value}, self.root)
        (self.root / "LICENSE").unlink()
        with self.assertRaisesRegex(ValueError, "LICENSE"):
            release.check_configuration(self.environment, self.root)

    def test_signpath_never_uses_local_provider_or_signs_upstream_runtime(self):
        tool = self.root / "signtool.exe"
        tool.touch()
        signer = Signer.from_environment({**self.environment, "BLOCKHARBOR_SIGNTOOL": str(tool)})
        self.assertTrue(signer.enabled)
        self.assertFalse(signer.inline)
        for operation in (signer.command, signer.sign, signer.sign_runtime):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                operation(tool)


class SignPathPayloadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.original = self.root / "BlockHarbor.exe"
        self.output = self.root / "signed"
        self.output.mkdir()
        self.signed = self.output / self.original.name
        data = bytearray(512)
        data[:2] = b"MZ"
        struct.pack_into("<I", data, 60, 128)
        data[128:132] = b"PE\0\0"
        struct.pack_into("<H", data, 148, 240)
        struct.pack_into("<H", data, 152, 0x20B)
        struct.pack_into("<I", data, 152 + 60, 512)
        struct.pack_into("<I", data, 152 + 112 - 4, 16)
        data += b"REAL APPLICATION AND BUNDLED RUNTIME PAYLOAD"
        self.input_bytes = bytes(data)
        self.original.write_bytes(self.input_bytes)
        padding = (-len(data)) % 8
        offset = len(data) + padding
        struct.pack_into("<II", data, 152 + 112 + 32, offset, 16)
        struct.pack_into("<I", data, 152 + 64, 123456)
        data += bytes(padding) + struct.pack("<IHH", 13, 0x200, 2) + b"dummy" + bytes(3)
        self.output_bytes = bytes(data)
        self.signed.write_bytes(self.output_bytes)
        self.signer = Mock(mode="signpath")

    def test_signature_and_checksum_changes_preserve_the_original_overlay(self):
        release.verify_signed_payload(self.original, self.signed)
        release.adopt_signed_file(self.original, self.output, self.signer)
        self.signer.verify.assert_called_once()
        self.assertEqual(self.original.read_bytes(), self.output_bytes)
        self.assertEqual(self.signed.read_bytes(), self.output_bytes)

    def test_different_executable_or_overlay_is_rejected_before_trust_check(self):
        for offset in (40, 100, 350, 520):
            changed = bytearray(self.output_bytes)
            changed[offset] ^= 1
            self.signed.write_bytes(changed)
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                release.adopt_signed_file(self.original, self.output, self.signer)
            self.assertEqual(self.original.read_bytes(), self.input_bytes)
        self.signer.verify.assert_not_called()

    def test_unsigned_or_already_signed_artifacts_are_not_accepted(self):
        self.signed.write_bytes(self.input_bytes)
        with self.assertRaisesRegex(ValueError, "returned an unsigned"):
            release.adopt_signed_file(self.original, self.output, self.signer)
        self.original.write_bytes(self.output_bytes)
        self.signed.write_bytes(self.output_bytes)
        with self.assertRaisesRegex(ValueError, "input must be unsigned"):
            release.adopt_signed_file(self.original, self.output, self.signer)

    def test_invalid_trust_preserves_original_and_cleans_staged_copy(self):
        self.signer.verify.side_effect = RuntimeError("wrong publisher or no timestamp")
        with self.assertRaises(RuntimeError):
            release.adopt_signed_file(self.original, self.output, self.signer)
        self.assertEqual(self.original.read_bytes(), self.input_bytes)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["BlockHarbor.exe", "signed"])

    def test_added_files_wrong_name_and_trailing_bytes_are_rejected(self):
        extra = self.output / "unexpected.exe"
        extra.write_bytes(self.output_bytes)
        with self.assertRaisesRegex(ValueError, "exactly"):
            release.adopt_signed_file(self.original, self.output, self.signer)
        extra.unlink()
        self.signed.rename(extra)
        with self.assertRaisesRegex(ValueError, "exactly"):
            release.adopt_signed_file(self.original, self.output, self.signer)
        extra.rename(self.signed)
        self.signed.write_bytes(self.output_bytes + b"trailing executable data")
        with self.assertRaisesRegex(ValueError, "unexpected PE"):
            release.adopt_signed_file(self.original, self.output, self.signer)
        self.assertEqual(self.original.read_bytes(), self.input_bytes)

    def test_mismatched_mode_cannot_adopt_a_file(self):
        with self.assertRaisesRegex(ValueError, "Only SignPath"):
            release.adopt_signed_file(self.original, self.output, Signer())

    def test_large_payload_is_compared_across_chunk_boundaries(self):
        payload = self.input_bytes + b"x" * (release.CHUNK + 17)
        self.original.write_bytes(payload)
        data = bytearray(payload)
        offset = (len(data) + 7) & ~7
        struct.pack_into("<II", data, 152 + 112 + 32, offset, 16)
        data += bytes(offset - len(data)) + self.output_bytes[-16:]
        self.signed.write_bytes(data)
        release.verify_signed_payload(self.original, self.signed)
        data[release.CHUNK + 4] ^= 1
        self.signed.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "payload bytes"):
            release.verify_signed_payload(self.original, self.signed)


class SignPathArtifactPolicyTests(unittest.TestCase):
    def test_configs_only_sign_exact_owned_exes_and_enforce_product_metadata(self):
        namespace = {"s": "http://signpath.io/artifact-configuration/v1"}
        folder = Path(__file__).resolve().parents[1] / "packaging/signpath"
        for slug, name in (("blockharbor-portable-v1", "BlockHarbor.exe"),
                           ("blockharbor-installer-v1", "BlockHarbor-Setup-${version}.exe")):
            with self.subTest(slug=slug):
                root = ET.parse(folder / (slug + ".xml")).getroot()
                files = root.findall("s:zip-file/s:pe-file", namespace)
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].attrib, {"path": name, "product-name": "BlockHarbor", "product-version": "${version}"})
                self.assertEqual(root.find("s:parameters/s:parameter", namespace).attrib, {"name": "version", "required": "true"})
                self.assertEqual(files[0].find("s:authenticode-sign", namespace).get("hash-algorithm"), "sha256")

    def test_native_acceptance_checks_the_actual_signed_scope_for_each_provider(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            setup, portable = root / "Setup.exe", root / "BlockHarbor.exe"
            setup.write_bytes(b"setup fixture")
            portable.write_bytes(b"verified portable fixture")
            fresh_install = smoke.test_fresh_install
            output = root / "fresh-install.json"

            def isolated_fresh_install(setup, portable, version, _output, *, signer):
                # Run the real main orchestration without overwriting the native
                # CI smoke receipt produced before unittest discovery.
                return fresh_install(setup, portable, version, output, signer=signer)

            for inline in (False, True):
                signer = Mock(enabled=True, inline=inline, mode="artifact" if inline else "signpath")

                def install(_setup, folder, **_kwargs):
                    folder.mkdir(exist_ok=True)
                    (folder / "BlockHarbor.exe").write_bytes(portable.read_bytes())
                    (folder / "Uninstall.exe").write_bytes(b"uninstaller fixture")

                def uninstall(path, folder):
                    path = Path(path)
                    self.assertEqual(path.name, "Uninstall.exe")
                    self.assertEqual(path.parent, folder)
                    (path.parent / "BlockHarbor.exe").unlink()

                argv = ["smoke_windows_release.py", "--setup", str(setup), "--portable", str(portable), "--version", "2.7.3"]
                with self.subTest(inline=inline), patch.object(sys, "argv", argv), \
                        patch.dict(os.environ, {"RUNNER_TEMP": str(root)}), \
                        patch.object(smoke, "ensure_ci"), patch.object(smoke.Signer, "from_environment", return_value=signer), \
                        patch.object(smoke, "install", side_effect=install), patch.object(smoke, "check_registry"), \
                        patch.object(smoke, "test_fresh_install", side_effect=isolated_fresh_install), \
                        patch.object(smoke, "wait_for_installer_readiness",
                                     side_effect=lambda _path, receipt: receipt.update(status="passed")) as readiness, \
                        patch.object(smoke, "test_runtime"), patch.object(smoke, "uninstall_owned", side_effect=uninstall), \
                        patch("builtins.print"):
                    smoke.main()
                verified = [Path(call.args[0]).resolve() for call in signer.verify.call_args_list]
                self.assertEqual(verified[:2], [setup.resolve(), portable.resolve()])
                self.assertEqual(verified[2].name, "BlockHarbor.exe")
                self.assertNotEqual(verified[2], portable.resolve())
                self.assertEqual([p.name for p in verified[3:]], ["Uninstall.exe", "Uninstall.exe"] if inline else [])
                readiness.assert_called_once()
                self.assertEqual(Path(readiness.call_args.args[0]).resolve(), verified[2])
                self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["status"], "passed")


if __name__ == "__main__":
    unittest.main()
