"""Verify the eight compiled Unicode installer version resources on Windows.

Run against the final setup EXE, including after signing. Unlike FileVersionInfo
this reads every advertised language/code-page pair and cannot silently check
only the runner's preferred language.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
from ctypes import wintypes

try:
    from .installer_localization import LANGUAGES, read_catalog
except ImportError:
    from installer_localization import LANGUAGES, read_catalog


def read_descriptions(path: Path) -> dict[int, str]:
    if os.name != "nt":
        raise RuntimeError("Compiled version resources must be checked on Windows")
    version = ctypes.WinDLL("version", use_last_error=True, winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    version.VerQueryValueW.restype = wintypes.BOOL
    unused = wintypes.DWORD()
    size = version.GetFileVersionInfoSizeW(str(path.resolve()), ctypes.byref(unused))
    if not size or size > 16 * 1024 * 1024:
        raise ValueError("Installer has no bounded Windows version resource")
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(str(path.resolve()), 0, size, buffer):
        raise ctypes.WinError(ctypes.get_last_error())
    start, end = ctypes.addressof(buffer), ctypes.addressof(buffer) + size

    def query(name, *, wide=False):
        pointer, length = ctypes.c_void_p(), wintypes.UINT()
        if not version.VerQueryValueW(buffer, name, ctypes.byref(pointer), ctypes.byref(length)):
            raise ValueError("Missing compiled installer resource: " + name)
        byte_count = length.value * (2 if wide else 1)
        if not pointer.value or not start <= pointer.value < end or byte_count > end - pointer.value:
            raise ValueError("Installer version resource points outside its buffer")
        return ctypes.string_at(pointer.value, byte_count)

    table = query(r"\VarFileInfo\Translation")
    if not table or len(table) % 4 or len(table) > 256:
        raise ValueError("Invalid installer language/code-page table")
    descriptions = {}
    for offset in range(0, len(table), 4):
        language = int.from_bytes(table[offset:offset + 2], "little")
        codepage = int.from_bytes(table[offset + 2:offset + 4], "little")
        if language in descriptions:
            raise ValueError("Repeated installer language resource")
        raw = query(f"\\StringFileInfo\\{language:04x}{codepage:04x}\\FileDescription", wide=True)
        if not raw.endswith(b"\0\0"):
            raise ValueError("Installer description is not a terminated Unicode string")
        text = raw[:-2].decode("utf-16-le", errors="strict")
        if "\0" in text:
            raise ValueError("Embedded NUL in installer description")
        descriptions[language] = text
    return descriptions


def verify(path: Path) -> dict:
    actual = read_descriptions(path)
    catalog = read_catalog()
    expected = {language_id: catalog[locale]["FileDescription"]
                for locale, (_, language_id) in LANGUAGES.items()}
    if set(actual) != set(expected):
        raise ValueError("Compiled installer does not contain exactly the eight supported language resources")
    for language, value in expected.items():
        if actual[language] != value:
            raise ValueError(f"Compiled installer description differs for language {language}: {actual[language]!r}")
    return {
        "schema": 1,
        "status": "passed",
        "setup": path.name,
        "verifiedLanguages": len(actual),
        "descriptions": {locale: actual[language_id] for locale, (_, language_id) in LANGUAGES.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = verify(args.setup)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
