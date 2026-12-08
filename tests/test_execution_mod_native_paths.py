"""Windows native transport retains the canonical files and JAR basenames."""

import base64
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import execution_mod_route as route, execution_neoforge as neo


class NativeRootTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.canonical = self.root / "Моды space"
        self.canonical.mkdir()
        self.alias = self.root / "MODS~1"

    def alias_view(self, *, reparse=False):
        """Model DOS spelling only; no symlink or second directory is created."""
        original_lstat, original_resolve = Path.lstat, Path.resolve
        canonical, alias = self.canonical, self.alias

        def lstat(path, *args, **kwargs):
            if path == alias:
                info = original_lstat(canonical)
                if reparse:
                    return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                                           st_file_attributes=0x400)
                return info
            return original_lstat(path, *args, **kwargs)

        def resolve(path, *args, **kwargs):
            return canonical if path == alias else original_resolve(path, *args, **kwargs)

        self.enterContext(patch.object(Path, "lstat", lstat))
        self.enterContext(patch.object(Path, "resolve", resolve))
        self.enterContext(patch.object(route, "_WINDOWS", True))
        return self.enterContext(patch.object(route, "_short_name", return_value=str(alias)))

    def test_unicode_paths_on_other_platforms_do_not_request_dos_names(self):
        with patch.object(route, "_WINDOWS", False), patch.object(route, "_short_name") as lookup:
            self.assertEqual(route.native_root(self.canonical), self.canonical)
        lookup.assert_not_called()

    def test_ascii_canonical_root_does_not_request_dos_names(self):
        ascii_root = Path(self.root.anchor)
        self.assertTrue(str(ascii_root).isascii())
        with patch.object(route, "_WINDOWS", True), patch.object(route, "_short_name") as lookup:
            self.assertEqual(route.native_root(ascii_root), ascii_root)
        lookup.assert_not_called()

    def test_alias_keeps_its_spelling_and_refers_to_the_canonical_directory(self):
        lookup = self.alias_view()
        selected = route.native_root(self.canonical)
        self.assertEqual(selected, self.alias)
        self.assertNotEqual(selected, self.canonical)
        self.assertEqual(selected.resolve(strict=True), self.canonical)
        self.assertTrue(os.path.samestat(selected.lstat(), self.canonical.lstat()))
        lookup.assert_called_once_with(self.canonical)

    def test_successful_api_return_without_ascii_alias_is_unsupported(self):
        with patch.object(route, "_WINDOWS", True), \
                patch.object(route, "_short_name", return_value=str(self.canonical)):
            self.assertIsNone(route.native_root(self.canonical))

    def test_failed_dos_lookup_is_optional_only_for_an_unchanged_root(self):
        with patch.object(route, "_WINDOWS", True), \
                patch.object(route, "_short_name", side_effect=OSError("parent ACL prevents DOS lookup")):
            self.assertIsNone(route.native_root(self.canonical))

    def test_failed_dos_lookup_does_not_hide_replaced_source(self):
        def failed_lookup(path):
            path.rename(self.root / "previous-directory")
            path.mkdir()
            raise OSError("DOS lookup failed after replacement")

        with patch.object(route, "_WINDOWS", True), patch.object(route, "_short_name", side_effect=failed_lookup):
            with self.assertRaisesRegex(ValueError, "изменилась"):
                route.native_root(self.canonical)

    def test_failed_dos_lookup_does_not_hide_missing_source(self):
        def failed_lookup(path):
            path.rmdir()
            raise OSError("DOS lookup failed after deletion")

        with patch.object(route, "_WINDOWS", True), patch.object(route, "_short_name", side_effect=failed_lookup):
            with self.assertRaises(FileNotFoundError):
                route.native_root(self.canonical)

    def test_successful_lookup_does_not_hide_replaced_source(self):
        def lookup(path):
            path.rename(self.root / "previous-directory")
            path.mkdir()
            return str(path)

        with patch.object(route, "_WINDOWS", True), patch.object(route, "_short_name", side_effect=lookup):
            with self.assertRaisesRegex(ValueError, "изменилась"):
                route.native_root(self.canonical)

    def test_alias_of_another_directory_is_fatal(self):
        self.alias.mkdir()
        with patch.object(route, "_WINDOWS", True), \
                patch.object(route, "_short_name", return_value=str(self.alias)):
            with self.assertRaisesRegex(ValueError, "другой папке"):
                route.native_root(self.canonical)

    def test_matching_canonical_name_cannot_mask_different_identity(self):
        self.alias.mkdir()
        original_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            return self.canonical if path == self.alias else original_resolve(path, *args, **kwargs)

        with patch.object(route, "_WINDOWS", True), patch.object(Path, "resolve", resolve), \
                patch.object(route, "_short_name", return_value=str(self.alias)):
            with self.assertRaisesRegex(ValueError, "другой папке"):
                route.native_root(self.canonical)

    def test_same_identity_via_reparse_point_is_not_a_dos_alias(self):
        self.alias_view(reparse=True)
        with self.assertRaisesRegex(ValueError, "перенаправлен"):
            route.native_root(self.canonical)

    def test_reparse_parent_is_rejected_even_with_a_matching_final_directory(self):
        self.alias_view()
        original_lstat = Path.lstat
        parent = self.alias.parent

        def lstat(path, *args, **kwargs):
            if path == parent:
                info = original_lstat(path)
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=info.st_dev, st_ino=info.st_ino,
                                       st_file_attributes=0x400)
            return original_lstat(path, *args, **kwargs)

        with patch.object(Path, "lstat", lstat):
            with self.assertRaisesRegex(ValueError, "перенаправлен"):
                route.native_root(self.canonical)

    def test_input_must_already_be_an_existing_canonical_directory(self):
        with patch.object(route, "_short_name") as lookup:
            with self.assertRaises(ValueError):
                route.native_root(self.canonical / ".." / self.canonical.name)
            with self.assertRaises(FileNotFoundError):
                route.native_root(self.root / "missing")
        lookup.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Requires Windows DOS-name APIs")
    def test_native_alias_reads_the_same_unicode_files_without_renaming(self):
        file = self.canonical / "Пример.jar"
        file.write_bytes(b"same physical Unicode file")
        selected = route.native_root(self.canonical)
        if selected is None:
            self.skipTest("This Windows volume has no ASCII DOS alias")
        self.assertTrue(str(selected).isascii())
        self.assertEqual(selected.resolve(strict=True), self.canonical)
        self.assertTrue((selected / file.name).samefile(file))
        self.assertEqual((selected / file.name).read_bytes(), file.read_bytes())


class NativeCommandTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.inputs = self.root / "Моды space" / "inputs"
        self.inputs.mkdir(parents=True)
        self.alias = self.root / "NATIVE~1" / "inputs"
        self.instance = self.root / "instance"
        self.instance.mkdir()

    def command(self, classpath_flag="-cp", module_flag="-p"):
        classpath = os.pathsep.join(str(self.inputs / name) for name in
                                   ("j/0000/securejarhandler-3.0.8.jar", "j/0001/client-extra.jar"))
        module = str(self.inputs / "j/0000/securejarhandler-3.0.8.jar")
        return [str(self.inputs / "r/bin/java.exe"), classpath_flag, classpath, module_flag, module,
                "-DlegacyClassPath=" + classpath, "-DlibraryDirectory=" + str(self.inputs / "l"),
                "-Dlog4j.configurationFile=" + str(self.inputs / "log.xml"),
                "-Djava.library.path=" + str(self.instance / "natives"), "-Xmx256M",
                neo.MAIN_CLASS, "--gameDir", str(self.instance), "--assetsDir", str(self.root / "assets"),
                "--accessToken", "owned-private-token"]

    def test_root_rebase_preserves_each_basename_and_all_external_arguments(self):
        for cp_flag in ("-cp", "-classpath", "--class-path"):
            for mp_flag in ("-p", "--module-path"):
                with self.subTest(classpath=cp_flag, modules=mp_flag):
                    original = self.command(cp_flag, mp_flag)
                    selected = route._native_command(original, self.inputs, self.alias)
                    cp = selected[selected.index(cp_flag) + 1]
                    self.assertEqual(cp.split(os.pathsep), [
                        str(self.alias / "j/0000/securejarhandler-3.0.8.jar"),
                        str(self.alias / "j/0001/client-extra.jar")])
                    self.assertEqual(selected[selected.index(mp_flag) + 1], cp.split(os.pathsep)[0])
                    self.assertIn("-DlegacyClassPath=" + cp, selected)
                    self.assertIn("-DlibraryDirectory=" + str(self.alias / "l"), selected)
                    self.assertIn("-Dlog4j.configurationFile=" + str(self.alias / "log.xml"), selected)
                    self.assertIn("-Djava.library.path=" + str(self.instance / "natives"), selected)
                    self.assertEqual(selected[selected.index(neo.MAIN_CLASS):],
                                     tuple(original[original.index(neo.MAIN_CLASS):]))
                    self.assertEqual(selected[0], str(self.alias / "r/bin/java.exe"))

    def test_unchanged_root_preserves_the_prior_command_exactly(self):
        inputs = self.root / "ascii-inputs"
        original = [value.replace(str(self.inputs), str(inputs)) for value in self.command()]
        self.assertEqual(route._native_command(original, inputs, inputs), tuple(original))

    def test_unicode_basename_remains_unsupported_after_shortening_the_root(self):
        original = self.command()
        original[original.index("-cp") + 1] += os.pathsep + str(self.inputs / "j/0002/мод-1.jar")
        with patch.object(route, "_WINDOWS", True):
            self.assertIsNone(route._native_command(original, self.inputs, self.alias))

    def test_other_platforms_preserve_the_same_unicode_library_basename(self):
        original = self.command()
        original[original.index("-cp") + 1] += os.pathsep + str(self.inputs / "j/0002/мод-1.jar")
        with patch.object(route, "_WINDOWS", False):
            self.assertEqual(route._native_command(original, self.inputs, self.inputs), tuple(original))

    def test_selected_path_cannot_escape_its_private_root(self):
        for value in (str(self.root / "outside.jar"), str(self.inputs / ".." / "outside.jar")):
            with self.subTest(value=value):
                command = self.command()
                command[command.index("-cp") + 1] = value
                with self.assertRaises(ValueError):
                    route._native_command(command, self.inputs, self.alias)

    def test_agent_options_encode_the_canonical_unicode_config_not_its_alias(self):
        rows = [{"sourcePath": route.LOADER, "path": "l/loader-4.0.45.jar", "sha256": route.LOADER_SHA256}]
        with patch.object(route, "native_root", return_value=self.alias), \
                patch.object(route, "_owned_agent", return_value=(b"owned fixture", "owned/agent.jar")):
            plan = route.plan(self.inputs, self.command(), rows, instance=self.instance)
        agent, options = plan.command[1].split("=", 1)
        self.assertEqual(agent, "-javaagent:" + str(self.alias / route.AGENT))
        self.assertTrue(options.startswith("config64/1:"))
        self.assertTrue(options.isascii())
        encoded = options.removeprefix("config64/1:")
        expected = str(self.inputs / route.CONFIG)
        self.assertEqual(base64.b64decode(encoded, validate=True).decode("utf-8"), expected)
        self.assertEqual(base64.b64encode(expected.encode("utf-8")).decode("ascii"), encoded)
        lines = plan.config.decode("ascii").splitlines()
        self.assertEqual(base64.b64decode(lines[1].removeprefix("mods=")).decode("utf-8"),
                         str(self.inputs / "m"))
        self.assertNotIn(str(self.alias), plan.config.decode("ascii"))


if __name__ == "__main__":
    unittest.main()
