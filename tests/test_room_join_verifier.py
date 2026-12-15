"""Pure audit of the owned M4 report: finite scope, evidence and source bytes."""
import copy
import unittest
from unittest.mock import patch

from tools import verify_room_join as verifier
from tools.fixtures import room_join as fixture


def report():
    value = {"format": verifier.FORMAT, "scope": {**fixture.SCOPE, "nativeWindowsFilePolicy": False},
             "status": "PASS", "checks": [{"name": name, "status": "PASS"} for name in verifier.CHECKS],
             "evidence": {name: dict(expected) for name, (_case, _method, expected) in zip(verifier.CHECKS, verifier.CASES)},
             "sources": verifier._source_hashes()}
    value["evidence"][verifier.CHECKS[0]]["processes"] = [{"pid": 101, "birth": "test-1"}, {"pid": 102, "birth": "test-2"}]
    value["evidence"][verifier.CHECKS[1]]["phase"] = "revoked"
    return value


class RoomJoinVerifierTests(unittest.TestCase):
    def test_completed_reader_is_pure_and_preserves_input(self):
        value = report()
        original = copy.deepcopy(value)
        with patch.object(verifier, "verify", side_effect=AssertionError("Audit cannot run scenarios")):
            self.assertIs(verifier._completed(value), value)
        self.assertEqual(value, original)

    def test_scope_and_failed_or_incomplete_evidence_cannot_be_promoted(self):
        changes = [lambda v: v.update(status="FAIL"), lambda v: v.update(extra=True),
            lambda v: v["scope"].update(liveGameAcceptance="PASS"),
            lambda v: v["scope"].update(actualJavaAdapter=True),
            lambda v: v["checks"].pop(), lambda v: v["checks"].reverse(),
            lambda v: v["evidence"][verifier.CHECKS[0]].update(transportIsNotJoin=False),
            lambda v: v["evidence"][verifier.CHECKS[0]].update(guardCalls=True),
            lambda v: v["evidence"][verifier.CHECKS[0]].update(processes=[{"pid": 1, "birth": "unknown"}] * 2),
            lambda v: v["evidence"][verifier.CHECKS[1]].update(phase="joined"),
            lambda v: v["sources"].update({"main.py": "0" * 64})]
        for mutate in changes:
            with self.subTest(mutation=mutate):
                value = report()
                mutate(value)
                with self.assertRaises(ValueError):
                    verifier._completed(value)

    def test_source_inventory_includes_all_authority_and_execution_dependencies(self):
        sources = verifier._source_hashes()
        for name in ("main.py", "launcher/game.py", "launcher/room_exchange.py", "launcher/room_wire.py",
                     "launcher/steam_room_provider.py", "launcher/room_join.py", "launcher/room_join_adapter.py",
                     "launcher/room_join_protocol.py", "launcher/execution_join_route.py",
                     "launcher/execution_revision.py", "launcher/run_current_comparison.py",
                     "tools/fixtures/room_join.py", "tests/test_room_join.py"):
            self.assertIn(name, sources)
