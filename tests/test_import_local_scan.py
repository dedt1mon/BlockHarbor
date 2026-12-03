import subprocess
import os
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import patch

from launcher import lifecycle, local_scan


class LocalScanTests(unittest.TestCase):
    def run_windows(self, *, code=0, before=None, after=None, detected=False, run_error=None):
        policy = {"consent": 2, "enabled": True, "archivesDisabled": False, "signature": "test"}
        before = policy if before is None else before
        after = policy if after is None else after
        with (patch.object(local_scan, "os", SimpleNamespace(name="nt", environ=os.environ)),
              patch.object(local_scan, "_defender", return_value=Path("/trusted/MpCmdRun.exe")),
              patch.object(local_scan, "_preferences", side_effect=[before, after]) as preferences,
              patch.object(local_scan, "_detected", return_value=detected),
              patch.object(local_scan.lifecycle, "run", return_value=subprocess.CompletedProcess([], code), side_effect=run_error) as run):
            result = local_scan.scan(Path("/isolated/content"))
            return result, run, preferences

    def test_completed_local_scan_uses_non_remediation_mode_and_exact_clean_wording(self):
        result, run, policy = self.run_windows()
        self.assertEqual(result["status"], "clean")
        self.assertEqual(result["message"], "Угроз не обнаружено")
        self.assertFalse(result["blocked"])
        self.assertEqual(policy.call_count, 2)
        args = run.call_args.args[0]
        self.assertIn("-DisableRemediation", args)
        self.assertEqual(args[args.index("-ScanType") + 1], "3")
        self.assertNotIn("BLOCKHARBOR_CURSEFORGE_API_KEY", run.call_args.kwargs["env"])

    def test_no_cloud_consent_or_unknown_policy_never_runs_scanner(self):
        for consent in (0, 1, 3, None):
            with self.subTest(consent=consent):
                result, run, _ = self.run_windows(before={"consent": consent, "enabled": True, "archivesDisabled": False})
                self.assertEqual(result["status"], "not-performed")
                self.assertNotIn("Угроз не обнаружено", result["message"])
                run.assert_not_called()

    def test_disabled_defender_or_archive_scan_is_explicitly_unavailable(self):
        for policy in ({"consent": 2, "enabled": False, "archivesDisabled": False},
                       {"consent": 2, "enabled": True, "archivesDisabled": True}):
            result, run, _ = self.run_windows(before=policy)
            self.assertEqual(result["status"], "not-performed")
            run.assert_not_called()

    def test_detection_blocks_publication(self):
        with self.assertRaises(local_scan.ScanBlocked) as caught:
            self.run_windows(code=2, detected=True)
        self.assertEqual(caught.exception.result["status"], "threat")
        self.assertTrue(caught.exception.result["blocked"])

    def test_ambiguous_exit_two_is_blocked_without_falsely_claiming_a_virus(self):
        with self.assertRaises(local_scan.ScanBlocked) as caught:
            self.run_windows(code=2, detected=False)
        self.assertEqual(caught.exception.result["status"], "not-performed")
        self.assertTrue(caught.exception.result["blocked"])
        self.assertIn("угрозе или ошибке", str(caught.exception))

    def test_policy_change_during_scan_cannot_produce_clean_result(self):
        with self.assertRaises(local_scan.ScanBlocked):
            self.run_windows(after={"consent": 1, "enabled": True, "archivesDisabled": False})

    def test_scan_timeout_is_reported_and_not_silently_clean(self):
        result, _, _ = self.run_windows(run_error=subprocess.TimeoutExpired("scan", 600))
        self.assertEqual(result["status"], "not-performed")

    def test_cancellation_propagates_instead_of_allowing_installation(self):
        with self.assertRaises(lifecycle.OperationCancelled):
            self.run_windows(run_error=lifecycle.OperationCancelled("cancel"))

    def test_discovery_permission_failure_is_explicit_not_performed(self):
        with (patch.object(local_scan, "os", SimpleNamespace(name="nt", environ=os.environ)),
              patch.object(local_scan, "_defender", side_effect=PermissionError)):
            self.assertEqual(local_scan.scan(Path("/isolated/content"))["status"], "not-performed")

    def test_other_platform_never_invokes_a_windows_command(self):
        with patch.object(local_scan, "os", SimpleNamespace(name="posix", environ=os.environ)), patch.object(local_scan.lifecycle, "run") as run:
            self.assertEqual(local_scan.scan(Path("/isolated/content"))["status"], "not-performed")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
