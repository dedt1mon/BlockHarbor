"""The setup builder must refuse incomplete or corrupt single-file releases."""

import hashlib
import importlib.util
import io
import re
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from launcher.product import encode_identity, get_profile, make_identity
from tools.installer_diagnostics import DIAGNOSTIC_EXIT_CODES, NSIS_FAILURE_DEFINES

MODULE = Path(__file__).resolve().parents[1] / "tools/build_installer.py"
SPEC = importlib.util.spec_from_file_location("blockharbor_installer_build", MODULE)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


class InstallerPackageTests(unittest.TestCase):
    @staticmethod
    def native_binary(architecture=b"\x64\x86", *, dll=False):
        binary = bytearray(512)
        binary[:2] = b"MZ"
        struct.pack_into("<I", binary, 0x3C, 0x80)
        binary[0x80:0x86] = b"PE\0\0" + architecture
        if dll:
            struct.pack_into("<H", binary, 0x80 + 22, 0x2000)
        struct.pack_into("<H", binary, 0x80 + 20, 240)
        struct.pack_into("<H", binary, 0x80 + 24, 0x20B)
        struct.pack_into("<I", binary, 0x80 + 24 + 60, 512)
        struct.pack_into("<I", binary, 0x80 + 24 + 108, 16)
        return bytes(binary)

    def package(self, profile=None, metadata_members=(), *, version=builder.VERSION):
        binary = self.native_binary()
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as z:
            # Repeated fixture builds must not differ at DOS time boundaries.
            z.writestr(zipfile.ZipInfo("main.py", (2026, 1, 1, 0, 0, 0)), "print('BlockHarbor')\n")
            if version is not None and not any(name.casefold() == "launcher/version.py" for name, _ in metadata_members):
                module = f'VERSION = "{version}"\nDATA_SCHEMA = 1\n'
                z.writestr(zipfile.ZipInfo("launcher/version.py", (2026, 1, 1, 0, 0, 0)), module)
            if profile is not None:
                metadata = encode_identity(make_identity(profile, "a" * 40))
                z.writestr(zipfile.ZipInfo("launcher/_build_profile.json", (2026, 1, 1, 0, 0, 0)), metadata)
            for name, data in metadata_members:
                z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data)
        data = payload.getvalue()
        return (
            bytes(binary)
            + data
            + struct.pack(
                "<Q32s16s",
                len(data),
                hashlib.sha256(data).digest(),
                b"BlockHarborPKG18",
            )
        )

    def test_complete_release_and_damaged_copy(self):
        original = self.package()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "BlockHarbor.exe"
            path.write_bytes(original)
            self.assertEqual(builder.verify_launcher(path), len(original))
            damaged = bytearray(original)
            damaged[530] ^= 1
            path.write_bytes(damaged)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                builder.verify_launcher(path)
            path.write_bytes(original[:-7])
            with self.assertRaisesRegex(ValueError, "complete embedded package"):
                builder.verify_launcher(path)
            path.write_bytes(original[:512])
            with self.assertRaisesRegex(ValueError, "complete embedded package"):
                builder.verify_launcher(path)

    def test_installer_refuses_to_relabel_a_portable_with_another_version(self):
        module = b'"""Application version."""\nVERSION = "3.0.0"\nDATA_SCHEMA = 1\n'
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "BlockHarbor.exe"
            path.write_bytes(self.package("stable", [("launcher/version.py", module)]))
            self.assertEqual(builder.verify_launcher(path, version="3.0.0"), path.stat().st_size)
            for profile in ("stable", "development"):
                path.write_bytes(self.package(profile, [("launcher/version.py", module)]))
                with self.subTest(profile=profile), \
                        self.assertRaisesRegex(ValueError, "launcher version.*installer version"):
                    builder.verify_launcher(path, profile, version="2.7.14")
            path.write_bytes(self.package("stable", [("launcher/version.py", module)]))
            with (mock.patch.object(sys, "argv", ["build_installer.py", "--launcher", str(path),
                                                  "--version", "2.7.14"]),
                  mock.patch.object(builder, "build_cleanup") as compile_cleanup,
                  mock.patch.object(builder, "build_theme") as compile_theme,
                  self.assertRaisesRegex(ValueError, "launcher version.*installer version")):
                builder.main()
            compile_cleanup.assert_not_called()
            compile_theme.assert_not_called()

    def test_version_evidence_is_unique_bounded_literal_source_and_is_never_executed(self):
        good = b'VERSION = "3.0.0"\nDATA_SCHEMA = 1\n'
        cases = [
            [],
            [("LAUNCHER/VERSION.PY", good)],
            [("launcher/version.py", good), ("launcher/VERSION.py", good)],
            [("launcher/version.py", good + b'VERSION = "2.7.14"\n')],
            [("launcher/version.py", b'VERSION = "3." + "0.0"\nDATA_SCHEMA = 1\n')],
            [("launcher/version.py", good + b'import no_import_is_allowed\n')],
            [("launcher/version.py", b'VERSION = "3.0.0"\nDATA_SCHEMA = True\n')],
            [("launcher/version.py", good + b'VERSION += ".1"\n')],
            [("launcher/version.py", b'\xff')],
            [("launcher/version.py", good + b'#' * 8192)],
        ]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "BlockHarbor.exe"
            for index, members in enumerate(cases):
                with self.subTest(index=index), self.assertRaises(ValueError):
                    path.write_bytes(self.package("stable", members, version=None))
                    builder.verify_launcher(path, version="3.0.0")

    def signed_structure(self, padding=0):
        # This is synthetic parser data, never a trusted or production signature.
        original = self.package()
        extra = (8 - padding - len(original) % 8) % 8
        data = bytearray(original[:512] + bytes(extra) + original[512:] + bytes(padding))
        offset = len(data)
        certificate = struct.pack("<IHH", 17, 0x200, 2) + b"test-only" + bytes(7)
        data.extend(certificate)
        struct.pack_into("<II", data, 0x80 + 24 + 144, offset, len(certificate))
        return data, offset

    def test_signed_overlay_preserves_payload_at_every_authenticode_alignment(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "BlockHarbor.exe"
            original = builder.read_payload(self.write_package(path))
            for padding in range(8):
                with self.subTest(padding=padding):
                    data, certificate = self.signed_structure(padding)
                    self.assertEqual(certificate % 8, 0)
                    path.write_bytes(data)
                    self.assertEqual(builder.verify_launcher(path), len(data))
                    actual = builder.read_payload(path)
                    self.assertEqual(actual.digest, original.digest)
                    self.assertEqual(actual.size, original.size)
                    self.assertEqual(actual.certificate_offset, certificate)
                    with zipfile.ZipFile(io.BytesIO(data[actual.start:actual.footer])) as archive:
                        self.assertEqual(archive.read("main.py"), b"print('BlockHarbor')\n")

    def write_package(self, path):
        path.write_bytes(self.package())
        return path

    def test_certificate_bounds_and_padding_cannot_hide_an_invalid_package(self):
        directory = 0x80 + 24 + 144
        damage = {
            "half-directory": lambda b, c: struct.pack_into("<I", b, directory, 0),
            "inside-headers": lambda b, c: struct.pack_into("<I", b, directory, 256),
            "unaligned": lambda b, c: struct.pack_into("<I", b, directory, c + 1),
            "out-of-file": lambda b, c: struct.pack_into("<I", b, directory + 4, 0xFFFFFFFF),
            "zero-entry": lambda b, c: struct.pack_into("<I", b, c, 0),
            "long-entry": lambda b, c: struct.pack_into("<I", b, c, 100),
            "wrong-kind": lambda b, c: struct.pack_into("<H", b, c + 6, 1),
            "entry-padding": lambda b, c: b.__setitem__(-1, 1),
            "alignment-padding": lambda b, c: b.__setitem__(c - 1, 1),
            "trailing-bytes": lambda b, c: b.extend(b"\0"),
            "missing-footer": lambda b, c: b.__setitem__(c - 4, 0),
            "image-overlap": lambda b, c: struct.pack_into("<I", b, 0x80 + 24 + 60, c - 3),
        }
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "BlockHarbor.exe"
            for name, mutate in damage.items():
                with self.subTest(name=name):
                    data, certificate = self.signed_structure(3)
                    mutate(data, certificate)
                    path.write_bytes(data)
                    with self.assertRaises(ValueError):
                        builder.verify_launcher(path)
            path.write_bytes(self.package() + bytes(7))
            with self.assertRaisesRegex(ValueError, "complete embedded package"):
                builder.verify_launcher(path)
            data, _ = self.signed_structure(3)
            data[530] ^= 1
            path.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                builder.verify_launcher(path)

    def test_wrong_architecture_and_nsis_path_literals(self):
        wrong = bytearray(self.package())
        wrong[0x84:0x86] = b"\x4c\x01"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "BlockHarbor.exe"
            path.write_bytes(wrong)
            with self.assertRaisesRegex(ValueError, "x64"):
                builder.verify_launcher(path)
        self.assertEqual(
            builder.nsis_literal("C:\\$User\\Block Harbor.exe"),
            "C:\\$User\\Block Harbor.exe",
        )
        self.assertEqual(
            builder.nsis_literal("https://example.com/$asset", runtime=True),
            "https://example.com/$$asset",
        )
        with self.assertRaisesRegex(ValueError, "single-line"):
            builder.nsis_literal("invalid\npath")

    def test_cleanup_is_standalone_windows_gui_with_local_toolchain(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "BlockHarborDataCleanup.exe"
            calls = []
            source_identity = builder.TOOLS / "data_cleanup/product_identity.go"
            original = source_identity.read_bytes()

            def compile_helper(command, **kwargs):
                calls.append((command, kwargs))
                source = kwargs["cwd"]
                self.assertNotEqual(source, builder.TOOLS / "data_cleanup")
                self.assertEqual((source / "go.mod").read_bytes(), (builder.TOOLS / "data_cleanup/go.mod").read_bytes())
                self.assertIn('"stable"', (source / "product_identity.go").read_text())
                self.assertIn('"BlockHarbor/SharedSkin/v1/"', (source / "product_identity.go").read_text())
                output.write_bytes(self.native_binary())

            with mock.patch.object(builder.subprocess, "run", side_effect=compile_helper):
                builder.build_cleanup("/tools/go", output)
            command, kwargs = calls[0]
            self.assertEqual(command[:2], ["/tools/go", "build"])
            self.assertIn("-ldflags=-H=windowsgui -s -w -buildid=", command)
            self.assertFalse(kwargs["cwd"].exists())
            self.assertEqual(source_identity.read_bytes(), original)
            self.assertEqual(
                {key: kwargs["env"][key] for key in ("GOOS", "GOARCH", "CGO_ENABLED", "GOTOOLCHAIN", "GOWORK", "GOFLAGS")},
                dict(GOOS="windows", GOARCH="amd64", CGO_ENABLED="0", GOTOOLCHAIN="local", GOWORK="off", GOFLAGS=""),
            )
            self.assertTrue(kwargs["check"])

    def test_installer_accepts_only_its_portable_profile_and_legacy_is_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "BlockHarbor.exe"
            for profile in (None, "stable", "development"):
                path.write_bytes(self.package(profile))
                expected = profile or "stable"
                self.assertEqual(builder.verify_launcher(path, expected), path.stat().st_size)
                wrong = "stable" if expected == "development" else "development"
                with self.assertRaisesRegex(ValueError, "profile"):
                    builder.verify_launcher(path, wrong)
            for member in (
                ("launcher/_build_profile.json", b"not json"),
                ("launcher/_BUILD_PROFILE.json", encode_identity(make_identity("stable"))),
            ):
                path.write_bytes(self.package(metadata_members=[member]))
                with self.assertRaises(ValueError):
                    builder.verify_launcher(path)

    def test_development_setup_and_cleanup_use_the_portables_fixed_product(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launcher = root / "BlockHarbor.exe"
            launcher.write_bytes(self.package("development", version="2.7.14"))
            profile = get_profile("development")
            compiled = []

            def compile_step(command, **kwargs):
                if command[1] == "build":
                    identity = (kwargs["cwd"] / "product_identity.go").read_text(encoding="utf-8")
                    self.assertIn('"development"', identity)
                    self.assertIn('"BlockHarbor-Dev"', identity)
                    self.assertIn('"BlockHarbor-Dev/SharedSkin/v1/"', identity)
                    self.assertNotIn('"BlockHarbor/SharedSkin/v1/"', identity)
                    target = Path(command[command.index("-o") + 1])
                elif "-shared" in command:
                    target = Path(command[command.index("-o") + 1])
                else:
                    definitions = dict(arg[2:].split("=", 1) for arg in command if arg.startswith(("-D", "/D")))
                    compiled.append(definitions)
                    for key, value in {
                        "PRODUCT_NAME": profile.display_name,
                        "PRODUCT_DIRECTORY": profile.data_directory,
                        "APP_REG": profile.app_registry_key,
                        "UNINSTALL_REG": profile.uninstall_registry_key,
                        "PRODUCT_SHORTCUT": profile.shortcut_name,
                        "PRODUCT_SHORTCUT_GROUP": profile.shortcut_group,
                        "PRODUCT_INSTALLER_MUTEX": profile.installer_mutex,
                    }.items():
                        self.assertEqual(definitions[key], value)
                    locale = Path(definitions["LOCALE_INCLUDE"]).read_text(encoding="utf-8-sig")
                    self.assertIn("Install BlockHarbor Development", locale)
                    self.assertIn("%LOCALAPPDATA%\\BlockHarbor-Dev", locale)
                    self.assertNotIn('Delete "$SMPROGRAMS\\BlockHarbor\\', locale)
                    target = Path(definitions["OUT_FILE"])
                target.write_bytes(self.native_binary(dll="-shared" in command))

            argv = ["build_installer.py", "--launcher", str(launcher), "--profile", "development", "--version", "2.7.14"]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(builder, "PROJECT", root / "checkout"), \
                    mock.patch.object(builder.Signer, "from_environment", return_value=mock.Mock(enabled=False, inline=False)), \
                    mock.patch.object(builder, "generate_artwork", return_value={}), \
                    mock.patch.object(builder.subprocess, "run", side_effect=compile_step), mock.patch("builtins.print"):
                builder.main()
            self.assertEqual(len(compiled), 1)
            self.assertTrue((root / "BlockHarbor-Dev-Setup-2.7.14.exe").is_file())
            self.assertFalse((root / "BlockHarbor-Setup-2.7.14.exe").exists())

    def test_cleanup_rejects_wrong_or_missing_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "helper.exe"
            for binary in (b"not an executable", self.native_binary(b"\x4c\x01")):
                with mock.patch.object(builder.subprocess, "run", side_effect=lambda *a, **k: output.write_bytes(binary)):
                    with self.assertRaisesRegex(ValueError, "Windows"):
                        builder.build_cleanup("go", output)

    def test_native_theme_is_a_verified_windows_x64_dll(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "BlockHarborTheme.dll"
            for binary, valid in ((self.native_binary(dll=True), True),
                                  (self.native_binary(), False),
                                  (self.native_binary(b"\x4c\x01", dll=True), False),
                                  (b"not a DLL", False)):
                with mock.patch.object(builder.subprocess, "run", side_effect=lambda *a, **k: output.write_bytes(binary)) as compiler:
                    if valid:
                        builder.build_theme("/tools/clang", output)
                        command = compiler.call_args.args[0]
                        self.assertEqual(command[0], "/tools/clang")
                        self.assertIn("-shared", command)
                        self.assertIn("-Werror", command)
                        self.assertIn(str(builder.TOOLS / "installer_theme/theme.c"), command)
                        self.assertTrue(compiler.call_args.kwargs["check"])
                    else:
                        with self.assertRaisesRegex(ValueError, "Windows"):
                            builder.build_theme("/tools/clang", output)

    def test_nsis_source_is_explicit_utf8_bom_even_on_non_russian_windows(self):
        source_text = 'Unicode true\nName "Установка BlockHarbor"\n'
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.nsi"
            target = Path(temp) / "compiled.nsi"
            for encoding in ("utf-8", "utf-8-sig"):
                with self.subTest(encoding=encoding):
                    source.write_bytes(source_text.encode(encoding))
                    self.assertEqual(builder.stage_unicode_script(source, target), target)
                    self.assertEqual(target.read_bytes(), b"\xef\xbb\xbf" + source_text.encode("utf-8"))
                    self.assertEqual(target.read_text(encoding="utf-8-sig"), source_text)
            source.write_bytes(b"\xff")
            with self.assertRaises(UnicodeDecodeError):
                builder.stage_unicode_script(source, target)

    def test_setup_build_embeds_the_verified_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher = Path(tmp) / "BlockHarbor.exe"
            launcher.write_bytes(self.package())
            output = Path(tmp) / "Setup.exe"
            calls = []

            def compile_step(command, **kwargs):
                calls.append(command)
                if command[1] == "build":
                    target = Path(command[command.index("-o") + 1])
                elif "-shared" in command:
                    self.assertEqual(command[0], "/tools/clang")
                    target = Path(command[command.index("-o") + 1])
                else:
                    self.assertIn("UTF8", command)
                    self.assertTrue(any(arg.endswith("INPUTCHARSET") for arg in command))
                    source = Path(command[-1])
                    self.assertTrue(source.read_bytes().startswith(b"\xef\xbb\xbf"))
                    self.assertIn('!include "${LOCALE_INCLUDE}"', source.read_text(encoding="utf-8-sig"))
                    locale_arg = next(arg for arg in command if arg.startswith(("-DLOCALE_INCLUDE=", "/DLOCALE_INCLUDE=")))
                    locale_source = Path(locale_arg.split("=", 1)[1])
                    self.assertTrue(locale_source.read_bytes().startswith(b"\xef\xbb\xbf"))
                    translated = locale_source.read_text(encoding="utf-8-sig")
                    self.assertIn('LangString BH_WelcomeTitle 1049 "Установка BlockHarbor"', translated)
                    self.assertIn('LangString BH_WelcomeTitle 1033 "Install BlockHarbor"', translated)
                    definitions = dict(arg[2:].split("=", 1) for arg in command if arg.startswith(("-D", "/D")))
                    self.assertNotIn("BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES", definitions)
                    helper = Path(definitions["CLEANUP_EXE"])
                    self.assertEqual(helper.read_bytes(), self.native_binary())
                    self.assertEqual(Path(definitions["THEME_DLL"]).read_bytes(), self.native_binary(dll=True))
                    self.assertEqual(helper.parent, Path(definitions["OUT_FILE"]).parent)
                    for name, dimensions in (("HEADER", (450, 171)), ("WELCOME", (492, 942)), ("UNINSTALL", (492, 942))):
                        artwork = Path(definitions[name + "_BITMAP"])
                        self.assertEqual(artwork.parent.parent, helper.parent)
                        binary = artwork.read_bytes()
                        self.assertEqual(binary[:2], b"BM")
                        self.assertEqual(struct.unpack_from("<ii", binary, 18), dimensions)
                        self.assertEqual(struct.unpack_from("<HH", binary, 26), (1, 24))
                        self.assertEqual(struct.unpack_from("<I", binary, 2)[0], len(binary))
                    target = Path(definitions["OUT_FILE"])
                target.write_bytes(self.native_binary(dll="-shared" in command))

            argv = ["build_installer.py", "--launcher", str(launcher), "--output", str(output), "--go", "/tools/go", "--cc", "/tools/clang", "--makensis", "/tools/makensis"]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(builder.subprocess, "run", side_effect=compile_step), mock.patch("builtins.print"):
                builder.main()
            self.assertEqual(len(calls), 3)
            self.assertEqual(output.read_bytes(), self.native_binary())
            self.assertEqual(launcher.read_bytes(), self.package())

    def test_diagnostic_guard_codes_require_the_explicit_builder_option(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            launcher, output = root / "BlockHarbor.exe", root / "Setup.exe"
            launcher.write_bytes(self.package())
            for diagnostic in (False, True):
                with self.subTest(diagnostic=diagnostic):
                    compiled = []

                    def compile_step(command, **kwargs):
                        if command[1] == "build" or "-shared" in command:
                            target = Path(command[command.index("-o") + 1])
                        else:
                            definitions = dict(arg[2:].split("=", 1) for arg in command if arg.startswith(("-D", "/D")))
                            compiled.append(definitions)
                            target = Path(definitions["OUT_FILE"])
                        target.write_bytes(self.native_binary(dll="-shared" in command))

                    argv = ["build_installer.py", "--launcher", str(launcher), "--output", str(output)]
                    if diagnostic:
                        argv.append("--diagnostic-failure-codes")
                    with mock.patch.object(sys, "argv", argv), \
                            mock.patch.dict(builder.os.environ, {"BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES": "1"}), \
                            mock.patch.object(builder.Signer, "from_environment", return_value=mock.Mock(enabled=False, inline=False)), \
                            mock.patch.object(builder, "generate_artwork", return_value={}), \
                            mock.patch.object(builder.subprocess, "run", side_effect=compile_step), mock.patch("builtins.print"):
                        builder.main()
                    self.assertEqual(len(compiled), 1)
                    definitions = compiled[0]
                    self.assertEqual(definitions.get("BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES"), "1" if diagnostic else None)
                    self.assertEqual({key: definitions[key] for key in NSIS_FAILURE_DEFINES},
                                     {key: str(code) for key, code in NSIS_FAILURE_DEFINES.items()})
                    self.assertEqual(output.read_bytes(), self.native_binary())
                    self.assertEqual(launcher.read_bytes(), self.package())

    def test_nsis_guard_contract_retains_legacy_errors_and_uses_the_shared_map(self):
        source = (builder.TOOLS / "installer_windows.nsi").read_text(encoding="utf-8")
        macro = re.search(r"(?ms)^!macro BHFailureExit CODE\n(.*?)^!macroend", source)
        self.assertIsNotNone(macro)
        # This macro may select an exit value only: it cannot bypass a guard,
        # retry the operation, or replace the existing Abort/cleanup path.
        self.assertRegex(macro[1], r"(?s)!ifdef BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES\s+SetErrorLevel \$\{CODE\}\s+!else\s+SetErrorLevel 2\s+!endif")
        runtime = [line.strip() for line in macro[1].splitlines() if line.strip() and not line.strip().startswith(("!", ";"))]
        self.assertEqual(runtime, ["SetErrorLevel ${CODE}", "SetErrorLevel 2"])
        sites = list(re.finditer(r"!insertmacro BHFailureExit \$\{(BH_FAILURE_[A-Z_]+)\}", source))
        self.assertEqual({match[1] for match in sites}, set(NSIS_FAILURE_DEFINES))
        self.assertEqual(len(sites), len(NSIS_FAILURE_DEFINES))
        self.assertEqual(set(NSIS_FAILURE_DEFINES.values()), set(DIAGNOSTIC_EXIT_CODES))
        self.assertEqual(len(set(DIAGNOSTIC_EXIT_CODES.values())), len(DIAGNOSTIC_EXIT_CODES))
        self.assertTrue(all(type(code) is int and 40 <= code <= 69 for code in DIAGNOSTIC_EXIT_CODES))
        for match in sites:
            following = [line.strip() for line in source[match.end():].splitlines() if line.strip()]
            if following[0].startswith("Call "):
                self.assertTrue(following[0].endswith("CloseTheme"))
                following.pop(0)
            self.assertEqual(following[0], "Abort", match[1])
        rest = source[:macro.start()] + source[macro.end():]
        self.assertEqual(re.findall(r"(?m)^\s*SetErrorLevel (\S+)", rest), ["1", "0", "0"])

    def test_brand_artwork_is_complete_deterministic_and_uses_the_existing_palette(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = builder.generate_artwork(Path(tmp), "2.6.24")
            before = {key: value.read_bytes() for key, value in paths.items()}
            self.assertNotEqual(before["WELCOME_BITMAP"], before["UNINSTALL_BITMAP"])
            self.assertEqual(builder.generate_artwork(Path(tmp), "2.6.24"), paths)
            for key, data in before.items():
                self.assertEqual(paths[key].read_bytes(), data)
                width, height = struct.unpack_from("<ii", data, 18)
                stride = (width * 3 + 3) & ~3
                self.assertEqual(len(data), 54 + stride * height)
                colours = {data[54 + y * stride + x * 3:54 + y * stride + x * 3 + 3]
                           for y in range(height) for x in range(width)}
                for colour in ("161510", "78f4c5", "8deb86", "66b83e", "4a8221"):
                    self.assertIn(bytes.fromhex(colour), colours)

    def test_signed_installer_uses_final_signed_inputs_and_signs_before_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Windows TEMP can use an 8.3 parent name; the builder deliberately
            # resolves the input before verifying and embedding its exact bytes.
            launcher = Path(tmp).resolve() / "BlockHarbor.exe"
            self.write_package(launcher)
            output = Path(tmp) / "Setup.exe"
            order = []

            class ConfiguredSigner:
                enabled = True
                inline = True

                def verify(self, path):
                    self_path = Path(path)
                    if self_path != launcher:
                        raise AssertionError("unexpected input")
                    order.append("verify portable")

                def sign(self, path):
                    path = Path(path)
                    order.append({"BlockHarborDataCleanup.exe": "sign helper", "BlockHarborTheme.dll": "sign theme"}.get(path.name, "sign setup"))
                    path.write_bytes(path.read_bytes() + b"signed-final-bytes")

            def compile_step(command, **kwargs):
                if command[1] == "build":
                    target = Path(command[command.index("-o") + 1])
                elif "-shared" in command:
                    target = Path(command[command.index("-o") + 1])
                else:
                    order.append("compile setup")
                    definitions = dict(arg[2:].split("=", 1) for arg in command if arg.startswith(("-D", "/D")))
                    self.assertTrue(Path(definitions["CLEANUP_EXE"]).read_bytes().endswith(b"signed-final-bytes"))
                    self.assertTrue(Path(definitions["THEME_DLL"]).read_bytes().endswith(b"signed-final-bytes"))
                    self.assertEqual(Path(definitions["LAUNCHER_EXE"]), launcher)
                    self.assertEqual(Path(definitions["BLOCKHARBOR_SIGN_SCRIPT"]), builder.TOOLS / "windows_signing.py")
                    self.assertEqual(Path(definitions["BLOCKHARBOR_SIGN_PYTHON"]), Path(sys.executable).resolve())
                    target = Path(definitions["OUT_FILE"])
                target.write_bytes(self.native_binary(dll="-shared" in command))

            argv = ["build_installer.py", "--launcher", str(launcher), "--output", str(output), "--go", "go", "--makensis", "makensis"]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(builder.Signer, "from_environment", return_value=ConfiguredSigner()), \
                    mock.patch.object(builder.subprocess, "run", side_effect=compile_step), mock.patch("builtins.print"):
                builder.main()
            self.assertEqual(order, ["verify portable", "sign helper", "sign theme", "compile setup", "sign setup"])
            self.assertTrue(output.read_bytes().endswith(b"signed-final-bytes"))
            self.assertEqual(launcher.read_bytes(), self.package())

    def test_signpath_installer_requires_the_signed_portable_and_waits_for_ci_signing(self):
        with tempfile.TemporaryDirectory() as tmp:
            launcher = Path(tmp).resolve() / "BlockHarbor.exe"
            self.write_package(launcher)
            output = Path(tmp) / "Setup.exe"
            signer = mock.Mock(enabled=True, inline=False, mode="signpath")
            signer.sign.side_effect = AssertionError("SignPath must use its GitHub artifact action")
            compiled = []

            def compile_step(command, **kwargs):
                if command[1] == "build" or "-shared" in command:
                    target = Path(command[command.index("-o") + 1])
                else:
                    signer.verify.assert_called_once_with(launcher)
                    definitions = dict(arg[2:].split("=", 1) for arg in command if arg.startswith(("-D", "/D")))
                    self.assertNotIn("BLOCKHARBOR_SIGN_SCRIPT", definitions)
                    self.assertNotIn("BLOCKHARBOR_SIGN_PYTHON", definitions)
                    self.assertEqual(Path(definitions["LAUNCHER_EXE"]), launcher)
                    target = Path(definitions["OUT_FILE"])
                    compiled.append(target)
                target.write_bytes(self.native_binary(dll="-shared" in command))

            argv = ["build_installer.py", "--launcher", str(launcher), "--output", str(output)]
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(builder.Signer, "from_environment", return_value=signer), \
                    mock.patch.object(builder.subprocess, "run", side_effect=compile_step), mock.patch("builtins.print"):
                builder.main()
            self.assertEqual(len(compiled), 1)
            signer.sign.assert_not_called()
            self.assertEqual(output.read_bytes(), self.native_binary())
            output.unlink()
            signer.verify.side_effect = RuntimeError("Unsigned portable")
            with mock.patch.object(sys, "argv", argv), \
                    mock.patch.object(builder.Signer, "from_environment", return_value=signer), \
                    mock.patch.object(builder.subprocess, "run") as compiler, self.assertRaisesRegex(RuntimeError, "Unsigned portable"):
                builder.main()
            compiler.assert_not_called()
            self.assertFalse(output.exists())
