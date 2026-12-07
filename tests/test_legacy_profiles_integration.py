"""Special profiles keep ordinary creation, recovery and launch boundaries intact."""

import io
import json
import tempfile
import threading
import time
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from launcher import bta, build_archive, cleanroom, features, game, game_runs, loader_catalog, pack_sources, shared_builds
from launcher.build_care import BUILD_SECTIONS, BuildCare
from launcher.store import Store, input_profile, verify_pack
from main import App, Handler, Server
import main


class LegacyProfileIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = Store(self.root / "data")
        self.care = BuildCare(self.store)

    def put(self, root, name, value):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
        return path

    def test_only_reviewed_base_versions_accept_special_profile_types(self):
        self.assertEqual(input_profile("BTA", "b1.7.3", "bta"), ("BTA", "b1.7.3", "bta"))
        self.assertEqual(input_profile("Test", "1.12.2", "cleanroom"), ("Test", "1.12.2", "cleanroom"))
        for version, loader in (("1.21.1", "bta"), ("1.12.1", "cleanroom"), ("1.20.1", "cleanroom")):
            with self.subTest(loader=loader, version=version), self.assertRaises(ValueError):
                input_profile("Test", version, loader)

    def test_special_install_routes_never_enter_generic_installer(self):
        for module, loader, version in ((bta, "bta", "b1.7.3"), (cleanroom, "cleanroom", "1.12.2")):
            with self.subTest(loader=loader), patch.object(module, "prepare", return_value={"id": "fixed-id"}) as prepare, \
                    patch.object(game, "_install_lock", side_effect=AssertionError("generic lock")):
                self.assertEqual(game.install(version, loader, self.root / "cache", self.root / "instance"), "fixed-id")
                self.assertEqual(prepare.call_args.args[:2], (self.root / "cache", self.root / "instance"))

    def test_bta_addon_error_is_explicit_and_cleanroom_reads_legacy_metadata(self):
        jar = self.root / "legacy.jar"
        with zipfile.ZipFile(jar, "w") as archive:
            archive.writestr("mcmod.info", '[{"modid":"legacy","version":"1"}]')
        verify_pack(jar, "mods", "forge")
        verify_pack(jar, "mods", "cleanroom")
        for kind in ("mods", "shaderpacks", "resourcepacks"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "без дополнительных модов"):
                verify_pack(jar, kind, "bta")

    def test_bta_recovery_and_clone_preserve_recipe_and_client(self):
        pid = self.store.create("BTA", "b1.7.3", "bta")
        root = self.store.folder(pid)
        client = self.put(root, bta.CLIENT, b"pinned client")
        receipt = self.put(root, bta.RECEIPT, b'{"release":"fixture"}')
        self.put(root, game.STAMP, b'{"loader":"bta"}')
        self.put(root, "saves/World/level.dat", b"world")
        snapshot = self.care.snapshot(pid)
        client.write_bytes(b"changed")
        receipt.write_bytes(b"changed")
        self.care.restore(pid, snapshot)
        self.assertEqual(client.read_bytes(), b"pinned client")
        self.assertEqual(receipt.read_bytes(), b'{"release":"fixture"}')
        self.care.clone(pid, "BTA copy", worlds=True)
        clone = next(row for row in self.store.all() if row["id"] != pid)
        copied = self.store.folder(clone["id"])
        self.assertEqual((copied / bta.CLIENT).read_bytes(), b"pinned client")
        self.assertEqual((copied / bta.RECEIPT).read_bytes(), receipt.read_bytes())
        self.assertEqual((copied / "saves/World/level.dat").read_bytes(), b"world")
        (copied / "saves/World/level.dat").write_bytes(b"copy only")
        self.assertEqual((root / "saves/World/level.dat").read_bytes(), b"world")

    def test_ordinary_backup_schema_stays_identical(self):
        pid = self.store.create("Ordinary", "1.21.1", "vanilla")
        point = self.care.snapshot(pid)
        path, _ = self.care._snapshot(pid, point)
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read("recovery.json"))
        self.assertEqual(manifest["sections"], list(BUILD_SECTIONS))
        self.care.restore(pid, point)

    def test_ordinary_config_names_do_not_redirect_to_the_bta_adapter(self):
        pid = self.store.create("Ordinary", "1.21.1", "vanilla")
        root = self.store.folder(pid)
        self.put(root, "config/instance.cfg", b"enabled=true")
        self.put(root, "config/mmc-pack.json", b'{"enabled":true}')
        path = self.root / "ordinary.zip"
        with path.open("wb") as target:
            build_archive.export_build(self.store, pid, target)
        with patch.object(bta, "inspect_archive", side_effect=AssertionError("not a BTA profile")):
            result = pack_sources.inspect_archive(path)
        self.assertEqual(result["format"], "blockharbor")
        self.assertEqual({row["path"] for row in result["files"]}, {"config/instance.cfg", "config/mmc-pack.json"})

    def test_additional_window_preserves_recipes_but_never_copies_worlds(self):
        pid = self.store.create("BTA", "b1.7.3", "bta")
        root = self.store.folder(pid)
        for name in (bta.CLIENT, bta.RECEIPT, cleanroom.RECEIPT):
            self.put(root, name, b"fixture")
        self.put(root, "saves/World/level.dat", b"original")
        target = game_runs.prepare(self.store.root, pid, root, 1)
        for name in (bta.CLIENT, bta.RECEIPT, cleanroom.RECEIPT):
            self.assertEqual((target / name).read_bytes(), b"fixture")
        self.assertFalse((target / "saves").exists())

    def test_export_cannot_silently_drop_special_runtime(self):
        for version, loader in (("b1.7.3", "bta"), ("1.12.2", "cleanroom")):
            pid = self.store.create("Special", version, loader)
            output = io.BytesIO()
            with self.subTest(loader=loader), self.assertRaisesRegex(ValueError, "пока не поддерживается"):
                build_archive.export_build(self.store, pid, output)
            self.assertEqual(output.getvalue(), b"")

    def test_cleanroom_gate_is_not_a_user_setting_or_metadata_flag(self):
        self.store.set("cleanroomReady", "1")
        with patch.object(cleanroom, "RELEASE_READY", False):
            self.assertFalse(features.capabilities()["cleanroom"])
            row = next(row for row in loader_catalog.availability(self.root, "1.12.2")["loaders"] if row["id"] == "cleanroom")
            self.assertFalse(row["supported"])
            self.assertFalse(row["visible"])
            with self.assertRaisesRegex(ValueError, "провер"):
                loader_catalog.require_supported(self.root, "1.12.2", "cleanroom")
        self.assertFalse(any(row["id"] in {"bta", "cleanroom"} for row in loader_catalog.availability(self.root, "1.20.1")["loaders"]))

    def test_older_import_and_share_routes_cannot_publish_incomplete_special_profile(self):
        for version, loader in (("b1.7.3", "bta"), ("1.12.2", "cleanroom")):
            meta = {"format": "BlockHarbor", "formatVersion": 1, "name": "Special",
                    "minecraft": version, "loader": loader, "worlds": False}
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                archive.writestr("blockharbor.json", json.dumps(meta))
            stream.seek(0)
            with self.subTest(loader=loader), self.assertRaisesRegex(ValueError, "специального профиля"):
                build_archive.import_build(self.store, stream)
            with self.assertRaisesRegex(ValueError, "специального профиля"):
                shared_builds.validate_descriptor({**meta, "format": "BlockHarborSharedBuild", "files": []})
        self.assertEqual(self.store.all(), [])


class LegacyProfileApiTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.app = App(Path(temporary.name))
        self.addCleanup(self.app.close)
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.01), daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, path, data=None, *, auth=True):
        headers = {"Authorization": "Bearer " + self.app.token} if auth else {}
        if data is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(data).encode()
        with self.opener.open(Request(self.base + path, data=data, headers=headers), timeout=2) as response:
            return json.loads(response.read())

    def test_create_gate_and_import_only_bta_reject_before_any_profile(self):
        for loader, version in (("bta", "b1.7.3"), ("cleanroom", "1.12.2")):
            with self.subTest(loader=loader), patch.object(cleanroom, "RELEASE_READY", False), self.assertRaises(HTTPError) as error:
                self.call("/api/action", {"action": "create", "name": "Test", "loader": loader, "version": version})
            self.assertEqual(error.exception.code, 400)
        self.assertEqual(self.app.store.all(), [])

    def test_migration_requires_api_auth_and_published_readiness(self):
        pid = self.app.store.create("Original", "1.12.2", "forge")
        with self.assertRaises(HTTPError) as error:
            self.call("/api/cleanroom/migration?id=" + pid, auth=False)
        self.assertEqual(error.exception.code, 403)
        with patch.object(cleanroom, "RELEASE_READY", False), self.assertRaises(HTTPError) as error:
            self.call("/api/cleanroom/migration?id=" + pid)
        self.assertEqual(error.exception.code, 400)
        self.assertEqual(len(self.app.store.all()), 1)

    def test_prism_setting_does_not_download_prism_or_change_identity(self):
        pid = self.app.store.create("BTA", "b1.7.3", "bta")
        self.app.store.set("mode", "prism")
        with patch("launcher.prism.launch", side_effect=AssertionError("must not launch Prism")), \
                self.assertRaisesRegex(ValueError, "встроенным движком"):
            self.app.action("play", {"id": pid, "allowWithoutSteam": True})
        self.assertEqual(self.app.store.get("mode"), "prism")
        self.assertFalse(self.app.job_snapshot()["busy"])

    def test_migration_rechecks_reviewed_source_before_job_copies(self):
        pid = self.app.store.create("Original", "1.12.2", "forge")
        path = self.app.store.folder(pid) / "options.txt"
        path.write_text("renderDistance:8\n")
        with patch.object(cleanroom, "RELEASE_READY", True), patch.object(cleanroom, "create_profile") as create:
            preview = self.call("/api/cleanroom/migration?id=" + pid)
            path.write_text("renderDistance:10\n")
            accepted = self.call("/api/action", {"action": "cleanroomCopy", "id": pid,
                    "name": "Copy", "fingerprint": preview["fingerprint"]})
            deadline = time.monotonic() + 3
            while self.app.job_snapshot()["busy"] and time.monotonic() < deadline:
                time.sleep(.01)
            result = self.app.job_snapshot()
            self.assertEqual(result["id"], accepted["job"])
            self.assertFalse(result["busy"])
            self.assertFalse(result["ok"])
            self.assertIn("изменилась после проверки", result["message"])
            create.assert_not_called()
        self.assertEqual(path.read_text(), "renderDistance:10\n")
        self.assertEqual(len(self.app.store.all()), 1)

    def test_migration_preview_names_known_mod_without_changing_original(self):
        pid = self.app.store.create("Original", "1.12.2", "forge")
        path = self.app.store.folder(pid) / "mods" / "renamed.jar"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("mcmod.info", '[{"modid":"phosphor-lighting","name":"Phosphor","version":"0.2"}]')
        before = path.read_bytes()
        with patch.object(cleanroom, "RELEASE_READY", True):
            preview = self.call("/api/cleanroom/migration?id=" + pid)
        self.assertEqual(preview["issues"][0]["file"], "renamed.jar")
        self.assertEqual(preview["issues"][0]["modId"], "phosphor-lighting")
        self.assertEqual(preview["issues"][0]["severity"], "incompatible")
        self.assertEqual({item["name"] for item in preview["components"]},
                         {"Cleanroom", "Temurin Java", "Celeritas", "Fugue", "Scalar Legacy"})
        self.assertEqual(next(item["version"] for item in preview["components"] if item["name"] == "Temurin Java"),
                         "25.0.5.1+2")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(self.app.store.all()), 1)


