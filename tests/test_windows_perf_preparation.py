"""Isolation and real HTTP recovery checks for the supplemental Windows probe."""

from __future__ import annotations

import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from launcher import build_archive, game, lifecycle, modfiles, preparation, store
from tools.windows_perf import preparation_probe as probe


NONCE = "1" * 32


def make_case(suite, name="case"):
    suite.mkdir(parents=True, exist_ok=True)
    (suite / probe.MARKER).write_text(json.dumps({"format": 1, "purpose": probe.PURPOSE,
        "kind": "suite", "nonce": NONCE, "root": str(suite)}), encoding="utf-8")
    root = suite / name
    root.mkdir()
    (root / probe.MARKER).write_text(json.dumps({"format": 1, "purpose": probe.PURPOSE,
        "kind": "case", "nonce": NONCE, "suiteRoot": str(suite), "caseId": "2" * 32,
        "root": str(root)}), encoding="utf-8")
    return root


class OwnershipTests(unittest.TestCase):
    def test_fixture_is_offline_pinned_and_reuses_only_its_owned_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            root = make_case(Path(temp) / "suite")
            app = SimpleNamespace(store=store, build_archive=build_archive)
            with patch.dict(os.environ, probe.isolated_environment(root), clear=True), \
                    patch("socket.getaddrinfo", side_effect=AssertionError("Fixture contacted the network")):
                data, record = probe.fixture(root, app)
                _, reopened = probe.fixture(root, app)
            self.assertEqual(record["profileId"], reopened["profileId"])
            self.assertEqual(len(data.all()), 1)
            self.assertEqual(game._record(Path(record["instancePath"]))["loader_version"], probe.NEOFORGE)
            self.assertEqual(data.get("mode"), "local")
            self.assertEqual(data.get("autoUpdate"), "0")
            self.assertEqual(data.get("steamAutoStart"), "0")
            self.assertFalse(Path(record["cachePath"]).exists())
            altered = dict(record, cachePath=str(Path(temp) / "foreign"))
            (root / "fixture.json").write_text(json.dumps(altered))
            with self.assertRaises(ValueError):
                probe.fixture(root, app)

    def test_fingerprint_inspection_is_offline_and_includes_normal_play_mods_and_options(self):
        with tempfile.TemporaryDirectory() as temp:
            root = make_case(Path(temp) / "suite")
            app = SimpleNamespace(store=store, build_archive=build_archive, game=game)
            with patch.dict(os.environ, probe.isolated_environment(root), clear=True):
                _, fixture = probe.fixture(root, app)
            instance = Path(fixture["instancePath"])
            mods = instance / "mods"
            mods.mkdir(exist_ok=True)
            (mods / "normal-default.jar").write_bytes(b"normal Play addon")
            (instance / "options.txt").write_text("graphicsMode:1\nrenderDistance:12\n")
            cache = Path(fixture["cachePath"])
            for version, metadata in ((probe.MINECRAFT, {"id": probe.MINECRAFT, "libraries": [],
                    "javaVersion": {"component": "java-runtime-delta"},
                    "downloads": {"client": {"sha1": "a" * 40}}}),
                    (probe.INSTALLED, {"id": probe.INSTALLED, "inheritsFrom": probe.MINECRAFT,
                                     "mainClass": "fixture.Main", "libraries": []})):
                descriptor = game._manifest_path(cache, version)
                descriptor.parent.mkdir(parents=True)
                descriptor.write_text(json.dumps(metadata))
            runtime = cache / "runtime" / "java-runtime-delta" / "windows-x64"
            runtime.mkdir(parents=True)
            (runtime / ".version").write_text("21.0.7")
            (runtime / "java-runtime-delta.sha1").write_text("bin/java.exe /#// " + "a" * 40 + " 1\n")
            (runtime / ".blockharbor-verified.json").write_text('{"manifest":"stale","files":{}}')
            game._remember_completed_loader(cache, probe.MINECRAFT, "neoforge", probe.NEOFORGE, probe.INSTALLED)

            def snapshot():
                return {path.relative_to(root).as_posix():
                        (path.stat().st_mode, path.stat().st_size, path.stat().st_mtime_ns,
                         probe.file_digest(path) if path.is_file() else None)
                        for path in root.rglob("*")}

            before = snapshot()
            with patch("socket.getaddrinfo", side_effect=AssertionError("Inspection contacted network")), \
                    patch.object(game, "install", side_effect=AssertionError("Inspection tried installation")), \
                    patch.object(game, "_missing_install_file", side_effect=AssertionError("Inspection tried to warm validation indexes")):
                first = probe.inspect_installed_fixture(root, app)
                second = probe.inspect_installed_fixture(root, app)
                self.assertEqual(first["content_fingerprint"], second["content_fingerprint"])
                self.assertEqual(snapshot(), before)
                (mods / "normal-default.jar").write_bytes(b"changed addon")
                before_changed = snapshot()
                changed = probe.inspect_installed_fixture(root, app)
                self.assertEqual(snapshot(), before_changed)
            self.assertNotEqual(first["content_fingerprint"], changed["content_fingerprint"])
            self.assertEqual(first["fixture"]["profileId"], fixture["profileId"])
            self.assertEqual(first["metrics"], {})
            self.assertFalse(first["details"]["validation_indexes_updated"])

    def test_marker_nonce_path_and_symlink_escape_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            suite = Path(temp) / "suite"
            root = make_case(suite)
            self.assertEqual(probe.owned_case(root, NONCE), (root, suite))
            with self.assertRaises(ValueError):
                probe.owned_case(root, "f" * 32)
            with self.assertRaises(ValueError):
                probe.inside(root, suite / "foreign.json")
            with self.assertRaises(ValueError):
                probe.write_json(root, root / probe.MARKER, {})
            foreign = Path(temp) / "foreign"
            foreign.mkdir()
            (foreign / "sentinel").write_text("untouched")
            try:
                (root / "linked").symlink_to(foreign, target_is_directory=True)
            except OSError:
                pass
            else:
                with self.assertRaises(ValueError):
                    probe.write_json(root, root / "linked" / "out.json", {})
            self.assertEqual((foreign / "sentinel").read_text(), "untouched")

    def test_environment_is_child_only_and_retains_windows_system_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = make_case(Path(temp) / "suite")
            with patch.dict(os.environ, {"SystemRoot": "C:\\Windows", "PATH": "C:\\Windows\\System32", "PYTHONPATH": "foreign"}):
                before = dict(os.environ)
                env = probe.isolated_environment(root)
                self.assertEqual(dict(os.environ), before)
                # Windows normalizes os.environ keys to uppercase; the child
                # receives the same case-insensitive system variable.
                self.assertEqual({key.upper(): value for key, value in env.items()}["SYSTEMROOT"], "C:\\Windows")
                self.assertEqual(env["PATH"], "C:\\Windows\\System32")
                self.assertNotIn("PYTHONPATH", env)
                for name in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
                    self.assertTrue(Path(env[name]).is_relative_to(root))
                self.assertNotEqual(root / "data", Path(env["LOCALAPPDATA"]) / "BlockHarbor")

    def test_receipt_is_read_only_and_detects_changed_packaged_code(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp)
            entries = []
            for name in ("main.py", "launcher/game.py", "launcher/version.py", "runtime/python.exe"):
                path = app / name
                path.parent.mkdir(parents=True, exist_ok=True)
                data = name.encode("ascii")
                path.write_bytes(data)
                entries.append({"Name": name, "Size": len(data), "Hash": hashlib.sha256(data).hexdigest()})
            (app / ".installed.json").write_text(json.dumps({"Package": "f" * 64, "Entries": entries}))
            self.assertEqual(probe.verify_app_directory(app)[1]["receiptFiles"], 4)
            before = set(app.rglob("*"))
            (app / "launcher/game.py").write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                probe.verify_app_directory(app)
            self.assertEqual(set(app.rglob("*")), before)

    def test_seed_cache_must_be_owned_completed_and_never_replace_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            suite = Path(temp) / "suite"
            seed, root = make_case(suite, "seed"), make_case(suite, "target")
            cache = seed / "data" / "game-cache"
            cache.mkdir(parents=True)
            (cache / "verified.jar").write_bytes(b"preserved input")
            (cache / ".blockharbor-download-part").write_bytes(b"unfinished")
            with self.assertRaises(ValueError):
                probe.copy_seed_cache(root, seed, NONCE)
            (seed / "install-phase.json").write_text(json.dumps({"status": "passed", "details": {"installed": probe.INSTALLED}}))
            result = probe.copy_seed_cache(root, seed, NONCE)
            self.assertEqual(result["files"], 1)
            copied = root / "data" / "game-cache"
            self.assertEqual((copied / "verified.jar").read_bytes(), b"preserved input")
            self.assertFalse((copied / ".blockharbor-download-part").exists())
            with self.assertRaises(ValueError):
                probe.copy_seed_cache(root, seed, NONCE)


