"""Minecraft Java installations, isolated game directories and optional native login."""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import zipfile
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, urlsplit
from uuid import UUID

from . import builtin_mods, forge_install, legacy_assets, legacy_forge, lifecycle, loader_catalog, preparation, version_ids
from .version import VERSION

REDIRECT_URI = "http://localhost:43821/callback"
MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
LOADERS = ("vanilla", "fabric", "forge", "neoforge", "quilt", "bta", "cleanroom")
META = {
    "fabric": "https://meta.fabricmc.net/v2",
    "quilt": "https://meta.quiltmc.org/v3",
}
STORE_FAMILY = "Microsoft.4297127D64EC6_8wekyb3d8bbwe"
STORE_PROFILES = "launcher_profiles_microsoft_store.json"
CLASSIC_PROFILES = "launcher_profiles.json"
STAMP = ".blockharbor-install.json"
LOADER_RECEIPT = ".blockharbor-loader-ready.json"
Status = Callable[[str], None]


def _quiet(_message: str) -> None:
    pass


def _get_json(url: str):
    return preparation.json_document(url)


def list_versions() -> list[str]:
    return [v["id"] for v in version_catalog() if v["type"] == "release"]


def version_catalog() -> list[dict]:
    """All official release, snapshot and historical IDs from a single live index."""
    rows = []
    seen = set()
    for entry in _get_json(MANIFEST)["versions"]:
        version = _version_id(entry["id"])
        kind = entry["type"]
        if kind not in {"release", "snapshot", "old_beta", "old_alpha"}:
            raise ValueError("Неизвестный тип версии в каталоге Minecraft.")
        if version not in seen:
            rows.append({"id": version, "type": kind})
            seen.add(version)
    if not rows:
        raise ValueError("Каталог Minecraft вернул пустой список.")
    return rows


def _version_id(value: str) -> str:
    return version_ids.validate(value)


def _check(version: str, loader: str) -> str:
    _version_id(version)
    loader = loader.lower()
    if loader not in LOADERS:
        raise ValueError("Неизвестный загрузчик модов.")
    if loader == "bta" and version != "b1.7.3":
        raise ValueError("Поддерживается только официальный профиль Better than Adventure для b1.7.3.")
    if loader == "cleanroom" and version != "1.12.2":
        raise ValueError("Cleanroom поддерживает только Minecraft 1.12.2.")
    return loader


def _atomic_json(path: Path, data: dict, expected: bytes | None = None) -> None:
    lifecycle.check()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".blockharbor-", delete=False
    ) as out:
        temporary = Path(out.name)
    try:
        temporary.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if expected is not None and path.read_bytes() != expected:
            raise RuntimeError(
                "Профили Minecraft Launcher изменились. Закрой его и повтори операцию."
            )
        with lifecycle.guard():
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _install_lock(cache: Path):
    """Protect the shared libraries and profile list across BlockHarbor processes."""
    cache.mkdir(parents=True, exist_ok=True)
    with (cache / ".blockharbor-install.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(
                "Уже идёт подготовка сборки. Дождись окончания и повтори."
            ) from exc
        yield  # Closing the handle releases both types of lock, including on errors.


def _record(instance: Path) -> dict:
    try:
        data = json.loads((instance / STAMP).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Повреждена запись об установке сборки.")
    return data


@dataclass(frozen=True)
class PreparedLaunch:
    """One completed installation choice shared by cosmetics and Java startup.

    This freezes identities, not the mutable game/cache files. Only the small
    runtime_identity() projection belongs in a captured run manifest; paths and
    launch credentials must never be added to that projection.
    """

    cache: Path
    instance: Path
    installed: str
    version: str
    loader: str
    loader_version: str | None
    java: str | None = None
    cleanroom_recipe: str | None = None
    java_version: str | None = None

    def runtime_identity(self) -> dict:
        return {
            "minecraft": self.version,
            "loader": self.loader,
            "loaderVersion": self.loader_version,
            "installedId": self.installed,
        }


def prepare_launch(
    cache: Path,
    instance: Path,
    *,
    expected_installed: str,
    expected_version: str,
    expected_loader: str,
) -> PreparedLaunch:
    """Read the exact completed install once, without consulting a catalogue."""
    lifecycle.check()
    cache, instance = Path(cache).resolve(), Path(instance).resolve()
    installed, version = _version_id(expected_installed), _version_id(expected_version)
    if not isinstance(expected_loader, str) or expected_loader not in LOADERS:
        raise ValueError("Неизвестный загрузчик подготовленной сборки.")
    loader = _check(version, expected_loader)
    record = _record(instance)
    if (record.get("cache") != str(cache) or record.get("id") != installed
            or record.get("version") != version or record.get("loader") != loader):
        raise ValueError("Запись подготовленной сборки изменилась. Повтори запуск Minecraft.")
    pin = record.get("loader_version")
    if pin is not None:
        # A missing pin remains explicit incomplete evidence. Never replace it
        # with a planned or current catalogue version when describing a run.
        _version_id(pin)
    java = record.get("java")
    if java is not None and (not isinstance(java, str) or not java or len(java) > 32768
                             or any(ord(char) < 32 for char in java)):
        raise ValueError("Некорректный путь Java в подготовленной сборке.")
    recipe, java_version = record.get("cleanroomRecipe"), record.get("javaVersion")
    for value in (recipe, java_version):
        if value is not None:
            _version_id(value)
    return PreparedLaunch(cache, instance, installed, version, loader, pin, java, recipe, java_version)


def _manifest_path(cache: Path, version: str) -> Path:
    return cache / "versions" / _version_id(version) / (version + ".json")


def _cached_loader_profile(cache: Path, installed: str, version: str) -> dict | None:
    """An interrupted metadata write is repairable, never an installed profile."""
    path = _manifest_path(cache, installed)
    try:
        if path.is_symlink() or path.stat().st_size > preparation.MAX_METADATA:
            return None
        profile = json.loads(path.read_bytes())
        if (isinstance(profile, dict) and profile.get("id") == installed
                and profile.get("inheritsFrom") == version
                and isinstance(profile.get("mainClass"), str) and profile["mainClass"]
                and isinstance(profile.get("libraries"), list)):
            return profile
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _meta_profile(
    cache: Path, version: str, loader: str, pin: str | None
) -> tuple[str, str]:
    """Use the loader project's native launcher profile, also used by the official client."""
    # A pinned, valid local profile is sufficient for offline relaunch. Do not
    # require today's network catalog to keep an already installed game usable.
    if pin:
        _version_id(pin)
        installed = _version_id(f"{loader}-loader-{pin}-{version}")
        if _cached_loader_profile(cache, installed, version) is not None:
            return installed, pin
    loader_catalog.require_supported(cache, version, loader)
    url = f"{META[loader]}/versions/loader/{quote(version, safe='')}"

    def request(address):
        try:
            return _get_json(address)
        except preparation.DownloadError as error:
            if error.status_code in {400, 404}:
                if pin:
                    raise ValueError(
                        f"{loader_catalog.NAMES[loader]} не принимает сочетание Minecraft {version} "
                        f"и загрузчика {pin}. Обнови список версий и выбери совместимую сборку. "
                        "Для игры без этого загрузчика можно создать отдельную сборку Vanilla."
                    ) from None
                raise ValueError(loader_catalog.unsupported_message(version, loader)) from None
            raise

    def choose_remote():
        loaders = [row["loader"] for row in request(url)]
        stable = [
            row["version"]
            for row in loaders
            if row.get("stable", True)
            and re.fullmatch(r"\d+(?:\.\d+)+", row["version"])
        ]
        if not stable:
            raise ValueError(loader_catalog.unsupported_message(version, loader))
        # Quilt returns rows in mixed order. For both vendors choose the newest stable build.
        return max(stable, key=lambda v: tuple(int(n) for n in v.split(".")))

    candidate = loader_catalog.meta_pin(cache, version, loader) if not pin else None
    if candidate:
        if _cached_loader_profile(cache, f"{loader}-loader-{candidate}-{version}", version) is not None:
            return _meta_profile(cache, version, loader, candidate)
        try:
            profile = _get_json(f"{url}/{candidate}/profile/json")
        except preparation.DownloadError as error:
            if error.status_code not in {400, 404}:
                raise
            candidate = None
    pin = pin or candidate or choose_remote()
    _version_id(pin)
    installed = _version_id(f"{loader}-loader-{pin}-{version}")
    dest = _manifest_path(cache, installed)
    saved = _cached_loader_profile(cache, installed, version)
    if saved is not None:
        profile = saved
    elif not candidate:
        profile = request(f"{url}/{quote(pin, safe='')}/profile/json")
    if (
        not isinstance(profile, dict)
        or profile.get("id") != installed
        or profile.get("inheritsFrom") != version
        or not isinstance(profile.get("mainClass"), str) or not profile["mainClass"]
        or not isinstance(profile.get("libraries"), list)
    ):
        raise ValueError("Метаданные загрузчика не совпали с выбранной версией.")
    if saved is None:
        _atomic_json(dest, profile)
    return installed, pin


def _forge_preview_profile(cache, installed, version, coordinate, metadata):
    # Forge used an underscore for its Maven directory; Mojang's game ID has
    # a hyphen. The archived releases share this LaunchWrapper client profile.
    recipe = loader_catalog._read_snapshot(cache)["legacyForgeProfile"]
    if version != recipe["minecraft"] or coordinate not in recipe["builds"]:
        raise ValueError(f"Неизвестная архивная сборка Forge {coordinate}.")
    build = recipe["builds"][coordinate]
    forge = {
        "name": "net.minecraftforge:forge:" + coordinate + ":universal",
        "url": "https://maven.minecraftforge.net/",
        "sha1": build["sha1"],
    }
    profile = {
        "id": installed,
        "jar": version,
        "inheritsFrom": version,
        "mainClass": recipe["mainClass"],
        "minecraftArguments": metadata["minecraftArguments"] + " --tweakClass " + recipe["tweakClass"],
        "libraries": [forge, *recipe["librarySets"][build["libs"]]],
    }
    _atomic_json(_manifest_path(cache, installed), profile)


def _repair_loader_files(cache: Path, installed: str, status: Status) -> None:
    """Verify Maven inputs using publisher metadata or exact official sidecars."""
    manifest = json.loads(_manifest_path(cache, installed).read_text(encoding="utf-8"))
    progress = status if isinstance(status, preparation.Progress) else preparation.Progress(status)
    downloader = preparation.Download(progress, cache=cache)
    try:
        _repair_maven_libraries(cache, manifest["libraries"], downloader, status)
    finally:
        downloader.close()


def _repair_maven_libraries(cache, libraries, downloader, status):
    from minecraft_launcher_lib.command import get_library_path, parse_rule_list

    libs_dir = (cache / "libraries").resolve()
    for entry in libraries:
        lifecycle.check()
        # Explicit downloads are handled by the version installer. In particular,
        # a classifiers-only entry does not declare an ordinary Maven artifact.
        if "downloads" in entry or (
            "rules" in entry and not parse_rule_list(entry["rules"], {})
        ):
            continue
        path = Path(get_library_path(entry["name"], str(cache))).resolve()
        if not path.is_relative_to(libs_dir):
            raise ValueError("Некорректный путь библиотеки загрузчика.")

        entry = legacy_forge.library_artifact(entry)
        url = preparation.artifact_hashes.library_url(cache, path, entry)
        if not url:
            # Explicit local processor output must not cause a network lookup.
            continue
        expected = downloader.expected_hashes(url, path, sha1=entry.get("sha1"),
                                             sha256=entry.get("sha256"), required=True)

        def valid(file: Path) -> bool:
            if not file.is_file() or not zipfile.is_zipfile(file):
                return False
            if entry.get("size") and file.stat().st_size != entry["size"]:
                return False
            return preparation._valid(file, expected.get("sha1"), sha256=expected.get("sha256"))

        if valid(path):
            continue
        status("Скачиваем " + path.name + "…")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
        try:
            downloader(url, temp, **expected)

            if not valid(temp):
                raise ValueError(
                    "Не удалось проверить скачанную библиотеку "
                    + path.name
                    + ". Повтори загрузку."
                )
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def _callback(status: Status) -> dict:
    if isinstance(status, preparation.Progress):
        return status.callbacks()
    return preparation.Progress(status).callbacks()


def _prepare_files(version, cache, callbacks, status):
    import minecraft_launcher_lib as mc

    # launcher-lib's install_minecraft_version consults the live Java catalog
    # even when all files already exist. Verify the complete local recipe first
    # so recovery and ZIP imports do not depend on that unrelated request.
    cache = Path(cache).resolve()
    try:
        manifest = _manifest_path(cache, version)
        if manifest.is_file() and manifest.stat().st_size <= preparation.MAX_METADATA:
            metadata = json.loads(manifest.read_bytes())
            base = metadata.get("inheritsFrom", version)
            if base != version:
                _reuse_inherited_client(cache, version, metadata)
            if _missing_install_file(cache, base, version) is None:
                status("Проверяем локальные файлы игры…")
                return
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, mc.exceptions.VersionNotFound):
        pass  # Missing/corrupt metadata follows the normal verified repair path.
    if isinstance(status, preparation.Progress):
        status.start()
    _repair_game_metadata(cache, version, status)
    mc.install.install_minecraft_version(version, cache, callback=callbacks)


