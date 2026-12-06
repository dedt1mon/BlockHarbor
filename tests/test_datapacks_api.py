"""Authenticated datapack HTTP flows with isolated game, download and scanner inputs."""

import faulthandler
import io
import json
import hashlib
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from launcher import local_scan
from main import App, Handler, Server


def pack(pack_format=48):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo("pack.mcmeta"), json.dumps({"pack": {
            "pack_format": pack_format, "description": "HTTP datapack acceptance",
        }}))
        archive.writestr(zipfile.ZipInfo("data/blockharbor_test/function/check.mcfunction"), "say verified\n")
    return output.getvalue()


class DatapackApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="bh-datapack-api-")
        self.addCleanup(temp.cleanup)
        # These tests exercise HTTP consent and world isolation, not the host's
        # Defender policy/scan subprocesses (covered in test_import_local_scan).
        # A real scan may take longer than the bounded five-second HTTP client.
        scanner = patch("launcher.datapacks.local_scan.scan", return_value={
            "status": "not-performed", "blocked": False, "engine": "",
            "message": "Fixture: external antivirus scanning was not performed.",
        })
        self.scan = scanner.start()
        self.addCleanup(scanner.stop)
        self.app = App(Path(temp.name))
        self.pid = self.app.store.create("Первая сборка", "1.21.1", "vanilla")
        self.other = self.app.store.create("Вторая сборка", "1.21.1", "vanilla")
        self.worlds = {}
        for pid, name in ((self.pid, "Первый мир"), (self.pid, "Второй мир"), (self.other, "Другой мир")):
            path = self.app.store.folder(pid) / "saves" / name
            path.mkdir(parents=True)
            (path / "level.dat").write_bytes((pid + name).encode())
            self.worlds[pid, name] = path
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=.02), daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.opener = build_opener(ProxyHandler({}))

    def close(self):
        self.app.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, path, data=None, *, auth=True, origin=None, timeout=5):
        headers = {"Authorization": "Bearer " + self.app.token} if auth else {}
        if origin:
            headers["Origin"] = origin
        if data is not None:
            if isinstance(data, bytes):
                headers["Content-Type"] = "application/octet-stream"
            else:
                data = json.dumps(data).encode()
                headers["Content-Type"] = "application/json"
        with self.opener.open(Request(self.base + path, data=data, headers=headers), timeout=timeout) as response:
            return json.loads(response.read())

    def query(self, **extra):
        return urlencode({"id": self.pid, "scope": "world", "world": "Первый мир", **extra})

    def preview(self, raw=None, **extra):
        return self.call("/api/datapacks/preview?" + self.query(name="example.zip", **extra),
                         pack() if raw is None else raw)

    def terminal(self, job):
        end = time.monotonic() + 8
        dumped = False
        while (remaining := end - time.monotonic()) > 0:
            try:
                current = self.call("/api/job", timeout=min(5, remaining))
            except TimeoutError:
                # A status read may hit its socket deadline on a busy host.
                # Capture the real wait once, then retry only this idempotent
                # GET within the original job budget. Never replay a mutation.
                if not dumped:
                    faulthandler.dump_traceback(all_threads=True)
                    dumped = True
            else:
                self.assertEqual(current["id"], job["id"])
                if time.monotonic() >= end:
                    break
                if not current["busy"]:
                    return current
            remaining = end - time.monotonic()
            if remaining > 0:
                time.sleep(min(.01, remaining))
        self.fail("Datapack job did not finish within eight seconds")

    def install(self, preview, **extra):
        return self.terminal(self.call("/api/datapacks/install", {
            "token": preview["token"], "backup": True,
            "consentPaxi": False, "acknowledgeRisk": False, **extra,
        }))

    def assert_error(self, code, path, data=None, **kwargs):
        with self.assertRaises(HTTPError) as error:
            self.call(path, data, **kwargs)
        self.assertEqual(error.exception.code, code)
        result = json.loads(error.exception.read())
        error.exception.close()
        return result

    def test_normal_state_never_constructs_datapack_service(self):
        self.call("/api/state")
        self.call("/api/job")
        self.assertIsNone(getattr(self.app, "_datapacks", None))
        self.scan.assert_not_called()

    def test_auth_and_origin_checked_before_service_creation(self):
        for path, body in (("/api/datapacks/state?" + self.query(), None),
                           ("/api/datapacks/worlds?" + self.query(), None),
                           ("/api/datapacks/preview?" + self.query(name="example.zip"), pack()),
                           ("/api/datapacks/install", {"token": "unknown", "backup": True}),
                           ("/api/datapacks/change", {"id": self.pid, "backup": True}),
                           ("/api/datapacks/discard", {"token": "unknown"})):
            for kwargs in ({"auth": False}, {"origin": "https://untrusted.invalid"}):
                with self.subTest(path=path, **kwargs):
                    self.assert_error(403, path, body, **kwargs)
        self.assertIsNone(getattr(self.app, "_datapacks", None))
        self.scan.assert_not_called()

    def test_world_overview_lists_only_this_build_and_preserves_empty_worlds(self):
        view = self.call("/api/datapacks/worlds?" + self.query())
        self.assertEqual(self.pid, view["id"])
        self.assertEqual("Все миры сборки «Первая сборка»", view["targetLabel"])
        self.assertEqual({"Первый мир", "Второй мир"}, {row["name"] for row in view["worlds"]})
        self.assertTrue(all(row["packs"] == [] and row["supported"] for row in view["worlds"]))
        self.assertEqual([], view["sharedPacks"])
        self.assertFalse(view["running"])
        self.assertFalse(self.app.datapack_service().root.exists())
        self.scan.assert_not_called()
        with patch.object(self.app, "profile_running", return_value=True):
            running = self.call("/api/datapacks/worlds?" + self.query())
            self.assertTrue(running["running"])
            self.assertIn("Minecraft", running["runningReason"])

    def test_world_overview_removal_targets_only_selected_world_with_same_pack_name(self):
        for world in ("Первый мир", "Второй мир"):
            self.assertTrue(self.install(self.preview(world=world), backup=False)["ok"])
        view = self.call("/api/datapacks/worlds?" + self.query())
        selected = next(row for row in view["worlds"] if row["name"] == "Второй мир")
        installed = selected["packs"][0]
        result = self.terminal(self.call("/api/datapacks/change", {
            "id": self.pid, "scope": "world", "world": selected["name"],
            "name": installed["name"], "expectedSha256": installed["sha256"],
            "operation": "remove", "backup": False, "acknowledgeRisk": True,
        }))
        self.assertTrue(result["ok"], result)
        self.assertEqual(pack(), (self.worlds[self.pid, "Первый мир"] / "datapacks/example.zip").read_bytes())
        self.assertFalse((self.worlds[self.pid, "Второй мир"] / "datapacks/example.zip").exists())
        self.assertFalse((self.worlds[self.other, "Другой мир"] / "datapacks").exists())
        refreshed = self.call("/api/datapacks/worlds?" + self.query())
        self.assertEqual({"Первый мир": 1, "Второй мир": 0}, {row["name"]: len(row["packs"]) for row in refreshed["worlds"]})

    def test_shared_install_automatically_installs_exact_required_dependencies_over_http(self):
        from launcher import datapacks
        pid = self.app.store.create("Автоматические компоненты", "1.21.1", "neoforge")
        catalog, payloads, downloaded = [], {}, []
        for key, number in (("paxi", "5.1.3"), ("yungsapi", "5.1.9")):
            version = "1.21.1-NeoForge-" + number
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as archive:
                archive.writestr("META-INF/neoforge.mods.toml", '\n'.join([
                    'modLoader="javafml"', 'loaderVersion="[4,)"', 'license="LGPL"', '[[mods]]',
                    'modId="' + key + '"', 'version="' + version + '"', 'displayName="' + key + '"',
                ]))
            filename = key + ".jar"
            payloads[filename] = out.getvalue()
            catalog.append({"id": key, "name": key, "version": version, "versionId": key + "Version", "projectId": key + "Project",
                            "filename": filename, "url": "https://cdn.modrinth.com/fixture/" + filename,
                            "size": len(payloads[filename]), "sha512": hashlib.sha512(payloads[filename]).hexdigest()})

        def download(release, destination, _transfers=None, _status=lambda _message: None):
            downloaded.append(release.filename)
            destination.write_bytes(payloads[release.filename])

        with patch.object(datapacks, "PAXI_CATALOG", catalog), patch.object(datapacks.modrinth, "_download", side_effect=download):
            preview = self.preview(id=pid, scope="build", world="")
            self.assertFalse(preview["paxiConsentRequired"])
            self.assertEqual({"paxi", "yungsapi"}, {row["id"] for row in preview["automaticDependencies"]})
            self.assertEqual([], downloaded)
            result = self.terminal(self.call("/api/datapacks/install", {
                "token": preview["token"], "backup": False, "consentPaxi": False,
            }))
        self.assertTrue(result["ok"], result)
        self.assertEqual(["paxi.jar", "yungsapi.jar"], downloaded)
        root = self.app.store.folder(pid)
        self.assertEqual(pack(), (root / "config/paxi/datapacks/example.zip").read_bytes())
        for name, raw in payloads.items():
            self.assertEqual(raw, (root / "mods" / name).read_bytes())

    def test_preview_reports_scanner_not_performed_without_claiming_clean(self):
        preview = self.preview()
        self.scan.assert_called_once()
        self.assertEqual(preview["scan"], self.scan.return_value)
        self.assertIn(self.scan.return_value["message"], preview["warnings"])
        self.assertFalse(preview["blocked"])
        self.assertFalse((self.worlds[self.pid, "Первый мир"] / "datapacks/example.zip").exists())

    def test_scanner_rejection_never_issues_token_or_changes_a_world(self):
        before = {key: (folder / "level.dat").read_bytes() for key, folder in self.worlds.items()}
        previous_job = self.call("/api/job")["id"]
        for status in ("threat", "not-performed"):
            with self.subTest(status=status):
                scan = {"status": status, "blocked": True, "engine": "Fixture scanner",
                        "message": "Fixture: scanner refused this archive."}
                self.scan.side_effect = local_scan.ScanBlocked(scan)
                result = self.assert_error(
                    400, "/api/datapacks/preview?" + self.query(name="example.zip"), pack())
                self.assertEqual(result["error"], scan["message"])
                self.assertNotIn("token", result)
                service = self.app.datapack_service()
                self.assertFalse(service.previews)
                self.assertFalse(list(service.root.glob("preview-*")))
                current_job = self.call("/api/job")
                self.assertEqual(current_job["id"], previous_job)
                self.assertFalse(current_job["busy"])
                for key, folder in self.worlds.items():
                    self.assertEqual((folder / "level.dat").read_bytes(), before[key])
                    self.assertFalse((folder / "datapacks/example.zip").exists())

    def test_preview_then_install_changes_only_token_target_and_backup_restores(self):
        target = self.worlds[self.pid, "Первый мир"]
        before = (target / "level.dat").read_bytes()
        preview = self.preview()
        self.assertEqual(preview["id"], self.pid)
        self.assertEqual(preview["world"], "Первый мир")
        self.assertFalse(preview["blocked"])
        self.assertEqual(preview["compatibility"]["status"], "compatible")
        self.assertFalse((target / "datapacks/example.zip").exists())
        result = self.install(preview, id=self.other, world="Другой мир", scope="build")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["profile"], self.pid)
        self.assertEqual(result["datapackToken"], preview["token"])
        self.assertEqual((target / "datapacks/example.zip").read_bytes(), pack())
        self.assertEqual((target / "level.dat").read_bytes(), before)
        for key, folder in self.worlds.items():
            if folder != target:
                self.assertFalse((folder / "datapacks/example.zip").exists(), key)
        points = self.app.care.state(self.pid)["snapshots"]
        world_points = [row for row in points if row["scope"] == "world" and row["world"] == "Первый мир"]
        self.assertTrue(world_points)
        self.app.care.restore(self.pid, world_points[0]["id"])
        self.assertFalse((target / "datapacks/example.zip").exists())
        self.assertEqual((target / "level.dat").read_bytes(), before)

    def test_explicit_backup_and_typed_consent_required_before_job(self):
        preview = self.preview()
        original_job = self.app.job_snapshot()["id"]
        cases = ({}, {"backup": "false"}, {"backup": 0},
                 {"backup": True, "consentPaxi": "yes"},
                 {"backup": True, "acknowledgeRisk": 1})
        for choices in cases:
            with self.subTest(choices=choices):
                self.assert_error(400, "/api/datapacks/install", {"token": preview["token"], **choices})
                self.assertEqual(self.app.job_snapshot()["id"], original_job)

    def test_running_profile_has_clear_state_and_cannot_start_mutation(self):
        with patch.object(self.app, "profile_running", return_value=True):
            state = self.call("/api/datapacks/state?" + self.query())
            self.assertTrue(state["running"])
            self.assertIn("Minecraft", state["runningReason"])
            preview = self.preview()
            self.assertTrue(preview["blocked"])
            self.assertTrue(preview["running"])
            self.assert_error(400, "/api/datapacks/install", {"token": preview["token"], "backup": True})
            self.assertFalse(self.app.job_snapshot()["busy"])
        self.assertFalse((self.worlds[self.pid, "Первый мир"] / "datapacks/example.zip").exists())

    def test_backup_can_be_declined_explicitly(self):
        result = self.install(self.preview(), backup=False)
        self.assertTrue(result["ok"], result)
        self.assertFalse(self.app.care.state(self.pid)["snapshots"])

    def test_incompatible_pack_never_installs(self):
        preview = self.preview(pack(15))
        self.assertTrue(preview["blocked"])
        self.assertEqual(preview["compatibility"]["status"], "incompatible")
        result = self.install(preview)
        self.assertFalse(result["ok"])
        self.assertFalse((self.worlds[self.pid, "Первый мир"] / "datapacks/example.zip").exists())

    def test_same_filename_does_not_overwrite_existing_pack(self):
        target = self.worlds[self.pid, "Первый мир"] / "datapacks/example.zip"
        target.parent.mkdir()
        target.write_bytes(b"existing author bytes")
        preview = self.preview()
        self.assertTrue(preview["blocked"])
        result = self.install(preview)
        self.assertFalse(result["ok"])
        self.assertEqual(target.read_bytes(), b"existing author bytes")

    def test_vanilla_build_scope_is_unsupported_but_world_is_supported(self):
        build = self.call("/api/datapacks/state?" + self.query(scope="build", world=""))
        world = self.call("/api/datapacks/state?" + self.query())
        self.assertFalse(build["supported"])
        self.assertTrue(world["supported"])

    def test_discarded_preview_cannot_be_replayed(self):
        preview = self.preview()
        self.assertTrue(self.call("/api/datapacks/discard", {"token": preview["token"]})["ok"])
        self.assert_error(400, "/api/datapacks/install", {"token": preview["token"], "backup": True})

    def test_get_never_performs_install_and_json_array_is_rejected(self):
        self.assert_error(404, "/api/datapacks/install")
        self.assert_error(400, "/api/datapacks/install", [])
        self.assert_error(400, "/api/datapacks/not-an-action", {"backup": True})
        self.assertFalse(self.app.job_snapshot()["busy"])

    def test_second_install_does_not_wait_on_worker_lock_or_freeze_normal_state(self):
        preview = self.preview()
        service = self.app.datapack_service()
        entered, release = threading.Event(), threading.Event()

        def held_install(_token, **_kwargs):
            with service.lock:
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("Test worker release was not signalled")
                return {"ok": False, "message": "Fixture: aborted before publication"}

        with patch.object(service, "install", side_effect=held_install):
            first = self.call("/api/datapacks/install", {"token": preview["token"], "backup": True})
            try:
                self.assertTrue(entered.wait(2))
                result = self.assert_error(400, "/api/datapacks/install", {"token": preview["token"], "backup": True})
                self.assertIn("Дождись", result["error"])
                self.assertEqual(self.call("/api/state")["job"]["id"], first["id"])
            finally:
                release.set()
            self.assertFalse(self.terminal(first)["ok"])
        # Even a failed/cancelled worker relinquishes its staged ZIP/token.
        deadline = time.monotonic() + 2
        while preview["token"] in service.previews and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertNotIn(preview["token"], service.previews)

    def test_change_uses_expected_bytes_and_preserves_its_job_identity(self):
        self.assertTrue(self.install(self.preview(), backup=False)["ok"])
        state = self.call("/api/datapacks/state?" + self.query())
        row = next(row for row in state["packs"] if row["source"] == "world")
        body = {"id": self.pid, "scope": "world", "world": "Первый мир", "name": row["name"],
                "operation": "disable", "expectedSha256": row["sha256"], "backup": True, "acknowledgeRisk": True}
        result = self.terminal(self.call("/api/datapacks/change", body))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["datapackName"], row["name"])
        self.assertEqual(result["datapackOperation"], "disable")
        self.assertEqual(result["datapackWorld"], "Первый мир")
        target = self.worlds[self.pid, "Первый мир"] / "datapacks"
        self.assertFalse((target / "example.zip").exists())
        self.assertEqual((target / "example.zip.disabled").read_bytes(), pack())

    def test_remove_enabled_and_disabled_zip_is_scoped_and_backup_restores_bytes(self):
        # The same filename can legitimately exist in several worlds. The
        # unified manager must send the selected scope, never delete by name
        # across the whole profile (or across profiles).
        for pid, world in self.worlds:
            preview = self.preview(id=pid, world=world)
            self.assertTrue(self.install(preview, backup=False)["ok"])
        before = {key: (folder / "level.dat").read_bytes() for key, folder in self.worlds.items()}
        target = self.worlds[self.pid, "Первый мир"] / "datapacks"
        for disabled in (False, True):
            with self.subTest(disabled=disabled):
                row = self.call("/api/datapacks/state?" + self.query())["packs"][0]
                body = {"id": self.pid, "scope": "world", "world": "Первый мир",
                        "name": row["name"], "expectedSha256": row["sha256"],
                        "backup": False, "acknowledgeRisk": True}
                if disabled:
                    result = self.terminal(self.call("/api/datapacks/change", {**body, "operation": "disable"}))
                    self.assertTrue(result["ok"], result)
                    body["name"] = "example.zip.disabled"
                old_points = {row["id"] for row in self.app.care.state(self.pid)["snapshots"]}
                result = self.terminal(self.call("/api/datapacks/change", {**body, "operation": "remove", "backup": True}))
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["datapackScope"], "world")
                self.assertEqual(result["datapackWorld"], "Первый мир")
                self.assertEqual(result["datapackOperation"], "remove")
                self.assertEqual([], list(target.iterdir()))
                self.assertEqual([], self.call("/api/datapacks/state?" + self.query())["packs"])
                for key, folder in self.worlds.items():
                    self.assertEqual((folder / "level.dat").read_bytes(), before[key])
                    if folder / "datapacks" != target:
                        self.assertEqual((folder / "datapacks/example.zip").read_bytes(), pack())
                points = [row for row in self.app.care.state(self.pid)["snapshots"] if row["id"] not in old_points]
                self.assertEqual([(row["scope"], row["world"]) for row in points], [("world", "Первый мир")])
                self.app.care.restore(self.pid, points[0]["id"])
                self.assertEqual((target / body["name"]).read_bytes(), pack())

    def test_remove_running_world_cannot_start_job(self):
        self.assertTrue(self.install(self.preview(), backup=False)["ok"])
        row = self.call("/api/datapacks/state?" + self.query())["packs"][0]
        body = {"id": self.pid, "scope": "world", "world": "Первый мир", "name": row["name"],
                "operation": "remove", "expectedSha256": row["sha256"], "backup": True, "acknowledgeRisk": True}
        previous_job = self.app.job_snapshot()["id"]
        with patch.object(self.app, "profile_running", return_value=True):
            result = self.assert_error(400, "/api/datapacks/change", body)
            self.assertIn("Minecraft", result["error"])
        self.assertEqual(self.app.job_snapshot()["id"], previous_job)
        self.assertFalse(self.app.care.state(self.pid)["snapshots"])
        self.assertEqual((self.worlds[self.pid, "Первый мир"] / "datapacks/example.zip").read_bytes(), pack())

    def test_remove_stale_list_cannot_delete_changed_zip(self):
        self.assertTrue(self.install(self.preview(), backup=False)["ok"])
        row = self.call("/api/datapacks/state?" + self.query())["packs"][0]
        target = self.worlds[self.pid, "Первый мир"] / "datapacks/example.zip"
        changed = pack(41)
        target.write_bytes(changed)
        result = self.terminal(self.call("/api/datapacks/change", {
            "id": self.pid, "scope": "world", "world": "Первый мир", "name": row["name"],
            "operation": "remove", "expectedSha256": row["sha256"], "backup": True, "acknowledgeRisk": True,
        }))
        self.assertFalse(result["ok"])
        self.assertIn("изменился", result["message"])
        self.assertEqual(target.read_bytes(), changed)
        self.assertFalse(self.app.care.state(self.pid)["snapshots"])


