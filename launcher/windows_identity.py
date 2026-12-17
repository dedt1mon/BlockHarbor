"""Give the verified launcher window and its own shortcuts a stable Windows ID.

Only documented Shell property APIs are used. Pinning remains the user's action.
The caller must verify HWND ownership before calling ``set_window_identity``.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import uuid
from pathlib import Path

from . import product, window_theme

HRESULT = ctypes.c_int32


class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, value):
        return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", ctypes.c_uint32)]


class _Value(ctypes.Union):
    _fields_ = [("pointer", ctypes.c_void_p), ("space", ctypes.c_uint64 * 2)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_uint16), ("reserved1", ctypes.c_uint16), ("reserved2", ctypes.c_uint16), ("reserved3", ctypes.c_uint16), ("value", _Value)]


IDENTITY_GUID = "9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3"
STORE_IID = "886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"
TARGET_KEY = PROPERTYKEY(GUID.parse("b9b4b3fc-2b51-4a42-b5d8-324146afcf25"), 2)


def property_values(executable, icon_index=0):
    """Set relaunch metadata before AppUserModel.ID, as required by Shell."""
    if type(icon_index) is not int or (icon_index and (
            not product.profile().development or icon_index not in window_theme.ICON_INDEX.values())):
        raise ValueError("Неизвестный значок BlockHarbor.")
    path = Path(executable)
    if not path.is_absolute() or path.name.lower() != "blockharbor.exe" or any(c in str(path) for c in '\r\n\x00"'):
        raise ValueError("Неверный путь BlockHarbor.exe.")
    return [
        (2, subprocess.list2cmdline([str(path)])),
        (4, product.profile().display_name),
        (3, f"{path},{icon_index}"),
        (5, product.profile().app_user_model_id),
    ]


class _Shell:
    def __init__(self):
        self.ole = ctypes.WinDLL("ole32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        self.ole.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self.ole.CoInitializeEx.restype = HRESULT
        self.ole.CoUninitialize.argtypes = []
        self.ole.CoUninitialize.restype = None
        self.ole.PropVariantClear.argtypes = [ctypes.POINTER(PROPVARIANT)]
        self.ole.PropVariantClear.restype = HRESULT
        self.ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        self.ole.CoTaskMemFree.restype = None
        self.shell.SHGetPropertyStoreForWindow.argtypes = [ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        self.shell.SHGetPropertyStoreForWindow.restype = HRESULT
        self.shell.SHGetPropertyStoreFromParsingName.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        self.shell.SHGetPropertyStoreFromParsingName.restype = HRESULT
        self.shell.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        self.shell.SHGetKnownFolderPath.restype = HRESULT
        initialized = self.ole.CoInitializeEx(None, 2)
        self.must_uninit = initialized in (0, 1)
        if initialized < 0 and initialized != -2147417850:  # RPC_E_CHANGED_MODE: already initialized.
            raise OSError("COM initialization failed")

    @staticmethod
    def method(store, index, result, *arguments):
        table = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *arguments)(table[index])

    def close_store(self, store):
        if store.value:
            self.method(store, 2, ctypes.c_uint32)(store)

    def set_values(self, store, values):
        setter = self.method(store, 6, HRESULT, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))
        for number, text in values:
            key = PROPERTYKEY(GUID.parse(IDENTITY_GUID), number)
            variant = PROPVARIANT()
            # The Shell copies this string during SetValue. The buffer remains
            # Python-owned and must not be passed to PropVariantClear.
            buffer = ctypes.create_unicode_buffer(text) if text is not None else None
            if buffer is not None:
                variant.vt = 31  # VT_LPWSTR
                variant.value.pointer = ctypes.cast(buffer, ctypes.c_void_p)
            if setter(store, ctypes.byref(key), ctypes.byref(variant)) < 0:
                return False
        return True

    def known_folder(self, value):
        pointer = ctypes.c_void_p()
        key = GUID.parse(value)
        if self.shell.SHGetKnownFolderPath(ctypes.byref(key), 0, None, ctypes.byref(pointer)) < 0:
            return None
        try:
            return Path(ctypes.wstring_at(pointer)) if pointer.value else None
        finally:
            self.ole.CoTaskMemFree(pointer)

    def close(self):
        if self.must_uninit:
            self.ole.CoUninitialize()


def set_window_identity(hwnd, executable=None, *, clear=False, icon_index=0):
    if os.name != "nt" or not hwnd:
        return False
    api, store = None, ctypes.c_void_p()
    try:
        values = [(key, None) for key in (5, 2, 4, 3)] if clear else property_values(executable, icon_index)
        api = _Shell()
        iid = GUID.parse(STORE_IID)
        if api.shell.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(iid), ctypes.byref(store)) < 0:
            return False
        return api.set_values(store, values)
    except (OSError, AttributeError, TypeError, ValueError):
        return False
    finally:
        if api:
            api.close_store(store)
            api.close()


def mark_shortcut(shortcut, executable):
    """Label an existing .lnk only after its real target matches our launcher."""
    if os.name != "nt":
        return False
    api, store = None, ctypes.c_void_p()
    try:
        shortcut, executable = Path(shortcut), Path(executable)
        if shortcut.suffix.lower() != ".lnk" or not shortcut.is_file() or shortcut.is_symlink():
            return False
        values = property_values(executable)
        api = _Shell()
        iid = GUID.parse(STORE_IID)
        if api.shell.SHGetPropertyStoreFromParsingName(str(shortcut), None, 2, ctypes.byref(iid), ctypes.byref(store)) < 0:
            return False
        value = PROPVARIANT()
        getter = api.method(store, 5, HRESULT, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))
        try:
            if getter(store, ctypes.byref(TARGET_KEY), ctypes.byref(value)) < 0 or value.vt != 31 or not value.value.pointer:
                return False
            actual = Path(ctypes.wstring_at(value.value.pointer))
            if os.path.normcase(str(actual.resolve())) != os.path.normcase(str(executable.resolve())):
                return False
        finally:
            api.ole.PropVariantClear(ctypes.byref(value))
        # Shortcut arguments are intentionally preserved (per-build shortcuts).
        # RelaunchCommand on the HWND is for the generic launcher, whereas a
        # shortcut only needs its identity to match that HWND.
        if not api.set_values(store, [(5, product.profile().app_user_model_id)]):
            return False
        return api.method(store, 7, HRESULT)(store) >= 0
    except (OSError, AttributeError, TypeError, ValueError):
        return False
    finally:
        if api:
            api.close_store(store)
            api.close()


_shortcut_lock = threading.Lock()


def _update_link_icon(api, shortcut, executable, index):
    """Only modify the icon of an existing local link to this exact Development EXE."""
    property_values(executable, index)
    if not index or shortcut.is_symlink() or not shortcut.is_file() or shortcut.stat().st_nlink != 1:
        return False
    # Load without invoking Resolve, following network paths or changing arguments.
    clsid = GUID.parse("00021401-0000-0000-c000-000000000046")
    iid = GUID.parse("000214f9-0000-0000-c000-000000000046")  # IShellLinkW
    persist = GUID.parse("0000010b-0000-0000-c000-000000000046")  # IPersistFile
    create = api.ole.CoCreateInstance
    ptr = ctypes.c_void_p
    text, integer = ctypes.c_wchar_p, ctypes.c_int
    create.argtypes = [ctypes.POINTER(GUID), ptr, ctypes.c_uint32, ctypes.POINTER(GUID), ctypes.POINTER(ptr)]
    create.restype = HRESULT
    link, file = ptr(), ptr()
    try:
        if create(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(link)) < 0:
            return False
        query = api.method(link, 0, HRESULT, ctypes.POINTER(GUID), ctypes.POINTER(ptr))
        if query(link, ctypes.byref(persist), ctypes.byref(file)) < 0:
            return False
        if api.method(file, 5, HRESULT, text, integer)(file, str(shortcut), 2) < 0:
            return False
        path, old = ctypes.create_unicode_buffer(32768), integer()
        target = os.path.normcase(str(executable))
        if (api.method(link, 3, HRESULT, text, integer, ptr, integer)(link, path, len(path), None, 4) != 0
                or os.path.normcase(os.path.expandvars(path.value)) != target):
            return False
        path.value = ""
        if api.method(link, 16, HRESULT, text, integer, ctypes.POINTER(integer))(
                link, path, len(path), ctypes.byref(old)) < 0:
            return False
        if path.value and (os.path.normcase(os.path.expandvars(path.value)) != target or old.value == index):
            return False  # Leave a user-assigned custom icon intact.
        if api.method(link, 17, HRESULT, text, integer)(link, str(executable), index) < 0:
            return False
        if api.method(file, 6, HRESULT, text, integer)(file, str(shortcut), 1) < 0:
            return False
    finally:
        api.close_store(file)
        api.close_store(link)
    notify = api.shell.SHChangeNotify
    notify.argtypes = [ctypes.c_long, ctypes.c_uint, text, ptr]
    notify.restype = None
    notify(0x2000, 0x5, str(shortcut), None)  # SHCNE_UPDATEITEM, SHCNF_PATHW
    return True


def mark_default_shortcuts(executable, icon_index=0):
    with _shortcut_lock:
        _mark_default_shortcuts(executable, icon_index)


def _mark_default_shortcuts(executable, icon_index):
    if os.name != "nt":
        return
    api = None
    try:
        api = _Shell()
        desktop = api.known_folder("b4bfcc3a-db2c-424c-b029-7fe99a87c641")
        programs = api.known_folder("a77f5d77-2e2b-44c3-a6a2-aba601054a51")
        identity = product.profile()
        filename = identity.shortcut_name + ".lnk"
        for path in [desktop / filename if desktop else None,
                     programs / identity.shortcut_group / filename if programs else None]:
            if not path:
                continue
            # IShellLinkW validates the exact target itself. Some Windows
            # builds do not expose a writable AppUserModel property store.
            try:
                mark_shortcut(path, executable)
                if icon_index:
                    _update_link_icon(api, path, executable, icon_index)
            except (OSError, AttributeError, TypeError, ValueError):
                continue
        if desktop and icon_index:
            # BlockHarbor-generated per-build shortcuts have a six-hex suffix.
            for path in desktop.glob(identity.display_name + " — *-" + "[0-9a-f]" * 6 + ".lnk"):
                _update_link_icon(api, path, executable, icon_index)
    except (OSError, AttributeError, TypeError, ValueError):
        pass
    finally:
        if api:
            api.close()


def mark_desktop_shortcut(filename, executable):
    if os.name != "nt" or not isinstance(filename, str) or Path(filename).name != filename or not filename.lower().endswith(".lnk"):
        return False
    api = None
    try:
        api = _Shell()
        desktop = api.known_folder("b4bfcc3a-db2c-424c-b029-7fe99a87c641")
        return bool(desktop and mark_shortcut(desktop / filename, executable))
    except (OSError, AttributeError, TypeError, ValueError):
        return False
    finally:
        if api:
            api.close()
