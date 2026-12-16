"""Exercise the native dialog's state machine without Steam or a real desktop."""
import ctypes
import struct
import threading
import unittest
from unittest.mock import Mock, patch

from launcher import lan_invite_window as window


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.rows = (("alpha", "Первый", "online"), ("beta", "Второй", "online"))
        self.closed = threading.Event()
        self.send = Mock(return_value=True)
        self.picker = window._Selection(lambda: self.rows, self.send, self.closed)
        self.picker.update()

    def test_selection_follows_identity_and_prevents_repeated_invites(self):
        self.picker.invite()
        self.send.assert_not_called()
        self.picker.select(1)
        self.rows = self.rows[::-1]
        self.picker.invite()
        self.assertEqual(self.picker.status(), "sending")
        self.picker.invite()
        self.rows = (("beta", "Второй", "steam-sent"),)
        self.picker.update()
        self.assertEqual(self.picker.status(), "steam-sent")
        self.picker.invite()
        self.send.assert_called_once_with("beta")

    def test_disappearance_replacement_or_duplicate_identity_invalidates_click(self):
        for rows in ((), (("new", "Первый", "online"),), (("alpha", "Третий", "online"),),
                     (("alpha", "Первый", "online"), ("alpha", "Третий", "online"))):
            with self.subTest(rows=rows):
                original = self.rows
                self.picker.select(0)
                self.rows = rows
                self.picker.invite()
                self.assertIsNone(self.picker.selected)
                self.rows = original
                self.picker.update()
                self.assertEqual(self.picker.status(), "select")
        self.send.assert_not_called()

    def test_only_available_explicit_selection_can_send(self):
        for status in ("offline", "sending", "ready", "sent", "steam-sent", "invalid", False, True):
            with self.subTest(status=status):
                self.rows = (("alpha", "Первый", status),)
                self.picker.update()
                self.picker.select(0)
                self.picker.invite()
        self.send.assert_not_called()
        self.rows = (("alpha", "Первый", "online"),)
        self.picker.update()
        self.picker.select(0)
        self.picker.invite()
        self.assertEqual(self.picker.status(), "sending")
        self.rows = (("alpha", "Первый", "steam-sent"),)
        self.picker.update()
        self.assertEqual(self.picker.status(), "steam-sent")
        self.picker.invite()
        self.send.assert_called_once_with("alpha")

    def test_changed_status_cancels_click(self):
        self.picker.select(0)
        self.rows = (("alpha", "Первый", "failed"),)
        self.picker.invite()
        self.send.assert_not_called()
        self.assertEqual(self.picker.status(), "failed")
        self.rows = (("alpha", "Первый", "offline"),)
        self.picker.invite()
        self.send.assert_not_called()
        self.assertEqual(self.picker.status(), "offline")

    def test_failed_send_can_be_retried_but_never_automatically(self):
        self.rows = (("alpha", "Первый", "online"),)
        self.picker.update()
        self.picker.select(0)
        self.send.return_value = False
        self.picker.invite()
        self.picker.update()
        self.assertEqual(self.picker.status(), "failed")
        self.send.assert_called_once_with("alpha")
        self.send.return_value = True
        self.picker.invite()
        self.assertEqual(self.picker.status(), "sending")
        self.rows = (("alpha", "Первый", "failed"),)
        self.picker.update()
        self.assertEqual(self.picker.status(), "failed")
        self.picker.invite()
        self.picker.invite()
        self.assertEqual(self.send.call_count, 3)

    def test_no_permanent_loading_when_steam_does_not_respond(self):
        get_rows = Mock(return_value=(), state="loading")
        with patch.object(window.time, "monotonic", return_value=100) as clock:
            picker = window._Selection(get_rows, self.send, self.closed)
            picker.update()
            self.assertEqual(picker.state, "loading")
            clock.return_value = 109
            picker.update()
            self.assertEqual(picker.state, "unavailable")
            get_rows.return_value = (("1", "Test", "online"),)
            picker.update()
            self.assertEqual(picker.state, "ready")
            self.assertEqual(picker.status(), "select")

    def test_cancel_and_timeout(self):
        self.picker.select(-1)
        self.picker.invite()
        self.send.assert_not_called()
        with patch.object(window.time, "monotonic", return_value=16) as clock:
            self.picker.select(0)
            self.picker.invite()
            clock.return_value = 22
            self.picker.update()
            self.assertEqual(self.picker.status(), "failed")
        self.closed.set()
        self.picker.invite()
        self.send.assert_called_once_with("alpha")


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.closed = threading.Event()
        self.user, self.gdi = Mock(), Mock()
        self.handle = 2**33 + 128
        self.events, self.labels = [], {}
        self.items = []

        def create(_hinst, template, _owner, callback, _param):
            self.callback = callback
            self.template = template
            return self.handle

        def next_message(*_):
            if not self.events:
                return 0
            action = self.events.pop(0)
            action() if callable(action) else self.callback(self.handle, *action)
            return 1

        def send(hwnd, msg, index, address):
            self.assertEqual(hwnd, window._LIST)
            if msg == 0x184:
                self.items.clear()
            if msg == 0x180:
                self.items.append(ctypes.wstring_at(address).strip())
                return len(self.items) - 1
            if msg == window._LB_GETCURSEL:
                return 1
            return 0

        self.user.GetDlgItem.side_effect = lambda hwnd, item: item
        self.user.SetWindowTextW.side_effect = self.labels.__setitem__
        self.user.CreateDialogIndirectParamW.side_effect = create
        self.user.SendMessageW.side_effect = send
        self.user.GetMessageW.side_effect = next_message
        self.user.GetMonitorInfoW.return_value = False
        self.user.GetCapture.return_value = None
        self.enterContext(patch.object(window.sys, "platform", "win32"))
        self.enterContext(patch.object(window, "_api", return_value=(self.user, self.gdi)))
        self.enterContext(patch.object(window.c, "WINFUNCTYPE", ctypes.CFUNCTYPE, create=True))

    def test_dynamic_list_keyboard_button_and_closed_world(self):
        rows = []
        send = Mock(return_value=True)
        click = (window._WM_COMMAND, window._INVITE, window._INVITE)
        timer = (window._WM_TIMER, 1, 0)
        self.events = [
            lambda: rows.extend([("123", "Анна", "online"), ("456", "Дима", "online")]),
            timer, (window._WM_COMMAND, 65536 + window._LIST, window._LIST),
            rows.reverse, timer, click, click, self.closed.set, timer,
            lambda: self.fail("window stayed open after host closed world")
        ]
        window.show_picker("ru", 51059, "1.21.1", lambda: rows, send, self.closed)
        send.assert_called_once_with("456")
        self.assertEqual(self.items, ["Дима · Отправляем…", "Анна · В сети"])
        self.assertIn("51059", self.labels[window._SUBTITLE])
        self.assertEqual(self.labels[window._INVITE], "Отправляем…")
        self.user.SetForegroundWindow.assert_called_once_with(self.handle)
        self.user.DestroyWindow.assert_called_once_with(self.handle)

    def test_empty_states_do_not_display_a_dead_invite_button(self):
        for state in ("loading", "empty", "unavailable"):
            with self.subTest(state=state):
                self.events = [(window._WM_COMMAND, window._INVITE, window._INVITE),
                               lambda: self.fail("Close left the window open")]
                send = Mock()
                get_rows = Mock(return_value=(), state=state)
                window.show_picker("ru", 51059, "1.12", get_rows, send, self.closed)
                self.assertEqual(self.labels[window._HINT], window._STRINGS["ru"][state])
                self.assertEqual(self.labels[window._INVITE], "Закрыть")
                self.assertIn("1.12", self.labels[window._GUIDE])
                self.user.EnableWindow.assert_called_with(window._INVITE, True)
                send.assert_not_called()

    def test_double_click_uses_single_explicitly_selected_online_friend(self):
        source = Mock(return_value=(("1", "Guest", "offline"), ("2", "Other", "online")), state="ready")
        send = Mock(return_value=True)
        double = (window._WM_COMMAND, (2 << 16) + window._LIST, window._LIST)
        self.events = [
            (window._WM_COMMAND, (1 << 16) + window._LIST, window._LIST),
            lambda: self.assertIn("Spacewar", self.labels[window._GUIDE]),
            double, double,
            lambda: setattr(source, "return_value", (("2", "Other", "steam-sent"),)),
            (window._WM_TIMER, 1, 0),
        ]
        window.show_picker("en", 51059, "1.16.2", source, send, self.closed)
        send.assert_called_once_with("2")
        self.assertEqual(self.labels[window._INVITE], "Invitation sent to Steam")
        self.user.EnableWindow.assert_called_with(window._INVITE, False)

    def test_custom_row_keeps_status_separate_and_opaque_key_out_of_display(self):
        rows = (("hidden", "Alex\n\u202EGuest", "online"),)
        item = window._DrawItem()
        item.id = window._LIST
        item.rect = window.w.RECT(0, 0, 456, 36)
        item.state = 1
        self.events = [(0x2B, window._LIST, ctypes.addressof(item))]
        window.show_picker("ru", 51059, "1.12", lambda: rows, Mock(), self.closed)
        self.assertEqual(self.items, ["AlexGuest · В сети"])
        self.assertEqual([a.args[1] for a in self.user.DrawTextW.call_args_list], ["AlexGuest", "В сети"])

    def test_only_the_explicit_host_picker_has_a_window(self):
        self.assertFalse(hasattr(window, "show_invite"))
        for lang in ("ru", "en"):
            with self.subTest(lang=lang):
                self.assertNotIn("join", window._STRINGS[lang])
                self.assertNotIn("notice", window._STRINGS[lang])
                window.show_picker(lang, 51059, "1.16.2", lambda: (), Mock(), self.closed)
                style, exstyle, count = struct.unpack_from("<IIH", self.template)
                self.assertEqual(count, 6)
                self.assertFalse(style & 0x10000000)  # hidden during layout
                self.assertTrue(exstyle & 0x80)  # WS_EX_TOOLWINDOW avoids a second taskbar icon
                self.assertIn("Steam", self.labels[window._GUIDE])
                self.assertNotIn("Сетевая игра", self.labels[window._GUIDE])
                self.assertNotIn("Multiplayer", self.labels[window._GUIDE])

    def test_no_window_for_stopped_worker(self):
        self.closed.set()
        window.show_picker("en", 12345, "1.21.1", lambda: (), Mock(), self.closed)
        self.user.CreateDialogIndirectParamW.assert_not_called()
