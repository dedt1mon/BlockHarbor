"""Offline checks for the pinned native host SDK and hand-written COM calls."""
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import tempfile
import unittest
from zipfile import ZipFile

from tools import build_native_window as build


class NativeWindowBuildTests(unittest.TestCase):
    def test_pinned_sdk_is_official_x64_loader_with_redistribution_notices(self):
        lock = json.loads((build.TOOLS / "webview2-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["package"], "Microsoft.Web.WebView2")
        self.assertEqual(lock["url"], "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/" + lock["version"] + "/" + lock["file"])
        self.assertIn("build/native/x64/WebView2Loader.dll", lock["members"])
        self.assertEqual(set(item["destination"] for item in lock["members"].values()),
                         {"WebView2Loader.dll", "webview2-notices/LICENSE.txt", "webview2-notices/NOTICE.txt"})
        self.assertTrue(all(len(item["sha256"]) == 64 for item in lock["members"].values()))

    def test_unpinned_or_invalid_member_writes_no_runtime_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "sdk.nupkg"
            with ZipFile(package, "w") as archive:
                archive.writestr("loader.dll", b"fixture")
                archive.writestr("license", b"license")
                archive.writestr("unselected.txt", b"must never be extracted")
            lock = {"sha256": "0" * 64, "members": {
                "loader.dll": {"destination": "WebView2Loader.dll", "sha256": sha256(b"fixture").hexdigest()},
                "license": {"destination": "webview2-notices/LICENSE.txt", "sha256": "0" * 64}}}
            runtime = root / "runtime"
            with self.assertRaisesRegex(ValueError, "package"):
                build.install_loader(package, runtime, lock)
            self.assertFalse(runtime.exists())
            lock["sha256"] = sha256(package.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "member"):
                build.install_loader(package, runtime, lock)
            self.assertFalse(runtime.exists())

    def test_verified_loader_and_nested_notices_extract_on_each_host_platform(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package, runtime = root / "sdk.nupkg", root / "runtime"
            files = {"loader.dll": ("WebView2Loader.dll", b"verified fixture loader"),
                     "license": ("webview2-notices/LICENSE.txt", b"license"),
                     "notice": ("webview2-notices/NOTICE.txt", b"notice")}
            with ZipFile(package, "w") as archive:
                for member, (_, data) in files.items():
                    archive.writestr(member, data)
                archive.writestr("unselected.txt", b"must not be extracted")
            lock = {"package": "Microsoft.Web.WebView2", "version": "fixture", "url": "https://example.invalid/sdk.nupkg",
                    "sha256": sha256(package.read_bytes()).hexdigest(), "members": {
                        member: {"destination": destination, "sha256": sha256(data).hexdigest()}
                        for member, (destination, data) in files.items()}}
            build.install_loader(package, runtime, lock)
            for destination, data in files.values():
                self.assertEqual(runtime.joinpath(*destination.split("/")).read_bytes(), data)
            self.assertFalse((runtime / "unselected.txt").exists())
            self.assertEqual(json.loads((runtime / "webview2-notices" / "sdk.json").read_text(encoding="utf-8"))["sha256"], lock["sha256"])
            # The accepted POSIX path necessarily gains backslashes on Windows.
            # They are an output of native joining, not invalid input syntax.
            parts = build.sdk_destination_parts("webview2-notices/LICENSE.txt")
            windows_root = PureWindowsPath("C:/runtime")
            windows_target = windows_root.joinpath(*parts)
            self.assertEqual(str(windows_target), r"C:\runtime\webview2-notices\LICENSE.txt")
            self.assertTrue(windows_target.is_relative_to(windows_root))

    def test_sdk_destinations_reject_rooted_drive_unc_and_parent_paths(self):
        for raw in ("", ".", "..", "/absolute.dll", "../loader.dll", "notices/../loader.dll",
                    "notices/./LICENSE.txt", "notices//LICENSE.txt", "notices/",
                    "C:/loader.dll", "C:loader.dll", r"C:\loader.dll", r"\rooted.dll",
                    "//server/share/loader.dll", r"\\server\share\loader.dll",
                    r"notices\LICENSE.txt", "loader.dll:stream", "bad\0name"):
            with self.subTest(destination=repr(raw)):
                with self.assertRaisesRegex(ValueError, "destination"):
                    build.sdk_destination_parts(raw)

    def test_sdk_abi_gate_rejects_slot_drift_or_unknown_iid(self):
        iid = "4e8a3389-c9d8-4bd2-b6b5-124fee6cc14d"
        header = ('MIDL_INTERFACE("' + iid + '") IFakeHandler : public IUnknown {};' +
                  'typedef struct IFakeHandlerVtbl {' +
                  ''.join('HRESULT ( STDMETHODCALLTYPE *' + name + ' )();' for name in ("QueryInterface", "AddRef", "Release", "Invoke")) +
                  '} IFakeHandlerVtbl;')
        source = 'invokeSlot = 3\nvar iid = "' + iid + '"\n'
        build.validate_abi_header(header, source, {"IFakeHandler": {"Invoke": "invokeSlot"}})
        with self.assertRaisesRegex(ValueError, "ABI"):
            build.validate_abi_header(header, source.replace("= 3", "= 2"), {"IFakeHandler": {"Invoke": "invokeSlot"}})
        with self.assertRaisesRegex(ValueError, "IID"):
            build.validate_abi_header(header, source.replace(iid, "1" * 8 + iid[8:]), {"IFakeHandler": {"Invoke": "invokeSlot"}})


if __name__ == "__main__":
    unittest.main()