def _valid_client_download(profile: dict) -> bool:
    """The vendor requires both client URL and SHA-1, even for an existing JSON."""
    downloads = profile.get("downloads")
    client = downloads.get("client") if isinstance(downloads, dict) else None
    if not isinstance(client, dict):
        return False
    url, digest, size = client.get("url"), client.get("sha1"), client.get("size", 1)
    if (not isinstance(url, str) or not isinstance(digest, str)
            or not re.fullmatch(r"[a-fA-F0-9]{40}", digest)
            or type(size) is not int or size <= 0):
        return False
    try:
        address = urlsplit(url)
        return address.scheme == "https" and bool(address.netloc)
    except ValueError:
        return False


def _repair_game_metadata(cache: Path, version: str, status: Status, seen=None) -> None:
    """Repair broken cached JSON before launcher-lib decides to reuse it forever.

    Existing complete games remain offline. Only demonstrably malformed profiles
    reach Mojang, and replacement bytes are bound to the official v2 index SHA-1.
    Loader profiles are regenerated by their provider in _install/_meta_profile.
    """
    seen = set() if seen is None else seen
    if version in seen or len(seen) >= 16:
        raise ValueError("В описании версии Minecraft обнаружен цикл наследования.")
    seen.add(version)
    target = _manifest_path(cache, version)
    if not target.exists():
        return
    if target.is_symlink() or target.parent.resolve() != target.parent:
        raise ValueError("Папка описания версии Minecraft перенаправлена.")
    parent = None
    valid = False
    try:
        profile = json.loads(target.read_bytes()) if target.stat().st_size <= preparation.MAX_METADATA else None
        valid = (isinstance(profile, dict) and profile.get("id") == version
                 and isinstance(profile.get("mainClass"), str) and profile["mainClass"]
                 and isinstance(profile.get("libraries"), list)
                 and (profile.get("inheritsFrom") or _valid_client_download(profile)))
        if valid:
            parent = profile.get("inheritsFrom")
    except (ValueError, RecursionError):
        pass
    if valid:
        if parent:
            _repair_game_metadata(cache, _version_id(parent), status, seen)
        return
    index = _get_json(MANIFEST)
    entry = next((row for row in index["versions"] if row.get("id") == version), None)
    if entry is None:
        raise ValueError(
            f"Описание версии {version} повреждено, а официального установщика для неё нет. "
            "Повтори подготовку сборки с её загрузчиком."
        )
    url, digest = entry.get("url"), entry.get("sha1")
    if (not isinstance(url, str) or urlsplit(url).scheme != "https"
            or not isinstance(digest, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", digest)):
        raise ValueError(f"Каталог Minecraft не содержит проверяемого описания версии {version}.")
    status(f"Восстанавливаем описание Minecraft {version}…")
    progress = status if isinstance(status, preparation.Progress) else preparation.Progress(status)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".blockharbor-metadata-") as directory:
        temporary = Path(directory) / "version.json"
        downloader = preparation.Download(progress, cache=cache)
        try:
            downloader(url, temporary, sha1=digest)
        finally:
            downloader.close()
        if temporary.stat().st_size > preparation.MAX_METADATA:
            raise ValueError("Официальное описание Minecraft превышает допустимый размер.")
        profile = json.loads(temporary.read_bytes())
        if (not isinstance(profile, dict) or profile.get("id") != version
                or profile.get("inheritsFrom")
                or not isinstance(profile.get("mainClass"), str) or not profile["mainClass"]
                or not isinstance(profile.get("libraries"), list)
                or not _valid_client_download(profile)):
            raise ValueError(f"Официальное описание Minecraft не соответствует версии {version}.")
        with lifecycle.guard():
            os.replace(temporary, target)


def _reuse_inherited_client(cache, installed, metadata):
    """Populate launcher-lib's client alias from its exact verified base JAR.

    Loader profiles without their own client download use vanilla's client.
    launcher-lib 8 otherwise fetches that same client again under the loader ID
    and refreshes Java first. Preserve its expected layout without that network
    dependency; custom client downloads and explicit JAR overrides stay intact.
    """
    if (not installed.startswith("neoforge-") or metadata.get("id") != installed
            or metadata.get("jar") or metadata.get("downloads", {}).get("client")):
        return
    base = metadata.get("inheritsFrom")
    if not isinstance(base, str) or base == installed:
        return
    source = _manifest_path(cache, base).with_suffix(".jar")
    parent = _manifest_path(cache, base)
    if not parent.is_file() or parent.stat().st_size > preparation.MAX_METADATA:
        return
    descriptor = json.loads(parent.read_bytes())
    entry = descriptor.get("downloads", {}).get("client", {})
    if (descriptor.get("id") != base or not isinstance(entry, dict)
            or not isinstance(entry.get("sha1"), str)
            or not re.fullmatch(r"[a-fA-F0-9]{40}", entry["sha1"])
            or type(entry.get("size")) is not int or entry["size"] <= 0
            or not _verified_install_file(source, entry)):
        return
    target = _manifest_path(cache, installed).with_suffix(".jar")
    if _verified_install_file(target, entry):
        return
    if target.parent.resolve() != target.parent or not target.parent.is_relative_to(cache):
        raise preparation.DownloadError("Папка клиентского файла загрузчика перенаправлена.")
    temporary = None
    try:
        with source.open("rb") as src, tempfile.NamedTemporaryFile(
                dir=target.parent, prefix=".blockharbor-download-", delete=False) as out:
            temporary = Path(out.name)
            while block := src.read(1024**2):
                lifecycle.check()
                out.write(block)
                if out.tell() > entry["size"]:
                    raise ValueError("Файл Minecraft изменился во время проверки.")
        if not _verified_install_file(temporary, entry):
            raise ValueError("Контрольная сумма сохранённого клиента Minecraft не совпала.")
        with lifecycle.guard():
            os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _legacy_java(cache, status, callbacks):
    """Old releases such as 1.6.4 omit Mojang's Java component metadata."""
    import minecraft_launcher_lib as mc

    system = preparation.legacy_system_java()
    if system:
        return system
    component = "jre-legacy"
    java = mc.runtime.get_executable_path(component, cache)
    if java and preparation.runtime_problem(cache, component, java) is None:
        return java
    if isinstance(status, preparation.Progress):
        status.start()
    status("Устанавливаем Java 8 для этой версии Minecraft…")
    mc.runtime.install_jvm_runtime(component, cache, callback=callbacks, max_workers=6)
    java = mc.runtime.get_executable_path(component, cache)
    if not java or preparation.runtime_problem(cache, component, java):
        raise RuntimeError(
            "Установка Java 8 не завершена. Проверь подключение и повтори запуск."
        )
    return java


def _launch_metadata(cache: Path, installed: str) -> dict:
    """Resolve the same inherited profile that the pinned command builder uses."""
    from minecraft_launcher_lib.command import inherit_json

    data = json.loads(_manifest_path(cache, installed).read_text(encoding="utf-8"))
    if "inheritsFrom" in data:
        data = inherit_json(data, str(cache))
    return data


def _library_files(cache: Path, metadata: dict) -> list[tuple[Path, dict]]:
    """Declared artifacts and current-platform natives, never invented plain JARs."""
    from minecraft_launcher_lib.command import get_library_path, parse_rule_list
    from minecraft_launcher_lib.natives import get_natives

    root = (cache / "libraries").resolve()
    files = []
    declared = {}

    def add(entry: dict, fallback: Path) -> None:
        path = root / entry["path"] if entry.get("path") else fallback
        path = path.resolve()
        if not path.is_relative_to(root):
            raise ValueError("Некорректный путь библиотеки Minecraft.")
        # Minecraft 1.14 repeats the exact LWJGL and text2speech artifacts
        # alongside their native classifiers. Keep the first classpath slot
        # and every distinct native. Only identical, hash-bound metadata
        # may collapse; never case-fold or normalize two spellings together.
        if entry.get("path") and (entry.get("sha1") or entry.get("sha256")):
            key = str(path)
            if declared.get(key) == entry:
                return
            declared[key] = entry
        files.append((path, entry))

    for library in metadata.get("libraries", []):
        lifecycle.check()
        if "rules" in library and not parse_rule_list(library["rules"], {}):
            continue
        maven = Path(get_library_path(library["name"], str(cache)))
        if "downloads" not in library:
            # Fabric/Quilt and older loader profiles can still use Maven coordinates.
            add(legacy_forge.library_artifact(library), maven)
        else:
            artifact = library["downloads"].get("artifact")
            if artifact is not None:
                add(artifact, maven)
        native = get_natives(library)
        if native:
            entry = (
                library["downloads"]["classifiers"][native]
                if "downloads" in library
                else {"name": library["name"], "url": library.get("url", "https://libraries.minecraft.net")}
            )
            add(entry, maven.with_name(maven.stem + "-" + native + maven.suffix))
    return files


def _minecraft_command(installed: str, cache: Path, options: dict) -> list[str]:
    """Correct launcher-lib 8's synthetic classpath without changing global functions."""
    import minecraft_launcher_lib as mc
    from minecraft_launcher_lib.command import get_classpath_separator

    data = _launch_metadata(cache, installed)
    libraries = _library_files(cache, data)
    command = mc.command.get_minecraft_command(installed, cache, options)
    original = mc.command.get_libraries(data, str(cache))
    jar_id = _version_id(data.get("jar", data["id"]))
    jar = _manifest_path(cache, jar_id).with_suffix(".jar")
    corrected = get_classpath_separator().join(
        [str(path) for path, _entry in libraries] + [str(jar)]
    )
    # Also covers loader arguments such as -DlegacyClassPath=${classpath}; all
    # unrelated JVM/module/game arguments and authentication options stay intact.
    return [argument.replace(original, corrected) for argument in command]


def _verified_install_file(path, metadata):
    """Hash a changed declared artifact; unchanged files reuse a bounded stamp cache."""
    from .modfiles import file_hash, file_stamp

    if not path.is_file():
        return False
    stamp = file_stamp(path)
    if not stamp[0] or stamp[0] != metadata.get("size", stamp[0]):
        return False
    for algorithm in ("sha256", "sha1"):
        expected = metadata.get(algorithm)
        if expected:
            if (not isinstance(expected, str)
                    or not re.fullmatch(r"[a-fA-F0-9]{%d}" % (hashlib.new(algorithm).digest_size * 2), expected)
                    or file_hash(path, stamp, algorithm) != expected.lower()):
                return False
    return True


def _missing_install_file(cache: Path, base: str, installed: str) -> str | None:
    """Check local launch dependencies; unchanged artifact hashes stay cached."""
    import minecraft_launcher_lib as mc
    from minecraft_launcher_lib.command import get_classpath_separator

    metadata = json.loads(_manifest_path(cache, base).read_text(encoding="utf-8"))
    if not isinstance(metadata, dict) or not _valid_client_download(metadata):
        return _manifest_path(cache, base).name
    jar = _manifest_path(cache, base).with_suffix(".jar")
    if not _verified_install_file(jar, metadata.get("downloads", {}).get("client", {})):
        return jar.name
    component = metadata.get("javaVersion", {}).get("component")
    if component:
        java = mc.runtime.get_executable_path(component, cache)
        if not java:
            return f"Java ({component})"
        problem = preparation.runtime_problem(cache, component, java)
        if problem:
            return problem

    # Use declared downloads for the resolved profile, including inherited loader
    # libraries and the selected native classifier. Other platforms are optional.
    libraries = _library_files(cache, _launch_metadata(cache, installed))
    args = _minecraft_command(
        installed, cache, {"username": "Player", "uuid": "0" * 32, "token": "0"}
    )
    declared = dict(libraries)
    if installed.startswith("neoforge-") and installed != base:
        profile = json.loads(_manifest_path(cache, installed).read_bytes())
        if (profile.get("id") == installed and profile.get("inheritsFrom") == base
                and not profile.get("jar") and not profile.get("downloads", {}).get("client")):
            # This alias contains the exact vanilla bytes, not a processor
            # output. A nonempty but corrupt alias must not count as ready.
            declared[_manifest_path(cache, installed).with_suffix(".jar").resolve()] = metadata.get("downloads", {}).get("client", {})
    required = [path for path, _entry in libraries]
    for flag in ("-cp", "-classpath", "--class-path", "-p", "--module-path"):
        if flag not in args:
            continue
        for library in args[args.index(flag) + 1].split(get_classpath_separator()):
            if not library:
                continue
            required.append(Path(library).resolve())
    for path in dict.fromkeys(required):
        lifecycle.check()
        entry = declared.get(path, {})
        if entry and not any(entry.get(key) for key in ("sha1", "sha256")):
            address = preparation.artifact_hashes.library_url(cache, path, entry)
            if address:
                # A structural/nonempty cache hit is not proof of a publisher's
                # remote artifact. Reuse only a saved expected sidecar/pin.
                expected = preparation.artifact_hashes.cached(cache, address)
                if not expected:
                    return path.name
                entry = {**entry, **expected}
        if not _verified_install_file(path, entry):
            return path.name
    if metadata.get("logging", {}).get("client"):
        log_file = metadata["logging"]["client"]["file"]
        log_id = _version_id(log_file["id"])
        if not _verified_install_file(cache / "assets" / "log_configs" / log_id, log_file):
            return log_id
    if "assetIndex" in metadata:
        index = (
            cache / "assets" / "indexes" / (_version_id(metadata["assets"]) + ".json")
        )
        if not _verified_install_file(index, metadata["assetIndex"]):
            return index.name
        objects = json.loads(index.read_text(encoding="utf-8"))["objects"]
        for item in objects.values():
            lifecycle.check()
            key = item["hash"]
            if not re.fullmatch("[a-f0-9]{40}", key):
                return index.name
            obj = cache / "assets" / "objects" / key[:2] / key
            try:
                if obj.stat().st_size != item["size"]:
                    return obj.name
            except FileNotFoundError:
                return obj.name
    return None


def _loader_receipt_path(cache: Path, installed: str) -> Path:
    return _manifest_path(cache, installed).with_name(LOADER_RECEIPT)


def _loader_recipe(cache: Path, version: str, loader: str, pin: str, installed: str) -> dict | None:
    """Bind a locally completed installer to its exact, unchanged manifests."""
    manifests = {}
    for identifier in (version, installed):
        path = _manifest_path(cache, identifier)
        if (path.is_symlink() or not path.resolve().is_relative_to(cache.resolve())
                or path.stat().st_size > preparation.MAX_METADATA):
            return None
        with path.open("rb") as source:
            raw = source.read(preparation.MAX_METADATA + 1)
        if len(raw) > preparation.MAX_METADATA:
            return None
        metadata = json.loads(raw)
        if not isinstance(metadata, dict) or metadata.get("id") != identifier:
            return None
        if identifier == installed and (
            metadata.get("inheritsFrom") != version or not metadata.get("mainClass")
        ):
            return None
        manifests[identifier] = hashlib.sha256(raw).hexdigest()
    return {"format": 1, "version": version, "loader": loader, "loader_version": pin,
            "id": installed, "cache": str(cache), "manifests": manifests}


def _completed_loader(cache: Path, version: str, loader: str, pin: str, installed: str) -> bool:
    # ZIP import only supplies the pin. It cannot supply this cache-side receipt,
    # nor use paths from it to choose an executable or a different game profile.
    path = _loader_receipt_path(cache, installed)
    try:
        if (path.is_symlink() or not path.resolve().is_relative_to(cache.resolve())
                or path.stat().st_size > 65536):
            return False
        with path.open("rb") as source:
            raw = source.read(65537)
        if len(raw) > 65536:
            return False
        saved = json.loads(raw)
        recipe = _loader_recipe(cache, version, loader, pin, installed)
        return recipe is not None and saved == recipe
    except (OSError, ValueError, RecursionError):
        return False


def _remember_completed_loader(cache: Path, version: str, loader: str, pin: str, installed: str) -> None:
    try:
        recipe = _loader_recipe(cache, version, loader, pin, installed)
        if recipe is not None:
            _atomic_json(_loader_receipt_path(cache, installed), recipe)
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, RecursionError):
        # This is a reuse optimization. A read-only cache must not stop an
        # otherwise verified installation from launching in its own instance.
        pass


