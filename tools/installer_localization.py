"""Validate installer translations and stage a literal-only Unicode NSIS include.

Translation files are data. In particular, a dollar sign or a quote from a
translation must never become an NSIS variable, instruction or preprocessor
directive. Launcher and installer use the same small canonical locale set.
"""

from __future__ import annotations

import codecs
import json
import re
from pathlib import Path

try:
    from .product_identity import get_profile
except ImportError:
    from product_identity import get_profile


LANGUAGES = {
    "en": ("English", 1033),
    "ru": ("Russian", 1049),
    "de": ("German", 1031),
    "es": ("Spanish", 1034),
    "fr": ("French", 1036),
    "pt-BR": ("PortugueseBR", 1046),
    "pl": ("Polish", 1045),
    "zh-CN": ("SimpChinese", 2052),
    "ja": ("Japanese", 1041),
    "ar": ("Arabic", 1025),
}
CATALOG = Path(__file__).with_name("installer-locales.json")


def _literal(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value or "\ufffd" in value:
        raise ValueError("Installer translations must be nonempty Unicode strings")
    if "${" in value or "$%" in value:
        raise ValueError("Installer translations cannot contain preprocessor expressions")
    # Escape before introducing the NSIS escapes for newline and quotation.
    return value.replace("$", "$$").replace('"', '$\\"').replace("\r\n", "\n").replace("\r", "\n").replace("\n", "$\\r$\\n")


def read_catalog(path: Path = CATALOG, *, profile="stable") -> dict[str, dict[str, str]]:
    selected = get_profile(profile)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != set(LANGUAGES):
        raise ValueError("Installer catalog must define exactly the supported languages")
    if not isinstance(data["en"], dict):
        raise ValueError("Installer locale must be a translation dictionary")
    keys = set(data["en"])
    if not keys or any(not re.fullmatch(r"[A-Z][A-Za-z0-9]*", key) for key in keys):
        raise ValueError("Invalid installer translation key")
    if not {"FileDescription", "UninstallShortcut"} <= keys:
        raise ValueError("Installer resource translations are missing")
    for locale, messages in data.items():
        if not isinstance(messages, dict) or set(messages) != keys:
            raise ValueError(f"Incomplete installer translation: {locale}")
        for value in messages.values():
            _literal(value)
        shortcut = messages["UninstallShortcut"]
        if any(character in shortcut for character in '\\/:*?"<>|\r\n'):
            raise ValueError("Uninstaller shortcut translation must be one safe filename")
    if selected.development:
        # Translations stay literal data. Product names and data locations come
        # only from the fixed build profile, never from catalog expressions.
        data = {locale: {
            key: value.replace("BlockHarbor", selected.display_name).replace(
                "%LOCALAPPDATA%\\" + selected.display_name,
                "%LOCALAPPDATA%\\" + selected.data_directory,
            ) for key, value in messages.items()
        } for locale, messages in data.items()}
    return data


def stage_include(target: Path, *, catalog: Path = CATALOG, profile="stable") -> Path:
    selected = get_profile(profile)
    data = read_catalog(catalog, profile=profile)
    lines = ["; Generated from installer-locales.json; all strings are literal data."]
    for locale, (nsis, language_id) in LANGUAGES.items():
        lines.append(f'!insertmacro MUI_LANGUAGE "{nsis}"')
        for key, value in data[locale].items():
            lines.append(f'LangString BH_{key} {language_id} "{_literal(value)}"')
        lines.append(f'VIAddVersionKey /LANG={language_id} "FileDescription" "{_literal(data[locale]["FileDescription"])}"')
        for name, value in (("ProductName", selected.display_name), ("FileVersion", "${APP_VERSION}"),
                            ("ProductVersion", "${APP_VERSION}"), ("LegalCopyright", "BlockHarbor")):
            lines.append(f'VIAddVersionKey /LANG={language_id} "{name}" "{value}"')
    lines.append("!macro BHDeleteUninstallShortcuts")
    for locale in LANGUAGES:
        lines.append(f'    Delete "$SMPROGRAMS\\{selected.shortcut_group}\\{_literal(data[locale]["UninstallShortcut"])}.lnk"')
    lines.append("!macroend")
    target.write_bytes(codecs.BOM_UTF8 + ("\n".join(lines) + "\n").encode("utf-8"))
    return target
