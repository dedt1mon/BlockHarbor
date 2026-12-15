"""Report/inventory refusal contracts; controlled inputs are not game evidence."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from tools import verify_tcp_world_launch as verifier


class TcpWorldLaunchVerifierTests(unittest.TestCase):
    def inventory(self):
        selected = [{"path": "versions/1.21.1/1.21.1.jar", "kind": "client", "size": 4,
                     "sha256": "a" * 64, "sha512": "b" * 128},
                    {"path": "assets/log_configs/client-1.12.xml", "kind": "logging-config", "size": 3,
                     "sha256": "c" * 64, "sha512": "d" * 128}]
        bundle = {"size": 5, "sha256": "e" * 64, "sha512": "f" * 128}
        rows = [{"path": "c/0000.jar", "sourcePath": selected[0]["path"], "kind": "client",
                 **{key: selected[0][key] for key in ("size", "sha256", "sha512")}},
                {"path": "log.xml", "sourcePath": selected[1]["path"], "kind": "logging-config",
                 **{key: selected[1][key] for key in ("size", "sha256", "sha512")}},
                {"path": verifier.launch.METADATA, "sourcePath": verifier.launch.METADATA, "kind": "version-metadata",
                 **{key: verifier.METADATA[key] for key in ("size", "sha256", "sha512")}},
                {"path": verifier.launch.AGENT, "sourcePath": verifier.launch.AGENT_SOURCE, "kind": "tcp-world-agent", **bundle},
                {"path": verifier.launch.CONFIG, "sourcePath": "generated/tcp-world.txt", "kind": "tcp-world-descriptor",
                 "size": 1024, "sha256": "1" * 64, "sha512": "2" * 128}]
        return sorted(rows, key=lambda row: row["path"]), selected, bundle

    def test_retained_inventory_must_preserve_exact_official_and_agent_bytes(self):
        rows, selected, bundle = self.inventory()
        verifier._inventory(rows, selected, bundle)
        for kind in ("client", "logging-config", "version-metadata", "tcp-world-agent"):
            changed = copy.deepcopy(rows)
            next(row for row in changed if row["kind"] == kind)["sha256"] = "0" * 64
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                verifier._inventory(changed, selected, bundle)

    def test_added_deleted_reordered_or_unbound_descriptor_rows_are_refused(self):
        rows, selected, bundle = self.inventory()
        changed = copy.deepcopy(rows)
        next(row for row in changed if row["kind"] == "tcp-world-descriptor")["sourcePath"] = "external/descriptor"
        for value in (rows[:-1], rows + [rows[0]], list(reversed(rows)), changed):
            with self.subTest(value=value), self.assertRaises(ValueError):
                verifier._inventory(value, selected, bundle)

    def test_completed_reader_rejects_duplicate_members_and_unsupported_format(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())); path = root / "report.json"
        for value in ('{"status":"failed","status":"passed"}', json.dumps({"format": verifier.FORMAT, "status": "passed"})):
            path.write_text(value, encoding="utf-8")
            with self.assertRaises(ValueError):
                verifier.read_report(path)


if __name__ == "__main__":
    unittest.main()