def _install_forge(provider, version, coordinate, cache, java, callbacks, metadata, status, *, pinned):
    """Try another published Forge only for a new build and an absent installer.

    Pinned/imported builds never silently upgrade. A failed dependency, timeout,
    invalid checksum or processor failure is not evidence of incompatibility.
    """
    attempted = []
    for attempt in range(3):
        pin = coordinate.partition("-")[2]
        installed = _version_id(provider.get_installed_version(version, pin))
        receipt = _loader_receipt_path(cache, installed)
        if not receipt.parent.resolve().is_relative_to(cache.resolve()):
            raise ValueError("Папка установки загрузчика находится вне кэша Minecraft.")
        receipt.unlink(missing_ok=True)
        try:
            if version in legacy_forge.VERSIONS:
                profile = legacy_forge.profile(cache, installed, coordinate, metadata, status)
                _atomic_json(_manifest_path(cache, installed), profile)
                _repair_loader_files(cache, installed, status)
            elif version == "1.7.10-pre4":
                _forge_preview_profile(cache, installed, version, coordinate, metadata)
                _repair_loader_files(cache, installed, status)
            else:
                provider._base.install(version, str(cache), loader_version=pin, java=str(java), callback=callbacks)
            return installed, pin
        except preparation.DownloadError as error:
            if error.status_code not in (404, 410) or forge_install.coordinate(error.url or "") != coordinate:
                raise
            loader_catalog.remember_missing_forge(cache, coordinate, error.status_code)
            if pinned or attempt == 2:
                raise ValueError(
                    f"Опубликованный установщик Forge {pin} для Minecraft {version} не найден на сервере. "
                    "Обнови список версий и повтори подготовку. Версия этой сборки не изменена."
                ) from None
            attempted.append(coordinate)
            coordinate = loader_catalog.forge_coordinate(cache, version, exclude=attempted)
            status("Установщик Forge недоступен · проверяем другой выпуск для Minecraft " + version + "…")
    raise AssertionError("unreachable")


