"""One pinned, explicitly experimental Cleanroom 1.12.2 test combination.

This is not a Forge replacement or a general MultiMC importer. The authentic
Cleanroom installer is read as data: its complete library list replaces the
vanilla list, and its Java installer/processors are never executed. A candidate
can be exercised by the acceptance tool while ordinary creation stays closed
until the release's Windows, world, modset and frame-time checks are recorded.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

from . import compatibility, lifecycle, pinned_runtime, preparation
from .build_care import BUILD_SECTIONS, PROFILE_SETTINGS, _copy_sections, _walk
from .modfiles import file_hash, file_stamp, publish_new
from .store import input_profile, require_idle_files
from .transfers import TransferManager

CATALOG = json.loads(Path(__file__).with_name("cleanroom_catalog.json").read_text(encoding="utf-8"))
RELEASE_READY = False
RECEIPT = ".blockharbor-cleanroom.json"
PENDING_CHECKS = (
    "windows-clean-world-reopen", "windows-modset-world-reopen",
    "same-pc-graphics", "forge-cleanroom-frame-time-comparison",
)
_HOSTS = frozenset({"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"})
_LIBRARY_HOSTS = frozenset({"repo.maven.apache.org", "libraries.minecraft.net", "maven.cleanroommc.com", "github.com"})
_SHA1 = re.compile(r"[a-f0-9]{40}\Z")
# Exact IDs read from Forge metadata; filenames alone never establish a match.
# Warnings distinguish upstream-declared incompatibility from superseded mods.
_MOD_NOTICES = {
    "phosphor-lighting": ("incompatible", "Phosphor", "В руководстве Cleanroom указан как несовместимый."),
    "phosphor": ("incompatible", "Phosphor", "В руководстве Cleanroom указан как несовместимый."),
    "advancedshader": ("incompatible", "AdvancedShader", "Бинарные патчи несовместимы с Cleanroom."),
    "foamfix": ("warning", "FoamFix", "Авторы Cleanroom предупреждают о проблемах этой устаревшей реализации."),
    "vanillafix": ("warning", "VanillaFix", "В руководстве Cleanroom рекомендована замена; совместимость не подтверждена."),
    "texfix": ("warning", "TexFix", "В руководстве Cleanroom рекомендована замена; совместимость не подтверждена."),
    "essential": ("warning", "Essential", "Авторы Cleanroom отмечают известные проблемы."),
}


def availability(version="1.12.2"):
    platform_reason = ""
    try:
        pinned_runtime.platform_id()
    except ValueError as exc:
        platform_reason = str(exc)
    supported = version == CATALOG["minecraft"] and RELEASE_READY and not platform_reason
    return {"id": "cleanroom", "name": "Cleanroom · экспериментально", "supported": supported,
            "visible": supported, "experimental": True, "minecraft": CATALOG["minecraft"],
            "loaderVersion": CATALOG["loaderVersion"], "javaVersion": CATALOG["java"]["version"],
            "celeritasVersion": CATALOG["celeritas"]["version"], "recipeId": CATALOG["recipeId"],
            "components": [{"name": item["title"], "version": item["version"], "sha256": item["sha256"]}
                           for item in managed_mods()],
            "pending": [] if supported else list(PENDING_CHECKS), "stale": False,
            "message": platform_reason or (("Закреплённая экспериментальная связка для Minecraft 1.12.2: "
                         + ", ".join(item["title"] + " " + item["version"] for item in managed_mods()) + ".") if supported else
                        "Cleanroom пока проходит проверку. Создание в обычном окне станет доступно после "
                        "проверки графики, сохранения, повторного открытия мира и выбранных модов на Windows.")}


def managed_mods():
    return [{"id": "celeritas", "title": "Celeritas", **CATALOG["celeritas"]}, *CATALOG.get("requiredMods", [])]


def require_ready(version="1.12.2"):
    state = availability(version)
    if version != CATALOG["minecraft"]:
        raise ValueError("Cleanroom в этом комплекте предназначен только для Minecraft 1.12.2.")
    if not state["supported"]:
        raise ValueError(state["message"])


def _json(path):
    if not path.is_file() or not 0 < path.stat().st_size <= 65536:
        raise ValueError("Повреждена запись тестовой связки Cleanroom.")
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("Повреждена запись тестовой связки Cleanroom.")
    return value


def _read_receipt(instance):
    path = pinned_runtime.contained(instance, RECEIPT)
    if not path.exists():
        return None
    value = _json(path)
    if value.get("format") != 1 or value.get("recipeId") != CATALOG["recipeId"]:
        raise ValueError("У этой сборки другая тестовая связка Cleanroom. Создай отдельную копию для нового комплекта.")
    return value


def _download(artifact, destination, transfers, status):
    if pinned_runtime.verified(destination, artifact):
        return
    transfers.download(artifact["url"], destination, hashes={"sha256": artifact["sha256"]},
                       size=artifact["size"], max_size=512 * 1024**2, hosts=_HOSTS,
                       title=artifact["name"], category="runtime", status=status)
    if not pinned_runtime.verified(destination, artifact):
        raise ValueError("Контрольная сумма компонента Cleanroom не совпала: " + artifact["name"])


def _platform_library(row, platform):
    system, arch = platform.split("-", 1)
    allowed = not row.get("rules")
    for rule in row.get("rules", []):
        if set(rule) - {"action", "os"} or rule.get("action") not in {"allow", "disallow"}:
            raise ValueError("Неподдерживаемое правило библиотеки Cleanroom.")
        os_rule = rule.get("os", {})
        if set(os_rule) - {"name", "arch"}:
            raise ValueError("Неподдерживаемое правило платформы Cleanroom.")
        if os_rule.get("name", system) == system and os_rule.get("arch", arch) == arch:
            allowed = rule["action"] == "allow"
    if not allowed:
        return None
    value = copy.deepcopy(row)
    value.pop("rules", None)
    if value.get("natives"):
        native = value["natives"].get(system)
        if not native:
            return None
        value["natives"] = {system: native}
        value["downloads"]["classifiers"] = {native: value["downloads"]["classifiers"][native]}
    return value


def profile_from_installer(installer, platform):
    """Interpret only the pinned release's complete launcher profile."""
    if platform not in CATALOG["java"]["platforms"]:
        raise ValueError("Неподдерживаемая платформа Cleanroom.")
    if not pinned_runtime.verified(installer, CATALOG["installer"]):
        raise ValueError("Установщик Cleanroom не соответствует закреплённому выпуску.")
    try:
        with zipfile.ZipFile(installer) as archive:
            for name in ("install_profile.json", "version.json"):
                if not 0 < archive.getinfo(name).file_size <= 1024**2:
                    raise ValueError("Описание Cleanroom превышает допустимый размер.")
            install = json.loads(archive.read("install_profile.json"))
            profile = json.loads(archive.read("version.json"))
        if (install.get("minecraft") != "1.12.2" or install.get("cleanroomVersion") != CATALOG["loaderVersion"]
                or install.get("processors") or profile.get("inheritsFrom")
                or profile.get("id") != "Cleanroom-" + CATALOG["loaderVersion"]
                or profile.get("mainClass") != "top.outlands.foundation.boot.Foundation"
                or profile.get("javaVersion", {}).get("majorVersion") != 25
                or not 0 < len(profile["libraries"]) <= 512):
            raise ValueError("Установщик содержит неподдерживаемый компонент Cleanroom.")
        profile["id"] += "-bh-" + platform
        # The whole list is authoritative. Adding inheritsFrom=1.12.2 would
        # accidentally reintroduce LWJGL2/old Guava/ASM and break this loader.
        profile.pop("javaVersion", None)
        libraries = []
        for original in profile["libraries"]:
            row = _platform_library(original, platform)
            if row is None:
                continue
            if not re.fullmatch(r"[A-Za-z0-9_.+:-]+", row["name"]):
                raise ValueError("Некорректная координата библиотеки Cleanroom.")
            downloads = row.get("downloads", {})
            entries = []
            for classifier, item in downloads.get("classifiers", {}).items():
                if "path" not in item:
                    group, artifact, version = row["name"].split(":")[:3]
                    if not re.fullmatch(r"[A-Za-z0-9_-]+", classifier):
                        raise ValueError("Некорректный native-компонент Cleanroom.")
                    item["path"] = (group.replace(".", "/") + "/" + artifact + "/" + version
                                    + "/" + artifact + "-" + version + "-" + classifier + ".jar")
                entries.append(item)
            if downloads.get("artifact"):
                entries.append(downloads["artifact"])
            if not entries:
                raise ValueError("В описании Cleanroom отсутствует хеш библиотеки.")
            for item in entries:
                pinned_runtime.contained(Path.cwd(), item["path"])
                if not _SHA1.fullmatch(item["sha1"]) or type(item["size"]) is not int or not 0 < item["size"] <= 512 * 1024**2:
                    raise ValueError("Некорректная контрольная сумма библиотеки Cleanroom.")
                if not item["url"]:
                    if row["name"] != "com.cleanroommc:cleanroom:" + CATALOG["loaderVersion"] + ":universal":
                        raise ValueError("Неизвестный встроенный компонент Cleanroom: " + row["name"])
                    item["url"] = CATALOG["universal"]["url"]
                parsed = urlsplit(item["url"])
                if (parsed.scheme != "https" or parsed.hostname not in _LIBRARY_HOSTS
                        or parsed.username or parsed.password or parsed.fragment or parsed.port not in (None, 443)):
                    raise ValueError("Неподдерживаемый источник библиотеки Cleanroom.")
            libraries.append(row)
        profile["libraries"] = libraries
        return profile
    except (zipfile.BadZipFile, KeyError, TypeError, AttributeError, RecursionError) as error:
        raise ValueError("Установщик Cleanroom не содержит поддерживаемого профиля.") from error


