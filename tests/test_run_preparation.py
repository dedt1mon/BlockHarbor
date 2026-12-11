"""Prepare a copied recipe without launching a game or changing its inputs."""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

import minecraft_launcher_lib as mc

from launcher import builtin_mods, e4steam, execution_configs, execution_neoforge, game, lifecycle
from launcher import loader_catalog, preparation, run_candidates, run_manifest, run_materialize, skin_network
from launcher import run_preparation
from launcher.store import Store


RUNTIME = dict(execution_neoforge.RUNTIME)
MOD = b"selected mod payload\n" * 128
SEED = (b"attributeAdvancedTooltipDebugInfo = true\n"
        b'logLegacyTagWarnings = "DEV_SHORT"\n'
        b'logUntranslatedItemTagWarnings = "SILENCED"\n'
        b"maxAdhocChannelLimit = 2048\n"
        b"splitPacketMaxSizeLimitMb = 128\n")


def write_bytes(root, relative, content):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def zip_bytes(content):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(zipfile.ZipInfo("owned-fixture.txt", (2026, 1, 1, 0, 0, 0)), content)
    return output.getvalue()


def replace_with_backup_fixture(source, candidate, backup):
    """Controlled Linux stand-in; native Windows tests use ReplaceFileW itself."""
    source, candidate, backup = Path(source), Path(candidate), Path(backup)
    if backup.exists():
        raise FileExistsError(backup)
    os.replace(source, backup)
    os.replace(candidate, source)


class CopyFixture:
    """Plain helper, deliberately not an imported unittest.TestCase subclass."""

    def __init__(self, store):
        self.store, self.root = store, Path(store.root)
        self.original = store.create("Исходный NeoForge", "1.21.1", "neoforge")
        self.source = store.folder(self.original)
        write_bytes(self.source, "mods/selected.jar", MOD)
        write_bytes(self.source, execution_configs.CONFIG_PATH, SEED + b"# source-only comment\n")
        write_bytes(self.source, "saves/Original/level.dat", b"source-private-world")
        selected = execution_configs.select(self.source, RUNTIME)
        self.snapshot = run_manifest.capture(self.root, self.source, RUNTIME, configuration=selected)
        copied = run_materialize.create_profile(store, self.snapshot.snapshot_id, name="Копия для подготовки")
        self.pid, self.folder = copied["id"], store.folder(copied["id"])
        self.stamp = self.folder / game.STAMP
        self.receipt = self.folder / run_materialize.RECEIPT
        self.minimal_stamp, self.receipt_bytes = self.stamp.read_bytes(), self.receipt.read_bytes()
        self.private = {"saves/My World/level.dat": b"copy-private-world", "options.txt": b"private-options",
                        "config/personal-client.toml": b"personal = true\n", "screenshots/private.png": b"private-image"}
        for relative, content in self.private.items():
            write_bytes(self.folder, relative, content)
        # Projected semantics stay selected while personal comments remain local.
        self.config = self.folder / execution_configs.CONFIG_PATH
        self.config.write_bytes(self.config.read_bytes() + b"# copy-local comment\n")
        self.config_bytes = self.config.read_bytes()
        store.set_many({"mode": "local", "nickname": "PrivatePlayer", "active": self.original,
                        "performanceMemory:" + self.pid: "4096"})
        self.profiles = store.all()

    def assert_private(self, test):
        for relative, content in self.private.items():
            test.assertEqual((self.folder / relative).read_bytes(), content)
        test.assertEqual(self.store.get("nickname"), "PrivatePlayer")
        test.assertEqual(self.store.get("performanceMemory:" + self.pid), "4096")
        test.assertEqual((self.source / "saves/Original/level.dat").read_bytes(), b"source-private-world")

    def assert_unprepared(self, test):
        self.assert_private(test)
        test.assertEqual(self.store.all(), self.profiles)
        test.assertEqual(self.store.get("active"), self.original)
        test.assertEqual(self.stamp.read_bytes(), self.minimal_stamp)
        test.assertEqual(self.receipt.read_bytes(), self.receipt_bytes)


