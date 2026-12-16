"""Import acceptance at the service boundary, with real disk/ZIP/download code.

All profiles and caches belong to TemporaryDirectory. HTTP fixtures implement
official response semantics; these tests neither access an account nor claim a
live CurseForge or Minecraft/Windows acceptance run.
"""

import copy
import hashlib
import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from launcher import build_archive, build_import, curseforge, lifecycle, local_scan, pack_sources, transfers
from launcher.pack_hub import RECEIPT
from launcher.store import Store


CLEAN = {"status": "clean", "message": "Угроз не обнаружено", "blocked": False, "engine": "Test local scanner"}


def mod_jar(name="example", *, loader="neoforge", padding=0):
    """A real ZIP and loader descriptor, never executed by the test."""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        if loader == "fabric":
            archive.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": name, "version": "1.0"}))
        else:
            archive.writestr("META-INF/neoforge.mods.toml", '\n'.join([
                'modLoader="javafml"', 'loaderVersion="[1,)"', 'license="Test fixture"',
                '[[mods]]', f'modId="{name}"', 'version="1.0"', f'displayName="{name}"', "",
            ]))
        if padding:
            archive.writestr("fixture/payload.bin", b"x" * padding)
    return output.getvalue()


def mr_file(path, payload, *, optional=False, url=None):
    result = {"path": path, "fileSize": len(payload),
              "hashes": {name: hashlib.new(name, payload).hexdigest() for name in ("sha1", "sha512")},
              "downloads": [url or "https://cdn.modrinth.com/data/fixture/versions/exact/" + Path(path).name]}
    if optional:
        result["env"] = {"client": "optional", "server": "required"}
    return result


def archive_bytes(manifest, metadata, extras=()):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(manifest, json.dumps(metadata))
        for name, data in extras:
            archive.writestr(name, data)
    return output.getvalue()


def mr_pack(files=(), extras=(), *, dependencies=None):
    return archive_bytes("modrinth.index.json", {
        "formatVersion": 1, "game": "minecraft", "versionId": "pinned-1", "name": "Точная сборка",
        "dependencies": dependencies or {"minecraft": "1.21.1", "neoforge": "21.1.267"},
        "files": list(files),
    }, extras)


def cf_pack():
    return archive_bytes("manifest.json", {
        "manifestType": "minecraftModpack", "manifestVersion": 1, "name": "Точный CF",
        "minecraft": {"version": "1.21.1", "modLoaders": [{"id": "neoforge-21.1.267", "primary": True}]},
        "files": [{"projectID": 101, "fileID": 202, "required": True}], "overrides": "overrides",
    })


class OfficialCFMetadata:
    CDN_HOSTS = curseforge.CDN_HOSTS

    def __init__(self, payload, *, automatic=False):
        self.file = {"id": 202, "modId": 101, "gameId": 432, "isAvailable": True,
                     "fileName": "exact.jar", "fileLength": len(payload),
                     "hashes": [{"algo": 1, "value": hashlib.sha1(payload).hexdigest()},
                                {"algo": 2, "value": hashlib.md5(payload).hexdigest()}],
                     "gameVersions": ["1.21.1", "NeoForge"],
                     "downloadUrl": "https://edge.forgecdn.net/files/0/202/exact.jar" if automatic else None}
        self.project = {"id": 101, "gameId": 432, "classId": 6, "isAvailable": True,
                        "allowModDistribution": automatic,
                        "links": {"websiteUrl": "https://www.curseforge.com/minecraft/mc-mods/exact"}}

    def configured(self):
        return True

    def post(self, path, body):
        if path == "/mods/files" and body == {"fileIds": [202]}:
            return {"data": [copy.deepcopy(self.file)]}
        if path == "/mods" and body == {"modIds": [101]}:
            return {"data": [copy.deepcopy(self.project)]}
        raise AssertionError("Only exact official bulk metadata is expected")

    def get(self, path, **params):
        raise AssertionError("A distribution restriction must not trigger another download lookup")


