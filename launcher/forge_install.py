"""Recognize and validate official Forge installer artifacts before using them."""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from urllib.parse import urlsplit

from . import lifecycle

ORIGIN = "https://maven.minecraftforge.net/net/minecraftforge/forge/"
MAX_PROFILE = 8 * 1024**2
MAX_EXPANDED = 256 * 1024**2


def coordinate(url: str) -> str | None:
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc != "maven.minecraftforge.net"
            or parsed.query or parsed.fragment or not url.startswith(ORIGIN)):
        return None
    parts = url[len(ORIGIN):].split("/")
    if (len(parts) != 2 or not re.fullmatch(r"\d+(?:\.\d+)+(?:_pre\d+)?-[A-Za-z0-9_.+-]+", parts[0])
            or parts[1] != f"forge-{parts[0]}-installer.jar"):
        return None
    return parts[0]


def validate(path, url: str) -> None:
    """Check the target, the launch profile, and every archive member CRC.

    SHA-1 authenticates the bytes against the official sidecar separately. A
    valid ZIP directory alone does not show that an installer is complete, nor
    that a publisher accidentally served the right Minecraft version.
    """
    pin = coordinate(url)
    if pin is None:
        raise ValueError("Некорректный адрес установщика Forge.")
    version = pin.partition("-")[0].replace("_pre", "-pre")
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > 20000 or sum(item.file_size for item in members) > MAX_EXPANDED:
                raise ValueError("Установщик Forge превышает допустимый размер.")
            for item in members:
                if item.file_size < 0 or item.flag_bits & 1:
                    raise ValueError("Некорректный архив установщика Forge.")

            def document(name):
                member = archive.getinfo(name)
                if not 0 < member.file_size <= MAX_PROFILE:
                    raise ValueError("Некорректное описание установщика Forge.")
                try:
                    value = json.loads(archive.read(member))
                except (ValueError, RecursionError) as error:
                    raise ValueError("Не удалось прочитать описание установщика Forge.") from error
                if not isinstance(value, dict):
                    raise ValueError("Некорректное описание установщика Forge.")
                return value

            install = document("install_profile.json")
            legacy = install.get("install", {})
            target = install.get("minecraft", legacy.get("minecraft") if isinstance(legacy, dict) else None)
            if target != version:
                raise ValueError(f"Установщик Forge не соответствует Minecraft {version}.")
            profile = document("version.json") if "version.json" in archive.namelist() else install.get("versionInfo")
            if (not isinstance(profile, dict) or not isinstance(profile.get("mainClass"), str)
                    or not profile["mainClass"] or not isinstance(profile.get("libraries"), list)
                    or profile.get("inheritsFrom", version) != version):
                raise ValueError("Установщик Forge не содержит подходящего клиентского профиля.")
            if isinstance(legacy, dict) and legacy.get("filePath"):
                archive.getinfo(legacy["filePath"])
            # Check one member at a time so shutdown can interrupt verification.
            for member in members:
                lifecycle.check()
                with archive.open(member) as source:
                    while source.read(1024**2):
                        lifecycle.check()
    except lifecycle.OperationCancelled:
        raise
    except (zipfile.BadZipFile, zlib.error, KeyError, RuntimeError, EOFError, OSError, TypeError, RecursionError) as error:
        raise ValueError("Установщик Forge повреждён или не содержит обязательных файлов.") from error
