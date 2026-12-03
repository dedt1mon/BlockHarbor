"""Summarize isolated Windows measurements without inventing missing results.

This is report tooling, not launcher instrumentation.  Only successful samples
with an identical comparison key, method and confirmation can be compared.
Durations use milliseconds and transferred body sizes use bytes.  IQR uses
linear interpolation at positions (n - 1) * q (the inclusive/type-7 convention).
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import stat
import statistics

PURPOSE = "blockharbor-windows-performance-report"
KINDS = frozenset({"windows-exe-ui", "supplemental-backend"})
STATUSES = frozenset({"passed", "failed", "unavailable"})
CONFIRMATIONS = frozenset({"automatic", "human-confirmed", "none"})
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
METRIC = re.compile(r"[a-z][a-z0-9_]{0,94}_(?:ms|bytes)\Z")
# The first published UI probe emitted this one name with its unit in the
# middle. Preserve already collected observations by normalizing that exact
# legacy spelling in memory, without editing or relaxing validation of inputs.
METRIC_ALIASES = {"play_click_ms_from_process": "play_click_from_process_ms"}
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_SAMPLES = 1000


def _identifier(value, label, *, optional=False):
    if optional and value in (None, ""):
        return "unspecified"
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid {label}; use a bounded identifier")
    return value


def validate_sample(sample):
    """Return only the reporting fields; never copy arbitrary probe details."""
    if not isinstance(sample, dict) or type(sample.get("schema")) is not int or sample["schema"] != 1:
        raise ValueError("Sample must have integer schema 1")
    scenario = _identifier(sample.get("scenario"), "scenario")
    variant = sample.get("variant")
    if variant not in {"baseline", "candidate"}:
        raise ValueError("variant must be baseline or candidate")
    repetition = sample.get("repetition")
    if type(repetition) is not int or not 1 <= repetition <= 10:
        raise ValueError("repetition must be an integer from 1 to 10")
    status = sample.get("status")
    if status not in STATUSES:
        raise ValueError("Invalid sample status")
    kind = sample.get("measurement_kind")
    if kind not in KINDS:
        raise ValueError("Invalid measurement_kind")
    method = _identifier(sample.get("method"), "method", optional=True)
    confirmation = sample.get("confirmation", "none")
    if confirmation not in CONFIRMATIONS:
        raise ValueError("Invalid confirmation method")
    key = sample.get("comparison_key")
    if key is not None and (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", key)):
        raise ValueError("Invalid comparison_key")
    metrics = sample.get("metrics", {})
    if not isinstance(metrics, dict) or len(metrics) > 128:
        raise ValueError("metrics must be a bounded object")
    checked = {}
    for name, value in metrics.items():
        if not isinstance(name, str):
            raise ValueError("Metric names must end in _ms or _bytes")
        name = METRIC_ALIASES.get(name, name)
        if not METRIC.fullmatch(name):
            raise ValueError("Metric names must end in _ms or _bytes")
        if name in checked:
            raise ValueError("Conflicting legacy and canonical metric names")
        if value is not None:
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"Metric {name} must be finite, nonnegative, or null")
            if name.endswith("_bytes") and (type(value) is not int):
                raise ValueError(f"Metric {name} must count integer body bytes")
        checked[name] = value
    return {
        "schema": 1, "scenario": scenario, "variant": variant,
        "repetition": repetition, "status": status, "measurement_kind": kind,
        "method": method, "confirmation": confirmation,
        "comparison_key": key, "metrics": checked,
    }


def _quantile(ordered, fraction):
    index = (len(ordered) - 1) * fraction
    lower, upper = math.floor(index), math.ceil(index)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)


def _round(value):
    return round(value, 6)


def describe(values, *, include_total=False):
    """Null statistics represent absent observations, never zero duration."""
    values = list(values)
    if not values:
        return None
    ordered = sorted(values)
    q1, q3 = _quantile(ordered, .25), _quantile(ordered, .75)
    result = {
        "count": len(values), "median": _round(statistics.median(values)),
        "min": ordered[0], "max": ordered[-1], "q1": _round(q1),
        "q3": _round(q3), "iqr": _round(q3 - q1), "samples": values,
    }
    if include_total:
        result["total_over_valid_runs"] = sum(values)
    return result


def _series(rows, expected_runs, names):
    rows = sorted(rows, key=lambda row: row["repetition"])
    repetitions = [row["repetition"] for row in rows]
    if len(repetitions) != len(set(repetitions)):
        raise ValueError("Duplicate repetition within the same scenario, variant and method")
    successful = [row for row in rows if row["status"] == "passed"]
    keys = sorted({row["comparison_key"] for row in successful if row["comparison_key"] is not None})
    coherent = (bool(successful) and len(keys) == 1
                and all(row["comparison_key"] == keys[0] for row in successful))
    complete = (coherent and len(rows) == expected_runs and len(successful) == expected_runs
                and set(repetitions) == set(range(1, expected_runs + 1)))
    metrics = {}
    for name in names:
        present = [row["metrics"].get(name) for row in successful]
        present = [value for value in present if value is not None]
        metrics[name] = {
            "observed_count": len(present),
            "missing_in_successful_runs": len(successful) - len(present),
            # A mixed-machine/conditions series is not even a useful median.
            "statistics": describe(present, include_total=name.endswith("_bytes")) if coherent else None,
            "complete": complete and len(present) == expected_runs,
        }
    return {
        "attempts": len(rows), "passed": len(successful),
        "failed": sum(row["status"] == "failed" for row in rows),
        "unavailable": sum(row["status"] == "unavailable" for row in rows),
        "comparison_keys": keys, "coherent_conditions": coherent,
        "complete": complete, "metrics": metrics, "samples": rows,
    }


def _comparison(before, after, names, method, confirmation, expected_runs):
    reasons = []
    if not before["attempts"]:
        reasons.append("baseline_missing")
    if not after["attempts"]:
        reasons.append("candidate_missing")
    if not before["complete"] or not after["complete"]:
        reasons.append("expected_successful_repetitions_not_met")
    if (not before["coherent_conditions"] or not after["coherent_conditions"]
            or before["comparison_keys"] != after["comparison_keys"]):
        reasons.append("comparison_conditions_missing_or_different")
    if method == "unspecified":
        reasons.append("measurement_method_missing")
    if confirmation == "none":
        reasons.append("milestone_confirmation_missing")
    if expected_runs < 5:
        reasons.append("fewer_than_five_runs_exploratory_only")
    eligible = not reasons
    metrics = {}
    for name in names:
        baseline_metric, candidate_metric = before["metrics"][name], after["metrics"][name]
        metric_reasons = list(reasons)
        if not baseline_metric["complete"] or not candidate_metric["complete"]:
            metric_reasons.append("metric_missing_in_successful_repetition")
        if metric_reasons:
            metrics[name] = {"eligible": False, "reasons": list(dict.fromkeys(metric_reasons))}
            continue
        initial = baseline_metric["statistics"]["median"]
        final = candidate_metric["statistics"]["median"]
        paired = [new["metrics"][name] - old["metrics"][name]
                  for old, new in zip(before["samples"], after["samples"])]
        result = {
            "eligible": True, "unit": "ms" if name.endswith("_ms") else "bytes",
            "baseline_median": initial, "candidate_median": final,
            "median_change_after_minus_before": _round(final - initial),
            "paired_changes_after_minus_before": paired,
            "median_paired_change": _round(statistics.median(paired)),
        }
        if name.endswith("_ms"):
            result["time_reduction_percent"] = _round((initial - final) / initial * 100) if initial > 0 else None
        # Byte changes describe traffic. They are never labeled a time speedup.
        metrics[name] = result
    return {"eligible": eligible, "reasons": reasons, "metrics": metrics}


def build_report(samples, *, expected_runs=5, baseline_manifest=None):
    """Build a comparison from schema-1 samples; it performs no filesystem writes."""
    if type(expected_runs) is not int or not 1 <= expected_runs <= 10:
        raise ValueError("expected_runs must be an integer from 1 to 10")
    samples = list(samples)
    if len(samples) > MAX_SAMPLES:
        raise ValueError("Too many samples")
    groups = {}
    for raw in samples:
        row = validate_sample(raw)
        key = tuple(row[name] for name in ("scenario", "measurement_kind", "method", "confirmation"))
        groups.setdefault(key, []).append(row)
    results = []
    for (scenario, kind, method, confirmation), rows in sorted(groups.items()):
        names = sorted({name for row in rows for name in row["metrics"]})
        before = _series([row for row in rows if row["variant"] == "baseline"], expected_runs, names)
        after = _series([row for row in rows if row["variant"] == "candidate"], expected_runs, names)
        results.append({
            "scenario": scenario, "measurement_kind": kind, "method": method,
            "confirmation": confirmation, "baseline": before, "candidate": after,
            "comparison": _comparison(before, after, names, method, confirmation, expected_runs),
        })
    return {
        "schema": 1, "purpose": PURPOSE, "expected_runs": expected_runs,
        "baseline_manifest": baseline_manifest,
        "quantiles": "inclusive/type-7 linear interpolation at (n-1)*q",
        "difference_sign": "after minus before; negative duration change means faster",
        "measurement_limits": [
            "supplemental-backend never proves Windows EXE or Minecraft menu acceleration",
            "human-confirmed milestones are kept separate from automatic milestones",
            "network body bytes do not include TLS, transport headers or unrelated traffic",
            "failed, unavailable and missing observations never become zero",
            "identical comparison keys assert same host and conditions, not controlled internet speed",
            "fewer than five requested runs are exploratory and produce no speedup claim",
            "legacy UI metric play_click_ms_from_process is normalized in memory to play_click_from_process_ms; source samples are unchanged",
        ],
        "sample_count": len(samples), "groups": results,
    }


def _md(value):
    return html.escape(str(value), quote=False).replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`").replace("\n", " ").replace("\r", " ")


def _number(value):
    if value is None:
        return "—"
    return (f"{value:.3f}".rstrip("0").rstrip(".")).replace(".", ",")


def _cell(metric):
    stats = metric["statistics"]
    if stats is None:
        return "нет сопоставимых данных"
    return f"{_number(stats['median'])} [{_number(stats['min'])}–{_number(stats['max'])}]; IQR {_number(stats['iqr'])}; n={stats['count']}"


REASONS_RU = {
    "baseline_missing": "нет эталонных прогонов",
    "candidate_missing": "кандидат ещё не измерен",
    "expected_successful_repetitions_not_met": "нет полного одинакового набора успешных повторов",
    "comparison_conditions_missing_or_different": "ПК или условия не подтверждены как одинаковые",
    "measurement_method_missing": "не указан метод измерения",
    "milestone_confirmation_missing": "конечная точка не подтверждена",
    "fewer_than_five_runs_exploratory_only": "меньше пяти повторов: только пробный запуск",
    "metric_missing_in_successful_repetition": "метрика отсутствует в одном или нескольких повторах",
}


def render_markdown(report):
    lines = [
        "# Windows: измерения производительности BlockHarbor", "",
        f"Запрошено повторов на вариант и сценарий: **{report['expected_runs']}**. "
        "В таблицах указаны медиана [минимум–максимум], IQR и число наблюдений.", "",
        "Ускорение Windows подтверждается только сопоставимыми измерениями EXE. "
        "Дополнительные замеры backend и ручные отметки меню показаны отдельно. "
        "Разницу скорости внешних серверов этот отчёт не приписывает коду.", "",
    ]
    manifest = report.get("baseline_manifest")
    if isinstance(manifest, dict):
        lines.extend(["Эталонный lock-манифест: " + _md(manifest.get("file", "указан")) + ". "
                      + "SHA-256: " + _md(manifest.get("sha256", "не указан")) + ".", ""])
    if not report["groups"]:
        lines.extend(["**Измерений ещё нет. Ускорение Windows не подтверждено.**", ""])
    for group in report["groups"]:
        kind = "Windows EXE и интерфейс" if group["measurement_kind"] == "windows-exe-ui" else "Дополнительный backend-замер"
        confirmation = {"automatic": "автоматическое подтверждение", "human-confirmed": "ручное подтверждение", "none": "подтверждение отсутствует"}[group["confirmation"]]
        lines.extend([f"## {_md(group['scenario'])}", "", f"{kind}; {confirmation}. Метод: `{_md(group['method'])}`.", ""])
        for variant, title in (("baseline", "Эталон"), ("candidate", "Кандидат")):
            series = group[variant]
            lines.append(f"{title}: успешно {series['passed']}, ошибок {series['failed']}, недоступно {series['unavailable']}.")
        lines.append("")
        if not group["comparison"]["eligible"]:
            reasons = "; ".join(REASONS_RU[r] for r in group["comparison"]["reasons"])
            lines.extend([f"**Сравнение не подтверждено:** {reasons}.", ""])
        names = sorted(group["comparison"]["metrics"])
        if names:
            lines.extend(["| Метрика | До | После | Изменение |", "| --- | --- | --- | --- |"])
        for name in names:
            comparison = group["comparison"]["metrics"][name]
            if not comparison["eligible"]:
                change = "не подтверждено"
            elif name.endswith("_ms"):
                percent = comparison["time_reduction_percent"]
                change = ("нет относительного процента при нулевом исходном времени" if percent is None
                          else f"сокращение времени {_number(percent)}%" if percent >= 0
                          else f"увеличение времени {_number(-percent)}%")
            else:
                change = f"после − до: {_number(comparison['median_change_after_minus_before'])} байт"
            unit = "мс" if name.endswith("_ms") else "байт тела HTTP"
            lines.append(f"| `{name}` ({unit}) | {_cell(group['baseline']['metrics'][name])} | {_cell(group['candidate']['metrics'][name])} | {change} |")
        if names:
            lines.append("")
        for variant, title in (("baseline", "Эталон"), ("candidate", "Кандидат")):
            for name in names:
                stats = group[variant]["metrics"][name]["statistics"]
                if name.endswith("_bytes") and stats is not None:
                    lines.append(f"{title}, `{name}`: суммарно {_number(stats['total_over_valid_runs'])} байт за {stats['count']} успешных повторов.")
        lines.append("")
    lines.extend([
        "## Ограничения", "",
        "IQR рассчитан линейной интерполяцией квартилей. Отсутствующие метрики, "
        "неудачные и недоступные прогоны исключены из числовой статистики. "
        "Разные методы, ручные/автоматические отметки и разные условия не объединяются. "
        "Суммы байтов относятся к телам HTTP-ответов и не равны общему трафику адаптера.", "",
    ])
    return "\n".join(lines).rstrip() + "\n"


def _no_duplicates(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate JSON key")
        result[name] = value
    return result


def _not_constant(value):
    raise ValueError("Nonfinite JSON number: " + value)


def _plain_path(path, *, file=False):
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if not part.exists() and not part.is_symlink():
            continue
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Redirected report path is not allowed")
    if file and not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Report input must be a regular file")
    return path


def _read_json(path):
    path = _plain_path(path, file=True)
    if path.stat().st_size > MAX_JSON_BYTES:
        raise ValueError("Report JSON exceeds size limit")
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("Report JSON exceeds size limit")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_no_duplicates,
                      parse_constant=_not_constant), raw


def load_samples(directory):
    directory = _plain_path(directory)
    if not directory.is_dir():
        raise ValueError("Sample input must be a directory")
    files = []
    for root, dirs, names in os.walk(directory, followlinks=False):
        for name in dirs:
            _plain_path(Path(root) / name)
        for name in names:
            if name.lower().endswith(".json"):
                files.append(Path(root) / name)
                if len(files) > MAX_SAMPLES:
                    raise ValueError("Too many sample JSON files")
    return [_read_json(path)[0] for path in sorted(files)]


def write_report(report, directory):
    directory = _plain_path(directory)
    if directory.exists():
        if not directory.is_dir():
            raise ValueError("Report output must be a directory")
        children = {child.name for child in directory.iterdir()}
        if children:
            if not children.issubset({"comparison.json", "summary.md"}) or "comparison.json" not in children:
                raise ValueError("Refusing to overwrite unrelated report output")
            previous, _ = _read_json(directory / "comparison.json")
            if not isinstance(previous, dict) or previous.get("purpose") != PURPOSE:
                raise ValueError("Refusing to replace an unrelated comparison.json")
    else:
        directory.mkdir(parents=True)
    for name in ("comparison.json", "summary.md"):
        _plain_path(directory / name)
    (directory / "comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (directory / "summary.md").write_text(render_markdown(report), encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expected-runs", type=int, default=5, choices=range(1, 11))
    parser.add_argument("--baseline-manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        source, destination = args.input.absolute(), args.output.absolute()
        if destination == source or source in destination.parents:
            raise ValueError("Report output must be outside the sample input tree")
        baseline = None
        if args.baseline_manifest:
            manifest, raw = _read_json(args.baseline_manifest)
            if not isinstance(manifest, dict):
                raise ValueError("Baseline manifest must be a JSON object")
            baseline = {"file": args.baseline_manifest.name, "sha256": hashlib.sha256(raw).hexdigest()}
        report = build_report(load_samples(source), expected_runs=args.expected_runs, baseline_manifest=baseline)
        write_report(report, destination)
    except (OSError, ValueError, TypeError, OverflowError) as error:
        parser.exit(2, f"Report not written: {error}\n")
    print(f"Reported {report['sample_count']} samples in {len(report['groups'])} scenario/method groups.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
