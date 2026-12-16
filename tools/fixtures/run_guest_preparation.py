"""Bounded M2 application fixture; external vendors and game spawn are controlled."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import minecraft_launcher_lib as mc
import main
from launcher import builtin_mods, e4steam, execution_configs, game, lifecycle, product
from launcher import run_candidates, run_copy_recovery, run_guest_preparation, run_input_sources
from launcher import run_manifest, run_preparation, run_shared_inputs, sessions, skin_network
from launcher import run_catalog_sources as catalog
from test_run_preparation import FixtureInstaller, SEED, replace_with_backup_fixture, write_bytes

REAL_POPEN = subprocess.Popen
EXIT_AFTER_PUBLICATION = 73
MOD_CACHE = "mods/00-cache.jar"
MOD_LOCAL = "mods/10-local.jar"
MOD_CATALOG = "mods/20-catalog.jar"
RAW = "config/m2-fixture.toml"
SCRIPT = "kubejs/server_scripts/m2-fixture.js"
PAXI = "config/paxi/datapacks/m2-fixture.zip"
SHARED = (RAW, SCRIPT, PAXI)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archive(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as result:
        for name, body in entries:
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 3  # Stable recipe bytes on native Windows and Unix.
            result.writestr(info, body)
    return output.getvalue()


def pack():
    return archive((("pack.mcmeta", b'{"pack":{"pack_format":48,"description":"Owned M2 fixture"}}'),
                    ("data/m2fixture/function/check.mcfunction", b"# owned fixture; no Minecraft execution\n")))


def payloads():
    return {MOD_CACHE: archive((("owned-fixture.txt", b"owned cached input"),)),
            MOD_LOCAL: archive((("owned-fixture.txt", b"owned local input"),)),
            MOD_CATALOG: archive((("owned-fixture.txt", b"owned catalogue input"),)), execution_configs.CONFIG_PATH: SEED,
            RAW: b"value = 17\n", SCRIPT: b"console.info('owned M2 fixture');\n", PAXI: pack()}


def file_inventory(folder):
    return {path.relative_to(folder).as_posix(): {"size": path.stat().st_size, "sha256": sha(path.read_bytes())}
            for path in sorted(folder.rglob("*")) if path.is_file()}


def personal_inventory(folder):
    # Play owns this diagnostic output. Preparation itself is checked against
    # the complete inventory before any guarded launch is requested.
    return {name: value for name, value in file_inventory(folder).items()
            if name != "logs/launcher-stderr.log"}


def identity(folder):
    value = run_manifest._ordinary(folder, directory=True)
    return [value.st_dev, value.st_ino, getattr(value, "st_birthtime_ns", None)]


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, sort_keys=True)
        output.write("\n"); output.flush(); os.fsync(output.fileno())


class Response(io.BytesIO):
    def __init__(self, value, url):
        super().__init__(value)
        self.url = url
        self.headers = {"Content-Length": str(len(value)), "Content-Encoding": "identity"}

    def getcode(self): return 200
    def geturl(self): return self.url


class Fixture:
    def __init__(self, root, build_id):
        self.root = Path(root).resolve()
        self.case = unittest.TestCase()
        self.apps, self.children, self.workers, self.requests, self.commands = [], [], [], [], []
        self.case.enterContext(patch.object(product, "DEVELOPMENT_FRIENDS_ENABLED", True))
        self.case.enterContext(patch.object(product, "_identity", product.make_identity("development", build_id)))
        self.case.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root.parent), "XDG_DATA_HOME": str(self.root.parent)}))
        # Native Windows executes the production platform gate and ReplaceFileW.
        if os.name != "nt":
            self.case.enterContext(patch.object(run_preparation, "_windows_x64", return_value=True))
            self.case.enterContext(patch.object(run_preparation, "_replace_stamp_with_backup", side_effect=replace_with_backup_fixture))
        for name in ("create_connection", "getaddrinfo"):
            self.case.enterContext(patch.object(socket, name, side_effect=AssertionError("No live network in M2 fixture")))
        for name in ("connect", "connect_ex"):
            self.case.enterContext(patch.object(socket.socket, name, side_effect=AssertionError("No live network in M2 fixture")))
        for target, name, result in ((e4steam, "ensure_if_supported", False), (skin_network, "prepare_player", {}),
                                    (skin_network, "enforce_privacy", False), (builtin_mods, "require_loader", None),
                                    (mc.natives, "extract_natives", None), (main.App, "_execution_factory", None),
                                    (game, "_execution_spawner", None)):
            self.case.enterContext(patch.object(target, name, return_value=result))
        self.case.enterContext(patch.object(game.subprocess, "Popen", side_effect=self.spawn))
        self.case.enterContext(patch.object(catalog, "_open", side_effect=self.open_catalog))
        original_install = game.install
        self.installer = FixtureInstaller(self.case, SimpleNamespace(root=self.root, folder=self.root / "not-a-profile")).activate()
        def install(version, loader, cache, instance, status=lambda _message: None, *, required_loader_version=None):
            self.case.assertEqual((version, loader, Path(cache)), ("1.21.1", "neoforge", self.installer.cache))
            self.case.assertIn(required_loader_version, (None, "21.1.267"))
            self.installer.calls.append((version, loader, Path(cache), Path(instance), required_loader_version))
            return original_install(version, loader, cache, instance, status,
                                    required_loader_version=required_loader_version)
        self.case.enterContext(patch.object(game, "install", side_effect=install))
        self.app = self.new_app()
        self.app.store.set_many({"mode": "local", "nickname": "M2Fixture", "memory": "1024"})

    def new_app(self):
        app = main.App(self.root)
        self.apps.append(app)
        self.case.enterContext(patch.object(app.window, "game_started"))
        self.case.enterContext(patch.object(app.window, "game_ended"))
        self.case.enterContext(patch.object(app.experience, "prepare_game_wardrobe", return_value={}))
        return app

    def spawn(self, command, **kwargs):
        self.case.assertEqual(command[-1], "OwnedFixture")
        self.commands.append([str(part) for part in command])
        child = REAL_POPEN([sys.executable, "-u", "-c", "import time; print('Owned M2 process fixture', flush=True); time.sleep(120)"], **kwargs)
        self.children.append(child)
        return child

    def stop_children(self):
        for child in self.children:
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=10)

    def close(self):
        for worker in self.workers:
            if worker.poll() is None:
                worker.kill()
            worker.communicate(timeout=10)
        self.stop_children()
        for app in reversed(self.apps):
            app.close(timeout=3)
        self.case.doCleanups()

    def wait(self, acknowledgement, *, app=None):
        app = app or self.app
        self.case.assertIsNotNone(acknowledgement.get("job"))
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            result = app.job_snapshot()
            if result["id"] == acknowledgement["job"] and not result["busy"]:
                return result
            time.sleep(.02)
        raise AssertionError("M2 application job exceeded its bounded wait")

    def item(self, operation, *, app=None):
        app = app or self.app
        return next(row for row in app.guest_preparations.state()["items"] if row["operationId"] == operation)

    def open_catalog(self, url, hosts, **_kwargs):
        body = payloads()[MOD_CATALOG]
        digest = hashlib.sha512(body).hexdigest()
        api = catalog.API + "/version_file/" + digest + "?algorithm=sha512"
        cdn = "https://cdn.modrinth.com/data/owned-fixture/versions/1/input.jar"
        self.requests.append({"url": url, "hosts": sorted(hosts)})
        if url == api:
            self.case.assertEqual(hosts, catalog.API_HOSTS)
            metadata = {"files": [{"filename": "input.jar", "url": cdn, "size": len(body),
                                    "hashes": {"sha512": digest, "sha256": sha(body)}}]}
            return Response(json.dumps(metadata).encode(), url)
        self.case.assertEqual((url, hosts), (cdn, catalog.CDN_HOSTS))
        return Response(body, url)

    def play(self, profile, *, operation=None):
        return self.wait(self.app.action("play", {"id": profile, "allowWithoutSteam": True,
            **({"guestPreparationId": operation} if operation else {})}))

    def search(self, run_id, snapshot_id):
        result = self.wait(self.app.action("findRunSnapshotCandidates", {"runId": run_id, "snapshotId": snapshot_id}))
        self.case.assertTrue(result["ok"], result)
        return result

    def start(self, search, *, existing=None, allow=False, name="M2 prepared copy"):
        params = {"searchJob": search["id"], "snapshotId": search["candidateSearch"]["sourceSnapshotId"],
                  "mode": "existing" if existing else "copy"}
        params.update({"profileId": existing} if existing else {"name": name, "allowCatalog": allow})
        return self.app.action("startRunGuestPreparation", params)


def worker(request_path, output_path, boundary):
    request = json.loads(Path(request_path).read_bytes())
    fixture = Fixture(request["root"], request["buildId"])
    try:
        operation, profile = request["operationId"], request["profileId"]
        copy_intents = []
        def copy_checkpoint(name, copy_id):
            if name == "reserved" and copy_id == profile:
                row = fixture.app.snapshot_copies._row(copy_id)
                copy_intents.append(json.loads(row["payload"]))
        fixture.case.enterContext(patch.object(run_copy_recovery, "_checkpoint", side_effect=copy_checkpoint))
        def checkpoint(name, context):
            if boundary and name == "published" and context["operationId"] == operation:
                job = fixture.app.job_snapshot()
                fixture.case.assertEqual(len(copy_intents), 1)
                write_json(output_path, {"boundary": "native-stamp-published-before-journal-commit",
                    "process": sessions.process_identity(os.getpid()),
                    "operationId": operation, "profileId": profile,
                    "inputSources": job.get("inputSources"), "requests": fixture.requests,
                    "installerCalls": len(fixture.installer.calls), "vendorProcessorCalls": len(fixture.installer.processors),
                    "installerInstances": [str(call[3]) for call in fixture.installer.calls],
                    "copyIntent": copy_intents[0], "copyReceipt": fixture.app.snapshot_copies._workflow(profile),
                    "directoryIdentity": identity(fixture.app.store.folder(profile)),
                    "stamp": game._record(fixture.app.store.folder(profile)),
                    "payloadInventory": file_inventory(fixture.app.store.folder(profile))})
                os._exit(EXIT_AFTER_PUBLICATION)
        fixture.case.enterContext(patch.object(run_preparation, "_checkpoint", side_effect=checkpoint))
        result = fixture.wait(fixture.app.action("resumeRunGuestPreparation", {"operationId": operation}))
        fixture.case.assertTrue(result["ok"], result)
        fixture.case.assertFalse(boundary, "Expected publication interruption was not reached")
        attempt = run_preparation._Attempt.read(run_preparation.SnapshotPreparation(fixture.app.store), operation)
        write_json(output_path, {"operationId": operation, "profileId": profile,
            "process": sessions.process_identity(os.getpid()),
            "copyReceipt": fixture.app.snapshot_copies._workflow(profile),
            "result": result["guestPreparationResult"], "item": fixture.item(operation),
            "requests": fixture.requests, "installerCalls": len(fixture.installer.calls),
            "vendorProcessorCalls": len(fixture.installer.processors), "attemptPhase": attempt.value["phase"],
            "attemptCleaned": attempt.value["cleaned"], "directoryIdentity": identity(fixture.app.store.folder(profile)),
            "payloadInventory": file_inventory(fixture.app.store.folder(profile))})
    finally:
        fixture.close()


def exercise(folder, build_id):
    folder = Path(folder)
    root = folder / "development"
    fixture = Fixture(root, build_id)
    case = fixture.case
    result = {}
    try:
        store = fixture.app.store
        source = store.create("M2 source", "1.21.1", "neoforge")
        source_folder = store.folder(source)
        contents = payloads()
        for path, body in contents.items(): write_bytes(source_folder, path, body)
        write_bytes(source_folder, "options.txt", b"personal source options")
        write_bytes(source_folder, "saves/Private/level.dat", b"personal source world")
        game._atomic_json(source_folder / game.STAMP,
                          {"version": "1.21.1", "loader": "neoforge", "loader_version": "21.1.267"})
        run_shared_inputs.save(store, source, list(SHARED), run_shared_inputs.describe(store, source)["revision"])
        store.set("active", source)
        initial = fixture.play(source)
        case.assertTrue(initial["ok"], initial)
        source_row = fixture.app.state()["runSnapshots"]["runs"][0]
        snapshot = source_row["snapshotId"]
        manifest = run_manifest.read_manifest(root, snapshot)
        case.assertEqual(source_row["capture"], "captured-before-start")
        case.assertIsNotNone(source_row["runId"])
        original_source = personal_inventory(source_folder)
        result["source"] = {"row": source_row, "manifest": manifest, "snapshotId": snapshot,
                            "process": sessions.process_identity(fixture.children[0].pid),
                            "installerCalls": len(fixture.installer.calls),
                            "vendorProcessorCalls": len(fixture.installer.processors),
                            "originalInventory": original_source}
        personal = store.create("M2 personal existing", "1.21.1", "neoforge")
        personal_folder = store.folder(personal)
        for path, body in contents.items(): write_bytes(personal_folder, path, body)
        write_bytes(personal_folder, game.STAMP, (source_folder / game.STAMP).read_bytes())
        write_bytes(personal_folder, "options.txt", b"personal target options")
        write_bytes(personal_folder, "saves/Private/level.dat", b"personal target world")
        donor = store.create("M2 local donor", "1.21.1", "neoforge")
        donor_file = write_bytes(store.folder(donor), "mods/different-name.jar", contents[MOD_LOCAL])
        store.create("M2 different candidate", "1.21.1", "neoforge")
        store.set("active", source)
        personal_before = personal_inventory(personal_folder)
        full_personal_before = file_inventory(personal_folder)
        selection_before = run_shared_inputs.selection_binding(store, personal)
        first = fixture.search(source_row["runId"], snapshot)
        case.assertGreater(first["candidateSearch"]["profileCount"], 1)
        accepted = fixture.start(first, existing=personal)
        prepared = fixture.wait(accepted)
        case.assertTrue(prepared["ok"], prepared)
        case.assertEqual(file_inventory(personal_folder), full_personal_before)
        case.assertEqual(run_shared_inputs.selection_binding(store, personal), selection_before)
        played = fixture.play(personal, operation=accepted["operationId"])
        case.assertTrue(played["ok"], played)
        personal_row = next(row for row in fixture.app.state()["runSnapshots"]["runs"] if row["profile"] == personal)
        case.assertEqual(personal_row["snapshotId"], snapshot)
        case.assertEqual(run_shared_inputs.selected(store, personal), ())
        case.assertEqual(personal_inventory(personal_folder), personal_before)
        result["existing"] = {"search": first["candidateSearch"], "operationId": accepted["operationId"],
            "result": prepared["guestPreparationResult"], "capturedSnapshotId": personal_row["snapshotId"],
            "selectionBefore": selection_before, "selectionAfter": run_shared_inputs.selection_binding(store, personal),
            "beforeInventory": personal_before, "afterInventory": personal_inventory(personal_folder)}
        entries = {entry["path"]: entry for entry in manifest["files"]}
        for name in (MOD_LOCAL, MOD_CATALOG):
            (root / "run-snapshots/objects/sha256" / entries[name]["sha256"]).unlink()
        denied_search = fixture.search(source_row["runId"], snapshot)
        case.assertFalse(any(row["compositionMatch"] == "exact" for row in denied_search["candidateSearch"]["rows"]))
        denied = fixture.start(denied_search, name="M2 no catalogue consent")
        failure = fixture.wait(denied)
        case.assertFalse(failure["ok"])
        case.assertEqual(fixture.requests, [])
        denied_item = fixture.item(denied["operationId"])
        with case.assertRaises(ValueError): store.profile(denied_item["profileId"])
        second_window = fixture.new_app()
        cancelled = fixture.wait(second_window.action("cancelRunGuestPreparation", {"operationId": denied["operationId"]}), app=second_window)
        case.assertTrue(cancelled["ok"], cancelled)
        case.assertEqual(fixture.item(denied["operationId"])["stage"], "cancelled")
        result["withoutConsent"] = {"resultOk": failure["ok"], "profilePublished": False,
            "operationId": denied["operationId"], "catalogueRequests": 0, "cancelledFromSecondWindow": True,
            "item": fixture.item(denied["operationId"])}
        changed_search = fixture.search(source_row["runId"], snapshot)
        changed_bytes = b"X" * len(contents[MOD_LOCAL])
        changed_once = []
        def change_donor(name, context):
            if name == "local-source-selected" and Path(context["path"]) == donor_file and not changed_once:
                before = donor_file.stat(); donor_file.write_bytes(changed_bytes)
                os.utime(donor_file, ns=(before.st_atime_ns, before.st_mtime_ns)); changed_once.append(True)
        with patch.object(run_input_sources, "_checkpoint", side_effect=change_donor):
            changed = fixture.start(changed_search, allow=True, name="M2 changing donor")
            failure = fixture.wait(changed)
        case.assertFalse(failure["ok"]); case.assertEqual(changed_once, [True])
        case.assertEqual(fixture.requests, []); case.assertEqual(donor_file.read_bytes(), changed_bytes)
        changed_item = fixture.item(changed["operationId"])
        with case.assertRaises(ValueError): store.profile(changed_item["profileId"])
        cancel = fixture.wait(fixture.app.action("cancelRunGuestPreparation", {"operationId": changed["operationId"]}))
        case.assertTrue(cancel["ok"], cancel)
        result["changedDonor"] = {"resultOk": False, "profilePublished": False,
            "catalogueRequests": 0, "writerBytesPreserved": True, "changedSha256": sha(changed_bytes)}
        donor_file.write_bytes(contents[MOD_LOCAL])
        final_search = fixture.search(source_row["runId"], snapshot)
        # Exercise the real durable-before-ACK scheduler-failure branch.
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("owned scheduler interruption")):
            copy = fixture.start(final_search, allow=True)
        case.assertIsNone(copy["job"])
        operation = copy["operationId"]
        item = fixture.item(operation)
        request = folder / "worker-input.json"
        write_json(request, {"root": str(root), "buildId": build_id, "operationId": operation, "profileId": item["profileId"]})
        crashed_path = folder / "worker-publication.json"
        command = [sys.executable, str(Path(__file__).resolve()), "--worker", str(request), "--output", str(crashed_path), "--interrupt-publication"]
        crashed = REAL_POPEN(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        fixture.workers.append(crashed)
        stdout, stderr = crashed.communicate(timeout=60)
        case.assertEqual(crashed.returncode, EXIT_AFTER_PUBLICATION, stdout.decode(errors="replace") + stderr.decode(errors="replace"))
        publication = json.loads(crashed_path.read_bytes())
        case.assertEqual(publication["operationId"], operation)
        case.assertEqual(publication["process"]["pid"], crashed.pid)
        case.assertNotEqual(publication["process"]["birth"], "unknown")
        case.assertEqual(len(publication["installerInstances"]), 1)
        case.assertNotEqual(Path(publication["installerInstances"][0]), store.folder(item["profileId"]))
        case.assertTrue(Path(publication["installerInstances"][0]).is_relative_to(root))
        sources = publication["inputSources"]
        case.assertEqual(sources["format"], "BlockHarborCopyInputs/2")
        case.assertGreater(sources["cacheFiles"], 0); case.assertEqual(sources["localFiles"], 1)
        case.assertEqual(sources["catalogFiles"], 1)
        case.assertEqual(sum(sources[key] for key in ("cacheFiles", "localFiles", "catalogFiles", "existingFiles")), len(manifest["files"]))
        case.assertEqual(len(publication["requests"]), 2)
        before_recovery = file_inventory(store.folder(item["profileId"]))
        profile_count = len(store.all())
        fixture.stop_children()
        for app in reversed(fixture.apps): app.close(timeout=3)
        fixture.apps.clear()
        # A fresh process resumes without the source game, search or old worker.
        resumed_path = folder / "worker-resumed.json"
        resumed = REAL_POPEN(command[:command.index("--output")] + ["--output", str(resumed_path)], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        fixture.workers.append(resumed)
        stdout, stderr = resumed.communicate(timeout=60)
        case.assertEqual(resumed.returncode, 0, stdout.decode(errors="replace") + stderr.decode(errors="replace"))
        recovered = json.loads(resumed_path.read_bytes())
        case.assertEqual(recovered["process"]["pid"], resumed.pid)
        case.assertNotEqual(recovered["process"]["birth"], "unknown")
        case.assertNotEqual(recovered["process"], publication["process"])
        case.assertEqual(recovered["item"]["stage"], "ready")
        case.assertEqual(recovered["directoryIdentity"], publication["directoryIdentity"])
        case.assertEqual(recovered["payloadInventory"], before_recovery)
        case.assertEqual(recovered["installerCalls"], 0); case.assertEqual(recovered["requests"], [])
        case.assertEqual(recovered["attemptPhase"], "published"); case.assertTrue(recovered["attemptCleaned"])
        fixture.app = fixture.new_app()
        case.assertEqual(fixture.item(denied["operationId"])["stage"], "cancelled")
        case.assertEqual(fixture.item(changed["operationId"])["stage"], "cancelled")
        case.assertEqual(len(fixture.app.store.all()), profile_count)
        target = fixture.app.store.folder(item["profileId"])
        target_file = target / MOD_CACHE
        before = target_file.stat(); altered = b"Y" * before.st_size
        target_file.write_bytes(altered); os.utime(target_file, ns=(before.st_atime_ns, before.st_mtime_ns))
        spawn_count, install_count = len(fixture.children), len(fixture.installer.calls)
        denied_play = fixture.play(item["profileId"], operation=operation)
        case.assertFalse(denied_play["ok"])
        case.assertEqual((len(fixture.children), len(fixture.installer.calls)), (spawn_count, install_count))
        case.assertEqual(target_file.read_bytes(), altered)
        target_file.write_bytes(contents[MOD_CACHE])
        final_play = fixture.play(item["profileId"], operation=operation)
        case.assertTrue(final_play["ok"], final_play)
        row = next(row for row in fixture.app.state()["runSnapshots"]["runs"] if row["profile"] == item["profileId"])
        case.assertEqual(row["snapshotId"], snapshot)
        case.assertEqual(run_manifest.read_manifest(root, row["snapshotId"]), manifest)
        case.assertEqual(personal_inventory(source_folder), original_source)
        case.assertEqual(personal_inventory(personal_folder), personal_before)
        case.assertEqual(donor_file.read_bytes(), contents[MOD_LOCAL])
        case.assertEqual(store.get("active"), source)
        for path in contents:
            case.assertFalse(os.path.samefile(source_folder / path, target / path))
        result["copy"] = {"search": final_search["candidateSearch"], "acknowledgement": copy,
            "publicationExitCode": crashed.returncode, "publication": publication, "resumeExitCode": resumed.returncode,
            "recovered": recovered, "sameProfileCount": True, "sourceExitedBeforeResume": True,
            "cancellationsSurviveRestart": True,
            "changedTargetRejectedBeforeInstallAndSpawn": True, "changedTargetWriterBytesPreserved": True,
            "finalCapturedSnapshotId": row["snapshotId"], "finalCapturedManifest": run_manifest.read_manifest(root, row["snapshotId"]),
            "independentFiles": len(contents), "personalInputsUnchanged": True, "activeUnchanged": True}
        result["scope"] = {"nativeWindowsPublication": os.name == "nt", "actualAppRoutes": True,
            "actualSourceProcessIdentity": True, "actualIndependentWorkerProcesses": True,
            "actualCaptureAndRecheck": True, "actualGameInstallPipeline": True,
            "vendorProcessors": "controlled-owned-fixture", "runtimeDiscovery": "controlled-owned-non-executable-fixture",
            "catalogueTransport": "controlled-fixed-origin-response", "gameSpawn": "owned-Python-child",
            "minecraftMainInvoked": False, "worldOpened": False, "twoPcAcceptance": "NOT_RUN",
            "nonWindowsPlatformAndPublicationSeams": os.name != "nt",
            "personalInventoryExcludedLaunchOutput": ["logs/launcher-stderr.log"]}
        return result
    finally:
        fixture.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--interrupt-publication", action="store_true")
    args = parser.parse_args()
    worker(args.worker, args.output, args.interrupt_publication)
