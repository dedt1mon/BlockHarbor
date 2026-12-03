import csv
import tempfile
import unittest
from pathlib import Path

from tools import compare_legacy_frames as frames


class LegacyFrameEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def csv(self, name, values, pids=None):
        path = self.root / name
        with path.open("w", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(["ProcessID", "SwapChainAddress", "MsBetweenPresents"])
            for i, value in enumerate(values):
                writer.writerow([pids[i] if pids else "10", "0x1", value])
        return path

    def test_average_uses_elapsed_time_not_average_of_instantaneous_fps(self):
        result = frames.statistics([10, 30] * 100)
        self.assertEqual(50, result["averageFps"])
        self.assertAlmostEqual(1000 / 30, result["onePercentLowFps"])

    def test_long_stalls_are_retained_and_counted(self):
        result = frames.statistics([10] * 999 + [500])
        self.assertEqual(500, result["frameTimeMs"]["max"])
        self.assertEqual(1, result["stalls"][-1]["frames"])
        self.assertLess(result["averageFps"], 100)

    def test_csv_refuses_mixed_processes_without_filter(self):
        path = self.csv("mixed.csv", [16] * 240, ["10", "20"] * 120)
        with self.assertRaisesRegex(ValueError, "mixes"):
            frames.read_frames(path)
        values, source = frames.read_frames(path, process_id="10")
        self.assertEqual(120, len(values))
        self.assertEqual(["10"], source["processIds"])

    def test_nan_and_negative_samples_are_not_silently_dropped(self):
        for value in ("nan", "inf", -1):
            with self.subTest(value=value):
                path = self.csv("invalid.csv", [16] * 120 + [value])
                with self.assertRaisesRegex(ValueError, "Nonpositive/nonfinite"):
                    frames.read_frames(path)

    def test_native_capture_rejects_any_mixed_stream_even_with_filters(self):
        path = self.root / "native.csv"
        for changed in ("ThreadID", "API", "SwapChainAddress"):
            with self.subTest(changed=changed), path.open("w", newline="") as out:
                fields = ["ProcessID", "ThreadID", "SwapChainAddress", "API", "MonotonicNs", "MsBetweenPresents"]
                writer = csv.DictWriter(out, fieldnames=fields)
                writer.writeheader()
                first = dict(zip(fields, ["10", "11", "0x1", "GLX", "1000000", "0"]))
                first[changed] = {"ThreadID": "12", "API": "EGL", "SwapChainAddress": "0x2"}[changed]
                writer.writerow(first)
                for i in range(120):
                    writer.writerow(dict(zip(fields, ["10", "11", "0x1", "GLX", str(17000000 + i * 16000000), "16"])))
            with self.assertRaisesRegex(ValueError, "filtering cannot repair"):
                frames.read_frames(path, process_id="10", swap_chain="0x1")

    def test_native_capture_carries_single_render_thread_provenance(self):
        path = self.root / "native.csv"
        with path.open("w", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(["ProcessID", "ThreadID", "SwapChainAddress", "API", "MonotonicNs", "MsBetweenPresents"])
            writer.writerows([["10", "11", "0x1", "GLX", str(i * 16000000), 0 if i == 0 else 16] for i in range(121)])
        values, source = frames.read_frames(path)
        self.assertEqual(120, len(values))
        self.assertEqual([{"processId": "10", "threadId": "11", "api": "GLX", "surface": "0x1"}], source["nativeStreams"])

    def test_only_single_initial_zero_interval_may_be_omitted(self):
        path = self.csv("zero.csv", [0] + [16] * 120)
        values, source = frames.read_frames(path)
        self.assertEqual(1, source["initialZeroSamples"])
        self.csv("zero.csv", [16] * 120 + [0])
        with self.assertRaisesRegex(ValueError, "Nonpositive"):
            frames.read_frames(path)

    def test_mismatched_hardware_or_world_blocks_comparison(self):
        conditions = {side: {key: "same" for key in frames.CONDITIONS} for side in ("forge", "cleanroom")}
        conditions["cleanroom"]["gpu"] = "different"
        with self.assertRaisesRegex(ValueError, "gpu"):
            frames.compare(self.root / "no-file", self.root / "also-no-file", conditions)

    def test_comparison_carries_exact_csv_hashes_without_unlocking_gate(self):
        forge = self.csv("forge.csv", [20] * 1800)
        clean = self.csv("clean.csv", [15] * 2400)
        conditions = {side: {key: "same" for key in frames.CONDITIONS} for side in ("forge", "cleanroom")}
        result = frames.compare(forge, clean, conditions)
        self.assertFalse(result["releaseGateChanged"])
        self.assertEqual(64, len(result["forge"]["source"]["sha256"]))
        self.assertAlmostEqual(33.3333333333, result["delta"]["averageFpsPercent"])
        self.assertEqual(-25, result["delta"]["p99FrameTimePercent"])


if __name__ == "__main__":
    unittest.main()
