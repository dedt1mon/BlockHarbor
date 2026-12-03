"""One reviewed official BTA profile, imported and launched without Prism.

This is deliberately not a MultiMC interpreter. Archive metadata is compared
with the reviewed release, and all executable launch parameters come from the
bundled recipe. instance.cfg, pathmap.json and launcher hooks are never applied.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import stat
import tempfile
import zipfile
from functools import lru_cache
from pathlib import Path

from . import build_archive, lifecycle

RECEIPT = ".blockharbor-bta.json"
CLIENT = "resources/blockharbor-bta/client.jar"
MAX_METADATA = 128 * 1024
MAX_FILES = 256
MAX_TOTAL = 128 * 1024 * 1024
COMPONENTS = {"net.minecraft", "org.lwjgl", "custom.jarmod.bta"}


@lru_cache(maxsize=1)
def _catalog():
    return json.loads(Path(__file__).with_name("bta_catalog.json").read_text(encoding="utf-8"))


def _canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("В компоненте BTA повторяется поле: " + str(key)[:80])
        result[key] = value
    return result


def _read_json(archive, info):
    if info.file_size > MAX_METADATA:
        raise ValueError("Описание компонента BTA превышает допустимый размер.")
    try:
        value = json.loads(archive.read(info).decode("utf-8-sig"), object_pairs_hook=_pairs)
    except (UnicodeError, RecursionError, json.JSONDecodeError):
        raise ValueError("Повреждено описание компонента BTA: " + info.filename[:120]) from None
    if not isinstance(value, dict):
        raise ValueError("Описание компонента BTA должно быть объектом.")
    return value


def _hash_stream(stream):
    result = hashlib.sha256()
    while block := stream.read(1024 * 1024):
        lifecycle.check()
        result.update(block)
    return result.hexdigest()


def _file_digest(path):
    with path.open("rb") as source:
        return _hash_stream(source)


def _preflight(archive):
    # Reuse the common Windows/Unicode/duplicate path policy, without adding
    # arbitrary instance roots or launcher control files to the generic importer.
    from .pack_sources import _parts, _register

    infos = archive.infolist()
    if not 1 <= len(infos) <= MAX_FILES:
        raise ValueError("Этот архив не является поддерживаемым официальным профилем BTA.")
    members, paths, spelling, total = {}, {}, {}, 0
    for info in infos:
        lifecycle.check()
        name = info.orig_filename
        directory = name.endswith("/")
        parts = _parts(name[:-1] if directory else name)
        mode = stat.S_IFMT(info.external_attr >> 16)
        if (mode not in (0, stat.S_IFREG, stat.S_IFDIR) or info.external_attr & 0x400
                or info.flag_bits & 1
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or mode == stat.S_IFDIR and not directory
                or directory and (info.file_size or mode == stat.S_IFREG)):
            raise ValueError("В профиле BTA есть ссылка, шифрование или неподдерживаемый тип ZIP.")
        _register(paths, spelling, parts, directory)
        total += info.file_size
        if info.file_size > MAX_TOTAL or total > MAX_TOTAL:
            raise ValueError("Официальный профиль BTA превышает допустимый размер.")
        if info.file_size > 8 * 1024**2 and info.file_size > max(1, info.compress_size) * 350:
            raise ValueError("Недопустимая степень сжатия профиля BTA.")
        members[name] = info
    candidates = [name for name, info in members.items() if not info.is_dir()
                  and name.split("/")[-1] == "mmc-pack.json" and len(name.split("/")) <= 2]
    if len(candidates) != 1:
        raise ValueError("Нужен один официальный профиль BTA с mmc-pack.json в корне.")
    prefix = candidates[0].removesuffix("mmc-pack.json")
    normalized = {}
    for name, info in members.items():
        if prefix and name == prefix and info.is_dir():
            continue
        if not name.startswith(prefix):
            raise ValueError("Вне профиля BTA найден неподдерживаемый файл: " + name[:120])
        normalized[name[len(prefix):]] = info
    return normalized


def sound_path(source):
    """The path mapping used by the pinned official BTA sound downloader."""
    from .pack_hub import _path
    if not isinstance(source, str) or not source.startswith(
            ("newsound/", "sound/", "streaming/", "newmusic/", "music/", "btamusic/")):
        raise ValueError("Неподдерживаемый путь звукового ресурса BTA.")
    name = source
    for old, new in (("newsound/", ""), ("sound/", ""), ("streaming/", "record/"), ("newmusic/", "music/")):
        if name.startswith(old):
            name = new + name[len(old):]
    return "/".join(_path("resources/minecraft/sounds/" + name))


def _sound_entries():
    from .pack_sources import _entry, _key
    result, seen = [], set()
    for row in _catalog().get("sounds", []):
        path = sound_path(row["sourcePath"])
        key = _key(path.split("/"))
        if path != row["path"] or key in seen:
            raise ValueError("В проверенном каталоге звуков BTA конфликтуют пути.")
        seen.add(key)
        result.append(_entry("bta-sound", path, row["size"], mode="automatic",
                             hashes={"sha256": row["sha256"]}, downloads=[row["url"]],
                             hosts={"api.betterthanadventure.net"}, source_url=_catalog()["sourceUrl"],
                             reason="Официальный звуковой ресурс BTA"))
    return result


def inspect_archive(archive):
    """Produce the normal import plan, with every executable component pinned."""
    catalog = _catalog()
    members = _preflight(archive)
    pack = _read_json(archive, members["mmc-pack.json"])
    components = pack.get("components")
    if not isinstance(components, list) or not 1 <= len(components) <= 32:
        raise ValueError("В профиле MultiMC отсутствует поддерживаемый список компонентов BTA.")
    uids = []
    for component in components:
        if not isinstance(component, dict) or not isinstance(component.get("uid"), str):
            raise ValueError("Повреждён компонент профиля BTA.")
        uid = component["uid"]
        if uid not in COMPONENTS:
            raise ValueError("Не поддерживается компонент профиля MultiMC: " + uid[:120]
                             + ". Доступен только официальный профиль BTA " + catalog["release"] + ".")
        if uid in uids:
            raise ValueError("В профиле повторяется компонент BTA: " + uid)
        uids.append(uid)
    if set(uids) != COMPONENTS:
        missing = ", ".join(sorted(COMPONENTS - set(uids)))
        raise ValueError("В официальном профиле BTA отсутствует компонент: " + missing)
    for name in ("mmc-pack.json", "patches/net.minecraft.json", "patches/org.lwjgl.json",
                 "patches/custom.jarmod.bta.json"):
        info = members.get(name)
        if info is None or info.is_dir():
            raise ValueError("В профиле BTA отсутствует компонент: " + name)
        value = pack if name == "mmc-pack.json" else _read_json(archive, info)
        if name.endswith("custom.jarmod.bta.json") and value.get("version") != "8_0_1":
            raise ValueError("Поддерживается официальный BTA " + catalog["release"]
                             + "; в архиве указан выпуск " + str(value.get("version", "неизвестен"))[:80] + ".")
        if _canonical(value) != catalog["members"][name]["canonicalSha256"]:
            raise ValueError("Неподдерживаемый или изменённый компонент BTA: " + name
                             + ". Выбери официальный профиль выпуска " + catalog["release"] + ".")
    allowed = set(catalog["members"])
    for name, info in members.items():
        if info.is_dir():
            if name not in {"patches/", "jarmods/"}:
                raise ValueError("Неподдерживаемая папка в официальном профиле BTA: " + name[:120])
        elif name not in allowed:
            raise ValueError("Неподдерживаемый файл профиля BTA: " + name[:120]
                             + ". Импорт произвольных архивов MultiMC пока недоступен.")
    jar = members.get("jarmods/bta.jar")
    pinned = catalog["members"]["jarmods/bta.jar"]
    if jar is None or jar.is_dir() or jar.file_size != pinned["size"]:
        raise ValueError("В профиле отсутствует точный клиент BTA " + catalog["release"] + ".")
    with archive.open(jar) as source:
        if _hash_stream(source) != pinned["sha256"]:
            raise ValueError("Клиент BTA не совпадает с официальным выпуском " + catalog["release"] + ".")
    warnings = ["Поддерживается только этот официальный выпуск BTA; другие профили MultiMC/Prism не поддерживаются."]
    config = members.get("instance.cfg")
    if config is not None:
        if config.file_size > MAX_METADATA:
            raise ValueError("Настройки профиля BTA превышают допустимый размер.")
        data = archive.read(config)
        if hashlib.sha256(data).hexdigest() != catalog["members"]["instance.cfg"]["sha256"]:
            warnings.append("Настройки лаунчера из instance.cfg пропущены: чужие команды, Java, JVM-параметры и пути не применяются.")
    sounds = _sound_entries()
    sound_bytes = sum(row["size"] for row in sounds)
    sound_size = f"{sound_bytes / 1_000_000:.1f}".replace(".", ",")
    supported = True
    support_reason = "Официальный профиль BTA проверен; запуск встроен в BlockHarbor."
    try:
        _platform()
    except ValueError as exc:
        supported, support_reason = False, str(exc)
    return {
        "format": "bta", "name": "Better than Adventure! " + catalog["release"],
        "minecraft": catalog["minecraft"], "loader": "bta", "loaderVersion": catalog["release"],
        "release": catalog["release"], "supported": supported,
        "supportReason": support_reason,
        "components": ["Better than Adventure! " + catalog["release"], "Minecraft Beta 1.7.3",
                       "LWJGL " + catalog["lwjgl"], "Temurin Java 17.0.19+10 (64 бита)"]
                      + ([f"Файлы звуков BTA: {len(sounds)} · {sound_size} МБ"] if sounds else []),
        "warnings": warnings,
        "files": [{"id": "bta:client-" + catalog["release"], "path": CLIENT, "size": pinned["size"],
                   "hashes": {"sha256": pinned["sha256"]}, "required": True, "mode": "embedded",
                   "downloads": [], "hosts": [], "sourceUrl": catalog["sourceUrl"],
                   "reason": "Официальный клиент BTA", "archivePath": jar.filename}] + sounds,
    }


def supports_manifest(meta):
    catalog = _catalog()
    supported = (meta.get("minecraft") == catalog["minecraft"] and meta.get("loader") == "bta"
                 and meta.get("loaderVersion") == catalog["release"])
    return supported, ("Поддерживается официальный профиль BTA " + catalog["release"] + "."
                       if supported else "Этот выпуск или состав компонентов BTA пока не поддерживается.")


def _safe(path, root):
    path, root = Path(path), Path(root).resolve()
    if not path.resolve().is_relative_to(root):
        raise ValueError("Папка компонентов BTA перенаправлена.")
    for parent in (path, *path.parents):
        if parent.exists() or parent.is_symlink():
            st = parent.lstat()
            if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
                raise ValueError("В папке компонентов BTA обнаружена ссылка или перенаправление.")
        if parent == root:
            return path
    raise ValueError("Компонент BTA находится вне папки сборки.")


def _receipt():
    catalog = _catalog()
    return {"format": 1, "release": catalog["release"], "minecraft": catalog["minecraft"],
            "recipeSha256": _canonical(catalog)}


def _verify(path, row):
    try:
        return (path.is_file() and not path.is_symlink() and path.stat().st_size == row["size"]
                and _file_digest(path) == row["sha256"])
    except OSError:
        return False


def _platform():
    system = "windows" if os.name == "nt" else "linux" if platform.system() == "Linux" else ""
    if not system or platform.machine().lower() not in {"x86_64", "amd64"}:
        raise ValueError("Этот профиль BTA проверяется для Windows и Linux на 64-битном процессоре x86.")
    return system


def _merge_client(base, client, target):
    """Reproduce the official jarmod overlay in a private, deterministic JAR."""
    with zipfile.ZipFile(base) as vanilla, zipfile.ZipFile(client) as bta:
        entries = {}
        for source in (vanilla, bta):
            for info in source.infolist():
                lifecycle.check()
                # BTA resolves asset and language directories as classpath
                # resources. Keeping only file entries makes those lookups
                # return null despite every texture still being in the JAR.
                if not info.filename.upper().startswith("META-INF/"):
                    entries[info.filename] = (source, info)
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as output:
            for name in sorted(entries):
                lifecycle.check()
                source, original = entries[name]
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (0o40755 if original.is_dir() else 0o100644) << 16
                if original.is_dir():
                    info.external_attr |= 0x10
                output.writestr(info, source.read(original))


def _metadata(system):
    catalog = _catalog()
    libraries = []
    for row in catalog["libraries"]:
        if row["platform"] not in {"any", system}:
            continue
        libraries.append({"name": row["name"], "downloads": {"artifact": {
            "path": row["path"].removeprefix("libraries/"), "url": row["url"],
            "sha1": row["sha1"], "size": row["size"]}}})
    return {
        "id": catalog["installed"], "type": "old_beta", "mainClass": catalog["mainClass"],
        "libraries": libraries, "jar": catalog["installed"],
        "arguments": {"game": list(catalog["gameArguments"]),
                      "jvm": list(catalog["jvmArguments"]) + ["-Djava.library.path=${natives_directory}",
                                                              "-cp", "${classpath}"]},
        "javaVersion": {"component": "java-runtime-gamma", "majorVersion": 17},
    }


def prepare_import(content, meta, cache, status=lambda _: None):
    """Complete the pinned runtime while the imported instance is unpublished."""
    supported, reason = supports_manifest(meta)
    if not supported:
        raise ValueError(reason)
    from . import game
    content = Path(content).resolve()
    for row in _catalog().get("sounds", []):
        if not _verify(_safe(content / row["path"], content), row):
            raise ValueError("Звуковой ресурс BTA не прошёл проверку: " + row["sourcePath"])
    _safe(content / RECEIPT, content)
    game._atomic_json(content / RECEIPT, _receipt())
    record = prepare(cache, content, status)
    # These files are fully prepared before the first launch. Disable only the
    # game's redundant downloader in a brand-new profile, never on later Play
    # or over an existing user's options file.
    options = _safe(content / "options.txt", content)
    if _catalog().get("sounds") and not options.exists():
        with lifecycle.guard(), options.open("xb") as output:
            output.write(b"downloadSoundfiles:false\n")
            output.flush()
            os.fsync(output.fileno())
    return record


def prepare(cache, instance, status=lambda _: None):
    """Repair checked components, then write the ordinary direct-launch stamp."""
    from . import game, pinned_runtime, preparation
    from .transfers import TransferManager

    lifecycle.check()
    cache, instance = Path(cache).resolve(), Path(instance).resolve()
    catalog = _catalog()
    system = _platform()
    receipt = _safe(instance / RECEIPT, instance)
    try:
        if receipt.stat().st_size > MAX_METADATA or json.loads(receipt.read_bytes()) != _receipt():
            raise ValueError
    except (OSError, ValueError, RecursionError):
        raise ValueError("Сначала импортируй официальный профиль BTA " + catalog["release"]
                         + " через «Сборки → Загрузить сборку».") from None
    client = _safe(instance / CLIENT, instance)
    if not _verify(client, catalog["members"]["jarmods/bta.jar"]):
        raise ValueError("Клиент BTA изменён или повреждён. Импортируй официальный профиль в отдельную сборку.")
    with game._install_lock(cache), preparation.job(status, cache=cache) as progress:
        # Base, libraries and pinned Java all live directly under this cache.
        _safe(cache / "download-cache", cache)
        transfers = TransferManager(cache)
        try:
            def fetch(row, target):
                lifecycle.check()
                target = _safe(target, cache)
                target.parent.mkdir(parents=True, exist_ok=True)
                if _verify(target, row):
                    return
                hosts = {"libraries.minecraft.net", "launcher.mojang.com", "piston-data.mojang.com",
                         "repo.maven.apache.org", "jitpack.io", "github.com", "objects.githubusercontent.com",
                         "release-assets.githubusercontent.com"}
                transfers.download(row["url"], target, size=row["size"], max_size=row["size"],
                                   hashes={"sha256": row["sha256"]}, hosts=hosts,
                                   title=row.get("name", "Компонент BTA"), category="game", status=progress)

            status("Подготавливаем проверенные компоненты BTA " + catalog["release"] + "…")
            base = _safe(cache / catalog["base"]["path"], cache)
            fetch(catalog["base"], base)
            for row in catalog["libraries"]:
                if row["platform"] in {"any", system}:
                    fetch(row, _safe(cache / row["path"], cache))
            java = pinned_runtime.ensure(cache, catalog["java"], fetch, status)
            version = catalog["installed"]
            directory = _safe(cache / "versions" / version, cache)
            directory.mkdir(parents=True, exist_ok=True)
            merged = _safe(directory / (version + ".jar"), cache)
            if not _verify(merged, catalog["merged"]):
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(dir=directory, prefix=".blockharbor-bta-", delete=False) as out:
                        temporary = Path(out.name)
                    _merge_client(base, client, temporary)
                    if not _verify(temporary, catalog["merged"]):
                        raise ValueError("Объединённый клиент BTA не прошёл проверку содержимого.")
                    with lifecycle.guard():
                        os.replace(temporary, merged)
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
            game._atomic_json(_safe(directory / (version + ".json"), cache), _metadata(system))
            record = {"version": catalog["minecraft"], "loader": "bta", "loader_version": catalog["release"],
                      "id": version, "cache": str(cache), "java": str(java)}
            game._atomic_json(_safe(instance / game.STAMP, instance), record)
            return record
        finally:
            transfers.close()
