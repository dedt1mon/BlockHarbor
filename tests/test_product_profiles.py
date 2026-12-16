"""The selected product must survive packaging without mixing writable roots."""

from dataclasses import replace
from contextlib import redirect_stderr
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from launcher import product, version
from tools import product_identity as packaging
from tools import windows_resources


COMMIT = "0123456789abcdef0123456789abcdef01234567"


def native_header():
    data = bytearray(512)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 0x80)
    data[0x80:0x86] = b"PE\0\0\x64\x86"
    struct.pack_into("<H", data, 0x80 + 20, 240)
    struct.pack_into("<H", data, 0x80 + 24, 0x20B)
    struct.pack_into("<I", data, 0x80 + 24 + 60, 512)
    struct.pack_into("<I", data, 0x80 + 24 + 108, 16)
    return bytes(data)


class ProductIdentityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def package(self, entries):
        stream = io.BytesIO()
        with ZipFile(stream, "w") as archive:
            archive.writestr("main.py", "# fixture")
            for name, data in entries:
                archive.writestr(name, data)
        data = stream.getvalue()
        target = self.root / "BlockHarbor.exe"
        target.write_bytes(native_header() + data + struct.pack(
            "<Q32s16s", len(data), hashlib.sha256(data).digest(), b"BlockHarborPKG18"))
        return target

    def test_validated_identity_round_trip_and_historical_stable(self):
        for name in ("stable", "development"):
            identity = product.make_identity(name, COMMIT)
            path = self.package([(product.METADATA_PATH, product.encode_identity(identity))])
            self.assertEqual(packaging.read_packaged_identity(path), identity)
        self.assertEqual(packaging.read_packaged_identity(self.package([])), product.make_identity("stable"))

    def test_unknown_malformed_or_path_bearing_identity_never_becomes_stable(self):
        values = [
            {}, [], {"schema": True, "profile": "stable", "buildId": ""},
            {"schema": 2, "profile": "stable", "buildId": ""},
            {"schema": 1, "profile": "../BlockHarbor", "buildId": COMMIT},
            {"schema": 1, "profile": "development", "buildId": ""},
            {"schema": 1, "profile": "development", "buildId": "HEAD"},
            {"schema": 1, "profile": "development", "buildId": COMMIT.upper()},
            {"schema": 1, "profile": "stable", "buildId": None},
            {"schema": 1, "profile": "stable", "buildId": "", "dataRoot": "elsewhere"},
        ]
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                packaging.read_packaged_identity(self.package([
                    (product.METADATA_PATH, json.dumps(value).encode("utf-8"))]))
        for data in (b"{bad", b"\xff", b"{}" + b" " * 4097,
                     b'{"schema":1,"schema":1,"profile":"stable","buildId":""}'):
            with self.subTest(data=data[:40]), self.assertRaises(ValueError):
                product.decode_identity(data)

    def test_case_collisions_and_duplicate_members_are_rejected(self):
        data = product.encode_identity(product.make_identity("development", COMMIT))
        for names in ([product.METADATA_PATH.upper()],
                      [product.METADATA_PATH, product.METADATA_PATH.upper()]):
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "Ambiguous"):
                packaging.read_packaged_identity(self.package([(name, data) for name in names]))

    def test_writable_identities_and_native_constants_are_separate_and_fixed(self):
        stable, dev = (product.get_profile(name) for name in ("stable", "development"))
        for field in ("data_directory", "app_registry_key", "uninstall_registry_key",
                      "app_user_model_id", "shortcut_name", "shortcut_group", "installer_mutex",
                      "bootstrap_mutex_prefix", "credential_prefix", "window_class"):
            self.assertNotEqual(getattr(stable, field), getattr(dev, field), field)
        stable_source = packaging.go_identity_source(stable)
        self.assertEqual((packaging.PROJECT / "tools/product_identity.go").read_text("utf-8"), stable_source)
        source = packaging.go_identity_source(dev)
        self.assertRegex(source, r'productDataDirectory\s*= "BlockHarbor-Dev"')
        self.assertRegex(source, r'productAppUserModelID\s*= "BlockHarbor.Development"')
        malicious = replace(dev, data_directory="../BlockHarbor")
        with self.assertRaises(ValueError):
            packaging.go_identity_source(malicious)
        with self.assertRaises(ValueError):
            product.encode_identity(product.BuildIdentity(malicious, COMMIT))

    def test_source_default_and_missing_or_damaged_metadata(self):
        missing = self.root / "_build_profile.json"
        with patch.dict("os.environ", {"BLOCKHARBOR_BUILD_PROFILE": "development"}):
            self.assertEqual(product._load_identity(missing), product.make_identity("stable"))
        missing.write_text("{damaged", encoding="utf-8")
        with self.assertRaises(ValueError):
            product._load_identity(missing)
        with patch.object(packaging.subprocess, "check_output", side_effect=OSError):
            self.assertEqual(packaging.source_identity("stable"), product.make_identity("stable"))
            with self.assertRaises(ValueError):
                packaging.source_identity("development")

    def test_staging_cannot_silently_change_the_selected_profile(self):
        identity = product.make_identity("development", COMMIT)
        path = packaging.write_metadata(self.root, identity)
        self.assertEqual(product.decode_identity(path.read_bytes()), identity)
        with self.assertRaisesRegex(ValueError, "does not match"):
            packaging.write_metadata(self.root, product.make_identity("stable"))
        self.assertEqual(product.decode_identity(path.read_bytes()), identity)

    def test_development_label_keeps_numeric_windows_file_version(self):
        with patch.object(product, "_identity", product.make_identity("development", COMMIT)):
            self.assertEqual(product.display_version("2.7.14"), "2.7.14 · Development " + COMMIT[:12])
        resource = windows_resources.version_resource(profile=product.get_profile("development"), build_id=COMMIT)
        self.assertIn("BlockHarbor Development".encode("utf-16le"), resource)
        numeric = ".".join(map(str, windows_resources.VERSION[:3]))
        self.assertIn((numeric + " Development " + COMMIT[:12]).encode("utf-16le"), resource)
        self.assertIn((numeric + ".0").encode("utf-16le"), resource)

    def test_packager_embeds_only_the_requested_identity_and_preserves_source(self):
        # Exercise the actual packer while isolating unrelated runtime-bundle
        # validators; every Development game adapter must still be validated.
        with patch.object(sys, "path", [str(packaging.PROJECT / "tools"), *sys.path]):
            import build_windows
        project, stage = self.root / "source", self.root / "stage"
        (project / "launcher").mkdir(parents=True)
        stage.mkdir()
        (project / "main.py").write_text("# fixture", encoding="utf-8")
        local_identity = project / product.METADATA_PATH
        local_identity.write_bytes(product.encode_identity(product.make_identity("stable")))
        (stage / "BlockHarbor.exe").write_bytes(native_header())
        identity = product.make_identity("development", COMMIT)
        target = self.root / "development.exe"
        with (patch.object(build_windows, "PROJECT", project), patch.object(build_windows, "verify_staged"),
              patch.object(build_windows, "validate_steam_room_bundle"),
              patch.object(build_windows, "validate_world_join_bundle") as validate_join,
              patch.object(build_windows, "validate_room_appearance_bundle") as validate_appearance,
              patch.object(build_windows, "validate_room_tcp_bundle") as validate_tcp):
            build_windows.pack_program(stage, target, identity=identity)
            validate_join.assert_called_once_with(project)
            validate_appearance.assert_called_once_with(project)
            validate_tcp.assert_called_once_with(project)
        self.assertEqual(packaging.read_packaged_identity(target), identity)
        self.assertEqual(product.decode_identity(local_identity.read_bytes()), product.make_identity("stable"))

    def test_unpacked_development_runtime_is_rejected_before_any_build(self):
        with patch.object(sys, "path", [str(packaging.PROJECT / "tools"), *sys.path]):
            import build_windows
        output = self.root / "partial-runtime"
        with (patch.object(sys, "argv", ["build_windows.py", "--profile", "development", "--runtime-only",
                                        "--output", str(output)]),
              patch.object(build_windows, "install_archives") as install,
              redirect_stderr(io.StringIO()) as message,
              self.assertRaises(SystemExit) as error):
            build_windows.main()
        self.assertEqual(error.exception.code, 2)
        self.assertIn("complete packaged EXE", message.getvalue())
        install.assert_not_called()
        self.assertFalse(output.exists())

    def test_stable_packer_includes_the_fixed_carrier_and_all_adapter_gates_only_for_candidate(self):
        with patch.object(sys, "path", [str(packaging.PROJECT / "tools"), *sys.path]):
            import build_windows
        from tools.public_steam_policy import STEAM_ROOM_RUNTIME_FILES
        for index, (release, build_id, enabled) in enumerate((
            ("3.0.1", COMMIT, True), ("2.7.14", COMMIT, False), ("3.0.1", "", False),
        )):
            with self.subTest(version=release, build_id=build_id):
                project, stage = self.root / f"source-{index}", self.root / f"stage-{index}"
                project.mkdir(); stage.mkdir()
                (project / "main.py").write_text("# fixture", encoding="utf-8")
                for name in STEAM_ROOM_RUNTIME_FILES:
                    path = project / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(name.encode("ascii"))
                (stage / "BlockHarbor.exe").write_bytes(native_header())
                identity = product.make_identity("stable", build_id)
                target = self.root / f"stable-{index}.exe"
                with (patch.object(version, "VERSION", release),
                      patch.object(build_windows, "PROJECT", project), patch.object(build_windows, "verify_staged"),
                      patch.object(build_windows, "validate_steam_room_bundle") as carrier,
                      patch.object(build_windows, "validate_world_join_bundle") as join,
                      patch.object(build_windows, "validate_room_appearance_bundle") as appearance,
                      patch.object(build_windows, "validate_room_tcp_bundle") as tcp):
                    build_windows.pack_program(stage, target, identity=identity)
                    for gate in (carrier, join, appearance, tcp):
                        if enabled:
                            gate.assert_called_once_with(project)
                        else:
                            gate.assert_not_called()
                self.assertEqual(packaging.read_packaged_identity(target), identity)
                with ZipFile(target) as archive:
                    self.assertEqual(set(archive.namelist()) & STEAM_ROOM_RUNTIME_FILES,
                                     STEAM_ROOM_RUNTIME_FILES if enabled else set())
                    if enabled:
                        for name in STEAM_ROOM_RUNTIME_FILES:
                            self.assertEqual(archive.read(name), name.encode("ascii"))

    def test_installed_carrier_policy_uses_actual_exe_identity_and_version_without_weakening_old_stable(self):
        from tools import smoke_windows_release as smoke
        from tools.public_steam_policy import STEAM_ROOM_RUNTIME_FILES
        identity = product.encode_identity(product.make_identity("stable", COMMIT))
        names = ["main.py", *STEAM_ROOM_RUNTIME_FILES]
        candidate = self.package([(product.METADATA_PATH, identity),
                                  ("launcher/version.py", b'VERSION = "3.0.1"\nDATA_SCHEMA = 1\n')])
        self.assertEqual(smoke.verify_packaged_steam_policy(candidate, names)["nativeHelper"], "steam-room-stable-480")
        for raw in (b'VERSION = "2.7.14"\nDATA_SCHEMA = 1\n',
                    b'VERSION = "3.0.1"\n', b'VERSION = "3.0." + "0"\nDATA_SCHEMA = 1\n'):
            invalid = self.package([(product.METADATA_PATH, identity), ("launcher/version.py", raw)])
            with self.subTest(version=raw), self.assertRaises(ValueError):
                smoke.verify_packaged_steam_policy(invalid, names)
        historical = self.package([("launcher/version.py", b'VERSION = "2.7.13"\n')])
        with patch.object(smoke, "read_packaged_version", side_effect=AssertionError("No new allowance for historical metadata")):
            self.assertEqual(smoke.verify_packaged_steam_policy(historical, ["main.py"])["nativeHelper"], "not-released")
            with self.assertRaises(ValueError):
                smoke.verify_packaged_steam_policy(historical, names)


if __name__ == "__main__":
    unittest.main()
