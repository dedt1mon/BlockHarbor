"""Pinned wardrobe components and non-destructive dependency transactions.

Quick Skin is resolved from its author's official distribution, never bundled.
The catalog records the downloaded JARs' hashes and declared dependencies. A
catalog entry is an integration target, not a claim of a live Minecraft test.
"""
from __future__ import annotations

import json
import re
import tempfile
import threading
from pathlib import Path

from . import aliases, compatibility, lifecycle, modfiles, skins

CATALOG = json.loads(Path(__file__).with_name("skin_components_catalog.json").read_text("utf-8"))
_LOCK = threading.RLock()


def release(key):
    row = CATALOG["files"][key]
    return aliases.ModRelease(row["title"], frozenset(row["modIds"]), row["url"], row["size"], row["sha512"])


def ordinary(path):
    return (not path.is_symlink() and not (getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
            and path.resolve() == path)


def matches(path, asset):
    return (path.is_file() and ordinary(path) and path.stat().st_size == asset.size
            and modfiles.file_hash(path, modfiles.file_stamp(path), "sha512") == asset.sha512)


def _ordered_version(value):
    if not isinstance(value, str):
        return None
    found = re.fullmatch(r"([0-9]{1,9}(?:\.[0-9]{1,9}){0,7})(?:-([0-9A-Za-z.-]*))?(?:\+[0-9A-Za-z.-]+)?", value)
    if not found:
        return None
    numeric = tuple(map(int, found[1].split(".")))
    return numeric + (0,) * (8 - len(numeric)), found[2]


def _compare(actual, expected, *, maven=False):
    a, b = _ordered_version(actual), _ordered_version(expected)
    if a is None or b is None:
        return None
    if a[0] != b[0]:
        return 1 if a[0] > b[0] else -1
    if a[1] == b[1]:
        return 0
    # Maven qualifiers differ from SemVer. Only the prerelease labels used by
    # these NeoForge pins are ordered here; unknown labels remain unverified.
    if maven:
        if any(v is not None and not re.fullmatch(r"(?:alpha|beta|rc)(?:[.-]?[0-9]+)?", v) for v in (a[1], b[1])):
            return None
        if a[1] is not None and b[1] is not None:
            return None
    if a[1] is None or b[1] is None:
        return 1 if a[1] is None else -1
    left, right = a[1].split("."), b[1].split(".")
    for first, second in zip(left, right):
        if first == second:
            continue
        if first.isdigit() and second.isdigit():
            return 1 if int(first) > int(second) else -1
        if first.isdigit() != second.isdigit():
            return -1 if first.isdigit() else 1
        return 1 if first > second else -1
    return 1 if len(left) > len(right) else -1


def _bound_match(version, bound):
    basic = compatibility._matches(version, bound)
    if basic is not None:
        return basic
    interval = re.fullmatch(r"(\[|\()([^,]*),([^,]*)(\]|\))", bound)
    if interval:
        left, low, high, right = interval.groups()
        start = _compare(version, low, maven=True) if low else 1
        end = _compare(version, high, maven=True) if high else -1
        if start is None or end is None:
            return None
        return (start > 0 or start == 0 and left == "[") and (end < 0 or end == 0 and right == "]")
    if " " in bound:
        states = [_bound_match(version, part) for part in bound.split()]
        return False if False in states else None if None in states else True
    found = re.fullmatch(r"(>=|>|<=|<|=|~|\^)?([0-9]+(?:\.[0-9]+)*(?:-[0-9A-Za-z.-]*)?(?:\+[0-9A-Za-z.-]+)?)", bound)
    if not found:
        return None
    op, target = found.groups()
    compared = _compare(version, target)
    if compared is None:
        return None
    if op in ("~", "^"):
        width = 2 if op == "~" else 1
        return compared >= 0 and _ordered_version(version)[0][:width] == _ordered_version(target)[0][:width]
    return {None: compared == 0, "=": compared == 0, ">": compared > 0,
            ">=": compared >= 0, "<": compared < 0, "<=": compared <= 0}[op]


def stable_match(version, bounds):
    """Check pinned numeric/Fabric bounds, keeping opaque ranges unverified.

    Fabric's trailing '-' includes the empty prerelease of that numeric base:
    https://docs.fabricmc.net/develop/loader/fabric-mod-json#version-ranges
    NeoForge's interval constraints use Maven ordering instead. In particular,
    21.1.77 exceeds 21.0.110-beta, but 21.1.0-beta does not satisfy [21.1,).
    """
    states = [_bound_match(version, bound.strip()) for bound in bounds]
    return True if True in states else None if None in states else False


def compatible_dependency(path, asset, version, loader, bounds):
    metadata = compatibility._metadata(path, modfiles.file_stamp(path), loader)
    providers = [metadata.provided.get(mid) for mid in asset.mod_ids]
    providers = [row for row in providers if row]
    if not providers or not all(stable_match(row[1], bounds) is True for row in providers):
        return False
    game = [limits for relation, name, limits in metadata.rules if relation == "required" and name == "minecraft"]
    return bool(game) and all(stable_match(version, limits) is True for limits in game)


def inventory(instance):
    mods = Path(instance) / "mods"
    if mods.resolve() != mods or mods.is_symlink():
        raise skins.SkinError("Папка модов сборки перенаправлена. Файлы не изменены.")
    if not mods.exists():
        return []
    if not ordinary(mods):
        raise skins.SkinError("Папка модов сборки перенаправлена. Файлы не изменены.")
    rows = []
    for path in mods.iterdir():
        if not path.name.lower().endswith((".jar", ".jar.disabled")):
            continue
        if not path.is_file() or not ordinary(path):
            raise skins.SkinError(f"Файл мода {path.name} перенаправлен. Файлы не изменены.")
        if len(rows) >= 4096:
            raise skins.SkinError("В сборке слишком много модов для безопасной подготовки гардероба.")
        stamp = modfiles.file_stamp(path)
        rows.append((path, modfiles.mod_info(path, stamp)[0], stamp))
    return sorted(rows, key=lambda row: row[0].name.casefold())


def _move_new(source, target):
    modfiles.publish_new(source, target)
    # publish_new uses a non-overwriting hard link on POSIX. For a retired JAR
    # remove the original name only while it still denotes that same file.
    if source.exists():
        if not source.samefile(target):
            raise OSError("The component changed while its backup was created")
        source.unlink()


def _preflight(version, loader, loader_version, existing, incoming):
    """A cosmetic auto-install cannot knowingly break an installed dependency."""
    metadata = {name: compatibility._metadata(path, modfiles.file_stamp(path), loader)
                for name, path in [*existing.items(), *incoming.items()]}
    profile = {"version": version, "loader": loader, "loader_version": loader_version}
    report = compatibility._evaluate_report(profile, existing, incoming, metadata)
    rejected = bool(report["conflicts"])
    providers = {}
    for name, item in metadata.items():
        for mid, (_, value) in item.provided.items():
            providers.setdefault(mid, []).append((name, value))
    platforms = {"minecraft": version, "fabricloader" if loader == "fabric" else loader: loader_version}
    for name, item in metadata.items():
        if name in incoming and not item.provided:
            rejected = True
        for relation, mid, bounds in item.rules:
            if mid in compatibility._PLATFORM or mid == "minecraft":
                # Java is selected and verified by the actual game installer.
                # Mod relations and the actual mod-loader version are checked
                # here; no missing Java version is invented for this preflight.
                if name in incoming and mid in platforms and relation == "required":
                    rejected |= stable_match(platforms[mid], bounds) is not True
                continue
            candidates = providers.get(mid, [])
            if name not in incoming and not any(file in incoming for file, _ in candidates):
                continue
            states = [stable_match(value, bounds) for _, value in candidates]
            if relation == "required" and True not in states:
                rejected = True
            if relation in ("hard", "soft") and any(value is not False for value in states):
                rejected = True
    if rejected:
        raise skins.SkinError("Компоненты гардероба конфликтуют с модами сборки или требуют дополнительную зависимость. "
                              "Файлы сохранены. Проверь Содержимое → Моды → Конфликты.")


def ensure(instance, version, loader, assets, *, install=False, status=lambda _: None,
           dependency_bounds=None, fetch=None, conflicts=frozenset(), loader_version=None, retire=None):
    """Stage the whole set; preserve unknown, duplicate and disabled user JARs."""
    instance = Path(instance).resolve()
    dependency_bounds = dependency_bounds or {}
    retire = retire or {}
    fetch = fetch or aliases._download
    with _LOCK:
        lifecycle.check()
        rows = inventory(instance)
        for path, asset in retire.items():
            disabled = path.with_name(path.name + ".disabled")
            if (not install or not matches(path, asset) or disabled.exists() or disabled.is_symlink()
                    or any(p.name.casefold() == disabled.name.casefold() for p, _, _ in rows)):
                raise skins.SkinError("Не удалось безопасно сохранить прежний компонент гардероба. Файлы не изменены.")
        active = [(p, ids, stamp) for p, ids, stamp in rows if p.suffix.lower() == ".jar" and p not in retire]
        for path, ids, _ in active:
            if ids & conflicts:
                raise skins.SkinError(f"Гардероб не подключён: в сборке включён другой селектор ({path.name}). "
                                      "Файл сохранён. Открой Содержимое → Моды и отключи его перед следующим запуском.")
        targets, pending = [], []
        for asset in assets:
            found = [p for p, ids, _ in active if ids & asset.mod_ids]
            if len(found) > 1:
                raise skins.SkinError(f"В сборке несколько версий {asset.title}. Оставь одну совместимую версию.")
            if found:
                path = found[0]
                bounds = next((dependency_bounds[mid] for mid in asset.mod_ids if mid in dependency_bounds), None)
                if not (matches(path, asset) or bounds and compatible_dependency(path, asset, version, loader, bounds)):
                    raise skins.SkinError(f"Для гардероба нужна совместимая версия {asset.title}; существующий файл {path.name} сохранён.")
                targets.append(path)
                continue
            disabled = [p for p, ids, _ in rows if p.name.lower().endswith(".jar.disabled") and ids & asset.mod_ids]
            if disabled:
                raise skins.SkinError(f"{asset.title} отключён в сборке ({disabled[0].name}). "
                                      "Включи его в списке модов, чтобы пользоваться гардеробом в игре.")
            if not install:
                return None
            target = instance / "mods" / asset.filename
            if target.exists() or target.is_symlink() or any(p.name.casefold() == target.name.casefold() for p, _, _ in rows):
                raise skins.SkinError(f"Имя {target.name} уже занято в сборке. Файл сохранён.")
            targets.append(target)
            pending.append((target, asset))
        if not pending and not retire:
            return targets
        mods = instance / "mods"
        with lifecycle.guard():
            mods.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=mods, prefix=".wardrobe-") as temporary:
            staged = []
            for index, (target, asset) in enumerate(pending):
                lifecycle.check()
                status(f"Готовим гардероб в игре: {asset.title}…")
                stage = Path(temporary) / str(index)
                stage.write_bytes(fetch(asset))
                if not matches(stage, asset):
                    raise skins.SkinError(f"Файл {asset.title} не прошёл проверку.")
                staged.append((stage, target, asset))
            existing = {p.name: p for p, _, _ in active}
            incoming = {target.name: stage for stage, target, _ in staged}
            _preflight(version, loader, loader_version, existing, incoming)
            with lifecycle.guard():
                # An owner may change a JAR while dependencies are downloading.
                # Do not commit against a different mod inventory.
                if [(str(p), stamp) for p, _, stamp in inventory(instance)] != [(str(p), stamp) for p, _, stamp in rows]:
                    raise skins.SkinError("Моды сборки изменились во время подготовки гардероба. Повтори запуск.")
                written, retired = [], []
                try:
                    for path, asset in retire.items():
                        disabled = path.with_name(path.name + ".disabled")
                        # publish_new cannot overwrite a user-created destination.
                        _move_new(path, disabled)
                        retired.append((path, disabled, asset))
                    for stage, target, asset in staged:
                        modfiles.publish_new(stage, target)
                        written.append((target, asset))
                except OSError:
                    for target, asset in reversed(written):
                        if matches(target, asset):
                            target.unlink()
                    for path, disabled, asset in reversed(retired):
                        if not path.exists() and matches(disabled, asset):
                            _move_new(disabled, path)
                    raise
        return targets
