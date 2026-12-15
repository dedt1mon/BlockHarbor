"""A complete, publisher-matched managed Java image for one Windows recipe.

This module never installs or downloads Java. It recognizes the executable the
existing command builder actually selected, validates its source inventory,
and describes independent copies for execution_revision. The caller serializes
managed-cache mutations and owns the different pre-bind runtime lifetime.
"""

from __future__ import annotations

import io
import json
import os
import platform
import re
import stat
import struct
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from . import lifecycle, run_manifest

FORMAT = "BlockHarborManagedJava/1"
COMPONENT = "java-runtime-delta"
PLATFORM = "windows-x64"
VERSION = "21.0.13.1-1"
ROOT = "runtime/java-runtime-delta/windows-x64/java-runtime-delta"
EXECUTABLE = "bin/java.exe"
MARKER = "runtime/java-runtime-delta/windows-x64/.version"
CATALOG = "execution_java_windows.json"
CATALOG_SHA256 = "004fd4335e120ede185bfa46fd1bb48b9289e153c4fb4647cb4a38c246fdd66f"
PUBLISHER_SHA256 = "35e132734be6c965cb43019e678bf634da142fdede8a1a6e06661c5171bcb7ea"
_WINDOWS = os.name == "nt"
_HOST_SUPPORTED = (os.name == "nt" and struct.calcsize("P") == 8
                   and platform.machine().lower() in {"amd64", "x86_64"})
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,99}\Z")
_SHA1 = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_MAX_CATALOG = 1024 * 1024
_MAX_MARKER = 128


def _error(message):
    return ValueError("Ревизия Java запуска: " + message)


def _json(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise _error("в каталоге повторяется поле.")
            value[key] = item
        return value

    try:
        return json.loads(raw, object_pairs_hook=unique)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise _error("каталог Java повреждён.") from error


def _parents(paths):
    parents = set()
    for name in paths:
        parts = name.split("/")
        parents.update("/".join(parts[:index]) for index in range(1, len(parts)))
    return parents


def _validate_catalog(value):
    fields = {"format", "component", "platform", "version", "root", "executable",
              "manifest", "directories", "files"}
    if (not isinstance(value, dict) or set(value) != fields or value["format"] != FORMAT
            or value["component"] != COMPONENT or value["platform"] != PLATFORM
            or value["version"] != VERSION or value["root"] != ROOT
            or value["executable"] != EXECUTABLE):
        raise _error("неизвестный формат каталога Java.")
    manifest = value["manifest"]
    if manifest != {
        "url": "https://piston-meta.mojang.com/v1/packages/24da0f69072f1c2a97918923d89e78ff75e0d6d6/manifest.json",
        "size": 148566, "sha1": "24da0f69072f1c2a97918923d89e78ff75e0d6d6",
        "sha256": PUBLISHER_SHA256,
    }:
        raise _error("каталог не соответствует закреплённым метаданным издателя.")
    files, directories = value["files"], value["directories"]
    if (not isinstance(files, list) or len(files) != 402
            or not isinstance(directories, list) or len(directories) != 82
            or any(not isinstance(name, str) for name in directories)):
        raise _error("состав каталога Java повреждён.")
    for row in files:
        if (not isinstance(row, dict)
                or set(row) != {"path", "size", "sha1", "sha256", "url", "executable"}
                or not isinstance(row["path"], str) or type(row["size"]) is not int
                or not 0 < row["size"] <= 512 * 1024**2
                or not isinstance(row["sha1"], str) or not _SHA1.fullmatch(row["sha1"])
                or not isinstance(row["sha256"], str) or not _SHA256.fullmatch(row["sha256"])
                or type(row["executable"]) is not bool
                or row["url"] != "https://piston-data.mojang.com/v1/objects/" + row["sha1"]
                + "/" + row["path"].rsplit("/", 1)[-1]):
            raise _error("некорректная запись файла Java.")
    paths = [row["path"] for row in files]
    run_manifest._validate_paths(paths)
    for name in directories:
        run_manifest._path(name)
    if (paths != sorted(paths) or directories != sorted(set(directories))
            or _parents(paths) != set(directories)
            or EXECUTABLE not in paths or "release" not in paths
            or sum(row["size"] for row in files) != 100488844):
        raise _error("каталог не описывает полный выбранный образ Java.")
    return value


def catalog():
    """Return fresh code-owned metadata, also used by the offline CI fixture.

    SHA-256 values were derived from all original publisher objects after
    validating their official raw sizes and SHA-1. The code binds this whole
    catalog before any file in it is used as a runtime expectation.
    """
    target = Path(__file__).with_name(CATALOG).absolute()
    output = io.BytesIO()
    try:
        hashes = run_manifest._read_file(target, output=output, maximum=_MAX_CATALOG, private=True)
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError) as error:
        raise _error("не удалось прочитать закреплённый каталог Java.") from error
    if hashes["sha256"] != CATALOG_SHA256:
        raise _error("контрольная сумма каталога Java не совпала.")
    return _validate_catalog(_json(output.getvalue()))