def _required_install_pin(loader: str, value: str | None) -> str | None:
    if value is None:
        return None
    value = _version_id(value)
    if loader not in {*META, "forge", "neoforge"}:
        raise ValueError("Закреплённая версия поддерживается только для Fabric, Quilt, Forge и NeoForge.")
    return value


def _require_install_identity(required, pin, installed, expected) -> None:
    if required is not None and (pin != required or installed != expected):
        raise ValueError("Метаданные загрузчика не совпали с выбранной версией.")


def _install(
    version: str,
    loader: str,
    cache: Path,
    instance: Path,
    status: Status,
    official: bool,
    *,
    required_loader_version: str | None = None,
) -> str:
    required = _required_install_pin(loader, required_loader_version)
    preparation.cleanup_interrupted_downloads(cache)
    previous = _record(instance)
    same = previous.get("version") == version and previous.get("loader") == loader
    # An explicitly selected recipe is independent of a missing or modified
    # instance stamp. Only the legacy path may choose a planned/catalogue pin.
    pin = previous.get("loader_version") if same else None
    if required is not None:
        pin = required
    if not pin:
        pin = builtin_mods.planned_pin(instance, version, loader)
    pinned = bool(pin)
    callbacks = _callback(status)
    installed = version
    required_installed = None
    shared_verified = False
    status(f"Подготовка Minecraft {version} · {loader}")
    if loader == "vanilla" and official:
        if (
            not same
            and not _manifest_path(cache, version).is_file()
            and version not in list_versions()
        ):
            raise ValueError(
                f"Версия {version} отсутствует в официальном списке релизов Minecraft."
            )
    elif loader in META:
        if required is not None:
            required_installed = _version_id(f"{loader}-loader-{required}-{version}")
        installed, pin = _meta_profile(cache, version, loader, pin)
        _require_install_identity(required, pin, installed, required_installed)
    elif loader != "vanilla":
        import minecraft_launcher_lib as mc

        provider = mc.mod_loader.get_mod_loader(loader)
        # Keep installed pins usable offline, including imported loader builds.
        pinned_id = _version_id(provider.get_installed_version(version, pin)) if pin else None
        if required is not None:
            required_installed = pinned_id
        pinned_ready = bool(
            same and previous.get("cache") == str(cache)
            and previous.get("id") == pinned_id and pinned_id
            and _cached_loader_profile(cache, pinned_id, version) is not None
        )
        if not pinned_ready and pinned_id and _completed_loader(cache, version, loader, pin, pinned_id):
            status("Проверяем локальные файлы игры…")
            try:
                shared_verified = _missing_install_file(cache, version, pinned_id) is None
            except lifecycle.OperationCancelled:
                raise
            except (OSError, ValueError, KeyError, mc.exceptions.VersionNotFound):
                shared_verified = False
            pinned_ready = shared_verified
        if not pinned_ready:
            loader_catalog.require_supported(cache, version, loader)
        # Early installers in 2.4.x lost embedded libraries or native
        # descriptors. Rebuild those legacy profiles once after upgrading.
        if pinned_ready and loader == "forge" and version in legacy_forge.VERSIONS:
            old = json.loads(_manifest_path(cache, pinned_id).read_bytes())
            pinned_ready = old.get("inheritsFrom") == version and bool(old.get("jar"))
        if not pinned_ready and loader == "forge":
            coordinate = loader_catalog.forge_coordinate(cache, version, pin)
            pin = coordinate.partition("-")[2]
        if loader == "neoforge":
            if not pin:
                pin = loader_catalog.latest_neoforge(cache, version)
            elif not pinned_ready and loader_catalog._neo_minecraft(pin) != version:
                raise ValueError(f"NeoForge {pin} несовместим с Minecraft {version}.")
        # A catalogue/coordinate resolver must not replace the requested pin,
        # even before any installer or version-specific file is prepared.
        if required is not None and pin != required:
            raise ValueError("Метаданные загрузчика не совпали с выбранной версией.")
        pin = _version_id(pin)
        installed = _version_id(provider.get_installed_version(version, pin))
        _require_install_identity(required, pin, installed, required_installed)
        if not pinned_ready:
            # ZIPs can carry publisher-verified installer inputs. Recheck their
            # authority locally before seeding the shared download cache; never
            # import a prepared profile, executable Java, or a success receipt.
            from . import loader_files

            loader_files.apply(instance, cache, version, loader, pin, status)
            # An interrupted/failed vendor run must never inherit a previous
            # success receipt merely because it left a profile JSON behind.
            receipt = _loader_receipt_path(cache, installed)
            if not receipt.parent.resolve().is_relative_to(cache.resolve()):
                raise ValueError("Папка установки загрузчика находится вне кэша Minecraft.")
            receipt.unlink(missing_ok=True)
            from .asset_overlap import defer_for_installer

            # The audited offline NeoForge processor does not consume assets.
            # Wait for both branches here, before validating its installed
            # profile or recording success. Official-launcher preparation keeps
            # its previous ordering.
            assets = nullcontext() if official else defer_for_installer(cache, version, loader, pin)
            with assets:
                # Vanilla metadata specifies the Java generation required by this game.
                _prepare_files(version, cache, callbacks, status)
                metadata = json.loads(
                    _manifest_path(cache, version).read_text(encoding="utf-8")
                )
                component = metadata.get("javaVersion", {}).get("component")
                java = (
                    mc.runtime.get_executable_path(component, cache)
                    if component
                    else _legacy_java(cache, status, callbacks)
                )
                if not java:
                    raise RuntimeError(
                        "Не удалось установить Java для этой версии. Проверь подключение и снова нажми «Играть»."
                    )
                try:
                    # The public wrapper re-downloads the whole loader catalog and base
                    # game, and 8.0 misidentifies calendar NeoForge as Minecraft 1.26.
                    # We already resolved the exact coordinate and prepared the base.
                    if loader == "forge":
                        installed, pin = _install_forge(provider, version, coordinate, cache, java, callbacks,
                                                        metadata, status, pinned=pinned)
                    else:
                        provider._base.install(version, str(cache), loader_version=pin, java=str(java), callback=callbacks)
                    lifecycle.check()
                    _require_install_identity(required, pin, installed, required_installed)
                except subprocess.CalledProcessError as exc:
                    task = ""
                    if isinstance(exc.cmd, (tuple, list)) and "--task" in exc.cmd:
                        index = exc.cmd.index("--task") + 1
                        if index < len(exc.cmd) and re.fullmatch(
                            r"[A-Z_]{1,48}", str(exc.cmd[index])
                        ):
                            task = " (" + str(exc.cmd[index]) + ")"
                    raise RuntimeError(
                        f"Установщик {loader} завершился с кодом {exc.returncode}{task}. "
                        + preparation.processor_diagnostic(exc)
                    ) from None
            if not _manifest_path(cache, installed).is_file():
                raise RuntimeError(
                    f"Установщик {loader} не создал профиль {installed}. Повтори установку."
                )
            _prepare_files(installed, cache, callbacks, status)
    if not official:
        import minecraft_launcher_lib as mc

        status("Проверяем локальные файлы игры…")
        if loader == "forge" and version in legacy_forge.VERSIONS and pinned_ready:
            profile = json.loads(_manifest_path(cache, installed).read_bytes())
            if profile.get("jar") == installed + "-client":
                legacy_forge.client_jar(cache, version, installed)
        if loader in META or (loader == "forge" and (version in legacy_forge.VERSIONS or version == "1.7.10-pre4")):
            _repair_loader_files(cache, installed, status)
            shared_verified = False
        try:
            ready = shared_verified or _missing_install_file(cache, version, installed) is None
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError, KeyError, mc.exceptions.VersionNotFound):
            ready = False
        if not ready:
            # Re-run once if the vendor installer silently skipped a required file.
            # Verified downloads are reused, and incomplete bytes stay in temporary files.
            for attempt in range(2):
                _prepare_files(installed, cache, callbacks, status)
                missing = _missing_install_file(cache, version, installed)
                if not missing:
                    break
                if not attempt:
                    status("Восстанавливаем недостающий файл " + missing + "…")
            if missing:
                raise RuntimeError(
                    f"Загрузка не завершена. Не найден или повреждён файл {missing}. "
                    "Проверь интернет и снова нажми «Играть»."
                )
    _require_install_identity(required, pin, installed, required_installed)
    if required is not None and _cached_loader_profile(cache, installed, version) is None:
        # A returned ID alone is insufficient: the local profile must describe
        # that exact installation before a full instance stamp is published.
        raise ValueError("Метаданные загрузчика не совпали с выбранной версией.")
    java_override = None
    if not official:
        metadata = json.loads(
            _manifest_path(cache, version).read_text(encoding="utf-8")
        )
        legacy_assets.prepare(cache, metadata, instance, status)
        legacy_forge.prepare_mappings(instance, version, loader, status)
        if not metadata.get("javaVersion"):
            java_override = _legacy_java(cache, status, callbacks)
        if loader in ("forge", "neoforge"):
            _remember_completed_loader(cache, version, loader, pin, installed)
    instance.mkdir(parents=True, exist_ok=True)
    _atomic_json(
        instance / STAMP,
        {
            "version": version,
            "loader": loader,
            "loader_version": pin,
            "id": installed,
            "cache": str(cache),
            "java": java_override,
        },
    )
    return installed