class AccountingTests(unittest.TestCase):
    def test_recovery_time_uses_the_same_origin_as_preparation_and_spans(self):
        app = SimpleNamespace(game=game, preparation=preparation, lifecycle=lifecycle, modfiles=modfiles)
        clock, active = [100.0], []

        class Monitor:
            def __init__(self, **_kwargs):
                # Setup before the measured phase must not shift only one
                # timestamp origin and produce an underestimated recovery.
                clock[0] += 7.0

            def start(self):
                pass

            def join(self, **_kwargs):
                pass

        @contextlib.contextmanager
        def instrumentation(trace):
            active.append(trace)
            yield trace

        def install(*_args):
            trace = active[-1]
            with trace.span("download"):
                clock[0] += 2.0
                trace.fault_at = trace.now()
                clock[0] += 3.0
            return probe.INSTALLED

        with tempfile.TemporaryDirectory() as temp:
            root = make_case(Path(temp) / "suite")
            fixture = {"cachePath": str(root / "data" / "game-cache"),
                       "instancePath": str(root / "data" / "instances" / "fixture")}
            with patch.object(probe.time, "perf_counter", side_effect=lambda: clock[0]), \
                    patch.object(probe.threading, "Thread", Monitor), \
                    patch.object(probe.PreparationTrace, "install", instrumentation), \
                    patch.object(game, "install", side_effect=install), \
                    patch.object(game, "_missing_install_file", return_value=None), \
                    patch.object(game, "_completed_loader", return_value=True), \
                    patch.object(probe, "dependency_fingerprint", return_value={"sha256": "a" * 64}):
                result = probe.phase_run(root, app, fixture, "interrupt", 1024, nonce=NONCE)
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["metrics"]["preparation_ms"], 5000)
            self.assertEqual(result["metrics"]["fault_at_ms"], 2000)
            self.assertEqual(result["metrics"]["recovery_ms"], 3000)
            self.assertEqual(result["spans"], [{"phase": "download", "start_ms": 0, "end_ms": 5000, "ok": True}])

    def test_deadline_and_owned_stop_request_cancel_scope_and_fail_the_measurement(self):
        app = SimpleNamespace(game=game, preparation=preparation, lifecycle=lifecycle, modfiles=modfiles)
        with tempfile.TemporaryDirectory() as temp:
            suite = Path(temp) / "suite"
            for mode in ("timeout", "stop"):
                with self.subTest(mode=mode):
                    root = make_case(suite, mode)
                    data = {"cachePath": str(root / "data" / "game-cache"),
                            "instancePath": str(root / "data" / "instances" / "fixture")}
                    if mode == "stop":
                        (root / "stop.request").write_text(json.dumps({"nonce": NONCE}))

                    def wait_for_cancel(*_args):
                        while True:
                            lifecycle.wait(0.01)

                    with patch.object(game, "install", side_effect=wait_for_cancel):
                        result = probe.phase_run(root, app, data, "install", 1024,
                                                 timeout_seconds=0.15, nonce=NONCE)
                    self.assertEqual(result["status"], "failed")
                    self.assertEqual(result["details"]["outcome"], "cancelled")
                    self.assertTrue(result["details"]["timed_out" if mode == "timeout" else "stop_requested"])
                    self.assertIsNone(result["content_fingerprint"])

    def test_parallel_stage_intervals_are_merged_not_added(self):
        spans = [{"phase": "download", "start_ms": a, "end_ms": b}
                 for a, b in [(0, 10), (4, 16), (25, 29), (26, 27)]]
        self.assertEqual(probe.union_ms(spans, "download"), 20)
        self.assertEqual(probe.union_ms(spans, "verification"), 0)

    def test_dependency_fingerprint_ignores_local_java_ctime_and_order_but_not_hashes(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            descriptor = cache / "versions" / probe.MINECRAFT / (probe.MINECRAFT + ".json")
            descriptor.parent.mkdir(parents=True)
            descriptor.write_text(json.dumps({"id": probe.MINECRAFT, "javaVersion": {"component": "java-runtime-delta"},
                                             "downloads": {"client": {"sha1": "a" * 40}}}))
            runtime = cache / "runtime" / "java-runtime-delta" / "windows-x64"
            runtime.mkdir(parents=True)
            (runtime / ".version").write_text("21.0.7")
            record = runtime / "java-runtime-delta.sha1"
            record.write_text("b /#// " + "b" * 40 + " 1\na /#// " + "a" * 40 + " 2\n")
            app = SimpleNamespace(game=SimpleNamespace(
                _manifest_path=lambda _cache, _version: descriptor,
                _launch_metadata=lambda *_: {"mainClass": "fixture.Main", "libraries": [{"name": "x:y:1"}]}))
            before = probe.dependency_fingerprint(app, cache)["sha256"]
            record.write_text("a /#// " + "a" * 40 + " 500\nb /#// " + "b" * 40 + " 600\n")
            self.assertEqual(probe.dependency_fingerprint(app, cache)["sha256"], before)
            record.write_text("a /#// " + "c" * 40 + " 500\nb /#// " + "b" * 40 + " 600\n")
            self.assertNotEqual(probe.dependency_fingerprint(app, cache)["sha256"], before)


class TraceHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = b"real-payload-" * 2048
        cls.requests = []
        outer = cls

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                requested = self.headers.get("Range", "")
                outer.requests.append((self.path, requested))
                start = int(requested.removeprefix("bytes=").removesuffix("-")) if requested else 0
                if self.path == "/ignore-range":
                    start = 0
                self.send_response(206 if start else 200)
                self.send_header("ETag", '"stable"')
                self.send_header("Content-Length", str(len(outer.body) - start + (7 if self.path == "/short" else 0)))
                if start:
                    self.send_header("Content-Range", f"bytes {start}-{len(outer.body)-1}/{len(outer.body)}")
                self.end_headers()
                self.wfile.write(outer.body[start:])

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def trace(self, cache, fault=None):
        app = SimpleNamespace(game=game, preparation=preparation, lifecycle=lifecycle, modfiles=modfiles)
        return probe.PreparationTrace(app, cache, lifecycle.CancellationScope(), fault=fault, fault_after_bytes=1024)

    def test_partial_identity_range_and_count_survive_instrumentation(self):
        with tempfile.TemporaryDirectory() as temp:
            cache, url = Path(temp).resolve(), self.base + "/range"
            digest = hashlib.sha1(self.body).hexdigest()
            path = cache / "installer.part"
            path.write_bytes(self.body[:1024])
            path.with_suffix(".json").write_text(json.dumps({"format": 1, "url": url, "sha1": digest,
                "total": len(self.body), "validator": '"stable"', "validatorKind": "ETag", "source": url}))
            trace = self.trace(cache)
            with trace.install(), lifecycle.bind(trace.scope), preparation._PartialDownload(path, url, digest) as partial:
                preparation._receive(url, partial, 1024**2)
            self.assertEqual(path.read_bytes(), self.body)
            self.assertEqual(trace.body_bytes, len(self.body) - 1024)
            self.assertEqual(trace.network[0]["requested_resume_from_bytes"], 1024)
            self.assertIn(("/range", "bytes=1024-"), self.requests)
            self.assertIn("loader", trace.coverage)

    def test_requested_resume_offset_does_not_claim_server_accepted_range(self):
        with tempfile.TemporaryDirectory() as temp:
            cache, url = Path(temp).resolve(), self.base + "/ignore-range"
            digest = hashlib.sha1(self.body).hexdigest()
            path = cache / "installer.part"
            path.write_bytes(self.body[:1024])
            path.with_suffix(".json").write_text(json.dumps({"format": 1, "url": url, "sha1": digest,
                "total": len(self.body), "validator": '"stable"', "validatorKind": "ETag", "source": url}))
            trace = self.trace(cache)
            with trace.install(), lifecycle.bind(trace.scope), preparation._PartialDownload(path, url, digest) as partial:
                preparation._receive(url, partial, 1024**2)
            self.assertEqual(path.read_bytes(), self.body)
            self.assertEqual(trace.body_bytes, len(self.body))
            self.assertEqual(trace.network[0]["requested_resume_from_bytes"], 1024)
            self.assertNotIn("resumed_from_bytes", trace.network[0])
            self.assertIn(("/ignore-range", "bytes=1024-"), self.requests)

    def test_failed_http_body_is_counted_and_functions_are_restored(self):
        with tempfile.TemporaryDirectory() as temp:
            trace = self.trace(Path(temp))
            original = preparation._receive
            with trace.install(), lifecycle.bind(trace.scope):
                with self.assertRaises(preparation._Incomplete):
                    preparation._receive(self.base + "/short", io.BytesIO(), 1024**2)
            self.assertIs(preparation._receive, original)
            self.assertEqual(trace.body_bytes, len(self.body))
            self.assertFalse(trace.network[0]["ok"])

    def test_interruption_retries_normally_and_completed_files_do_not_redownload(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            trace = self.trace(cache, "interrupt")
            trace.complete.update({"earlier1": {}, "earlier2": {}})
            target = cache / "library.bin"
            digest = hashlib.sha1(self.body).hexdigest()
            with trace.install(), lifecycle.bind(trace.scope):
                downloader = preparation.Download(preparation.Progress(lambda _: None), cache=cache)
                try:
                    self.assertTrue(downloader(self.base + "/retry", target, sha1=digest))
                    calls = len(trace.network)
                    self.assertFalse(downloader(self.base + "/retry", target, sha1=digest))
                    self.assertEqual(len(trace.network), calls)
                finally:
                    downloader.close()
            self.assertEqual(target.read_bytes(), self.body)
            self.assertIsNotNone(trace.fault_at)
            self.assertEqual(trace.body_bytes, trace.network[0]["body_bytes"] + len(self.body))
            self.assertGreaterEqual(trace.network[0]["body_bytes"], 1024)
            self.assertLessEqual(trace.network[0]["body_bytes"], len(self.body))
            self.assertEqual([row["ok"] for row in trace.network], [False, True])
            check = probe.reuse_check({"library.bin": trace.complete["library.bin"]}, cache, trace, since_ms=trace.now())
            self.assertTrue(check["passed"])

    def test_controlled_cancellation_retains_received_byte_accounting(self):
        with tempfile.TemporaryDirectory() as temp:
            trace = self.trace(Path(temp), "cancel")
            trace.complete.update({"earlier1": {}, "earlier2": {}})
            trace.local.target = "library.bin"
            output = io.BytesIO()
            with trace.install(), lifecycle.bind(trace.scope):
                with self.assertRaises(lifecycle.OperationCancelled):
                    preparation._receive(self.base + "/cancel", output, 1024**2)
            self.assertTrue(trace.scope.event.is_set())
            self.assertEqual(trace.body_bytes, len(output.getvalue()))
            self.assertGreaterEqual(trace.body_bytes, 1024)
            self.assertFalse(trace.network[0]["ok"])


if __name__ == "__main__":
    unittest.main()
