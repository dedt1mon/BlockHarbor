"""Portal protocol and selected-file writes; no graphical portal is simulated as passed."""

import io
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from launcher import file_exports, lifecycle, portals


@unittest.skipIf(os.name == "nt", "Flatpak file URIs and descriptor flags are Unix interfaces")
class PortalExportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target = self.root / "selected name.zip"

    def test_local_uri_decodes_filename_but_rejects_network_and_program_schemes(self):
        self.assertEqual(portals.local_path(self.target.as_uri()), self.target)
        self.assertEqual(portals.local_path("file://localhost" + self.target.as_posix().replace(" ", "%20")), self.target)
        for uri in ("https://example.com/file", "file://server/share/file", "smb://server/share",
                    "file:relative/file", "file:///tmp/file?query", "file:///tmp/file#fragment",
                    "file:///tmp/%00bad", "file:///tmp/raw\nline", "file://user@localhost/tmp/file",
                    "file:///tmp/%FF", None):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                portals.local_path(uri)

    def test_selected_file_is_the_only_written_destination_without_home_access(self):
        original = self.root / "original.zip"
        original.write_bytes(b"keep original")
        with patch.object(file_exports.platforms, "flatpak", return_value=True), \
                patch.object(portals, "save_file", return_value=self.target) as choose, \
                patch.object(file_exports, "downloads_directory", side_effect=AssertionError("No home Downloads access")):
            self.assertEqual(file_exports.save_to_downloads("export.zip", b"export bytes"), self.target)
        choose.assert_called_once_with("export.zip")
        self.assertEqual(self.target.read_bytes(), b"export bytes")
        self.assertEqual(original.read_bytes(), b"keep original")
        self.assertEqual({p.name for p in self.root.iterdir()}, {"selected name.zip", "original.zip"})

    def test_cancelled_dialog_does_not_read_payload_or_touch_existing_file(self):
        self.target.write_bytes(b"existing file")
        source = Mock(read=Mock(side_effect=AssertionError("No payload read after cancel")))
        with patch.object(file_exports.platforms, "flatpak", return_value=True), \
                patch.object(portals, "save_file", side_effect=ValueError("Выбор файла отменён.")), \
                patch.object(file_exports, "downloads_directory", side_effect=AssertionError("No fallback")):
            with self.assertRaisesRegex(ValueError, "отменён"):
                file_exports.save_stream_to_downloads("export.zip", source)
        self.assertEqual(self.target.read_bytes(), b"existing file")
        source.read.assert_not_called()

    def test_symbolic_link_destination_never_truncates_its_target(self):
        original = self.root / "original.zip"
        original.write_bytes(b"precious original")
        self.target.symlink_to(original)
        with patch.object(file_exports.platforms, "flatpak", return_value=True), \
                patch.object(portals, "save_file", return_value=self.target):
            with self.assertRaises(OSError):
                file_exports.save_to_downloads("export.zip", b"replacement")
        self.assertEqual(original.read_bytes(), b"precious original")
        self.assertTrue(self.target.is_symlink())

    def test_invalid_suggested_name_is_rejected_before_opening_dialog(self):
        with patch.object(file_exports.platforms, "flatpak", return_value=True), \
                patch.object(portals, "save_file") as choose:
            with self.assertRaises(ValueError):
                file_exports.save_to_downloads("../unexpected.zip", b"payload")
            choose.assert_not_called()

    def fake_portal(self, response, *, cancel_scope=False):
        """Model DBus messages and cleanup, never a real user chooser."""
        handle = "/org/freedesktop/portal/desktop/request/test/ours"
        connection, context, loop, timer = Mock(), Mock(), Mock(), Mock()
        callback = []

        class Variant:
            def __init__(self, signature, value):
                self.value = value

            def unpack(self):
                return self.value

        def subscribe(*args):
            callback.append(args[-1])
            return 71

        connection.signal_subscribe.side_effect = subscribe
        connection.call_sync.side_effect = lambda *args: Variant("(o)", (handle,))

        def run():
            if cancel_scope:
                timer.set_callback.call_args.args[0]()
                return
            callback[0](connection, "sender", handle + "_another", "interface", "Response",
                        Variant("(ua{sv})", (0, {"uris": ["file:///not/ours"]})))
            callback[0](connection, "sender", handle, "interface", "Response", Variant("(ua{sv})", response))

        loop.run.side_effect = run
        gio = types.SimpleNamespace(bus_get_sync=Mock(return_value=connection),
                                    BusType=types.SimpleNamespace(SESSION=2),
                                    DBusSignalFlags=types.SimpleNamespace(NONE=0),
                                    DBusCallFlags=types.SimpleNamespace(NONE=0))
        glib = types.SimpleNamespace(
            MainContext=types.SimpleNamespace(new=Mock(return_value=context)),
            MainLoop=types.SimpleNamespace(new=Mock(return_value=loop)),
            Variant=Variant, VariantType=types.SimpleNamespace(new=lambda value: value),
            timeout_source_new=Mock(return_value=timer), SOURCE_REMOVE=False, SOURCE_CONTINUE=True,
            Error=RuntimeError)
        modules = {"gi": types.ModuleType("gi"), "gi.repository": types.ModuleType("gi.repository")}
        modules["gi.repository"].Gio, modules["gi.repository"].GLib = gio, glib
        return modules, connection, context, timer

    def test_response_must_belong_to_our_request_and_resources_are_released(self):
        modules, connection, context, timer = self.fake_portal((0, {"uris": [self.target.as_uri()]}))
        with patch.dict(sys.modules, modules):
            self.assertEqual(portals.save_file("export.zip"), self.target)
        connection.signal_unsubscribe.assert_called_once_with(71)
        context.pop_thread_default.assert_called_once()
        timer.destroy.assert_called_once()
        self.assertFalse(self.target.exists())  # Choosing is not writing.

    def test_user_cancel_and_multiple_destinations_never_return_a_writable_path(self):
        for response in ((1, {}), (0, {"uris": []}), (0, {"uris": [self.target.as_uri()] * 2}),
                         (0, {"uris": ["https://example.com/export.zip"]})):
            modules, connection, context, timer = self.fake_portal(response)
            with self.subTest(response=response), patch.dict(sys.modules, modules), self.assertRaises(ValueError):
                portals.save_file("export.zip")
            connection.signal_unsubscribe.assert_called_once_with(71)
            context.pop_thread_default.assert_called_once()
            timer.destroy.assert_called_once()
        self.assertFalse(self.target.exists())

    def test_launcher_cancellation_closes_only_its_pending_portal_request(self):
        modules, connection, context, timer = self.fake_portal(None, cancel_scope=True)
        with patch.dict(sys.modules, modules), \
                patch.object(portals.lifecycle, "check", side_effect=[None, lifecycle.OperationCancelled("closed")]), \
                self.assertRaises(lifecycle.OperationCancelled):
            portals.save_file("export.zip")
        methods = [item.args[3] for item in connection.call_sync.call_args_list]
        self.assertEqual(methods, ["SaveFile", "Close"])
        self.assertEqual(connection.call_sync.call_args_list[-1].args[1],
                         "/org/freedesktop/portal/desktop/request/test/ours")
        context.pop_thread_default.assert_called_once()
        timer.destroy.assert_called_once()


if __name__ == "__main__":
    unittest.main()
