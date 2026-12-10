"""Catalog consent is strict, search-bound, replay-stable and durable through App."""

import json
import threading
import unittest
from unittest.mock import patch

import main
import test_run_search_copy_api as api_fixtures
import test_run_candidate_recheck as candidate_fixtures
from launcher import execution_configs, product, run_manifest
from launcher import run_catalog_sources as catalog
from test_run_catalog_sources import CatalogTransport, MemoryResponse, assert_sources, operation_payload


class CatalogCopyApiTests(unittest.TestCase):
    # Reuse the real App/search fixture without inheriting or rediscovering its
    # baseline TestCase. Only external source-process identity is controlled.
    wait_job = api_fixtures.SearchCopyApiTests.wait_job
    search = api_fixtures.SearchCopyApiTests.search
    params = api_fixtures.SearchCopyApiTests.params
    start = api_fixtures.SearchCopyApiTests.start
    assert_active = api_fixtures.SearchCopyApiTests.assert_active

    def setUp(self):
        api_fixtures.SearchCopyApiTests.setUp(self)

    def remove_mod_sources(self):
        entry = next(row for row in self.captured_manifest["files"] if row["kind"] == "mod")
        self.cached_mod = run_manifest.verified_object(self.app.store.root, entry)
        self.cached_mod.unlink()
        # Both managed profiles now differ. The unmanaged retained capture
        # authority still contains precisely the originally selected input.
        (self.fixture.source / entry["path"]).write_bytes(b"Changed personal source; never repair it")
        return entry

    def assert_downloaded_copy(self, result, entry, *, existing=0):
        self.assertTrue(result["ok"], result)
        folder = self.app.store.folder(result["createdProfile"])
        self.assertEqual((folder / entry["path"]).read_bytes(), candidate_fixtures.MOD)
        self.assertEqual((folder / entry["path"]).stat().st_nlink, 1)
        self.assertFalse(self.cached_mod.exists())
        assert_sources(self, result, cache=len(self.captured_manifest["files"]) - 1 - existing,
                       catalog_files=1, existing=existing)
        self.assertEqual(self.app.ui_job_snapshot(include_activity=False)["inputSources"], result["inputSources"])
        self.assertEqual(self.app.coordinator.active_runs(), [])
        self.assertEqual(self.app.launch_runs, {})
        return folder

    def test_explicit_opt_in_downloads_only_selected_mod_without_selecting_or_launching(self):
        search = self.search()
        entry = self.remove_mod_sources()
        before = self.fixture.payload_inventory()
        self.source_open = False
        source_calls = self.resolve.call_count
        wire = CatalogTransport([candidate_fixtures.MOD])
        with patch.object(catalog, "_open", side_effect=wire):
            response = self.start(search, allowCatalog=True)
            result = self.wait_job(response)
        self.assertEqual(result["createdProfile"], response["copyId"])
        self.assert_downloaded_copy(result, entry)
        self.assert_active(self.fixture.original)
        self.assertEqual(self.resolve.call_count, source_calls)
        after = self.fixture.payload_inventory()
        self.assertEqual({name: after[name] for name in before}, before)
        self.assertEqual((len(wire.lookups), len(wire.bodies)), (1, 1))

    def test_live_copy_accepts_opt_in_and_keeps_its_original_selection_semantics(self):
        entry = self.remove_mod_sources()
        wire = CatalogTransport([candidate_fixtures.MOD])
        with patch.object(catalog, "_open", side_effect=wire):
            response = self.app.action("createRunSnapshotCopy", {"runId": api_fixtures.SOURCE_RUN,
                "snapshotId": self.fixture.snapshot.snapshot_id, "name": "Копия игрового запуска", "allowCatalog": True})
            result = self.wait_job(response)
        self.assert_downloaded_copy(result, entry)
        self.assert_active(result["createdProfile"])
        self.assertEqual((len(wire.lookups), len(wire.bodies)), (1, 1))

    def test_non_boolean_consent_and_client_source_fields_fail_before_consuming_search(self):
        search = self.search()
        self.remove_mod_sources()
        before_job, before_profiles = self.app.job_snapshot(), self.app.store.all()
        params = self.params(search, allowCatalog=True)
        invalid = [{**params, "allowCatalog": value} for value in (None, 0, 1, "true", "false", [], {})]
        invalid.extend({**params, key: value} for key, value in (
            ("url", "https://cdn.modrinth.com/forged.jar"), ("manifest", self.captured_manifest),
            ("hashes", {"sha512": "0" * 128}), ("path", str(self.fixture.source)),
            ("catalogFiles", ["extra.jar"]), ("selectOnCommit", True)))
        with patch.object(catalog, "_open", side_effect=AssertionError("Invalid requests cannot use the provider")) as opened:
            for value in invalid:
                with self.subTest(params=value), self.assertRaises(ValueError):
                    self.app.action("createRunSnapshotSearchCopy", value)
            opened.assert_not_called()
        self.assertEqual(self.app.job_snapshot(), before_job)
        self.assertEqual(self.app.store.all(), before_profiles)
        wire = CatalogTransport([candidate_fixtures.MOD])
        with patch.object(catalog, "_open", side_effect=wire):
            self.assertTrue(self.wait_job(self.start(search, allowCatalog=True))["ok"])

    def test_omitted_and_false_consent_do_not_trigger_lookup_after_local_miss(self):
        self.remove_mod_sources()
        with patch.object(catalog, "_open", side_effect=AssertionError("No explicit catalog permission")) as opened:
            for options in ({}, {"allowCatalog": False}):
                with self.subTest(options=options):
                    result = self.wait_job(self.start(self.search(), **options))
                    self.assertFalse(result["ok"], result)
                    self.assertNotIn("createdProfile", result)
            opened.assert_not_called()
        self.assertEqual(len(self.app.store.all()), 2)
        self.assert_active(self.fixture.original)

    def test_true_consent_replays_one_pending_and_completed_operation_but_cannot_change_mode(self):
        search = self.search()
        self.remove_mod_sources()
        entered, release = threading.Event(), threading.Event()
        wire = CatalogTransport([candidate_fixtures.MOD])
        def metadata(digest):
            entered.set()
            if not release.wait(5): raise AssertionError("Test did not release metadata transport")
            return MemoryResponse(json.dumps(wire.metadata[digest]).encode("utf-8"))
        wire.metadata_factory = metadata
        with patch.object(catalog, "_open", side_effect=wire):
            try:
                response = self.start(search, allowCatalog=True)
                self.assertTrue(entered.wait(3), "Catalog lookup never started")
                self.assertEqual(self.start(search, allowCatalog=True), {**response, "replayed": True})
                for options in ({}, {"allowCatalog": False}):
                    with self.subTest(options=options), self.assertRaises(ValueError): self.start(search, **options)
                release.set()
                result = self.wait_job(response)
                self.assertTrue(result["ok"], result)
                self.assertEqual(self.start(search, allowCatalog=True), {**response, "replayed": True})
                with self.assertRaises(ValueError): self.start(search, allowCatalog=False)
            finally:
                release.set()
        self.assertEqual((len(wire.lookups), len(wire.bodies)), (1, 1))
        self.assertEqual(len(self.app.store.all()), 3)
        self.assert_active(self.fixture.original)

    def test_failed_local_claim_cannot_be_escalated_into_catalog_permission_by_replay(self):
        search = self.search()
        self.remove_mod_sources()
        with patch.object(catalog, "_open", side_effect=AssertionError("A replay cannot add consent")) as opened:
            response = self.start(search)
            failed = self.wait_job(response)
            self.assertFalse(failed["ok"], failed)
            with self.assertRaises(ValueError): self.start(search, allowCatalog=True)
            self.assertEqual(self.start(search, allowCatalog=False), {**response, "replayed": True})
            self.assertEqual(self.app.job_snapshot(), failed)
            opened.assert_not_called()
        self.assertEqual(len(self.app.store.all()), 2)

    def test_explicit_api_resume_uses_retained_consent_and_hides_raw_transport_errors(self):
        search = self.search()
        entry = self.remove_mod_sources()
        wire = CatalogTransport([candidate_fixtures.MOD])
        wire.body_factory = lambda _url: (_ for _ in ()).throw(OSError("SECRET_NETWORK_URL token=SECRET_BODY"))
        with patch.object(catalog, "_open", side_effect=wire):
            response = self.start(search, allowCatalog=True)
            failed = self.wait_job(response)
        self.assertFalse(failed["ok"], failed)
        public = json.dumps(self.app.ui_job_snapshot(include_activity=False), ensure_ascii=False)
        self.assertNotIn("SECRET_NETWORK_URL", public)
        self.assertNotIn("SECRET_BODY", public)
        intent = operation_payload(self.app.store, response["copyId"])
        self.assertIs(intent["allowCatalog"], True)
        self.assertIs(intent["selectOnCommit"], False)
        self.source_open = False
        source_calls = self.resolve.call_count
        with patch.object(catalog, "_open", side_effect=AssertionError("Resume parameters cannot add authority")) as opened:
            for extra in ({"allowCatalog": True}, {"allowCatalog": False}, {"url": "https://cdn.modrinth.com/new.jar"}):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    self.app.action("resumeRunSnapshotCopy", {"copyId": response["copyId"], **extra})
            opened.assert_not_called()
        fresh_wire = CatalogTransport([candidate_fixtures.MOD])
        with patch.object(catalog, "_open", side_effect=fresh_wire):
            resumed = self.app.action("resumeRunSnapshotCopy", {"copyId": response["copyId"]})
            result = self.wait_job(resumed)
        self.assertEqual(result["createdProfile"], response["copyId"])
        self.assert_downloaded_copy(result, entry, existing=1)
        self.assert_active(self.fixture.original)
        self.assertEqual(self.resolve.call_count, source_calls)
        self.assertEqual(len(fresh_wire.bodies), 1)

    def test_opt_in_does_not_bypass_search_window_exact_match_or_stable_gates(self):
        with patch.object(catalog, "_open", side_effect=AssertionError("Opt-in is not copy authority")) as opened:
            with self.assertRaises(ValueError): self.start({"id": "f" * 10}, allowCatalog=True)
            search = self.search()
            peer = main.App(self.root / "development")
            self.addCleanup(peer.close, timeout=3)
            with self.assertRaises(ValueError):
                peer.action("createRunSnapshotSearchCopy", self.params(search, allowCatalog=True))
            (self.fixture.folder / "mods/selected.jar").write_bytes(candidate_fixtures.MOD)
            exact = self.search(empty=False)
            with self.assertRaises(ValueError): self.start(exact, allowCatalog=True)
            with patch.object(product, "_identity", product.make_identity("stable", api_fixtures.BUILD_ID)):
                stable = main.App(self.root / "stable")
            self.addCleanup(stable.close, timeout=3)
            with self.assertRaises(ValueError):
                stable.action("createRunSnapshotSearchCopy", self.params(search, allowCatalog=True))
            opened.assert_not_called()

    def test_missing_config_never_becomes_a_catalog_request_through_app(self):
        search = self.search()
        self.remove_mod_sources()
        config = next(row for row in self.captured_manifest["files"] if row["kind"] == "config")
        run_manifest.verified_object(self.app.store.root, config).unlink()
        for folder in (self.fixture.source, self.fixture.folder):
            (folder / execution_configs.CONFIG_PATH).unlink()
        with patch.object(catalog, "_open", side_effect=AssertionError("No catalog retrieval of private configuration")) as opened:
            result = self.wait_job(self.start(search, allowCatalog=True))
            opened.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertNotIn("createdProfile", result)
        self.assertEqual(len(self.app.store.all()), 2)
        self.assert_active(self.fixture.original)

    def test_cancelled_queued_opt_in_never_starts_or_replays_a_catalog_request(self):
        search = self.search()
        self.remove_mod_sources()
        before = self.fixture.payload_inventory()
        with patch.object(catalog, "_open", side_effect=AssertionError("Queued cancellation revokes the operation")) as opened:
            with self.app.coordinator.operation():
                response = self.start(search, allowCatalog=True)
                cancel = self.app.action("cancelRunSnapshotCopy", {"job": response["job"]})
                self.assertTrue(cancel["cancelRequested"])
                result = self.wait_job(response)
            self.assertTrue(result["cancelled"], result)
            self.assertEqual(self.start(search, allowCatalog=True), {**response, "replayed": True})
            opened.assert_not_called()
        self.assertEqual(self.fixture.payload_inventory(), before)
        self.assert_active(self.fixture.original)


if __name__ == "__main__":
    unittest.main()
