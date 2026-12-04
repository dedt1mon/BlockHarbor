"""Release collection must fail closed before exposing any platform installer."""
from __future__ import annotations

import copy
import hashlib
import io
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import warnings
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import collect_platform_release as collector

SHA = "a" * 40
BRANCH = "feature/platform-installers-20261203"
VERSION = "2.7.2"
OLD, NEW = "b" * 64, "c" * 64
FINGERPRINT = "D" * 40
FIXTURES = {
    "settings.json": "e" * 64,
    "instances/test-A/instance.json": "f" * 64,
    "instances/test-A/saves/test-world/region/r.0.0.fixture": "0" * 64,
}


def package(label):
    return {"schema": 1, "appId": collector.APP_ID, "architecture": "x86_64",
            "branch": "test", "distribution": "flatpak-test", "version": VERSION,
            "sourceCommit": SHA, "sourceDirty": False, "buildLabel": label}


def check_report(kind=None, **values):
    return {"schema": 1, "status": "PASS", **({"kind": kind} if kind else {}), **values}


def backend(architecture, provider):
    return check_report("packaged-backend-and-production-assets", publicChannel=False,
                        architecture=architecture, provider=provider, expectedVersion=VERSION,
                        checks=dict.fromkeys(collector.BACKEND_CHECKS, "PASS"))


def run_record(platform):
    spec = collector.WORKFLOWS[platform]
    return {"id": 101 if platform == "linux" else 102, "run_attempt": 1,
            "head_sha": SHA, "head_branch": BRANCH, "event": "push",
            "path": ".github/workflows/" + spec["file"],
            "repository": {"id": 55, "full_name": collector.REPOSITORY},
            "head_repository": {"id": 55, "full_name": collector.REPOSITORY},
            "status": "completed", "conclusion": "success"}


class FakeGitHub:
    """In-memory API metadata with real immutable ZIP files as downloads."""
    def __init__(self, fixture):
        self.fixture = fixture
        self.run_reads = {"linux": 0, "macos": 0}
        self.change_attempt_after_download = False

    def read(self, endpoint):
        for platform, spec in collector.WORKFLOWS.items():
            run = self.fixture.runs[platform]
            if "/workflows/" + spec["file"] + "/runs?" in endpoint:
                self.run_reads[platform] += 1
                result = copy.deepcopy(run)
                if self.change_attempt_after_download and self.run_reads[platform] > 1:
                    result["run_attempt"] += 1
                return {"total_count": 1, "workflow_runs": [result]}
            if f"/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?" in endpoint:
                return {"total_count": 1, "jobs": [copy.deepcopy(self.fixture.jobs[platform])]}
            if f"/runs/{run['id']}/artifacts?" in endpoint:
                return {"total_count": 1, "artifacts": [copy.deepcopy(self.fixture.artifacts[platform])]}
        raise AssertionError("Unexpected API endpoint: " + endpoint)

    def download(self, artifact, path):
        for platform, metadata in self.fixture.artifacts.items():
            if metadata["id"] == artifact["id"]:
                shutil.copyfile(self.fixture.archives[platform], path)
                return
        raise AssertionError("Unexpected artifact ID")


class CollectorFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "release"
        self.output.mkdir()
        (self.output / "Windows-existing.exe").write_bytes(b"untouched windows package")
        self.expected = collector.Expected(collector.REPOSITORY, SHA, BRANCH, VERSION)
        self.flatpak = b"real binary fixture\x00\xff\r\n" * 21
        self.dmg = b"internal Mac verification only\x00\xff" * 23
        self.bundle = {"file": self.expected.assets()[0], "bytes": len(self.flatpak),
                       "sha256": hashlib.sha256(self.flatpak).hexdigest()}
        channel = {"appId": collector.APP_ID, "branch": "test", "architecture": "x86_64",
                   "collectionId": collector.APP_ID + ".Test", "localTestOnly": True,
                   "url": "http://127.0.0.1:32456/", "gpgFingerprint": FINGERPRINT}
        before = {**package("update-probe-before"), "ostreeCommit": OLD, "channel": channel}
        after = {**package("update-probe-after"), "ostreeCommit": NEW, "previousCommit": OLD,
                 "validation": {"packageBuild": "PASS"}, "channel": channel,
                 "runtimeCommit": "1" * 64, "sdkCommit": "2" * 64,
                 "sourceFiles": {"main.py": "3" * 64, "launcher/version.py": "4" * 64},
                 "bundle": self.bundle}
        update = check_report("local-signed-flatpak-update", appId=collector.APP_ID,
                              publicChannel=False, oldCommit=OLD, newCommit=NEW,
                              repositoryUrl=channel["url"], gpgFingerprint=FINGERPRINT,
                              before={"package": package("update-probe-before"), "hostHomeDenied": True,
                                      "fixtureHashes": FIXTURES, "dataRoot": "/isolated/BlockHarbor"},
                              after={"package": package("update-probe-after"), "hostHomeDenied": True,
                                     "fixtureHashes": FIXTURES, "dataRoot": "/isolated/BlockHarbor"})
        native = check_report("installed-flatpak-native-host", appId=collector.APP_ID,
                              architecture="x86_64", publicChannel=False, ostreeCommit=NEW, exitCode=0,
                              checks=dict.fromkeys(("installedSecondPackage", "packagedDesktopDispatch",
                                                    "nativeWindowReady", "loopbackJavaScript",
                                                    "commandsAndCleanExit"), "PASS"))
        standalone = check_report(
            "standalone-flatpak-install", appId=collector.APP_ID, publicChannel=False,
            origin=None, sourceCommit=SHA, installedCommit=NEW, bundle=self.bundle,
            installedPackage=package("update-probe-after"), localRepositoryStopped=True,
            installationIsolated=True,
            signatureVerification={"origin": None, "gpgVerify": True, "gpgVerifySummary": True},
            bundleMetadata={"appId": collector.APP_ID, "architecture": "x86_64", "branch": "test",
                            "origin": None, "commit": NEW, "runtimeRepo": collector.RUNTIME_REPO},
            checks=dict.fromkeys(("bundleDigest", "loopbackRepositoryStopped", "ordinaryConsumerInstall",
                                  "gpgVerificationRetained", "expectedCommit", "installedPackageRead"), "PASS"))
        self.dmg_name = f"BlockHarbor-{VERSION}-macOS-arm64-INTERNAL.dmg"
        mac_build = {"schema": 1, "applicationId": collector.APP_ID, "version": VERSION,
                     "architecture": "arm64", "sourceCommit": SHA, "sourceDirty": False,
                     "mode": "internal", "cleanMacAcceptance": "NOT_RUN",
                     "publicReleaseEligible": False, "developerIdTeam": None,
                     "appNotarization": None, "dmgNotarization": None,
                     "nativeBinariesVerified": ["Contents/MacOS/BlockHarbor"],
                     "dmg": {"file": self.dmg_name, "size": len(self.dmg),
                             "sha256": hashlib.sha256(self.dmg).hexdigest()}}
        cocoa = check_report(scope="frozen-cocoa-host-only", architecture="arm64", exitCode=0,
                             checks=dict.fromkeys(("frozenDesktopDispatch", "nativeWindowReady",
                                                   "loopbackJavaScript", "commandsAndCleanExit"), "PASS"))
        source = check_report(scope="source-cocoa-initialization-only", architecture="arm64", exitCode=0,
                              checks={**dict.fromkeys(("sourceDesktopDispatch", "nativeWindowReady",
                                                      "commandsAndCleanExit"), "PASS"),
                                      "loopbackJavaScript": "NOT_RUN"})
        self.reports = {
            "linux": dict(zip(collector.LINUX_REPORTS,
                              (after, before, update, {**backend("x86_64", "flatpak"), "ostreeCommit": NEW},
                               native, standalone))),
            "macos": dict(zip(collector.MAC_REPORTS, (mac_build, backend("arm64", "macos"), cocoa, source))),
        }
        self.extra_members = {
            "linux": {"after/" + self.bundle["file"]: self.flatpak,
                      "after/" + collector.APP_ID + ".flatpakref": b"Url=http://127.0.0.1:32456/",
                      "after/" + collector.APP_ID + ".flatpakrepo": b"dead loopback repository",
                      "after/BlockHarbor-flatpak-repository.tar.gz": b"not a public update channel",
                      "after/FLATPAK-TEST-README.txt": b"original internal note",
                      "unexpected-safe-name.exe": b"never copy arbitrary artifact contents"},
            "macos": {"BlockHarbor-macOS/" + self.dmg_name: self.dmg,
                      "BlockHarbor-macOS/SHA256SUMS.txt": b"internal checksums"},
        }
        self.runs = {platform: run_record(platform) for platform in collector.WORKFLOWS}
        self.jobs = {
            platform: {"name": spec["job"], "run_id": self.runs[platform]["id"], "head_sha": SHA,
                       "status": "completed", "conclusion": "success",
                       "started_at": "2026-12-04T10:00:00Z", "completed_at": "2026-12-04T10:20:00Z"}
            for platform, spec in collector.WORKFLOWS.items()
        }
        self.archives, self.artifacts = {}, {}
        self.rebuild()
        self.client = FakeGitHub(self)

    def rebuild(self, platform=None):
        for selected in ([platform] if platform else collector.WORKFLOWS):
            path = self.root / (selected + ".zip")
            with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, value in self.reports[selected].items():
                    archive.writestr(name, json.dumps(value))
                for name, data in self.extra_members[selected].items():
                    archive.writestr(name, data)
            self.archives[selected] = path
            self.artifacts[selected] = {
                "id": 201 if selected == "linux" else 202,
                "name": collector.WORKFLOWS[selected]["artifact"].format(sha=SHA),
                "size_in_bytes": path.stat().st_size, "digest": "sha256:" + collector.digest_file(path),
                "expired": False, "created_at": "2026-12-04T10:19:59Z",
                "workflow_run": {"id": self.runs[selected]["id"], "head_sha": SHA, "head_branch": BRANCH,
                                 "repository_id": 55, "head_repository_id": 55},
            }

    def collect(self):
        return collector.collect(self.client, self.expected, self.output, time.monotonic() + 30)

    def assert_unpublished(self):
        self.assertFalse((self.output / collector.MANIFEST).exists())
        self.assertEqual({path.name for path in self.output.iterdir()}, {"Windows-existing.exe"})
        self.assertEqual((self.output / "Windows-existing.exe").read_bytes(), b"untouched windows package")

    def test_success_publishes_only_verified_linux_bundle_and_safe_evidence(self):
        names = self.collect()
        self.assertEqual(names, self.expected.assets())
        self.assertEqual(json.loads((self.output / collector.MANIFEST).read_text()), names)
        self.assertEqual((self.output / names[0]).read_bytes(), self.flatpak)
        public = {path.name for path in self.output.iterdir()}
        self.assertEqual(public, set(names + [collector.MANIFEST, "Windows-existing.exe"]))
        with zipfile.ZipFile(self.output / names[2]) as archive:
            self.assertEqual(len(archive.namelist()), 1 + len(collector.LINUX_REPORTS) + len(collector.MAC_REPORTS))
            self.assertTrue(all(name.endswith(".json") for name in archive.namelist()))
            evidence = json.loads(archive.read("platform-provenance.json"))
            self.assertEqual(evidence["sourceCommit"], SHA)
            self.assertEqual(evidence["collectedAssets"], names)
            self.assertFalse(evidence["macosPublicInstaller"])
            self.assertFalse(evidence["linuxPublicUpdateChannel"])
            internal = json.loads(archive.read("macos/" + collector.MAC_REPORTS[0]))
            self.assertEqual(internal["cleanMacAcceptance"], "NOT_RUN")
            self.assertEqual(internal["dmg"]["sha256"], hashlib.sha256(self.dmg).hexdigest())
        readme = (self.output / names[1]).read_text(encoding="utf-8")
        self.assertIn("ТЕСТОВЫЙ", readme)
        self.assertIn("нет действующего канала обновлений", readme)
        self.assertIn("НЕ", readme.upper())
        for line in (self.output / names[3]).read_text().splitlines():
            digest, name = line.split("  ", 1)
            self.assertEqual(digest, collector.digest_file(self.output / name))

    def test_existing_platform_asset_is_never_overwritten(self):
        path = self.output / self.expected.assets()[0]
        path.write_bytes(b"existing candidate")
        with self.assertRaises(collector.CollectionError):
            self.collect()
        self.assertEqual(path.read_bytes(), b"existing candidate")
        self.assertFalse((self.output / collector.MANIFEST).exists())

    def test_wrong_source_version_or_dirty_build_is_rejected_before_publication(self):
        for platform, name in (("linux", collector.LINUX_REPORTS[0]), ("macos", collector.MAC_REPORTS[0])):
            for key, value in (("sourceCommit", "9" * 40), ("version", "2.7.1"), ("sourceDirty", True)):
                with self.subTest(platform=platform, field=key):
                    saved = self.reports[platform][name][key]
                    self.reports[platform][name][key] = value
                    self.rebuild(platform)
                    with self.assertRaises(collector.CollectionError):
                        self.collect()
                    self.assert_unpublished()
                    self.reports[platform][name][key] = saved
                    self.rebuild(platform)

    def test_each_missing_or_failed_smoke_report_blocks_publication(self):
        names = [("linux", name) for name in collector.LINUX_REPORTS[2:]]
        names += [("macos", name) for name in collector.MAC_REPORTS[1:]]
        for platform, name in names:
            for missing in (True, False):
                with self.subTest(platform=platform, report=name, missing=missing):
                    saved = copy.deepcopy(self.reports[platform][name])
                    if missing:
                        del self.reports[platform][name]
                    else:
                        self.reports[platform][name]["status"] = "FAILED"
                    self.rebuild(platform)
                    with self.assertRaises(collector.CollectionError):
                        self.collect()
                    self.assert_unpublished()
                    self.reports[platform][name] = saved
                    self.rebuild(platform)

    def test_top_level_pass_cannot_hide_failed_native_or_backend_checks(self):
        for platform, name, key in (
            ("linux", collector.LINUX_REPORTS[3], "productionStaticAssets"),
            ("linux", collector.LINUX_REPORTS[4], "loopbackJavaScript"),
            ("macos", collector.MAC_REPORTS[1], "authenticatedState"),
            ("macos", collector.MAC_REPORTS[2], "commandsAndCleanExit"),
        ):
            with self.subTest(platform=platform, check=key):
                self.reports[platform][name]["checks"][key] = "NOT_RUN"
                self.rebuild(platform)
                with self.assertRaises(collector.CollectionError):
                    self.collect()
                self.assert_unpublished()
                self.reports[platform][name]["checks"][key] = "PASS"
                self.rebuild(platform)

    def test_tampered_installer_bytes_fail_even_when_outer_artifact_digest_is_correct(self):
        for platform, path in (("linux", "after/" + self.bundle["file"]),
                               ("macos", "BlockHarbor-macOS/" + self.dmg_name)):
            with self.subTest(platform=platform):
                saved = self.extra_members[platform][path]
                self.extra_members[platform][path] = b"!" * len(saved)
                self.rebuild(platform)
                with self.assertRaises(collector.CollectionError):
                    self.collect()
                self.assert_unpublished()
                self.extra_members[platform][path] = saved
                self.rebuild(platform)

    def test_changed_world_fixture_bytes_block_the_release(self):
        update = self.reports["linux"]["flatpak-update-smoke.json"]
        update["after"]["fixtureHashes"] = {**FIXTURES, "settings.json": "9" * 64}
        self.rebuild("linux")
        with self.assertRaises(collector.CollectionError):
            self.collect()
        self.assert_unpublished()

    def test_standalone_dead_loopback_origin_is_not_publishable(self):
        standalone = self.reports["linux"]["flatpak-standalone-install-smoke.json"]
        standalone["bundleMetadata"]["origin"] = "http://127.0.0.1:32456/"
        self.rebuild("linux")
        with self.assertRaises(collector.CollectionError):
            self.collect()
        self.assert_unpublished()

    def test_disabled_signature_verification_is_not_publishable(self):
        self.reports["linux"]["flatpak-standalone-install-smoke.json"]["signatureVerification"]["gpgVerify"] = False
        self.rebuild("linux")
        with self.assertRaises(collector.CollectionError):
            self.collect()
        self.assert_unpublished()

    def test_internal_mac_cannot_be_promoted_by_a_report_flag(self):
        self.reports["macos"][collector.MAC_REPORTS[0]]["publicReleaseEligible"] = True
        self.rebuild("macos")
        with self.assertRaises(collector.CollectionError):
            self.collect()
        self.assert_unpublished()

    def test_successful_old_artifact_is_not_accepted_from_a_later_job_attempt(self):
        self.runs["linux"]["run_attempt"] = 2
        self.jobs["linux"]["started_at"] = "2026-12-04T10:20:01Z"
        self.jobs["linux"]["completed_at"] = "2026-12-04T10:40:00Z"
        with self.assertRaisesRegex(collector.CollectionError, "current native job"):
            self.collect()
        self.assert_unpublished()

    def select_linux_artifact(self, rows):
        return collector.select_artifact(
            {"total_count": len(rows), "artifacts": rows}, self.runs["linux"],
            self.jobs["linux"], collector.WORKFLOWS["linux"], self.expected)

    def stale_artifact(self):
        # Real reruns can retain a stale artifact with a higher numeric ID.
        return {**copy.deepcopy(self.artifacts["linux"]), "id": 999,
                "created_at": "2026-12-04T09:59:59Z"}

    def test_retained_stale_artifact_does_not_hide_the_current_job_artifact(self):
        current = self.artifacts["linux"]
        selected = self.select_linux_artifact([self.stale_artifact(), current])
        self.assertEqual(selected["id"], current["id"])
        self.assertLess(selected["id"], 999)

    def test_two_same_name_artifacts_inside_current_job_are_ambiguous(self):
        current = self.artifacts["linux"]
        second = {**copy.deepcopy(current), "id": 998, "created_at": "2026-12-04T10:19:58Z"}
        with self.assertRaises(collector.CollectionError):
            self.select_linux_artifact([self.stale_artifact(), current, second])

    def test_same_name_artifact_with_unreadable_timestamp_is_not_silently_ignored(self):
        stale = {**self.stale_artifact(), "created_at": "not-a-timestamp"}
        with self.assertRaises(collector.CollectionError):
            self.select_linux_artifact([stale, self.artifacts["linux"]])

    def test_invalid_current_artifact_cannot_fall_back_to_a_stale_valid_one(self):
        current = self.artifacts["linux"]
        for changes in (
            {"digest": "sha256:not-a-digest"},
            {"workflow_run": {**current["workflow_run"], "head_sha": "9" * 40}},
            {"workflow_run": {**current["workflow_run"], "head_repository_id": 99}},
            {"expired": True},
        ):
            with self.subTest(changes=changes), self.assertRaises(collector.CollectionError):
                self.select_linux_artifact([self.stale_artifact(), {**current, **changes}])

    def test_current_zip_digest_failure_cannot_use_retained_previous_bytes(self):
        current = {**copy.deepcopy(self.artifacts["linux"]), "digest": "sha256:" + "9" * 64}
        rows = [self.stale_artifact(), current]
        original_read = self.client.read

        def read(endpoint):
            if f"/runs/{self.runs['linux']['id']}/artifacts?" in endpoint:
                return {"total_count": len(rows), "artifacts": rows}
            return original_read(endpoint)

        with patch.object(self.client, "read", side_effect=read), \
                self.assertRaisesRegex(collector.CollectionError, "ZIP SHA-256"):
            self.collect()
        self.assert_unpublished()

    def test_successful_workflow_does_not_hide_skipped_packaging_job(self):
        self.jobs["macos"]["conclusion"] = "skipped"
        with self.assertRaises(collector.CollectionError):
            self.collect()
        self.assert_unpublished()

    def test_rerun_started_during_download_blocks_publication(self):
        self.client.change_attempt_after_download = True
        with self.assertRaisesRegex(collector.CollectionError, "changed during"):
            self.collect()
        self.assert_unpublished()

    def test_artifact_wrong_identity_expiry_size_and_digest_are_rejected(self):
        original = copy.deepcopy(self.artifacts["linux"])
        mutations = [
            ("expired", True), ("size_in_bytes", collector.MAX_ARCHIVE + 1),
            ("digest", "sha256:" + "f" * 64), ("digest", None), ("id", False),
            ("created_at", "2026-12-04T09:59:59Z"),
            ("workflow_run", {**original["workflow_run"], "head_sha": "9" * 40}),
            ("workflow_run", {**original["workflow_run"], "head_branch": "main"}),
            ("workflow_run", {**original["workflow_run"], "id": 99}),
            ("workflow_run", {**original["workflow_run"], "head_repository_id": 99}),
        ]
        for key, value in mutations:
            with self.subTest(key=key, value=value):
                self.artifacts["linux"] = {**copy.deepcopy(original), key: value}
                with self.assertRaises(collector.CollectionError):
                    self.collect()
                self.assert_unpublished()
        self.artifacts["linux"] = original

    def test_outer_archive_bytes_must_match_provider_size_and_digest(self):
        for value in ("size_in_bytes", "digest"):
            altered = dict(self.artifacts["linux"])
            altered[value] = (altered[value] + 1 if value == "size_in_bytes" else "sha256:" + "9" * 64)
            with self.subTest(value=value), self.assertRaises(collector.CollectionError):
                collector.verify_archive_bytes(self.archives["linux"], altered)


class WorkflowProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.expected = collector.Expected(collector.REPOSITORY, SHA, BRANCH, VERSION)
        self.spec = collector.WORKFLOWS["linux"]
        self.run = run_record("linux")

    def select(self, *rows):
        return collector.select_run({"total_count": len(rows), "workflow_runs": list(rows)},
                                    self.expected, self.spec)

    def test_latest_failed_run_never_falls_back_to_previous_success(self):
        later = {**self.run, "id": self.run["id"] + 1, "conclusion": "failure"}
        with self.assertRaises(collector.CollectionError):
            self.select(self.run, later)
        pending = {**later, "status": "in_progress", "conclusion": None}
        self.assertEqual(self.select(self.run, pending)["id"], pending["id"])

    def test_exact_repo_workflow_push_branch_and_sha_are_all_required(self):
        for key, value in (
            ("head_sha", "9" * 40), ("head_branch", "main"), ("event", "pull_request"),
            ("path", ".github/workflows/release.yml"),
            ("repository", {"id": 55, "full_name": "attacker/BlockHarbor"}),
            ("head_repository", {"id": 56, "full_name": collector.REPOSITORY}),
        ):
            with self.subTest(key=key), self.assertRaises(collector.CollectionError):
                self.select({**self.run, key: value})

    def test_incomplete_pagination_is_not_silently_accepted(self):
        with self.assertRaises(collector.CollectionError):
            collector.select_run({"total_count": 101, "workflow_runs": [self.run]}, self.expected, self.spec)

    def test_no_runs_stops_at_deadline_without_unbounded_sleep(self):
        class EmptyClient:
            def read(self, _endpoint):
                return {"total_count": 0, "workflow_runs": []}
        clock = [0.0]
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
        with patch("builtins.print"), self.assertRaises(collector.CollectionError):
            collector.wait_for_runs(EmptyClient(), self.expected, 65,
                                    clock=lambda: clock[0], sleep=sleep)
        self.assertEqual(sleeps, [30, 30, 5])
        self.assertEqual(clock[0], 65)

    def test_unsafe_release_parameters_are_rejected(self):
        for repository, sha, branch, version in (
            ("other/repo", SHA, BRANCH, VERSION),
            (collector.REPOSITORY, "HEAD", BRANCH, VERSION),
            (collector.REPOSITORY, SHA, "pull/1/merge", VERSION),
            (collector.REPOSITORY, SHA, "preview/../main", VERSION),
            (collector.REPOSITORY, SHA, BRANCH, "../../evil"),
        ):
            with self.subTest(branch=branch), self.assertRaises(collector.CollectionError):
                collector.Expected(repository, sha, branch, version)


class ArchiveBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "archive.zip"

    def make(self, entries):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, value in entries:
                    if isinstance(name, str):
                        # ZipInfo's constructor normalizes backslashes on
                        # Windows. Assign the raw name afterwards so this
                        # fixture actually puts the hostile bytes in the ZIP.
                        entry = zipfile.ZipInfo("fixture")
                        entry.filename = entry.orig_filename = name
                        entry.compress_type = zipfile.ZIP_DEFLATED
                    else:
                        entry = name
                    archive.writestr(entry, value)

    def assert_invalid(self, entries):
        self.make(entries)
        with self.assertRaises(collector.CollectionError), collector.checked_zip(self.path):
            pass

    def test_traversal_absolute_paths_windows_aliases_and_backslashes_are_rejected(self):
        for separator in ("/", "\\"):
            for name in ("../escape", "/absolute", "C:/escape", "safe\\escape", "a/../x",
                         "a//b", "a/./b", "a/NUL.txt", "a/trailing.", "a/COM1", "//server/share"):
                with self.subTest(separator=separator, name=name), \
                        patch.object(zipfile.os, "sep", separator):
                    self.assert_invalid([(name, b"payload")])
                    # Inspect the local header instead of asking ZipInfo for
                    # an already-normalized filename. This also exercises
                    # Windows reader normalization on a Linux test runner.
                    raw = self.path.read_bytes()
                    self.assertEqual(raw[:4], b"PK\x03\x04")
                    name_size = int.from_bytes(raw[26:28], "little")
                    self.assertEqual(raw[30:30 + name_size], name.encode("ascii"))

    def test_duplicate_case_aliases_and_file_directory_conflicts_are_rejected(self):
        for entries in (
            [("same.json", b"first"), ("same.json", b"second")],
            [("same.json", b"first"), ("SAME.json", b"second")],
            [("file", b"first"), ("file/child", b"second")],
        ):
            with self.subTest(entries=entries):
                self.assert_invalid(entries)

    def test_symlink_and_other_special_zip_members_are_rejected(self):
        for mode in (stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR):
            entry = zipfile.ZipInfo("safe-looking-name")
            entry.create_system = 3
            entry.external_attr = (mode | 0o777) << 16
            with self.subTest(mode=mode):
                self.assert_invalid([(entry, b"/sensitive/target")])

    def test_member_total_and_entry_count_limits_are_enforced(self):
        self.make([("a", b"123456"), ("b", b"123456")])
        for name, limit in (("MAX_MEMBER", 5), ("MAX_EXPANDED", 11), ("MAX_ENTRIES", 1)):
            with self.subTest(limit=name), patch.object(collector, name, limit), \
                    self.assertRaises(collector.CollectionError), collector.checked_zip(self.path):
                pass

    def test_json_duplicate_keys_and_nonfinite_values_do_not_enter_evidence(self):
        for value in (b'{"schema":1,"status":"PASS","status":"FAILED"}',
                      b'{"schema":1,"value":NaN}', b'{"schema":true}'):
            self.make([("report.json", value)])
            with self.subTest(value=value), collector.checked_zip(self.path) as archive, \
                    self.assertRaises(collector.CollectionError):
                collector.report(archive, "report.json")

    def test_report_size_is_bounded_before_json_read(self):
        self.make([("report.json", b'{"schema":1}')])
        with collector.checked_zip(self.path) as archive, patch.object(collector, "MAX_JSON", 5), \
                self.assertRaises(collector.CollectionError):
            collector.report(archive, "report.json")

    def test_corrupt_zip_is_rejected(self):
        self.path.write_bytes(b"not a zip")
        with self.assertRaises(collector.CollectionError), collector.checked_zip(self.path):
            pass


