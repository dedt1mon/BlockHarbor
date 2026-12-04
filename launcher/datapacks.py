"""Reviewed world datapacks and build-scoped Paxi packs.

This service is lazy: ordinary launcher startup, polling and Play do not inspect
packs or contact a source. Archives are kept intact and never extracted into a
save. Mutations share BuildCare's journal, backups and game-files coordinator.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

from . import compatibility, lifecycle, local_scan, modrinth, staging
from .modfiles import file_hash, file_stamp, metadata_zip, mod_info, read_archive_entry
from .store import MAX_ADDON, clean_filename, require_idle_files, verify_pack

MAX_FILES = 16000
MAX_EXPANDED = 512 * 1024**2
MAX_METADATA = 256 * 1024
MAX_PACKS = 1024
MAX_WORLD_ENTRIES = 4096
TTL = 1800
FORMATS = {
    "1.13": 4, "1.13.1": 4, "1.13.2": 4, "1.14": 4, "1.14.1": 4,
    "1.14.2": 4, "1.14.3": 4, "1.14.4": 4,
    "1.15": 5, "1.15.1": 5, "1.15.2": 5, "1.16": 5, "1.16.1": 5,
    "1.16.2": 6, "1.16.3": 6, "1.16.4": 6, "1.16.5": 6,
    "1.17": 7, "1.17.1": 7, "1.18": 8, "1.18.1": 8, "1.18.2": 9,
    "1.19": 10, "1.19.1": 10, "1.19.2": 10, "1.19.3": 10, "1.19.4": 12,
    "1.20": 15, "1.20.1": 15,
    "1.20.2": 18, "1.20.3": 26, "1.20.4": 26, "1.20.5": 41, "1.20.6": 41,
    "1.21": 48, "1.21.1": 48, "1.21.2": 57, "1.21.3": 57, "1.21.4": 61,
    "1.21.5": 71, "1.21.6": 80, "1.21.7": 81, "1.21.8": 81,
    "1.21.9": [88, 0], "1.21.10": [88, 0], "1.21.11": [94, 1],
}
PAXI_CATALOG = json.loads(Path(__file__).with_name("paxi_catalog.json").read_text(encoding="utf-8"))


def _redirected(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _safe(path, root):
    """Reject links/junctions in every component, including not-yet-created paths."""
    root, path = Path(root).absolute(), Path(path).absolute()
    if not path.is_relative_to(root):
        raise ValueError("Путь датапака выходит за пределы выбранной сборки.")
    for part in (path, *path.parents):
        if os.path.lexists(part) and _redirected(part):
            raise ValueError("Папка или файл датапака перенаправлены ссылкой. Изменения отменены.")
        if part == root:
            return path
    raise ValueError("Путь датапака находится вне выбранной сборки.")


def _regular(path, root):
    _safe(path, root)
    if not path.is_file() or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("Файл датапака недоступен или имеет неподдерживаемый тип.")
    return path


def _digest(path):
    before = file_stamp(path)
    result = file_hash(path, before, "sha256")
    if before != file_stamp(path):
        raise ValueError("Файл изменился во время проверки. Выбери его ещё раз.")
    return result


def _json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("В JSON повторяется поле: " + key[:80])
            result[key] = value
        return result

    def constant(_value):
        raise ValueError("В JSON обнаружено недопустимое число.")

    if len(raw) > MAX_METADATA:
        raise ValueError("Описание датапака слишком большое.")
    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("Описание датапака повреждено.") from exc


def _integer(value):
    return type(value) is int and 0 <= value <= 2147483647


def _legacy_range(value):
    if _integer(value):
        return value, value
    if isinstance(value, list) and len(value) == 2 and all(_integer(v) for v in value):
        low, high = value
    elif isinstance(value, dict) and set(value) == {"min_inclusive", "max_inclusive"}:
        low, high = value["min_inclusive"], value["max_inclusive"]
    else:
        raise ValueError("Неверный supported_formats в pack.mcmeta.")
    if not _integer(low) or not _integer(high) or low > high:
        raise ValueError("Неверный диапазон supported_formats в pack.mcmeta.")
    return low, high


def _modern_bound(value, maximum=False):
    if _integer(value):
        return value, 2147483647 if maximum else 0
    if isinstance(value, list) and 1 <= len(value) <= 2 and all(_integer(v) for v in value):
        return value[0], value[1] if len(value) == 2 else 2147483647 if maximum else 0
    raise ValueError("Неверный min_format или max_format в pack.mcmeta.")


def _description(value, depth=0):
    if depth > 8:
        return ""
    if isinstance(value, str):
        return value[:1000]
    if isinstance(value, dict):
        return (_description(value.get("text", value.get("translate", "")), depth + 1) +
                _description(value.get("extra", []), depth + 1))[:1000]
    if isinstance(value, list):
        return "".join(_description(x, depth + 1) for x in value[:32])[:1000]
    return ""


def _valid_description(value, depth=0):
    """Validate the common Minecraft text-component forms without rendering them.

