"""Expose saved skins to real in-game selectors, without rewriting a live config.

Skinss+ exposes commands; only its verified Fabric 1.20.1/1.20.2 builds also
contain a /skinss menu. Quick Skin 5.0.2 watches its upload directory while its
menu is open and applies selections through its renderer. Copying a PNG makes
a choice available; it does not claim the player has already changed skin.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tempfile
import threading
import uuid
from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from . import aliases, compatibility, lifecycle, modfiles, skin_components, skin_sync, skins

_LOCK = threading.RLock()
_MARKER = ".blockharbor-wardrobe.json"
_MAX_MARKER = 128 * 1024
_QUICKSKIN = aliases.ModRelease(
    "Quick Skin",
    frozenset({"quickskin"}),
    "https://cdn.modrinth.com/data/zAIE84Ch/versions/Y863HK0w/Quick%20Skin%20-%20NeoForge%20-%201.21.1-5.0.2.jar",
    6170718,
    "c61cde1fdfbfc25e270240d9aa9ad33d2b550393eca137ff1f4fd0ceb5797af53ddee2cd658df55caf7eaf954b65d61f5cbff740639afa42a2e6123276e94856",
)
_ARCHITECTURY = aliases.ModRelease(
    "Architectury API",
    frozenset({"architectury"}),
    "https://cdn.modrinth.com/data/lhGA9TYQ/versions/xGfBrBzj/architectury-13.0.12-neoforge.jar",
    584731,
    "286127f99708d1e2723e1dcc9104ebcab258f04db92040fc2394e5b7faf36d731ef3b84e592d94ec0d0f7f899eca84f806b1e012223da4894d4d8af5030ffe0f",
)


def quickskin_release(version, loader):
    """The exact reference-only JAR which archives may restore at next launch."""
    if (version, loader) == ("1.21.1", "neoforge"):
        return _QUICKSKIN
    row = skin_components.CATALOG["quickskin"].get(f"{loader}/{version}")
    return skin_components.release(row["file"]) if row else None


def provider(version, loader):
    if quickskin_release(version, loader) is not None:
        return "quickskin"
    if skin_sync.support(version, loader):
        return "skinss"
    return None


def requirements(version, loader, backend=None):
    backend = backend or provider(version, loader)
    catalog = skin_components.CATALOG["quickskin"] if backend == "quickskin" else skin_sync._CATALOG
    return tuple(catalog.get(f"{loader}/{version}", {}).get("requiredLoader", ()))


def interaction(version, loader, backend=None):
    backend = backend or provider(version, loader)
    if backend == "quickskin":
        return "menu"
    if backend == "skinss":
        return skin_sync._CATALOG[f"{loader}/{version}"]["interaction"]
    return "unavailable"


def _require_loader(version, loader, backend, loader_version):
    bounds = requirements(version, loader, backend)
    if not isinstance(loader_version, str) or not loader_version:
        raise skins.SkinError("Не удалось определить версию загрузчика для гардероба. Повтори запуск сборки после её подготовки.")
    if not all(skin_components.stable_match(loader_version, (bound,)) is True for bound in bounds):
        raise skins.SkinError(f"Для гардероба нужен {loader} {', '.join(bounds)}; в сборке {loader_version}. "
                              "Загрузчик не изменён.")


def _inside(instance, relative):
    path = instance / relative
    if path.resolve() != path or path.is_symlink():
        raise skins.SkinError("Папка гардероба в сборке перенаправлена. Проверь её перед синхронизацией.")
    return path


def _write(instance, target, data):
    # A cached receiver does not pass through a downloader's cancellation
    # checks. Serialize each small local publish with launcher shutdown too.
    with lifecycle.guard():
        skins._write_inside(instance, target, data)


def _matches(path, release):
    return skin_components.matches(path, release)


def _architectury_compatible(path):
    return skin_components.compatible_dependency(path, _ARCHITECTURY, "1.21.1", "neoforge", (">=13.0.6 <14",))


def _quickskin_assets(version, loader):
    spec = skin_components.CATALOG["quickskin"].get(f"{loader}/{version}")
    if spec is None:
        return (), {}
    if (version, loader) == ("1.21.1", "neoforge"):
        return (_ARCHITECTURY, _QUICKSKIN), {"architectury": (">=13.0.6 <14",)}
    assets = tuple(skin_components.release(key) for key in spec["dependencies"]) + (quickskin_release(version, loader),)
    return assets, {key: tuple(value) for key, value in spec["dependencyBounds"].items()}


def _quickskin_files(instance, version="1.21.1", loader="neoforge", *, install=False,
                     status=lambda _: None, loader_version=None, retire=None, fetch=None):
    assets, bounds = _quickskin_assets(version, loader)
    return skin_components.ensure(instance, version, loader, assets, install=install, status=status,
                                  dependency_bounds=bounds, conflicts=frozenset({"skinss"}),
                                  loader_version=loader_version, retire=retire, fetch=fetch)


def _owned_skinss(instance, version, loader, marker):
    """Hash alone is not ownership: require our matching wardrobe receipt too."""
    row = skin_sync._CATALOG.get(f"{loader}/{version}")
    if (not row or marker.get("provider") != "skinss" or marker.get("version") != version
            or marker.get("loader") != loader or marker.get("directory") != "config/skinss/skin"):
        return {}
    names = marker.get("receivers")
    if not isinstance(names, list) or not 1 <= len(names) <= 3:
        return {}
    active = [(path, ids) for path, ids, _ in skin_components.inventory(instance)
              if path.suffix.lower() == ".jar" and "skinss" in ids]
    if len(active) != 1 or active[0][0].name not in names or not skin_sync._matches(active[0][0], row):
        return {}
    asset = aliases.ModRelease("Skinss+", frozenset({"skinss"}), row["url"], row["size"], row["sha512"])
    return {active[0][0]: asset}


def _receiver(instance, version, loader, backend, *, install=False, status=lambda _: None,
              loader_version=None, retire=None, fetch=None):
    if backend == "quickskin":
        return _quickskin_files(instance, version, loader, install=install, status=status,
                                loader_version=loader_version, retire=retire, fetch=fetch)
    return skin_sync.receiver_files(instance, version, loader, install=install, status=status,
                                    loader_version=loader_version)


def _read_marker(instance):
    path = _inside(instance, _MARKER)
    if not path.exists():
        return {}
    if path.stat().st_size > _MAX_MARKER:
        raise skins.SkinError("Запись гардероба в сборке слишком велика.")
    try:
        value = json.loads(path.read_text("utf-8"))
    except (ValueError, UnicodeError, RecursionError) as error:
        raise skins.SkinError("Не удалось прочитать запись гардероба в сборке.") from error
    if not isinstance(value, dict) or value.get("schema") != 1 or not isinstance(value.get("files"), dict):
        raise skins.SkinError("Неизвестный формат гардероба в сборке.")
    return value


def _texture(source, model, backend):
    pixels = skin_sync._texture(source, model)
    if backend != "quickskin":
        return pixels
    # Quick Skin stores models by a hash of the entire PNG. A deterministic
    # ancillary field keeps Classic and Slim variants of identical pixels
    # separate in its catalog, without changing a single visible pixel.
    info = PngInfo()
    info.add_text("BlockHarborModel", model)
    output = io.BytesIO()
    with Image.open(io.BytesIO(pixels)) as image:
        image.save(output, format="PNG", pnginfo=info)
    return output.getvalue()


def _entries(root, wardrobe, current=None, *, backend=None):
    if not isinstance(wardrobe, list) or len(wardrobe) > 80:
        raise skins.SkinError("Проверь список сохранённых скинов.")
    entries = list(wardrobe)
    if current and current.get("digest") and not any(
            row.get("digest") == current["digest"] and row.get("model") == current.get("model") for row in entries):
        entries.insert(0, {"id": "current", "name": "Текущий скин", **current})
    result = {}
    for row in entries:
        lifecycle.check()
        sid, digest, model = row.get("id", ""), row.get("digest", ""), row.get("model", "classic")
        if not (isinstance(sid, str) and (sid == "current" or re.fullmatch(r"[a-f0-9]{32}", sid))
                and isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise skins.SkinError("Некорректная запись скина в гардеробе.")
        source = root / "skins" / (digest + ".png")
        if source.is_symlink() or source.resolve().parent != root / "skins":
            raise skins.SkinError("Файл скина перенаправлен за пределы гардероба.")
        # Validate every source before publishing any destination file.
        with source.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024 or hashlib.sha256(raw).hexdigest() != digest:
            raise skins.SkinError("Сохранённый файл скина изменён. Заново добавь его в гардероб.")
        pixels = _texture(raw, model, backend)
        checksum = hashlib.sha256(pixels).hexdigest()
        name = re.sub(r"[^\w -]", "_", str(row.get("name", "Скин")), flags=re.UNICODE).strip(" ._")[:40] or "Скин"
        filename = f"BH - {name} - {model} - {sid[:8]}-{checksum[:10]}.png"
        result[filename] = (pixels, checksum, model)
    return result


def _quickskin_models(instance, entries, *, selection=None, account_key=None):
    """Seed model choices before startup; never edit a running mod's settings."""
    path = _inside(instance, "config/skin-preferences.json")
    config_path = _inside(instance, "config/quickskin-client.json")
    values = []
    for file in (path, config_path):
        if file.exists():
            if file.stat().st_size > 1024 * 1024:
                raise skins.SkinError("Настройки гардероба в игре слишком велики.")
            try:
                data = json.loads(file.read_text("utf-8-sig"))
            except (ValueError, UnicodeError, RecursionError) as error:
                raise skins.SkinError("Не удалось прочитать настройки гардероба в игре.") from error
            if not isinstance(data, dict):
                raise skins.SkinError("Неизвестный формат настроек гардероба в игре.")
        else:
            data = {}
        values.append(data)
    data, config = values
    preferences = data.setdefault("preferences", {})
    if not isinstance(preferences, dict):
        raise skins.SkinError("Неизвестный формат моделей скинов в игре.")
    changed = False
    for _, checksum, model in entries.values():
        key = "sha256-" + checksum
        if key not in preferences:
            preferences[key] = {"modelType": model}
            changed = True
    config_changed = False
    if selection is not None and account_key:
        account = config.setdefault("accountSkins", {})
        choices = account.setdefault("skins", {}) if isinstance(account, dict) else None
        if not isinstance(choices, dict):
            raise skins.SkinError("Неизвестный формат выбора скинов Quick Skin.")
        config["activeSkinHash"] = selection
        choices[account_key] = selection
        config_changed = True
    if changed:
        _write(instance, path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())
        # Quick Skin's own merge adds missing models to its shared library while
        # preserving choices the player has made there. No external path access.
        config["sharedLibraryPreferencesMerged"] = False
        config_changed = True
    if config_changed:
        _write(instance, config_path, (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode())


def _selected_files(instance, backend, old):
    """Keep native selections, or all old copies if their config is unreadable."""
    relative = "config/quickskin-client.json" if backend == "quickskin" else "config/skinss/settings.json"
    path = _inside(instance, relative)
    if not path.exists():
        return set()
    try:
        if path.stat().st_size > 1024 * 1024:
            return set(old)
        data = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(data, dict):
            return set(old)
        if backend == "skinss":
            selected = data.get("selectedSkin")
            return {selected} if isinstance(selected, str) else set(old)
        hashes = {data.get("activeSkinHash", "")}
        accounts = data.get("accountSkins", {}).get("skins", {})
        if not isinstance(accounts, dict):
            return set(old)
        hashes.update(accounts.values())
        if any(not isinstance(value, str) for value in hashes):
            return set(old)
        return {name for name, checksum in old.items() if "sha256-" + checksum in hashes}
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return set(old)


def _skinss_selection(instance):
    """Preserve a selected local PNG when our owned legacy receiver is retired."""
    path = _inside(instance, "config/skinss/settings.json")
    if not path.exists():
        return None
    try:
        if path.stat().st_size > 1024 * 1024:
            raise ValueError("oversized")
        data = json.loads(path.read_text("utf-8-sig"))
        name = data.get("selectedSkin")
        if not name:
            return None
        if not isinstance(name, str) or Path(name).name != name or "\\" in name:
            raise ValueError("invalid selection")
        source = _inside(instance, "config/skinss/skin/" + name)
        if not source.exists():
            return None
        with source.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("oversized")
        model = data.get("skinModel", "slim" if data.get("slim") is True else "classic")
        pixels = _texture(raw, model, "quickskin")
    except (OSError, ValueError, TypeError, AttributeError, RecursionError) as error:
        raise skins.SkinError("Не удалось сохранить выбранный скин Skinss+. Прежний компонент и файлы оставлены без изменений.") from error
    checksum = hashlib.sha256(pixels).hexdigest()
    return f"BH - Skinss - {model} - current-{checksum[:10]}.png", (pixels, checksum, model)


def sync(root, instance, version, loader, wardrobe, *, current=None, install=False,
         running=False, status=lambda _: None, player_name=None, player_id=None, loader_version=None):
    backend = provider(version, loader)
    if backend is None:
        return {"supported": False, "ready": False}
    from . import builtin_mods
    if install and "wardrobe" in builtin_mods.omitted(instance, version, loader):
        return {"supported": True, "ready": False, "provider": backend,
                "warning": "Компонент гардероба отключён или удалён. Включи его в списке модов или установи заново."}
    if install and running:
        raise skins.SkinError("Подключить гардероб можно при следующем запуске сборки.")
    instance, root = Path(instance).resolve(), Path(root).resolve()
    with _LOCK:
        lifecycle.check()
        prior = _read_marker(instance)
        owned = _owned_skinss(instance, version, loader, prior) if backend == "quickskin" else {}
        # A running legacy selector keeps receiving PNGs. Its proven managed
        # JAR is migrated only in the next launch transaction, never live.
        if owned and not install:
            backend = "skinss"
        if install:
            _require_loader(version, loader, backend, loader_version)
        files = _entries(root, wardrobe, current, backend=backend)
        native_selection = _skinss_selection(instance) if owned and install else None
        if native_selection:
            files[native_selection[0]] = native_selection[1]

        def fetch(asset):
            # Creation can finish individual downloads before a separate
            # component fails. Reuse only bytes matching this exact target.
            return builtin_mods.cached_component(root, asset) or aliases._download(asset)

        receiver = _receiver(instance, version, loader, backend, install=install, status=status,
                             loader_version=loader_version, retire=owned if install else None, fetch=fetch)
        if not receiver:
            return {"supported": True, "ready": False, "provider": backend}
        relative = "quickskin/uploads/skins" if backend == "quickskin" else "config/skinss/skin"
        directory = _inside(instance, relative)
        old = prior.get("files", {}) if prior.get("directory") == relative else {}
        for name, (pixels, _, _) in files.items():
            target = _inside(instance, relative + "/" + name)
            if target.exists() and not skins._same_texture(instance, target, pixels):
                raise skins.SkinError(f"Файл гардероба {name} изменён вручную. Существующий файл сохранён.")
        for name, (pixels, _, _) in files.items():
            target = directory / name
            if not skins._same_texture(instance, target, pixels):
                _write(instance, target, pixels)
        applied = prior.get("launcherSelections", {})
        if not isinstance(applied, dict):
            applied = {}
        if install and backend == "quickskin":
            selection, account_key = None, None
            if (current or native_selection) and player_name and player_id:
                name = skins.validate_nickname(player_name)
                account_key = str(uuid.UUID(str(player_id))) + ":" + name
                requested = current["digest"] + ":" + current.get("model", "classic") if current else None
                if native_selection and (not current or applied.get("skinss") == requested):
                    selection = "sha256-" + native_selection[1][1]
                    if requested:
                        applied = {**applied, account_key: requested}
                elif current and applied.get(account_key) != requested:
                    source = root / "skins" / (current["digest"] + ".png")
                    selection = "sha256-" + hashlib.sha256(_texture(source, current.get("model", "classic"), backend)).hexdigest()
                    applied = {**applied, account_key: requested}
            _quickskin_models(instance, files, selection=selection, account_key=account_key)
        elif install and backend == "skinss" and current:
            # Skinss stores one native selection per instance. Reapplying the
            # launcher image at every start would undo a choice made in /skinss.
            requested = current["digest"] + ":" + current.get("model", "classic")
            if applied.get("skinss") != requested:
                skin_sync.prepare(instance, version, loader,
                                  root / "skins" / (current["digest"] + ".png"),
                                  current.get("model", "classic"))
                applied = {**applied, "skinss": requested}
        retained = {}
        selected = set(old) if running else _selected_files(instance, backend, old)
        # A skin selected inside Minecraft may still be in use after the user
        # deletes it from the launcher's wardrobe. Keep that session's files.
        # Idle cleanup removes only unchanged files recorded as our own.
        for name, checksum in old.items():
            if name in files or not isinstance(name, str) or not re.fullmatch(
                    r"BH - [\w -]{1,40} - (?:classic|slim) - (?:[a-f0-9]{8}|current)-[a-f0-9]{10}\.png", name):
                continue
            if not isinstance(checksum, str) or not re.fullmatch(r"[a-f0-9]{64}", checksum):
                continue
            target = directory / name
            if target.is_symlink() or not target.is_file() or target.stat().st_size > 1024 * 1024:
                continue
            if hashlib.sha256(target.read_bytes()).hexdigest() != checksum:
                continue
            if name in selected:
                retained[name] = checksum
            else:
                with lifecycle.guard():
                    target.unlink()
        record = {"schema": 1, "provider": backend, "version": version, "loader": loader,
                  "directory": relative, "receivers": [path.name for path in receiver],
                  "files": {**retained, **{name: value[1] for name, value in files.items()}},
                  "launcherSelections": applied,
                  "count": len(files),
                  "loaderVersion": loader_version if install else prior.get("loaderVersion"),
                  "retiredReceivers": (prior.get("retiredReceivers", []) if isinstance(prior.get("retiredReceivers", []), list) else [])
                      + [{"file": path.name + ".disabled", "sha512": asset.sha512} for path, asset in owned.items() if install]}
        encoded = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode()
        marker = _inside(instance, _MARKER)
        if not marker.exists() or marker.read_bytes() != encoded:
            _write(instance, marker, encoded)
        return {"supported": True, "ready": True, "provider": backend, "count": len(files),
                "interaction": interaction(version, loader, backend),
                "requiredLoader": list(requirements(version, loader, backend)),
                "loaderVerified": bool(record.get("loaderVersion"))}


def describe(instance, version, loader):
    backend = provider(version, loader)
    if backend is None:
        return {"supported": False, "ready": False, "interaction": "unavailable",
                "hint": "Для этой версии сборки смена скинов в игре пока недоступна."}
    root = Path(instance).resolve()
    result = {"supported": True, "ready": False, "provider": backend}
    try:
        marker = _read_marker(root)
        if backend == "quickskin" and _owned_skinss(root, version, loader, marker):
            backend = "skinss"
        result["provider"] = backend
        if marker.get("provider") == backend and marker.get("version") == version and marker.get("loader") == loader:
            receivers = marker.get("receivers", [])
            if (isinstance(receivers, list) and 1 <= len(receivers) <= 3
                    and all(isinstance(name, str) and Path(name).name == name and "\\" not in name for name in receivers)):
                actual = _receiver(root, version, loader, backend)
                ready = bool(actual and [p.name for p in actual] == receivers)
                result.update(ready=ready, count=marker.get("count", 0) if ready else 0,
                              loaderVerified=bool(ready and marker.get("loaderVersion")))
    except (OSError, ValueError) as error:
        result["warning"] = str(error)
    mode = interaction(version, loader, backend)
    result.update(interaction=mode, requiredLoader=list(requirements(version, loader, backend)))
    result["hint"] = ("В игре нажми Esc → «Сменить скин» (Change Skin)." if backend == "quickskin" else
                      "В чате Minecraft введи /skinss и выбери скин из гардероба." if mode == "menu" else
                      "У этой версии Skinss+ нет меню. В игре используй /skinss skin classic <файл.png> или /skinss skin slim <файл.png>.")
    return result