class DatapackPollingDeadlineTests(unittest.TestCase):
    """Exercise polling deadlines without a server, sleeps or real thread dumps."""

    def setUp(self):
        self.clock = 100.0
        self.api = DatapackApiTests()
        self.api.call = Mock()
        self.job = {"id": "fixture-job"}
        self.finished = {**self.job, "busy": False, "ok": True}
        monotonic = patch.object(time, "monotonic", side_effect=lambda: self.clock)
        sleep = patch.object(time, "sleep", side_effect=self.advance)
        dump = patch.object(faulthandler, "dump_traceback")
        for mocked in (monotonic, sleep, dump):
            mocked.start()
            self.addCleanup(mocked.stop)
        self.dump = faulthandler.dump_traceback

    def advance(self, seconds):
        self.clock += seconds

    def test_status_timeout_retries_get_without_replaying_install(self):
        reads = []

        def respond(path, data=None, *, timeout=None):
            if data is not None:
                self.assertEqual(path, "/api/datapacks/install")
                return self.job
            self.assertEqual(path, "/api/job")
            reads.append(timeout)
            if len(reads) == 1:
                self.advance(timeout)
                raise TimeoutError("fixture delayed status")
            self.advance(.05)
            return self.finished

        self.api.call.side_effect = respond
        result = self.api.install({"token": "fixture-preview"}, backup=False)
        self.assertEqual(result, self.finished)
        self.assertEqual(self.api.call.call_count, 3)
        self.assertEqual(self.api.call.call_args_list[0], call("/api/datapacks/install", {
            "token": "fixture-preview", "backup": False,
            "consentPaxi": False, "acknowledgeRisk": False,
        }))
        self.assertEqual(reads[0], 5)
        self.assertAlmostEqual(reads[1], 2.99)
        self.assertLess(self.clock, 108)
        self.dump.assert_called_once_with(all_threads=True)

    def test_persistent_status_timeout_keeps_the_eight_second_deadline(self):
        reads = []

        def timeout(path, *, timeout):
            self.assertEqual(path, "/api/job")
            reads.append(timeout)
            self.advance(timeout)
            raise TimeoutError("fixture unavailable status")

        self.api.call.side_effect = timeout
        with self.assertRaisesRegex(AssertionError, "within eight seconds"):
            self.api.terminal(self.job)
        self.assertEqual(len(reads), 2)
        self.assertEqual(reads[0], 5)
        self.assertAlmostEqual(reads[1], 2.99)
        self.assertAlmostEqual(self.clock, 108)
        self.dump.assert_called_once_with(all_threads=True)

    def test_successful_response_after_deadline_is_rejected(self):
        def late_response(*args, **kwargs):
            self.advance(8.001)
            return self.finished

        self.api.call.side_effect = late_response
        with self.assertRaisesRegex(AssertionError, "within eight seconds"):
            self.api.terminal(self.job)
        self.api.call.assert_called_once_with("/api/job", timeout=5)
        self.dump.assert_not_called()

    def test_retried_status_cannot_belong_to_another_job(self):
        self.api.call.side_effect = [
            TimeoutError("fixture delayed status"),
            {**self.finished, "id": "another-job"},
        ]
        with self.assertRaises(AssertionError):
            self.api.terminal(self.job)
        self.assertEqual(self.api.call.call_count, 2)
        self.dump.assert_called_once_with(all_threads=True)

    def test_http_error_is_not_retried(self):
        error = HTTPError("http://127.0.0.1/api/job", 500, "fixture HTTP error", {}, None)
        self.api.call.side_effect = error
        with self.assertRaises(HTTPError) as raised:
            self.api.terminal(self.job)
        self.assertIs(raised.exception, error)
        self.api.call.assert_called_once_with("/api/job", timeout=5)
        self.dump.assert_not_called()