Complex event components are not needed for a pack description and are left
unconfirmed instead of accepting metadata that the target game may reject.
"""
    if depth > 16:
        return False
    if isinstance(value, str):
        return len(value) <= 32768
    if isinstance(value, list):
        return 1 <= len(value) <= 256 and all(_valid_description(item, depth + 1) for item in value)
    if not isinstance(value, dict) or len(value) > 32:
        return False
    content = {"text", "translate", "score", "selector", "keybind", "nbt"}.intersection(value)
    if len(content) != 1:
        return False
    kind = next(iter(content))
    if kind == "score":
        score = value[kind]
        if not isinstance(score, dict) or not all(isinstance(score.get(key), str) for key in ("name", "objective")):
            return False
    elif not isinstance(value[kind], str):
        return False
    if kind == "nbt":
        sources = {"block", "entity", "storage"}.intersection(value)
        if len(sources) != 1 or not isinstance(value[next(iter(sources))], str):
            return False
    for key in ("bold", "italic", "underlined", "strikethrough", "obfuscated", "interpret"):
        if key in value and type(value[key]) is not bool:
            return False
    for key in ("fallback", "insertion", "font"):
        if key in value and not isinstance(value[key], str):
            return False
    if "color" in value:
        colors = {"black", "dark_blue", "dark_green", "dark_aqua", "dark_red", "dark_purple", "gold", "gray", "dark_gray", "blue", "green", "aqua", "red", "light_purple", "yellow", "white"}
        color = value["color"]
        if not isinstance(color, str) or color not in colors and not re.fullmatch(r"#[a-fA-F0-9]{6}", color):
            return False
    if "font" in value and not re.fullmatch(r"(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+", value["font"]):
        return False
    if "extra" in value and (not isinstance(value["extra"], list) or not _valid_description(value["extra"], depth + 1)):
        return False
    if "with" in value and (not isinstance(value["with"], list) or len(value["with"]) > 256 or any(not _valid_description(item, depth + 1) for item in value["with"])):
        return False
    if "separator" in value and not _valid_description(value["separator"], depth + 1):
        return False
    if any(key in value for key in ("clickEvent", "hoverEvent", "click_event", "hover_event")):
        return False
    return True


def declared_compatibility(metadata, version):
    """Use the metadata semantics of the target game, never a guessed range."""
    pack = metadata.get("pack") if isinstance(metadata, dict) else None
    if not isinstance(pack, dict):
        raise ValueError("В pack.mcmeta отсутствует объект pack.")
    if "description" not in pack or not _valid_description(pack["description"]):
        raise ValueError("В pack.mcmeta нужно читаемое описание pack.description. Сложные события описания пока не поддерживаются.")
    legacy = pack.get("pack_format")
    if legacy is not None and not _integer(legacy):
        raise ValueError("pack_format должен быть целым номером формата.")
    supported = _legacy_range(pack["supported_formats"]) if "supported_formats" in pack else None
    if supported is not None and (legacy is None or not supported[0] <= legacy <= supported[1]):
        raise ValueError("supported_formats должен включать указанный pack_format.")
    modern = None
    if "min_format" in pack or "max_format" in pack:
        if "min_format" not in pack or "max_format" not in pack:
            raise ValueError("Для нового формата нужны одновременно min_format и max_format.")
        modern = (_modern_bound(pack["min_format"]), _modern_bound(pack["max_format"], True))
        if modern[0] > modern[1]:
            raise ValueError("min_format больше max_format.")
    if legacy is None and modern is None:
        raise ValueError("В pack.mcmeta не указана совместимость датапака.")
    target = FORMATS.get(version)
    result = {"status": "unconfirmed", "format": legacy, "supported": list(supported) if supported else None,
              "targetFormat": target, "message": "Для этой версии Minecraft формат датапаков пока не подтверждён."}
    if target is None:
        return result
    if isinstance(target, list):
        if modern is None:
            result["message"] = "Для этой версии Minecraft нужны min_format и max_format."
            return result
        if modern[0][0] < 82:
            if supported is None or legacy is None:
                raise ValueError("Для поддержки форматов до 82 нужны pack_format и supported_formats.")
        elif supported is not None:
            raise ValueError("supported_formats не допускается, если min_format начинается с 82 или выше.")
        match = modern[0] <= tuple(target) <= modern[1]
        result["supported"] = [list(modern[0]), list(modern[1])]
    else:
        if legacy is None:
            result["message"] = "Эта версия Minecraft не читает min_format/max_format; нужен pack_format."
            return result
        # supported_formats was introduced in Minecraft 1.20.2.
        limits = supported if target >= 18 and supported else (legacy, legacy)
        match = limits[0] <= target <= limits[1]
        result["supported"] = list(limits)
    result["status"] = "compatible" if match else "incompatible"
    result["message"] = ("Заявленная автором совместимость подходит для Minecraft " + version + "."
                         if match else "Заявленная совместимость не подходит для Minecraft " + version + ".")
    return result


def inspect_pack(path, version, *, full=True):
    """Bound metadata before ZipFile allocation and validate without extraction."""
    total, names, worldgen = 0, set(), False
    with metadata_zip(path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES:
            raise ValueError("В датапаке слишком много файлов.")
        for entry in entries:
            lifecycle.check()
            name = entry.filename.rstrip("/") if entry.is_dir() else entry.filename
            posix = PurePosixPath(name)
            mode = entry.external_attr >> 16
            if (not name or "\\" in name or posix.is_absolute() or str(posix) != name or len(posix.parts) > 32
                    or any(part in {".", ".."} or not part or ":" in part or any(ord(c) < 32 for c in part) for part in posix.parts)
                    or entry.orig_filename != entry.filename or entry.filename.casefold() in names
                    or (mode & 0o170000) not in {0, stat.S_IFREG, stat.S_IFDIR}
                    or entry.flag_bits & 1 or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}):
                raise ValueError("Датапак содержит небезопасный путь, повтор имени или неподдерживаемый тип файла.")
            names.add(entry.filename.casefold())
            total += entry.file_size
            if total > MAX_EXPANDED or entry.file_size > 256 * 1024**2 or entry.file_size > max(1024**2, entry.compress_size * 200):
                raise ValueError("Распакованный датапак превышает безопасный предел размера или сжатия.")
            # Overlay directories may contribute their own data tree. Treat
            # matching paths conservatively even if this game's overlay range
            # is inactive, so a later re-enable still requires the same review.
            if any(part == "data" and any(item in {"worldgen", "dimension", "dimension_type"} for item in posix.parts[index + 2:])
                   for index, part in enumerate(posix.parts)):
                worldgen = True
            if full and not entry.is_dir():
                with archive.open(entry) as stream:
                    actual = 0
                    while block := stream.read(1024 * 1024):
                        lifecycle.check()
                        actual += len(block)
                        if actual > entry.file_size:
                            raise ValueError("Размер файла внутри датапака не совпал.")
                    if actual != entry.file_size:
                        raise ValueError("Архив датапака обрезан.")
        raw = read_archive_entry(archive, "pack.mcmeta", MAX_METADATA)
        if raw is None:
            raise ValueError("В корне ZIP нет читаемого pack.mcmeta. Выбери сам датапак, без внешней папки.")
        metadata = _json(raw)
        return {"compatibility": declared_compatibility(metadata, version),
                "description": _description(metadata["pack"].get("description", "")), "worldgen": worldgen,
                "size": path.stat().st_size, "sha256": _digest(path)}


class DatapackService:
    def __init__(self, store, care, transfers=None, *, owner=None):
        self.store, self.care, self.transfers = store, care, transfers
        self.root = store.root / "datapack-staging"
        self.lock = threading.RLock()
        self.previews = {}
        self.closed = False
        self.initialized = False
        self.remove_owner = owner.on_cancel(self.close) if owner else lambda: None

    def close(self):
        # The parent cancellation callback must not wait on a worker holding
        # this lock: child operation scopes may be signalled after this callback.
        self.closed = True
        # Owned staging is reclaimed on next explicit datapack use, not startup.

    def _initialize(self):
        if self.closed:
            raise lifecycle.OperationCancelled("Работа с датапаками закрыта.")
        if not self.initialized:
            _safe(self.root, self.store.root).mkdir(exist_ok=True)
            staging.prune_abandoned(self.root, "preview-")
            self.initialized = True

    def _context(self, pid, scope, world):
        profile = self.store.profile(pid)
        root = self.care._profile_root(pid)
        _safe(root, self.store.root)
        if scope not in {"world", "build"}:
            raise ValueError("Выбери область установки: мир или сборка.")
        if scope == "world":
            clean_filename(world)
            folder = _safe(root / "saves" / world, root)
            _regular(folder / "level.dat", root)
            target = folder / "datapacks"
        else:
            if world:
                raise ValueError("Для всей сборки отдельный мир не указывается.")
            target = root / "config" / "paxi" / "datapacks"
        _safe(target, root)
        if target.exists() and not target.is_dir():
            raise ValueError("Папка датапаков занята обычным файлом.")
        return profile, root, target

    def _mod_inventory(self, root):
        folder = _safe(root / "mods", root)
        result = []
        if not folder.exists():
            return result
        files = list(folder.iterdir())
        if len(files) > 4096:
            raise ValueError("Слишком много файлов в папке модов для проверки Paxi.")
        for path in files:
            if path.name.endswith((".jar", ".jar.disabled")):
                _regular(path, root)
                stamp = file_stamp(path)
                ids, _ = mod_info(path, stamp)
                relevant = ids.intersection({"paxi", "yungsapi"})
                if not relevant:
                    continue
                info = compatibility._metadata(path, stamp, "neoforge")
                for key in relevant:
                    provided = info.provided.get(key)
                    result.append({"id": key, "name": provided[0] if provided else key,
                                   "version": provided[1] if provided else "", "filename": path.name,
                                   "enabled": path.name.endswith(".jar"), "compatibleLoader": provided is not None,
                                   "sha256": _digest(path), "rules": info.rules})
        return result

    def _paxi(self, profile, root):
        if profile["version"] != "1.21.1" or profile["loader"] != "neoforge":
            return {"status": "unsupported", "message": "Для этой сборки доступна установка только в мир.", "required": [], "existing": []}
        installed = self._mod_inventory(root)
        required, problems = [], []
        for expected in PAXI_CATALOG:
            rows = [row for row in installed if row["id"] == expected["id"]]
            if not rows:
                required.append({k: expected[k] for k in ("id", "name", "version", "filename", "size")})
                continue
            if len(rows) > 1:
                problems.append("Найдено несколько файлов " + expected["name"] + ". Устрани дубликаты в модах.")
                continue
            row = rows[0]
            if not row["enabled"]:
                problems.append(expected["name"] + " уже есть, но отключён. Включи его в модах сборки; второй файл не устанавливается.")
            version = re.fullmatch(r"1\.21\.1-NeoForge-(5\.1\.\d+)", row["version"])
            if not row["compatibleLoader"] or not version:
                problems.append("Совместимость существующего " + expected["name"] + " не подтверждена. Файл оставлен без изменений.")
            elif expected["id"] == "paxi" and version[1] != "5.1.3":
                problems.append("Для управления датапаками проверен Paxi 5.1.3. Существующий мод сохранён; выбери совместимую версию явно в модах сборки.")
            elif expected["id"] == "yungsapi" and tuple(map(int, version[1].split("."))) < (5, 1, 4):
                problems.append("Установленный YUNG’s API старее требуемого 5.1.4. Обнови его явно в модах сборки.")
            for relation, dependency, bounds in row["rules"]:
                if relation != "required":
                    continue
                # NeoForge Maven intervals commonly contain spaces after the
                # comma; those are not part of either endpoint's version.
                bounds = tuple("".join(bound.split()) if bound.startswith(("[", "(")) and "," in bound else bound for bound in bounds)
                if dependency == "minecraft":
                    compatible = compatibility._any_match(profile["version"], bounds)
                elif dependency == "neoforge":
                    # Every supported 1.21.1 NeoForge belongs to the 21.1
                    # branch. Use an installed version if independently known;
                    # otherwise only accept constraints covering its baseline.
                    installed_profile = compatibility.installation_profile(self.store, profile["id"])
                    loader_version = installed_profile.get("loader_version")
                    if loader_version:
                        compatible = compatibility._any_match(loader_version, bounds)
                    else:
                        compatible = (compatibility._any_match("21.1.0", bounds) is True and
                                      compatibility._any_match("21.1.999999999", bounds) is True)
                elif dependency == "yungsapi":
                    available = next((item["version"] for item in installed if item["id"] == "yungsapi" and item["enabled"]),
                                     next(item["version"] for item in PAXI_CATALOG if item["id"] == "yungsapi"))
                    prefix = "1.21.1-NeoForge-"
                    compatible = (compatibility._any_match(available[len(prefix):], tuple(bound.replace(prefix, "") for bound in bounds))
                                  if available.startswith(prefix) else None)
                else:
                    compatible = None
                if compatible is not True:
                    problems.append("Не подтверждено требование " + expected["name"] + ": " + dependency + " " + " / ".join(bounds) + ". Существующие моды сохранены.")
        return {"status": "blocked" if problems else "missing" if required else "ready",
                "message": " ".join(problems) if problems else "Необходимые совместимые компоненты будут установлены автоматически вместе с датапаком." if required else "Paxi уже установлен: датапаки применяются при следующей загрузке мира.",
                "required": required, "existing": [{k: v for k, v in row.items() if k != "rules"} for row in installed]}

    def _paxi_paths(self, root):
        """Read author paths without rewriting either config or load order."""
        paths = [(root / "config/paxi/datapacks", "build")]
        warnings, config_fingerprints = [], []
        # Filename is registered by Paxi's ConfigModuleNeoForge for 1.21.x.
        load_root = True
        config = _safe(root / "config/paxi-neoforge-1_21.toml", root)
        if config.exists():
            _regular(config, root)
            if config.stat().st_size > MAX_METADATA:
                raise ValueError("Конфигурация Paxi слишком большая.")
            raw = config.read_bytes()
            data = tomllib.loads(raw.decode("utf-8-sig"))
            value = data.get("General", {}).get("Load from base 'datapacks' directory", True)
            if type(value) is not bool:
                raise ValueError("Не удалось прочитать настройку папки datapacks в Paxi.")
            load_root = value
            config_fingerprints.append([str(config.relative_to(root)), hashlib.sha256(raw).hexdigest()])
        if load_root:
            paths.append((root / "datapacks", "root"))
        order = _safe(root / "config/paxi/datapack_load_order.json", root)
        if order.exists():
            _regular(order, root)
            raw = order.read_bytes() if order.stat().st_size <= MAX_METADATA else b""
            data = _json(raw)
            entries = data.get("loadOrder") if isinstance(data, dict) else None
            if not isinstance(entries, list) or len(entries) > MAX_PACKS or any(not isinstance(v, str) or not v or len(v) > 700 for v in entries):
                raise ValueError("Конфигурация порядка Paxi не распознана. Она сохранена; исправь её перед изменением датапаков.")
            config_fingerprints.append([str(order.relative_to(root)), hashlib.sha256(raw).hexdigest()])
            for name in entries:
                normalized = name.replace("\\", "/")
                relative = PurePosixPath(normalized)
                if relative.is_absolute() or any(p in {".", ".."} or ":" in p for p in relative.parts):
                    raise ValueError("Paxi ссылается на пакет за пределами сборки. Автоматическое управление отключено; конфигурация не изменена.")
                candidate = _safe(root / normalized, root)
                if not candidate.exists():
                    candidate = _safe(root / "config/paxi/datapacks" / normalized, root)
                if candidate.is_file() and not candidate.name.endswith(".zip"):
                    warnings.append("Paxi пропускает ссылку на файл без расширения .zip: " + name)
                elif candidate.exists():
                    paths.append((candidate, "configured"))
                else:
                    warnings.append("В порядке Paxi указан отсутствующий пакет: " + name)
            warnings.append("Порядок из datapack_load_order.json сохранён без изменений. Новый пакет не добавляется в этот список автоматически.")
        return paths, warnings, config_fingerprints

    def _paxi_status(self, profile, root):
        try:
            return self._paxi(profile, root)
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            # A provider problem is relevant to shared packs, not an authority
            # to install, repair or replace a mod during a world-local action.
            return {"status": "blocked", "message": str(error), "required": [], "existing": []}

    def _row(self, path, profile, root, source, *, inherited=False):
        _safe(path, root)
        if path.is_dir():
            meta = _regular(path / "pack.mcmeta", root)
            if meta.stat().st_size > MAX_METADATA:
                raise ValueError("Описание установленного датапака слишком большое.")
            metadata = _json(meta.read_bytes())
            info = {"description": _description(metadata.get("pack", {}).get("description", "")),
                    "compatibility": declared_compatibility(metadata, profile["version"]), "worldgen": True,
                    "size": 0, "sha256": ""}
            reason = "Пакет в папке сохраняется как у автора. Управление в этой версии доступно для ZIP."
        else:
            _regular(path, root)
            if path.stat().st_size > MAX_ADDON:
                raise ValueError("Установленный датапак превышает допустимый размер.")
            info = inspect_pack(path, profile["version"], full=False)
            reason = "Пакет из авторской папки/конфигурации Paxi. Изменяй его в исходной папке, сохранив порядок автора." if source in {"root", "configured"} else ""
        read_only = inherited or bool(reason)
        if inherited:
            reason = "Для всех миров этой сборки. Управление доступно в датапаках сборки."
        return {"name": path.name, "filename": path.name, "enabled": path.is_dir() or not path.name.endswith(".zip.disabled"),
                "source": source, "readOnly": read_only, "canChange": not read_only, "managed": not read_only,
                "reason": reason, **info}

    def _list(self, directory, profile, root, source, *, inherited=False):
        _safe(directory, root)
        if not directory.exists():
            return []
        if not directory.is_dir():
            raise ValueError("Папка датапаков занята файлом.")
        children = list(directory.iterdir())
        if len(children) > MAX_PACKS:
            raise ValueError("Слишком много датапаков в одной папке.")
        rows = []
        for path in sorted(children, key=lambda p: p.name.casefold()):
            if path.name.endswith((".zip", ".zip.disabled")) or path.is_dir() and (path / "pack.mcmeta").exists():
                try:
                    rows.append(self._row(path, profile, root, source, inherited=inherited))
                except (OSError, ValueError, zipfile.BadZipFile) as error:
                    # Broken imported packs remain visible and are never rewritten.
                    rows.append({"name": path.name, "filename": path.name, "description": "", "size": 0, "sha256": "", "enabled": not path.name.endswith(".disabled"), "source": source,
                                 "readOnly": True, "canChange": False, "managed": False, "reason": str(error), "worldgen": True,
                                 "compatibility": {"status": "unconfirmed", "message": str(error), "targetFormat": FORMATS.get(profile["version"])}})
        return rows

    def _global(self, profile, root, *, inherited=False):
        paths, warnings, fingerprints = self._paxi_paths(root)
        rows, seen = [], set()
        for path, source in paths:
            _safe(path, root)
            if path in seen or not path.exists():
                continue
            if source != "configured":
                rows.extend(self._list(path, profile, root, source, inherited=inherited))
                seen.update(path.iterdir())
            else:
                rows.append(self._row(path, profile, root, source, inherited=inherited))
                seen.add(path)
        return rows, warnings, fingerprints

    def state(self, pid, scope="build", world=""):
        with self.lock:
            profile, root, target = self._context(pid, scope, world)
            paxi = self._paxi_status(profile, root)
            warnings = []
            if scope == "build":
                packs, more, _ = self._global(profile, root)
                warnings += more
                supported = paxi["status"] not in {"unsupported", "blocked"}
            else:
                packs = self._list(target, profile, root, "world")
                supported = True
                if paxi["status"] == "ready":
                    inherited, more, _ = self._global(profile, root, inherited=True)
                    packs += inherited
                    warnings += more
            return {"id": pid, "scope": scope, "world": world, "profile": profile,
                    "targetLabel": "Мир «" + world + "» · «" + profile["name"] + "»" if scope == "world" else "Все миры сборки «" + profile["name"] + "»",
                    "supported": supported, "reason": "" if supported else paxi["message"], "packs": packs,
                    "paxi": paxi, "warnings": warnings, "backupChoiceRequired": True}

    def worlds(self, pid):
        """Read a build's local pack lists without walking save contents.

        This view never provisions dependencies or creates staging. Shared
        packs remain separate from local rows so a world's Remove action can
        never acquire authority to remove a build-wide pack.
        """
        with self.lock:
            profile = self.store.profile(pid)
            root = self.care._profile_root(pid)
            _safe(root, self.store.root)
            warnings = []
            paxi = self._paxi_status(profile, root)
            try:
                shared, more, _ = self._global(profile, root)
                warnings += more
                shared_config_valid = True
            except (OSError, ValueError, zipfile.BadZipFile) as error:
                warnings.append(str(error))
                shared_config_valid = False
                shared = []
                # Keep canonical existing files visible even when an author
                # config cannot be interpreted. No configured path is followed
                # and global changes remain unavailable until it is repaired.
                for directory, source in ((root / "config/paxi/datapacks", "build"), (root / "datapacks", "root")):
                    try:
                        shared += self._list(directory, profile, root, source)
                    except (OSError, ValueError, zipfile.BadZipFile) as nested:
                        if str(nested) not in warnings:
                            warnings.append(str(nested))
            ready = paxi["status"] == "ready" and shared_config_valid
            shared_packs = [{**row, "readOnly": True, "canChange": False, "managed": False,
                             "canRemoveFromBuild": shared_config_valid and row["source"] == "build" and not row["readOnly"],
                             "providerReady": ready,
                             "applicationStatus": "disabled" if not row["enabled"] else "available" if ready else "unconfirmed"}
                            for row in shared]
            saves = _safe(root / "saves", root)
            worlds = []
            if saves.exists():
                if not saves.is_dir():
                    raise ValueError("Папка миров занята обычным файлом.")
                with os.scandir(saves) as iterator:
                    entries = []
                    for entry in iterator:
                        if len(entries) >= MAX_WORLD_ENTRIES:
                            raise ValueError("Слишком много папок в каталоге миров.")
                        entries.append(entry)
                for entry in entries:
                    lifecycle.check()
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                    row = {"name": entry.name, "lastPlayed": 0, "packs": [],
                           "supported": True, "reason": "", "warnings": []}
                    try:
                        folder = _safe(saves / entry.name, root)
                        if not os.path.lexists(folder / "level.dat"):
                            continue
                        clean_filename(entry.name)
                        level = _regular(folder / "level.dat", root)
                        row["lastPlayed"] = level.stat().st_mtime
                        row["packs"] = self._list(folder / "datapacks", profile, root, "world")
                    except (OSError, ValueError, zipfile.BadZipFile) as error:
                        row.update(supported=False, reason=str(error))
                    worlds.append(row)
            worlds.sort(key=lambda row: (-row["lastPlayed"], row["name"].casefold()))
            return {"id": pid, "profile": profile, "targetLabel": "Все миры сборки «" + profile["name"] + "»",
                    "worlds": worlds, "sharedPacks": shared_packs, "paxi": paxi,
                    "supported": True, "warnings": warnings}

    def _fingerprint(self, pid, scope, world):
        profile, root, _ = self._context(pid, scope, world)
        data = {"profile": [profile["id"], profile["version"], profile["loader"]]}
        worlds = [world] if scope == "world" else [row["name"] for row in self.care.worlds(pid)["worlds"]]
        data["worlds"] = [[name, _digest(_regular(root / "saves" / name / "level.dat", root))] for name in sorted(worlds)]
        if scope == "build":
            data["paxi"] = self._paxi_status(profile, root)
            data["config"] = self._paxi_paths(root)[2]
        return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _conflicts(self, pid, scope, world, name, *, exclude=None):
        profile, root, target = self._context(pid, scope, world)
        key = name.removesuffix(".disabled").casefold()
        found = []
        directories = [(target, "выбранной области")]
        if scope == "build":
            directories.extend((root / "saves" / row["name"] / "datapacks", "мире «" + row["name"] + "»") for row in self.care.worlds(pid)["worlds"])
        else:
            directories.append((root / "config/paxi/datapacks", "датапаках сборки"))
        for directory, label in directories:
            _safe(directory, root)
            if directory.exists():
                if not directory.is_dir():
                    raise ValueError("Папка датапаков занята файлом.")
                if any(p != exclude and p.name.removesuffix(".disabled").casefold() == key for p in directory.iterdir()):
                    found.append("Пакет с именем «" + name + "» уже есть в " + label + ". Ничего не перезаписывается.")
        if scope == "build" or self._paxi_status(profile, root)["status"] == "ready":
            rows, _, _ = self._global(profile, root)
            if any(row["name"].removesuffix(".disabled").casefold() == key for row in rows if row["source"] != "build"):
                found.append("Имя уже используется пакетом из авторской конфигурации Paxi. Выбери другое имя.")
        return found

    def _expire(self):
        for token, record in list(self.previews.items()):
            if time.monotonic() - record["created"] > TTL:
                shutil.rmtree(record["directory"], ignore_errors=True)
                del self.previews[token]

    def preview(self, pid, scope, world, name, source, length):
        with self.lock:
            self._initialize()
            self._expire()
            if len(self.previews) >= 4:
                raise ValueError("Закрой предыдущие предпросмотры датапаков и повтори.")
            clean_filename(name)
            original_name = name
            if not name.lower().endswith(".zip"):
                raise ValueError("Выбери ZIP датапака с расширением .zip.")
            # Minecraft/Paxi discover lowercase .zip. The reviewed destination
            # shows this normalized suffix before any file is installed.
            name = name[:-4] + ".zip"
            if type(length) is not int or not 0 < length <= MAX_ADDON:
                raise ValueError("Датапак должен быть ZIP размером до 512 МБ.")
            context = self.state(pid, scope, world)
            directory = staging.create_directory(self.root, "preview-")
            archive = directory / "pack.zip"
            try:
                with archive.open("xb") as output:
                    remaining = length
                    while remaining:
                        lifecycle.check()
                        block = source.read(min(1024 * 1024, remaining))
                        if not block:
                            raise ValueError("Передача датапака прервана.")
                        output.write(block)
                        remaining -= len(block)
                    output.flush()
                    os.fsync(output.fileno())
                info = inspect_pack(archive, context["profile"]["version"])
                errors = self._conflicts(pid, scope, world, name)
                if not context["supported"]:
                    errors.append(context["reason"])
                if info["compatibility"]["status"] != "compatible":
                    errors.append(info["compatibility"]["message"])
                scan = local_scan.scan(directory)
                if scan.get("blocked"):
                    raise local_scan.ScanBlocked(scan)
                token = secrets.token_hex(24)
                public = {**{k: v for k, v in context.items() if k != "packs"}, **info, "token": token, "name": name, "originalName": original_name,
                          "blocked": bool(errors), "errors": errors, "paxiConsentRequired": False,
                          "automaticDependencies": context["paxi"]["required"] if scope == "build" else [],
                          "scan": scan, "warnings": context["warnings"] + ([] if scan["status"] == "clean" else [scan["message"]])}
                if original_name != name:
                    public["warnings"].append("Расширение будет записано как .zip, чтобы Minecraft и Paxi обнаружили пакет: " + name)
                self.previews[token] = {"public": public, "created": time.monotonic(), "directory": directory,
                                        "archive": archive, "fingerprint": self._fingerprint(pid, scope, world)}
                return public
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise

    def _record(self, token):
        if self.closed:
            raise lifecycle.OperationCancelled("Работа с датапаками закрыта.")
        if not isinstance(token, str) or not re.fullmatch(r"[a-f0-9]{48}", token):
            raise ValueError("Неверный предпросмотр датапака.")
        self._expire()
        record = self.previews.get(token)
        if record is None:
            raise ValueError("Предпросмотр датапака истёк. Выбери ZIP ещё раз.")
        return record

    def target(self, token):
        with self.lock:
            public = self._record(token)["public"]
            return {key: public[key] for key in ("id", "scope", "world")}

    def discard(self, token):
        with self.lock:
            record = self.previews.pop(token, None) if isinstance(token, str) else None
            if record:
                shutil.rmtree(record["directory"], ignore_errors=True)
            return {"ok": True}

    def _backups(self, pid, scope, world, backup, status):
        if type(backup) is not bool:
            raise ValueError("Выбери, создавать ли резервную копию перед изменением.")
        if not backup:
            return []
        if scope == "world":
            return [self.care.snapshot(pid, scope="world", world=world, label="Перед изменением датапаков", status=status)]
        snapshots = [self.care.snapshot(pid, label="Перед изменением датапаков сборки", status=status)]
        for row in self.care.worlds(pid)["worlds"]:
            snapshots.append(self.care.snapshot(pid, scope="world", world=row["name"], label="Перед изменением датапаков сборки", status=status, preserve=tuple(snapshots)))
        return snapshots

    def _prepare_paxi(self, root, prepared, required, status, *, scan=True):
        sections = []
        for expected in PAXI_CATALOG:
            if expected["id"] not in {row["id"] for row in required}:
                continue
            name = "mods/" + expected["filename"]
            target = _safe(root / name, root)
            if target.parent.exists() and any(p.name.casefold() == target.name.casefold() for p in target.parent.iterdir()):
                raise ValueError("Файл мода уже существует; он не будет перезаписан: " + target.name)
            destination = prepared / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            package = modrinth.Package(version=expected["versionId"], project=expected["projectId"], kind="mods",
                                       number=expected["version"], name=expected["name"], channel="release", published="",
                                       filename=expected["filename"], size=expected["size"], sha512=expected["sha512"],
                                       url=expected["url"], deps=())
            modrinth._download(package, destination, self.transfers, status)
            verify_pack(destination, "mods", "neoforge")
            if file_hash(destination, file_stamp(destination), "sha512") != expected["sha512"]:
                raise ValueError("Контрольная сумма Paxi или зависимости не совпала.")
            meta = compatibility._metadata(destination, file_stamp(destination), "neoforge")
            if expected["id"] not in meta.provided or meta.provided[expected["id"]][1] != expected["version"]:
                raise ValueError("Загруженный мод не соответствует подтверждённому выпуску.")
            sections.append(name)
        if sections and scan:
            result = local_scan.scan(prepared, status=status)
            if result.get("blocked"):
                raise local_scan.ScanBlocked(result)
        return sections

    def install(self, token, *, backup=True, consent_paxi=False, acknowledge_risk=False, status=lambda _x: None):
        with self.lock, self.care.lock:
            if type(backup) is not bool or type(consent_paxi) is not bool or type(acknowledge_risk) is not bool:
                raise ValueError("Подтверждения установки должны быть явными: да или нет.")
            record = self._record(token)
            public = record["public"]
            pid, scope, world = (public[k] for k in ("id", "scope", "world"))
            profile, root, target = self._context(pid, scope, world)
            require_idle_files(root)
            if public["blocked"]:
                raise ValueError(" ".join(public["errors"]))
            if record["fingerprint"] != self._fingerprint(pid, scope, world):
                raise ValueError("Мир, сборка или конфигурация Paxi изменились. Проверь ZIP ещё раз.")
            conflicts = self._conflicts(pid, scope, world, public["name"])
            if conflicts:
                raise ValueError(" ".join(conflicts))
            # consent_paxi is accepted and type-checked for old clients. A
            # requested build-wide install now includes its required provider
            # dependencies automatically; world-local installs never need it.
            if public["worldgen"] and acknowledge_risk is not True:
                raise ValueError("Подтверди предупреждение об изменении генерации и риске для мира.")
            _regular(record["archive"], self.root)
            if _digest(record["archive"]) != public["sha256"]:
                raise ValueError("Подготовленный ZIP изменился. Выбери его ещё раз.")
            with staging.owned_directory(self.root, "install-") as directory:
                prepared = directory / "new"
                prepared.mkdir()
                sections = self._prepare_paxi(root, prepared, public["paxi"]["required"], status) if scope == "build" else []
                relative = str((target / public["name"]).relative_to(root)).replace(os.sep, "/")
                destination = prepared / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(record["archive"], destination)
                if _digest(destination) != public["sha256"]:
                    raise ValueError("ZIP изменился при подготовке установки.")
                sections.append(relative)
                lifecycle.check()
                snapshots = self._backups(pid, scope, world, backup, status)
                if record["fingerprint"] != self._fingerprint(pid, scope, world) or self._conflicts(pid, scope, world, public["name"]):
                    raise ValueError("Файлы изменились во время подготовки. Повтори предпросмотр.")
                status("Устанавливаем датапак в выбранную область…")
                self.care._transaction(pid, prepared, sections, no_replace=sections)
            self.care.history(pid, "Добавлен датапак", public["name"] + " · " + public["targetLabel"])
            self.discard(token)
            message = ("ZIP установлен в выбранный мир и доступен при следующей загрузке. Если датапак отключён в Minecraft, включи его в мире."
                       if scope == "world" else "Датапак установлен для всех миров этой сборки. Paxi применит его при следующей загрузке мира.")
            return {"ok": True, "message": message, "snapshots": snapshots}

    def change(self, pid, scope, world, name, operation, *, expected_sha256="", backup=True, acknowledge_risk=False, status=lambda _x: None):
        with self.lock, self.care.lock:
            if type(backup) is not bool or type(acknowledge_risk) is not bool:
                raise ValueError("Подтверждения изменения должны быть явными: да или нет.")
            self._initialize()
            profile, root, target = self._context(pid, scope, world)
            require_idle_files(root)
            clean_filename(name)
            if operation not in {"enable", "disable", "remove"}:
                raise ValueError("Неизвестное действие с датапаком.")
            if operation in {"disable", "remove"} and acknowledge_risk is not True:
                raise ValueError("Подтверди риск отключения датапака и предложение сделать копию мира.")
            state = self.state(pid, scope, world)
            rows = [row for row in state["packs"] if row["name"] == name and row["source"] == ("world" if scope == "world" else "build")]
            if len(rows) != 1 or rows[0]["readOnly"]:
                raise ValueError("Этот пакет нельзя изменить автоматически. Проверь его исходную папку.")
            row = rows[0]
            if not state["supported"] and operation == "enable":
                raise ValueError(state["reason"])
            if not isinstance(expected_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256) or row["sha256"] != expected_sha256:
                raise ValueError("Датапак изменился после просмотра. Обнови список перед изменением.")
            if operation == "enable" and row["compatibility"]["status"] != "compatible":
                raise ValueError(row["compatibility"]["message"])
            if operation == "enable" and row["worldgen"] and acknowledge_risk is not True:
                raise ValueError("Подтверди предупреждение об изменении генерации и риске для мира.")
            if operation == "enable" and row["enabled"] or operation == "disable" and not row["enabled"]:
                raise ValueError("Состояние датапака уже изменилось. Обнови список.")
            new_name = name.removesuffix(".disabled") if operation == "enable" else name + ".disabled" if operation == "disable" else None
            if new_name:
                clean_filename(new_name)
                if any(p.name.casefold() == new_name.casefold() for p in target.iterdir()):
                    raise ValueError("Файл с новым именем уже есть. Ничего не перезаписывается.")
            original = _regular(target / name, root)
            if operation == "enable":
                conflicts = self._conflicts(pid, scope, world, new_name, exclude=original)
                if conflicts:
                    raise ValueError(" ".join(conflicts))
            fingerprint = self._fingerprint(pid, scope, world)
            with staging.owned_directory(self.root, "change-") as directory:
                prepared = directory / "new"
                prepared.mkdir()
                scan = None
                relative = str(original.relative_to(root)).replace(os.sep, "/")
                dependencies = (self._prepare_paxi(root, prepared, state["paxi"]["required"], status, scan=False)
                                if scope == "build" and operation == "enable" else [])
                sections, no_replace = [*dependencies, relative], list(dependencies)
                if new_name:
                    changed = str((target / new_name).relative_to(root)).replace(os.sep, "/")
                    destination = prepared / changed
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(original, destination)
                    if _digest(destination) != expected_sha256:
                        raise ValueError("Датапак изменился во время подготовки.")
                    if operation == "enable":
                        checked = inspect_pack(destination, profile["version"], full=True)
                        if checked["sha256"] != expected_sha256 or checked["compatibility"]["status"] != "compatible":
                            raise ValueError("Содержимое датапака не подтвердило совместимость. Он остаётся отключённым.")
                        scan = local_scan.scan(prepared, status=status)
                        if scan.get("blocked"):
                            raise local_scan.ScanBlocked(scan)
                    sections.append(changed)
                    no_replace.append(changed)
                snapshots = self._backups(pid, scope, world, backup, status)
                _regular(original, root)
                if _digest(original) != expected_sha256 or fingerprint != self._fingerprint(pid, scope, world):
                    raise ValueError("Мир или датапак изменились во время подготовки.")
                if operation == "enable" and self._conflicts(pid, scope, world, new_name, exclude=original):
                    raise ValueError("Появился пакет с таким же именем. Ничего не перезаписывается.")
                self.care._transaction(pid, prepared, sections, no_replace=no_replace)
            label = {"enable": "Включён датапак", "disable": "Отключён датапак", "remove": "Удалён датапак"}[operation]
            self.care.history(pid, label, name + " · " + state["targetLabel"])
            if scope == "world" and operation == "enable":
                message = "ZIP датапака снова доступен в выбранном мире. Если пакет отключён в Minecraft, включи его в мире."
            elif operation in {"disable", "remove"}:
                message = ("Файл датапака отключён." if operation == "disable" else "Файл датапака удалён.") + " Изменение учитывается при следующей загрузке; уже внесённые изменения мира не отменяются."
            else:
                message = "Датапак включён для всех миров этой сборки. Paxi применит его при следующей загрузке мира."
            if scan and scan["status"] != "clean":
                message += " " + scan["message"]
            return {"ok": True, "message": message, "snapshots": snapshots, **({"scan": scan} if scan else {})}