def install(
    version: str, loader: str, cache: Path, instance: Path, status: Status = _quiet,
    *, required_loader_version: str | None = None,
) -> str:
    """Prepare a local installation, optionally requiring one exact loader pin.

    An explicit pin authorizes no fallback to instance, built-in or catalogue
    choices. The default retains the existing launch preparation behaviour.
    """
    lifecycle.check()
    loader = _check(version, loader)
    required = _required_install_pin(loader, required_loader_version)
    cache = Path(cache).resolve()
    # Reviewed special profiles provide their own complete, pinned recipe.
    # They are never passed to a generic Forge or MultiMC interpreter.
    if loader == "bta":
        from . import bta
        return bta.prepare(cache, Path(instance).resolve(), status)["id"]
    if loader == "cleanroom":
        from . import cleanroom
        return cleanroom.prepare(cache, Path(instance).resolve(), status)["id"]
    with _install_lock(cache), preparation.job(status, cache=cache) as progress:
        if required is not None:
            return _install(
                version, loader, cache, Path(instance).resolve(), progress, official=False,
                required_loader_version=required,
            )
        # Preserve the exact legacy call shape for existing integrations and
        # official-launcher callers when no required pin was requested.
        return _install(
            version, loader, cache, Path(instance).resolve(), progress, official=False
        )


def _profile_paths() -> list[Path]:
    if os.name == "nt":
        default = Path(os.environ["APPDATA"]) / ".minecraft"
        store = (
            Path(os.environ["LOCALAPPDATA"])
            / "Packages"
            / STORE_FAMILY
            / "LocalCache"
            / "Local"
            / "minecraft"
        )
        modern = [default / STORE_PROFILES, store / STORE_PROFILES]
        classic = [default / CLASSIC_PROFILES, store / CLASSIC_PROFILES]
        # A previous Store install can leave its profile file behind on a legacy-only PC.
        legacy_only = bool(_legacy_executables()) and not _store_app_id()
        candidates = (classic + modern) if legacy_only else (modern + classic)
    elif sys.platform == "darwin":
        candidates = [
            Path.home() / "Library/Application Support/minecraft" / CLASSIC_PROFILES
        ]
    else:
        candidates = [Path.home() / ".minecraft" / CLASSIC_PROFILES]
    return [path for path in candidates if path.is_file()]


def _check_official_closed() -> None:
    if os.name != "nt":
        return
    executable = Path(os.environ["SystemRoot"]) / "System32/tasklist.exe"
    result = lifecycle.run(
        [str(executable), "/FO", "CSV", "/NH"],
        capture_output=True,
        timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=True,
    )
    processes = csv.reader(result.stdout.decode("ascii", errors="replace").splitlines())
    if any(
        row
        and row[0].lower()
        in ("minecraftlauncher.exe", "minecraft.exe", "minecraftlauncherbeta.exe")
        for row in processes
    ):
        raise RuntimeError(
            "Закрой официальный Minecraft Launcher (включая окно в трее), затем повтори подготовку сборки."
        )


def _memory(value: int) -> int:
    if type(value) is not int or not 512 <= value <= 65536:
        raise ValueError("Размер памяти для Java должен быть от 512 до 65536 МБ.")
    return value


