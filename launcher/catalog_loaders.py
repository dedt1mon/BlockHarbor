"""On-demand source loader tags, separate from launcher runtime support.

Only catalog/filter requests call this module. Reading the local compatibility
snapshot never refreshes game metadata and no directory of installed mods is
walked. Provider failures have a short negative cache to avoid retry storms.
"""

from __future__ import annotations

import copy
import re
import threading
import time
from collections import OrderedDict
from http.client import HTTPException

from . import lifecycle, loader_catalog, modrinth

_TTL = 30 * 60
_FAILURE_TTL = 60
_MAX_CACHE = 64
_MAX_ROWS = 10_000
_ID = re.compile(r"[a-z0-9][a-z0-9+._-]{0,63}\Z")
_CF_TYPES = {1: "forge", 2: "cauldron", 3: "liteloader", 4: "fabric", 5: "quilt", 6: "neoforge"}
_NAMES = {**loader_catalog.NAMES, "liteloader": "LiteLoader", "cauldron": "Cauldron"}
_CACHE = OrderedDict()
_LOCK = threading.Lock()


def _modrinth_loaders():
    """Official v2 /tag/loader includes the applicable project types."""
    rows = modrinth._get("/tag/loader")
    if not isinstance(rows, list) or len(rows) > 512:
        raise ValueError("Некорректный список загрузчиков Modrinth.")
    result = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, kinds = row.get("name"), row.get("supported_project_types")
        if isinstance(name, str) and _ID.fullmatch(name) and isinstance(kinds, list) and "mod" in kinds:
            result.add(name)
    if not result:
        raise ValueError("В Modrinth отсутствуют подтверждённые загрузчики модов.")
    return sorted(result)


def _curseforge_configured():
    # A local configuration check; never a credential or network probe.
    from . import curseforge
    return curseforge.configured()


def _curseforge_loaders(version):
    from . import curseforge
    response = curseforge.get("/minecraft/modloader", version=version, includeAll="true")
    rows = response.get("data") if isinstance(response, dict) else None
    if not isinstance(rows, list) or len(rows) > _MAX_ROWS:
        raise ValueError("Некорректный список загрузчиков CurseForge.")
    result = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("gameVersion") != version:
            continue
        kind = row.get("type")
        # Any (0) is a search enum, never evidence of a runnable loader.
        if type(kind) is not int or not 1 <= kind <= 255:
            continue
        result.add(_CF_TYPES.get(kind, "curseforge-type-" + str(kind)))
    return sorted(result)


def _cached(key, fetch):
    # A single lock coalesces opening the same filter in multiple windows.
    # This bounded, optional metadata work is never on startup/Play paths.
    with _LOCK:
        lifecycle.check()
        now = time.monotonic()
        old = _CACHE.get(key)
        if old and now < old[0]:
            _CACHE.move_to_end(key)
            return copy.deepcopy(old[1])
        try:
            values = fetch()
            result = {"loaders": values, "status": "available", "stale": False}
            ttl = _TTL
        except lifecycle.OperationCancelled:
            raise
        except (ValueError, OSError, HTTPException, KeyError, TypeError):
            # A prior successful source snapshot remains explicitly stale.
            values = old[1]["loaders"] if old else []
            result = {"loaders": values, "status": "unavailable", "stale": bool(values)}
            ttl = _FAILURE_TTL
        _CACHE[key] = (time.monotonic() + ttl, result)
        _CACHE.move_to_end(key)
        while len(_CACHE) > _MAX_CACHE:
            _CACHE.popitem(last=False)
        return copy.deepcopy(result)


def describe(cache, profile, kind):
    """Return a loader filter group and source status for this build only.

    ``catalogAvailable`` records a source tag; ``installSupported`` is based on
    the independent local installer compatibility snapshot for this Minecraft.
    Neither field asserts that a particular mod file matches the build: search
    still validates its exact release before including it in normal results.
    """
    if kind not in {"mods", "shaderpacks", "resourcepacks"}:
        raise ValueError("Выбери категорию дополнения.")
    if kind != "mods":
        return {}
    version = profile["version"]
    support = loader_catalog.availability(cache, version)
    known = {row["id"]: row for row in support["loaders"]}
    sources = []
    remote = _cached(("modrinth", ""), _modrinth_loaders)
    sources.append({"id": "modrinth", "title": "Modrinth", **remote})
    if _curseforge_configured():
        remote = _cached(("curseforge", version), lambda: _curseforge_loaders(version))
        sources.append({"id": "curseforge", "title": "CurseForge", **remote})
    else:
        sources.append({"id": "curseforge", "title": "CurseForge", "status": "not-configured",
                        "loaders": [], "stale": False,
                        "message": "Список CurseForge недоступен: нужен одобренный ключ API для BlockHarbor."})

    options = []
    for name in sorted({name for source in sources for name in source["loaders"]}):
        catalogs = [source for source in sources if name in source["loaders"]]
        row = known.get(name)
        supported = row["supported"] if row else False
        message = (row["message"] if row else "BlockHarbor не поддерживает установку и запуск этого загрузчика.")
        options.append({
            "id": name, "name": _NAMES.get(name, name), "catalogAvailable": True,
            "sourceNames": [source["title"] for source in catalogs],
            "sourceStale": any(source["stale"] for source in catalogs),
            "installSupported": supported, "supportMessage": message,
            "supportStale": bool(row and row["stale"]), "selectedBuild": name == profile["loader"],
        })
    options.sort(key=lambda row: (not row["selectedBuild"], row["name"].casefold()))
    messages = [source.get("message") or (source["title"] + ": список не удалось обновить."
                + (" Показаны сохранённые данные." if source["stale"] else ""))
                for source in sources if source["status"] != "available"]
    hint = ("Наличие в каталоге и поддержка установки — разные статусы. Фильтр не меняет загрузчик сборки. "
            "Показаны только файлы для " + _NAMES.get(profile["loader"], profile["loader"])
            + " и Minecraft " + version + ".")
    return {"loaderGroup": {"id": "loader", "name": "Загрузчик", "mode": "include", "options": options,
                            "description": hint, "messages": messages},
            "loaderSources": sources}
