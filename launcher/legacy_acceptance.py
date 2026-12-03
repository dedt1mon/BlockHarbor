"""Explicit, isolated preparation for native BTA/Cleanroom acceptance.

This module is loaded only by the acceptance CLI. Its output is an inventory,
never evidence of successful gameplay or permission to enable a release gate.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import game, lifecycle
from .build_care import BuildCare, _reparse
from .store import Store, require_idle_files, verify_pack
from .transfers import TransferManager

MARKER = ".blockharbor-legacy-acceptance.json"
MARKER_VALUE = {"format": 1, "purpose": "isolated-native-legacy-acceptance"}
FORGE_PIN = "1.12.2-14.23.5.2859"


def _plain(path):
    path = Path(os.path.abspath(path))
    for current in (path, *path.parents):
        try:
            redirected = _reparse(current)
        except FileNotFoundError:
            continue
        if redirected:
            raise ValueError("Тестовый путь содержит ссылку или junction.")
    return path


def prepare_root(data):
    """Accept only a fresh explicit directory or one already marked by this tool."""
    root = _plain(data)
    conventional = Path(os.getenv("LOCALAPPDATA") or (Path.home() / ".local" / "share")) / "BlockHarbor"
    if root.resolve() == conventional.resolve():
        raise ValueError("Для проверки нужна отдельная папка, не обычные данные BlockHarbor.")
    marker = _plain(root / MARKER)
    if root.exists() and not root.is_dir():
        raise ValueError("Тестовый путь должен указывать на папку.")
    if root.exists() and any(root.iterdir()):
        if not marker.is_file() or marker.stat().st_size > 1024:
            raise ValueError("В выбранной папке уже есть данные. Выбери новую тестовую папку.")
        try:
            value = json.loads(marker.read_bytes())
        except (OSError, ValueError):
            raise ValueError("Метка тестовой папки повреждена.") from None
        if value != MARKER_VALUE:
            raise ValueError("Эта папка не предназначена для проверки BTA/Cleanroom.")
    else:
        root.mkdir(parents=True, exist_ok=True)
        with marker.open("x", encoding="utf-8") as stream:
            json.dump(MARKER_VALUE, stream)
    return root


def fingerprint(folder):
    """Read-only byte inventory; directories and links cannot hide removed files."""
    root = _plain(folder)
    files, directories = {}, []
    for current, dirs, names in os.walk(root, followlinks=False):
        lifecycle.check()
        base = Path(current)
        for name in sorted(dirs):
            child = _plain(base / name)
            directories.append(child.relative_to(root).as_posix())
        for name in sorted(names):
            path = _plain(base / name)
            if not path.is_file():
                raise ValueError("В тестовой сборке найден специальный файл.")
            digest = hashlib.sha256()
            with path.open("rb") as source:
                while block := source.read(1024 * 1024):
                    lifecycle.check()
                    digest.update(block)
            files[path.relative_to(root).as_posix()] = digest.hexdigest()
    return {"directories": sorted(directories), "files": files}


def _save(path, value):
    _plain(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="acceptance-", suffix=".tmp", delete=False) as out:
            temporary = Path(out.name)
            json.dump(value, out, ensure_ascii=False, indent=2)
            out.write("\n")
        with lifecycle.guard():
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def mods_catalog():
    return json.loads(Path(__file__).with_name("legacy_acceptance_mods.json").read_bytes())


def _forge_fixture(store, transfers, status):
    catalog = mods_catalog()

    def prepare(folder):
        mods = folder / "mods"
        mods.mkdir()
        for row in catalog["mods"]:
            destination = mods / row["filename"]
            transfers.download(row["url"], destination, hashes=row["hashes"], size=row["size"],
                               max_size=row["size"], hosts={"cdn.modrinth.com"},
                               title=row["filename"], category="validation", status=status)
            verify_pack(destination, "mods", "forge")
        _save(folder / game.STAMP, {"version": "1.12.2", "loader": "forge", "loader_version": FORGE_PIN})
        # Identical vanilla settings are copied into the Cleanroom test profile.
        (folder / "options.txt").write_text("renderDistance:6\nmaxFps:120\nenableVsync:false\nguiScale:2\n", encoding="utf-8")
        game.install("1.12.2", "forge", store.root / "game-cache", folder, status)

    return store.create("Проверка · Forge 1.12.2", "1.12.2", "forge", prepare=prepare)


def prepare_data(data, *, source_pid=None, status=print):
    """Create a clean profile + fixed Forge fixture, or migrate its explicit copy.

    A source ID is resolved only inside this marked Store. Users first create
    and save a world in the Forge fixture, exit, then run this entry again with
    that ID. No path to a normal profile or a normal world's save is accepted.
    """
    from . import cleanroom

    root = prepare_root(data)
    store = Store(root)
    store.set("autoUpdate", "0")
    transfers = TransferManager(root)
    care = BuildCare(store, transfers)
    receipt = {"format": "BlockHarborLegacyPreparation/1", "createdUtc": datetime.now(timezone.utc).isoformat(),
               "dataRoot": str(root), "gameplay": "NOT_RUN", "graphics": "NOT_RUN", "performance": "NOT_RUN",
               "releaseGateChanged": False, "profiles": [], "mods": mods_catalog(), "forgePin": FORGE_PIN,
               "cleanroomRecipe": json.loads(Path(__file__).with_name("cleanroom_catalog.json").read_bytes())}
    try:
        if source_pid is not None:
            source = store.profile(source_pid)
            if source["loader"] != "forge" or source["version"] != "1.12.2":
                raise ValueError("Для тестовой копии нужна сборка Forge 1.12.2 в этой тестовой папке.")
            original = store.folder(source_pid)
            require_idle_files(original)
            before = fingerprint(original)
            created = cleanroom.create_test_profile(store, care, "Проверка · Cleanroom с модами",
                    source_pid=source_pid, status=status)
            after = fingerprint(original)
            if before != after:
                raise RuntimeError("Исходная тестовая сборка изменилась во время подготовки. Приёмка не пройдена.")
            receipt.update(sourceProfile=source_pid, sourceUnchanged=True, sourceFingerprint=before)
            receipt["profiles"].append(created)
        else:
            created = cleanroom.create_test_profile(store, care, "Проверка · Cleanroom чистый",
                    status=status)
            receipt["profiles"].append(created)
            forge = _forge_fixture(store, transfers, status)
            receipt["profiles"].append({"id": forge, "profile": store.profile(forge), "role": "forge-comparison-source"})
        receipt["preparation"] = "COMPLETE"
        name = "legacy-copy-preparation.json" if source_pid is not None else "legacy-preparation.json"
        _save(root / name, receipt)
        return receipt
    finally:
        transfers.close()
