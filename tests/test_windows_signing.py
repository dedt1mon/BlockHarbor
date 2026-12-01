"""Production signing must fail closed and preserve upstream identities."""

import json
import base64
import ctypes
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tools import windows_signing as signing


class WindowsSigningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "BlockHarbor.exe"
        self.file.write_bytes(b"test executable")
        self.tool = self.root / "signtool.exe"
        self.tool.touch()
        self.dlib = self.root / "Azure.CodeSigning.Dlib.dll"
        self.dlib.touch()
        self.metadata = self.root / "metadata.json"
        self.metadata.write_text(json.dumps({"Endpoint": "https://weu.codesigning.azure.net",
                                            "CodeSigningAccountName": "publisher-account",
                                            "CertificateProfileName": "public-profile"}), encoding="utf-8")
        self.env = {"BLOCKHARBOR_SIGN_MODE": "artifact", "BLOCKHARBOR_SIGNTOOL": str(self.tool),
                    "BLOCKHARBOR_SIGN_DLIB": str(self.dlib), "BLOCKHARBOR_SIGN_METADATA": str(self.metadata),
                    "BLOCKHARBOR_SIGN_SUBJECT": "CN=Test Publisher, C=US"}
        self.info = {"status": "Valid", "subject": self.env["BLOCKHARBOR_SIGN_SUBJECT"],
                     "issuer": "CN=Public Issuing CA", "thumbprint": "A" * 40,
                     "timestamp": True, "type": "Authenticode"}

    def success(self, command, **kwargs):
        return subprocess.CompletedProcess(command, 0, "", "")

    def test_unsigned_default_never_invokes_a_signer_or_changes_a_file(self):
        with patch.object(signing, "_run", side_effect=AssertionError("unexpected signing")), \
                patch.object(signing, "signature_info", side_effect=AssertionError("unexpected inspection")):
            signer = signing.Signer.from_environment({})
            signer.sign(self.file)
            signer.sign_runtime(self.root)
        self.assertEqual(self.file.read_bytes(), b"test executable")
        self.assertFalse(signer.enabled)

    def test_explicit_signing_never_silently_accepts_missing_identity(self):
        for key in ("BLOCKHARBOR_SIGN_SUBJECT", "BLOCKHARBOR_SIGN_DLIB", "BLOCKHARBOR_SIGN_METADATA"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                signing.Signer.from_environment({k: v for k, v in self.env.items() if k != key})
        with self.assertRaises(ValueError):
            signing.Signer.from_environment({"BLOCKHARBOR_SIGN_MODE": "pretend-signed"})

    def test_artifact_credentials_are_external_and_the_endpoint_cannot_be_retargeted(self):
        signer = signing.Signer.from_environment(self.env)
        command = signer.command(self.file)
        self.assertIn("/dlib", command)
        self.assertIn("/dmdf", command)
        self.assertNotIn("/p", command)
        self.assertNotIn("/f", command)
        self.assertEqual(command[-1], str(self.file.resolve()))
        original = json.loads(self.metadata.read_text())
        for change in ({"Endpoint": "https://codesigning.azure.net.evil.invalid"},
                       {"Endpoint": "https://weu.codesigning.azure.net/?secret=value"},
                       {"ClientSecret": "never-write-this"}):
            with self.subTest(change=change):
                self.metadata.write_text(json.dumps({**original, **change}))
                with self.assertRaises(ValueError):
                    signing.Signer.from_environment(self.env)

    def test_ca_certificate_store_keeps_the_private_key_in_its_provider(self):
        env = {"BLOCKHARBOR_SIGN_MODE": "store", "BLOCKHARBOR_SIGNTOOL": str(self.tool),
               "BLOCKHARBOR_SIGN_SUBJECT": self.info["subject"], "BLOCKHARBOR_SIGN_THUMBPRINT": "A" * 40,
               "BLOCKHARBOR_SIGN_TIMESTAMP": "https://timestamp.example.com", "BLOCKHARBOR_SIGN_STORE_LOCATION": "LocalMachine"}
        signer = signing.Signer.from_environment(env)
        command = signer.command(self.file)
        self.assertIn("/sha1", command)
        self.assertIn("/sm", command)
        self.assertNotIn("/f", command)
        self.assertNotIn("/p", command)
        with patch.object(signing, "_run", side_effect=self.success), patch.object(signing, "signature_info", return_value={**self.info, "thumbprint": "B" * 40}):
            with self.assertRaisesRegex(RuntimeError, "thumbprint"):
                signer.verify(self.file)

    def test_signing_is_followed_by_chain_timestamp_and_publisher_verification(self):
        signer = signing.Signer.from_environment(self.env)
        with patch.object(signing, "_run", side_effect=self.success) as run, \
                patch.object(signing, "signature_info", return_value=self.info), patch("builtins.print"):
            signer.sign(self.file)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual([command[1] for command in commands], ["sign", "verify"])
        self.assertIn("/pa", commands[1])
        self.assertIn("/all", commands[1])
        self.assertIn("/tw", commands[1])

    def test_warnings_and_provider_failures_are_fatal_without_leaking_diagnostics(self):
        signer = signing.Signer.from_environment(self.env)
        for code in (1, 2):
            with self.subTest(code=code), patch.object(signing, "_run", return_value=subprocess.CompletedProcess([], code, "ACCESS_TOKEN_SECRET", "credential diagnostic")):
                with self.assertRaises(RuntimeError) as error:
                    signer.sign(self.file)
                self.assertNotIn("ACCESS_TOKEN_SECRET", str(error.exception))
                self.assertNotIn("credential diagnostic", str(error.exception))
        with patch.object(signing, "_run", return_value=subprocess.CompletedProcess([], 2, "", "")):
            with self.assertRaisesRegex(RuntimeError, "verification failed"):
                signer.verify(self.file)

    def test_valid_status_alone_does_not_bypass_identity_or_timestamp(self):
        signer = signing.Signer.from_environment(self.env)
        for change in ({"subject": "CN=Different Publisher"}, {"timestamp": False},
                       {"issuer": self.info["subject"]}, {"status": "HashMismatch"},
                       {"type": "Catalog"}):
            with self.subTest(change=change), patch.object(signing, "_run", side_effect=self.success), \
                    patch.object(signing, "signature_info", return_value={**self.info, **change}):
                with self.assertRaises(RuntimeError):
                    signer.verify(self.file)

    def test_valid_vendor_signature_is_preserved_but_invalid_signature_is_not_overwritten(self):
        signer = signing.Signer.from_environment(self.env)
        vendor = {**self.info, "subject": "CN=Upstream Vendor", "timestamp": False}
        with patch.object(signing, "_run", side_effect=self.success) as run, \
                patch.object(signing, "signature_info", return_value=vendor):
            signer.sign(self.file, preserve_vendor=True)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["verify"])
        with patch.object(signing, "_run", side_effect=AssertionError("must not replace vendor signature")), \
                patch.object(signing, "signature_info", return_value={"status": "HashMismatch"}):
            with self.assertRaisesRegex(RuntimeError, "invalid vendor"):
                signer.sign(self.file, preserve_vendor=True)

    def test_report_labels_unsigned_bytes_without_claiming_publisher_trust(self):
        output = self.root / "signatures.json"
        with patch.object(signing, "signature_info", return_value={"status": "NotSigned", "subject": None, "timestamp": False}):
            signing.write_report([self.file], output, signing.Signer())
        report = json.loads(output.read_text())
        self.assertEqual(report["mode"], "none")
        self.assertEqual(report["files"][0]["status"], "NotSigned")
        self.assertIsNone(report["files"][0]["subject"])
        self.assertEqual(len(report["files"][0]["sha256"]), 64)

    def test_unexpected_catalog_information_cannot_authorize_replacing_an_embedded_signature(self):
        signer = signing.Signer.from_environment(self.env)
        catalog = {**self.info, "subject": "CN=Upstream Vendor", "type": "Catalog"}
        with patch.object(signing, "_run", side_effect=AssertionError("must not replace vendor signature")), \
                patch.object(signing, "signature_info", return_value=catalog):
            with self.assertRaisesRegex(RuntimeError, "invalid vendor"):
                signer.sign(self.file, preserve_vendor=True)


class EmbeddedSignatureInspectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "vendor.dll"
        self.metadata = {"subject": "CN=Original Vendor", "issuer": "CN=Public CA", "thumbprint": "A" * 40}

    def pe(self, *, embedded=True, x64=True):
        data = bytearray(512)
        data[:2] = b"MZ"
        struct.pack_into("<I", data, 0x3C, 128)
        data[128:132] = b"PE\0\0"
        struct.pack_into("<H", data, 148, 240 if x64 else 224)
        struct.pack_into("<H", data, 152, 0x20B if x64 else 0x10B)
        struct.pack_into("<I", data, 152 + 60, 512)
        directory = 112 if x64 else 96
        struct.pack_into("<I", data, 152 + directory - 4, 16)
        if embedded:
            struct.pack_into("<II", data, 152 + directory + 32, 512, 16)
            data += struct.pack("<IHH", 13, 0x200, 2) + b"dummy" + bytes(3)
        return data

    def test_pe32_and_pe32plus_inspection_distinguishes_the_actual_embedded_table(self):
        for x64 in (False, True):
            for embedded in (False, True):
                with self.subTest(x64=x64, embedded=embedded):
                    self.path.write_bytes(self.pe(embedded=embedded, x64=x64))
                    self.assertEqual(signing._has_embedded_signature(self.path), embedded)

    def test_absent_embedded_signature_is_unsigned_even_on_a_catalog_signed_host(self):
        self.path.write_bytes(self.pe(embedded=False))
        with patch.object(signing, "_embedded_trust", side_effect=AssertionError("no embedded signature")), \
                patch.object(signing, "_run", side_effect=AssertionError("must not query host catalog")):
            info = signing.signature_info(self.path)
        self.assertEqual(info["status"], "NotSigned")
        self.assertIsNone(info["subject"])
        self.assertIsNone(info["type"])

    def test_malformed_table_is_rejected_instead_of_being_resigned_as_unsigned(self):
        changes = (
            lambda b: struct.pack_into("<I", b, 152 + 144, 0),
            lambda b: struct.pack_into("<I", b, 152 + 144, 256),
            lambda b: struct.pack_into("<I", b, 152 + 144, 513),
            lambda b: struct.pack_into("<I", b, 152 + 148, 0xFFFFFFFF),
            lambda b: struct.pack_into("<I", b, 512, 0),
            lambda b: struct.pack_into("<I", b, 512, 100),
            lambda b: struct.pack_into("<H", b, 518, 1),
            lambda b: b.__setitem__(-1, 1),
        )
        for index, mutate in enumerate(changes):
            with self.subTest(case=index):
                data = self.pe()
                mutate(data)
                self.path.write_bytes(data)
                with patch.object(signing, "_embedded_trust") as trust, self.assertRaises(ValueError):
                    signing.signature_info(self.path)
                trust.assert_not_called()

    def test_vendor_embedded_signature_is_preserved_without_using_catalog_identity(self):
        self.path.write_bytes(self.pe())
        signer = signing.Signer("artifact", self.root / "signtool.exe", "CN=Our Publisher")
        with patch.object(signing, "_embedded_trust", return_value=(0, b"embedded vendor certificate", True)), \
                patch.object(signing, "_certificate_info", return_value=self.metadata) as metadata, \
                patch.object(signing, "_run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            signer.sign(self.path, preserve_vendor=True)
        self.assertEqual([call.args[0][1] for call in run.call_args_list], ["verify"])
        self.assertNotIn("/a", run.call_args.args[0])
        self.assertTrue(all(call.args[0] == b"embedded vendor certificate" for call in metadata.call_args_list))
        self.assertEqual(self.path.read_bytes(), self.pe())

    def test_invalid_embedded_signature_is_not_hidden_by_a_trusted_catalog(self):
        self.path.write_bytes(self.pe())
        signer = signing.Signer("artifact", self.root / "signtool.exe", "CN=Our Publisher")
        with patch.object(signing, "_embedded_trust", return_value=(0x800B0100, None, False)), \
                patch.object(signing, "_run", side_effect=AssertionError("invalid embedded signature must not be signed")):
            info = signing.signature_info(self.path)
            self.assertEqual(info["status"], "Invalid:0x800B0100")
            with self.assertRaisesRegex(RuntimeError, "invalid vendor"):
                signer.sign(self.path, preserve_vendor=True)

    def test_catalog_only_file_receives_an_embedded_signature_and_verifies_its_own_publisher(self):
        self.path.write_bytes(self.pe(embedded=False))
        signer = signing.Signer("artifact", self.root / "signtool.exe", self.metadata["subject"])

        def run(command, **kwargs):
            if command[1] == "sign":
                self.path.write_bytes(self.pe())
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.object(signing, "_run", side_effect=run) as invoke, \
                patch.object(signing, "_embedded_trust", return_value=(0, b"our certificate", True)), \
                patch.object(signing, "_certificate_info", return_value=self.metadata), patch("builtins.print"):
            signer.sign(self.path, preserve_vendor=True)
        self.assertEqual([call.args[0][1] for call in invoke.call_args_list], ["sign", "verify"])
        self.assertTrue(signing._has_embedded_signature(self.path))

    def test_certificate_metadata_decodes_only_the_verified_provider_certificate(self):
        with patch.object(signing, "_run", return_value=subprocess.CompletedProcess([], 0, json.dumps(self.metadata), "")) as run:
            self.assertEqual(signing._certificate_info(b"public DER certificate"), self.metadata)
        self.assertNotIn("Get-AuthenticodeSignature", run.call_args.args[0][-1])
        self.assertNotIn("vendor.dll", run.call_args.args[0][-1])
        self.assertEqual(base64.b64decode(run.call_args.kwargs["input"]), b"public DER certificate")
        with patch.object(signing, "_run", return_value=subprocess.CompletedProcess([], 1, "SECRET PROVIDER OUTPUT", "SECRET")):
            with self.assertRaises(RuntimeError) as error:
                signing._certificate_info(b"public DER certificate")
        self.assertNotIn("SECRET", str(error.exception))

    def native_provider(self, status=0):
        raw = ctypes.create_string_buffer(b"exact embedded certificate")
        context = signing._CertificateContext(1, ctypes.addressof(raw), len(raw.value), None, None)
        certificate = signing._ProviderCertificate(ctypes.sizeof(signing._ProviderCertificate), ctypes.pointer(context))
        primary, counter = signing._ProviderSigner(), signing._ProviderSigner()
        primary.certificates = counter.certificates = 1
        api = SimpleNamespace(WinVerifyTrust=Mock(), WTHelperProvDataFromStateData=Mock(return_value=0x123456789),
                              WTHelperGetProvSignerFromChain=Mock(side_effect=lambda p, i, is_counter, c: ctypes.pointer(counter if is_counter else primary)),
                              WTHelperGetProvCertFromChain=Mock(return_value=ctypes.pointer(certificate)))
        actions = []

        def verify(hwnd, policy, pointer):
            data = ctypes.cast(pointer, ctypes.POINTER(signing._WintrustData)).contents
            actions.append(data.action)
            self.assertEqual(data.choice, 1)  # WTD_CHOICE_FILE, never WTD_CHOICE_CATALOG.
            self.assertEqual(data.ui, 2)
            self.assertEqual(data.flags, 0x80)
            self.assertEqual(data.file.contents.path, str(self.path.resolve()))
            if data.action == 1:
                data.state = 0x123456788
                return status
            self.assertEqual(data.state, 0x123456788)
            return 0

        api.WinVerifyTrust.side_effect = verify
        # Keep all native buffers alive until the simulated provider closes.
        api.buffers = (raw, context, certificate, primary, counter)
        return api, actions

    def test_native_trust_uses_embedded_file_signer_and_releases_state_after_success_or_error(self):
        for status in (0, -2146762487):
            api, actions = self.native_provider(status)
            with self.subTest(status=status), patch.object(signing.sys, "platform", "win32"), \
                    patch.object(signing.ctypes, "WinDLL", return_value=api, create=True):
                actual, raw, timestamp = signing._embedded_trust(self.path)
            self.assertEqual(actual, status & 0xFFFFFFFF)
            self.assertEqual(raw, b"exact embedded certificate")
            self.assertTrue(timestamp)
            self.assertEqual(actions, [1, 2])
            self.assertEqual(api.WTHelperProvDataFromStateData.call_args.args, (0x123456788,))
        api, actions = self.native_provider()
        api.buffers[1].size = 2 * 1024 * 1024
        with patch.object(signing.sys, "platform", "win32"), \
                patch.object(signing.ctypes, "WinDLL", return_value=api, create=True), self.assertRaises(RuntimeError):
            signing._embedded_trust(self.path)
        self.assertEqual(actions, [1, 2])

    def test_native_structures_keep_windows_pointer_widths_and_field_alignment(self):
        x64 = ctypes.sizeof(ctypes.c_void_p) == 8
        self.assertEqual(ctypes.sizeof(signing._WintrustFile), 32 if x64 else 16)
        self.assertEqual(ctypes.sizeof(signing._WintrustData), 88 if x64 else 52)
        self.assertEqual(signing._WintrustData.state.offset, 56 if x64 else 32)
        self.assertEqual(signing._ProviderSigner.countersigners.offset, 44 if x64 else 32)
        self.assertEqual(signing._ProviderCertificate.certificate.offset, 8 if x64 else 4)
        self.assertEqual(ctypes.sizeof(signing._CertificateContext), 40 if x64 else 20)


if __name__ == "__main__":
    unittest.main()