def launch_options(record):
    if record.get("cleanroomRecipe") != CATALOG["recipeId"] or record.get("loader_version") != CATALOG["loaderVersion"]:
        raise ValueError("Сначала подготовь закреплённую связку Cleanroom.")
    # JDK25's foreign-memory/native integrations in this exact official profile.
    return ["--enable-native-access=ALL-UNNAMED"]


def _managed_mod(instance, source, spec, *, install_new=True, check_only=False):
    folder = pinned_runtime.contained(instance, "mods")
    folder.mkdir(exist_ok=True)
    target = pinned_runtime.contained(folder, spec["name"])
    versioned = pinned_runtime.contained(folder, "1.12.2")
    candidates = [*folder.iterdir(), *(versioned.iterdir() if versioned.is_dir() else [])]
    for path in sorted(candidates):
        lifecycle.check()
        pinned_runtime.contained(folder, path.relative_to(folder).as_posix())
        if not path.is_file() or not path.name.lower().endswith((".jar", ".jar.disabled")):
            continue
        exact_name = path.name.casefold().removesuffix(".disabled") == target.name.casefold()
        info = compatibility._metadata(path, file_stamp(path), "forge")
        if exact_name or spec["id"] in info.provided:
            if path.name.lower().endswith(".disabled"):
                raise ValueError(spec["title"] + " отключён в этой тестовой сборке. Включи его явно перед проверкой связки.")
            if pinned_runtime.verified(path, spec):
                return path
            raise ValueError("В тестовой сборке уже есть другая версия " + spec["title"] + ": " + path.name
                             + ". Файлы не перезаписаны; проверь отдельную копию.")
    if not install_new:
        raise ValueError(spec["title"] + " удалён из этой тестовой связки. Верни закреплённый JAR или создай новую "
                         "тестовую сборку. Лаунчер не добавляет удалённый мод без запроса.")
    if check_only:
        return None
    with tempfile.NamedTemporaryFile(prefix=".cleanroom-mod-", dir=folder, delete=False) as output:
        staged = Path(output.name)
    try:
        shutil.copyfile(source, staged)
        if not pinned_runtime.verified(staged, spec):
            raise ValueError(spec["title"] + " изменился во время копирования.")
        with lifecycle.guard():
            publish_new(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    return target


def _celeritas(instance, source, *, install_new=True):
    return _managed_mod(instance, source, managed_mods()[0], install_new=install_new)


def _game_files(cache, profile, progress, callbacks):
    """Download only declared artifacts, without guessed Maven fallback JARs."""
    from . import game
    import minecraft_launcher_lib as mc

    downloader = preparation.Download(progress, cache=cache)
    try:
        def fetch(item):
            path, metadata = item
            pinned_runtime.contained(cache, path.relative_to(cache).as_posix())
            downloader(metadata["url"], path, sha1=metadata["sha1"], minecraft_directory=cache)

        libraries = game._library_files(cache, profile)
        with lifecycle.Executor(max_workers=6) as executor:
            futures = [executor.submit(fetch, row) for row in libraries]
            for future in futures:
                future.result()
        client = profile["downloads"]["client"]
        target = game._manifest_path(cache, profile["id"]).with_suffix(".jar")
        downloader(client["url"], target, sha1=client["sha1"], minecraft_directory=cache)
        mc.install.install_assets(profile, str(cache), callbacks)
    finally:
        downloader.close()


def prepare(cache, instance, status=lambda _message: None):
    """Prepare/repair the pinned candidate, independently of release visibility."""
    from . import game
    target_platform = pinned_runtime.platform_id()
    cache, instance = Path(cache).resolve(), Path(instance).absolute()
    pinned_runtime.contained(instance, RECEIPT)
    receipt = _read_receipt(instance)
    instance.mkdir(parents=True, exist_ok=True)
    require_idle_files(instance)
    with game._install_lock(cache), preparation.job(status, cache=cache) as progress, ExitStack() as stack:
        transfers = TransferManager(cache)
        stack.callback(transfers.close)
        objects = pinned_runtime.contained(cache, "cleanroom-objects")
        objects.mkdir(exist_ok=True)

        def fetched(spec):
            path = pinned_runtime.contained(objects, spec["sha256"])
            _download(spec, path, transfers, progress)
            return path

        installer = fetched(CATALOG["installer"])
        mods = [(spec, fetched(spec)) for spec in managed_mods()]
        java = pinned_runtime.ensure(cache, CATALOG["java"],
                                     lambda spec, path: _download(spec, path, transfers, progress), progress)
        profile = profile_from_installer(installer, target_platform)
        installed = profile["id"]
        # Extract just the publisher's universal JAR, after authenticating the
        # enclosing installer. No scripts, native installer or processors run.
        universal = next(row["downloads"]["artifact"] for row in profile["libraries"]
                         if row["name"].startswith("com.cleanroommc:cleanroom:"))
        target = pinned_runtime.contained(cache, "libraries/" + universal["path"])
        if not pinned_runtime.verified(target, CATALOG["universal"]):
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(installer) as archive:
                raw = archive.read("maven/" + universal["path"])
            if (len(raw) != CATALOG["universal"]["size"]
                    or hashlib.sha256(raw).hexdigest() != CATALOG["universal"]["sha256"]):
                raise ValueError("Встроенный JAR Cleanroom не соответствует закреплённому выпуску.")
            with tempfile.NamedTemporaryFile(prefix=".cleanroom-", dir=target.parent, delete=False) as out:
                temporary = Path(out.name)
                out.write(raw)
            try:
                with lifecycle.guard():
                    os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        manifest = pinned_runtime.contained(cache, "versions/" + installed + "/" + installed + ".json")
        game._atomic_json(manifest, profile)
        callbacks = game._callback(progress)
        # _prepare_files would ask Mojang to resolve this private custom ID on
        # repair; the authenticated installer already supplied all metadata.
        if game._missing_install_file(cache, installed, installed) is not None:
            progress("Загружаем библиотеки и ресурсы закреплённого Cleanroom…")
            _game_files(cache, profile, progress, callbacks)
            missing = game._missing_install_file(cache, installed, installed)
            if missing:
                raise ValueError("Не завершена подготовка Cleanroom: " + missing)
        previous_mods = {item["id"] for item in receipt.get("components", [])} if receipt else set()
        if receipt and receipt.get("celeritas"):
            previous_mods.add("celeritas")
        # Check every component before adding any new one. A conflicting
        # author-supplied mod is never overwritten in a half-applied update.
        for spec, source in mods:
            _managed_mod(instance, source, spec, install_new=spec["id"] not in previous_mods, check_only=True)
        installed_mods = []
        for spec, source in mods:
            path = _managed_mod(instance, source, spec, install_new=spec["id"] not in previous_mods)
            installed_mods.append({"id": spec["id"], "title": spec["title"], "version": spec["version"],
                                   "name": path.name, "sha256": spec["sha256"]})
        if receipt is None:
            receipt = {"format": 1, "recipeId": CATALOG["recipeId"], "experimental": True,
                       "sourceProfile": None, "sourceFingerprint": None, "worldsAreCopies": True}
        receipt["acceptancePreparationPending"] = False
        receipt["components"] = installed_mods
        receipt.pop("celeritas", None)
        game._atomic_json(instance / RECEIPT, receipt)
        record = {"version": "1.12.2", "loader": "cleanroom", "loader_version": CATALOG["loaderVersion"],
                  "id": installed, "cache": str(cache), "java": str(java),
                  "cleanroomRecipe": CATALOG["recipeId"], "javaVersion": CATALOG["java"]["version"]}
        game._atomic_json(instance / game.STAMP, record)
        return record


def _copy_sections_for(source):
    # Never transfer loader receipts, Java, caches or executable launch hooks.
    extras = ("scripts", "resources", "kubejs", "patchouli_books", "journeymap", "saves")
    return [section for section in dict.fromkeys((*BUILD_SECTIONS, *extras)) if not section.startswith(".blockharbor-")]


def _inventory(source, sections):
    rows = []
    for path, name, stamp in _walk(source, sections):
        digest = file_hash(path, stamp, "sha256")
        if file_stamp(path) != stamp:
            raise ValueError("Исходная сборка изменилась во время проверки. Закрой игру и повтори.")
        rows.append({"path": name, "size": stamp[0], "sha256": digest})
    rows.sort(key=lambda row: row["path"])
    fingerprint = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return rows, fingerprint


def migration_preview(store, care, pid):
    with care.lock:
        profile = store.profile(pid)
        if (profile["version"], profile["loader"]) != ("1.12.2", "forge"):
            raise ValueError("Тестовая копия Cleanroom создаётся только из Forge 1.12.2.")
        source = care._writable_root(pid)
        require_idle_files(source)
        rows, fingerprint = _inventory(source, _copy_sections_for(source))
        issues, mods = [], []
        for row in rows:
            if not row["path"].startswith("mods/") or not row["path"].lower().endswith(".jar"):
                continue
            path = source / row["path"]
            info = compatibility._metadata(path, file_stamp(path), "forge")
            mods.append({"name": path.name, "ids": sorted(info.provided), "sha256": row["sha256"]})
            for key in sorted(info.provided):
                if key in _MOD_NOTICES:
                    level, title, message = _MOD_NOTICES[key]
                    issues.append({"file": path.name, "modId": key, "name": title,
                                   "severity": level, "message": message, "source": CATALOG["sources"]["guide"]})
        return {"sourceId": pid, "sourceName": profile["name"], "fingerprint": fingerprint,
                "files": len(rows), "bytes": sum(row["size"] for row in rows), "mods": mods,
                "worlds": sorted({row["path"].split("/")[1] for row in rows if row["path"].startswith("saves/")}),
                "issues": issues, "experimental": True,
                "message": "Создаётся отдельная тестовая сборка. Моды и миры исходного Forge остаются без изменений."}


def create_profile(store, care, name, *, source_pid=None, status=lambda _message: None):
    require_ready("1.12.2")
    return create_test_profile(store, care, name, source_pid=source_pid, status=status)


def create_test_profile(store, care, name, *, source_pid=None, status=lambda _message: None, prepare_runtime=True):
    """Explicit acceptance entry point; never called by an unverified UI option."""
    from . import game

    if type(prepare_runtime) is not bool:
        raise ValueError("Некорректный режим подготовки тестового профиля.")
    if prepare_runtime:
        pinned_runtime.platform_id()
    input_profile(name, "1.12.2", "cleanroom")
    with care.lock:
        review = migration_preview(store, care, source_pid) if source_pid else None
        source = care._writable_root(source_pid) if source_pid else None
        sections = _copy_sections_for(source) if source else []
        settings = {key: store.get(key + ":" + source_pid, None) for key in PROFILE_SETTINGS} if source_pid else {}

        def stage(folder):
            if source:
                require_idle_files(source)
                status("Копируем Forge 1.12.2 и его миры в отдельную тестовую сборку…")
                _copy_sections(source, folder, sections)
                rows, fingerprint = _inventory(source, sections)
                if fingerprint != review["fingerprint"]:
                    raise ValueError("Исходная сборка изменилась во время копирования. Оригинал не изменён.")
                _, copied = _inventory(folder, sections)
                if copied != fingerprint:
                    raise ValueError("Контрольная сумма тестовой копии не совпала. Оригинал не изменён.")
            receipt = {"format": 1, "recipeId": CATALOG["recipeId"], "experimental": True,
                       "sourceProfile": source_pid, "sourceFingerprint": review["fingerprint"] if review else None,
                       "worldsAreCopies": True, "migrationIssues": review["issues"] if review else [],
                       "acceptancePreparationPending": not prepare_runtime}
            game._atomic_json(folder / RECEIPT, receipt)
            if prepare_runtime:
                prepare(store.root / "game-cache", folder, status)
            if source:
                require_idle_files(source)
                if _inventory(source, sections)[1] != review["fingerprint"]:
                    raise ValueError("Исходная сборка изменилась во время подготовки. Повтори создание копии.")

        pid = store.create(name, "1.12.2", "cleanroom", prepare=stage)
        if settings:
            care._apply_settings(pid, settings)
        care.history(pid, "Тестовая связка Cleanroom", CATALOG["recipeId"]
                     + (" · копия " + review["sourceName"] if review else " · чистый профиль"))
        return {"id": pid, "profile": dict(store.profile(pid)), "migration": review,
                "recipeId": CATALOG["recipeId"], "experimental": True}
