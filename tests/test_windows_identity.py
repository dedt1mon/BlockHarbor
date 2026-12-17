import ctypes
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from launcher import product, windows_identity
from launcher.window import NativeFrame


class WindowsIdentityTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "real Windows Shell links")
    def test_icon_update_does_not_require_app_id_and_preserves_arguments(self):
        # Use only temporary links, never the actual user's Desktop or Start menu.
        with tempfile.TemporaryDirectory(prefix="bh link ") as folder, patch.object(
                product, "_identity", product.make_identity("development", "b"*40)):
            tmp = Path(folder).resolve()
            exe = tmp / "BlockHarbor.exe"
            exe.touch()
            link = tmp / (product.profile().shortcut_name + ".lnk")
            script = """
            $ErrorActionPreference='Stop'
            $s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:BH_LINK)
            if ($env:BH_MODE -eq 'create') {
                $s.TargetPath=$env:BH_EXE
                $s.IconLocation=$env:BH_EXE+',3'
                $s.Arguments='--profile abc'
                $s.Save()
            } else {
                if ($s.Arguments -ne '--profile abc' -or $s.TargetPath -ne $env:BH_EXE) { exit 2 }
                Write-Output (($s.IconLocation -split ',')[-1].Trim())
            }"""
            def invoke(mode):
                return subprocess.check_output(
                    ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                    env=dict(os.environ, BH_LINK=str(link), BH_EXE=str(exe), BH_MODE=mode),
                    timeout=15, text=True).strip()
            invoke('create')
            self.assertEqual(invoke('read'), '3')
            with patch.object(windows_identity._Shell, 'known_folder', side_effect=[tmp, None]*2), \
                    patch.object(windows_identity, 'mark_shortcut', return_value=False):
                windows_identity.mark_default_shortcuts(tmp / 'foreign' / 'BlockHarbor.exe', 1)
                self.assertEqual(invoke('read'), '3')
                windows_identity.mark_default_shortcuts(exe, 2)
                self.assertEqual(invoke('read'), '2')

    def test_native_structure_layout_is_pointer_safe(self):
        self.assertEqual(ctypes.sizeof(windows_identity.GUID), 16)
        self.assertEqual(ctypes.sizeof(windows_identity.PROPERTYKEY), 20)
        self.assertEqual(windows_identity.PROPVARIANT.value.offset, 8)
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(windows_identity.PROPVARIANT), 24)

    def test_relaunch_values_precede_identity_and_preserve_quoted_paths(self):
        with tempfile.TemporaryDirectory(prefix="launcher identity ") as directory:
            path = Path(directory) / "BlockHarbor.exe"
            values = windows_identity.property_values(path)
        self.assertEqual([key for key, value in values], [2, 4, 3, 5])
        self.assertEqual(values[-1][1], "BlockHarbor.Launcher")
        self.assertTrue(values[0][1].startswith('"'))
        self.assertTrue(values[0][1].endswith('"'))
        self.assertEqual(values[1][1], "BlockHarbor")
        self.assertTrue(values[2][1].endswith("BlockHarbor.exe,0"))

    def test_foreign_window_is_never_labeled(self):
        frame = object.__new__(NativeFrame)
        frame.current = Mock(return_value=False)
        with patch.object(windows_identity, "set_window_identity") as setter:
            self.assertFalse(frame.set_identity())
        setter.assert_not_called()

    def test_non_windows_is_safe_no_op(self):
        with patch.object(windows_identity.os, "name", "posix"):
            self.assertFalse(windows_identity.set_window_identity(100, "/BlockHarbor.exe"))
            self.assertFalse(windows_identity.mark_shortcut("/BlockHarbor.lnk", "/BlockHarbor.exe"))


if __name__ == "__main__":
    unittest.main()
