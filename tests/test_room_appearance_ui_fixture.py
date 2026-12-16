"""The M5 browser gate accepts only its declared controlled interactions."""
from __future__ import annotations

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from smoke_room_appearance_ui import (APPEARANCE_ACTIONS, AppearanceFixture, action_evidence,
    RUN, RUN2, SESSION, SESSION2, SKIN, MAIN, DIGEST, OTHER, REVISION)


def select(fixture, **changes):
    return fixture.action({"action": "roomAppearanceSelect", "runId": RUN, "appearanceSessionId": SESSION,
                           "expectedRevision": 1, "skinId": SKIN, "expectedMainRevision": REVISION, **changes})


class RoomAppearanceUIFixtureTests(unittest.TestCase):
    def test_selection_is_independent_and_only_a_game_event_acknowledges_it(self):
        fixture = AppearanceFixture()
        result = select(fixture)
        self.assertEqual(set(result), {"ok", "roomAppearance"})
        self.assertEqual(result["roomAppearance"]["capability"]["liveGameAcceptance"], "NOT_RUN")
        self.assertEqual(result["roomAppearance"]["sessions"][0]["revision"], 2)
        for _ in range(3):
            current = fixture.state()["roomAppearance"]
            self.assertEqual(current["sessions"][0]["appliedRevision"], 1)
            self.assertEqual(current["main"]["digest"], MAIN)
            self.assertEqual(current["sessions"][1]["digest"], MAIN)
        result["roomAppearance"]["main"]["model"] = "slim"
        self.assertEqual(fixture.appearance["main"]["model"], "classic")
        fixture.game_event(RUN)
        self.assertEqual(fixture.appearance["sessions"][0]["appliedRevision"], 2)
        self.assertEqual(fixture.job_counter, 0)

    def test_wrong_window_session_revision_and_extra_private_fields_are_rejected(self):
        for change in ({"appearanceSessionId": SESSION2}, {"runId": RUN2}, {"expectedRevision": 2},
                       {"token": "private"}, {"skinId": "arbitrary/path"}):
            fixture = AppearanceFixture()
            before = copy.deepcopy(fixture.appearance)
            with self.subTest(change=change), self.assertRaises((AssertionError, StopIteration)):
                select(fixture, **change)
            self.assertEqual(fixture.appearance, before)
            self.assertEqual(fixture.actions, [])

    def test_main_and_public_sharing_cannot_be_changed_by_session_or_membership_events(self):
        fixture = AppearanceFixture()
        fixture.action({"action": "roomAppearanceSharing", "runId": RUN, "appearanceSessionId": SESSION,
                        "expectedRevision": 1, "sharing": "room"})
        self.assertFalse(fixture.appearance["sessions"][0]["roomJoined"])
        self.assertEqual(fixture.appearance["sessions"][0]["phase"], "waiting-membership")
        fixture.game_event(RUN, digest=OTHER, membership=True)
        self.assertEqual(fixture.appearance["main"]["digest"], MAIN)
        self.assertEqual(fixture.appearance["sessions"][1]["sharing"], "local")
        self.assertFalse(fixture.appearance["main"]["publicSharingEnabled"])
        self.assertFalse(fixture.skin_sharing_enabled)

    def test_promotion_requires_main_cas_and_preserves_public_opt_out(self):
        fixture = AppearanceFixture()
        fixture.game_event(RUN, digest=DIGEST, model="slim")
        args = {"action": "roomAppearanceMakeMain", "runId": RUN, "appearanceSessionId": SESSION,
                "expectedRevision": 2, "expectedMainRevision": OTHER}
        with self.assertRaises(AssertionError):
            fixture.action(args)
        self.assertEqual(fixture.appearance["main"]["digest"], MAIN)
        args["expectedMainRevision"] = REVISION
        fixture.action(args)
        self.assertEqual(fixture.appearance["main"]["digest"], DIGEST)
        self.assertEqual(fixture.player_values["model"], "slim")
        self.assertFalse(fixture.skin_sharing_enabled)
        self.assertFalse(fixture.appearance["main"]["publicSharingEnabled"])
        self.assertEqual(fixture.appearance["sessions"][1]["digest"], MAIN)

    def test_history_never_hides_unrelated_writes_or_incomplete_scenarios(self):
        history = [{"action": action} for action in APPEARANCE_ACTIONS]
        self.assertEqual(action_evidence(history, complete=True)["rawActions"], history)
        for unexpected in ("settings", "play", "experienceNotify", "experienceUseSkin", "roomAppearanceUnknown"):
            invalid = copy.deepcopy(history)
            invalid[2]["action"] = unexpected
            with self.subTest(action=unexpected), self.assertRaises(AssertionError):
                action_evidence(invalid)
        with self.assertRaises(AssertionError):
            action_evidence(history[:-1], complete=True)
        result = action_evidence(history)
        result["rawActions"][0]["action"] = "changed"
        self.assertEqual(history[0]["action"], "roomAppearanceRefresh")


if __name__ == "__main__":
    unittest.main()
