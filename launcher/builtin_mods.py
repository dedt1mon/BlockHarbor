"""Prepare original built-in mods without pretending Minecraft is installed.

A separate loader plan pins the version used by both launch backends. Active
wardrobe components are checked again against the actual loader before launch.
Ownership receipts cover only files this preparation added, never an existing
user JAR merely because its hash matches an official release.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import aliases, e4steam, game_wardrobe, lifecycle, loader_catalog, modfiles
from .build_queue import BuildStatus
from . import room_bridge, skin_components, skin_sync, skins, version_ids

PLAN = ".blockharbor-loader-plan.json"
RECEIPT = ".blockharbor-builtins.json"
_LOADERS = frozenset({"fabric", "quilt", "forge", "neoforge"})
_LOCK = threading.RLock()
_MAX_RECORD = 64 * 1024


def supported(version, loader):
    return bool(e4steam.support(version, loader) or aliases.skin_release(version, loader)
                or game_wardrobe.provider(version, loader))


def _ordinary(path, *, missing=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing:
            return None
        raise
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or path.resolve() != path or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
        raise ValueError("Файлы подготовки встроенных модов перенаправлены. Файлы сохранены.")
    return info


def _read(instance, name):
    path = instance / name
    info = _ordinary(path, missing=True)
    if info is None:
        return None, None
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _MAX_RECORD:
        raise ValueError("Повреждена запись подготовки встроенных модов.")
    with path.open("rb") as stream:
        raw = stream.read(_MAX_RECORD + 1)
    try:
        value = json.loads(raw) if len(raw) <= _MAX_RECORD else None
    except (ValueError, RecursionError) as error:
        raise ValueError("Повреждена запись подготовки встроенных модов.") from error
    if not isinstance(value, dict):
        raise ValueError("Повреждена запись подготовки встроенных модов.")
    return value, raw


def _write(instance, name, value, expected):
    path = instance / name
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(raw) > _MAX_RECORD:
        raise ValueError("Список встроенных модов слишком велик.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=instance, prefix=".builtin-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
        with lifecycle.guard():
            info = _ordinary(path, missing=True)
            if ((info is not None) != (expected is not None)
                    or (info is not None and (info.st_size != len(expected) or path.read_bytes() != expected))):
                raise ValueError("План встроенных модов изменился во время подготовки. Повтори операцию.")
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return raw


def _plan(instance):
    value, raw = _read(instance, PLAN)
    if value is not None and (
        value.get("format") != "BlockHarborLoaderPlan/1"
        or not version_ids.valid(value.get("version"))
        or not isinstance(value.get("loader"), str)
        or value.get("loader") not in _LOADERS
        or not version_ids.valid(value.get("loaderVersion"))
    ):
        raise ValueError("Повреждён план загрузчика встроенных модов.")
    return value, raw


def planned_pin(instance, version, loader):
    """A requested loader version only; never an installation-success receipt."""
    if loader not in _LOADERS:
        return None
    value, _ = _plan(Path(instance).resolve())
    if value and (value["version"], value["loader"]) == (version, loader):
        return value["loaderVersion"]
    return None


def _resolve_pin(root, instance, version, loader):
    installed, _ = _read(instance, ".blockharbor-install.json")
    if installed and (installed.get("version"), installed.get("loader")) == (version, loader):
        pin = installed.get("loader_version")
        if pin:
            return version_ids.validate(pin)
    pin = planned_pin(instance, version, loader)
    if pin:
        return pin
    cache = root / "game-cache"
    loader_catalog.require_supported(cache, version, loader)
    if loader in {"fabric", "quilt"}:
        # Fetch only the vendor's bounded launcher metadata. No Minecraft,
        # libraries, assets or Java are downloaded by this metadata resolver.
        from . import game
        return game._meta_profile(cache, version, loader, None)[1]
    if loader == "forge":
        return version_ids.validate(loader_catalog.forge_coordinate(cache, version).partition("-")[2])
    if loader == "neoforge":
        return version_ids.validate(loader_catalog.latest_neoforge(cache, version))
    raise ValueError("Для выбранного загрузчика нет подготовки встроенных модов.")


def _cosmetic_assets(version, loader):
    rows = []
    receiver = aliases.skin_release(version, loader)
    if receiver is not None:
        rows.append((receiver, "skin-loader"))
    backend = game_wardrobe.provider(version, loader)
    if backend == "quickskin":
        assets, _ = game_wardrobe._quickskin_assets(version, loader)
        rows.extend((asset, "wardrobe") for asset in assets)
    elif backend == "skinss":
        entry = skin_sync._CATALOG[f"{loader}/{version}"]
        rows.extend((skin_components.release(key), "wardrobe") for key in entry["dependencies"])
        rows.append((aliases.ModRelease("Skinss+", frozenset({"skinss"}), entry["url"],
                                       entry["size"], entry["sha512"]), "wardrobe"))
    return rows


# Stored inside mods so a transaction that removes a file records that choice
# atomically. Build backups, restoration and concurrent game slots use the
# same section. This file only inhibits automatic downloads; it never grants
# ownership, selects an executable, or relaxes any digest check.
OMISSIONS = ".blockharbor-omissions.json"


def _choices(version, loader):
    # The Steam and wardrobe providers may pin different versions of the
    # same Fabric API. One user choice must apply to both download paths.
    for asset in e4steam._plan(version, loader):
        yield asset.filename, "steam:" + asset.role, "steam", e4steam._MOD_IDS[asset.role]
    if room_bridge.supported(version, loader):
        yield room_bridge.FILENAME, "bridge", "bridge", {"blockharbor_room_status"}
    for asset, component in _cosmetic_assets(version, loader):
        if asset.mod_ids & e4steam._MOD_IDS["fabric-api"]:
            yield asset.filename, "steam:fabric-api", component, e4steam._MOD_IDS["fabric-api"]
        else:
            yield asset.filename, "skin:" + ",".join(sorted(asset.mod_ids)), component, asset.mod_ids


def _selected_keys(choices, names, ids):
    return {key for name, key, _, aliases in choices
            if name.casefold() in names or not aliases.isdisjoint(ids)}


def _omissions(mods):
    value, raw = _read(mods, OMISSIONS)
    if value is None:
        return set(), raw
    keys = value.get("skip")
    if (value.get("format") != "BlockHarborOmissions/1" or not isinstance(keys, list)
            or len(keys) > 128 or any(not isinstance(key, str) or len(key) > 512 for key in keys)):
        raise ValueError("Повреждена запись подготовки встроенных модов.")
    return set(keys), raw


def remember_removals(stage, version, loader, rows):
    """Update only a private staged copy, before its transactional publication."""
    selected = {row["filename"].casefold() for row in rows}
    ids = {mid for row in rows for mid in row["ids"]}
    keys = _selected_keys(_choices(version, loader), selected, ids)
    if keys:
        mods = Path(stage) / "mods"
        _ordinary(mods)
        previous, raw = _omissions(mods)
        _write(mods, OMISSIONS, {"format": "BlockHarborOmissions/1",
                                 "skip": sorted(previous | keys)}, raw)


def omitted(instance, version, loader):
    """A disabled file or an intentional removal wins over automatic repair."""
    mods = Path(instance).resolve() / "mods"
    if _ordinary(mods, missing=True) is None:
        return set()
    keys, _ = _omissions(mods)
    choices = list(_choices(version, loader))
    if not choices:
        return set()
    enabled, disabled, disabled_ids = set(), set(), set()
    with os.scandir(mods) as entries:
        for entry in entries:
            name = entry.name.casefold()
            if name.endswith(".jar"):
                enabled.add(name)
            elif name.endswith(".jar.disabled"):
                disabled.add(name[:-9])
                # A launcher update can change the pinned JAR name. Respect
                # disabled previous releases too. Metadata can only opt out.
                if (entry.is_file(follow_symlinks=False)
                        and not getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400):
                    path = mods / entry.name
                    disabled_ids.update(modfiles.mod_info(path, modfiles.file_stamp(path))[0])
    skipped = (keys - _selected_keys(choices, enabled, set())) | _selected_keys(choices, disabled, disabled_ids)
    return {component for _, key, component, _ in choices if key in skipped}


def verified_component(path, version, loader):
    """Classify a disabled or partial set without trusting its filename alone."""
    name = path.name.removesuffix(".disabled")
    if name == room_bridge.FILENAME and room_bridge.supported(version, loader):
        return room_bridge._verified(path)
    for asset in e4steam._plan(version, loader):
        if asset.filename == name and e4steam._verified(path, asset):
            return True
    for asset, _ in _cosmetic_assets(version, loader):
        if asset.filename == name and skin_components.matches(path, asset):
            return True
    return False


def _receipt(instance):
    value, raw = _read(instance, RECEIPT)
    if value is None:
        return None, raw
    if (value.get("format") != "BlockHarborBuiltins/1"
            or not version_ids.valid(value.get("version")) or not isinstance(value.get("loader"), str)
            or value.get("loader") not in _LOADERS
            or not isinstance(value.get("files"), list) or len(value["files"]) > 64):
        raise ValueError("Повреждена квитанция встроенных модов.")
    names = set()
    for row in value["files"]:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or Path(row["name"]).name != row["name"] or any(c in row["name"] for c in "\\/:\0")
                or not row["name"].lower().endswith(".jar") or row["name"].casefold() in names
                or type(row.get("size")) is not int or not 0 < row["size"] <= 64 * 1024 * 1024
                or not isinstance(row.get("sha512"), str) or not re.fullmatch(r"[a-f0-9]{128}", row["sha512"])
                or row.get("component") not in {"skin-loader", "wardrobe"}):
            raise ValueError("Повреждена квитанция встроенных модов.")
        names.add(row["name"].casefold())
    return value, raw


def _matches_receipt(instance, row):
    path = instance / "mods" / row["name"]
    info = _ordinary(path, missing=True)
    return bool(info and stat.S_ISREG(info.st_mode) and info.st_size == row["size"]
                and modfiles.file_hash(path, modfiles.file_stamp(path), "sha512") == row["sha512"])


def managed_files(instance, version, loader, entries=None):
    """Exact recorded originals only; repeated hash reads use the file-stamp cache."""
    if instance is None:
        return set()
    instance = Path(instance).resolve()
    try:
        record, _ = _receipt(instance)
        if not record or (record["version"], record["loader"]) != (version, loader):
            return set()
        _ordinary(instance / "mods")
        sizes = {row["name"]: row["size"] for row in entries} if entries is not None else None
        expected = {(asset.filename, asset.size, asset.sha512, component)
                    for asset, component in _cosmetic_assets(version, loader)}
        return {row["name"] for row in record["files"]
                if (row["name"], row["size"], row["sha512"], row["component"]) in expected
                and (sizes is None or sizes.get(row["name"]) == row["size"])
                and _matches_receipt(instance, row)}
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, TypeError, KeyError):
        return set()


def require_loader(instance, version, loader, actual_loader_version):
    """Fail before launching an incompatible preinstalled wardrobe component.

    The plan also protects an interrupted first preparation whose JAR transaction
    completed before its ownership receipt could be written. A plan alone never
    grants ownership of a file and never claims that a loader was installed.
    """
    if loader not in _LOADERS:
        return
    instance = Path(instance).resolve()
    plan, _ = _plan(instance)
    receipt, _ = _receipt(instance)
    if plan is None and receipt is None:
        return
    rows = skin_components.inventory(instance)
    active = [(path, ids) for path, ids, _ in rows if path.suffix.lower() == ".jar"]
    selectors = {mid for _, ids in active for mid in ids & {"quickskin", "skinss"}}
    if not selectors:
        return
    if len(selectors) != 1:
        raise skins.SkinError("В сборке включены два компонента смены скина. Проверь список модов перед запуском.")
    backend = "quickskin" if "quickskin" in selectors else "skinss"
    if (backend == "quickskin" and game_wardrobe.quickskin_release(version, loader) is None
            or backend == "skinss" and not skin_sync.support(version, loader)):
        raise skins.SkinError("Встроенный гардероб не соответствует версии сборки. Файлы сохранены; проверь список модов.")
    game_wardrobe._require_loader(version, loader, backend, actual_loader_version)
    receivers = game_wardrobe._receiver(instance, version, loader, backend, loader_version=actual_loader_version)
    if not receivers:
        raise skins.SkinError("Комплект встроенного гардероба неполон. Повтори подготовку сборки перед запуском.")
    incoming = {path.name: path for path in receivers}
    existing = {path.name: path for path, _ in active if path.name not in incoming}
    skin_components._preflight(version, loader, actual_loader_version, existing, incoming)


# The keys are pinned catalog digests, never filenames supplied by an archive.
_DOWNLOAD_LOCKS = {}
_STALL_SECONDS = 25


class _Transfer:
    """Share progress with waiters, without treating a waiting thread as progress."""
    commit_started = False

    def __init__(self):
        self.lock = threading.Lock()
        self.latest = None
        self.owner = None

    def __call__(self, message):
        lifecycle.check()
        now = time.monotonic()
        if not self.latest or self.latest[1] != message:
            self.changed = now
        elif now - self.changed > 60:
            raise ValueError("Слишком медленная загрузка. Проверь соединение и нажми «Повторить».")
        self.latest = (now, message)
        self.owner(message)


def cached_component(root, asset):
    """Read a verified creation download when Play repairs a missing receiver."""
    cache = root / "component-cache"
    if not _ordinary(cache, missing=True):
        return None
    target = cache / (asset.sha512 + ".jar")
    info = _ordinary(target, missing=True)
    if not info or not stat.S_ISREG(info.st_mode) or info.st_size != asset.size:
        return None
    try:
        with target.open("rb") as stream:
            raw = stream.read(asset.size + 1)
    except FileNotFoundError:
        return None
    if len(raw) == asset.size and hashlib.sha512(raw).hexdigest() == asset.sha512:
        return raw
    return None


def _fetch_component(root, asset, steam, status):
    digest = asset.digest if steam else asset.sha512
    with _LOCK:
        transfer = _DOWNLOAD_LOCKS.setdefault(digest, _Transfer())
    seen = None
    while not transfer.lock.acquire(timeout=0.1):
        lifecycle.check()
        latest = transfer.latest
        if latest and latest != seen:
            status(latest[1])
            seen = latest
    try:
        lifecycle.check()
        transfer.owner = status
        if steam:
            e4steam._obtain(asset, root / "steam-mod-cache", transfer)
            return None
        cache = root / "component-cache"
        cache.mkdir(exist_ok=True)
        target = cache / (digest + ".jar")
        raw = cached_component(root, asset)
        if raw is not None:
            return raw
        transfer("Загружаем компоненты…")
        raw = aliases._download(asset, progress=transfer)
        stream = tempfile.NamedTemporaryFile(dir=cache, suffix=".part", delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(raw)
            with lifecycle.guard():
                os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        return raw
    finally:
        transfer.latest = transfer.owner = None
        transfer.lock.release()


def _prefetch(root, instance, version, loader, status):
    """One bounded group per build. A blocked DNS lookup cannot keep a slot forever."""
    skip = omitted(instance, version, loader)
    steam = [] if "steam" in skip else e4steam._plan(version, loader)
    mods = instance / "mods"
    assets = [(a, True) for a in steam if not e4steam._verified(mods / a.filename, a)]
    # The Steam set already includes the loader's Fabric API. The wardrobe
    # installer still validates the installed file against the receiver bounds.
    includes_api = any(a.role == "fabric-api" for a in steam)
    for asset, component in _cosmetic_assets(version, loader):
        if (component in skip or asset.title == "Skinss+"
                or includes_api and asset.mod_ids & e4steam._MOD_IDS["fabric-api"]
                or skin_components.matches(mods / asset.filename, asset)):
            continue
        assets.append((asset, False))
    scope = lifecycle.CancellationScope()
    detach = lifecycle.current_scope().on_cancel(scope.cancel)
    ready = {}
    try:
        with lifecycle.bind(scope):
            pool = lifecycle.Executor(max_workers=4, thread_name_prefix="bh-components")
            try:
                futures = {pool.submit(_fetch_component, root, a, steam, status): a for a, steam in assets}
                meta = pool.submit(_resolve_pin, root, instance, version, loader)
                pending = set(futures) | {meta}
                while pending:
                    lifecycle.check()
                    done, pending = concurrent.futures.wait(pending, timeout=0.25,
                        return_when=concurrent.futures.FIRST_COMPLETED)
                    if not done and time.monotonic() - status.updated > _STALL_SECONDS:
                        raise ValueError("Нет ответа от сервера загрузки. Проверь соединение и нажми «Повторить».")
                    for future in done:
                        lifecycle.check()
                        result = future.result()
                        if future is not meta and result is not None:
                            ready[futures[future].sha512] = result
                return meta.result(), ready
            finally:
                scope.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
    finally:
        detach()


@contextmanager
def _installation(root, instance, version, loader, status):
    if not isinstance(status, BuildStatus):
        with _LOCK:
            yield None
        return
    pin, ready = _prefetch(root, instance, version, loader, status)
    status.commit()
    _ordinary(instance)
    with _LOCK:
        token = aliases._prepared.set(ready)
        try:
            yield pin
        finally:
            aliases._prepared.reset(token)


def prepare(root, instance, version, loader, status=lambda _: None):
    """Download original components into an idle new/starter build, with a plan."""
    lifecycle.check()
    version_ids.validate(version)
    root, instance = Path(root).resolve(), Path(instance).resolve()
    if not supported(version, loader):
        return {"supported": False, "prepared": False, "loaderVersion": None, "files": []}
    _ordinary(root)
    _ordinary(instance)
    with _installation(root, instance, version, loader, status) as prepared_pin:
        lifecycle.check()
        prior, receipt_raw = _receipt(instance)
        if prior and (prior["version"], prior["loader"]) != (version, loader):
            raise ValueError("Встроенные моды подготовлены для другой сборки. Файлы сохранены.")
        pin = prepared_pin or _resolve_pin(root, instance, version, loader)
        if prepared_pin and planned_pin(instance, version, loader) not in {None, prepared_pin}:
            raise ValueError("Версия загрузчика изменилась. Повтори подготовку.")
        skip = omitted(instance, version, loader)
        backend = None if "wardrobe" in skip else game_wardrobe.provider(version, loader)
        if backend:
            game_wardrobe._require_loader(version, loader, backend, pin)
        _, prior_plan = _plan(instance)
        _write(instance, PLAN, {"format": "BlockHarborLoaderPlan/1", "version": version,
                               "loader": loader, "loaderVersion": pin}, prior_plan)
        owned = {row["name"]: row for row in (prior or {}).get("files", [])
                 if _matches_receipt(instance, row)}
        expected = {asset.filename: (asset, component) for asset, component in _cosmetic_assets(version, loader)}

        def remember(paths, before):
            nonlocal receipt_raw
            for path in paths:
                if path.name.casefold() in before or path.name not in expected:
                    continue
                asset, component = expected[path.name]
                if skin_components.matches(path, asset):
                    owned[path.name] = {"name": path.name, "size": asset.size,
                                        "sha512": asset.sha512, "component": component}
            receipt_raw = _write(instance, RECEIPT, {"format": "BlockHarborBuiltins/1", "version": version,
                                "loader": loader, "loaderVersion": pin,
                                "files": sorted(owned.values(), key=lambda row: row["name"])}, receipt_raw)

        if "steam" not in skip and e4steam.support(version, loader):
            e4steam.ensure_if_supported(instance, version, loader, status, cache_dir=root / "steam-mod-cache")
            if "bridge" not in skip:
                with lifecycle.guard():
                    room_bridge.prepare(instance, version, loader)
        receiver = aliases.skin_release(version, loader)
        if receiver and "skin-loader" not in skip:
            rows = skin_components.inventory(instance)
            if any(path.name.lower().endswith(".jar.disabled")
                   and (ids & receiver.mod_ids or path.name.casefold() == (receiver.filename + ".disabled").casefold())
                   for path, ids, _ in rows):
                raise skins.SkinError("CustomSkinLoader отключён в сборке. Файл сохранён; включи его в списке модов.")
            before = {path.name.casefold() for path, _, _ in rows}
            status("Готовим встроенный CustomSkinLoader…")
            target = aliases.ensure_skin_support(instance, version, loader)
            remember([target], before)
        if backend:
            before = {path.name.casefold() for path, _, _ in skin_components.inventory(instance)}
            targets = game_wardrobe._receiver(instance, version, loader, backend, install=True,
                                              status=status, loader_version=pin)
            remember(targets or [], before)
        elif receipt_raw is None:
            remember([], set())
        require_loader(instance, version, loader, pin)
        return {"supported": True, "prepared": True, "loaderVersion": pin,
                "files": sorted(managed_files(instance, version, loader))}
