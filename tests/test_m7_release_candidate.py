"""The local M7 candidate must describe its actual portable/setup bytes."""

import copy
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import tools
import types
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from launcher import product
from tools import verify_m7_release_candidate as candidate
from tools import windows_resources, windows_signing
from tests.test_installer_localization import version_block
from tests.test_product_profiles import native_header


COMMIT = "a" * 40


def installer_resource(language, descriptions, *, version="3.0.1", product_name="BlockHarbor"):
    codepages = {1049: 1251, 1045: 1250, 2052: 936, 1041: 932, 1025: 1256}
    values = {"FileDescription": descriptions[language], "ProductName": product_name,
              "FileVersion": version, "ProductVersion": version}
    strings = [version_block(name, (value + "\0").encode("utf-16-le"), text=True)
               for name, value in values.items()]
    table = version_block(f"{language:04x}{codepages.get(language, 1252):04x}", children=strings)
    pairs = [(value, codepages.get(value, 1252)) for value in descriptions]
    translation = version_block("Translation", b"".join(struct.pack("<HH", *pair) for pair in pairs))
    major, minor, patch_number = map(int, version.split("."))
    # makensis 3.13 leaves dwStrucVersion zero in each localized RT_VERSION.
    fixed = struct.pack("<13I", 0xFEEF04BD, 0, (major << 16) | minor, patch_number << 16,
                        (major << 16) | minor, patch_number << 16, 0x3F, 0, 0x40004, 1, 0, 0, 0)
    return version_block("VS_VERSION_INFO", fixed, children=[
        version_block("StringFileInfo", children=[table]),
        version_block("VarFileInfo", children=[translation]),
    ])


class ReleaseCandidateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sources = self.root / "checkout"
        for name in candidate.SOURCE_NAMES:
            path = self.sources / name
            path.parent.mkdir(parents=True, exist_ok=True)
            original = candidate.ROOT / name
            path.write_bytes(original.read_bytes() if original.exists() else b"# concurrent owned source fixture\n")
        self.version_source = b'"""Candidate version fixture."""\nVERSION = "3.0.1"\nDATA_SCHEMA = 1\n'
        self.ui_source = b'<html><span data-app-version>3.0.1</span></html>\n'
        (self.sources / "launcher/version.py").write_bytes(self.version_source)
        (self.sources / "ui/index.html").write_bytes(self.ui_source)
        self.directory = self.root / "candidate"
        self.directory.mkdir()
        self.portable = self.directory / "BlockHarbor.exe"
        self.setup = self.directory / "BlockHarbor-Setup-3.0.1.exe"
        self.setup.write_bytes(native_header())
        self.package()
        catalog = candidate.verify_installer_languages.read_catalog()
        self.descriptions = {identifier: catalog[locale]["FileDescription"]
                             for locale, (_name, identifier) in candidate.verify_installer_languages.LANGUAGES.items()}
        self.enterContext(patch.object(candidate, "_commit", return_value=COMMIT))
        self.enterContext(patch.object(candidate.sys, "platform", "win32"))
        self.enterContext(patch.object(candidate.verify_installer_languages, "read_version_resources", side_effect=self.resources))
        self.enterContext(patch.object(candidate.windows_signing.Signer, "from_environment", return_value=windows_signing.Signer()))

    def package(self, *, profile="stable", build_id=COMMIT, version=None, ui=None, extra=()):
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("main.py", "# package fixture\n")
            archive.writestr(product.METADATA_PATH, product.encode_identity(product.make_identity(profile, build_id)))
            archive.writestr("launcher/version.py", self.version_source if version is None else version)
            archive.writestr("ui/index.html", self.ui_source if ui is None else ui)
            for name, raw in extra:
                archive.writestr(name, raw)
        raw = stream.getvalue()
        self.portable.write_bytes(native_header() + raw + struct.pack(
            "<Q32s16s", len(raw), hashlib.sha256(raw).digest(), b"BlockHarborPKG18"))

    def resources(self, path):
        if path.name == "BlockHarbor.exe":
            with patch.object(windows_resources, "VERSION", (3, 0, 1, 0)):
                return [(1, 1033, windows_resources.version_resource())]
        return [(1, language, installer_resource(language, self.descriptions)) for language in self.descriptions]

    def verify(self, **kwargs):
        return candidate.verify(self.directory, version="3.0.1", build_id=COMMIT,
                                root=self.sources, **kwargs)

    def assert_no_manifest(self):
        self.assertFalse((self.directory / "BlockHarbor-update.json").exists())
        self.assertFalse((self.directory / "public-release-assets.json").exists())

    def test_actual_local_manifest_and_three_updater_readers_keep_exact_bytes(self):
        original = {path.name: path.read_bytes() for path in (self.portable, self.setup)}
        report = self.verify()
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["packaged"]["profile"], "stable")
        self.assertEqual(report["packaged"]["buildId"], COMMIT)
        self.assertEqual(report["packaged"]["version"], "3.0.1")
        self.assertEqual(report["installerLanguages"], 10)
        self.assertEqual(report["nativeVersions"]["portable"]["fileVersion"], "3.0.1.0")
        self.assertEqual(report["updater"]["localReads"], 4)
        self.assertEqual(report["updater"]["networkRequests"], 0)
        self.assertFalse(report["manifest"]["rollbackSafe"])
        self.assertEqual(report["migration"], {"status": "NOT_RUN", "rollbackSafe": False})
        self.assertEqual(report["signatures"]["mode"], "none")
        self.assertEqual([row["status"] for row in report["signatures"]["files"]], ["NotSigned", "NotSigned"])
        self.assertFalse(report["limits"]["published"])
        self.assertEqual(report["limits"]["gameMain"], "NOT_RUN")
        for path in (self.portable, self.setup):
            self.assertEqual(path.read_bytes(), original[path.name])
        manifest = json.loads((self.directory / "BlockHarbor-update.json").read_bytes())
        self.assertEqual(manifest, report["manifest"])
        self.assertEqual(manifest["installer"]["sha256"], hashlib.sha256(original[self.setup.name]).hexdigest())
        self.assertEqual(json.loads((self.directory / "public-release-assets.json").read_bytes()),
                         ["BlockHarbor-Setup-3.0.1.exe", "BlockHarbor.exe", "BlockHarbor-update.json",
                          "BlockHarbor-signatures.json", "SHA256SUMS.txt"])
        path = self.root / "report.json"
        candidate._write_json(path, report)
        self.assertEqual(candidate.read_report(path, root=self.sources, expected_commit=COMMIT), report)

    def test_old_portable_cannot_be_relabelled_as_three(self):
        self.package(version=b'VERSION = "2.7.14"\nDATA_SCHEMA = 1\n')
        with self.assertRaisesRegex(ValueError, "Portable runtime version"):
            self.verify()
        self.assert_no_manifest()

    def test_development_or_other_commit_never_enters_stable_candidate(self):
        for profile, build_id in (("development", COMMIT), ("stable", "b" * 40), ("stable", "")):
            with self.subTest(profile=profile, build_id=build_id):
                self.package(profile=profile, build_id=build_id)
                with self.assertRaisesRegex(ValueError, "exact stable profile"):
                    self.verify()
                self.assert_no_manifest()

    def test_static_fallback_and_payload_source_must_match(self):
        for raw in (b'<span data-app-version>2.7.14</span>',
                    b'<span data-app-version>3.0.1</span><span data-app-version>3.0.1</span>'):
            with self.subTest(raw=raw):
                (self.sources / "ui/index.html").write_bytes(raw)
                self.package(ui=raw)
                with self.assertRaisesRegex(ValueError, "Static UI version"):
                    self.verify()
                self.assert_no_manifest()
        (self.sources / "ui/index.html").write_bytes(self.ui_source)
        self.package(ui=self.ui_source + b'<!-- changed after build -->')
        with self.assertRaisesRegex(ValueError, "Packaged source differs"):
            self.verify()

    def test_ambiguous_package_member_and_computed_version_are_rejected(self):
        self.package(extra=[("ui/INDEX.html", self.ui_source)])
        with self.assertRaisesRegex(ValueError, "ambiguous packaged source"):
            self.verify()
        self.package(version=b'VERSION = "3.0." + "0"\nDATA_SCHEMA = 1\n')
        with self.assertRaisesRegex(ValueError, "unique literal"):
            self.verify()
        self.assert_no_manifest()

    def test_wrong_setup_version_and_development_pe_name_are_rejected(self):
        for version, name in (("2.7.14", "BlockHarbor"), ("3.0.1", "BlockHarbor Development")):
            with self.subTest(version=version, name=name):
                def resource(path):
                    if path.name == "BlockHarbor.exe":
                        return self.resources(path)
                    return [(1, language, installer_resource(language, self.descriptions,
                                                              version=version, product_name=name))
                            for language in self.descriptions]
                with patch.object(candidate.verify_installer_languages, "read_version_resources", side_effect=resource):
                    with self.assertRaisesRegex(ValueError, "Native"):
                        self.verify()
                self.assert_no_manifest()

    def test_nsis_and_portable_fixed_resource_headers_are_checked_separately(self):
        def read(path, installer, word, value):
            rows = self.resources(path)
            name, language, raw = rows[-1]
            fixed = candidate.verify_installer_languages.parse_version_block(raw)["value"]
            changed = bytearray(raw)
            struct.pack_into("<I", changed, raw.index(fixed) + word * 4, value)
            rows[-1] = (name, language, bytes(changed))
            with patch.object(candidate.verify_installer_languages, "read_version_resources", return_value=rows):
                return candidate._native_versions(path, installer=installer)

        for structure in (0, 0x10000):
            self.assertEqual(read(self.setup, True, 1, structure)["resources"], 10)
        with self.assertRaisesRegex(ValueError, "Native fixed"):
            read(self.portable, False, 1, 0)
        for path, installer in ((self.setup, True), (self.portable, False)):
            for word, value in ((0, 0), (1, 0x20000), (2, 2 << 16), (3, 1), (4, 2 << 16), (5, 1)):
                with self.subTest(installer=installer, word=word), self.assertRaisesRegex(ValueError, "Native fixed"):
                    read(path, installer, word, value)

    def test_missing_language_and_old_portable_fixed_version_are_rejected(self):
        with patch.object(candidate.verify_installer_languages, "read_version_resources",
                          side_effect=lambda path: self.resources(path)[:-1]):
            with self.assertRaisesRegex(ValueError, "languages"):
                self.verify()
        def old_resource(path):
            if path.name == "BlockHarbor.exe":
                with patch.object(windows_resources, "VERSION", (2, 7, 14, 0)):
                    return [(1, 1033, windows_resources.version_resource())]
            return self.resources(path)
        with patch.object(candidate.verify_installer_languages, "read_version_resources", side_effect=old_resource):
            with self.assertRaisesRegex(ValueError, "fixed file/product version"):
                self.verify()
        self.assert_no_manifest()

    def test_x86_installer_is_rejected_even_with_matching_version_resources(self):
        raw = bytearray(self.setup.read_bytes())
        offset = struct.unpack_from("<I", raw, 0x3C)[0]
        struct.pack_into("<H", raw, offset + 4, 0x14C)
        self.setup.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "x64 Windows"):
            self.verify()
        self.assert_no_manifest()

    def test_non_native_or_wrong_checkout_cannot_claim_windows_proof(self):
        with patch.object(candidate.sys, "platform", "linux"):
            with self.assertRaisesRegex(ValueError, "native Windows"):
                self.verify()
        with patch.object(candidate, "_commit", return_value="b" * 40):
            with self.assertRaisesRegex(ValueError, "checkout HEAD"):
                self.verify()
        self.assert_no_manifest()

    def test_preexisting_metadata_or_extra_executable_is_not_overwritten(self):
        for name in ("BlockHarbor-update.json", "old.exe"):
            path = self.directory / name
            path.write_bytes(b"keep")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "only the two new executables"):
                self.verify()
            self.assertEqual(path.read_bytes(), b"keep")
            path.unlink()

    def test_invalid_authenticode_result_is_not_written_as_publishable_metadata(self):
        actual = windows_signing.signature_info(self.setup)
        actual["status"] = "Invalid:0x800b0100"
        with patch.object(windows_signing, "signature_info", return_value=actual):
            with self.assertRaisesRegex(ValueError, "invalid embedded signature"):
                self.verify()
        self.assert_no_manifest()

    def test_changed_input_after_download_preparation_rejects_report(self):
        original = candidate.prepare_release_downloads.prepare
        def mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            self.setup.write_bytes(self.setup.read_bytes() + b"changed")
            return result
        with patch.object(candidate.prepare_release_downloads, "prepare", side_effect=mutate):
            with self.assertRaisesRegex(ValueError, "bytes or source changed"):
                self.verify()

    def test_reader_rejects_missing_checks_wrong_hashes_and_invented_scope(self):
        report = self.verify()
        changes = [
            lambda r: r["checks"].pop(),
            lambda r: r["checks"][0].update(status="SKIP"),
            lambda r: r["sourceSha256"].update({"launcher/version.py": "b" * 64}),
            lambda r: r.update(sourceCommit="b" * 40),
            lambda r: r["artifacts"]["installer"].update(sha256="b" * 64),
            lambda r: r["manifest"].update(rollbackSafe=True),
            lambda r: r["manifest"].update(rollbackSafe=0),
            lambda r: r["nativeVersions"]["portable"].update(resources=True),
            lambda r: r.update(nativeVersions=None),
            lambda r: r["updater"].update(networkRequests=False),
            lambda r: r["migration"].update(rollbackSafe=0),
            lambda r: r["signatures"]["files"][0].update(status="Valid"),
            lambda r: r["signatures"].update(mode=[]),
            lambda r: r["limits"].update(gameMain="PASS"),
            lambda r: r["limits"].update(published=True),
            lambda r: r.update(extra="unrecognized"),
        ]
        for index, change in enumerate(changes):
            value = copy.deepcopy(report)
            change(value)
            with self.subTest(index=index), self.assertRaises(ValueError):
                candidate.validate_report(value, root=self.sources, expected_commit=COMMIT)

    def test_bounded_reader_rejects_duplicate_keys_oversize_and_source_drift(self):
        report = self.verify()
        path = self.root / "receipt.json"
        raw = json.dumps(report)
        path.write_text(raw[:-1] + ', "status": "PASS"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON"):
            candidate.read_report(path, root=self.sources)
        path.write_bytes(b" " * (candidate.MAX_REPORT + 1))
        with self.assertRaisesRegex(ValueError, "bounded regular file"):
            candidate.read_report(path, root=self.sources)
        path.write_text(raw, encoding="utf-8")
        (self.sources / "tools/release_update_manifest.py").write_text("# altered producer\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source hashes differ"):
            candidate.read_report(path, root=self.sources)

    def test_reader_binds_stable_activation_and_actual_packaged_callers(self):
        report = self.verify()
        for name in ("main.py", "launcher/product.py", "launcher/room_transport.py", "ui/app.js",
                     "tools/build_windows.py", "tools/public_steam_policy.py", "tools/smoke_windows_release.py"):
            with self.subTest(source=name):
                self.assertIn(name, report["sourceSha256"])
                path = self.sources / name
                original = path.read_bytes()
                path.write_bytes(original + b"\n# caller changed after verification\n")
                try:
                    with self.assertRaisesRegex(ValueError, "source hashes differ"):
                        candidate.validate_report(report, root=self.sources)
                finally:
                    path.write_bytes(original)

    def test_rollback_cannot_be_enabled_without_full_native_evidence(self):
        report = self.verify()
        report["migration"] = {"status": "PASS", "rollbackSafe": True, "sourceCommit": COMMIT,
                               "reportSha256": "a" * 64, "reportBytes": 100,
                               "scope": "controlled-owned-data-fixtures"}
        report["manifest"]["rollbackSafe"] = True
        with self.assertRaisesRegex(ValueError, "native rollback proof binding"):
            candidate.validate_report(report, root=self.sources)

    def test_native_report_reader_receives_exact_binaries_and_required_rollback(self):
        path = self.root / "native.json"
        path.write_text('{"sourceCommit": "' + COMMIT + '"}', encoding="utf-8")
        records = {"installer": candidate._record(self.setup), "portable": candidate._record(self.portable)}
        fake = types.ModuleType("tools.smoke_windows_m7_upgrade")
        calls = []
        def read_report(actual_path, **kwargs):
            calls.append((actual_path, kwargs))
            return {"sourceCommit": COMMIT}
        fake.read_report = read_report
        # This tests delegation only; the native tool's own suite verifies its
        # report schema, real migration and rollback acceptance semantics.
        with patch.dict("sys.modules", {"tools.smoke_windows_m7_upgrade": fake}), \
                patch.object(tools, "smoke_windows_m7_upgrade", fake, create=True):
            result = candidate._migration(path, self.sources, COMMIT, records)
        self.assertTrue(result["rollbackSafe"])
        self.assertEqual(result["reportSha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(calls, [(path, {"root": self.sources, "expected_commit": COMMIT,
                                       "expected_setup_sha256": records["installer"]["sha256"],
                                       "expected_portable_sha256": records["portable"]["sha256"],
                                       "require_rollback": True, "require_windows": True})])

    def test_real_native_reader_rejects_incomplete_success_without_starting_migration(self):
        from tools import smoke_windows_m7_upgrade as native
        path = self.root / "incomplete-native.json"
        path.write_text(json.dumps({"format": native.FORMAT, "status": "passed", "sourceCommit": COMMIT}), encoding="utf-8")
        records = {"installer": candidate._record(self.setup), "portable": candidate._record(self.portable)}
        with patch.object(native, "read_report", wraps=native.read_report) as reader, \
                patch.object(native, "run", side_effect=AssertionError("A proof reader must never execute migration")) as run:
            with self.assertRaisesRegex(ValueError, "Incomplete M7 native upgrade report"):
                candidate._migration(path, self.sources, COMMIT, records)
            reader.assert_called_once_with(path, root=self.sources, expected_commit=COMMIT,
                                           expected_setup_sha256=records["installer"]["sha256"],
                                           expected_portable_sha256=records["portable"]["sha256"],
                                           require_rollback=True, require_windows=True)
            run.assert_not_called()

    def test_reader_revalidates_embedded_native_proof_instead_of_trusting_summary(self):
        report = self.verify()
        evidence = {"sourceCommit": COMMIT, "invalid": "fixture"}
        raw = json.dumps(evidence).encode("utf-8")
        report["migration"] = {"status": "PASS", "rollbackSafe": True, "sourceCommit": COMMIT,
                               "reportSha256": hashlib.sha256(raw).hexdigest(), "reportBytes": len(raw),
                               "scope": "controlled-owned-data-fixtures", "originalJson": raw.decode("utf-8"),
                               "evidence": evidence}
        fake = types.ModuleType("tools.smoke_windows_m7_upgrade")
        calls = []
        def validate_report(actual, **kwargs):
            calls.append((actual, kwargs))
            raise ValueError("Incomplete native rollback cycle")
        fake.validate_report = validate_report
        with patch.dict("sys.modules", {"tools.smoke_windows_m7_upgrade": fake}), \
                patch.object(tools, "smoke_windows_m7_upgrade", fake, create=True):
            with self.assertRaisesRegex(ValueError, "Incomplete native rollback cycle"):
                candidate.validate_report(report, root=self.sources, expected_commit=COMMIT)
        self.assertEqual(calls, [(evidence, {"root": self.sources, "expected_commit": COMMIT,
                                             "expected_setup_sha256": report["artifacts"]["installer"]["sha256"],
                                             "expected_portable_sha256": report["artifacts"]["portable"]["sha256"],
                                             "require_rollback": True, "require_windows": True})])

    def test_reader_binds_native_original_bytes_to_embedded_evidence(self):
        report = self.verify()
        evidence = {"sourceCommit": COMMIT, "status": "passed", "native": True}
        raw = json.dumps(evidence).encode("utf-8")
        report["migration"] = {"status": "PASS", "rollbackSafe": True, "sourceCommit": COMMIT,
                               "reportSha256": hashlib.sha256(raw).hexdigest(), "reportBytes": len(raw),
                               "scope": "controlled-owned-data-fixtures", "originalJson": raw.decode("utf-8"),
                               "evidence": evidence}
        for change, message in (
            (lambda value: value.update(reportSha256="b" * 64), "recorded identity"),
            (lambda value: value.update(reportBytes=len(raw) + 1), "recorded identity"),
            (lambda value: value.update(originalJson=raw.decode("utf-8") + " "), "recorded identity"),
            (lambda value: value["evidence"].update(status="failed"), "original JSON"),
            (lambda value: value["evidence"].update(native=1), "original JSON"),
        ):
            changed = copy.deepcopy(report)
            change(changed["migration"])
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                candidate.validate_report(changed, root=self.sources)

    def test_candidate_workflow_does_not_expand_release_branches_or_write_permissions(self):
        from tests.test_ci_security_gates import field, job, workflow
        release = workflow("release.yml")
        condition = ("github.repository == 'dedt1mon/BlockHarbor' && (github.ref == 'refs/heads/main' "
                     "|| startsWith(github.ref, 'refs/heads/preview/') "
                     "|| startsWith(github.ref, 'refs/heads/feature/platform-installers-'))")
        for name in ("security", "tests", "windows-session-records", "release"):
            self.assertEqual(field(job(release, name), "if"), condition)
        trigger = release.split("\npermissions:\n", 1)[0]
        self.assertIn("branches: [main, 'preview/**', 'feature/platform-installers-*']", trigger)
        self.assertNotIn("develop", trigger)
        audit = workflow("audit-validation.yml")
        self.assertIn("\npermissions:\n  contents: read\n", audit)
        self.assertNotRegex(audit, r"(?m)^\s+[\w-]+: write\s*$")
        self.assertNotIn("gh release create", audit)
        self.assertNotIn("GH_TOKEN:", audit)


if __name__ == "__main__":
    unittest.main()
