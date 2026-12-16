"""Independent local inputs for narrowly supported Fabric and NeoForge launches.

One reviewed managed Java image and a bounded stock NeoForge mod-folder route
can join the private inputs. gameDirectory, configs, worlds and shared assets
retain their existing owners. A separate lifecycle service owns the parent
directory and preserves it while its JVM can use it. This is not a sandbox or
a complete immutable game.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from . import lifecycle, modfiles, run_manifest, version_ids

FORMAT = "BlockHarborExecutionRevision/1"
MANIFEST = "revision.json"
INPUTS = "inputs"
MAX_FILES = 4096
MAX_FILE = 512 * 1024**2
MAX_TOTAL = 8 * 1024**3
MAX_METADATA = 4 * 1024**2
MAX_MANIFEST = 4 * 1024**2
MAX_COMMAND = 256 * 1024
MAX_JAR_MAIN = 64 * 1024
_WINDOWS = os.name == "nt"
_KNOT = frozenset({"net.fabricmc.loader.impl.launch.knot.KnotClient",
                   "net.fabricmc.loader.launch.knot.KnotClient"})
_ENVIRONMENT = frozenset({"JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH"})
_CP_FLAGS = frozenset({"-cp", "-classpath", "--class-path"})
_UNSUPPORTED = ("-javaagent", "-agentlib", "-agentpath", "-Xbootclasspath", "--module-path",
                "--upgrade-module-path", "--patch-module", "--class-path=", "--source", "--module=",
                "-XX:Flags=", "-XX:VMOptionsFile=", "-XX:SharedArchiveFile=",
                "-Djava.class.path=", "-Djava.system.class.loader=", "-Dsun.boot.class.path=",
                "-Djdk.module.path=", "-Dfabric.gameJarPath", "-Dfabric.classPathGroups=",
                "-Dfabric.gameLibraries=", "-Dfabric.systemLibraries=", "-Dfabric.remapClasspathFile=",
                "-Djava.ext.dirs=", "-Djava.endorsed.dirs=")
_LOGGING = "-Dlog4j.configurationFile="
_LEGACY_CP = "-DlegacyClassPath="
_COVERAGE = {"classpath": "independent-copies", "versionMetadata": "frozen-before-command",
             "logging": "selected-config-only", "java": "external", "mods": "outside-revision",
             "assets": "shared", "world": "outside-revision", "natives": "existing-per-run",
             "loaderGeneratedFiles": "outside-revision", "complete": False}


class UnsupportedExecutionRevision(ValueError):
    """A recognized limit of this optional execution form, without private data."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__("Отдельная ревизия библиотек пока не поддерживает этот способ запуска.")


def _error(message):
    return ValueError("Ревизия библиотек запуска: " + message)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _ordinary(path, *, directory=False, missing=False, private=False):
    return run_manifest._ordinary(path, directory=directory, missing=missing, private=private)


def _runtime(value):
    value = run_manifest._runtime(value)
    if value["loader"] == "neoforge":
        from . import execution_neoforge
        if not execution_neoforge.supports_runtime(value):
            raise UnsupportedExecutionRevision("unsupported-runtime")
        return value
    if value["loader"] != "fabric" or value["loaderVersion"] is None:
        raise UnsupportedExecutionRevision("unsupported-runtime")
    if value["installedId"] != "fabric-loader-" + value["loaderVersion"] + "-" + value["minecraft"]:
        raise UnsupportedExecutionRevision("unsupported-runtime")
    return value


def _path(root, relative, *, create=False):
    parts = run_manifest._path(relative)
    _ordinary(root, directory=True)
    current = root
    for part in parts[:-1]:
        current = current / part
        if create:
            try:
                current.mkdir()
            except FileExistsError:
                pass
        _ordinary(current, directory=True)
    return current / parts[-1]


def _relative(root, value):
    if not isinstance(value, str) or not value or any(c in value for c in '*?"'):
        raise UnsupportedExecutionRevision("unsupported-classpath")
    path = Path(value)
    if not path.is_absolute() or path != path.absolute() or ".." in path.parts:
        raise UnsupportedExecutionRevision("unsupported-classpath")
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError:
        raise UnsupportedExecutionRevision("unsupported-classpath") from None
    run_manifest._path(relative)
    return relative


def _read(path, maximum):
    output = io.BytesIO()
    hashes = run_manifest._read_file(path, output=output, maximum=maximum)
    return output.getvalue(), hashes


def _windows_path(path, *, directory=False):
    """Do not assume a registry or application opt-in to extended Win32 paths."""
    if _WINDOWS and len(str(path).encode("utf-16-le", "surrogatepass")) // 2 >= (248 if directory else 260):
        raise UnsupportedExecutionRevision("windows-path-length")