class Response:
    def __init__(self, payload, *, code=200, headers=None, before_read=None):
        self.stream = io.BytesIO(payload)
        self.code = code
        self.headers = headers if headers is not None else {"Content-Length": str(len(payload)), "ETag": '"fixture-v1"'}
        self.before_read = before_read
        self.closed = False

    def getcode(self):
        return self.code

    def read(self, amount=-1):
        if self.before_read is not None:
            callback, self.before_read = self.before_read, None
            callback()
        if self.closed:
            raise OSError("Fixture response closed")
        return self.stream.read(amount)

    def close(self):
        self.closed = True


class BlockedResponse(Response):
    """Leave one verified-length chunk on disk, then wait for socket close."""
    def __init__(self, payload):
        super().__init__(payload)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.prefix = transfers.CHUNK
        self.first_read = True

    def read(self, amount=-1):
        if self.first_read:
            self.first_read = False
            return super().read(min(amount, self.prefix))
        self.entered.set()
        if not self.release.wait(5):
            raise AssertionError("Import did not close its blocked response")
        return super().read(amount)

    def close(self):
        super().close()
        self.release.set()


class BuildImportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(temporary.name)
        self.original = self.store.create("Мой прежний мир", "1.21.1", "neoforge")
        self.original_folder = self.store.folder(self.original)
        self.world = self.original_folder / "saves" / "Home" / "level.dat"
        self.world.parent.mkdir(parents=True)
        self.world.write_bytes(b"existing world -- never touch during import")
        self.store.set("nickname", "TemporaryTestPlayer")
        self.original_profile = self.store.profile(self.original)
        self.before_profiles = self.store.all()
        self.before_directories = set(self.store.instances.iterdir())
        self.manager = transfers.TransferManager(self.store.root)
        self.addCleanup(self.manager.close)
        self.service = build_import.ImportService(self.store, self.manager)
        self.addCleanup(self.service.close)
        self.network = patch.object(transfers, "open_https", side_effect=AssertionError("Unexpected live HTTP"))
        self.open_https = self.network.start()
        self.addCleanup(self.network.stop)
        scanner = patch.object(local_scan, "scan", return_value=dict(CLEAN))
        self.scanner = scanner.start()
        self.addCleanup(scanner.stop)

    def stage(self, data):
        return self.service.stage(io.BytesIO(data), len(data))

    def install(self, preview, optional=()):
        self.service.reserve(preview["token"], list(optional), revision=preview["revision"])
        return self.service.install(preview["token"])

    def successful_folder(self, result):
        self.assertTrue(result["ok"], result)
        self.assertNotEqual(result["importResult"]["id"], self.original)
        self.assert_original()
        return self.store.folder(result["importResult"]["id"])

    def assert_original(self):
        self.assertEqual(self.world.read_bytes(), b"existing world -- never touch during import")
        self.assertEqual(self.store.profile(self.original), self.original_profile)
        self.assertEqual(self.store.get("nickname"), "TemporaryTestPlayer")

    def assert_not_published(self):
        self.assert_original()
        self.assertEqual(self.store.all(), self.before_profiles)
        self.assertEqual(set(self.store.instances.iterdir()), self.before_directories)
        self.assertEqual(self.store.get("active"), self.original)
        self.assertFalse(list(self.service.root.glob("preview-*/content")))

    def respond(self, mapping):
        def open_fixture(url, hosts, *, headers=None, **kwargs):
            self.assertIn(url, mapping)
            transfers.allowed_url(url, hosts)
            value = mapping[url]
            return value if isinstance(value, Response) else Response(value)
        self.open_https.side_effect = open_fixture

    def background_install(self, token, *, parent=None):
        result = {}
        parent = parent or lifecycle.CancellationScope()
        def run():
            try:
                with lifecycle.bind(parent):
                    result["value"] = self.service.install(token)
            except BaseException as exc:
                result["error"] = exc
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        def finish():
            if thread.is_alive():
                self.service.cancel(token)
                thread.join(5)
        self.addCleanup(finish)
        return thread, result

    def finish_thread(self, thread, result):
        thread.join(5)
        self.assertFalse(thread.is_alive(), "Import worker was left running")
        if "error" in result:
            raise result["error"]
        return result["value"]

    def wait_until(self, predicate):
        deadline = time.monotonic() + 5
        wait = threading.Event()
        while not predicate() and time.monotonic() < deadline:
            wait.wait(.01)
        self.assertTrue(predicate(), "Expected import state did not arrive")

    def test_mr_required_optional_override_precedence_and_exact_pin(self):
        required, optional = mod_jar("required"), mod_jar("optional")
        required_row = mr_file("mods/required.jar", required)
        optional_row = mr_file("mods/optional.jar", optional, optional=True)
        overridden_row = mr_file("config/choice.json", b'{"remote":true}')
        preview = self.stage(mr_pack([required_row, optional_row, overridden_row], [
            ("overrides/config/choice.json", b'{"common":true}'),
            ("client-overrides/config/choice.json", b'{"client":true}'),
            ("server-overrides/config/server.json", b'{}'),
        ]))
        self.assert_not_published()
        self.open_https.assert_not_called()
        self.assertEqual((preview["minecraft"], preview["loader"], preview["loaderVersion"]),
                         ("1.21.1", "neoforge", "21.1.267"))
        rows = {row["path"]: row for row in preview["files"]}
        self.assertTrue(rows["mods/required.jar"]["required"])
        self.assertFalse(rows["mods/optional.jar"]["required"])
        self.assertEqual(rows["config/choice.json"]["mode"], "embedded")
        self.respond({required_row["downloads"][0]: required})
        folder = self.successful_folder(self.install(preview))
        self.assertEqual((folder / "mods/required.jar").read_bytes(), required)
        self.assertFalse((folder / "mods/optional.jar").exists())
        self.assertEqual((folder / "config/choice.json").read_bytes(), b'{"client":true}')
        self.assertFalse((folder / "config/server.json").exists())
        stamp = json.loads((folder / build_archive.STAMP).read_text(encoding="utf-8"))
        self.assertEqual(stamp, {"version": "1.21.1", "loader": "neoforge", "loader_version": "21.1.267"})
        self.open_https.assert_called_once()
        self.assertEqual(self.service.snapshot(preview["token"])["state"], "complete")

    def test_selected_optional_file_is_installed_and_recorded(self):
        payload = mod_jar("optional")
        row = mr_file("mods/optional.jar", payload, optional=True)
        preview = self.stage(mr_pack([row]))
        self.respond({row["downloads"][0]: payload})
        folder = self.successful_folder(self.install(preview, [preview["files"][0]["id"]]))
        self.assertEqual((folder / row["path"]).read_bytes(), payload)
        receipt = json.loads((folder / RECEIPT).read_text(encoding="utf-8"))
        self.assertEqual(receipt["files"], [{"path": row["path"], "size": len(payload),
                                            "hashes": row["hashes"], "required": False}])

    def test_real_bh_export_import_creates_new_profile_and_preserves_old_world(self):
        payload = mod_jar("exported")
        (self.original_folder / "mods/exported.jar").write_bytes(payload)
        (self.original_folder / build_archive.STAMP).write_text(json.dumps({
            "version": "1.21.1", "loader": "neoforge", "loader_version": "21.1.267",
        }), encoding="utf-8")
        output = io.BytesIO()
        build_archive.export_build(self.store, self.original, output, worlds=True)
        preview = self.stage(output.getvalue())
        self.assertEqual(preview["format"], "blockharbor")
        self.assertEqual(preview["loaderVersion"], "21.1.267")
        self.assert_not_published()
        folder = self.successful_folder(self.install(preview))
        self.assertEqual((folder / "mods/exported.jar").read_bytes(), payload)
        self.assertEqual((folder / "saves/Home/level.dat").read_bytes(), self.world.read_bytes())
        self.assertEqual((self.original_folder / "mods/exported.jar").read_bytes(), payload)
        self.assertNotEqual(self.store.profile(folder.name)["name"], self.original_profile["name"])
        self.open_https.assert_not_called()
        self.scanner.assert_called_once()

    def test_remote_hash_mismatch_never_publishes_or_scans_and_retry_succeeds(self):
        payload = mod_jar()
        row = mr_file("mods/exact.jar", payload)
        preview = self.stage(mr_pack([row]))
        self.respond({row["downloads"][0]: b"!" * len(payload)})
        result = self.install(preview)
        self.assertFalse(result["ok"], result)
        self.assertIn("Контрольная сумма", result["message"])
        self.assert_not_published()
        self.assertFalse(list(self.service.cache.glob("*.bin")))
        self.scanner.assert_not_called()
        self.respond({row["downloads"][0]: payload})
        current = self.service.snapshot(preview["token"])
        folder = self.successful_folder(self.install(current))
        self.assertEqual((folder / row["path"]).read_bytes(), payload)

    def test_corrupt_automatic_cache_is_revalidated_and_refetched(self):
        payload = mod_jar()
        row = mr_file("mods/exact.jar", payload)
        preview = self.stage(mr_pack([row]))
        plan_row = self.service.previews[preview["token"]]["manifest"]["files"][0]
        cached = self.service._cache_path(plan_row)
        cached.write_bytes(b"!" * len(payload))
        self.respond({row["downloads"][0]: payload})
        folder = self.successful_folder(self.install(preview))
        self.assertEqual((folder / row["path"]).read_bytes(), payload)
        self.assertEqual(cached.read_bytes(), payload)
        self.open_https.assert_called_once()

    def test_denied_first_mirror_uses_next_exact_download(self):
        for code in (401, 403, 404):
            with self.subTest(code=code):
                payload = mod_jar("fallback" + str(code))
                row = mr_file("mods/fallback.jar", payload)
                row["downloads"].append("https://github.com/example/exact/releases/download/v1/fallback.jar")
                preview = self.stage(mr_pack([row]))
                seen = []

                def reply(url, hosts, **kwargs):
                    transfers.allowed_url(url, hosts)
                    seen.append(url)
                    if url == row["downloads"][0]:
                        raise HTTPError(url, code, "Unavailable mirror", {}, None)
                    return Response(payload)

                self.open_https.side_effect = reply
                folder = self.successful_folder(self.install(preview))
                self.assertEqual(seen, row["downloads"])
                self.assertEqual((folder / row["path"]).read_bytes(), payload)
                current = self.service.snapshot(preview["token"], details=True)
                self.assertEqual(current["files"][0]["mode"], "automatic")
                self.service.discard(preview["token"])

    def test_all_denied_mirrors_require_verified_manual_file(self):
        payload = mod_jar("manualfallback")
        row = mr_file("mods/fallback.jar", payload)
        row["downloads"] = [f"https://cdn.modrinth.com/data/exact/mirror-{code}.jar" for code in (401, 403, 404)]
        preview = self.stage(mr_pack([row]))
        denied = dict(zip(row["downloads"], (401, 403, 404)))

        def reply(url, hosts, **kwargs):
            raise HTTPError(url, denied[url], "Unavailable mirror", {}, None)

        self.open_https.side_effect = reply
        result = self.install(preview)
        self.assertFalse(result["ok"], result)
        self.assert_not_published()
        self.scanner.assert_not_called()
        self.assertEqual([call.args[0] for call in self.open_https.call_args_list], row["downloads"])
        current = self.service.snapshot(preview["token"], details=True)
        self.assertEqual(current["files"][0]["mode"], "manual")
        with self.assertRaisesRegex(ValueError, "ручной файл"):
            self.install(current)
        supplied = self.service.manual(preview["token"], current["files"][0]["id"], io.BytesIO(payload), len(payload))
        self.open_https.reset_mock()
        folder = self.successful_folder(self.install(supplied))
        self.assertEqual((folder / row["path"]).read_bytes(), payload)
        self.open_https.assert_not_called()

    def test_temporary_mirror_failure_then_denial_keeps_automatic_retry(self):
        payload = mod_jar("temporaryfallback")
        row = mr_file("mods/fallback.jar", payload)
        row["downloads"].append("https://cdn.modrinth.com/data/exact/second.jar")
        preview = self.stage(mr_pack([row]))

        def reply(url, hosts, **kwargs):
            code = 503 if url == row["downloads"][0] else 404
            raise HTTPError(url, code, "Unavailable mirror", {}, None)

        self.open_https.side_effect = reply
        result = self.install(preview)
        self.assertFalse(result["ok"], result)
        self.assert_not_published()
        self.assertEqual([call.args[0] for call in self.open_https.call_args_list],
                         [row["downloads"][0]] * 3 + [row["downloads"][1]])
        current = self.service.snapshot(preview["token"], details=True)
        self.assertEqual(current["files"][0]["mode"], "automatic")
        self.respond({row["downloads"][0]: payload})
        folder = self.successful_folder(self.install(current))
        self.assertEqual((folder / row["path"]).read_bytes(), payload)

    def test_denied_mirror_then_hash_mismatch_keeps_automatic_retry(self):
        payload = mod_jar("integrityfallback")
        row = mr_file("mods/fallback.jar", payload)
        row["downloads"].append("https://cdn.modrinth.com/data/exact/second.jar")
        preview = self.stage(mr_pack([row]))

        def reply(url, hosts, **kwargs):
            if url == row["downloads"][0]:
                raise HTTPError(url, 404, "Unavailable mirror", {}, None)
            return Response(b"!" * len(payload))

        self.open_https.side_effect = reply
        result = self.install(preview)
        self.assertFalse(result["ok"], result)
        self.assertIn("Контрольная сумма", result["message"])
        self.assert_not_published()
        self.assertFalse(list(self.service.cache.glob("*.bin")))
        self.scanner.assert_not_called()
        self.assertEqual([call.args[0] for call in self.open_https.call_args_list], row["downloads"])
        current = self.service.snapshot(preview["token"], details=True)
        self.assertEqual(current["files"][0]["mode"], "automatic")
        self.respond({row["downloads"][0]: payload})
        folder = self.successful_folder(self.install(current))
        self.assertEqual((folder / row["path"]).read_bytes(), payload)

    def test_cancelled_mirror_download_does_not_try_next_source(self):
        payload = mod_jar("cancelledfallback", padding=3 * transfers.CHUNK)
        row = mr_file("mods/fallback.jar", payload)
        row["downloads"].append("https://cdn.modrinth.com/data/exact/second.jar")
        preview = self.stage(mr_pack([row]))
        blocked = BlockedResponse(payload)
        self.addCleanup(blocked.close)
        self.respond({row["downloads"][0]: blocked, row["downloads"][1]: payload})
        self.service.reserve(preview["token"], [], revision=preview["revision"])
        thread, output = self.background_install(preview["token"])
        self.assertTrue(blocked.entered.wait(5), "First mirror did not reach its blocked read")
        self.service.cancel(preview["token"])
        result = self.finish_thread(thread, output)
        self.assertTrue(result.get("cancelled"), result)
        self.assert_not_published()
        self.assertTrue(blocked.closed)
        self.assertEqual([call.args[0] for call in self.open_https.call_args_list], [row["downloads"][0]])
        current = self.service.snapshot(preview["token"], details=True)
        self.assertEqual(current["files"][0]["mode"], "automatic")
        self.scanner.assert_not_called()

    def test_manual_exact_file_rejects_size_hash_then_is_ready_in_new_preview(self):
        payload = mod_jar("manual")
        provider = OfficialCFMetadata(payload)
        data = cf_pack()
        with patch.object(pack_sources, "curseforge", provider):
            preview = self.stage(data)
        row = preview["files"][0]
        self.assertEqual(row["mode"], "manual")
        self.assertEqual(row["sourceUrl"], "https://www.curseforge.com/minecraft/mc-mods/exact/files/202")
        with self.assertRaisesRegex(ValueError, "ручной файл"):
            self.install(preview)
        with self.assertRaisesRegex(ValueError, "Размер"):
            self.service.manual(preview["token"], row["id"], io.BytesIO(payload[:-1]), len(payload) - 1)
        with self.assertRaisesRegex(ValueError, "Контрольная сумма"):
            self.service.manual(preview["token"], row["id"], io.BytesIO(b"!" * len(payload)), len(payload))
        self.assert_not_published()
        self.assertFalse(list(self.service.cache.iterdir()))
        supplied = self.service.manual(preview["token"], row["id"], io.BytesIO(payload), len(payload))
        self.assertTrue(supplied["files"][0]["ready"])
        self.service.discard(preview["token"])
        with patch.object(pack_sources, "curseforge", provider):
            repeated = self.stage(data)
        self.assertTrue(repeated["files"][0]["ready"])
        folder = self.successful_folder(self.install(repeated))
        self.assertEqual((folder / "mods/exact.jar").read_bytes(), payload)
        self.open_https.assert_not_called()

    def test_manual_cache_modified_after_confirmation_cannot_be_installed(self):
        payload = mod_jar("manual")
        with patch.object(pack_sources, "curseforge", OfficialCFMetadata(payload)):
            preview = self.stage(cf_pack())
        row = preview["files"][0]
        updated = self.service.manual(preview["token"], row["id"], io.BytesIO(payload), len(payload))
        cached = next(self.service.cache.glob("*.bin"))
        cached.write_bytes(b"!" * len(payload))
        result = self.install(updated)
        self.assertFalse(result["ok"], result)
        self.assertIn("не прошла проверку", result["message"])
        self.assertFalse(cached.exists())
        self.assert_not_published()
        self.open_https.assert_not_called()
        self.scanner.assert_not_called()

    def test_cf_secondary_hash_is_checked_after_real_transfer(self):
        payload = mod_jar("cf")
        provider = OfficialCFMetadata(payload, automatic=True)
        provider.file["hashes"][1]["value"] = "0" * 32
        with patch.object(pack_sources, "curseforge", provider):
            preview = self.stage(cf_pack())
        self.assertEqual(preview["files"][0]["mode"], "automatic")
        self.respond({provider.file["downloadUrl"]: payload})
        with patch.object(curseforge, "headers_for_download", return_value={"x-api-key": "fixture-only"}):
            result = self.install(preview)
        self.assertFalse(result["ok"], result)
        self.assertIn("проверку", result["message"])
        self.assert_not_published()
        self.assertFalse(list(self.service.cache.glob("*.bin")))
        self.scanner.assert_not_called()

    def test_cancel_mid_download_then_retry_reuses_verified_object_and_partial(self):
        ready_payload, slow_payload = mod_jar("ready"), mod_jar("slow", padding=3 * transfers.CHUNK)
        ready_row = mr_file("mods/ready.jar", ready_payload)
        slow_row = mr_file("mods/slow.jar", slow_payload)
        data = mr_pack([ready_row, slow_row])
        preview = self.stage(data)
        blocked = BlockedResponse(slow_payload)
        self.addCleanup(blocked.close)
        self.respond({ready_row["downloads"][0]: ready_payload, slow_row["downloads"][0]: blocked})
        self.service.reserve(preview["token"], [], revision=preview["revision"])
        thread, output = self.background_install(preview["token"])
        self.assertTrue(blocked.entered.wait(5), "Second file did not reach its blocked read")
        ready_plan = self.service.previews[preview["token"]]["manifest"]["files"][0]
        ready_cache = self.service._cache_path(ready_plan)
        self.wait_until(lambda: ready_cache.is_file())
        self.assertEqual(ready_cache.read_bytes(), ready_payload)
        self.service.cancel(preview["token"])
        cancelled = self.finish_thread(thread, output)
        self.assertTrue(cancelled.get("cancelled"), cancelled)
        self.assert_not_published()
        self.assertTrue(blocked.closed)
        partials = list(self.manager.cache.glob("*.part"))
        self.assertEqual(len(partials), 1)
        self.assertEqual(partials[0].read_bytes(), slow_payload[:blocked.prefix])
        self.open_https.reset_mock()
        def resumed(url, hosts, *, headers=None, **kwargs):
            self.assertEqual(url, slow_row["downloads"][0], "Completed object must be reused without another HTTP request")
            self.assertEqual(headers, {"Range": f"bytes={blocked.prefix}-", "If-Range": '"fixture-v1"'})
            return Response(slow_payload[blocked.prefix:], code=206, headers={
                "Content-Range": f"bytes {blocked.prefix}-{len(slow_payload)-1}/{len(slow_payload)}", "ETag": '"fixture-v1"',
            })
        self.open_https.side_effect = resumed
        repeated = self.stage(data)
        folder = self.successful_folder(self.install(repeated))
        self.assertEqual((folder / ready_row["path"]).read_bytes(), ready_payload)
        self.assertEqual((folder / slow_row["path"]).read_bytes(), slow_payload)
        self.open_https.assert_called_once()
        self.assertFalse(list(self.manager.cache.glob("*.part")))

    def test_identical_object_at_two_paths_uses_one_download_without_conflict(self):
        payload = b'{"shared": true}'
        first = mr_file("config/first.json", payload)
        second = mr_file("config/second.json", payload, url=first["downloads"][0])
        preview = self.stage(mr_pack([first, second]))
        self.respond({first["downloads"][0]: payload})
        folder = self.successful_folder(self.install(preview))
        self.assertEqual((folder / first["path"]).read_bytes(), payload)
        self.assertEqual((folder / second["path"]).read_bytes(), payload)
        self.open_https.assert_called_once()
        self.assertEqual(len(list(self.service.cache.glob("*.bin"))), 1)

    def test_archive_modified_after_preview_fails_before_download(self):
        payload = mod_jar()
        preview = self.stage(mr_pack([mr_file("mods/exact.jar", payload)]))
        archive = self.service.previews[preview["token"]]["path"]
        with archive.open("ab") as output:
            output.write(b"changed after preview")
        result = self.install(preview)
        self.assertFalse(result["ok"], result)
        self.assertIn("Архив изменился", result["message"])
        self.assert_not_published()
        self.open_https.assert_not_called()
        self.scanner.assert_not_called()

    def test_unknown_loader_and_wrong_minecraft_pin_are_previewed_but_blocked(self):
        for dependencies in ({"minecraft": "1.21.1", "example-loader": "1.2"},
                             {"minecraft": "1.21.1", "neoforge": "21.2.10"}):
            with self.subTest(dependencies=dependencies):
                preview = self.stage(mr_pack(dependencies=dependencies))
                self.assertFalse(preview["supported"])
                self.assertTrue(preview["supportReason"])
                with self.assertRaises(ValueError):
                    self.install(preview)
                self.service.discard(preview["token"])
        self.assert_not_published()
        self.open_https.assert_not_called()

    def test_local_threat_blocks_publication_and_preserves_scan_result(self):
        preview = self.stage(mr_pack(extras=[("overrides/mods/exact.jar", mod_jar())]))
        threat = {"status": "threat", "blocked": True, "engine": "Test local scanner", "message": "Обнаружена угроза: установка заблокирована."}
        self.scanner.side_effect = local_scan.ScanBlocked(threat)
        result = self.install(preview)
        self.assertFalse(result["ok"], result)
        self.assertIn("угроза", result["message"])
        self.assertEqual(self.service.snapshot(preview["token"])["scan"], threat)
        self.assert_not_published()
        self.open_https.assert_not_called()

    def test_scanning_not_performed_is_reported_without_claiming_clean(self):
        preview = self.stage(mr_pack(extras=[("overrides/mods/exact.jar", mod_jar())]))
        skipped = {"status": "not-performed", "blocked": False, "engine": "", "message": "Антивирусное сканирование не выполнено: локальный антивирус недоступен."}
        self.scanner.return_value = skipped
        result = self.install(preview)
        self.successful_folder(result)
        self.assertIn("импортирована", result["message"])
        self.assertNotIn("Угроз не обнаружено", result["message"])
        self.assertEqual(self.service.snapshot(preview["token"])["scan"], skipped)

    def test_litemod_still_rejected_as_unsupported_file_type(self):
        preview = self.stage(mr_pack(extras=[("overrides/mods/nested/unsupported.litemod", b"legacy")]))
        result = self.install(preview)
        self.assertFalse(result["ok"], result)
        self.assert_not_published()
        self.open_https.assert_not_called()
        self.scanner.assert_not_called()

    def test_readable_wrong_loader_jars_in_local_pack_do_not_block_import(self):
        preview = self.stage(mr_pack(extras=[
            ("overrides/mods/1.21.1/wrong.jar", mod_jar(loader="fabric")),
            ("overrides/mods/wrong.jar.disabled", mod_jar(loader="fabric"))]))
        result = self.install(preview)
        self.assertTrue(result["ok"], result)
        self.open_https.assert_not_called()
        self.scanner.assert_called_once()

    def test_failure_cancels_owned_parallel_download_but_not_parent_or_manager(self):
        bad_payload = mod_jar("bad")
        slow_payload = mod_jar("slow", padding=3 * transfers.CHUNK)
        later_payload = mod_jar("later")
        bad, slow, later = (mr_file("mods/" + name + ".jar", payload) for name, payload in
                            [("bad", bad_payload), ("slow", slow_payload), ("later", later_payload)])
        preview = self.stage(mr_pack([bad, slow, later]))
        blocked = BlockedResponse(slow_payload)
        self.addCleanup(blocked.close)
        def after_other_started():
            if not blocked.entered.wait(5):
                raise AssertionError("Independent second transfer did not start")
        self.respond({bad["downloads"][0]: Response(b"!" * len(bad_payload), before_read=after_other_started),
                      slow["downloads"][0]: blocked})
        parent = lifecycle.CancellationScope()
        self.service.reserve(preview["token"], [], revision=preview["revision"])
        thread, output = self.background_install(preview["token"], parent=parent)
        result = self.finish_thread(thread, output)
        self.assertFalse(result["ok"], result)
        self.assertFalse(result.get("cancelled", False), result)
        self.assertIn("Контрольная сумма", result["message"])
        self.assertTrue(blocked.closed)
        self.assertFalse(parent.event.is_set())
        self.assertFalse(self.manager.scope.event.is_set())
        self.assertEqual(self.open_https.call_count, 2)
        self.assert_not_published()
        self.assertFalse(self.manager.active())
        self.scanner.assert_not_called()
        # A new import still works through the same parent and transfer manager.
        next_preview = self.stage(mr_pack([later]))
        self.respond({later["downloads"][0]: later_payload})
        with lifecycle.bind(parent):
            self.successful_folder(self.install(next_preview))

    def test_cancel_revision_rejects_stale_confirmation_and_late_reserved_job(self):
        data = mr_pack([mr_file("mods/exact.jar", mod_jar())])
        preview = self.stage(data)
        cancelled = self.service.cancel(preview["token"])
        self.assertGreater(cancelled["revision"], preview["revision"])
        with self.assertRaisesRegex(ValueError, "изменился|отменён"):
            self.install(preview)
        second = self.stage(data)
        self.service.reserve(second["token"], [], revision=second["revision"])
        self.service.cancel(second["token"])
        result = self.service.install(second["token"])
        self.assertTrue(result.get("cancelled"), result)
        self.assert_not_published()
        self.open_https.assert_not_called()
        self.scanner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
