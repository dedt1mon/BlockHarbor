"""Keep ordinary notification traffic in the bounded M3 browser evidence."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from smoke_room_exchange_ui import ROOM_ACTIONS, RoomFixture, action_evidence


class RoomExchangeUIFixtureTests(unittest.TestCase):
    def test_completed_job_notice_is_retained_without_advancing_room_job(self):
        fixture = RoomFixture()
        fixture.native()
        request = {"action": "roomExchangeRefresh"}
        self.assertEqual(fixture.action(request), {"job": "0000000001"})
        notice = {"action": "experienceNotify", "message": "Готово.", "level": "success", "eventKey": "ui:clock:session:1"}
        self.assertEqual(fixture.action(notice), {"ok": True, "unread": 1,
            "latest": {"id": 1, "created": 1770000001, "message": "Готово.", "level": "success", "read": False}})
        self.assertEqual(fixture.job_counter, 1)
        self.assertTrue(fixture.exchange["capability"]["available"])
        self.assertEqual(fixture.exchange["peers"], [])
        evidence = action_evidence(fixture.actions)
        self.assertEqual(evidence, {"actions": [request], "rawActions": [request, notice]})
        evidence["rawActions"][0]["action"] = "changed"
        self.assertEqual(fixture.actions, [request, notice])
        self.assertEqual(fixture.notifications[0]["message"], "Готово.")

    def test_unrelated_requests_are_not_hidden_as_background_traffic(self):
        for action in ("play", "select", "openSteam", "settings", "experiencePreferences", "roomExchangeInvented"):
            with self.subTest(action=action), self.assertRaises(AssertionError):
                action_evidence([{"action": "roomExchangeRefresh"}, {"action": action}])

    def test_notices_require_known_outcomes_and_one_monotonic_ui_session(self):
        good = {"action": "experienceNotify", "message": "Готово.", "level": "success", "eventKey": "ui:clock:session:1"}
        first, second = ({"action": value} for value in ROOM_ACTIONS[:2])
        invalid = [
            [first, {**good, "message": "Unknown failure"}],
            [first, {**good, "level": "error"}],
            [first, {**good, "extra": True}],
            [first, {**good, "eventKey": "ui:clock:session:2"}],
            [first, good, copy.deepcopy(good)],
            [first, good, second, {**good, "eventKey": "ui:clock:other:2"}],
            [first, {**good, "message": "Передача разрешена"}],
        ]
        for rows in invalid:
            with self.subTest(rows=rows), self.assertRaises(AssertionError):
                action_evidence(rows)
        required = {1: ("Готово.", "success"), 4: ("Передача разрешена", "success"),
                    6: ("Описание запрошено. Полученные сведения появятся в этой панели.", "success"),
                    9: ("Обмен остановлен. Проверенные файлы сохранены.", "error"), 11: ("Получение прервано", "error")}
        history, sequence = [], 0
        for index, action in enumerate(ROOM_ACTIONS, 1):
            history.append({"action": action})
            if index in required:
                message, level = required[index]
                sequence += 1
                history.append({**good, "message": message, "level": level, "eventKey": f"ui:clock:session:{sequence}"})
        self.assertEqual(action_evidence(history, complete=True)["rawActions"], history)
        for position in required:
            changed = copy.deepcopy(history)
            # Keep the remaining UI keys well formed so a missing mandatory
            # outcome cannot be accepted merely because other jobs succeeded.
            changed = [row for row in changed if row.get("message") != required[position][0]]
            sequence = 0
            for row in changed:
                if row["action"] == "experienceNotify":
                    sequence += 1
                    row["eventKey"] = f"ui:clock:session:{sequence}"
            with self.subTest(missing=position), self.assertRaises(AssertionError):
                action_evidence(changed, complete=True)


if __name__ == "__main__":
    unittest.main()
