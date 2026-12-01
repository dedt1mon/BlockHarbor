"""Offline checks for the pinned native host SDK and hand-written COM calls."""
from hashlib import sha256
import json
from pathlib import Path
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