def _path(cache, relative):
    # Use the same bounded, non-redirected path contract as copied libraries.
    from . import execution_revision
    return execution_revision._path(cache, relative)


def _marker(cache):
    output = io.BytesIO()
    # .version is an exact code-owned marker outside the retained image.
    # Shared-file path validation intentionally forbids leading dots, so
    # validate its ordinary fixed parent without relaxing that policy.
    relative_parent, name = MARKER.rsplit("/", 1)
    parent = _path(cache, relative_parent)
    run_manifest._ordinary(parent, directory=True)
    target = parent / name
    before = run_manifest._ordinary(target, private=True)
    run_manifest._read_file(target, output=output, maximum=_MAX_MARKER, private=True)
    after = run_manifest._ordinary(target, private=True)
    if run_manifest._stamp(before) != run_manifest._stamp(after):
        raise _error("версия управляемой Java изменилась во время чтения.")
    try:
        version = output.getvalue().decode("ascii")
    except UnicodeError as error:
        raise _error("запись версии управляемой Java повреждена.") from error
    if not _VERSION.fullmatch(version):
        raise _error("запись версии управляемой Java повреждена.")
    return version, run_manifest._stamp(after)


def _inventory(cache, paths, directories, sizes):
    """Read a complete ordinary source tree without following any alias."""
    lifecycle.check()
    version, marker_stamp = _marker(cache)
    if version != VERSION:
        raise _error("выбранный образ Java изменился во время подготовки.")
    root = _path(cache, ROOT)
    # Include every managed ancestor identity, not only the final image root.
    ancestors, current = [], cache
    for name in ("", *ROOT.split("/")):
        if name:
            current = current / name
        info = run_manifest._ordinary(current, directory=True)
        ancestors.append((current.relative_to(cache).as_posix(), run_manifest._stamp(info)))
    found, folders, pending = {}, {}, [root]
    while pending:
        directory = pending.pop()
        before = run_manifest._ordinary(directory, directory=True)
        with os.scandir(directory) as entries:
            for entry in entries:
                lifecycle.check()
                target = directory / entry.name
                relative = target.relative_to(root).as_posix()
                info = target.lstat()
                if stat.S_ISDIR(info.st_mode):
                    if relative not in directories:
                        raise _error("в образе Java найдена посторонняя папка.")
                    info = run_manifest._ordinary(target, directory=True)
                    folders[relative] = run_manifest._stamp(info)
                    pending.append(target)
                else:
                    if relative not in paths:
                        raise _error("в образе Java найден посторонний файл.")
                    info = run_manifest._ordinary(target, private=True)
                    if info.st_size != sizes[relative]:
                        raise _error("размер файла Java не соответствует выбранному образу.")
                    found[relative] = run_manifest._stamp(info)
        if run_manifest._stamp(before) != run_manifest._stamp(
                run_manifest._ordinary(directory, directory=True)):
            raise _error("папка Java изменилась во время проверки.")
    if set(found) != paths or set(folders) != directories:
        raise _error("образ Java содержит не все закреплённые файлы и папки.")
    final_version, final_marker = _marker(cache)
    if final_version != version or final_marker != marker_stamp:
        raise _error("версия управляемой Java изменилась во время проверки.")
    return (tuple(ancestors), marker_stamp, tuple(sorted(found.items())), tuple(sorted(folders.items())))


