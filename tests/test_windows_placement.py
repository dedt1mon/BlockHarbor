"""Desktop affinity and startup policy without requiring real user windows."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main
from launcher import windows_placement as placement


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "slot-1.monitor.json"
        self.frame = Mock(hwnd=11)
        self.frame.current.return_value = True
        self.frame.enum_callback = lambda fn: fn
        self.user = self.frame.user
        self.user.IsIconic.return_value = False
        self.user.IsZoomed.return_value = False
        self.user.IsWindowVisible.return_value = True
        self.user.MonitorFromWindow.side_effect = lambda handle, _: self.screens[handle]
        self.screens = {11: 1, 21: 2}
        self.app = placement.Placement(self.frame, self.path)
        self.app.work_area = Mock(side_effect=lambda screen: (-1600, 0, 0, 900) if screen == 1 else (0, 0, 1920, 1080))
        self.game = Mock(pid=999)
        self.game.poll.return_value = None

    def test_numeric_loopback_must_not_wait_for_dns(self):
        with patch("socket.getfqdn", side_effect=AssertionError("unexpected network lookup")):
            with main.Server(("127.0.0.1", 0), main.Handler) as server:
                self.assertEqual(server.server_name, "127.0.0.1")
                self.assertGreater(server.server_port, 0)

    def test_bounds_and_unknown_display(self):
        self.assertEqual(placement.centered_bounds((0, 0, 800, 600), (-1600, 0, 0, 900)), (-1200, 150, 800, 600))
        self.assertEqual(placement.centered_bounds((0, 0, 2000, 1200), (-1600, 0, 0, 900)), (-1600, 0, 1600, 900))
        self.assertIsNone(placement.centered_bounds((0, 0, 0, 0), (-1600, 0, 0, 900)))
        self.app.remember(1)
        reopened = placement.Placement(self.frame, self.path)
        self.assertEqual(reopened.saved, (-800, 450))
        self.user.MonitorFromPoint.return_value = 0
        reopened.opening()
        self.user.SetWindowPos.assert_not_called()
        for value in (None, [-1], [1, "two"], [True, 1], [2**33, 0]):
            self.assertIsNone(placement._point({"centre": value}))

    def test_game_is_positioned_once_and_return_follows_user_move(self):
        self.app.move = Mock()
        self.app.track(self.game)
        self.app.kind = Mock(return_value="GLFW30")
        self.app.owner = Mock(side_effect=lambda h: 999 if h == 21 else 7)

        def windows(fn, _):
            for h in (30, 21):
                if not fn(h, 0):
                    break
        self.user.EnumWindows.side_effect = windows
        self.app.sample(True)
        self.app.move.assert_called_once_with(21, 1)
        self.app.next_sample = 0
        self.app.sample(True)
        self.app.move.assert_called_once()
        self.app.restore(True)
        self.app.move.assert_called_with(11, 2)
        self.assertEqual(self.app.saved, (960, 540))
        self.assertFalse(self.app.games)

    def test_exited_process_cannot_reposition_a_recycled_handle(self):
        self.app.track(self.game)
        self.app.game_handle = Mock(return_value=21)
        self.app.move = Mock()
        self.game.poll.side_effect = [None, 0]
        self.app.sample(True)
        self.app.move.assert_not_called()
        self.app.restore(True)
        self.app.move.assert_not_called()

    def test_shell_request_bound_to_registered_owner_and_its_monitor(self):
        self.app.owner = Mock(return_value=77)
        with patch.object(placement, "_shell_open", return_value=True) as shell, patch.object(placement.threading, "Thread"):
            self.assertTrue(self.app.open_folder(self.path.parent))
            shell.assert_called_once_with(11, 1, self.path.parent)
            self.frame.current.return_value = False
            self.assertFalse(self.app.open_folder(self.path.parent))
            shell.assert_called_once()


if __name__ == "__main__":
    unittest.main()
