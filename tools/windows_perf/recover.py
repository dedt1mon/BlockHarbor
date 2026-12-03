"""Recover existing benchmark reports offline without rerunning any measurement."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import zipfile

if __package__:
    from . import report, runner_support
else:
    # Embeddable CPython's ._pth does not include this script's directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import report
    import runner_support


PURPOSE = "blockharbor-benchmark-report-recovery"
MAX_TOTAL_INPUT = 64 * 1024 * 1024
META_NAMES = ("conditions.json", "baseline-lock.json", "variants.json")
REASON = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
TYPE = re.compile(r"[A-Za-z0-9._+`]{1,160}\Z")
ERROR_ID = re.compile(r"[A-Za-z0-9._,+:-]{1,160}\Z")
CATEGORY = re.compile(r"[A-Za-z]{1,64}\Z")
UI_SCENARIOS = frozenset({"startup-cold", "startup-warm", "play-installed", "play-first-prepare"})
UI_METRICS = frozenset({
    "process_create_return_ms", "window_visible_ms", "window_registered_ms", "home_observed_ms",
    "first_click_accepted_ms", "home_responsive_ms", "click_roundtrip_ms", "play_click_from_process_ms",
    "game_window_visible_after_play_ms", "minecraft_menu_ms", "compatibility_warning_observed_after_play_ms",
    "compatibility_continue_click_after_play_ms", "preparation_navigation_median_ms",
    "preparation_navigation_min_ms", "preparation_navigation_max_ms", "payload_verification_ms",
    "payload_extraction_ms", "data_read_ms", "window_creation_ms",
})


def _issue(code, error=None):
    value = {"code": code}
    if error is not None:
        value["exception_type"] = type(error).__name__
    return value


def _safe_token(value, pattern, fallback="unclassified"):
    return value if isinstance(value, str) and pattern.fullmatch(value) else fallback


def _integer(value, maximum):
    return value if type(value) is int and 0 <= value <= maximum else None


def sanitize_ui(sample):
    """Copy a fixed diagnostic schema, never exception text, commands or paths."""
    if not isinstance(sample, dict) or sample.get("measurement_kind") != "windows-exe-ui":
        return None
    value = {
        "scenario": sample.get("scenario") if sample.get("scenario") in UI_SCENARIOS else "unknown",
        "variant": sample.get("variant") if sample.get("variant") in {"baseline", "candidate"} else "unknown",
        "repetition": _integer(sample.get("repetition"), 10),
        "status": sample.get("status") if sample.get("status") in report.STATUSES else "invalid",
        "confirmation": sample.get("confirmation") if sample.get("confirmation") in report.CONFIRMATIONS else "none",
        "reasons": [], "metrics": {}, "cleanup": {}, "failure_diagnostic": None,
    }
    reasons = sample.get("reasons")
    if isinstance(reasons, list):
        value["reasons"] = [reason for reason in reasons[:32]
                            if isinstance(reason, str) and len(reason) <= 160 and REASON.fullmatch(reason)]
    metrics = sample.get("metrics")
    if isinstance(metrics, dict):
        conflict = "play_click_ms_from_process" in metrics and "play_click_from_process_ms" in metrics
        for name, measurement in metrics.items():
            name = report.METRIC_ALIASES.get(name, name)
            if name not in UI_METRICS or (conflict and name == "play_click_from_process_ms"):
                continue
            if measurement is None or (type(measurement) in (int, float)
                    and math.isfinite(measurement) and measurement >= 0):
                value["metrics"][name] = measurement
        if conflict:
            value["metric_issue"] = "legacy-canonical-conflict"
    cleanup = sample.get("cleanup")
    if isinstance(cleanup, dict):
        value["cleanup"] = {
            "graceful": cleanup.get("graceful") if type(cleanup.get("graceful")) is bool else None,
            "remaining_owned_processes": _integer(cleanup.get("remaining_owned_processes"), 100000),
        }
    error = sample.get("failure_diagnostic")
    if isinstance(error, dict):
        value["failure_diagnostic"] = {
            "exception_type": _safe_token(error.get("exception_type"), TYPE),
            "error_id": _safe_token(error.get("error_id"), ERROR_ID),
            "category": _safe_token(error.get("category"), CATEGORY, "NotSpecified"),
            "script_line": _integer(error.get("script_line"), 1000000),
        }
    return value


def _sample_files(suite):
    source = runner_support.inside(suite, suite / "samples")
    if not source.is_dir():
        return []
    files = []
    for current, directories, names in os.walk(source, followlinks=False):
        for name in directories:
            runner_support.inside(source, Path(current) / name)
        for name in names:
            path = runner_support.inside(source, Path(current) / name)
            if name.lower().endswith(".json"):
                runner_support.ordinary_path(path, file=True)
                files.append(path)
                if len(files) > report.MAX_SAMPLES:
                    raise ValueError("Too many source samples for recovery")
    return sorted(files)


def _coverage(ui, expected_runs):
    output = {}
    for scenario in ("startup-cold", "startup-warm", "play-installed"):
        rows = [row for row in ui if row["scenario"] == scenario and row["variant"] == "baseline"]
        metric = "minecraft_menu_ms" if scenario == "play-installed" else "home_responsive_ms"
        confirmation = "human-confirmed" if scenario == "play-installed" else "automatic"
        confirmed = [row for row in rows if row["status"] == "passed"
                     and row["confirmation"] == confirmation and row["metrics"].get(metric) is not None]
        repetitions = {row["repetition"] for row in confirmed if row["repetition"] is not None}
        output[scenario] = {"attempts": len(rows), "successful_confirmed_repetitions": len(repetitions),
                            "expected_repetitions": expected_runs,
                            "status": "not-measured" if not rows else "incomplete"
                            if repetitions != set(range(1, expected_runs + 1)) else "observations-available"}
    return output


def recover(suite_root, nonce, output):
    suite = runner_support.owned_root(suite_root, nonce, kind="suite")
    output = runner_support.inside(suite, output)
    relative = output.relative_to(suite)
    if len(relative.parts) < 2 or not re.fullmatch(r"recovery-[0-9a-f]{32}", relative.parts[0]):
        raise ValueError("Recovery output must be inside a fresh recovery-<32 hex> directory")
    if output.exists():
        raise ValueError("Recovery output must be new; existing results are never overwritten")
    # Refuse redirected source/metadata paths before making any new output.
    files = _sample_files(suite)
    metadata_paths = {name: runner_support.inside(suite, suite / name) for name in META_NAMES}
    output.mkdir(parents=True)
    diagnostics = {"schema": 1, "purpose": PURPOSE, "recovery_status": "diagnostics-only",
                   "new_measurements": False, "source_samples_modified": False,
                   "windows_acceleration": "unconfirmed", "source_sample_files": len(files),
                   "parsed_samples": 0, "input_issues": [], "summary_issue": None,
                   "ui_samples": [], "source_sample_sha256": [],
                   "notes": ["Only existing observations are summarized; no installation or measurement was run.",
                             "Missing Windows UI, warm-start and Minecraft-menu measurements remain unknown.",
                             "Exception messages, paths, commands and arbitrary sample details are excluded."]}
    samples, metadata = [], {}
    total = 0
    for ordinal, path in enumerate(files, 1):
        try:
            total += path.stat().st_size
            if total > MAX_TOTAL_INPUT:
                raise ValueError("Source sample collection exceeds recovery size limit")
            value, raw = report._read_json(path)
            samples.append(value)
            diagnostics["source_sample_sha256"].append({"ordinal": ordinal, "sha256": hashlib.sha256(raw).hexdigest()})
            safe = sanitize_ui(value)
            if safe is not None:
                diagnostics["ui_samples"].append(safe)
        except (OSError, ValueError, TypeError, OverflowError) as error:
            diagnostics["input_issues"].append(dict(_issue("sample-unreadable", error), ordinal=ordinal))
    diagnostics["parsed_samples"] = len(samples)
    for name, path in metadata_paths.items():
        if not path.exists():
            diagnostics["input_issues"].append({"code": "metadata-missing", "metadata": name})
            continue
        try:
            value, raw = report._read_json(path)
            metadata[name] = (value, raw)
        except (OSError, ValueError, TypeError, OverflowError) as error:
            diagnostics["input_issues"].append(dict(_issue("metadata-unreadable", error), metadata=name))
    expected = metadata.get("conditions.json", ({}, b""))[0]
    expected = expected.get("requestedRuns") if isinstance(expected, dict) else None
    expected = expected if type(expected) is int and 1 <= expected <= 10 else 5
    diagnostics["expected_runs"] = expected
    diagnostics["windows_baseline_coverage"] = _coverage(diagnostics["ui_samples"], expected)
    report_files = []
    try:
        if any(issue["code"] in {"sample-unreadable", "metadata-unreadable"} for issue in diagnostics["input_issues"]):
            raise ValueError("At least one input JSON could not be read; no partial statistical report was substituted")
        baseline = None
        if "baseline-lock.json" in metadata:
            value, raw = metadata["baseline-lock.json"]
            if not isinstance(value, dict):
                raise ValueError("Baseline manifest must be an object")
            baseline = {"file": "baseline-lock.json", "sha256": hashlib.sha256(raw).hexdigest()}
        result = report.build_report(samples, expected_runs=expected, baseline_manifest=baseline)
        report.write_report(result, output / "report")
        report_files = ["report/summary.md", "report/comparison.json"]
        diagnostics["recovery_status"] = "recovered"
    except (OSError, ValueError, TypeError, OverflowError) as error:
        diagnostics["summary_issue"] = _issue("summary-not-recovered", error)
        message = str(error).replace("\r", " ").replace("\n", " ")[:500]
        print("Report recovery incomplete: " + type(error).__name__ + ": " + message, file=sys.stderr)
    diagnostic_path = output / "diagnostics.json"
    diagnostic_path.write_text(json.dumps(diagnostics, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    archive = output / "reports-to-share.zip"
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as packed:
        for name in [*report_files, "diagnostics.json"]:
            packed.writestr(name, runner_support.ordinary_path(output / name, file=True).read_bytes())
        for name, (_value, raw) in metadata.items():
            packed.writestr(name, raw)
    return {"status": diagnostics["recovery_status"], "archive": str(archive),
            "diagnostics": str(diagnostic_path), "new_measurements": False,
            "source_samples_modified": False, "windows_acceleration": "unconfirmed"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite-root", type=Path, required=True)
    parser.add_argument("--nonce", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = recover(args.suite_root, args.nonce, args.output)
    except (OSError, ValueError, TypeError, OverflowError) as error:
        parser.exit(2, "Recovery not started: " + type(error).__name__ + ": " + str(error)[:500] + "\n")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["status"] == "recovered" else 1


if __name__ == "__main__":
    raise SystemExit(main())
