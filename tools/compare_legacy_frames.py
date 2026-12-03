"""Compare captured frame intervals; never infer compatibility or unlock a release.

PresentMon documents MsBetweenPresents in milliseconds. Capture a single game
process/swap chain after warm-up. Keep every positive sample, including stalls.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

CONDITIONS = ("machine", "gpu", "gpuDriver", "worldSnapshotSha256", "settingsSha256",
              "route", "legacyModsSha256", "captureTool", "warmupSeconds")


def read_frames(path, column="MsBetweenPresents", *, process_id=None, swap_chain=None):
    path = Path(path)
    if path.stat().st_size > 256 * 1024 * 1024:
        raise ValueError("CSV exceeds 256 MiB")
    frames, processes, swaps, skipped = [], set(), set(), 0
    native_streams = set()
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        fields = reader.fieldnames or []
        if len(fields) != len(set(fields)) or column not in fields:
            raise ValueError("CSV needs unique headers and the requested millisecond column")
        if process_id is not None and "ProcessID" not in fields:
            raise ValueError("CSV has no ProcessID column")
        if swap_chain is not None and "SwapChainAddress" not in fields:
            raise ValueError("CSV has no SwapChainAddress column")
        native_probe = "API" in fields and "MonotonicNs" in fields
        if native_probe and not {"ThreadID", "ProcessID", "SwapChainAddress"}.issubset(fields):
            raise ValueError("Native probe capture must identify its render thread, process and surface")
        for index, row in enumerate(reader, 2):
            if None in row:
                raise ValueError(f"Malformed CSV row {index}")
            if native_probe:
                native_streams.add(tuple(row[k] for k in ("ProcessID", "ThreadID", "API", "SwapChainAddress")))
                if len(native_streams) > 1:
                    raise ValueError("Native probe capture mixes APIs, surfaces or render threads; filtering cannot repair its intervals")
            if process_id is not None and row["ProcessID"] != str(process_id):
                continue
            if swap_chain is not None and row["SwapChainAddress"] != swap_chain:
                continue
            if "ProcessID" in row:
                processes.add(row["ProcessID"])
            if "SwapChainAddress" in row:
                swaps.add(row["SwapChainAddress"])
            try:
                value = float(row[column])
            except (ValueError, TypeError):
                raise ValueError(f"Invalid interval at CSV row {index}; no samples were silently discarded") from None
            if value == 0 and not frames and skipped == 0:
                skipped += 1  # The first presentation may have no preceding frame.
                continue
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"Nonpositive/nonfinite interval at CSV row {index}")
            frames.append(value)
    if len(processes) > 1 or len(swaps) > 1:
        raise ValueError("Capture mixes game processes or swap chains; select one explicitly")
    if len(frames) < 120:
        raise ValueError("At least 120 valid frame intervals are required")
    return frames, {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    "columnMilliseconds": column, "processIds": sorted(processes),
                    "swapChains": sorted(swaps), "initialZeroSamples": skipped,
                    "nativeStreams": [dict(zip(("processId", "threadId", "api", "surface"), stream))
                                      for stream in sorted(native_streams)]}


def statistics(frames):
    ordered = sorted(frames)
    total = math.fsum(frames)
    tail = ordered[-max(1, math.ceil(len(frames) * .01)):]
    rank = lambda quantile: ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]
    return {"frames": len(frames), "durationSeconds": total / 1000,
            "averageFps": len(frames) * 1000 / total,
            "onePercentLowFps": 1000 / (math.fsum(tail) / len(tail)),
            "frameTimeMs": {"p50": rank(.5), "p95": rank(.95), "p99": rank(.99),
                            "p999": rank(.999), "max": max(frames)},
            "stalls": [{"aboveMs": threshold, "frames": sum(x > threshold for x in frames),
                         "perMinute": sum(x > threshold for x in frames) * 60000 / total}
                        for threshold in (1000 / 30, 50, 100)]}


def compare(forge_path, cleanroom_path, conditions, column="MsBetweenPresents", *, forge_pid=None,
            cleanroom_pid=None, forge_swap=None, cleanroom_swap=None):
    for name in ("forge", "cleanroom"):
        if not isinstance(conditions.get(name), dict):
            raise ValueError("Describe both Forge and Cleanroom capture conditions")
        missing = [key for key in CONDITIONS if conditions[name].get(key) in (None, "")]
        if missing:
            raise ValueError("Missing capture conditions: " + name + "/" + ", ".join(missing))
    differences = [key for key in CONDITIONS if conditions["forge"][key] != conditions["cleanroom"][key]]
    if differences:
        raise ValueError("Captures are not comparable: " + ", ".join(differences))
    forge, fsource = read_frames(forge_path, column, process_id=forge_pid, swap_chain=forge_swap)
    clean, csource = read_frames(cleanroom_path, column, process_id=cleanroom_pid, swap_chain=cleanroom_swap)
    fstat, cstat = statistics(forge), statistics(clean)
    if min(fstat["durationSeconds"], cstat["durationSeconds"]) < 30:
        raise ValueError("Each capture must contain at least 30 seconds after warm-up")
    if max(fstat["durationSeconds"], cstat["durationSeconds"]) / min(fstat["durationSeconds"], cstat["durationSeconds"]) > 1.1:
        raise ValueError("Capture durations differ by more than 10 percent")
    return {"format": "BlockHarborLegacyFrameComparison/1", "releaseGateChanged": False,
            "conditions": conditions, "conditionEvidence": "operator-declared; review against original snapshots",
            "method": {"averageFps": "1000 * intervals / sum(intervals_ms)",
                       "onePercentLowFps": "1000 / mean(slowest ceil(1% * intervals) intervals_ms)",
                       "percentiles": "nearest rank", "stallsDiscarded": False},
            "forge": {"source": fsource, **fstat}, "cleanroom": {"source": csource, **cstat},
            "delta": {"averageFpsPercent": (cstat["averageFps"] / fstat["averageFps"] - 1) * 100,
                      "p99FrameTimePercent": (cstat["frameTimeMs"]["p99"] / fstat["frameTimeMs"]["p99"] - 1) * 100},
            "scope": "Only these captures and the declared hardware/settings/mod versions. No global compatibility conclusion."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--forge", type=Path, required=True)
    parser.add_argument("--cleanroom", type=Path, required=True)
    parser.add_argument("--conditions", type=Path, required=True)
    parser.add_argument("--column", default="MsBetweenPresents")
    parser.add_argument("--forge-pid")
    parser.add_argument("--cleanroom-pid")
    parser.add_argument("--forge-swap")
    parser.add_argument("--cleanroom-swap")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.forge, args.cleanroom, json.loads(args.conditions.read_bytes()), args.column,
                     forge_pid=args.forge_pid, cleanroom_pid=args.cleanroom_pid,
                     forge_swap=args.forge_swap, cleanroom_swap=args.cleanroom_swap)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(result, out, ensure_ascii=False, indent=2)
        out.write("\n")
    print(json.dumps(result["delta"], indent=2))


if __name__ == "__main__":
    main()