class FixtureInstaller:
    """Real game.install/_install with tiny publisher-checked input fixtures.

    Only external downloads, the vendor processor, and Java discovery are
    substituted. Shared-cache verification, install locking, cancellation,
    completed-loader receipts, and writing the full stamp remain real.
    """

    def __init__(self, test, fixture):
        self.test, self.fixture = test, fixture
        self.cache = fixture.root / "game-cache"
        self.library = zip_bytes(b"owned verified library")
        self.client = zip_bytes(b"owned verified client")
        self.library_path = "fixture/preparation/1/preparation-1.jar"
        self.library_url = "https://libraries.minecraft.net/" + self.library_path
        self.client_url = "https://piston-data.mojang.com/v1/objects/" + hashlib.sha1(self.client).hexdigest() + "/client.jar"
        self.payloads = {self.library_url: self.library, self.client_url: self.client}
        self.downloads, self.calls, self.processors = [], [], []
        self.cancel_stage = None
        self.on_processor = lambda: None
        self.java = self.cache / "runtime/owned-fixture-java.exe"
        self.provider = SimpleNamespace(get_installed_version=lambda version, pin: "neoforge-" + pin,
                                        _base=SimpleNamespace(install=self.processor))

    def activate(self):
        original_install = game.install

        def install(version, loader, cache, instance, status=lambda _message: None, *, required_loader_version=None):
            self.test.assertEqual((version, loader, required_loader_version), ("1.21.1", "neoforge", "21.1.267"))
            self.test.assertEqual(Path(cache), self.cache)
            self.test.assertNotEqual(Path(instance), self.fixture.folder)
            self.calls.append((version, loader, Path(cache), Path(instance), required_loader_version))
            return original_install(version, loader, cache, instance, status,
                                    required_loader_version=required_loader_version)

        for target, name, replacement in (
            (game, "install", install), (game, "_prepare_files", self.prepare_files),
            (game, "_minecraft_command", lambda installed, cache, options: [str(self.java), "-cp",
                str(game._manifest_path(Path(cache), installed).with_suffix(".jar")), "OwnedFixture"]),
            (mc.mod_loader, "get_mod_loader", lambda loader: self.provider),
            (mc.runtime, "get_executable_path", lambda component, cache: str(self.java)),
            (preparation, "runtime_problem", lambda *args: None),
            (preparation, "_receive", self.receive),
            (preparation, "_receive_requests", self.receive),
            (loader_catalog, "require_supported", lambda *args: None),
        ):
            self.test.enterContext(patch.object(target, name, side_effect=replacement))
        self.test.enterContext(patch.object(loader_catalog, "latest_neoforge", side_effect=AssertionError("Selected pin must not use latest")))
        self.test.enterContext(patch.object(builtin_mods, "planned_pin", side_effect=AssertionError("Explicit recipe already has an exact pin")))
        self.test.enterContext(patch("platform.architecture", return_value=("64bit", "")))
        return self

    def receive(self, url, output, limit, notify=lambda *_: None, *, deadline=None, session=None):
        self.downloads.append(url)
        payload = self.payloads[url]
        if self.cancel_stage == "download" and url == self.client_url:
            self.cancel_stage = None
            output.write(payload[:17])
            lifecycle.current_scope().cancel()
            lifecycle.check()
        output.write(payload)
        return {}, url

    def prepare_files(self, version, cache, callbacks, status):
        lifecycle.check()
        cache = Path(cache)
        self.test.assertEqual(cache, self.cache)
        write_bytes(cache, self.java.relative_to(cache), b"owned discovery fixture; never executed")
        if version == RUNTIME["minecraft"]:
            library = {"path": self.library_path, "url": self.library_url, "size": len(self.library),
                       "sha1": hashlib.sha1(self.library).hexdigest()}
            client = {"url": self.client_url, "size": len(self.client), "sha1": hashlib.sha1(self.client).hexdigest()}
            game._atomic_json(game._manifest_path(cache, version), {
                "id": version, "mainClass": "OwnedFixture", "libraries": [
                    {"name": "fixture:preparation:1", "downloads": {"artifact": library}}],
                "downloads": {"client": client}, "javaVersion": {"component": "owned-fixture", "majorVersion": 21},
            })
            downloader = preparation.Download(status, cache=cache)
            try:
                for url, target, entry in (
                    (self.library_url, cache / "libraries" / self.library_path, library),
                    (self.client_url, game._manifest_path(cache, version).with_suffix(".jar"), client),
                ):
                    downloader(url, target, sha1=entry["sha1"], minecraft_directory=cache)
            finally:
                downloader.close()
        else:
            self.test.assertEqual(version, RUNTIME["installedId"])
            source = game._manifest_path(cache, RUNTIME["minecraft"]).with_suffix(".jar")
            target = game._manifest_path(cache, version).with_suffix(".jar")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)

    def processor(self, version, cache, *, loader_version, java, callback):
        self.test.assertEqual((version, Path(cache), loader_version, java),
                              (RUNTIME["minecraft"], self.cache, RUNTIME["loaderVersion"], str(self.java)))
        self.processors.append(loader_version)
        self.on_processor()
        if self.cancel_stage == "processor":
            self.cancel_stage = None
            lifecycle.current_scope().cancel()
            lifecycle.check()
        game._atomic_json(game._manifest_path(self.cache, RUNTIME["installedId"]), {
            "id": RUNTIME["installedId"], "inheritsFrom": RUNTIME["minecraft"],
            "mainClass": "OwnedFixture", "libraries": [],
        })