def _windows_file(path):
    _windows_path(path)
    for parent in path.parents:
        _windows_path(parent, directory=True)


def _windows_command(command):
    # CreateProcess's limit includes the final NUL and applies to the quoted
    # UTF-16 command line, not to a sum of Python string lengths.
    if (_WINDOWS and len(subprocess.list2cmdline(command).encode("utf-16-le", "surrogatepass")) // 2 >= 32767):
        raise UnsupportedExecutionRevision("windows-command-length")


def _json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise _error("в метаданных повторяется поле.")
            result[key] = value
        return result
    try:
        result = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise _error("метаданные версии повреждены.") from error
    if not isinstance(result, dict):
        raise _error("метаданные версии повреждены.")
    return result


def _write(path, raw):
    opened = None
    try:
        with path.open("xb") as output:
            opened = os.fstat(output.fileno())
            output.write(raw)
            output.flush()
            os.fsync(output.fileno())
        return opened
    except BaseException:
        if opened is not None:
            try:
                if os.path.samestat(opened, path.lstat()):
                    path.unlink()
            except OSError:
                pass
        raise


def _metadata(cache, inputs, runtime):
    rows, documents = [], {}
    identifiers = (runtime["minecraft"], runtime["installedId"])
    paths = ["versions/" + identifier + "/" + identifier + ".json" for identifier in identifiers]
    # Check both selected metadata paths before creating any version folders.
    for relative in paths:
        _windows_file(cache / relative)
        _windows_file(inputs / relative)
    for identifier, relative in zip(identifiers, paths):
        lifecycle.check()
        raw, hashes = _read(_path(cache, relative), MAX_METADATA)
        value = _json(raw)
        if value.get("id") != identifier:
            raise _error("метаданные не соответствуют выбранной версии.")
        _write(_path(inputs, relative, create=True), raw)
        rows.append({"path": relative, "sourcePath": relative, "kind": "version-metadata", **hashes})
        documents[identifier] = value
    base, fabric = (documents[runtime[key]] for key in ("minecraft", "installedId"))
    if runtime["loader"] == "neoforge":
        from . import execution_neoforge
        main_class, client = execution_neoforge.metadata(base, fabric, runtime)
        return rows, main_class, client
    if ("inheritsFrom" in base or fabric.get("inheritsFrom") != runtime["minecraft"]
            or fabric.get("mainClass") not in _KNOT):
        raise UnsupportedExecutionRevision("unsupported-version-metadata")
    client = fabric.get("jar", base.get("jar", runtime["installedId"]))
    if not version_ids.valid(client) or client not in {runtime["minecraft"], runtime["installedId"]}:
        raise UnsupportedExecutionRevision("unsupported-client-jar")
    return rows, fabric["mainClass"], "versions/" + client + "/" + client + ".jar"


def _contains_path(argument, path):
    # Windows accepts either separator and its paths are case insensitive.
    argument, path = argument.replace("\\", "/"), str(path).replace("\\", "/")
    if os.name == "nt":
        argument, path = argument.casefold(), path.casefold()
    return path in argument


def _command(command, inputs, cache, main_class, client, separator):
    if (not isinstance(command, (list, tuple)) or not 2 <= len(command) <= 4096
            or not command[0]
            or any(not isinstance(arg, str) or len(arg) > 32768
                   or any(ord(c) < 32 for c in arg) for arg in command)
            or sum(map(len, command)) > MAX_COMMAND):
        raise UnsupportedExecutionRevision("unsupported-command")
    command = list(command)
    cp_index, logging_index, legacy_index, main_index = None, None, None, None
    handled = {0}
    index = 1
    while index < len(command):
        arg = command[index]
        if arg.startswith("@") or arg in {"-jar", "-p", "-m", "--module"} or arg.startswith(_UNSUPPORTED):
            raise UnsupportedExecutionRevision("unsupported-command")
        if arg in _CP_FLAGS:
            if cp_index is not None or index + 1 >= len(command):
                raise UnsupportedExecutionRevision("unsupported-classpath")
            cp_index = index + 1
            handled.add(cp_index)
            index += 2
            continue
        if arg.startswith(_LEGACY_CP):
            if legacy_index is not None:
                raise UnsupportedExecutionRevision("unsupported-classpath")
            legacy_index = index
            handled.add(index)
        elif arg.startswith(_LOGGING):
            if logging_index is not None:
                raise UnsupportedExecutionRevision("unsupported-logging")
            logging_index = index
            handled.add(index)
        elif arg in {"--add-opens", "--add-exports", "--add-reads", "--enable-native-access"}:
            if index + 1 >= len(command) or not command[index + 1] or command[index + 1].startswith(("-", "@")):
                raise UnsupportedExecutionRevision("unsupported-command")
            index += 2
            continue
        elif not arg.startswith("-"):
            main_index = index
            break
        index += 1
    if main_index is None or command[main_index] != main_class or cp_index is None:
        raise UnsupportedExecutionRevision("unsupported-command")
    if any(arg.startswith("@") for arg in command):
        raise UnsupportedExecutionRevision("unsupported-command")
    classpath = [_relative(inputs, item) for item in command[cp_index].split(separator)]
    if not classpath or len(classpath) + 3 > MAX_FILES:
        raise UnsupportedExecutionRevision("unsupported-classpath")
    run_manifest._validate_paths(classpath)
    if classpath.count(client) != 1 or any(
        name != client and (not name.startswith("libraries/") or not name.lower().endswith(".jar"))
        for name in classpath
    ):
        raise UnsupportedExecutionRevision("unsupported-classpath")
    if legacy_index is not None and command[legacy_index][len(_LEGACY_CP):] != command[cp_index]:
        raise UnsupportedExecutionRevision("unsupported-classpath")
    logging = None
    if logging_index is not None:
        logging = _relative(inputs, command[logging_index][len(_LOGGING):])
        parts = logging.split("/")
        # The compact retained filename is log.xml. Keep the parser selection
        # of the known Minecraft XML form; other extensions use ordinary Play.
        if len(parts) != 3 or parts[:2] != ["assets", "log_configs"] or not parts[2].lower().endswith(".xml"):
            raise UnsupportedExecutionRevision("unsupported-logging")
    assets_seen = False
    for index in range(main_index + 1, len(command)):
        if command[index] != "--assetsDir":
            continue
        if assets_seen or index + 1 >= len(command) or command[index + 1] != str(inputs / "assets"):
            raise UnsupportedExecutionRevision("unsupported-assets")
        assets_seen = True
        command[index + 1] = str(cache / "assets")
        handled.add(index + 1)
    if _contains_path(command[0], inputs):
        raise UnsupportedExecutionRevision("unsupported-java")
    for index, argument in enumerate(command):
        if index in handled:
            continue
        if _contains_path(argument, inputs) or _contains_path(argument, cache):
            raise UnsupportedExecutionRevision("unsupported-cache-reference")
    return tuple(command), classpath, logging, (cp_index, legacy_index, logging_index)


class _ManifestInput:
    """Bound compressed input read while ZipFile opens the selected manifest."""

    def __init__(self, source):
        self.source, self.remaining = source, None

    def __getattr__(self, name):
        return getattr(self.source, name)

    def read(self, size=-1):
        if self.remaining is not None and (size < 0 or size > self.remaining):
            raise UnsupportedExecutionRevision("unsupported-jar-manifest")
        data = self.source.read(size)
        if self.remaining is not None:
            self.remaining -= len(data)
        return data


def _manifest_main(archive, entry, compressed):
    """Read a main section, without unpacking per-entry signatures.

    The 64 KiB bound covers raw header bytes including their line endings.
    Separately cap compressed input actually read; a large signed tail does
    not consume either budget. The complete JAR is hashed by the copy/verify
    path, while this reader only inspects the main attributes.
    """
    if entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise UnsupportedExecutionRevision("unsupported-jar-manifest")
    compressed.remaining = MAX_JAR_MAIN + 65536
    raw, position, line_start = bytearray(), 0, 0
    try:
        with archive.open(entry) as source:
            while len(raw) < MAX_JAR_MAIN + 4:
                lifecycle.check()
                block = source.read(min(4096, MAX_JAR_MAIN + 4 - len(raw)))
                raw.extend(block)
                while position < len(raw):
                    byte = raw[position]
                    if byte not in (10, 13):
                        position += 1
                        continue
                    # A CR at the end of a chunk may be the first half of
                    # CRLF. At EOF it is a complete newline on its own.
                    if byte == 13 and position + 1 == len(raw) and block:
                        break
                    end = position + 1
                    if byte == 13 and end < len(raw) and raw[end] == 10:
                        end += 1
                    if position == line_start:
                        if line_start > MAX_JAR_MAIN:
                            raise UnsupportedExecutionRevision("unsupported-jar-manifest")
                        return bytes(raw[:line_start]).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                    line_start = position = end
                if not block:
                    # JarFile also accepts a manifest ending after the final
                    # header newline, without an additional empty line. Require
                    # complete EOF, not a truncated prefix or partial last line.
                    if (0 < len(raw) == entry.file_size <= MAX_JAR_MAIN
                            and line_start == len(raw)):
                        return bytes(raw).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
                    break
    finally:
        compressed.remaining = None
    raise UnsupportedExecutionRevision("unsupported-jar-manifest")


def _jar(path, *, allow_index=False):
    """Reject implicit classpath expansion that the selected argv cannot close."""
    info = _ordinary(path, private=True)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(info, opened) or opened.st_nlink != 1:
                raise _error("JAR изменился перед проверкой.")
            compressed = _ManifestInput(stream)
            with modfiles.metadata_zip(compressed, max_entries=180_000, max_directory_size=64 * 1024**2,
                                       allow_zip64=True) as archive:
                names = set(archive.namelist())
                if "META-INF/INDEX.LIST" in names and not allow_index:
                    raise UnsupportedExecutionRevision("jar-index")
                manifests = [entry for entry in archive.infolist()
                             if entry.filename.upper() == "META-INF/MANIFEST.MF"]
                # Java JarFile resolves this name without case sensitivity.
                # Ambiguous entries must not let our parser inspect a
                # different main section from the JVM's selected manifest.
                if len(manifests) > 1:
                    raise UnsupportedExecutionRevision("unsupported-jar-manifest")
                if manifests:
                    main = _manifest_main(archive, manifests[0], compressed)
                    for line in main.replace(b"\n ", b"").split(b"\n"):
                        key, separator, value = line.partition(b":")
                        if separator and key.strip().lower() == b"class-path" and value.strip():
                            raise UnsupportedExecutionRevision("jar-classpath")
    except (zipfile.BadZipFile, EOFError, zlib.error) as error:
        raise _error("JAR повреждён.") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _copy(cache, inputs, source_relative, relative, kind, maximum, *, index_exception=None):
    lifecycle.check()
    source = _path(cache, source_relative)
    target = _path(inputs, relative, create=True)
    with target.open("xb") as output:
        hashes = run_manifest._read_file(source, output=output, maximum=maximum,
                                         private=kind == "java-runtime")
        output.flush()
        os.fsync(output.fileno())
    _ordinary(target, private=True)
    if kind in {"client", "library"}:
        # Exception selection happens only in the bounded loader adapter. Bind
        # it to the complete copied bytes, without rewriting the JAR.
        _jar(target, allow_index=index_exception is not None and hashes["sha256"] == index_exception)
    return {"path": relative, "sourcePath": source_relative, "kind": kind, **hashes}


def _inventory(inputs, rows, *, directories=()):
    wanted = {row["path"] for row in rows}
    parents = {"", *directories}
    for name in wanted:
        parts = name.split("/")
        parents.update("/".join(parts[:i]) for i in range(1, len(parts)))
    pending, found, found_directories = [inputs], {}, set()
    while pending:
        directory = pending.pop()
        _ordinary(directory, directory=True)
        with os.scandir(directory) as entries:
            for entry in entries:
                lifecycle.check()
                path = directory / entry.name
                relative = path.relative_to(inputs).as_posix()
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    if relative not in parents:
                        raise _error("в ревизии появились посторонние папки.")
                    _ordinary(path, directory=True)
                    found_directories.add(relative)
                    pending.append(path)
                else:
                    if relative not in wanted:
                        raise _error("в ревизии появились посторонние файлы.")
                    info = _ordinary(path, private=True)
                    found[relative] = run_manifest._stamp(info)
    if set(found) != wanted or not set(directories) <= found_directories:
        raise _error("состав ревизии изменился.")
    return found


@dataclass(frozen=True)
class PreparedRevision:
    directory: Path = field(repr=False)
    command: tuple[str, ...] = field(repr=False)
    revision_id: str
    _raw: bytes = field(repr=False)
    _directory_identity: tuple = field(repr=False)
    _inputs_identity: tuple = field(repr=False)
    _mod_plan: object = field(default=None, repr=False, compare=False)
    _config_plan: object = field(default=None, repr=False, compare=False)
    _world_plan: object = field(default=None, repr=False, compare=False)
    _datapack_plan: object = field(default=None, repr=False, compare=False)
    _selected_config_plan: object = field(default=None, repr=False, compare=False)
    _script_plan: object = field(default=None, repr=False, compare=False)
    _join_plan: object = field(default=None, repr=False, compare=False)
    _appearance_plan: object = field(default=None, repr=False, compare=False)

    @property
    def manifest(self):
        return json.loads(self._raw)

    @property
    def runtime_image(self):
        """A code-owned preparation decision, never inferred from argv text."""
        return self.manifest["coverage"].get("java") == "independent-managed-image"

    @property
    def mod_inputs(self):
        return self._mod_plan is not None

    @property
    def config_inputs(self):
        return self._config_plan is not None

    @property
    def datapack_inputs(self):
        """Prepared supplier inputs; this does not assert world consumption."""
        return self._datapack_plan is not None

    @property
    def join_inputs(self):
        """Private prepared adapter; this is neither admission nor a join receipt."""
        return self._join_plan

    @property
    def appearance_inputs(self):
        """A private prepared channel; Minecraft's application needs a later ACK."""
        return self._appearance_plan

    def recheck_mod_sources(self):
        if self._mod_plan is not None:
            self._mod_plan.recheck()

    def check_mod_sources_unchanged(self):
        if self._mod_plan is not None:
            self._mod_plan.check_unchanged()

    def verify(self):
        """Recheck our copies, never the source cache, outside the spawn guard."""
        lifecycle.check()
        current = _ordinary(self.directory, directory=True)
        inputs = self.directory / INPUTS
        inner = _ordinary(inputs, directory=True)
        if ((current.st_dev, current.st_ino) != self._directory_identity
                or (inner.st_dev, inner.st_ino) != self._inputs_identity):
            raise _error("папка ревизии была заменена.")
        raw, _ = _read(self.directory / MANIFEST, MAX_MANIFEST)
        _ordinary(self.directory / MANIFEST, private=True)
        if raw != self._raw or hashlib.sha256(raw).hexdigest() != self.revision_id:
            raise _error("описание ревизии изменилось.")
        rows = self.manifest["files"]
        directories = ("m",) if self.mod_inputs else ()
        before = _inventory(inputs, rows, directories=directories)
        for row in rows:
            actual = run_manifest._read_file(_path(inputs, row["path"]), maximum=row["size"], private=True)
            if any(actual[key] != row[key] for key in ("size", "sha256", "sha512")):
                raise _error("содержимое ревизии изменилось.")
        if _inventory(inputs, rows, directories=directories) != before:
            raise _error("состав ревизии изменился во время проверки.")
        if self._config_plan is not None:
            from . import execution_config_output
            execution_config_output.verify_prepared(
                self.directory, expected_sha256=self.manifest["configurationInputs"]["outputDescriptorSha256"])
        if self._world_plan is not None:
            self._world_plan.verify()
        if self._selected_config_plan is not None:
            self._selected_config_plan.verify()
        if self._join_plan is not None:
            self._join_plan.verify()
        if self._appearance_plan is not None:
            self._appearance_plan.verify()
        lifecycle.check()


def prepare(directory, cache, command_builder, *, runtime, classpath_separator=None, environment=None,
            managed_java=False, mod_capture=None, observe_world=False, join_context=None, join_required=True,
            appearance_context=None, appearance_required=False):
    """Freeze metadata first, then bind private copies to the command it builds.

    directory belongs to execution_lifecycle and may contain its owner.json.
    Only this function's new inputs/ and revision.json are rolled back on an
    error. After success the caller owns retention, including all spawn races.
    """
    lifecycle.check()
    if type(managed_java) is not bool:
        raise ValueError("Некорректный выбор управляемой Java.")
    if type(observe_world) is not bool:
        raise ValueError("Некорректный выбор наблюдения локального мира.")
    if type(join_required) is not bool:
        raise ValueError("Некорректный выбор обязательного входа в мир.")
    if type(appearance_required) is not bool:
        raise ValueError("Некорректный выбор внешности игрового окна.")
    if appearance_required and appearance_context is None:
        raise ValueError("Не задана внешность отдельного игрового запуска.")
    if mod_capture is not None and not callable(mod_capture):
        raise ValueError("Некорректный источник снимка модов.")
    if join_context is not None:
        from . import execution_join_route
        join_context = execution_join_route.validate_context(join_context)
    if appearance_context is not None:
        from . import execution_appearance_route
        appearance_context = execution_appearance_route.validate_context(appearance_context)
        if join_context is None:
            raise ValueError("Внешность комнаты требует подтверждённого игрового адаптера.")
    runtime = _runtime(runtime)
    environment = os.environ if environment is None else environment
    if not isinstance(environment, Mapping):
        raise ValueError("Некорректное окружение запуска Java.")
    if any(str(key).upper() in _ENVIRONMENT and value for key, value in environment.items()):
        raise UnsupportedExecutionRevision("java-environment")
    if runtime["loader"] == "neoforge":
        from . import execution_neoforge
        execution_neoforge.environment(environment)
    separator = os.pathsep if classpath_separator is None else classpath_separator
    if separator not in {":", ";"} or not callable(command_builder):
        raise ValueError("Некорректный способ построения команды Java.")
    directory, cache = Path(directory).absolute(), Path(cache).absolute()
    owner = _ordinary(directory, directory=True)
    _ordinary(cache, directory=True)
    if directory == cache or directory.is_relative_to(cache) or cache.is_relative_to(directory):
        raise _error("папка ревизии должна быть отделена от общего кэша.")
    inputs, record = directory / INPUTS, directory / MANIFEST
    if os.path.lexists(inputs) or os.path.lexists(record):
        raise _error("папка ревизии уже содержит подготовленные входы.")
    _windows_path(inputs, directory=True)
    _windows_file(record)
    inputs.mkdir()
    owned = _ordinary(inputs, directory=True)
    record_identity = None
    join_plan = None
    appearance_plan = None
    try:
        rows, main_class, client = _metadata(cache, inputs, runtime)
        initial_rows = list(rows)
        before = _inventory(inputs, initial_rows)
        command = command_builder(inputs)
        lifecycle.check()
        if _inventory(inputs, initial_rows) != before:
            raise _error("построитель команды изменил сохранённые метаданные.")
        extra, coverage = {}, dict(_COVERAGE)
        if runtime["loader"] == "neoforge":
            command, selections, classpath, logging, extra, selected_coverage = execution_neoforge.plan(
                command, inputs, cache, main_class, client, separator)
            coverage.update(selected_coverage)
        else:
            command, sources, logging_source, slots = _command(command, inputs, cache, main_class, client, separator)
            classpath = [f"c/{index:04d}.jar" for index in range(len(sources))]
            selections = [(name, private, "client" if name == client else "library")
                          for name, private in zip(sources, classpath)]
            logging = "log.xml" if logging_source is not None else None
            if logging is not None:
                selections.append((logging_source, logging, "logging-config"))
            command = list(command)
            cp_index, legacy_index, logging_index = slots
            command[cp_index] = separator.join(str(inputs / name) for name in classpath)
            if legacy_index is not None:
                command[legacy_index] = _LEGACY_CP + command[cp_index]
            if logging_index is not None:
                command[logging_index] = _LOGGING + str(inputs / logging)
            command = tuple(command)
        java_plan = None
        if managed_java:
            from . import execution_java
            # Loader adapters must inspect the original executable first. A
            # private executable is introduced only after their argv checks.
            java_plan = execution_java.plan(cache, inputs, command, runtime, managed_java=True,
                                             environment=environment)
            if java_plan is not None:
                selections = [*selections, *java_plan.selections]
                command = java_plan.command
                coverage["java"] = "independent-managed-image"
                extra["javaRuntime"] = java_plan.manifest
        run_manifest._validate_paths([row["sourcePath"] for row in rows] + [source for source, _, _ in selections])
        run_manifest._validate_paths([row["path"] for row in rows] + [name for _, name, _ in selections])
        _windows_command(command)
        if len(rows) + len(selections) > MAX_FILES:
            raise _error("слишком много файлов.")
        total = sum(row["size"] for row in rows)
        sizes = []
        for source, name, kind in selections:
            _windows_file(cache / source)
            _windows_file(inputs / name)
            info = _ordinary(_path(cache, source))
            maximum = MAX_METADATA if kind == "logging-config" else MAX_FILE
            if info.st_size > maximum:
                raise _error("файл превышает допустимый размер.")
            sizes.append(info.st_size)
        if total + sum(sizes) > MAX_TOTAL:
            raise _error("общий размер файлов превышает лимит.")
        if sum(sizes) + 64 * 1024 > shutil.disk_usage(directory).free:
            raise _error("недостаточно места для отдельной копии библиотек.")
        if java_plan is not None:
            java_plan.recheck_source()
        for (source, name, kind), size in zip(selections, sizes):
            options = {}
            if runtime["loader"] == "neoforge" and source in execution_neoforge.INDEX_EXCEPTIONS:
                options["index_exception"] = execution_neoforge.INDEX_EXCEPTIONS[source]
            row = _copy(cache, inputs, source, name, kind, min(size, MAX_TOTAL - total), **options)
            if java_plan is not None and kind == "java-runtime":
                java_plan.validate_copied(row)
            rows.append(row)
            total += row["size"]
        if java_plan is not None:
            java_plan.recheck_source()
        mod_plan = config_plan = world_plan = datapack_plan = selected_config_plan = script_plan = None
        if mod_capture is not None and java_plan is not None:
            from . import execution_mod_route, execution_mods
            if (execution_mod_route.eligible(runtime, inputs, command, rows)
                    and execution_mods.policy_for_libraries(rows, inputs)):
                # Preserve the earlier classpath freeze. Capture selects this
                # run's mod generation only after its libraries are retained.
                capability = mod_capture()
                mod_plan = execution_mods.plan(capability, runtime=runtime, inputs=inputs,
                                               runtime_image=True)
                if mod_plan is not None:
                    route = execution_mod_route.plan(inputs, command, rows, instance=capability.instance)
                    if len(rows) + mod_plan.file_count + 2 > MAX_FILES:
                        raise _error("слишком много файлов.")
                    if total + mod_plan.byte_count + route.byte_count > MAX_TOTAL:
                        raise _error("общий размер файлов превышает лимит.")
                    if mod_plan.byte_count + route.byte_count + 64 * 1024 > shutil.disk_usage(directory).free:
                        raise _error("недостаточно места для отдельной копии модов.")
                    _windows_path(inputs / "m", directory=True)
                    for name in (*mod_plan.paths, execution_mod_route.AGENT, execution_mod_route.CONFIG):
                        _windows_file(inputs / name)
                    _windows_file(directory / execution_mod_route.RECEIPT)
                    _windows_command(route.command)
                    rows.extend(mod_plan.copy())
                    rows.extend(route.copy())
                    command = route.command
                    coverage["mods"] = "independent-neoforge-folder"
                    extra["modInputs"] = {**mod_plan.manifest, **route.manifest}
                    from . import execution_datapack_route
                    datapack_plan = execution_datapack_route.plan(capability, inputs, command, rows)
                    if datapack_plan is not None:
                        if (len(rows) + datapack_plan.file_count > MAX_FILES
                                or sum(row["size"] for row in rows) + datapack_plan.byte_count > MAX_TOTAL):
                            raise _error("выбранные ZIP Paxi превышают лимит ревизии.")
                        if datapack_plan.byte_count + 64 * 1024 > shutil.disk_usage(directory).free:
                            raise _error("недостаточно места для отдельных ZIP Paxi.")
                        _windows_command(datapack_plan.command)
                        rows.extend(datapack_plan.copy())
                        command = datapack_plan.command
                        extra["datapackInputs"] = datapack_plan.manifest
                    from . import execution_config_route
                    config_plan = execution_config_route.plan(capability, inputs, command, rows)
                    if config_plan is not None:
                        if (len(rows) + 3 > MAX_FILES or sum(row["size"] for row in rows)
                                + config_plan.byte_count > MAX_TOTAL):
                            raise _error("общие настройки превышают лимит ревизии.")
                        if config_plan.byte_count + 128 * 1024 > shutil.disk_usage(directory).free:
                            raise _error("недостаточно места для отдельных общих настроек.")
                        for name in (execution_config_route.AGENT, execution_config_route.CONFIG,
                                     "q/neoforge-common.toml"):
                            _windows_file(inputs / name)
                        _windows_file(directory / execution_config_route.WORK)
                        _windows_file(directory / execution_config_route.RECEIPT)
                        _windows_file(directory / "config-output.json")
                        _windows_command(config_plan.command)
                        config_rows, output_hash = config_plan.copy()
                        rows.extend(config_rows)
                        command = config_plan.command
                        coverage["initialConfigs"] = "projected-neoforge-common-values"
                        extra["configurationInputs"] = {**config_plan.manifest,
                                                         "outputDescriptorSha256": output_hash}
                    if observe_world:
                        from . import execution_script_policy, execution_script_route
                        script_assessment = execution_script_policy.assess(capability, inputs, rows)
                        extra["selectedScriptPolicy"] = script_assessment.public
                        from . import execution_world_route
                        world_plan = execution_world_route.plan(capability, inputs, command, rows)
                        if world_plan is not None:
                            if (len(rows) + world_plan.file_count > MAX_FILES or sum(row["size"] for row in rows)
                                    + world_plan.byte_count > MAX_TOTAL):
                                raise _error("наблюдатель мира превышает лимит ревизии.")
                            if world_plan.byte_count + 64 * 1024 > shutil.disk_usage(directory).free:
                                raise _error("недостаточно места для наблюдателя мира.")
                            for name in (execution_world_route.AGENT, execution_world_route.CONFIG,
                                         *((execution_world_route.SOURCES,) if world_plan.manifest["policy"] == execution_world_route.EFFECTIVE_POLICY else ())):
                                _windows_file(inputs / name)
                            _windows_command(world_plan.command)
                            rows.extend(world_plan.copy())
                            command = world_plan.command
                            extra["worldObservation"] = world_plan.manifest
                        script_plan = execution_script_route.plan(capability, inputs, command, rows,
                                                                  assessment=script_assessment)
                        if script_plan is not None:
                            if (len(rows) + script_plan.file_count > MAX_FILES or sum(row["size"] for row in rows)
                                    + script_plan.byte_count > MAX_TOTAL):
                                raise _error("выбранные скрипты превышают лимит ревизии.")
                            if script_plan.byte_count + 64 * 1024 > shutil.disk_usage(directory).free:
                                raise _error("недостаточно места для отдельных скриптов.")
                            _windows_command(script_plan.command)
                            rows.extend(script_plan.copy())
                            command = script_plan.command
                            extra["selectedScriptInputs"] = script_plan.manifest
                        from . import execution_selected_config_route
                        selected_config_plan = execution_selected_config_route.plan(
                            capability, inputs, command, rows, common_active=config_plan is not None,
                            datapack_inputs=extra.get("datapackInputs"))
                        if selected_config_plan is not None:
                            if (len(rows) + selected_config_plan.file_count > MAX_FILES or sum(row["size"] for row in rows)
                                    + selected_config_plan.byte_count > MAX_TOTAL):
                                raise _error("выбранные настройки превышают лимит ревизии.")
                            if selected_config_plan.byte_count + 64 * 1024 > shutil.disk_usage(directory).free:
                                raise _error("недостаточно места для отдельных выбранных настроек.")
                            _windows_command(selected_config_plan.command)
                            rows.extend(selected_config_plan.copy())
                            command = selected_config_plan.command
                            extra["selectedConfigurationInputs"] = selected_config_plan.manifest
        if join_context is not None:
            if world_plan is None or mod_plan is None:
                if join_required:
                    raise _error("этот запуск не поддерживает вход в выбранный мир.")
            else:
                # Ordinary host Play may opt in only where the existing frozen
                # recipe is supported. A requested guest join remains strict;
                # corruption and I/O errors never take an optional fallback.
                join_plan = execution_join_route.plan(capability, inputs, command, rows,
                    context=join_context, world_info=extra["worldObservation"])
                if (len(rows) + join_plan.file_count > MAX_FILES or sum(row["size"] for row in rows)
                        + join_plan.byte_count > MAX_TOTAL):
                    raise _error("адаптер входа в мир превышает лимит ревизии.")
                if join_plan.byte_count + 64 * 1024 > shutil.disk_usage(directory).free:
                    raise _error("недостаточно места для адаптера входа в мир.")
                _windows_command(join_plan.command)
                rows.extend(join_plan.copy())
                command = join_plan.command
                extra["worldJoin"] = join_plan.manifest
        if appearance_context is not None:
            if join_plan is not None:
                appearance_plan = execution_appearance_route.plan(capability, inputs, command, rows,
                    context=appearance_context, join_info=extra["worldJoin"])
                if appearance_plan is not None:
                    if (len(rows) + appearance_plan.file_count > MAX_FILES or sum(row["size"] for row in rows)
                            + appearance_plan.byte_count > MAX_TOTAL):
                        raise _error("внешность игрового окна превышает лимит ревизии.")
                    if appearance_plan.byte_count + 64 * 1024 > shutil.disk_usage(directory).free:
                        raise _error("недостаточно места для внешности игрового окна.")
                    rows.extend(appearance_plan.copy())
                    extra["roomAppearance"] = appearance_plan.manifest
            if appearance_plan is None and appearance_required:
                raise _error("этот запуск не поддерживает внешность участников комнаты.")
        run_manifest._validate_paths([row["path"] for row in rows])
        scope = "independent-classpath-and-java" if java_plan is not None else "independent-classpath"
        if mod_plan is not None:
            scope = "independent-classpath-java-and-mods"
        manifest = {"format": FORMAT, "scope": scope, "runtime": runtime,
                    "shareable": False, "compatibility": "unconfirmed", "coverage": coverage,
                    "mainClass": main_class, "classpath": classpath, "logging": logging,
                    "files": sorted(rows, key=lambda row: row["path"]), **extra}
        raw = _canonical(manifest)
        if len(raw) > MAX_MANIFEST:
            raise _error("описание превышает допустимый размер.")
        record_identity = _write(record, raw)
        _ordinary(record, private=True)
        result = PreparedRevision(directory, command, hashlib.sha256(raw).hexdigest(), raw,
                                  (owner.st_dev, owner.st_ino), (owned.st_dev, owned.st_ino),
                                  mod_plan, config_plan, world_plan, datapack_plan,
                                  selected_config_plan, script_plan, join_plan, appearance_plan)
        result.verify()
        return result
    except BaseException:
        # Never touch lifecycle's owner journal or a replaced directory. No
        # destructor/context-exit cleanup exists after a successful preparation.
        if appearance_plan is not None:
            appearance_plan.abort()
        if join_plan is not None:
            join_plan.abort()
        try:
            if os.path.samestat(owner, _ordinary(directory, directory=True)):
                if record_identity is not None and os.path.samestat(record_identity, record.lstat()):
                    record.unlink()
                if os.path.samestat(owned, _ordinary(inputs, directory=True)):
                    shutil.rmtree(inputs)
        except (OSError, ValueError):
            pass
        raise
