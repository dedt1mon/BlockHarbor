"""Regression fixtures for 1.12 Forge exit diagnostics and the R19 history."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from launcher import build_errors, error_report, file_exports
from launcher.store import Store


POLL = ("[13:28:46] [Realms Notification Availability checker #1/INFO]: Could not authorize you "
        "against Realms server: java.lang.RuntimeException: Failed to parse into SignedJWT: 0")
DISPATCH = "[13:30:53] [Netty Client IO #0/ERROR]: NetworkDispatcher exception"
RESET = "java.io.IOException: Удаленный хост принудительно разорвал существующее подключение"
STOPPING = "[13:31:07] [Client thread/INFO]: Stopping!"


class LegacyForgeExit(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root / "data")
        self.pid = self.store.create("1", "1.12", "forge")
        self.instance = self.store.folder(self.pid)
        self.logs = self.instance / "logs"
        self.logs.mkdir()
        self.started = time.time() - 1

    def save_exit(self, *lines, code=1, encoding="utf-8"):
        (self.logs / "latest.log").write_bytes("\n".join(lines).encode(encoding))
        return build_errors.record_exit(self.store, self.pid, code, self.started)

    def report(self):
        with patch.object(file_exports, "downloads_directory", return_value=self.root):
            result = error_report.save(self.store, self.pid)
        return json.loads((self.root / result["name"]).read_text("utf-8"))["errors"]

    def test_both_user_reports_separate_reset_and_unknown_exit_from_realms(self):
        self.assertFalse(self.save_exit(POLL))
        self.assertFalse(self.save_exit(POLL, DISPATCH, RESET, encoding="cp1251"))
        network, unknown = self.report()
        self.assertEqual(network["category"], "network-reset")
        self.assertIn(RESET, network["details"][-1])
        self.assertIn("не установлена", network["advice"])
        self.assertEqual(unknown["category"], "process-exit")
        self.assertIn("код 1", unknown["stage"])
        self.assertEqual(unknown["details"], ["Код завершения процесса: 1"])
        self.assertNotIn("SignedJWT", str([network, unknown]))
        self.assertNotIn("Realms", str(build_errors.history(self.store, self.pid)))

    def test_previous_r19_history_is_reinterpreted_only_at_read_time(self):
        original = []
        for i, lines in enumerate(((POLL,), (POLL, DISPATCH, RESET)), 1):
            evidence = "\n".join(f"logs/latest.log · {line}" for line in lines)
            original.append(evidence)
            with self.store.connection() as db:
                db.execute("INSERT INTO build_errors VALUES(?,?,?,?,?,?,?,?)", (
                    i, self.pid, 100, "crash", "old", "old", "Завершение Minecraft · код 1", evidence))
        events = self.report()
        self.assertEqual([e["category"] for e in events], ["network-reset", "process-exit"])
        history = build_errors.history(self.store, self.pid)
        self.assertEqual(len(history["groups"]), 2)
        for group, event in zip(history["groups"], events):
            self.assertEqual(group["title"], event["title"])
            self.assertEqual(group["events"][0]["evidence"].splitlines(), event["details"])
        with self.store.connection() as db:
            self.assertEqual([r["evidence"] for r in db.execute("SELECT evidence FROM build_errors ORDER BY id")], original)

    def test_zero_exit_does_not_record_normal_disconnect_or_local_profile_poll(self):
        self.assertFalse(self.save_exit(POLL, DISPATCH, RESET, STOPPING, code=0))
        self.assertEqual(build_errors.history(self.store, self.pid)["groups"], [])

    def test_stopping_is_context_and_does_not_silence_a_real_nonzero_exit(self):
        self.save_exit(POLL, DISPATCH, RESET, STOPPING)
        event, = self.report()
        self.assertEqual(event["category"], "network-reset")
        self.assertIn("код 1", event["stage"])
        self.assertIn("Stopping!", event["details"][-1])

    def test_other_dispatch_and_actual_realms_failures_keep_evidence(self):
        self.save_exit(POLL, DISPATCH, "java.lang.IllegalStateException: cannot decode")
        self.save_exit(POLL.replace("/INFO]", "/FATAL]"))
        fatal, dispatch = self.report()
        self.assertEqual([r["category"] for r in (fatal, dispatch)], ["crash", "crash"])
        self.assertIn("FATAL", fatal["details"][0])
        self.assertIn("cannot decode", dispatch["details"][-1])

    def test_crash_report_trumps_earlier_network_and_fml_noise(self):
        folder = self.instance / "crash-reports"
        folder.mkdir()
        (folder / "crash-2026-12-16_13.30.56-client.txt").write_text(
            "Description: ticking entity\nCaused by: java.lang.IllegalArgumentException: mod failure accessToken=secret\n",
            encoding="utf-8")
        self.save_exit(POLL, "java.net.ConnectException: unrelated", DISPATCH, RESET, STOPPING)
        event, = self.report()
        self.assertEqual(event["category"], "crash")
        self.assertIn("crash-reports/", event["details"][0])
        self.assertIn("mod failure", event["details"][0])
        self.assertNotIn("secret", str(event))

    def test_legacy_fml_and_debug_keep_real_cause_without_exposing_credentials(self):
        for name in ("fml-client-latest.log", "debug.log"):
            with self.subTest(name=name):
                fml = self.logs / name
                fml.write_text("[13:30:02] [Client thread/DEBUG] [FML/]: OutOfMemoryError: skipped\n"
                               "[13:31:03] [Client thread/ERROR] [FML/]: Missing mandatory dependencies: example "
                               "token=private\n", encoding="utf-8")
                self.assertTrue(self.save_exit(POLL, DISPATCH, RESET))
                event = self.report()[0]
                self.assertEqual(event["category"], "dependencies")
                self.assertIn(name, event["details"][0])
                self.assertNotIn("private", str(event))
                fml.unlink()

    def test_stale_and_redirected_fml_cannot_be_evidence(self):
        path = self.logs / "fml-client-latest.log"
        path.write_text("OutOfMemoryError: old run")
        os.utime(path, (1, 1))
        redirected = self.root / "external.log"
        redirected.write_text("java.lang.IllegalStateException: other instance")
        try:
            (self.logs / "debug.log").symlink_to(redirected)
        except OSError:
            pass
        self.save_exit(POLL)
        event, = self.report()
        self.assertEqual(event["category"], "process-exit")
        self.assertNotIn("other instance", str(event))
        self.assertNotIn("old run", str(event))

    def test_fml_records_requested_exit_code_and_unhandled_java_error(self):
        path = self.logs / "fml-client-latest.log"
        path.write_text("[13:31:04] [Client thread/INFO] [FML/]: Java has been asked to exit (code 1) by Mod.run().")
        self.save_exit(POLL)
        self.assertIn("Mod.run()", self.report()[0]["details"][-1])
        (self.logs / "launcher-stderr.log").write_text("java.lang.NullPointerException\n\tat example.Mod.run(Some.java:90)\n")
        self.save_exit(POLL, DISPATCH, RESET)
        event = self.report()[0]
        self.assertEqual(event["category"], "crash")
        self.assertIn("NullPointerException", event["details"][0])

    def test_fatal_java_error_trumps_a_transient_online_lookup(self):
        self.save_exit("java.net.ConnectException: timeout", POLL, "Caused by: java.lang.IllegalAccessError: mod failed")
        event, = self.report()
        self.assertEqual(event["category"], "crash")
        self.assertIn("mod failed", event["details"][0])
        self.assertNotIn("timeout", str(event))

    def test_unknown_report_keeps_filename_without_copying_arbitrary_contents(self):
        reports = self.instance / "crash-reports"
        reports.mkdir()
        crash = reports / "crash-2026-12-16_13.31.01-client.txt"
        crash.write_text("Description: interrupted shutdown\nprivate-text\n")
        self.save_exit(POLL, DISPATCH, RESET)
        event, = self.report()
        self.assertEqual(event["category"], "crash")
        self.assertEqual(event["details"], ["crash-reports/" + crash.name])
        self.assertNotIn("private-text", str(event))

    def native_log(self, pid, *, header_pid=None):
        log = self.instance / f"hs_err_pid{pid}.log"
        log.write_text(
            "#\n# A fatal error has been detected by the Java Runtime Environment:\n#\n"
            f"#  EXCEPTION_ACCESS_VIOLATION (0xc0000005) at pc=0x00112233, pid={header_pid or pid}, tid=537\n"
            "#\n# JRE version: Example\n# Problematic frame:\n# C  [driver.dll+0x3850]  privateText\n"
            "#\n# Command Line: --accessToken secretValue --username Nick\nEnvironment Variables:\n"
            "privateKey=unexported\n", encoding="utf-8")
        return log

    def test_owned_jvm_fatal_shows_only_signal_and_module(self):
        self.native_log(123)
        self.native_log(456)
        (self.logs / "latest.log").write_text(POLL + "\n" + DISPATCH + "\n" + RESET, encoding="utf-8")
        build_errors.record_exit(self.store, self.pid, 1, self.started, java_pid=123, slot=1)
        event, = self.report()
        self.assertIn("окно 2", event["stage"])
        self.assertEqual(event["category"], "jvm-fatal")
        self.assertEqual(event["details"], ["hs_err_pid123.log · EXCEPTION_ACCESS_VIOLATION · driver.dll"])
        for value in ("pid456", "privateText", "secretValue", "privateKey", "Nick", "0x00112233"):
            self.assertNotIn(value, str(event))

    def test_unowned_stale_or_untrusted_jvm_reports_cannot_be_attached(self):
        self.native_log(12)
        self.native_log(13, header_pid=12)
        stale = self.native_log(14)
        os.utime(stale, (1, 1))
        (self.instance / "hs_err_pid15.log").write_text("Caused by: private unrelated data pid=15")
        try:
            (self.instance / "hs_err_pid16.log").symlink_to(self.native_log(17, header_pid=16))
        except OSError:
            pass
        for pid in (None, -1, 0, "12", True, 13, 14, 15, 16):
            with self.subTest(pid=pid):
                build_errors.record_exit(self.store, self.pid, 1, self.started, java_pid=pid)
                self.assertEqual(self.report()[0]["category"], "process-exit")

    def test_process_observer_binds_exact_direct_java_pid_but_not_prism(self):
        from main import App
        from unittest.mock import Mock
        app = App(self.store.root)
        self.addCleanup(app.close)
        for attr in ("metrics", "coordinator", "play_activity"):
            self.enterContext(patch.object(app, attr))
        for prism in (False, True):
            with self.subTest(prism=prism):
                process = Mock(pid=321)
                process.poll.return_value = 1
                app._track_game(process, app.store.profile(self.pid), prism=prism)
                self.native_log(321)
                event = app.process_state()["gameExit"]
                self.assertEqual(event["code"], 1)
                self.assertEqual(self.report()[0]["category"], "process-exit" if prism else "jvm-fatal")
                self.assertEqual(app.process_state()["gameExit"]["id"], event["id"])
        self.assertEqual(len(self.report()), 2)
