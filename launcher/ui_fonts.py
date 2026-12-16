"""Local UI fonts. Enumeration is lazy and never reads the actual font files."""
from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
import unicodedata

_lock = threading.Lock()
_families = ()
_expires = 0.0

# Exclude Windows vertical aliases, icon fonts and control characters. Font
# names are displayed and used as one quoted CSS family, never as a URL.
def valid(name):
    return (isinstance(name, str) and 0 < len(name) <= 128 and name == name.strip()
            and not name.startswith("@") and not any(c in name for c in '"\\<>;{}')
            and not any(unicodedata.category(c).startswith('C') for c in name)
            and name.casefold() not in {"marlett", "symbol", "webdings", "segoe mdl2 assets",
                                        "segoe fluent icons", "segoe ui emoji"}
            and not name.casefold().startswith(("wingdings", "font awesome")))


def _windows():
    from ctypes import wintypes as w

    class LOGFONTW(ctypes.Structure):
        _fields_ = [(k, w.LONG) for k in ("height", "width", "escapement", "orientation", "weight")] + [
            (k, w.BYTE) for k in ("italic", "underline", "strike", "charset", "output", "clip", "quality", "pitch")
        ] + [("face", w.WCHAR * 32)]

    user = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.POINTER(LOGFONTW), ctypes.c_void_p, w.DWORD, w.LPARAM)
    user.GetDC.argtypes, user.GetDC.restype = [w.HWND], w.HDC
    user.ReleaseDC.argtypes, user.ReleaseDC.restype = [w.HWND, w.HDC], ctypes.c_int
    enum = gdi.EnumFontFamiliesExW
    enum.argtypes = [w.HDC, ctypes.POINTER(LOGFONTW), callback, w.LPARAM, w.DWORD]
    enum.restype = ctypes.c_int
    names = set()

    @callback
    def collect(logfont, _metrics, kind, _context):
        # ENUMLOGFONTEXW starts with LOGFONTW. Ignore old bitmap and symbol faces.
        if not kind & 1 and logfont.contents.charset != 2:
            names.add(logfont.contents.face)
        return 1

    dc = user.GetDC(None)
    if dc:
        try:
            descriptor = LOGFONTW(charset=1)  # DEFAULT_CHARSET, all families
            enum(dc, ctypes.byref(descriptor), collect, 0, 0)
        finally:
            user.ReleaseDC(None, dc)
    return names


def _local():
    if os.name == "nt":
        return _windows()
    # Desktop Linux builds use Fontconfig. A missing provider is harmless.
    result = subprocess.run(["fc-list", "--format=%{family[0]}\n"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2, check=True)
    return result.stdout.decode("utf-8", errors="replace").splitlines()


def installed():
    global _families, _expires
    with _lock:
        if time.monotonic() >= _expires:
            try:
                names = {}
                for name in _local():
                    if valid(name):
                        names.setdefault(name.casefold(), name)
                _families = tuple(sorted(names.values(), key=str.casefold))
            except (OSError, subprocess.SubprocessError, AttributeError):
                _families = ()
            _expires = time.monotonic() + (60 if _families else 5)
        return _families