def _windows_file(path):
    from .execution_revision import UnsupportedExecutionRevision
    if (len(str(path).encode("utf-16-le", "surrogatepass")) // 2 >= 260
            or any(len(str(parent).encode("utf-16-le", "surrogatepass")) // 2 >= 248
                   for parent in path.parents)):
        raise UnsupportedExecutionRevision("windows-java-path-length")


def _windows_command(command):
    from .execution_revision import UnsupportedExecutionRevision
    if len(subprocess.list2cmdline(command).encode("utf-16-le", "surrogatepass")) // 2 >= 32767:
        raise UnsupportedExecutionRevision("windows-java-command-length")


def _get_acp():
    import ctypes

    function = ctypes.WinDLL("kernel32", use_last_error=True).GetACP
    function.argtypes = []
    function.restype = ctypes.c_uint
    return function()


def _image_path_supported(inputs):
    """Check the physical image path before selecting a publisher image.

    JDK 21 canonicalizes DLL paths before converting them through the Windows
    ANSI code page. A DOS alias or a file.encoding override cannot prove that
    the physical retained image is loadable. The fixed image suffixes are ASCII.
    """
    ancestors = (*reversed(inputs.parents), inputs)
    before = [run_manifest._ordinary(path, directory=True) for path in ancestors]
    value = str(inputs / "r")
    # Non-Windows fixtures can model the image without asserting native ACP
    # support. Real Windows ASCII paths need no optional API/codec capability.
    if not _WINDOWS or value.isascii():
        return True
    try:
        codepage = _get_acp()
    except (AttributeError, OSError):
        supported = False
    else:
        supported = False
        if type(codepage) is int and 0 < codepage <= 65535:
            try:
                codec = "cp" + str(codepage)
                supported = value.encode(codec, "strict").decode(codec, "strict") == value
            except (LookupError, UnicodeError):
                pass
    # Optional ACP lookup failure must not hide a replaced or redirected root.
    for path, original in zip(ancestors, before):
        if not os.path.samestat(original, run_manifest._ordinary(path, directory=True)):
            raise _error("папка отдельной Java изменилась во время проверки пути.")
    return supported


def _selected_image(command, environment):
    """Exclude verified JDK launcher/VM redirects before the main class.

    OpenJDK 21u CheckJvmType (share/native/libjli/java.c) reads
    JDK_ALTERNATE_VM and -XXaltjvm=; Windows GetJVMPath accepts an absolute
    alternate VM directory. HotSpot arguments.cpp permits java.home and
    sun.boot.library.path overrides. These can select another runtime image
    even while argv[0] points at our copied java.exe. The exact pinned jli.dll
    also contains the alternate-VM selector strings. Ordinary game arguments
    after BootstrapLauncher must not be interpreted as JVM options here.
    """
    from .execution_neoforge import MAIN_CLASS

    if any(str(key).upper() == "JDK_ALTERNATE_VM" for key in environment):
        return False
    takes_value = {"-cp", "-classpath", "--class-path", "-p", "--module-path", "--add-modules",
                   "--add-opens", "--add-exports", "--add-reads", "--enable-native-access"}
    index = 1
    while index < len(command):
        arg = command[index]
        if (arg.startswith(("-XXaltjvm=", "-J-XXaltjvm="))
                or arg in {"-Djava.home", "-Dsun.boot.library.path"}
                or arg.startswith(("-Djava.home=", "-Dsun.boot.library.path="))):
            return False
        if arg in takes_value:
            index += 2
            continue
        if not arg.startswith("-"):
            return arg == MAIN_CLASS
        index += 1
    return False


