"""Bound the controlled M4 browser evidence without claiming game acceptance."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from smoke_room_join_ui import (JOIN_ACTIONS, JOB_MESSAGES, NOTICE_MESSAGES, JoinFixture, action_evidence,
    OWNED, TARGET, TARGET2, PROFILE, PROFILE2, OPERATION, OPERATION2, JOIN1, JOIN2)


def prepare(fixture, target=TARGET):
    fixture.action({"action": "roomExchangeSearch", "targetId": target, "revision": 1})
    return fixture.action({"action": "roomExchangePrepare", "targetId": target, "revision": 1,
                           "searchJob": fixture.job["id"], "mode": "existing", "profileId": PROFILE if target == TARGET else PROFILE2})


def start(fixture, target=TARGET):
    return fixture.action({"action": "roomJoinStart", "targetId": target, "revision": 1,
                           "operationId": OPERATION if target == TARGET else OPERATION2,
                           "profileId": PROFILE if target == TARGET else PROFILE2})


class RoomJoinUIFixtureTests(unittest.TestCase):
    def test_refresh_and_host_grant_do_not_start_steam_game_or_prepare_foreign_rooms(self):
        fixture = JoinFixture()
        result = fixture.action({"action": "roomJoinRefresh"})
        self.assertEqual(set(result), {"roomJoin", "itemId"})
        self.assertEqual(result["roomJoin"]["capability"]["liveGameAcceptance"], "NOT_RUN")
        self.assertFalse(result["roomJoin"]["hosts"][0]["canGrant"])
        fixture.join_state["hosts"][0].update(phase="available", reason="ready", canGrant=True)
        fixture.action({"action": "roomJoinGrant", "offerId": OWNED, "revision": 1})
        self.assertTrue(fixture.join_state["hosts"][0]["canRevoke"])
        self.assertTrue(all(not row["canJoin"] for row in fixture.join_state["rooms"]))
        self.assertEqual(fixture.join_state["joins"], [])
        self.assertEqual(fixture.guest_items, [])
        self.assertEqual(fixture.job_counter, 0)
        fixture.action({"action": "roomJoinRevoke", "offerId": OWNED, "revision": 1})
        self.assertEqual(len(action_evidence(fixture.actions)["actions"]), 3)

    def test_prepared_operation_is_target_bound_and_ack_is_detached(self):
        fixture = JoinFixture()
        prepare(fixture)
        self.assertEqual(fixture.join_state["joins"], [])
        self.assertFalse(fixture.join_state["rooms"][1]["canJoin"])
        accepted = start(fixture)
        self.assertEqual(set(accepted), {"roomJoin", "itemId", "job"})
        self.assertEqual(accepted["itemId"], JOIN1)
        row = accepted["roomJoin"]["joins"][0]
        self.assertEqual((row["targetId"], row["operationId"], row["profileId"]), (TARGET, OPERATION, PROFILE))
        self.assertFalse(row["gameJoined"])
        row["phase"] = "joined"
        self.assertEqual(fixture.join_state["joins"][0]["phase"], "requested")
        for changes in ({"profileId": PROFILE2}, {"operationId": OPERATION2}, {"revision": 2}, {"allowWithoutSteam": True}):
            data = {"action": "roomJoinStart", "targetId": TARGET, "revision": 1, "operationId": OPERATION, "profileId": PROFILE, **changes}
            before = len(fixture.join_state["joins"])
            with self.subTest(changes=changes), self.assertRaises((AssertionError, StopIteration)):
                fixture.action(data)
            self.assertEqual(len(fixture.join_state["joins"]), before)

    def test_only_explicit_controlled_receipt_changes_joined_and_cancel_keeps_other_window(self):
        fixture = JoinFixture()
        prepare(fixture)
        prepare(fixture, TARGET2)
        start(fixture)
        start(fixture, TARGET2)
        fixture.game_event(JOIN2, "connecting", transport=True)
        fixture.job.update(busy=False, ok=True, message="Готово.")
        self.assertFalse(fixture.state()["roomJoin"]["joins"][1]["gameJoined"])
        for _ in range(3):
            self.assertEqual(fixture.state()["roomJoin"]["joins"][1]["phase"], "connecting")
        fixture.game_event(JOIN2, "joined")
        fixture.action({"action": "roomJoinCancel", "joinId": JOIN1})
        values = fixture.state()["roomJoin"]["joins"]
        self.assertEqual(values[0]["phase"], "cancelled")
        self.assertEqual(values[1]["phase"], "joined")
        self.assertTrue(values[1]["gameJoined"] and values[1]["transportConnected"])
        fixture.game_event(JOIN2, "disconnected", reason="process-ended")
        self.assertFalse(fixture.state()["roomJoin"]["joins"][1]["gameJoined"])
        self.assertEqual(len(fixture.guest_items), 2)

    def test_action_history_preserves_real_notice_requests_and_does_not_hide_unrelated_actions(self):
        notice = {"action": "experienceNotify", "message": JOB_MESSAGES[("roomExchangeSearch", TARGET)],
                  "level": "success", "eventKey": "ui:clock:session:1"}
        history = [{"action": action} for action in JOIN_ACTIONS[:4]] + [notice]
        evidence = action_evidence(history)
        self.assertEqual(evidence["rawActions"], history)
        self.assertEqual(len(evidence["actions"]), 4)
        evidence["rawActions"][0]["action"] = "changed"
        self.assertEqual(history[0]["action"], "roomJoinRefresh")
        fixture = JoinFixture()
        result = fixture.action(notice)
        self.assertEqual(result["latest"]["message"], notice["message"])
        self.assertEqual(fixture.actions, [notice])
        self.assertEqual(fixture.job_counter, 0)
        for action in ("play", "select", "openSteam", "settings", "enableSteam", "roomJoinInvented"):
            with self.subTest(action=action), self.assertRaises(AssertionError):
                action_evidence([*history, {"action": action}])

    def test_immediate_job_outcomes_keep_separate_history_under_notice_dedup(self):
        fixture, messages = JoinFixture(), []
        for target in (TARGET, TARGET2):
            fixture.action({"action": "roomExchangeSearch", "targetId": target, "revision": 1})
            messages.append(fixture.job["message"])
            fixture.action({"action": "roomExchangePrepare", "targetId": target, "revision": 1,
                            "searchJob": fixture.job["id"], "mode": "existing",
                            "profileId": PROFILE if target == TARGET else PROFILE2})
            messages.append(fixture.job["message"])
        self.assertEqual(len(set([*messages, "Готово."])), 5)
        for position, message in enumerate(messages, 4):
            self.assertEqual(NOTICE_MESSAGES[message], ("success", {position}))

    def test_complete_evidence_requires_each_known_notice_with_monotonic_session_keys(self):
        history, sequence = [], 0
        for position, action in enumerate(JOIN_ACTIONS, 1):
            history.append({"action": action})
            for message, (level, positions) in NOTICE_MESSAGES.items():
                if position in positions:
                    sequence += 1
                    history.append({"action": "experienceNotify", "message": message, "level": level,
                                    "eventKey": f"ui:clock:session:{sequence}"})
        self.assertEqual(action_evidence(history, complete=True)["rawActions"], history)
        invalid = [
            lambda rows: rows[4].update(message="A made-up success"),
            lambda rows: rows[4].update(level="error"),
            lambda rows: rows[4].update(eventKey="ui:clock:session:2"),
            lambda rows: rows[4].update(token="private"),
            lambda rows: rows[6].update(eventKey="ui:clock:other:2"),
            lambda rows: rows.append(copy.deepcopy(rows[4])),
        ]
        for change in invalid:
            modified = copy.deepcopy(history)
            change(modified)
            with self.subTest(change=change), self.assertRaises(AssertionError):
                action_evidence(modified, complete=True)
        for removed in range(1, sequence + 1):
            modified = [copy.deepcopy(row) for row in history if row.get("eventKey") != f"ui:clock:session:{removed}"]
            number = 0
            for row in modified:
                if row["action"] == "experienceNotify":
                    number += 1
                    row["eventKey"] = f"ui:clock:session:{number}"
            with self.subTest(missing=removed), self.assertRaises(AssertionError):
                action_evidence(modified, complete=True)


if __name__ == "__main__":
    unittest.main()
