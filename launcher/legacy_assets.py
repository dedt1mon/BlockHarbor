"""Materialize Mojang's named resource trees for historical Minecraft clients.

launcher-lib 8 downloads the content-addressed objects but does not implement
the official asset index's ``virtual`` or ``map_to_resources`` flags. The old
clients cannot resolve those objects by hash and need their original names.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path, PurePosixPath

from . import lifecycle, preparation, version_ids


def _contained(root, relative):
    parts = PurePosixPath(relative).parts
    if (not parts or relative != "/".join(parts) or len(relative) > 512
            or len(parts) > 24 or any(not version_ids.valid(part) for part in parts)):
        raise ValueError("Индекс ресурсов Minecraft содержит недопустимый путь.")
    path = root.joinpath(*parts)
    canonical = preparation._canonical_comparison_path(root.resolve())
    if not preparation._canonical_comparison_path(path.resolve()).is_relative_to(canonical):
        raise ValueError("Файл ресурсов Minecraft находится вне каталога установки.")
    for parent in (path, *path.parents):
        if parent.is_symlink() or getattr(parent, "is_junction", lambda: False)():
            raise ValueError("Папка ресурсов Minecraft перенаправлена.")
        if preparation._canonical_comparison_path(parent.resolve()) == canonical:
            return path
    raise ValueError("Не удалось подтвердить папку ресурсов Minecraft.")


def _matches(path, entry):
    return path.is_file() and path.stat().st_size == entry["size"] and preparation._valid(path, entry["hash"])


def _copy(source, root, relative, entry):
    target = _contained(root, relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    _contained(root, relative)  # Recheck after creating a previously absent parent.
    temporary = None
    try:
        with source.open("rb") as src, tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=".blockharbor-download-", delete=False) as out:
            temporary = Path(out.name)
            # Mojang's asset-index digest is a protocol checksum, not a signature.
            count, checksum = 0, hashlib.sha1(usedforsecurity=False)
            while block := src.read(1024 * 1024):
                lifecycle.check()
                count += len(block)
                if count > entry["size"]:
                    raise ValueError("Размер ресурса Minecraft изменился во время копирования.")
                checksum.update(block)
                out.write(block)
        if count != entry["size"] or checksum.hexdigest() != entry["hash"]:
            raise ValueError("Контрольная сумма ресурса Minecraft не совпала.")
        with lifecycle.guard():
            _contained(root, relative)
            os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def prepare(cache, metadata, instance, status):
    """Repair only named official assets; leave other instance resources intact."""
    if "assetIndex" not in metadata:
        return 0
    cache, instance = Path(cache), Path(instance)
    identifier = version_ids.validate(metadata["assets"])
    index = _contained(cache, "assets/indexes/" + identifier + ".json")
    if index.stat().st_size > preparation.MAX_METADATA:
        raise ValueError("Индекс ресурсов Minecraft слишком большой.")
    raw = index.read_bytes()
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError("Индекс ресурсов Minecraft имеет неверный формат.")
    roots = []
    if document.get("virtual") is True:
        roots.append((cache, "assets/virtual/" + identifier + "/"))
    if document.get("map_to_resources") is True:
        roots.append((instance, "resources/"))
    if not roots:
        return 0
    expected = metadata["assetIndex"].get("sha1")
    # Preserve Mojang's SHA-1 index field; it does not authenticate its source.
    if (not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", expected)
            or hashlib.sha1(raw, usedforsecurity=False).hexdigest() != expected.lower()):
        raise ValueError("Контрольная сумма индекса ресурсов Minecraft не совпала.")
    objects = document.get("objects")
    if not isinstance(objects, dict) or len(objects) > 100000:
        raise ValueError("Индекс ресурсов Minecraft имеет неверный список файлов.")
    planned, seen = [], set()
    for name, entry in objects.items():
        lifecycle.check()
        if (not isinstance(name, str) or name.casefold() in seen or not isinstance(entry, dict)
                or not isinstance(entry.get("hash"), str) or not re.fullmatch(r"[a-f0-9]{40}", entry["hash"])
                or type(entry.get("size")) is not int or not 0 <= entry["size"] <= preparation.MAX_DOWNLOAD):
            raise ValueError("Индекс ресурсов Minecraft содержит неверный файл.")
        seen.add(name.casefold())
        source = _contained(cache, "assets/objects/" + entry["hash"][:2] + "/" + entry["hash"])
        targets = []
        for root, prefix in roots:
            relative = prefix + name
            target = _contained(root, relative)
            if not _matches(target, entry):
                targets.append((root, relative))
        if targets:
            planned.append((source, targets, entry))
    if not planned:
        return 0
    status("Подготавливаем ресурсы для этой версии Minecraft…")
    progress = status if isinstance(status, preparation.Progress) else preparation.Progress(status)
    downloader = preparation.Download(progress, cache=cache)
    count = 0
    try:
        for source, targets, entry in planned:
            # Restores a missing or same-size corrupt object through Mojang's
            # checksum-pinned source, even when an older ready check missed it.
            downloader("https://resources.download.minecraft.net/" + entry["hash"][:2] + "/" + entry["hash"],
                       source, sha1=entry["hash"], minecraft_directory=cache)
            for root, relative in targets:
                _copy(source, root, relative, entry)
                count += 1
    finally:
        downloader.close()
    return count
