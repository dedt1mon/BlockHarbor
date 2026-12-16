"""Verify the ten compiled Unicode installer version resources on Windows.

Run against the final setup EXE, including after signing. NSIS writes a separate
RT_VERSION resource for each language, while every resource advertises all
languages in its Translation table. Enumerate the actual resources instead of
using GetFileVersionInfo, which selects only one of those resources.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import struct
from pathlib import Path
from ctypes import wintypes

try:
    from .installer_localization import LANGUAGES, read_catalog
except ImportError:
    from installer_localization import LANGUAGES, read_catalog


def read_version_resources(path: Path) -> list[tuple[int | str, int, bytes]]:
    """Read this file's RT_VERSION leaves without loading executable code/MUI."""
    if os.name != "nt":
        raise RuntimeError("Compiled version resources must be checked on Windows")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
    name_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMODULE, ctypes.c_void_p,
                                      ctypes.c_void_p, ctypes.c_ssize_t)
    language_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMODULE, ctypes.c_void_p,
                                          ctypes.c_void_p, wintypes.WORD, ctypes.c_ssize_t)
    kernel.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
    kernel.LoadLibraryExW.restype = wintypes.HMODULE
    kernel.EnumResourceNamesExW.argtypes = [wintypes.HMODULE, ctypes.c_void_p, name_callback,
                                          ctypes.c_ssize_t, wintypes.DWORD, wintypes.WORD]
    kernel.EnumResourceNamesExW.restype = wintypes.BOOL
    kernel.EnumResourceLanguagesExW.argtypes = [wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p,
                                              language_callback, ctypes.c_ssize_t, wintypes.DWORD, wintypes.WORD]
    kernel.EnumResourceLanguagesExW.restype = wintypes.BOOL
    kernel.FindResourceExW.argtypes = [wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p, wintypes.WORD]
    kernel.FindResourceExW.restype = ctypes.c_void_p
    kernel.SizeofResource.argtypes = [wintypes.HMODULE, ctypes.c_void_p]
    kernel.SizeofResource.restype = wintypes.DWORD
    kernel.LoadResource.argtypes = [wintypes.HMODULE, ctypes.c_void_p]
    kernel.LoadResource.restype = wintypes.HGLOBAL
    kernel.LockResource.argtypes = [wintypes.HGLOBAL]
    kernel.LockResource.restype = ctypes.c_void_p
    kernel.FreeLibrary.argtypes = [wintypes.HMODULE]
    kernel.FreeLibrary.restype = wintypes.BOOL
    # LOAD_LIBRARY_AS_DATAFILE_EXCLUSIVE | LOAD_LIBRARY_AS_IMAGE_RESOURCE.
    module = kernel.LoadLibraryExW(str(path.resolve()), None, 0x60)
    if not module:
        raise ctypes.WinError(ctypes.get_last_error())

    names, callback_errors = [], []

    @name_callback
    def collect_name(_module, _type, name, _parameter):
        try:
            if len(names) >= 64:
                raise ValueError("Too many installer version resource names")
            # String pointers are valid only during the callback; copy now.
            names.append(name if name <= 0xffff else ctypes.wstring_at(name))
            return True
        except Exception as exc:
            callback_errors.append(exc)
            return False

    resources = []
    try:
        # RESOURCE_ENUM_LN | RESOURCE_ENUM_VALIDATE: this exact PE, no .mui.
        if not kernel.EnumResourceNamesExW(module, 16, collect_name, 0, 0x9, 0):
            if callback_errors:
                raise callback_errors[0]
            raise ctypes.WinError(ctypes.get_last_error())
        for name in names:
            identifier = ctypes.c_wchar_p(name) if isinstance(name, str) else ctypes.c_void_p(name)
            name_pointer = ctypes.cast(identifier, ctypes.c_void_p)
            languages = []

            @language_callback
            def collect_language(_module, _type, _name, language, _parameter):
                if len(resources) + len(languages) >= 64:
                    callback_errors.append(ValueError("Too many installer version resources"))
                    return False
                languages.append(language)
                return True

            if not kernel.EnumResourceLanguagesExW(module, 16, name_pointer, collect_language, 0, 0x9, 0):
                if callback_errors:
                    raise callback_errors[0]
                raise ctypes.WinError(ctypes.get_last_error())
            for language in languages:
                if language == 0:
                    # FindResourceEx treats zero as a request for the thread's
                    # preferred language, which cannot verify a concrete locale.
                    raise ValueError("Neutral installer version resource cannot identify a supported language")
                resource = kernel.FindResourceExW(module, 16, name_pointer, language)
                if not resource:
                    raise ctypes.WinError(ctypes.get_last_error())
                size = kernel.SizeofResource(module, resource)
                if not 6 <= size <= 0xffff:
                    raise ValueError("Installer has no bounded Windows version resource")
                handle = kernel.LoadResource(module, resource)
                pointer = kernel.LockResource(handle) if handle else None
                if not pointer:
                    raise ctypes.WinError(ctypes.get_last_error())
                resources.append((name, language, ctypes.string_at(pointer, size)))
    finally:
        kernel.FreeLibrary(module)
    if not resources:
        raise ValueError("Installer has no Windows version resources")
    return resources


