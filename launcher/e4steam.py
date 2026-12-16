"""Install actual upstream e4steam branch builds and their pinned dependencies."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import zipfile
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request

from . import lifecycle, product

from .modfiles import file_hash as _file_hash
from .modfiles import file_stamp as _file_stamp
from .modfiles import mod_info as _mod_info
from .modfiles import publish_new as _publish
from .modfiles import metadata_zip, read_descriptor
from .tls import certificate_message
from .transfers import open_https
from .version import VERSION

_HERE = Path(__file__).resolve().parent
_BUNDLED = _HERE.parent / "bundled" / "e4steam"
_CATALOG = json.loads((_HERE / "e4steam_catalog.json").read_text(encoding="utf-8"))
CORE_VERSION = _CATALOG["core"]
ADDON_VERSION = _CATALOG["addon"]
RETRO_CORE_VERSION = _CATALOG["retro_core"]
RUNTIME_APP_ID = _CATALOG["runtime_app_id"]
_LOCK = threading.RLock()
_TITLES = {"core": "e4steam", "addon": "Public Servers", "fabric-api": "Fabric API", "unimixins": "UniMixins"}
_MOD_IDS = {
    "core": {"e4steam", "e4steam_minecraft"},
    "addon": {"e4steam_public_servers"},
    "fabric-api": {"fabric-api", "fabric", "quilted_fabric_api"},
    "unimixins": {"unimixins", "unimixins-mixin", "unimixins-compat", "mixingasm",
                  "gasstation", "spongemixins", "mixinbooterlegacy", "gtnhmixins", "mixinextras"},
}
_DOWNLOAD_HOSTS = frozenset({
    "github.com", "api.github.com", "release-assets.githubusercontent.com",
    "objects.githubusercontent.com", "cdn.modrinth.com",
})


def urlopen(request, *, timeout):
    """Use the shared verified trust store and restrict publisher redirects."""
    return open_https(request.full_url, _DOWNLOAD_HOSTS,
                      headers=dict(request.header_items()), timeout=timeout)


@dataclass(frozen=True)
class Asset:
    role: str
    filename: str
    size: int
    algorithm: str
    digest: str
    urls: tuple[str, ...]


def _numbers(version):
    return tuple(int(n) for n in version.split("."))


def _asset_data(role, data):
    digest_type = "sha256" if "sha256" in data else "sha512"
    urls = [data["url"]]
    if "github_asset_id" in data:
        repo = urlsplit(urls[0]).path.split("/releases/download/")[0]
        urls.append(
            f"https://api.github.com/repos{repo}/releases/assets/{data['github_asset_id']}"
        )
    return Asset(
        role,
        data["filename"],
        data["size"],
        digest_type,
        data[digest_type],
        tuple(urls),
    )


def _asset(role, key):
    return _asset_data(role, _CATALOG["files"][key])


def _matches(branch, version, loader):
    if loader not in branch["loaders"]:
        return False
    if "versions" in branch:
        return version in branch["versions"]
    return (version in _CATALOG["modern_versions"]
            and _numbers(branch["minimum"]) <= _numbers(version) <= _numbers(branch["maximum"]))


@lru_cache(maxsize=256)
def _plan(version, loader):
    if not isinstance(version, str) or not isinstance(loader, str):
        return ()
    assets = []
    for branch in _CATALOG["branches"]:
        if _matches(branch, version, loader):
            if branch["asset"] not in _CATALOG["files"]:
                return ()
            assets.append(_asset(branch["role"], branch["asset"]))
            for role, key in branch.get("dependencies", {}).items():
                if key not in _CATALOG["files"]:
                    return ()
                assets.append(_asset(role, key))
    roles = [a.role for a in assets]
    if roles.count("core") != 1 or len(roles) != len(set(roles)):
        return ()
    if loader in ("fabric", "quilt"):
        api = _CATALOG["fabric_api"].get(version)
        if api not in _CATALOG["files"]:
            return ()
        assets.append(_asset("fabric-api", api))
    return tuple(assets)


def support(version: str, loader: str) -> bool:
    return bool(_plan(version, loader))


def release_info(version: str, loader: str):
    """Artifact availability is separate from a real two-PC acceptance result."""
    plan = _plan(version, loader)
    branch = next((b for b in _CATALOG["branches"]
                   if b["role"] == "core" and _matches(b, version, loader)), None) if plan else None
    return {"coreVersion": branch["version"] if branch else "",
            "addonVersion": ADDON_VERSION if any(a.role == "addon" for a in plan) else "",
            "family": branch.get("family", "") if branch else "",
            "buildBaseline": branch.get("build_baseline", "") if branch else "",
            "runtimeAppId": RUNTIME_APP_ID if plan else None,
            "artifactVerified": bool(plan), "twoClientAcceptance": "NOT_RUN"}


def compatibility(version: str, loader: str, *, acknowledged=False):
    """Describe bundled Steam support without downloading or inspecting an instance."""
    supported = support(version, loader)
    if not supported and product.game_features_enabled():
        from . import steam_lan
        if steam_lan.eligible(version, loader):
            return {**release_info(version, loader), "version": version, "loader": loader,
                    "supported": True, "reason": "steam-lan", "family": "steam-lan", "runtimeAppId": 480,
                    "canContinue": True, "acknowledged": acknowledged is True,
                    "message": "Steam через «Открыть для сети». Проверка на двух ПК ещё не выполнена."}
        if version not in steam_lan.FALLBACK_VERSIONS:
            acknowledged = True
    reason = "supported" if supported else "vanilla" if loader == "vanilla" else "unsupported"
    message = (
        "Для этой версии доступен авторский e4steam с автоматической установкой. Проверка игры на двух ПК ещё не выполнена."
        if supported else
        "В Vanilla нет встроенной игры через Steam. Можно продолжить без Steam, сохранив выбранную версию и загрузчик."
        if loader == "vanilla" else
        "Для этой версии и загрузчика нет проверенного совместимого комплекта Steam/e4steam. Можно продолжить без Steam."
    )
    return {**release_info(version, loader), "version": version, "loader": loader, "supported": supported,
            "canContinue": True, "reason": reason, "message": message,
            "acknowledged": acknowledged is True}


def notice_acknowledged(settings, pid, version, loader):
    return settings.get("steamNotice:" + pid) == version + "|" + loader


def notice_permission(params):
    allowed = params.get("allowWithoutSteam", False)
    if type(allowed) is not bool:
        raise ValueError("Подтверждение продолжения без Steam должно быть true или false.")
    return allowed


def acknowledge_notice(store, pid, version, loader):
    if not support(version, loader):
        store.set("steamNotice:" + pid, version + "|" + loader)


def protected_names(version: str, loader: str) -> frozenset[str]:
    return frozenset(
        a.filename for a in _plan(version, loader) if a.role != "fabric-api"
    )


def _mods_folder(instance):
    parent = Path(instance).resolve()
    mods = parent / "mods"
    if mods.resolve() != mods:
        raise ValueError(
            "Папка модов находится за пределами сборки или перенаправлена."
        )
    return mods


def _verified(file, asset):
    if not file.is_file() or file.is_symlink():
        return False
    stamp = _file_stamp(file)
    return (
        stamp[0] == asset.size
        and _file_hash(file, stamp, asset.algorithm) == asset.digest
    )


def _compatible_unimixins(path):
    """Reuse an installed aggregate dependency; never add duplicate Mixin providers."""
    try:
        with metadata_zip(path) as jar:
            data = read_descriptor(jar, "mcmod.info")
        for mod in data.get("modList", []) if data else ():
            value = mod.get("version", "")
            if (mod.get("modid") == "unimixins" and mod.get("mcversion") == "1.7.10"
                    and isinstance(value, str) and re.fullmatch(r"\d+\.\d+\.\d+", value)
                    and _numbers(value) >= (0, 1, 20)):
                return True
    except (OSError, ValueError, TypeError, zipfile.BadZipFile, RuntimeError, zlib.error):
        pass
    return False


def _previous_asset(asset):
    for key, data in _CATALOG.get("superseded_core", {}).items():
        current = _CATALOG["files"].get(key, {})
        if asset.role == "core" and current.get("filename") == asset.filename:
            return _asset_data("core", data)
    return None


def _active_files(mods, assets, version, loader, *, replacements=None):
    """Map each expected component to an existing compatible jar, detecting duplicates."""
    active = {}
    seen = {}
    retro = release_info(version, loader)["family"] == "retro"
    if not mods.exists():
        return active
    for file in mods.iterdir():
        if file.suffix.lower() != ".jar" or not file.is_file():
            continue
        ids, mod_version = _mod_info(file, _file_stamp(file))
        if retro and ids.intersection({"e4steam_public_servers", "blockharbor_room_status"}):
            raise ValueError(
                f"В ретро-сборке остался несовместимый аддон e4steam: {file.name}. "
                "Ретро-ядро не содержит Addon API. Сохрани этот JAR вне папки mods и повтори запуск."
            )
        for asset in assets:
            named = file.name.casefold() == asset.filename.casefold()
            if not named and not ids.intersection(_MOD_IDS[asset.role]):
                continue
            title = _TITLES[asset.role]
            if asset.role in seen:
                raise ValueError(
                    f"В сборке две версии {title}: {seen[asset.role].name} и {file.name}. Оставь один совместимый JAR."
                )
            seen[asset.role] = file
            same_game = bool(re.search(rf"(?:\+|-){re.escape(version)}$", mod_version))
            expected_id = "fabric-api" if _numbers(version) >= (26, 1) else "fabric"
            compatible_api = (
                asset.role == "fabric-api"
                and not named
                and not file.is_symlink()
                and expected_id in ids
                and (loader == "quilt" or "quilted_fabric_api" not in ids)
                and same_game
            )
            compatible_unimixins = (asset.role == "unimixins" and not file.is_symlink()
                                    and _compatible_unimixins(file))
            previous = _previous_asset(asset)
            if previous is not None and _verified(file, previous):
                if replacements is not None:
                    replacements[asset.role] = (file, previous)
                continue
            if not compatible_api and not compatible_unimixins and not _verified(file, asset):
                raise ValueError(
                    f"В сборке уже есть другой файл {title}: {file.name}. Чтобы установить встроенную версию, "
                    "перемести конфликтующий JAR из папки mods и повтори."
                )
            active[asset.role] = file
    return active


def _backup_previous(instance_dir, candidates):
    """Back up only recognized old pins before replacing them, preserving filenames."""
    if not candidates:
        return []
    root = Path(instance_dir).resolve()
    parent = root / "blockharbor-backups" / "steam"
    if parent.resolve() != parent:
        raise ValueError("Папка резервных копий e4steam перенаправлена. Проверь папку сборки.")
    parent.mkdir(parents=True, exist_ok=True)
    saved = Path(tempfile.mkdtemp(prefix="core-upgrade-", dir=parent))
    backups = []
    for path, old in candidates.values():
        if not _verified(path, old):
            raise ValueError("Прежний e4steam изменился во время обновления. Повтори подготовку.")
        backup = saved / path.name
        shutil.copyfile(path, backup)
        if not _verified(backup, old):
            raise ValueError("Не удалось проверить резервную копию прежнего e4steam.")
        backups.append((path, backup, old))
    return backups


def installed(instance_dir, version: str, loader: str, *, sizes=None) -> bool:
    assets = _plan(version, loader)
    if not assets or (
        sizes is not None
        and any(a.size not in sizes for a in assets if a.role != "fabric-api")
    ):
        return False
    try:
        return len(
            _active_files(_mods_folder(instance_dir), assets, version, loader)
        ) == len(assets)
    except (ValueError, OSError):
        return False


def _obtain(asset, cache, status):
    lifecycle.check()
    bundled = _BUNDLED / asset.filename
    if _verified(bundled, asset):
        return bundled
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / (asset.digest + ".jar")
    if _verified(target, asset):
        return target
    title = _TITLES[asset.role]
    if asset.role == "core" and product.game_features_enabled():
        from . import builtin_pack
        raw = builtin_pack.lookup(asset.size, asset.digest, asset.algorithm)
        if raw is not None:
            stream = tempfile.NamedTemporaryFile(dir=cache, suffix=".part", delete=False)
            temp = Path(stream.name)
            try:
                with stream:
                    stream.write(raw)
                with lifecycle.guard():
                    os.replace(temp, target)
                return target
            finally:
                temp.unlink(missing_ok=True)
    if getattr(status, "commit_started", False) is True:
        raise ValueError(f"После загрузки изменился файл {title}. Повтори подготовку.")
    preparing = getattr(status, "commit_started", None) is False
    headers = {"User-Agent": f"BlockHarbor/{VERSION}", "Accept": "application/octet-stream"}
    attempts = list(asset.urls)
    reason = "Проверь соединение с сервером загрузки."
    for number, url in enumerate(attempts):
        lifecycle.check()
        status(
            f"Загружаем {title} для Steam…"
            if number == 0
            else f"Повторяем загрузку {title}…"
        )
        tmp = None
        retry = False
        try:
            with tempfile.NamedTemporaryFile(
                dir=cache, suffix=".part", delete=False
            ) as out:
                tmp = Path(out.name)
                with lifecycle.response(urlopen(Request(url, headers=headers), timeout=9 if preparing else 40)) as source:
                    remaining = asset.size
                    while remaining:
                        block = (source.read1(min(65536, remaining)) if preparing
                                 else source.read(min(256 * 1024, remaining)))
                        if not block:
                            break
                        out.write(block)
                        remaining -= len(block)
                        if preparing:
                            status(f"{title} · {(asset.size - remaining) * 100 // asset.size} %")
                    if remaining:
                        raise EOFError
                    if source.read(1):
                        reason = (
                            "Размер загрузки отличается от опубликованного размера."
                        )
                        continue
            if not _verified(tmp, asset):
                reason = "Контрольная сумма файла не совпадает с опубликованной."
                continue
            with lifecycle.guard():
                os.replace(tmp, target)
            return target
        except HTTPError as exc:
            exc.close()
            if exc.code == 407:
                reason = "Прокси требует авторизации. Проверь учётные данные в настройках сети."
                break
            reason = f"Сервер загрузки вернул HTTP {exc.code}."
            retry = exc.code in (408, 429, 500, 502, 503, 504)
        except (EOFError, http.client.IncompleteRead, ConnectionError, TimeoutError):
            reason = (
                "Передача прервалась. Проверь маршрут к серверу загрузки и повтори."
            )
            retry = True
        except URLError as exc:
            if "407" in str(exc.reason):
                reason = "Прокси требует авторизации. Проверь учётные данные в настройках сети."
                break
            if message := certificate_message(exc):
                reason = message
                # A different, catalogue-pinned official endpoint may have a
                # valid chain. It still uses mandatory TLS and file hashes;
                # never repeat this endpoint with weaker certificate checks.
            else:
                reason = "Сервер загрузки недоступен. Проверь интернет и настройки прокси для приложений."
                retry = True
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        # A mirror may already succeed on its first try. Retry the failed
        # endpoint once for a temporary transport error.
        if retry and number < len(asset.urls) and (not preparing or len(asset.urls) == 1):
            attempts.append(url)
    raise ValueError(f"Не удалось получить проверенный {title}. {reason}")


def ensure_if_supported(
    instance_dir, version: str, loader: str, status=lambda _: None, *, cache_dir=None
) -> list[Path]:
    """Steam is optional for Minecraft; actual preparation errors still propagate."""
    if not support(version, loader):
        if not product.game_features_enabled():
            status("Для выбранной версии встроенный Steam недоступен. Продолжаем без Steam.")
        return []
    return ensure(instance_dir, version, loader, status, cache_dir=cache_dir)


def ensure(
    instance_dir, version: str, loader: str, status=lambda _: None, *, cache_dir=None
) -> list[Path]:
    """Prepare one verified set, backing up only exact known previous core pins."""
    assets = _plan(version, loader)
    if not assets:
        raise ValueError(
            f"Для Minecraft {version} · {loader} нет подходящего комплекта e4steam."
        )
    mods = _mods_folder(instance_dir)
    cache = (
        Path(cache_dir)
        if cache_dir is not None
        else Path(instance_dir).resolve().parent / ".blockharbor-steam-cache"
    )
    with _LOCK:
        mods.mkdir(parents=True, exist_ok=True)
        active = _active_files(mods, assets, version, loader)
        missing = [asset for asset in assets if asset.role not in active]
        if not missing:
            return [active[asset.role] for asset in assets]
        with tempfile.TemporaryDirectory(
            dir=mods, prefix=".blockharbor-steam-"
        ) as temp:
            stage = Path(temp)
            staged = {}
            for asset in missing:
                payload = _obtain(asset, cache, status)
                part = stage / asset.role
                shutil.copyfile(payload, part)
                if not _verified(part, asset):
                    raise ValueError(
                        f"Файл {_TITLES[asset.role]} изменился во время копирования. Повтори подготовку."
                    )
                staged[asset.role] = part
            # A user may have imported a jar while a large dependency was downloading.
            replacements = {}
            active = _active_files(mods, assets, version, loader, replacements=replacements)
            if any(a.role not in active and a.role not in staged for a in assets):
                raise ValueError(
                    "Во время подготовки изменилось содержимое папки mods. Повтори запуск."
                )
            with lifecycle.guard():
                backups = _backup_previous(instance_dir, replacements)
                written = []
                removed = []
                try:
                    for old_path, backup, old in backups:
                        if not _verified(old_path, old):
                            raise ValueError("Прежний e4steam изменился во время обновления. Повтори подготовку.")
                        old_path.unlink()
                        removed.append((old_path, backup, old))
                    for asset in missing:
                        if asset.role in active:
                            continue
                        output = mods / asset.filename
                        _publish(staged[asset.role], output)
                        written.append((output, asset))
                        active[asset.role] = output
                except (OSError, ValueError):
                    for file, asset in reversed(written):
                        if _verified(file, asset):
                            file.unlink()
                    for old_path, backup, old in reversed(removed):
                        if not old_path.exists() and not old_path.is_symlink():
                            rollback = stage / "previous-core"
                            shutil.copyfile(backup, rollback)
                            if _verified(rollback, old):
                                _publish(rollback, old_path)
                    raise
                if backups:
                    status("e4steam обновлён. Прежний проверенный JAR сохранён в blockharbor-backups/steam.")
        return [active[asset.role] for asset in assets]