class LegacyAcceptanceCliTests(unittest.TestCase):
    def test_preparation_flag_never_uses_default_user_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            default = Path(temporary) / "ordinary"
            with patch.object(main, "default_root", return_value=default), \
                    patch.object(sys, "argv", ["main.py", "--prepare-legacy-acceptance"]), \
                    patch("launcher.legacy_acceptance.prepare_data") as prepare, \
                    self.assertRaisesRegex(ValueError, "отдельную тестовую папку"):
                main.run()
            prepare.assert_not_called()
            self.assertFalse(default.exists())

    def test_explicit_candidate_preparation_uses_only_test_entry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "isolated"
            with patch.object(sys, "argv", ["main.py", "--prepare-legacy-acceptance", "--data", str(root)]), \
                    patch("launcher.legacy_acceptance.prepare_data") as prepare, \
                    patch.object(main, "App", side_effect=AssertionError("ordinary GUI must not start")):
                main.run()
            prepare.assert_called_once_with(root.resolve(), source_pid=None)

    def test_source_flag_alone_cannot_modify_a_build(self):
        with patch.object(sys, "argv", ["main.py", "--legacy-forge-source", "a" * 32]), \
                patch.object(main, "App", side_effect=AssertionError("ordinary GUI must not start")), \
                self.assertRaisesRegex(ValueError, "только с --prepare"):
            main.run()

if __name__ == "__main__":
    unittest.main()