class SnapshotPreparationTests(unittest.TestCase):
    def setUp(self):
        self.root = (Path(self.enterContext(tempfile.TemporaryDirectory())) / "Копии с пробелами").resolve()
        self.store = Store(self.root)
        self.fixture = CopyFixture(self.store)
        self.service = run_preparation.SnapshotPreparation(self.store)
        self.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
        if sys.platform != "win32":
            self.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replace_with_backup_fixture))
        for name in ("create_connection", "getaddrinfo"):
            self.enterContext(patch.object(socket, name, side_effect=AssertionError("No external network in preparation fixtures")))
        self.enterContext(patch.object(socket.socket, "connect", side_effect=AssertionError("No external network")))
        for target, name in ((game, "launch"), (game, "launch_local"),
                             (skin_network, "prepare_player"), (e4steam, "ensure_if_supported"),
                             (subprocess, "Popen")):
            self.enterContext(patch.object(target, name, side_effect=AssertionError("Preparation must not launch or prepare cosmetics")))
        self.installer = FixtureInstaller(self, self.fixture).activate()

    def prepare(self, **kwargs):
        return self.service.prepare(self.fixture.pid, self.fixture.snapshot.snapshot_id,
                                    status=kwargs.pop("status", lambda _message: None), **kwargs)

    def assert_prepared(self, result):
        self.assertEqual(result, {"preparedProfile": self.fixture.pid,
                                  "sourceSnapshotId": self.fixture.snapshot.snapshot_id,
                                  "installedId": RUNTIME["installedId"]})
        self.fixture.assert_private(self)
        self.assertEqual(self.store.all(), self.fixture.profiles)
        self.assertEqual(self.store.get("active"), self.fixture.original)
        self.assertEqual((self.fixture.folder / "mods/selected.jar").read_bytes(), MOD)
        self.assertEqual(self.fixture.config.read_bytes(), self.fixture.config_bytes)
        self.assertEqual(self.fixture.receipt.read_bytes(), self.fixture.receipt_bytes)
        stamp = game._record(self.fixture.folder)
        self.assertEqual(stamp, {"version": "1.21.1", "loader": "neoforge", "loader_version": "21.1.267",
                                 "id": "neoforge-21.1.267", "cache": str(self.root / "game-cache"), "java": None})
        self.assertTrue(game._completed_loader(self.installer.cache, "1.21.1", "neoforge", "21.1.267", "neoforge-21.1.267"))

    def test_real_install_pipeline_prepares_exact_pin_in_staging_and_reuses_verified_cache(self):
        result = self.prepare()
        self.assert_prepared(result)
        self.assertEqual(len(self.installer.calls), 1)
        self.assertEqual(self.installer.processors, ["21.1.267"])
        self.assertEqual(self.installer.downloads, [self.installer.library_url, self.installer.client_url])
        first_stamp = self.fixture.stamp.read_bytes()
        self.assert_prepared(self.prepare())
        self.assertEqual(self.installer.processors, ["21.1.267"])
        self.assertEqual(self.installer.downloads, [self.installer.library_url, self.installer.client_url])
        self.assertEqual(self.fixture.stamp.read_bytes(), first_stamp)

    def test_state_reads_only_metadata_and_keeps_private_paths_out_of_result(self):
        read = run_manifest._read_file

        def metadata_only(path, **kwargs):
            self.assertFalse(Path(path).is_relative_to(self.fixture.folder / "mods"))
            self.assertFalse(Path(path).is_relative_to(self.fixture.folder / "config"))
            return read(path, **kwargs)

        with patch.object(run_manifest, "_read_file", side_effect=metadata_only), \
                patch.object(run_candidates, "_inspect", side_effect=AssertionError("State must not inspect selected contents")), \
                patch.object(game, "install", side_effect=AssertionError("State must not install")):
            state = self.service.state(self.fixture.pid)
        self.assertEqual(state["format"], "BlockHarborSnapshotPreparation/1")
        item = state["item"]
        self.assertEqual(item["profileId"], self.fixture.pid)
        self.assertEqual(item["snapshotId"], self.fixture.snapshot.snapshot_id)
        self.assertEqual(item["runtime"], {key: RUNTIME[key] for key in ("minecraft", "loader", "loaderVersion")})
        self.assertTrue(item["canPrepare"])
        self.assertNotIn(str(self.root), json.dumps(state))
        self.assertNotIn("PrivatePlayer", json.dumps(state))
        self.fixture.assert_unprepared(self)

    def test_missing_corrupt_or_wrong_provenance_is_rejected_before_install(self):
        value = json.loads(self.fixture.receipt_bytes)
        variants = [None, b"{", json.dumps({**value, "format": "foreign"}).encode(),
                    json.dumps({**value, "snapshotId": "f" * 64}).encode(),
                    json.dumps({**value, "shareable": True}).encode(),
                    json.dumps({**value, "scope": "whole-world"}).encode()]
        for raw in variants:
            with self.subTest(receipt=raw):
                if raw is None:
                    self.fixture.receipt.unlink()
                else:
                    self.fixture.receipt.write_bytes(raw)
                with self.assertRaises((ValueError, OSError)):
                    self.prepare()
                self.assertEqual(self.installer.calls, [])
                self.assertEqual(self.fixture.stamp.read_bytes(), self.fixture.minimal_stamp)
                self.fixture.receipt.write_bytes(self.fixture.receipt_bytes)
        self.fixture.assert_unprepared(self)

    def test_wrong_or_missing_pin_and_wrong_selected_snapshot_never_choose_latest(self):
        stamp = json.loads(self.fixture.minimal_stamp)
        for pin in (None, "21.1.266", "../21.1.267"):
            with self.subTest(pin=pin):
                self.fixture.stamp.write_text(json.dumps({**stamp, "loader_version": pin}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(self.installer.calls, [])
        self.fixture.stamp.write_bytes(self.fixture.minimal_stamp)
        with self.assertRaises(ValueError):
            self.service.prepare(self.fixture.pid, "f" * 64, status=lambda _message: None)
        self.fixture.assert_unprepared(self)

    def test_unsupported_platform_prism_and_busy_profile_are_unavailable(self):
        with patch.object(run_preparation, "_windows_x64", return_value=False):
            state = self.service.state(self.fixture.pid)
            self.assertTrue(state["item"] is None or not state["item"]["canPrepare"])
            with self.assertRaises(ValueError):
                self.prepare()
        for mode in ("prism",):
            self.store.set("mode", mode)
            state = self.service.state(self.fixture.pid, mode=mode)
            self.assertTrue(state["item"] is None or not state["item"]["canPrepare"])
            with self.assertRaises(ValueError):
                self.prepare()
        self.store.set("mode", "local")
        self.assertFalse(self.service.state(self.fixture.pid, busy=True)["item"]["canPrepare"])
        with self.assertRaises(ValueError):
            self.prepare(busy=lambda _pid: True)
        self.assertEqual(self.installer.calls, [])
        self.fixture.assert_unprepared(self)

    def test_changed_selected_mod_extra_mod_and_bad_projection_stop_before_install(self):
        mod = self.fixture.folder / "mods/selected.jar"
        before = mod.stat()
        changed = b"x" * len(MOD)
        for variant in ("same-size-mtime", "extra", "bad-config"):
            with self.subTest(variant=variant):
                extra = self.fixture.folder / "mods/late.jar"
                if variant == "same-size-mtime":
                    mod.write_bytes(changed)
                    os.utime(mod, ns=(before.st_atime_ns, before.st_mtime_ns))
                elif variant == "extra":
                    extra.write_bytes(b"unselected bytes")
                else:
                    self.fixture.config.write_bytes(b"not valid TOML = [[[\n")
                with self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(self.installer.calls, [])
                self.assertEqual(self.fixture.stamp.read_bytes(), self.fixture.minimal_stamp)
                mod.write_bytes(MOD)
                extra.unlink(missing_ok=True)
                self.fixture.config.write_bytes(self.fixture.config_bytes)
        self.fixture.assert_unprepared(self)

    def test_selected_files_changed_during_install_are_preserved_and_never_published(self):
        for variant in ("same-size-mtime", "extra", "bad-config"):
            with self.subTest(variant=variant):
                mod = self.fixture.folder / "mods/selected.jar"
                extra = self.fixture.folder / "mods/late.jar"
                changed = b"x" * len(MOD)

                def mutate(name, context):
                    if name == "installed":
                        if variant == "same-size-mtime":
                            before = mod.stat()
                            mod.write_bytes(changed)
                            os.utime(mod, ns=(before.st_atime_ns, before.st_mtime_ns))
                        elif variant == "extra":
                            extra.write_bytes(b"manual late mod")
                        else:
                            self.fixture.config.write_bytes(b"unparseable = [[[\n")

                with patch.object(run_preparation, "_checkpoint", side_effect=mutate), self.assertRaises(ValueError):
                    self.prepare()
                if variant == "same-size-mtime":
                    self.assertEqual(mod.read_bytes(), changed)
                elif variant == "extra":
                    self.assertEqual(extra.read_bytes(), b"manual late mod")
                else:
                    self.assertEqual(self.fixture.config.read_bytes(), b"unparseable = [[[\n")
                self.fixture.assert_unprepared(self)
                mod.write_bytes(MOD)
                extra.unlink(missing_ok=True)
                self.fixture.config.write_bytes(self.fixture.config_bytes)

    def test_mod_changed_immediately_after_second_inspection_cannot_become_new_baseline(self):
        inspect = run_candidates._inspect
        inspections = []
        mod = self.fixture.folder / "mods/selected.jar"
        changed = b"x" * len(MOD)

        def inspect_then_change(*args, **kwargs):
            result = inspect(*args, **kwargs)
            inspections.append(result)
            if len(inspections) == 2:
                before = mod.stat()
                mod.write_bytes(changed)
                os.utime(mod, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
            return result

        with patch.object(run_candidates, "_inspect", side_effect=inspect_then_change), self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(len(inspections), 2)
        self.assertEqual(mod.read_bytes(), changed)
        self.fixture.assert_unprepared(self)

    def test_projected_config_changed_after_verification_is_rechecked_before_publication(self):
        changed = self.fixture.config_bytes.replace(b"maxAdhocChannelLimit = 2048", b"maxAdhocChannelLimit = 3072")
        self.assertNotEqual(changed, self.fixture.config_bytes)
        for boundary in ("verified", "before-publish"):
            with self.subTest(boundary=boundary):
                observed = []

                def mutate(name, context):
                    if name == boundary:
                        observed.append(name)
                        before = self.fixture.config.stat()
                        self.fixture.config.write_bytes(changed)
                        # Content proof must notice an effective config change
                        # even when an external editor restores its timestamp.
                        os.utime(self.fixture.config, ns=(before.st_atime_ns, before.st_mtime_ns))

                with patch.object(run_preparation, "_checkpoint", side_effect=mutate), self.assertRaises(ValueError):
                    self.prepare()
                self.assertEqual(observed, [boundary])
                self.assertEqual(self.fixture.config.read_bytes(), changed)
                self.fixture.assert_unprepared(self)
                self.fixture.config.write_bytes(self.fixture.config_bytes)

    def test_cancellation_before_publication_stops_but_after_publication_keeps_success(self):
        for boundary in ("before-publish", "published"):
            with self.subTest(boundary=boundary):
                scope = lifecycle.CancellationScope()
                observed = []

                def cancel(name, context):
                    if name == boundary:
                        observed.append(name)
                        scope.cancel()

                if boundary == "before-publish":
                    with patch.object(run_preparation, "_checkpoint", side_effect=cancel), \
                            lifecycle.bind(scope), self.assertRaises(lifecycle.OperationCancelled):
                        self.prepare()
                    self.fixture.assert_unprepared(self)
                else:
                    with patch.object(run_preparation, "_checkpoint", side_effect=cancel), lifecycle.bind(scope):
                        result = self.prepare()
                    self.assert_prepared(result)
                self.assertEqual(observed, [boundary])
                self.assertTrue(scope.event.is_set())

    def test_stamp_changed_during_install_or_at_publication_is_preserved(self):
        for boundary in ("installed", "before-publish"):
            with self.subTest(boundary=boundary):
                changed = json.dumps({**json.loads(self.fixture.minimal_stamp), "manual": boundary}).encode()
                candidate_bytes = []

                def mutate(name, context):
                    if name == boundary:
                        candidate_bytes.append((context["staging"] / game.STAMP).read_bytes())
                        self.fixture.stamp.write_bytes(changed)

                with patch.object(run_preparation, "_checkpoint", side_effect=mutate), self.assertRaises(ValueError):
                    self.prepare()
                if boundary == "installed":
                    self.assertEqual(self.fixture.stamp.read_bytes(), changed)
                else:
                    saved = [path.read_bytes() for path in self.root.rglob("*")
                             if path.is_file() and path.stat().st_size < 16384]
                    self.assertIn(changed, saved, "The actual displaced stamp was lost")
                    self.assertIn(candidate_bytes[0], saved, "The prepared replacement was lost")
                self.assertEqual(self.fixture.receipt.read_bytes(), self.fixture.receipt_bytes)
                self.fixture.assert_private(self)
                self.assertEqual(self.store.all(), self.fixture.profiles)
                self.assertEqual(self.store.get("active"), self.fixture.original)
                self.fixture.stamp.write_bytes(self.fixture.minimal_stamp)

    def test_stamp_written_inside_replace_boundary_is_retained_with_candidate_on_conflict(self):
        actual_replace = run_preparation._replace_stamp_with_backup
        changed = json.dumps({**json.loads(self.fixture.minimal_stamp), "manual": "last writer after final check"}).encode()
        paths, candidate_bytes = [], []

        def replace_after_writer(source, candidate, backup):
            Path(source).write_bytes(changed)
            paths.extend([Path(source), Path(candidate), Path(backup)])
            candidate_bytes.append(Path(candidate).read_bytes())
            return actual_replace(source, candidate, backup)

        with patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replace_after_writer), self.assertRaises(ValueError):
            self.prepare()
        self.assertTrue(paths)
        saved = [path.read_bytes() for path in self.root.rglob("*") if path.is_file() and path.stat().st_size < 16384]
        self.assertIn(changed, saved, "The actual displaced stamp was lost")
        self.assertIn(candidate_bytes[0], saved, "The prepared replacement was lost after a conflict")
        self.assertEqual(self.fixture.receipt.read_bytes(), self.fixture.receipt_bytes)
        self.fixture.assert_private(self)
        self.assertEqual(self.store.all(), self.fixture.profiles)
        self.assertEqual(self.store.get("active"), self.fixture.original)

    def test_replaced_provenance_after_install_is_not_overwritten_or_authorized(self):
        changed = self.fixture.receipt_bytes.replace(b"selected-inputs", b"manual-inputs")

        def mutate(name, context):
            if name == "installed":
                temporary = self.fixture.folder / "replacement-receipt"
                temporary.write_bytes(changed)
                os.replace(temporary, self.fixture.receipt)

        with patch.object(run_preparation, "_checkpoint", side_effect=mutate), self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(self.fixture.receipt.read_bytes(), changed)
        self.assertEqual(self.fixture.stamp.read_bytes(), self.fixture.minimal_stamp)
        self.fixture.assert_private(self)

    def test_busy_profile_detected_after_install_does_not_publish(self):
        busy = []

        def mutate(name, context):
            if name == "installed":
                busy.append(self.fixture.pid)

        with patch.object(run_preparation, "_checkpoint", side_effect=mutate), self.assertRaises(ValueError):
            self.prepare(busy=lambda pid: pid in busy)
        self.fixture.assert_unprepared(self)

    def test_cancelled_download_keeps_verified_cache_and_allows_repeat(self):
        self.cancel_and_repeat("download")

    def test_cancelled_processor_keeps_verified_cache_and_allows_repeat(self):
        self.cancel_and_repeat("processor")

    def cancel_and_repeat(self, stage):
        self.installer.cancel_stage = stage
        with lifecycle.bind(lifecycle.CancellationScope()), self.assertRaises(lifecycle.OperationCancelled):
            self.prepare()
        self.fixture.assert_unprepared(self)
        self.assertEqual((self.installer.cache / "libraries" / self.installer.library_path).read_bytes(), self.installer.library)
        self.assertEqual(self.installer.downloads.count(self.installer.library_url), 1)
        self.assert_prepared(self.prepare())
        self.assertEqual(self.installer.downloads.count(self.installer.library_url), 1)

    def test_source_and_pruned_terminal_copy_receipt_are_not_required(self):
        self.store.move_profile(self.fixture.original)
        self.store.purge_profile(self.fixture.original)
        with self.store.connection() as db:
            db.execute("DELETE FROM snapshot_copy_operations WHERE phase='committed'")
        profiles, active = self.store.all(), self.store.get("active")
        with patch.object(run_manifest, "capture", side_effect=AssertionError("No new source game capture")):
            result = self.prepare()
        self.assertEqual(result["preparedProfile"], self.fixture.pid)
        self.assertEqual(self.store.all(), profiles)
        self.assertEqual(self.store.get("active"), active)
        self.assertFalse(self.fixture.source.exists())
        self.assertEqual(self.fixture.receipt.read_bytes(), self.fixture.receipt_bytes)
        self.assertEqual(game._record(self.fixture.folder)["id"], RUNTIME["installedId"])

    def test_wrong_installer_result_or_foreign_full_stamp_cannot_publish(self):
        real_install = game.install
        for variant in ("return-id", "pin", "cache"):
            with self.subTest(variant=variant):

                def wrong_result(*args, **kwargs):
                    result = real_install(*args, **kwargs)
                    if variant == "return-id":
                        return "neoforge-21.1.999"
                    stamp = Path(args[3]) / game.STAMP
                    value = json.loads(stamp.read_bytes())
                    value["loader_version" if variant == "pin" else "cache"] = "21.1.999" if variant == "pin" else str(self.root / "foreign-cache")
                    stamp.write_text(json.dumps(value), encoding="utf-8")
                    return result

                with patch.object(game, "install", side_effect=wrong_result), self.assertRaises(ValueError):
                    self.prepare()
                self.fixture.assert_unprepared(self)

    def test_hardlinked_stamp_is_rejected_without_changing_external_bytes(self):
        external = self.root / "external-stamp.json"
        external.write_bytes(self.fixture.minimal_stamp)
        self.fixture.stamp.unlink()
        os.link(external, self.fixture.stamp)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(external.read_bytes(), self.fixture.minimal_stamp)
        self.assertEqual(self.installer.calls, [])
        self.fixture.assert_unprepared(self)


@unittest.skipUnless(sys.platform == "win32", "ReplaceFileW is verified natively on Windows CI")
class NativePreparationPublicationTests(unittest.TestCase):
    def test_replacefile_preserves_the_actual_displaced_stamp_with_unicode_paths(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Подготовка с пробелами"
        root.mkdir()
        source, candidate, backup = (root / name for name in ("source.json", "candidate.json", "backup.json"))
        source.write_bytes(b"stamp changed immediately before native publication")
        candidate.write_bytes(b"complete prepared stamp")
        run_preparation._replace_stamp_with_backup(source, candidate, backup)
        self.assertEqual(source.read_bytes(), b"complete prepared stamp")
        self.assertEqual(backup.read_bytes(), b"stamp changed immediately before native publication")
        self.assertFalse(candidate.exists())


if __name__ == "__main__":
    unittest.main()