class GitHubTransportTests(unittest.TestCase):
    def test_metadata_errors_do_not_expose_raw_provider_diagnostics(self):
        result = subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"secret signed redirect URL")
        client = collector.GitHub(time.monotonic() + 30)
        with patch.object(collector.subprocess, "run", return_value=result) as run, \
                patch.dict(collector.os.environ, {"GH_TOKEN": "private-token", "GH_DEBUG": "api"}):
            with self.assertRaises(collector.CollectionError) as raised:
                client.read("repos/dedt1mon/BlockHarbor/actions/runs")
        self.assertNotIn("secret", str(raised.exception))
        self.assertNotIn("private-token", repr(run.call_args.args))
        self.assertNotIn("GH_DEBUG", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.kwargs["env"]["GH_TOKEN"], "private-token")
        self.assertIn("--hostname", run.call_args.args[0])

    def test_artifact_download_keeps_binary_bytes_out_of_text_redirection(self):
        data = b"binary\r\n\x00\xff\xfe"
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "download.zip"
            artifact = {"id": 123, "size_in_bytes": len(data),
                        "digest": "sha256:" + hashlib.sha256(data).hexdigest()}
            def start(command, *, stdout, stderr, env):
                self.assertIsInstance(command, list)
                self.assertIn("/artifacts/123/zip", command[-1])
                stdout.write(data)
                stdout.flush()
                class Finished:
                    returncode = 0
                    def poll(self):
                        return 0
                    def wait(self, timeout):
                        return 0
                return Finished()
            with patch.object(collector.subprocess, "Popen", side_effect=start):
                collector.GitHub(time.monotonic() + 30).download(artifact, destination)
            self.assertEqual(destination.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
