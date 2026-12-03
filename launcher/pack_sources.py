"""Read-only archive adapters for the unified, transactional pack importer.

This module never publishes instances or downloads their payload. A normalized
plan contains public metadata only; authorization is obtained at transfer time.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
import struct
import time
import unicodedata
import zipfile
from concurrent.futures import FIRST_COMPLETED, wait
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import build_archive, curseforge, lifecycle, loader_files, version_ids
from .store import MAX_ADDON, clean_filename, input_profile
from .transfers import allowed_url

MAX_ZIP = build_archive.MAX_ZIP
MAX_TOTAL = build_archive.MAX_TOTAL
MAX_FILES = build_archive.MAX_FILES
MAX_MANIFEST = 4 * 1024**2
MAX_REMOTE_FILES = 4096
METADATA_TIMEOUT = 90
_MANIFESTS = {"blockharbor.json": "blockharbor", "modrinth.index.json": "modrinth",
              "manifest.json": "curseforge"}
_ROOTS = frozenset({"mods", "resourcepacks", "shaderpacks", "config", "defaultconfigs",
                   "scripts", "kubejs", "resources", "datapacks", "global_packs",
                   "global_data_packs", "paxi", "openloader", "patchouli_books", "saves"})
_ROOT_FILES = frozenset({"options.txt", "optionsof.txt", "optionsshaders.txt"})
_DENIED_EXT = frozenset({".exe", ".dll", ".com", ".bat", ".cmd", ".ps1", ".vbs", ".msi",
                        ".lnk", ".url", ".sys", ".reg", ".scr", ".pif"})
_MR_ORIGINS = frozenset({"cdn.modrinth.com", "github.com", "raw.githubusercontent.com", "gitlab.com"})
_MR_GITHUB_REDIRECTS = frozenset({"github.com", "raw.githubusercontent.com", "objects.githubusercontent.com",
                                "release-assets.githubusercontent.com"})
_LOADER_KEYS = {"forge": "forge", "neoforge": "neoforge", "fabric-loader": "fabric",
                "quilt-loader": "quilt"}
_CF_CLASSES = {6: "mods", 12: "resourcepacks", 6552: "shaderpacks"}


def _parts(name):
    if not isinstance(name, str) or not name or len(name) > 512 or "\\" in name:
        raise ValueError("Недопустимый путь в архиве сборки.")
    parts = tuple(name.split("/"))
    if len(parts) > 24:
        raise ValueError("Слишком глубокий путь в архиве сборки.")
    for part in parts:
        clean_filename(part)
    return parts


def _key(parts):
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in parts)


def _safe_content(name, *, directory=False):
    parts = _parts(name)
    if len(parts) == 1 and name in _ROOT_FILES and not directory:
        return parts
    if parts[0] not in _ROOTS or (len(parts) < 2 and not directory):
        raise ValueError("В архиве есть путь вне содержимого новой сборки: " + name[:140])
    if any(part.casefold() in {
            "blockharbor.json", "instance.cfg", "mmc-pack.json", "launcher_profiles.json", "accounts.json"}
           for part in parts[1:]):
        raise ValueError("Архив пытается добавить управляющий файл лаунчера.")
    if not directory and Path(parts[-1]).suffix.lower() in _DENIED_EXT:
        raise ValueError("Архив содержит неподдерживаемый исполняемый файл: " + name[:140])
    if build_archive._plain_config(parts) and any(build_archive._PRIVATE.search(p) for p in parts[1:]):
        raise ValueError("Архив содержит путь с личными параметрами.")
    if parts[0] == "mods" and not directory and not parts[-1].lower().endswith((".jar", ".jar.disabled", ".litemod")):
        raise ValueError("В папке модов обнаружен неподдерживаемый тип файла.")
    return parts


def _register(paths, spelling, parts, directory):
    key = _key(parts)
    if key in paths:
        raise ValueError("В архиве повторяется имя файла или каталога.")
    # Every known prefix is indexed: no O(n²) scan for a 40,000-entry ZIP.
    if not directory and key in spelling:
        raise ValueError("В архиве конфликтуют файл и каталог.")
    for n in range(1, len(parts) + 1):
        stem = key[:n]
        if spelling.setdefault(stem, parts[:n]) != parts[:n]:
            raise ValueError("В архиве конфликтуют регистр или написание Unicode путей.")
        if n < len(parts) and stem in paths and not paths[stem]:
            raise ValueError("В архиве конфликтуют файл и каталог.")
    paths[key] = directory


def _preflight(archive):
    paths, spelling, members = {}, {}, {}
    total = 0
    if not 1 <= len(archive.infolist()) <= MAX_FILES:
        raise ValueError("Архив превышает допустимое количество файлов.")
    for item in archive.infolist():
        lifecycle.check()
        name = item.orig_filename
        directory = name.endswith("/")
        parts = _parts(name[:-1] if directory else name)
        mode = stat.S_IFMT(item.external_attr >> 16)
        if (mode not in (0, stat.S_IFREG, stat.S_IFDIR) or item.external_attr & 0x400
                or item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            raise ValueError("Архив содержит ссылку, шифрование или неподдерживаемый тип ZIP.")
        if ((mode == stat.S_IFDIR and not directory)
                or (directory and (mode == stat.S_IFREG or item.file_size))):
            raise ValueError("В архиве неоднозначный тип записи.")
        _register(paths, spelling, parts, directory)
        total += item.file_size
        if (item.file_size > MAX_ADDON or total > MAX_TOTAL
                or (item.file_size > 8 * 1024**2 and item.file_size > max(1, item.compress_size) * 350)):
            raise ValueError("Архив превышает лимиты размера или степени сжатия.")
        members[name] = item
    found = [name for name in _MANIFESTS if name in members and not members[name].is_dir()]
    if len(found) != 1:
        raise ValueError("Нужен один манифест BlockHarbor, Modrinth или CurseForge в корне архива.")
    return found[0], members


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("В манифесте повторяется поле.")
        result[key] = value
    return result


def _manifest(archive, info, limit=MAX_MANIFEST):
    if info.file_size > limit:
        raise ValueError("Манифест сборки превышает допустимый размер.")
    try:
        with archive.open(info) as source:
            data = source.read(limit + 1)
        if len(data) != info.file_size or len(data) > limit:
            raise ValueError("Манифест сборки извлечён не полностью.")
        result = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_object)
    except (UnicodeError, RecursionError, json.JSONDecodeError):
        raise ValueError("Манифест сборки повреждён или имеет неподдерживаемую структуру.") from None
    if not isinstance(result, dict):
        raise ValueError("Манифест сборки должен быть объектом.")
    return result


def _text(value, title, maximum=240):
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("Некорректное поле манифеста: " + title)
    return value.strip()


def _base(kind, name, minecraft, loader, pin=""):
    name = _text(name, "название сборки")
    if not version_ids.valid(minecraft):
        raise ValueError("В архиве указана неподдерживаемая версия Minecraft.")
    loader = _text(loader, "загрузчик", 80)
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}", loader):
        raise ValueError("В архиве указан недопустимый загрузчик.")
    pin = build_archive._pin(pin) if pin else ""
    return {"format": kind, "name": name, "minecraft": minecraft, "loader": loader,
            "loaderVersion": pin or "", "files": [], "warnings": []}


def _id(prefix, path):
    return prefix + ":" + hashlib.sha256(path.encode("utf-8")).hexdigest()[:24]


def _entry(prefix, path, size, *, mode="embedded", required=True, hashes=None, downloads=None,
           hosts=None, source_url="", reason="", archive_path=None):
    if type(size) is not int or not 0 <= size <= MAX_ADDON:
        raise ValueError("Файл сборки превышает допустимый размер 512 МБ.")
    row = {"id": _id(prefix, path), "path": path, "size": size, "hashes": hashes or {},
           "required": required, "mode": mode, "downloads": downloads or [], "hosts": sorted(hosts or []),
           "sourceUrl": source_url, "reason": reason}
    if archive_path is not None:
        row["archivePath"] = archive_path
    return row


def _hashes(value, *, required=()):
    lengths = {"sha1": 40, "sha256": 64, "sha512": 128, "md5": 32}
    if not isinstance(value, dict) or not value:
        raise ValueError("Для файла в манифесте отсутствует контрольная сумма.")
    result = {}
    for algorithm, digest in value.items():
        if algorithm not in lengths:
            continue
        if not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{%d}" % lengths[algorithm], digest):
            raise ValueError("В манифесте указана неверная контрольная сумма.")
        result[algorithm] = digest.lower()
    if not result or any(algorithm not in result for algorithm in required):
        raise ValueError("В манифесте отсутствуют обязательные контрольные суммы.")
    return result


def _public_url(url, hosts):
    allowed_url(url, hosts)
    if (any(c.isspace() for c in url)
            or any(k.casefold().replace("_", "-") in {"api-key", "apikey", "access-token", "token", "key"}
                   for k, _ in parse_qsl(urlsplit(url).query))):
        raise ValueError("Адрес файла содержит недопустимые параметры.")
    return url


def _foreign_overrides(members, roots):
    """Only selected final layers are published; every archived path is checked."""
    layers = {root: [] for root in roots}
    for name, item in members.items():
        lifecycle.check()
        parts = name.rstrip("/").split("/")
        root = parts[0]
        if root in _MANIFESTS and len(parts) == 1:
            continue
        if len(parts) == 1 and root.casefold() in {"modlist.html", "readme.md", "readme.txt", "license", "license.txt"}:
            continue
        if root not in roots:
            raise ValueError("В архиве есть неизвестная папка вне overrides: " + name[:140])
        if len(parts) == 1:
            if not item.is_dir():
                raise ValueError("Папка overrides представлена файлом.")
            continue
        target = "/".join(parts[1:])
        _safe_content(target, directory=item.is_dir())
        if item.is_dir():
            continue
        if build_archive._plain_config(parts[1:]) and item.file_size > build_archive.MAX_CONFIG:
            raise ValueError("Файл настроек превышает 8 МБ.")
        layers[root].append(_entry("embedded", target, item.file_size, archive_path=name))
    return layers


def _merge(rows, *layers):
    result = {row["path"]: row for row in rows}
    if len(result) != len(rows):
        raise ValueError("В манифесте повторяется путь файла.")
    for layer in layers:
        for row in layer:
            result[row["path"]] = row
    paths, spelling = {}, {}
    for row in result.values():
        _register(paths, spelling, _parts(row["path"]), False)
    if len(result) > MAX_FILES or sum(row["size"] for row in result.values()) > MAX_TOTAL:
        raise ValueError("Состав сборки превышает допустимый размер или количество файлов.")
    return list(result.values())


def _blockharbor(archive, members):
    meta = _manifest(archive, members[build_archive.MANIFEST], 65536)
    if (meta.get("format") != "BlockHarbor" or type(meta.get("formatVersion")) is not int
            or meta["formatVersion"] not in {1, 2, 3}):
        raise ValueError("Неизвестный формат архива BlockHarbor.")
    name, minecraft, loader = input_profile(meta.get("name"), meta.get("minecraft"), meta.get("loader"))
    result = _base("blockharbor", name, minecraft, loader, meta.get("loaderVersion"))
    bundled = meta.get("loaderFiles") is True
    if (("loaderFiles" in meta and type(meta["loaderFiles"]) is not bool)
            or (meta["formatVersion"] in {2, 3}) != bundled):
        raise ValueError("Неподдерживаемое описание сохранённых файлов загрузчика.")
    options = meta.get("packOptions", [])
    if (not isinstance(options, list) or len(options) > 2 or any(
            not isinstance(line, str) or "\n" in line or "\r" in line or ":" not in line
            or line.partition(":")[0] not in {"resourcePacks", "incompatibleResourcePacks"}
            for line in options)):
        raise ValueError("Неверные параметры ресурс-паков в манифесте.")
    rows, _ = build_archive._members(archive, meta.get("worlds") is True, loader_bundle=bundled)
    bundle = loader_files.import_plan(archive, meta) if bundled else {}
    for item, parts in rows:
        hashes = {}
        if len(parts) == 3 and parts[:2] == (loader_files.SECTION, "objects"):
            hashes = {"sha256": parts[2], "sha1": bundle[parts[2]]["sha1"]}
        result["files"].append(_entry("blockharbor", "/".join(parts), item.file_size,
                                      hashes=hashes, archive_path=item.orig_filename))
    return result


def _modrinth(archive, members):
    meta = _manifest(archive, members["modrinth.index.json"])
    if type(meta.get("formatVersion")) is not int or meta["formatVersion"] != 1 or meta.get("game") != "minecraft":
        raise ValueError("Неизвестная версия формата Modrinth.")
    pack_version = _text(meta.get("versionId"), "версия сборки", 256)
    dependencies = meta.get("dependencies")
    if not isinstance(dependencies, dict) or not dependencies.get("minecraft"):
        raise ValueError("В архиве Modrinth отсутствует версия Minecraft.")
    loaders = [(key, value) for key, value in dependencies.items() if key != "minecraft"]
    if len(loaders) > 1:
        raise ValueError("В архиве указано несколько загрузчиков или неизвестных зависимостей.")
    key, pin = loaders[0] if loaders else ("vanilla", "")
    if loaders:
        _text(pin, "версия загрузчика", 150)
    result = _base("modrinth", meta.get("name"), dependencies["minecraft"], _LOADER_KEYS.get(key, key), pin)
    result["packVersion"] = pack_version
    files = meta.get("files")
    if not isinstance(files, list) or len(files) > MAX_REMOTE_FILES:
        raise ValueError("В архиве Modrinth неверный или слишком большой список файлов.")
    rows = []
    manifest_paths, manifest_spelling = {}, {}
    for file in files:
        lifecycle.check()
        if not isinstance(file, dict):
            raise ValueError("Некорректная запись файла Modrinth.")
        path = file.get("path")
        parts = _safe_content(path)
        _register(manifest_paths, manifest_spelling, parts, False)
        hashes = _hashes(file.get("hashes"), required=("sha1", "sha512"))
        env = file.get("env", {"client": "required", "server": "required"})
        if (not isinstance(env, dict) or set(env) - {"client", "server"}
                or any(not isinstance(value, str) or value not in {"required", "optional", "unsupported"}
                       for value in env.values())):
            raise ValueError("В архиве указана неизвестная среда установки файла.")
        env = {"client": env.get("client", "required"), "server": env.get("server", "required")}
        downloads = file.get("downloads")
        if not isinstance(downloads, list) or not 1 <= len(downloads) <= 8:
            raise ValueError("У файла Modrinth нет корректного списка загрузки.")
        hosts = set()
        for url in downloads:
            _public_url(url, _MR_ORIGINS)
            host = urlsplit(url).hostname
            hosts.update(_MR_GITHUB_REDIRECTS if host == "github.com" else {host})
        row = _entry("modrinth", path, file.get("fileSize"), mode="automatic", hashes=hashes,
                     required=env["client"] == "required", downloads=list(downloads), hosts=hosts,
                     source_url=downloads[0])
        if build_archive._plain_config(parts) and row["size"] > build_archive.MAX_CONFIG:
            raise ValueError("Файл настроек превышает 8 МБ.")
        if env["client"] != "unsupported":
            rows.append(row)
    layers = _foreign_overrides(members, ["overrides", "client-overrides", "server-overrides"])
    result["files"] = _merge(rows, layers["overrides"], layers["client-overrides"])
    if key not in {*_LOADER_KEYS, "vanilla"}:
        result["warnings"].append("Архив содержит неизвестную зависимость: " + key)
    return result


def _cf_loader(meta):
    minecraft = meta.get("minecraft")
    if not isinstance(minecraft, dict):
        raise ValueError("В архиве CurseForge отсутствует описание Minecraft.")
    loaders = minecraft.get("modLoaders")
    if not isinstance(loaders, list) or not 1 <= len(loaders) <= 8:
        raise ValueError("В архиве CurseForge отсутствует однозначный загрузчик.")
    if any(not isinstance(row, dict) or type(row.get("primary", False)) is not bool for row in loaders):
        raise ValueError("Некорректный список загрузчиков CurseForge.")
    primary = [row for row in loaders if row.get("primary") is True]
    if not primary and len(loaders) == 1:
        primary = loaders
    if len(primary) != 1:
        raise ValueError("В архиве CurseForge не выбран единственный основной загрузчик.")
    ident = _text(primary[0].get("id"), "загрузчик", 180)
    loader, sep, pin = ident.partition("-")
    if not sep or not pin:
        raise ValueError("В архиве CurseForge отсутствует точная версия загрузчика.")
    loader = loader.lower()
    return minecraft.get("version"), {"fabric": "fabric", "quilt": "quilt", "neoforge": "neoforge"}.get(loader, loader), pin


def _cf_data(api, path, **params):
    result = api.get(path, **params) if hasattr(api, "get") else api(path, **params)
    if not isinstance(result, dict) or "data" not in result:
        raise ValueError("CurseForge вернул неподдерживаемые метаданные.")
    return result["data"]


def _parallel_map(function, jobs, deadline):
    """At most four submitted operations, owned daemon workers, local abort."""
    parent = lifecycle.current_scope()
    child = lifecycle.CancellationScope()
    unlink = parent.on_cancel(child.cancel) if parent else lambda: None
    executor = None
    try:
        with lifecycle.bind(child):
            executor = lifecycle.Executor(max_workers=4, thread_name_prefix="bh-pack-metadata")
            iterator = iter(jobs)
            pending = set()
            exhausted = False
            while pending or not exhausted:
                lifecycle.check()
                if time.monotonic() >= deadline:
                    raise ValueError("Истекло время чтения официальных метаданных CurseForge. Повтори позже.")
                while not exhausted and len(pending) < 4:
                    try:
                        job = next(iterator)
                    except StopIteration:
                        exhausted = True
                    else:
                        pending.add(executor.submit(function, job))
                if not pending:
                    break
                done, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                lifecycle.check()
                # Observe all completed errors before scheduling more work.
                values = [future.result() for future in done]
                pending.difference_update(done)
                for value in values:
                    yield value
    except BaseException:
        child.cancel()
        raise
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
        unlink()


def _cf_metadata(api, requested):
    """Official bulk requests, four bounded workers, inherited cancellation."""
    jobs = []
    file_ids = list(dict.fromkeys(row["fileID"] for row in requested))
    project_ids = list(dict.fromkeys(row["projectID"] for row in requested))
    if callable(getattr(api, "post", None)):
        for path, field, ids in (("/mods/files", "fileIds", file_ids), ("/mods", "modIds", project_ids)):
            for start in range(0, len(ids), 50):
                jobs.append((path, {field: ids[start:start + 50]}))
    else:
        # Explicitly injected read-only API adapters may implement GET only.
        jobs.extend((f"/mods/{row['projectID']}/files/{row['fileID']}", None) for row in requested)
        jobs.extend((f"/mods/{pid}", None) for pid in project_ids)
    deadline = time.monotonic() + METADATA_TIMEOUT

    def resolve(job):
        path, body = job
        if body is None:
            data = _cf_data(api, path)
            data = [data]
        else:
            envelope = api.post(path, body)
            data = envelope.get("data") if isinstance(envelope, dict) else None
        if not isinstance(data, list) or len(data) > 50:
            raise ValueError("CurseForge вернул неверный пакет метаданных.")
        return ("files" if "/files" in path else "projects"), data

    result = {"files": {}, "projects": {}}
    if not jobs:
        return result
    with closing(_parallel_map(resolve, jobs, deadline)) as completed:
        for kind, rows in completed:
            lifecycle.check()
            for row in rows:
                if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] in result[kind]:
                    raise ValueError("CurseForge вернул неоднозначные идентификаторы файлов.")
                result[kind][row["id"]] = row
    # Some official File responses omit downloadUrl while the exact download
    # endpoint is available. Resolve only these cases, never guess a CDN path.
    missing = []
    for ref in requested:
        file = result["files"].get(ref["fileID"])
        project = result["projects"].get(ref["projectID"])
        if (isinstance(file, dict) and isinstance(project, dict)
                and file.get("modId") == ref["projectID"] and not file.get("downloadUrl")
                and project.get("allowModDistribution") is not False and file.get("isAvailable") is True):
            missing.append(ref)

    def resolve_url(ref):
        try:
            url = _cf_data(api, f"/mods/{ref['projectID']}/files/{ref['fileID']}/download-url")
            if not isinstance(url, str):
                return ref["fileID"], None
            _public_url(url, curseforge.CDN_HOSTS)
            return ref["fileID"], url
        except lifecycle.OperationCancelled:
            raise
        except (ValueError, OSError):
            return ref["fileID"], None

    if missing:
        with closing(_parallel_map(resolve_url, missing, deadline)) as completed:
            for fid, url in completed:
                if url:
                    result["files"][fid] = {**result["files"][fid], "downloadUrl": url}
    return result


def _cf_row(ref, metadata, minecraft, loader):
    pid, fid = ref["projectID"], ref["fileID"]
    row = _entry("curseforge", f"mods/curseforge-{pid}-{fid}.jar", 0,
                 mode="unavailable", required=ref["required"],
                 source_url=f"https://www.curseforge.com/projects/{pid}/files/{fid}",
                 reason="Нужны официальные метаданные точного файла CurseForge; по одному имени подтвердить файл нельзя.")
    row.update({"id": f"curseforge:{pid}:{fid}", "projectId": pid, "fileId": fid})
    file, project = metadata["files"].get(fid), metadata["projects"].get(pid)
    if (not isinstance(file, dict) or not isinstance(project, dict) or file.get("modId") != pid
            or file.get("gameId") != 432 or project.get("gameId") != 432
            or file.get("isAvailable") is not True or project.get("isAvailable") is False):
        return row
    kind = _CF_CLASSES.get(project.get("classId")) if type(project.get("classId")) is int else None
    if kind is None:
        row["reason"] = "Тип точного файла CurseForge не поддерживается импортом."
        return row
    try:
        filename = clean_filename(file.get("fileName"))
        path = kind + "/" + filename
        _safe_content(path)
        hashes_list = file.get("hashes")
        if not isinstance(hashes_list, list) or len(hashes_list) > 8:
            raise ValueError("Нет контрольных сумм.")
        hashes = {}
        for item in hashes_list:
            if not isinstance(item, dict):
                raise ValueError("Неверная контрольная сумма.")
            algorithm = {1: "sha1", 2: "md5"}.get(item.get("algo")) if type(item.get("algo")) is int else None
            if algorithm:
                if algorithm in hashes:
                    raise ValueError("Повтор контрольной суммы.")
                hashes[algorithm] = item.get("value")
        hashes = _hashes(hashes)
        size = file.get("fileLength")
        if type(size) is not int or not 0 < size <= MAX_ADDON:
            raise ValueError("Неверный размер файла.")
    except ValueError:
        row["reason"] = "Источник не предоставил корректный размер, имя и контрольную сумму точного файла."
        return row
    row.update({"path": path, "size": size, "hashes": hashes})
    versions = file.get("gameVersions")
    if (not isinstance(versions, list) or minecraft not in versions
            or (kind == "mods" and loader not in {value.lower() for value in versions if isinstance(value, str)})):
        row["reason"] = "Совместимость точного файла с Minecraft и загрузчиком сборки не подтверждена CurseForge."
        return row
    website = project.get("links", {}).get("websiteUrl") if isinstance(project.get("links"), dict) else None
    if website:
        try:
            _public_url(website, {"www.curseforge.com", "curseforge.com"})
            row["sourceUrl"] = website.rstrip("/") + "/files/" + str(fid)
        except ValueError:
            pass
    row["mode"] = "manual"
    row["reason"] = "Автоскачивание недоступно. Скачай точный файл на CurseForge и выбери его для проверки."
    if project.get("allowModDistribution") is not False and file.get("downloadUrl"):
        try:
            url = _public_url(file["downloadUrl"], curseforge.CDN_HOSTS)
            if not urlsplit(url).path.startswith("/files/"):
                raise ValueError("Неверный путь CDN.")
        except ValueError:
            row["reason"] = "Официальный API не предоставил поддерживаемый адрес автоскачивания. Выбери точный файл вручную."
        else:
            if "sha1" in hashes or "sha256" in hashes or "sha512" in hashes:
                # The shared downloader uses its SHA subset; final copy checks
                # every declared source hash, including a contradictory MD5.
                row.update({"mode": "automatic", "downloads": [url], "hosts": sorted(curseforge.CDN_HOSTS), "reason": ""})
            else:
                row["reason"] = "Источник предоставил только MD5: выбери файл вручную для проверки размера и доступной контрольной суммы."
    return row


def _curseforge(archive, members, api):
    meta = _manifest(archive, members["manifest.json"])
    if (meta.get("manifestType") != "minecraftModpack" or type(meta.get("manifestVersion")) is not int
            or meta["manifestVersion"] != 1):
        raise ValueError("Неизвестный формат архива CurseForge.")
    minecraft, loader, pin = _cf_loader(meta)
    result = _base("curseforge", meta.get("name"), minecraft, loader, pin)
    override = meta.get("overrides", "overrides")
    if len(_parts(override)) != 1 or override in _MANIFESTS:
        raise ValueError("Некорректная папка overrides в архиве CurseForge.")
    refs = meta.get("files")
    if not isinstance(refs, list) or len(refs) > MAX_REMOTE_FILES:
        raise ValueError("В архиве CurseForge неверный или слишком большой список файлов.")
    seen_projects, seen_files = set(), set()
    for ref in refs:
        if (not isinstance(ref, dict) or type(ref.get("projectID")) is not int
                or type(ref.get("fileID")) is not int or not 0 < ref["projectID"] < 2**31
                or not 0 < ref["fileID"] < 2**31 or type(ref.get("required", True)) is not bool):
            raise ValueError("В архиве CurseForge указаны неверные идентификаторы файлов.")
        if ref["projectID"] in seen_projects or ref["fileID"] in seen_files:
            raise ValueError("В архиве CurseForge повторяется проект или файл.")
        seen_projects.add(ref["projectID"])
        seen_files.add(ref["fileID"])
        ref.setdefault("required", True)
    layers = _foreign_overrides(members, [override])
    metadata = {"files": {}, "projects": {}}
    available = api.configured() if callable(getattr(api, "configured", None)) else True
    if refs and available:
        try:
            metadata = _cf_metadata(api, refs)
        except lifecycle.OperationCancelled:
            raise
        except (ValueError, OSError):
            result["warnings"].append("Официальные метаданные CurseForge недоступны. Точные файлы пока нельзя подтвердить.")
    elif refs:
        result["warnings"].append("Ключ интеграции CurseForge не настроен. Без официальных метаданных обязательные файлы нельзя подтвердить.")
    rows = [_cf_row(ref, metadata, minecraft, loader) for ref in refs]
    # An embedded override must not silently satisfy a missing exact CF file.
    # Same-path duplicates can otherwise bypass source identity checks.
    keys = {_key(_parts(row["path"])) for row in rows}
    if any(_key(_parts(row["path"])) in keys for row in layers[override]):
        raise ValueError("Файл overrides конфликтует с точным файлом CurseForge.")
    result["files"] = _merge(rows, layers[override])
    return result


def inspect_archive(path, *, curseforge_api=None):
    """Return a bounded preview/installation plan without publishing anything."""
    lifecycle.check()
    path = Path(path)
    try:
        st = path.lstat()
        if build_archive._reparse(st) or not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= MAX_ZIP:
            raise ValueError("Нужен обычный архив сборки размером до 8 ГБ.")
        with path.open("rb") as source:
            build_archive._directory_limit(source)
            with zipfile.ZipFile(source) as archive:
                # MultiMC archives may use .minecraft, which deliberately
                # fails the normal pack-path policy. The BTA adapter owns a
                # separate bounded preflight and accepts one reviewed recipe.
                names = archive.namelist()
                # An ordinary archive may legitimately carry a similarly
                # named configuration file. Its root manifest takes priority;
                # that adapter still rejects any extraneous root controls.
                special = not any(name in _MANIFESTS for name in names) and any(
                    len(name.rstrip("/").split("/")) <= 2
                    and name.rstrip("/").split("/")[-1].casefold() in {"mmc-pack.json", "instance.cfg"}
                    for name in names)
                if special:
                    from . import bta
                    result = bta.inspect_archive(archive)
                else:
                    manifest, members = _preflight(archive)
                    if manifest == "blockharbor.json":
                        result = _blockharbor(archive, members)
                    elif manifest == "modrinth.index.json":
                        result = _modrinth(archive, members)
                    else:
                        result = _curseforge(archive, members, curseforge if curseforge_api is None else curseforge_api)
        current = path.stat()
        if (current.st_size, current.st_mtime_ns, current.st_ino) != (st.st_size, st.st_mtime_ns, st.st_ino):
            raise ValueError("Архив изменился во время чтения. Выбери его заново.")
        result["archiveSize"] = st.st_size
        return result
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, struct.error, UnicodeError) as exc:
        raise ValueError("Не удалось прочитать архив сборки. Проверь его целостность.") from exc