def official_prepare(
    version: str,
    loader: str,
    instance: Path,
    label: str,
    status: Status = _quiet,
    *,
    memory_mb: int = 4096,
) -> str:
    """Register one installation without touching credentials or unrelated profile settings."""
    loader = _check(version, loader)
    memory = _memory(memory_mb)
    label = label.strip()
    if not label:
        raise ValueError("Укажи имя сборки.")
    paths = _profile_paths()
    if not paths:
        try:
            open_official()
        except (OSError, RuntimeError, subprocess.SubprocessError):
            raise RuntimeError(
                "Установи Minecraft Launcher с https://www.minecraft.net/download, открой раздел Java Edition и закрой лаунчер. Затем повтори подготовку сборки."
            ) from None
        raise RuntimeError(
            "Открыт Minecraft Launcher. Войди в аккаунт, открой раздел Java Edition, затем закрой лаунчер и снова нажми «Играть» в BlockHarbor."
        )
    path = paths[0]
    instance = Path(instance).resolve()
    key = (
        "blockharbor-"
        + hashlib.sha256(os.path.normcase(str(instance)).encode()).hexdigest()[:24]
    )
    cache = path.parent.resolve()
    with _install_lock(cache):
        existing = (
            json.loads(path.read_bytes().decode("utf-8-sig"))
            .get("profiles", {})
            .get(key, {})
        )
        record = _record(instance)
        if (
            record.get("version") == version
            and record.get("loader") == loader
            and record.get("cache") == str(cache)
            and existing.get("lastVersionId") == record.get("id")
            and existing.get("name") == label
            and existing.get("javaArgs") == f"-Xmx{memory}M"
            and existing.get("gameDir") == str(instance)
            and (loader == "vanilla" or _manifest_path(cache, record["id"]).is_file())
        ):
            status(f"Установка готова: {label}")
            return label
        _check_official_closed()
        with preparation.job(status, cache=cache) as progress:
            installed = _install(
                version, loader, cache, instance, progress, official=True
            )
        _check_official_closed()
        original = path.read_bytes()
        data = json.loads(original.decode("utf-8-sig"))
        profiles = data.setdefault("profiles", {})
        stamp = (
            datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
        entry = profiles.setdefault(
            key, {"type": "custom", "created": stamp, "icon": "Grass"}
        )
        entry.update(
            name=label,
            lastVersionId=installed,
            gameDir=str(instance),
            lastUsed=stamp,
            javaArgs=f"-Xmx{memory}M",
        )
        _atomic_json(path, data, expected=original)
        verified = json.loads(path.read_text(encoding="utf-8"))["profiles"][key]
        if (
            verified["gameDir"] != str(instance)
            or verified["lastVersionId"] != installed
        ):
            raise RuntimeError(
                "Minecraft Launcher изменил созданный профиль. Закрой его и повтори."
            )
    status(f"Установка готова: {label}")
    return label


def _legacy_executables() -> list[Path]:
    paths = [
        Path(os.environ[root]) / "Minecraft Launcher/MinecraftLauncher.exe"
        for root in ("ProgramFiles(x86)", "ProgramFiles")
        if root in os.environ
    ]
    return [path for path in paths if path.is_file()]


def _store_app_id() -> str:
    # Resolve the installed manifest's App ID instead of guessing a version-specific path.
    system = Path(os.environ["SystemRoot"])
    script = "(Get-StartApps | Where-Object {$_.AppID -like 'Microsoft.4297127D64EC6_8wekyb3d8bbwe!*'} | Select-Object -First 1).AppID"
    args = [
        str(system / "System32/WindowsPowerShell/v1.0/powershell.exe"),
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        script,
    ]
    try:
        result = lifecycle.run(
            args,
            capture_output=True,
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    appid = result.stdout.decode("ascii", errors="ignore").strip()
    return (
        appid
        if re.fullmatch(re.escape(STORE_FAMILY) + r"![\w.\-]+", appid, re.I)
        else ""
    )


def open_official() -> None:
    if os.name == "nt":
        system = Path(os.environ["SystemRoot"])
        appid = _store_app_id()
        if appid:
            subprocess.Popen(
                [str(system / "explorer.exe"), "shell:AppsFolder\\" + appid]
            )
            return
        for exe in _legacy_executables():
            subprocess.Popen([str(exe)])
            return
    elif sys.platform == "darwin":
        subprocess.run(["open", "-a", "Minecraft"], check=True)
        return
    else:
        exe = shutil.which("minecraft-launcher")
        if exe:
            subprocess.Popen([exe])
            return
    raise RuntimeError(
        "Minecraft Launcher не найден. Установи его с minecraft.net/download или открой вручную из меню «Пуск»."
    )


def login(client_id: str, status: Status = _quiet) -> dict:
    """Use Microsoft PKCE in the system browser. No tokens are written to disk."""
    import minecraft_launcher_lib as mc

    lifecycle.check()

    try:
        client_id = str(UUID(client_id.strip()))
    except (ValueError, AttributeError) as exc:
        raise ValueError(
            "Укажи Application (client) ID зарегистрированного приложения Microsoft."
        ) from exc
    accounts = mc.microsoft_account
    url, state, verifier = accounts.get_secure_login_data(client_id, REDIRECT_URI)
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass  # The authorization code is in the callback URL.

        def do_GET(self):
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query)
            if parsed.path != "/callback" or not hmac.compare_digest(
                query.get("state", [""])[0].encode(), state.encode()
            ):
                self.send_error(400, "Invalid callback")
                return
            if "error" in query:
                result["error"] = True
            elif query.get("code"):
                result["code"] = query["code"][0]
            else:
                self.send_error(400, "Missing code")
                return
            message = "Ответ получен. Вернись в BlockHarbor."
            body = message.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class LocalServer(HTTPServer):
        def get_request(self):
            sock, address = super().get_request()
            sock.settimeout(4)
            return sock, address

    try:
        port = urlsplit(REDIRECT_URI).port
        server = LocalServer(("127.0.0.1", port), Callback)
    except OSError as exc:
        raise RuntimeError(
            f"Порт {port} занят. Заверши предыдущий вход и повтори."
        ) from exc
    with server:
        server.timeout = 0.5
        status("Войди в Microsoft в открывшемся браузере.")
        from . import platforms, system_browser
        opened = system_browser.open(url) if platforms.flatpak() else webbrowser.open(url)
        if not opened:
            raise RuntimeError("Не удалось открыть системный браузер для входа.")
        deadline = time.monotonic() + 180
        while not result and time.monotonic() < deadline:
            lifecycle.check()
            server.handle_request()
    lifecycle.check()
    if "code" not in result:
        raise RuntimeError("Вход отменён или время ожидания истекло. Попробуй ещё раз.")
    status("Проверка профиля Minecraft Java Edition…")
    try:
        with preparation.account_environment(accounts):
            account = accounts.complete_login(
                client_id, None, REDIRECT_URI, result["code"], verifier
            )
        lifecycle.check()
        if (
            not account.get("name")
            or not account.get("id")
            or not account.get("access_token")
        ):
            raise ValueError("Invalid Minecraft profile")
    except mc.exceptions.AccountNotOwnMinecraft:
        raise RuntimeError(
            "У аккаунта нет готового профиля Minecraft Java. Проверь покупку или подписку и создай профиль в официальном лаунчере."
        ) from None
    except mc.exceptions.AzureAppNotPermitted:
        raise RuntimeError(
            "У приложения нет доступа к Minecraft Services. Используй официальный запуск или одобренный Client ID."
        ) from None
    except lifecycle.OperationCancelled:
        raise
    except Exception:
        raise RuntimeError(
            "Сервис входа Microsoft или Xbox не выдал профиль Minecraft Java. Проверь Client ID, разрешения приложения и настройки аккаунта."
        ) from None
    # A refresh token is unnecessary when credentials last only for this application session.
    return {
        "name": account["name"],
        "id": account["id"],
        "access_token": account["access_token"],
        "client_id": client_id,
    }


def _java_offline_uuid(name: str) -> str:
    # Matches UUID.nameUUIDFromBytes used for local Java profiles.
    digest = hashlib.md5(
        ("OfflinePlayer:" + name).encode("utf-8"), usedforsecurity=False
    ).digest()
    return UUID(bytes=digest, version=3).hex


def launch(
    cache: Path,
    instance: Path,
    session: dict,
    nickname: str = "",
    memory_mb: int = 4096,
    status: Status = _quiet,
    *, before_start=None, prepared: PreparedLaunch | None = None, capture=None, execution_factory=None,
    observe_world=False, join_context=None, on_join_prepared=None, join_required=True,
    appearance_context=None, on_appearance_prepared=None, appearance_required=False,
    on_tcp_world_prepared=None, friend_return=False,
) -> subprocess.Popen:
    if (
        not session
        or not session.get("access_token")
        or not session.get("name")
        or not session.get("id")
    ):
        raise ValueError(
            "Для прямого запуска сначала войди в Microsoft с Minecraft Java."
        )
    if nickname and nickname != session["name"]:
        return launch_local(cache, instance, nickname, memory_mb, status,
                            before_start=before_start, prepared=prepared, capture=capture,
                            execution_factory=execution_factory, observe_world=observe_world,
                            join_context=join_context, on_join_prepared=on_join_prepared, join_required=join_required,
                            appearance_context=appearance_context, on_appearance_prepared=on_appearance_prepared,
                            appearance_required=appearance_required, on_tcp_world_prepared=on_tcp_world_prepared,
                            **({"friend_return": True} if friend_return else {}))
    xuid = "0"
    try:
        jwt_payload = session["access_token"].split(".")[1]
        claims = json.loads(
            base64.urlsafe_b64decode(jwt_payload + "=" * (-len(jwt_payload) % 4))
        )
        if str(claims.get("xuid", "")).isdecimal():
            xuid = str(claims["xuid"])
    except (IndexError, TypeError, ValueError):
        pass  # Minecraft Services establishes identity; an opaque token may have no xuid.
    return _start_java(
        cache,
        instance,
        session["name"],
        UUID(session["id"]).hex,
        session["access_token"],
        session.get("client_id", ""),
        xuid,
        memory_mb,
        status,
        before_start=before_start,
        prepared=prepared,
        capture=capture,
        execution_factory=execution_factory,
        observe_world=observe_world,
        join_context=join_context, on_join_prepared=on_join_prepared, join_required=join_required,
        appearance_context=appearance_context, on_appearance_prepared=on_appearance_prepared,
        appearance_required=appearance_required, on_tcp_world_prepared=on_tcp_world_prepared,
        **({"friend_return": True} if friend_return else {}),
    )


def launch_local(
    cache: Path,
    instance: Path,
    nickname: str,
    memory_mb: int = 4096,
    status: Status = _quiet,
    *, before_start=None, prepared: PreparedLaunch | None = None, capture=None, execution_factory=None,
    observe_world=False, join_context=None, on_join_prepared=None, join_required=True,
    appearance_context=None, on_appearance_prepared=None, appearance_required=False,
    on_tcp_world_prepared=None, vanilla_skin=None, friend_return=False, require_lan=False,
) -> subprocess.Popen:
    """Local Java singleplayer/LAN identity; no Microsoft session or server authentication."""
    if not isinstance(nickname, str) or not re.fullmatch(
        r"[A-Za-z0-9_]{3,16}", nickname
    ):
        raise ValueError(
            "Ник должен содержать 3–16 латинских букв, цифр или знаков подчёркивания."
        )
    return _start_java(
        cache,
        instance,
        nickname,
        _java_offline_uuid(nickname),
        "0",
        "",
        "0",
        memory_mb,
        status,
        before_start=before_start,
        prepared=prepared,
        capture=capture,
        execution_factory=execution_factory,
        observe_world=observe_world,
        join_context=join_context, on_join_prepared=on_join_prepared, join_required=join_required,
        appearance_context=appearance_context, on_appearance_prepared=on_appearance_prepared,
        appearance_required=appearance_required, on_tcp_world_prepared=on_tcp_world_prepared,
        **({"friend_return": True} if friend_return else {}),
        **({"vanilla_skin": vanilla_skin} if vanilla_skin is not None else {}),
        **({"require_lan": True} if require_lan else {}),
    )


def _execution_command(installed, original_cache, frozen_metadata, options):
    """Build from frozen version JSON and select the original managed Java.

    The selected launch adapter maps classpath, module and loader-library paths
    from this private metadata root to its retained inputs. A reviewed Java
    image may then be copied by the revision preparer. Instance files and
    per-run natives keep their owners; --assetsDir uses the shared asset cache.
    """
    import minecraft_launcher_lib as mc

    options = {**options, "jvmArguments": list(options["jvmArguments"])}
    if not options.get("executablePath"):
        metadata = _launch_metadata(frozen_metadata, installed)
        component = (metadata.get("javaVersion") or {}).get("component")
        options["executablePath"] = (
            mc.runtime.get_executable_path(component, original_cache) if component else None
        ) or options.get("defaultExecutablePath", "java")
    return _minecraft_command(installed, frozen_metadata, options)


def _execution_spawner(command, instance, environment, stderr):
    """Prepare the optional Windows handoff before any child can exist."""
    from . import windows_spawn
    try:
        return windows_spawn.prepare(command, cwd=instance, env=environment, stderr=stderr)
    except windows_spawn.UnsupportedHandoff:
        # No native creation was attempted. The caller will arm the old /1
        # journal before ordinary Popen, never run it under /2 pending.
        return None


def _start_java(
    cache: Path,
    instance: Path,
    username: str,
    player_id: str,
    token: str,
    client_id: str,
    xuid: str,
    memory_mb: int,
    status: Status,
    *, before_start=None, prepared: PreparedLaunch | None = None, capture=None, execution_factory=None,
    observe_world=False, join_context=None, on_join_prepared=None, join_required=True,
    appearance_context=None, on_appearance_prepared=None, appearance_required=False,
    on_tcp_world_prepared=None, vanilla_skin=None, friend_return=False, require_lan=False,
) -> subprocess.Popen:
    import minecraft_launcher_lib as mc

    lifecycle.check()
    if type(observe_world) is not bool:
        raise ValueError("Некорректный выбор наблюдения локального мира.")
    if on_tcp_world_prepared is not None and (not callable(on_tcp_world_prepared) or execution_factory is None):
        raise ValueError("Наблюдение Vanilla требует отдельного подтверждённого запуска.")
    if type(join_required) is not bool:
        raise ValueError("Некорректный выбор обязательного входа в мир.")
    if join_context is not None and (execution_factory is None or not observe_world or not callable(on_join_prepared)):
        raise ValueError("Вход в мир требует подтверждённого отдельного игрового запуска.")
    if type(appearance_required) is not bool:
        raise ValueError("Некорректный выбор внешности игрового окна.")
    if appearance_context is not None and (join_context is None or not callable(on_appearance_prepared)):
        raise ValueError("Внешность комнаты требует подтверждённого игрового адаптера.")
    if appearance_required and appearance_context is None:
        raise ValueError("Не задана внешность отдельного игрового запуска.")

    cache, instance = Path(cache).resolve(), Path(instance).resolve()
    if prepared is not None:
        if (not isinstance(prepared, PreparedLaunch)
                or prepared.cache != cache or prepared.instance != instance):
            raise ValueError("Подготовленный запуск относится к другой папке сборки.")
        record = {
            "id": prepared.installed, "version": prepared.version, "loader": prepared.loader,
            "loader_version": prepared.loader_version, "cache": str(prepared.cache), "java": prepared.java,
            "cleanroomRecipe": prepared.cleanroom_recipe, "javaVersion": prepared.java_version,
        }
    else:
        if capture is not None or execution_factory is not None or observe_world:
            raise ValueError("Для снимка запуска нужна запись завершённой подготовки сборки.")
        record = _record(instance)
    if record.get("cache") != str(cache) or not record.get("id"):
        raise ValueError("Сначала установи файлы этой сборки для прямого запуска.")
    installed = _version_id(record["id"])
    native_root = instance / ".blockharbor-natives"
    if native_root.is_symlink() or native_root.resolve().parent != instance:
        raise ValueError("Папка игровых библиотек перенаправлена.")
    native_root.mkdir(exist_ok=True)
    natives = Path(tempfile.mkdtemp(prefix="launch-", dir=native_root))
    try:
        # Provider installation can refresh its shared native cache for another
        # build. Every JVM loads its own extracted files, never those DLLs.
        mc.natives.extract_natives(installed, cache, natives)
        lifecycle.check()
    except BaseException:
        shutil.rmtree(natives, ignore_errors=True)
        raise
    options = {
        "username": username,
        "uuid": player_id,
        "token": token,
        "gameDirectory": str(instance),
        "nativesDirectory": str(natives),
        "jvmArguments": [f"-Xmx{_memory(memory_mb)}M", "-Dstderr.encoding=UTF-8", "-Dsun.stderr.encoding=UTF-8"],
        "enableLoggingConfig": True,
        "launcherName": "BlockHarbor",
        "launcherVersion": VERSION,
    }
    if record.get("java"):
        options["executablePath"] = record["java"]
    if record.get("loader") == "cleanroom":
        from . import cleanroom
        options["jvmArguments"].extend(cleanroom.launch_options(record))
    lease = revision = None
    lan_channel = friend_channel = None
    retro_exchange = None
    child_environment = None
    captured = None
    capture_done = False

    def capture_inputs():
        nonlocal captured, capture_done
        if capture_done or capture is None:
            return captured
        # Libraries keep their earlier freeze boundary. For a supported mod
        # route this callback runs inside revision preparation, after those
        # copies and before publishing the single complete manifest.
        if before_start is not None:
            before_start()
        builtin_mods.require_loader(instance, record.get("version"), record.get("loader"), record.get("loader_version"))
        captured = capture(prepared)
        if before_start is not None:
            before_start()
        if captured is not None:
            captured.recheck()
        lifecycle.check()
        capture_done = True
        return captured

    def selected_mod_inputs():
        attempt = capture_inputs()
        if attempt is None or not callable(getattr(attempt, "require_mod_inputs", None)):
            raise ValueError("Не удалось подтвердить снимок модов для отдельного запуска.")
        return attempt.require_mod_inputs(prepared)

    def discard_unstarted():
        if friend_channel is not None:
            friend_channel.close()
        if lease is not None and not (lease.abort_before_spawn() or lease.discard_finished()):
            # A refused abort also protects DLLs outside the revision tree.
            # process=None alone is not proof that native creation never ran.
            return False
        shutil.rmtree(natives, ignore_errors=True)
        return True

    try:
        if execution_factory is not None:
            from . import execution_revision
            status("Подготавливаются отдельные файлы запуска…")
            lease = execution_factory()
            # These exact environment values are also passed to Popen. A later
            # process-global environment change cannot inject a new classpath.
            child_environment = dict(os.environ)
            def revision_command(frozen):
                # Validate the final Windows command length, including runtime
                # credentials, without storing those arguments in the manifest.
                return [arg.replace("${clientid}", client_id).replace("${auth_xuid}", xuid)
                        for arg in _execution_command(installed, cache, frozen, options)]
            try:
                # Serialize the complete read/copy against our managed runtime
                # updater. The retained copies, not this lock, protect a JVM
                # after preparation and after launcher exit.
                with _install_lock(cache):
                    if on_tcp_world_prepared is not None:
                        from . import tcp_world_launch
                        if join_context is not None or appearance_context is not None or observe_world:
                            raise ValueError("Для одного запуска выбран несовместимый игровой адаптер.")
                        revision = tcp_world_launch.prepare(
                            lease.directory, cache, revision_command,
                            runtime=prepared.runtime_identity(), environment=child_environment,
                        )
                        try:
                            on_tcp_world_prepared(revision.tcp_world_plan)
                        except lifecycle.OperationCancelled:
                            raise
                        except (OSError, ValueError, RuntimeError):
                            raise execution_revision.UnsupportedExecutionRevision("vanilla-observer-unavailable") from None
                    else:
                        revision = execution_revision.prepare(
                            lease.directory, cache, revision_command,
                            runtime=prepared.runtime_identity(), environment=child_environment,
                            managed_java=not bool(record.get("java")),
                            mod_capture=selected_mod_inputs if capture is not None else None,
                            observe_world=observe_world,
                            **({"join_context": join_context, "join_required": join_required} if join_context is not None else {}),
                            **({"appearance_context": appearance_context, "appearance_required": appearance_required}
                               if appearance_context is not None else {}),
                        )
                if join_context is not None:
                    if revision.join_inputs is None and join_required:
                        raise ValueError("Игровой адаптер входа не подготовлен.")
                    if revision.join_inputs is not None:
                        on_join_prepared(revision.join_inputs)
                if appearance_context is not None:
                    if revision.appearance_inputs is None and appearance_required:
                        raise ValueError("Игровой адаптер внешности не подготовлен.")
                    if revision.appearance_inputs is not None:
                        on_appearance_prepared(revision.appearance_inputs)
            except execution_revision.UnsupportedExecutionRevision:
                if join_context is not None and join_required:
                    raise ValueError("Этот запуск не поддерживает вход в выбранный мир.") from None
                if appearance_context is not None and appearance_required:
                    raise ValueError("Этот запуск не поддерживает внешность участников комнаты.") from None
                # Unsupported command forms retain ordinary Play. Corrupt
                # inputs and I/O failures deliberately do not enter this path.
                lease.abort_before_spawn()
                lease = None
                revision = None
                child_environment = None
                status("Этот способ запуска использует обычные библиотеки.")
        command = revision.command if revision is not None else _minecraft_command(installed, cache, options)
        from . import product, steam_lan
        game_version, loader = record.get("version"), record.get("loader")
        # Modded launch IDs describe the installed loader. Only the base
        # Minecraft release may select the bundled chat binding.
        matching_id = installed == game_version if loader == "vanilla" else installed != game_version
        quilt_bridge = (matching_id and revision is None and steam_lan.quilt_bridge(game_version, loader))
        if matching_id and (steam_lan.eligible(game_version, loader) or quilt_bridge):
            from . import lan_chat
            try:
                # The isolated 1.8.9 guest has no host overlay. Keep the Steam
                # callback queue in the helper that owns accepted invitations.
                guest_189 = require_lan and game_version == "1.8.9" and loader == "vanilla"
                channel = lan_chat.prepare(cache, instance, natives, game_version,
                                           loader=loader, revision=revision,
                                           **({"guest_only": True} if guest_189 else {}))
                extra = ()
                if channel is not None and quilt_bridge:
                    from . import quilt_lan
                    extra = quilt_lan.arguments(instance, natives, command, record.get("loader_version"))
                if channel is not None and extra is not None:
                    candidate = [command[0], channel.argument, *extra, *command[1:]]
                    if revision is not None:
                        execution_revision._windows_command(candidate)
                    command, lan_channel = candidate, channel
                    # The menu handoff belongs to this one JVM, including when
                    # Steam's graphics overlay is unavailable on the guest.
                    inherited = child_environment if child_environment is not None else os.environ
                    if channel.overlay:
                        from .steam_room_provider import steam_environment
                        inherited = steam_environment(inherited)
                    child_environment = {k: v for k, v in inherited.items() if k.upper() != "BLOCKHARBOR_LAN_KEY"}
                    child_environment["BLOCKHARBOR_LAN_KEY"] = channel.join_key.hex()
            except (OSError, KeyError, ValueError):
                lifecycle.check()
                status("Приглашение из чата недоступно. Запускается Minecraft…")
        if require_lan and lan_channel is None:
            raise ValueError("Не удалось проверить клиент для входа по локальной сети. Повтори запуск.")
        if (matching_id and lan_channel is None and loader in ("forge", "fabric", "quilt", "neoforge")
                and product.join_sync_enabled() and join_context is None):
            from . import friend_adapter
            try:
                friend_channel = friend_adapter.prepare(instance, natives, game_version, loader, revision)
                if friend_channel is not None:
                    candidate = [command[0], friend_channel.argument, *command[1:]]
                    if revision is not None:
                        execution_revision._windows_command(candidate)
                    inherited = child_environment if child_environment is not None else os.environ
                    child_environment = friend_channel.environment(inherited, friend_return)
                    command = candidate
            except (OSError, ValueError, RuntimeError):
                if friend_channel is not None:
                    friend_channel.close()
                    friend_channel = None
                lifecycle.check()
                status("Автосверка недоступна. Сверить моды можно в настройках сборки.")
        if record.get("version") == "26.4":
            from . import csl_26
            if csl_26.required(instance, "26.4", record.get("loader")):
                command = [command[0], csl_26.argument(instance, natives), *command[1:]]
        if lan_channel is not None and token == "0" and player_id == _java_offline_uuid(username):
            from . import lan_skins, vanilla_skin as vanilla
            try:
                lan_channel.skins = lan_skins.prepare(cache, instance, natives, game_version, loader,
                                                       username, vanilla_skin)
                # Players with no PNG still need the peer renderer.
                if vanilla_skin is None and vanilla.supported(game_version, loader):
                    vanilla_skin = vanilla.LocalSkin(b"", "classic")
            except (OSError, ValueError, TypeError):
                lifecycle.check()
        if (matching_id and loader in ("forge", "fabric") and lan_channel is None
                and token == "0" and player_id == _java_offline_uuid(username)):
            from . import retro_skins, vanilla_skin as vanilla
            try:
                exchange = retro_skins.prepare(cache, instance, natives, game_version, loader,
                                                username, vanilla_skin, revision=revision)
                if exchange is not None:
                    candidate = [command[0], exchange.argument, *command[1:]]
                    if revision is not None:
                        execution_revision._windows_command(candidate)
                    command, retro_exchange = candidate, exchange
                    if vanilla_skin is None and vanilla.supported(game_version, loader):
                        vanilla_skin = vanilla.LocalSkin(b"", "classic")
            except (OSError, ValueError, TypeError):
                lifecycle.check()
        if (vanilla_skin is not None and revision is None and token == "0"
                and player_id == _java_offline_uuid(username) and (record.get("loader") == "forge"
                     or record.get("loader") == "vanilla" and installed == record.get("version"))):
            from . import vanilla_skin as vanilla
            try:
                argument = vanilla.argument(cache, instance, natives, record.get("version"), player_id,
                                            vanilla_skin, loader=record.get("loader"))
                if argument:
                    index = 2 if lan_channel and command[1] == lan_channel.argument else 1
                    command = [*command[:index], argument, *command[index:]]
            except (OSError, ValueError):
                lifecycle.check()
                status("Локальный скин недоступен. Запускается Minecraft…")
        elif (matching_id and loader == "vanilla" and game_version in ("1.12", "1.16.2")
                and revision is None):
            # Language selection is independent of a skin, nickname, Steam
            # and local-mode credentials. Never enable peer hooks here.
            from . import vanilla_skin as vanilla
            try:
                if (vanilla.supported(game_version, loader)
                        and (cache / "versions" / game_version / (game_version + ".jar")).is_file()):
                    argument = vanilla.agent_argument(instance, natives, "bh-skin.jar", "language-" + game_version)
                    command = [command[0], argument, *command[1:]]
            except (OSError, ValueError):
                lifecycle.check()
    except BaseException:
        discard_unstarted()
        raise
    # Launcher-lib 8 leaves these placeholders unresolved in modern release metadata.
    command = [
        arg.replace("${clientid}", client_id).replace("${auth_xuid}", xuid)
        for arg in command
    ]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        status("Запускается Minecraft…")
        capture_inputs()
        if revision is not None:
            revision.verify()
            revision.recheck_mod_sources()
    except BaseException:
        discard_unstarted()
        raise
    # The game writes logs/latest.log. Never log the command line which includes a token.
    process = None
    cleanup_safe = True
    try:
        from .diagnostics import game_stderr
        with game_stderr(instance) as stderr, lifecycle.guard():
            # Full input recheck can also take time: respect privacy revoked
            # during that read at the actual spawn boundary. Development M1a
            # captures mods only; this idempotent hook changes private
            # CustomSkinLoader settings outside that policy. Broader future
            # capture policies must invalidate/reconcile any included settings.
            if before_start is not None:
                before_start()
            # Capture failure can deliberately fall back to ordinary play. It
            # must not bypass the last compatibility guard for a built-in mod
            # changed during capture/recheck, even when its snapshot is lost.
            builtin_mods.require_loader(instance, record.get("version"), record.get("loader"), record.get("loader_version"))
            if revision is not None:
                # Only membership and saved file identities are checked here;
                # full hashing stays outside the short cancellation barrier.
                revision.check_mod_sources_unchanged()
            starter = (_execution_spawner(command, instance, child_environment, stderr)
                       if lease is not None else None)
            with starter if starter is not None else nullcontext():
                if starter is not None:
                    from .windows_spawn import SpawnFailure
                    lease.arm_suspended(revision, runtime_image=revision.runtime_image,
                                        mod_inputs=revision.mod_inputs, config_inputs=revision.config_inputs)
                    # Any unclassified exception after this boundary retains
                    # inputs and natives. Native startup supplies explicit
                    # proof only when no child exists or its owned handle exited.
                    cleanup_safe = False
                    try:
                        process = starter.start(bind=lease.bind_suspended)
                    except SpawnFailure as error:
                        cleanup_safe = error.cleanup_safe is True
                        if error.process is not None:
                            lease.attach(error.process)
                        if cleanup_safe and error.process is None and getattr(error, "winerror", None) in {2, 3}:
                            # Preserve the ordinary launcher's actionable
                            # missing-Java message, without exposing its command.
                            raise FileNotFoundError("Java") from None
                        raise
                else:
                    if lease is not None:
                        lease.arm(revision)
                        # Popen can raise after CreateProcess already returned
                        # a child (for example while closing inherited pipe
                        # handles). No returned Python object is not no-child
                        # proof. Keep the /1 pending and all owned inputs.
                        cleanup_safe = False
                    process = subprocess.Popen(
                        command,
                        cwd=instance,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=stderr,
                        creationflags=flags,
                        **({"env": child_environment} if child_environment is not None else {}),
                    )
            if lease is not None:
                # attach never checks cancellation or raises on journal I/O:
                # the durable pending record already protects the live child.
                lease.attach(process)
    except FileNotFoundError:
        if process is None:
            if cleanup_safe:
                discard_unstarted()
            else:
                raise RuntimeError("Запуск Java не подтверждён. Подготовленные файлы сохранены.") from None
            raise RuntimeError(
                "Исполняемый файл Java не найден. Проверь подключение и снова нажми «Играть» для восстановления файлов."
            ) from None
    except BaseException:
        if process is None:
            if cleanup_safe:
                discard_unstarted()
            raise
        # A returned child must reach the caller even if a context finalizer
        # fails. Pending ownership already retains its inputs; do not remove
        # its natives or lose the only Popen handle after a successful spawn.
    if lan_channel is not None:
        process.blockharbor_lan = lan_channel
    if friend_channel is not None:
        process.blockharbor_friend = friend_channel
    if retro_exchange is not None:
        process.blockharbor_retro_skins = retro_exchange
    scope = lifecycle.current_scope()
    def clean_natives():
        delay = 0.06 if retro_exchange is not None else 0.5
        while process.poll() is None:
            if retro_exchange is not None:
                retro_exchange.poll()
            if scope:
                if scope.event.wait(delay):
                    return  # Next idle launch cleans these private native files.
            else:
                time.sleep(delay)
        if scope and scope.event.is_set():
            return
        if natives.resolve().parent == native_root.resolve() and not natives.is_symlink():
            receiver = retro_exchange.receiver if retro_exchange else getattr(lan_channel, "skins", None)
            if receiver is not None:
                try:
                    receiver.cleanup()
                except (OSError, ValueError):
                    pass
            shutil.rmtree(natives, ignore_errors=True)
    try:
        threading.Thread(target=clean_natives, daemon=True, name="blockharbor-native-files").start()
    except RuntimeError:
        # Failure to start optional cleanup cannot hide an already running
        # child. The next idle launch can clean these private native files.
        pass
    try:
        exit_code = process.wait(timeout=1.25)
    except subprocess.TimeoutExpired:
        return process
    if lease is not None:
        # A child may exit before its birth time can be observed. The exact
        # Popen handle now proves it finished, resolving a pending handoff.
        lease.attach(process)
    if isinstance(exit_code, int) and exit_code != 0:
        log = instance / "logs" / "latest.log"
        detail = (
            f"Журнал игры: {log}"
            if log.is_file()
            else "Журнал Minecraft ещё не создан. Проверь совместимость Java и модов этой сборки."
        )
        raise RuntimeError(
            f"Minecraft завершился при запуске (код {exit_code}). {detail}"
        )
    return process
