"""Evidence rules for the opt-in Windows performance report."""

import copy
import json
import math
from pathlib import Path
import tempfile
import unittest

from tools.windows_perf.report import build_report, load_samples, main, render_markdown, write_report


def sample(variant="baseline", repetition=1, **changes):
    row = {
        "schema": 1, "scenario": "startup-clean", "variant": variant,
        "repetition": repetition, "status": "passed", "measurement_kind": "windows-exe-ui",
        "comparison_key": "same-host-same-conditions", "method": "physical-click-observed-v1",
        "confirmation": "automatic", "metrics": {"home_interactive_ms": 100 + repetition,
                                                     "download_body_bytes": 1000 + repetition},
        "details": {"private": "Do not copy arbitrary details into reports"},
    }
    row.update(changes)
    return row


def paired():
    rows = []
    for repetition in range(1, 6):
        before = sample(repetition=repetition)
        after = sample("candidate", repetition)
        after["metrics"] = {"home_interactive_ms": 50 + repetition, "download_body_bytes": 800 + repetition}
        rows.extend((before, after))
    return rows


class WindowsPerformanceReportTests(unittest.TestCase):
    def test_five_matched_runs_preserve_raw_samples_and_exact_statistical_meaning(self):
        report = build_report(paired())
        group = report["groups"][0]
        self.assertTrue(group["comparison"]["eligible"])
        metric = group["baseline"]["metrics"]["home_interactive_ms"]
        self.assertEqual(metric["statistics"], {
            "count": 5, "median": 103, "min": 101, "max": 105,
            "q1": 102, "q3": 104, "iqr": 2, "samples": [101, 102, 103, 104, 105],
        })
        delta = group["comparison"]["metrics"]["home_interactive_ms"]
        self.assertEqual(delta["median_paired_change"], -50)
        self.assertEqual(delta["paired_changes_after_minus_before"], [-50] * 5)
        self.assertAlmostEqual(delta["time_reduction_percent"], 48.543689, places=6)
        traffic = group["comparison"]["metrics"]["download_body_bytes"]
        self.assertNotIn("time_reduction_percent", traffic)
        self.assertEqual(traffic["median_change_after_minus_before"], -200)
        self.assertEqual(group["baseline"]["metrics"]["download_body_bytes"]["statistics"]["total_over_valid_runs"], 5015)
        self.assertNotIn("details", group["baseline"]["samples"][0])

    def test_missing_candidate_is_unconfirmed_even_with_complete_baseline(self):
        report = build_report([sample(repetition=i) for i in range(1, 6)])
        comparison = report["groups"][0]["comparison"]
        self.assertFalse(comparison["eligible"])
        self.assertIn("candidate_missing", comparison["reasons"])
        text = render_markdown(report)
        self.assertIn("кандидат ещё не измерен", text)
        self.assertNotIn("сокращение времени", text)

    def test_failed_and_unavailable_runs_never_enter_numeric_statistics(self):
        rows = paired()
        rows[1]["status"] = "failed"
        rows[1]["metrics"]["home_interactive_ms"] = 0
        rows[3]["status"] = "unavailable"
        rows[3]["metrics"]["home_interactive_ms"] = 0
        group = build_report(rows)["groups"][0]
        series = group["candidate"]
        self.assertEqual((series["passed"], series["failed"], series["unavailable"]), (3, 1, 1))
        self.assertEqual(series["metrics"]["home_interactive_ms"]["statistics"]["samples"], [53, 54, 55])
        self.assertFalse(group["comparison"]["eligible"])
        self.assertNotIn("time_reduction_percent", group["comparison"]["metrics"]["home_interactive_ms"])

    def test_null_and_absent_metrics_do_not_become_zero_or_complete_comparisons(self):
        rows = paired()
        rows[1]["metrics"]["home_interactive_ms"] = None
        del rows[3]["metrics"]["home_interactive_ms"]
        group = build_report(rows)["groups"][0]
        metric = group["candidate"]["metrics"]["home_interactive_ms"]
        self.assertEqual(metric["observed_count"], 3)
        self.assertEqual(metric["missing_in_successful_runs"], 2)
        self.assertEqual(metric["statistics"]["median"], 54)
        comparison = group["comparison"]["metrics"]["home_interactive_ms"]
        self.assertFalse(comparison["eligible"])
        self.assertIn("metric_missing_in_successful_repetition", comparison["reasons"])
        self.assertTrue(group["comparison"]["metrics"]["download_body_bytes"]["eligible"])

    def test_different_hosts_and_mixed_conditions_cannot_produce_a_gain(self):
        rows = paired()
        for row in rows:
            if row["variant"] == "candidate":
                row["comparison_key"] = "different-host"
        group = build_report(rows)["groups"][0]
        self.assertFalse(group["comparison"]["eligible"])
        self.assertIn("comparison_conditions_missing_or_different", group["comparison"]["reasons"])
        rows[3]["comparison_key"] = "third-host"
        mixed = build_report(rows)["groups"][0]["candidate"]
        self.assertFalse(mixed["coherent_conditions"])
        self.assertIsNone(mixed["metrics"]["home_interactive_ms"]["statistics"])

    def test_kinds_methods_and_human_confirmation_remain_separate(self):
        rows = paired()
        supplemental = copy.deepcopy(rows)
        for row in supplemental:
            row["measurement_kind"] = "supplemental-backend"
        human = copy.deepcopy(rows)
        for row in human:
            row["confirmation"] = "human-confirmed"
        different = copy.deepcopy(rows)
        for row in different:
            row["method"] = "different-automatic-method"
        report = build_report(rows + supplemental + human + different)
        self.assertEqual(len(report["groups"]), 4)
        self.assertTrue(all(group["baseline"]["passed"] == 5 for group in report["groups"]))
        text = render_markdown(report)
        self.assertIn("Дополнительный backend-замер", text)
        self.assertIn("ручное подтверждение", text)

    def test_missing_method_confirmation_or_key_cannot_claim_acceleration(self):
        for field in ("method", "comparison_key", "confirmation"):
            with self.subTest(field=field):
                rows = paired()
                for row in rows:
                    del row[field]
                comparison = build_report(rows)["groups"][0]["comparison"]
                self.assertFalse(comparison["eligible"])

    def test_exact_repetition_set_and_duplicates_are_enforced(self):
        rows = paired()
        rows[-1]["repetition"] = 6
        self.assertFalse(build_report(rows)["groups"][0]["comparison"]["eligible"])
        rows[-1]["repetition"] = 4
        with self.assertRaisesRegex(ValueError, "Duplicate repetition"):
            build_report(rows)
        self.assertFalse(build_report([sample(), sample("candidate")], expected_runs=1)["groups"][0]["comparison"]["eligible"])

    def test_zero_baseline_duration_has_no_infinite_percentage(self):
        rows = paired()
        for row in rows:
            row["metrics"]["home_interactive_ms"] = 0
        comparison = build_report(rows)["groups"][0]["comparison"]["metrics"]["home_interactive_ms"]
        self.assertTrue(comparison["eligible"])
        self.assertIsNone(comparison["time_reduction_percent"])

    def test_invalid_numeric_values_and_schema_are_rejected(self):
        for value in (True, -1, float("nan"), float("inf"), "12"):
            with self.subTest(value=value):
                row = sample(metrics={"elapsed_ms": value})
                with self.assertRaises(ValueError):
                    build_report([row])
        for changes in ({"schema": True}, {"repetition": True}, {"repetition": 0},
                        {"metrics": {"elapsed_seconds": 1}}, {"metrics": {"download_bytes": 1.5}},
                        {"method": "<script>"}, {"variant": "unknown"}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    build_report([sample(**changes)])

    def test_cli_writes_reproducible_report_and_manifest_reference_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "samples"
            source.mkdir()
            for index, row in enumerate(paired()):
                (source / f"{index}.json").write_text(json.dumps(row), encoding="utf-8")
            manifest = root / "baseline-lock.json"
            manifest.write_text('{"version":"2.7.0","arbitraryPrivateField":"not exported"}', encoding="utf-8")
            output = root / "report"
            command = ["--input", str(source), "--output", str(output), "--baseline-manifest", str(manifest)]
            self.assertEqual(main(command), 0)
            first = (output / "comparison.json").read_bytes()
            self.assertEqual(main(command), 0)
            self.assertEqual((output / "comparison.json").read_bytes(), first)
            report = json.loads(first)
            self.assertEqual(report["sample_count"], 10)
            self.assertEqual(report["baseline_manifest"]["file"], "baseline-lock.json")
            self.assertEqual(len(report["baseline_manifest"]["sha256"]), 64)
            self.assertNotIn("not exported", first.decode())

    def test_reader_and_writer_refuse_redirects_foreign_output_and_ambiguous_json(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, output = root / "samples", root / "foreign"
            source.mkdir()
            output.mkdir()
            (output / "summary.md").write_text("user document", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unrelated"):
                write_report(build_report([]), output)
            self.assertEqual((output / "summary.md").read_text(), "user document")
            path = source / "duplicate.json"
            path.write_text('{"schema":1,"schema":2}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
                load_samples(source)
            path.unlink()
            target = root / "real.json"
            target.write_text(json.dumps(sample()), encoding="utf-8")
            try:
                path.symlink_to(target)
            except OSError:
                return  # Windows without the symlink privilege still checks the other cases.
            with self.assertRaisesRegex(ValueError, "Redirected"):
                load_samples(source)

    def test_empty_report_is_explicitly_unconfirmed_and_markdown_escapes_manifest(self):
        report = build_report([], baseline_manifest={"file": "<img>|name", "sha256": "`sample`"})
        text = render_markdown(report)
        self.assertIn("Ускорение Windows не подтверждено", text)
        self.assertNotIn("<img>", text)
        self.assertIn("&lt;img&gt;\\|name", text)


if __name__ == "__main__":
    unittest.main()