def parse_version_block(data: bytes, start: int = 0, end: int | None = None, depth: int = 0) -> dict:
    """Parse bounded, DWORD-aligned VS_VERSIONINFO blocks from raw resources.

    VerQueryValue requires a GetFileVersionInfo buffer, so it is deliberately not
    used on a raw LockResource result. Text lengths are UTF-16 code units; binary
    lengths (including Translation and VS_FIXEDFILEINFO) are bytes.
    """
    limit = len(data) if end is None else end
    if depth > 5 or start < 0 or limit > len(data) or start + 6 > limit:
        raise ValueError("Invalid installer version resource block")
    length, value_length, value_type = struct.unpack_from("<HHH", data, start)
    block_end = start + length
    if length < 6 or block_end > limit or value_type not in (0, 1):
        raise ValueError("Invalid installer version resource bounds")
    key_end = start + 6
    while key_end + 2 <= block_end and data[key_end:key_end + 2] != b"\0\0":
        key_end += 2
    if key_end + 2 > block_end:
        raise ValueError("Unterminated installer version resource key")
    key = data[start + 6:key_end].decode("utf-16-le", errors="strict")
    value_start = (key_end + 2 + 3) & ~3
    value_end = value_start + value_length * (2 if value_type else 1)
    if value_end > block_end:
        raise ValueError("Installer version value points outside its block")
    children = {}
    offset = (value_end + 3) & ~3
    while offset < block_end:
        child = parse_version_block(data, offset, block_end, depth + 1)
        if child["key"] in children:
            raise ValueError("Repeated installer version resource key")
        children[child["key"]] = child
        offset = (offset + child["length"] + 3) & ~3
    return {"key": key, "type": value_type, "value": data[value_start:value_end],
            "children": children, "length": length}


def read_descriptions(path: Path) -> dict[int, str]:
    descriptions = {}
    advertised_tables = []
    compiled_pairs = set()
    for name, language, raw_resource in read_version_resources(path):
        if language in descriptions:
            raise ValueError("Repeated installer language resource")
        root = parse_version_block(raw_resource)
        if root["key"] != "VS_VERSION_INFO" or root["type"] != 0 or root["length"] != len(raw_resource):
            raise ValueError("Invalid installer VS_VERSION_INFO resource")
        if len(root["value"]) != 52 or root["value"][:4] != b"\xbd\x04\xef\xfe":
            raise ValueError("Invalid installer fixed version information")
        try:
            translation = root["children"]["VarFileInfo"]["children"]["Translation"]
            string_tables = root["children"]["StringFileInfo"]["children"]
        except KeyError as exc:
            raise ValueError(f"Missing compiled installer resource in RT_VERSION/{name}/{language}: {exc}") from exc
        table = translation["value"]
        if translation["type"] != 0 or not table or len(table) % 4 or len(table) > 256:
            raise ValueError("Invalid installer language/code-page table")
        pairs = list(struct.iter_unpack("<HH", table))
        if len(set(pair[0] for pair in pairs)) != len(pairs):
            raise ValueError("Repeated installer language/code-page entry")
        selected = [pair for pair in pairs if pair[0] == language]
        if len(selected) != 1:
            raise ValueError("Installer resource language is absent from its Translation table")
        _, codepage = selected[0]
        key = f"{language:04x}{codepage:04x}"
        if set(string_tables) != {key}:
            raise ValueError(f"Installer resource must contain its own StringFileInfo/{key}")
        description = string_tables[key]["children"].get("FileDescription")
        if description is None:
            raise ValueError(f"Missing compiled installer resource: StringFileInfo/{key}/FileDescription")
        raw = description["value"]
        if description["type"] != 1 or not raw.endswith(b"\0\0"):
            raise ValueError("Installer description is not a terminated Unicode string")
        text = raw[:-2].decode("utf-16-le", errors="strict")
        if "\0" in text:
            raise ValueError("Embedded NUL in installer description")
        descriptions[language] = text
        compiled_pairs.add((language, codepage))
        advertised_tables.append(set(pairs))
    if any(table != compiled_pairs for table in advertised_tables):
        raise ValueError("Installer Translation table differs from its compiled language resources")
    return descriptions


def verify(path: Path, *, profile="stable") -> dict:
    actual = read_descriptions(path)
    catalog = read_catalog(profile=profile)
    expected = {language_id: catalog[locale]["FileDescription"]
                for locale, (_, language_id) in LANGUAGES.items()}
    if set(actual) != set(expected):
        raise ValueError("Compiled installer does not contain exactly the ten supported language resources")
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
    parser.add_argument("--profile", choices=("stable", "development"), default="stable")
    args = parser.parse_args()
    report = verify(args.setup, profile=args.profile)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
