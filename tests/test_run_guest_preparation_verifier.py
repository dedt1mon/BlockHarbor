"""Pure receipt-decoder regressions; these examples do not claim a game run."""

import copy
import hashlib
import io
import json
import unittest
from unittest.mock import patch
import zipfile

from tools import verify_run_guest_preparation as verifier


def example():
    """Construct only decoder input; the separate mandatory tool runs the App."""
    source_id, personal, donor, other, target = (digit * 32 for digit in "12345")
    existing_op, denied_op, operation = (digit * 32 for digit in "abc")
    runtime = dict(verifier.run_preparation.RUNTIME)
    manifest = {"format": "BlockHarborRunManifest/1", "policy": "explicit-shared-neoforge-datapack-zips-v1",
                "capture": "captured-before-start", "runtime": runtime, "shareable": False,
                "coverage": {"complete": False, "configs": "explicit-neoforge-with-datapack-zips-v1", "issues": [],
                             "mods": "top-level-archives", "runtime": "identity-only", "scripts": "explicit", "world": "not-captured"},
                "files": verifier._expected_files()}
    snapshot = verifier.run_manifest.manifest_id(manifest)
    inputs = {path: {"size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
              for path, body in verifier.fixture.payloads().items()}
    inventory = {**inputs, verifier.fixture.game.STAMP: {"size": 1, "sha256": "d" * 64}}
    copied_inventory = {entry["path"]: {"size": entry["size"], "sha256": entry["sha256"]} for entry in manifest["files"]}
    copied_inventory.update({verifier.fixture.game.STAMP: {"size": 1, "sha256": "d" * 64},
                             verifier.run_materialize.RECEIPT: {"size": 1, "sha256": "e" * 64}})

    def ready(op, profile):
        return {"operationId": op, "profileId": profile, "sourceSnapshotId": snapshot, "runtime": runtime,
                "compositionMatch": "exact", "scope": "selected-inputs", "compatibility": "unconfirmed",
                "shareable": False, "complete": False}

    def search(exact):
        rows = [{"profileId": pid, "compositionMatch": "exact" if pid == exact else "unavailable"}
                for pid in (personal, donor, other, source_id)]
        return {"format": verifier.run_candidates.FORMAT, "sourceSnapshotId": snapshot, "inspection": "current-profile",
                "scope": "selected-inputs", "compatibility": "unconfirmed", "shareable": False, "complete": False,
                "profileCount": len(rows), "rows": rows}

    copy_receipt = {"copy_id": target, "operation_id": operation, "snapshot_id": snapshot, "name": "M2 prepared copy",
                    "allow_catalog": 1, "phase": "committed", "directory_identity": "[1,2,null]",
                    "lock_identity": "[1,3,null]", "retained": 0}
    catalogue = verifier.fixture.payloads()[verifier.fixture.MOD_CATALOG]
    publication = {"boundary": "native-stamp-published-before-journal-commit", "process": {"pid": 101, "birth": "1"},
        "operationId": operation, "profileId": target, "inputSources": {"format": "BlockHarborCopyInputs/2",
            "cacheFiles": 5, "localFiles": 1, "catalogFiles": 1, "existingFiles": 0},
        "requests": [{"url": verifier.fixture.catalog.API + "/version_file/" + hashlib.sha512(catalogue).hexdigest() + "?algorithm=sha512",
                      "hosts": sorted(verifier.fixture.catalog.API_HOSTS)},
                     {"url": "https://cdn.modrinth.com/data/owned-fixture/versions/1/input.jar", "hosts": sorted(verifier.fixture.catalog.CDN_HOSTS)}],
        "installerCalls": 1, "vendorProcessorCalls": 0, "installerInstances": ["/owned/development/preparation/stage"],
        "copyIntent": {"format": verifier.run_copy_recovery.WORKFLOW_FORMAT, "snapshotId": snapshot, "name": "M2 prepared copy",
                       "manifest": copy.deepcopy(manifest), "selectOnCommit": False, "allowCatalog": True, "ownerId": operation},
        "copyReceipt": copy.deepcopy(copy_receipt), "directoryIdentity": [1, 2, None],
        "stamp": {"version": "1.21.1", "loader": "neoforge", "loader_version": "21.1.267", "id": "neoforge-21.1.267",
                  "cache": "/owned/development/game-cache", "java": None}, "payloadInventory": copy.deepcopy(copied_inventory)}
    recovered = {"operationId": operation, "profileId": target, "process": {"pid": 102, "birth": "2"},
        "copyReceipt": copy_receipt, "result": ready(operation, target), "item": {"operationId": operation, "profileId": target,
            "sourceSnapshotId": snapshot, "stage": "ready", "status": "ready", "allowCatalog": True, "canLaunch": True, "mode": "copy"},
        "requests": [], "installerCalls": 0, "vendorProcessorCalls": 0, "attemptPhase": "published", "attemptCleaned": True,
        "directoryIdentity": [1, 2, None], "payloadInventory": copy.deepcopy(copied_inventory)}
    return {"source": {"row": {"snapshotId": snapshot, "capture": "captured-before-start", "runId": "f" * 32},
            "manifest": manifest, "snapshotId": snapshot, "process": {"pid": 99, "birth": "99"},
            "installerCalls": 1, "vendorProcessorCalls": 1, "originalInventory": inventory},
        "existing": {"search": search(personal), "operationId": existing_op, "result": ready(existing_op, personal),
            "capturedSnapshotId": snapshot, "selectionBefore": [None, []], "selectionAfter": [None, []],
            "beforeInventory": copy.deepcopy(inventory), "afterInventory": copy.deepcopy(inventory)},
        "withoutConsent": {"resultOk": False, "profilePublished": False, "operationId": denied_op, "catalogueRequests": 0,
            "cancelledFromSecondWindow": True, "item": {"operationId": denied_op, "sourceSnapshotId": snapshot,
                "stage": "cancelled", "status": "cancelled", "allowCatalog": False, "canResume": False, "canLaunch": False}},
        "changedDonor": {"resultOk": False, "profilePublished": False, "catalogueRequests": 0, "writerBytesPreserved": True,
            "changedSha256": verifier.fixture.sha(b"X" * len(verifier.fixture.payloads()[verifier.fixture.MOD_LOCAL]))},
        "copy": {"search": search(None), "acknowledgement": {"operationId": operation, "job": None, "replayed": False},
            "publicationExitCode": 73, "publication": publication, "resumeExitCode": 0, "recovered": recovered,
            "sameProfileCount": True, "sourceExitedBeforeResume": True, "cancellationsSurviveRestart": True,
            "changedTargetRejectedBeforeInstallAndSpawn": True, "changedTargetWriterBytesPreserved": True,
            "finalCapturedSnapshotId": snapshot, "finalCapturedManifest": copy.deepcopy(manifest), "independentFiles": 7,
            "personalInputsUnchanged": True, "activeUnchanged": True},
        "scope": {**copy.deepcopy(verifier.SCOPE), "nativeWindowsPublication": False, "nonWindowsPlatformAndPublicationSeams": True}}


class GuestPreparationVerifierTests(unittest.TestCase):
    def test_owned_archive_recipe_bytes_do_not_depend_on_host_zip_defaults(self):
        expected = verifier.fixture.payloads()
        original = zipfile.ZipInfo.__init__
        def windows_default(info, *args, **kwargs):
            original(info, *args, **kwargs)
            info.create_system = 0
        with patch.object(zipfile.ZipInfo, "__init__", windows_default):
            self.assertEqual(verifier.fixture.payloads(), expected)
        for name, body in expected.items():
            if name.endswith((".jar", ".zip")):
                with zipfile.ZipFile(io.BytesIO(body)) as archive:
                    self.assertTrue(all(info.create_system == 3 for info in archive.infolist()))

    def test_bounded_decoder_example_preserves_all_controlled_scope_limits(self):
        value = example()
        self.assertIs(verifier._result(value), value)
        self.assertEqual(value["scope"]["twoPcAcceptance"], "NOT_RUN")
        self.assertFalse(value["scope"]["minecraftMainInvoked"])

    def test_coherently_rehashed_manifest_cannot_replace_the_actual_fixture_payloads(self):
        value = example()
        old_snapshot = value["source"]["snapshotId"]
        for manifest in (value["source"]["manifest"], value["copy"]["finalCapturedManifest"], value["copy"]["publication"]["copyIntent"]["manifest"]):
            manifest["files"][0]["sha256"] = "f" * 64
        replacement = verifier.run_manifest.manifest_id(value["source"]["manifest"])
        value = json.loads(json.dumps(value).replace(old_snapshot, replacement))
        with self.assertRaisesRegex(ValueError, "fixture byte inventory"):
            verifier._result(value)

    def test_bool_cannot_replace_counts_exit_codes_or_native_scope(self):
        for section, key, replacement in (("source", "installerCalls", True), ("copy", "resumeExitCode", False),
                                           ("copy", "independentFiles", True), ("scope", "nativeWindowsPublication", 0)):
            value = example(); value[section][key] = replacement
            with self.subTest(section=section, key=key), self.assertRaises(ValueError):
                verifier._result(value)
        value = example(); value["copy"]["publication"]["inputSources"]["localFiles"] = True
        with self.assertRaises(ValueError): verifier._result(value)

    def test_old_child_format_changed_owner_or_personal_selection_cannot_be_authority(self):
        for change in (lambda value: value["copy"]["publication"]["copyIntent"].update(format="BlockHarborCopyOperation/3"),
                       lambda value: value["copy"]["publication"]["copyIntent"].update(ownerId="d" * 32),
                       lambda value: value["copy"]["publication"]["copyIntent"].update(selectOnCommit=True),
                       lambda value: value["existing"].update(selectionAfter=['["config/extra.toml"]', ["config/extra.toml"]])):
            value = example(); change(value)
            with self.subTest(change=change), self.assertRaises(ValueError): verifier._result(value)

    def test_cancellation_and_no_opt_in_cannot_be_replaced_by_network_success(self):
        for change in (lambda value: value["withoutConsent"].update(catalogueRequests=1),
                       lambda value: value["withoutConsent"]["item"].update(stage="ready"),
                       lambda value: value["copy"].update(cancellationsSurviveRestart=False),
                       lambda value: value["changedDonor"].update(catalogueRequests=1)):
            value = example(); change(value)
            with self.subTest(change=change), self.assertRaises(ValueError): verifier._result(value)

    def test_worker_crash_is_not_success_without_distinct_recovery_and_same_receipt(self):
        for change in (lambda value: value["copy"].update(publicationExitCode=1),
                       lambda value: value["copy"]["recovered"].update(process=value["copy"]["publication"]["process"]),
                       lambda value: value["copy"]["recovered"]["process"].update(birth="unknown"),
                       lambda value: value["copy"]["recovered"]["copyReceipt"].update(copy_id="d" * 32),
                       lambda value: value["copy"]["recovered"].update(installerCalls=1),
                       lambda value: value["copy"]["recovered"].update(directoryIdentity=[1, 9, None])):
            value = example(); change(value)
            with self.subTest(change=change), self.assertRaises(ValueError): verifier._result(value)

    def test_recovery_inventory_and_guarded_capture_remain_fresh(self):
        for change in (lambda value: value["copy"]["recovered"]["payloadInventory"][verifier.fixture.MOD_CACHE].update(sha256="f" * 64),
                       lambda value: value["copy"].update(changedTargetRejectedBeforeInstallAndSpawn=False),
                       lambda value: value["copy"].update(finalCapturedSnapshotId="f" * 64),
                       lambda value: value["existing"]["afterInventory"][verifier.fixture.RAW].update(sha256="f" * 64)):
            value = example(); change(value)
            with self.subTest(change=change), self.assertRaises(ValueError): verifier._result(value)

    def test_external_catalogue_origin_and_lookup_hash_are_exact(self):
        for index, key, replacement in ((0, "url", "https://api.modrinth.com/v2/version_file/other?algorithm=sha512"),
                                        (1, "url", "https://unrelated.invalid/input.jar"), (1, "hosts", ["unrelated.invalid"])):
            value = example(); value["copy"]["publication"]["requests"][index][key] = replacement
            with self.subTest(index=index, key=key), self.assertRaises(ValueError): verifier._result(value)

    def test_selected_input_ready_cannot_claim_full_game_or_shareability(self):
        for change in (lambda value: value["scope"].update(minecraftMainInvoked=True),
                       lambda value: value["scope"].update(worldOpened=True),
                       lambda value: value["scope"].update(twoPcAcceptance="PASS"),
                       lambda value: value["copy"]["recovered"]["result"].update(complete=True),
                       lambda value: value["copy"]["recovered"]["result"].update(shareable=0),
                       lambda value: value["copy"]["recovered"]["result"].update(compatibility="confirmed")):
            value = example(); change(value)
            with self.subTest(change=change), self.assertRaises(ValueError): verifier._result(value)

    def test_report_platform_and_original_contract_list_cannot_be_relabelled(self):
        value = example()
        report = {"schema": 1, "format": verifier.FORMAT, "status": "passed", "sourceCommit": "f" * 40,
                  "sourceSha256": {"owned.py": "a" * 64}, "platform": "linux", "pythonVersion": "3.13.18",
                  "scope": copy.deepcopy(value["scope"]), "checks": [{"name": name, "status": "passed"} for name in verifier.CHECKS],
                  "result": value}
        self.assertIs(verifier._completed(report), report)
        for change in (lambda item: item.update(platform="win32"), lambda item: item.update(schema=True),
                       lambda item: item["checks"].pop(), lambda item: item.update(extra="unreviewed")):
            current = copy.deepcopy(report); change(current)
            with self.subTest(change=change), self.assertRaises(ValueError): verifier._completed(current)


if __name__ == "__main__":
    unittest.main()