@dataclass(frozen=True)
class JavaPlan:
    command: tuple[str, ...] = field(repr=False)
    selections: tuple[tuple[str, str, str], ...] = field(repr=False)
    expected: Mapping = field(repr=False)
    _manifest_raw: bytes = field(repr=False)
    _cache: Path = field(repr=False)
    _paths: frozenset[str] = field(repr=False)
    _directories: frozenset[str] = field(repr=False)
    _sizes: Mapping = field(repr=False)
    _snapshot: tuple = field(repr=False)

    @property
    def manifest(self):
        return json.loads(self._manifest_raw)

    def recheck_source(self):
        """Require the same full ordinary source tree before/after copying."""
        try:
            snapshot = _inventory(self._cache, self._paths, self._directories, self._sizes)
        except lifecycle.OperationCancelled:
            raise
        except (OSError, ValueError) as error:
            raise _error("исходный образ Java изменился во время подготовки.") from error
        if snapshot != self._snapshot:
            raise _error("исходный образ Java изменился во время подготовки.")

    def validate_copied(self, row):
        """Check the same bytes copied by execution_revision against the pin."""
        if (not isinstance(row, Mapping) or row.get("kind") != "java-runtime"
                or not isinstance(row.get("path"), str)):
            raise _error("неверный вид копии Java.")
        expected = self.expected.get(row.get("path"))
        if (expected is None or row.get("sourcePath") != ROOT + "/" + row["path"].removeprefix("r/")
                or type(row.get("size")) is not int or row["size"] != expected["size"]
                or row.get("sha256") != expected["sha256"]):
            raise _error("содержимое копии Java не совпало с закреплённым образом.")


def plan(cache, inputs, command, runtime, *, managed_java=False, environment=None):
    """Describe a complete selected image, or keep unsupported Java external.

    ``managed_java`` is caller-owned: an explicit profile Java override must
    never opt in merely because it happens to name the managed executable.
    A different valid .version marker is outside this one pin. Missing or
    malformed markers at the canonical managed selection are errors; after a
    known marker is selected, corruption is never downgraded to fallback.
    """
    from . import execution_neoforge

    if managed_java is not True or not _HOST_SUPPORTED or not execution_neoforge.supports_runtime(runtime):
        return None
    if (not isinstance(command, (tuple, list)) or not command
            or any(not isinstance(argument, str) for argument in command)):
        raise _error("некорректная команда Java.")
    environment = os.environ if environment is None else environment
    if not isinstance(environment, Mapping):
        raise _error("некорректное окружение Java.")
    if not _selected_image(command, environment):
        return None
    cache, inputs = Path(cache).absolute(), Path(inputs).absolute()
    executable = cache / ROOT / EXECUTABLE
    selected = Path(command[0])
    if (not selected.is_absolute() or selected != selected.absolute()
            or ".." in selected.parts or selected != executable):
        return None
    supported_path = _image_path_supported(inputs)
    if (inputs == cache or inputs.is_relative_to(cache) or cache.is_relative_to(inputs)
            or os.path.lexists(inputs / "r")):
        raise _error("папка отдельной Java не свободна или пересекается с кэшем.")
    if not supported_path:
        return None
    _windows_file(executable)
    _windows_file(cache / MARKER)
    try:
        run_manifest._ordinary(_path(cache, ROOT + "/" + EXECUTABLE), private=True)
        version, _ = _marker(cache)
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError) as error:
        raise _error("не удалось проверить выбранную управляемую Java.") from error
    if version != VERSION:
        return None
    spec = catalog()
    selections, expected = [], {}
    for row in spec["files"]:
        source, target = ROOT + "/" + row["path"], "r/" + row["path"]
        _windows_file(cache / source)
        _windows_file(inputs / target)
        selections.append((source, target, "java-runtime"))
        expected[target] = MappingProxyType({"size": row["size"], "sha256": row["sha256"]})
    selected_command = (str(inputs / "r" / EXECUTABLE), *command[1:])
    _windows_command(selected_command)
    paths = frozenset(row["path"] for row in spec["files"])
    directories = frozenset(spec["directories"])
    sizes = MappingProxyType({row["path"]: row["size"] for row in spec["files"]})
    try:
        snapshot = _inventory(cache, paths, directories, sizes)
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError) as error:
        raise _error("выбранный образ Java повреждён или перенаправлен.") from error
    manifest = {"component": COMPONENT, "platform": PLATFORM, "version": VERSION,
                "root": "r", "executable": "r/" + EXECUTABLE,
                "publisherManifest": spec["manifest"], "catalogSha256": CATALOG_SHA256,
                "fileCount": len(spec["files"]), "totalBytes": sum(row["size"] for row in spec["files"])}
    return JavaPlan(tuple(selected_command), tuple(selections), MappingProxyType(expected),
                    json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(),
                    cache, paths, directories, sizes, snapshot)
