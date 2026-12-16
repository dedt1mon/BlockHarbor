"""Mandatory evidence and provenance contracts for the selected config gate."""

import base64
import hashlib
from pathlib import Path
import tempfile
import unittest

from tools import smoke_execution_configs as smoke


class ExecutionConfigsSmokeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def report(self):
        return {"status": "passed", "runs": [{"exitCode": 0}, {"exitCode": 0}],
                "checks": [{"name": name, "status": "passed"} for name in smoke.CHECKS],
                "refusals": [{"case": case, "exitCode": 86, "receiptWritten": False, "consumerStarted": False}
                             for case in ("changed-seed", "duplicate-agent")]}

    def test_all_mandatory_events_and_two_runs_are_required(self):
        smoke._complete(self.report())
        for name in smoke.CHECKS:
            with self.subTest(name=name):
                report = self.report()
                report["checks"] = [row for row in report["checks"] if row["name"] != name]
                with self.assertRaisesRegex(ValueError, "mandatory evidence"):
                    smoke._complete(report)
        for count in (0, 1, 3):
            report = self.report()
            report["runs"] = [{} for _ in range(count)]
            with self.assertRaisesRegex(ValueError, "mandatory evidence"):
                smoke._complete(report)

    def test_skipped_or_duplicate_checks_are_not_success(self):
        for status in ("failed", "skipped", "not-run"):
            report = self.report()
            report["checks"][0]["status"] = status
            with self.assertRaises(ValueError):
                smoke._complete(report)
        report = self.report()
        report["checks"][-1] = report["checks"][0]
        with self.assertRaises(ValueError):
            smoke._complete(report)
        report = self.report()
        report["runs"][1]["exitCode"] = 1
        with self.assertRaises(ValueError):
            smoke._complete(report)

    def test_refusals_require_86_without_receipt_or_consumer(self):
        for key, value in (("exitCode", 0), ("receiptWritten", True), ("consumerStarted", True), ("case", "unrelated")):
            with self.subTest(key=key):
                report = self.report()
                report["refusals"][0][key] = value
                with self.assertRaisesRegex(ValueError, "refusal evidence"):
                    smoke._complete(report)

    def test_five_values_require_exact_types_and_names(self):
        self.assertTrue(smoke._matches_values(dict(smoke.VALUES), smoke.VALUES))
        for key, value in (("attributeAdvancedTooltipDebugInfo", 0), ("splitPacketMaxSizeLimitMb", 256.0),
                           ("logLegacyTagWarnings", "prod_short"), ("maxAdhocChannelLimit", 4097)):
            with self.subTest(key=key):
                self.assertFalse(smoke._matches_values({**smoke.VALUES, key: value}, smoke.VALUES))
        self.assertFalse(smoke._matches_values({**smoke.VALUES, "extra": True}, smoke.VALUES))

    def prepared(self):
        result = {name: self.root / name for name in ("loader", "consumer", "instance", "seed", "working", "receipt", "config")}
        result["consumer"].write_bytes(b"owned consumer fixture")
        result["seed"].write_bytes(smoke.SEED)
        result["working"].write_bytes(smoke.SEED)
        result["config"].write_bytes(smoke._descriptor(*(result[name] for name in ("loader", "consumer", "instance", "seed", "working", "receipt"))))
        return result

    def test_descriptor_has_exact_order_canonical_paths_and_bound_hashes(self):
        prepared = self.prepared()
        lines = prepared["config"].read_bytes().decode("ascii").splitlines()
        self.assertEqual(lines[0], "BlockHarborExecutionConfigs/1")
        self.assertEqual([line.split("=", 1)[0] for line in lines[1:]],
                         ["loader", "consumerJar", "consumerSHA", "instance", "seed", "seedSHA", "working", "receipt"])
        self.assertEqual(base64.b64decode(lines[5].split("=", 1)[1]).decode("utf-8"), str(prepared["seed"]))
        self.assertEqual(lines[3], "consumerSHA=" + hashlib.sha256(prepared["consumer"].read_bytes()).hexdigest())
        self.assertEqual(lines[6], "seedSHA=" + hashlib.sha256(smoke.SEED).hexdigest())
        self.assertTrue(prepared["config"].read_bytes().endswith(b"\n"))

    def test_initial_receipt_binds_descriptor_seed_consumer_but_not_mutable_output(self):
        prepared = self.prepared()
        initial = smoke._receipt(prepared)
        prepared["working"].write_bytes(b"legitimate later settings")
        self.assertEqual(smoke._receipt(prepared), initial)
        for key in ("config", "seed", "consumer"):
            with self.subTest(key=key):
                prior = prepared[key].read_bytes()
                prepared[key].write_bytes(prior + b"changed")
                self.assertNotEqual(smoke._receipt(prepared), initial)
                prepared[key].write_bytes(prior)

    def test_source_binding_includes_agent_caller_writeback_and_privacy(self):
        sources = smoke._source_hashes()
        for path in ("launcher/execution_configs.py", "launcher/execution_config_route.py", "launcher/execution_config_output.py",
                     "launcher/execution_lifecycle.py", "launcher/game.py", "launcher/run_snapshots.py", "launcher/run_manifest.py",
                     "launcher/run_materialize.py", "launcher/run_compare.py", "launcher/sessions.py", "main.py",
                     "launcher/game_runs.py", "launcher/skin_network.py"):
            self.assertEqual(sources[path], hashlib.sha256((smoke.ROOT / path).read_bytes()).hexdigest())
        self.assertTrue(any(path.endswith("ConfigBridge.java") for path in sources))
        self.assertTrue(any(path.endswith("ConfigProbe.java") for path in sources))


if __name__ == "__main__":
    unittest.main()
