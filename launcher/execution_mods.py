"""Pin one reviewed NeoForge mod selection inside its process-owned revision.

The capture is a local capability for this run and actual instance, not a
snapshot identifier supplied by a frontend. Configs, worlds and gameDirectory
retain their existing owners. Discovery is enabled only by the separately
verified early-loader adapter; copying these files alone grants no such claim.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import zipfile
import zlib

from . import execution_neoforge, lifecycle, modfiles, run_manifest, sessions


FORMAT = "BlockHarborPinnedMods/1"
POLICY = "neoforge-top-level-jars-v1"
DIRECTORY = "m"
_ID = re.compile(r"[a-f0-9]{32}\Z")
_COVERAGE = {"mods": "top-level-archives", "configs": "explicit", "scripts": "explicit",
             "runtime": "identity-only", "world": "not-captured", "complete": False, "issues": []}
_DISCOVERY_SERVICES = frozenset({
    "net.neoforged.neoforgespi.locating.IModFileCandidateLocator",
    "net.neoforged.neoforgespi.locating.IModFileReader",
    "net.neoforged.neoforgespi.locating.IDependencyLocator",
    "cpw.mods.modlauncher.serviceapi.ITransformerDiscoveryService",
})
_BOOTSTRAP_SERVICES = frozenset({
    "java.util.function.Consumer",
    "cpw.mods.modlauncher.api.ILaunchHandlerService",
    "cpw.mods.modlauncher.serviceapi.ILaunchPluginService",
})
_SERVICE_PREFIX = "META-INF/services/"
_MAX_ENTRIES = 32768
_MAX_DIRECTORY = 16 * 1024**2
LIBRARY_CATALOG = Path(__file__).with_name("execution_mod_libraries.json")
LIBRARY_FORMAT = "BlockHarborExecutionModLibraries/1"
LIBRARY_CATALOG_SHA256 = "d15baf8e954db738eff1e78643d5ad1f68daf9f538b60dffd8fd4b97184ec46c"


def _error(message):
    return ValueError("Отдельные моды запуска: " + message)


def _identifiers(run_id, profile_id, slot):
    if (not isinstance(run_id, str) or not _ID.fullmatch(run_id)
            or not isinstance(profile_id, str) or not _ID.fullmatch(profile_id)
            or type(slot) is not int or not 0 <= slot < sessions.MAX_RUNS):
        raise _error("не удалось подтвердить игровой запуск.")


def _identity(info):
    return info.st_dev, info.st_ino


def _open(path, expected, *, private):
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    stream = os.fdopen(os.open(path, flags), "rb")
    try:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or private and opened.st_nlink != 1
                or run_manifest._stamp(opened, cross_api=True) != run_manifest._stamp(expected, cross_api=True)):
            raise _error("файл изменился во время открытия.")
        return stream
    except BaseException:
        stream.close()
        raise


def _source_stamp(path, info):
    # Query a bounded USN token when available. Unlike file_stamp(), this has
    # no hashing fallback: the final lifecycle guard must stay short. A full
    # content recheck is performed immediately before entering that guard.
    token = None
    if run_manifest._WINDOWS:
        with _open(path, info, private=False) as stream:
            token = run_manifest._change_token(stream)
    after = run_manifest._ordinary(path)
    if run_manifest._stamp(info) != run_manifest._stamp(after):
        raise _error("исходный мод изменился при проверке.")
    return run_manifest._stamp(after), after.st_nlink, token


@dataclass(frozen=True)
class SelectedMods:
    """One in-memory, current-run selection; never serialize this capability."""

    run_id: str
    profile_id: str
    slot: int
    snapshot_id: str
    _root: Path = field(repr=False)
    _root_identity: tuple = field(repr=False)
    _captured: run_manifest.CapturedManifest = field(repr=False)
    _raw: bytes = field(repr=False)
    _checked: tuple | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def manifest(self):
        return json.loads(self._raw)

    @property
    def instance(self):
        return self._captured._instance

    def require_binding(self, *, run_id, profile_id, slot, instance, runtime):
        _identifiers(run_id, profile_id, slot)
        if ((run_id, profile_id, slot) != (self.run_id, self.profile_id, self.slot)
                or Path(instance).absolute() != self._captured._instance
                or run_manifest._runtime(runtime) != self.manifest["runtime"]):
            raise _error("снимок относится к другому игровому запуску.")
        if _identity(run_manifest._ordinary(self._root, directory=True)) != self._root_identity:
            raise _error("папка данных была заменена.")
        if (self._captured.snapshot_id != self.snapshot_id or self._captured._raw != self._raw
                or hashlib.sha256(self._raw).hexdigest() != self.snapshot_id):
            raise _error("описание выбранных модов изменилось.")

    def _inventory(self):
        lifecycle.check()
        captured = self._captured
        self.require_binding(run_id=self.run_id, profile_id=self.profile_id, slot=self.slot,
                             instance=captured._instance, runtime=self.manifest["runtime"])
        info = run_manifest._ordinary(captured._instance, directory=True)
        if _identity(info) != captured._instance_identity:
            raise _error("папка запуска была заменена.")
        from . import run_shared_inputs
        run_shared_inputs.check_parents(captured._shared_parents)
        directory = run_manifest._ordinary(captured._instance / "mods", directory=True, missing=True)
        rows, issues = run_manifest._collect(captured._instance, captured._shared_paths,
                                             datapack_paths=captured._datapack_paths)
        stamps = tuple((name, _source_stamp(path, before)) for name, path, before in rows)
        if captured._configuration is not None:
            stamps += (("config/neoforge-common.toml", captured._configuration.inventory()),)
        after = run_manifest._ordinary(captured._instance / "mods", directory=True, missing=True)
        before_stamp = None if directory is None else run_manifest._stamp(directory)
        after_stamp = None if after is None else run_manifest._stamp(after)
        if before_stamp != after_stamp:
            raise _error("папка модов изменилась при проверке.")
        run_shared_inputs.check_parents(captured._shared_parents)
        return after_stamp, tuple(issues), stamps

    def recheck(self):
        """Fully rehash originals outside the short spawn/cancellation guard."""
        object.__setattr__(self, "_checked", None)
        before = self._inventory()
        self._captured.recheck()
        after = self._inventory()
        if before != after:
            raise _error("исходные моды изменились во время проверки.")
        object.__setattr__(self, "_checked", after)

    def check_unchanged(self):
        """Reject changed membership/identities/stamps without hashing gigabytes.

        This closes launcher-owned mutation windows, not arbitrary concurrent
        writes by the same user. The independent private copies remain the JVM
        inputs even if an external writer changes the instance after the check.
        """
        if self._checked is None or self._inventory() != self._checked:
            raise _error("исходные моды изменились после проверки.")


def select(root, captured, *, run_id, profile_id, slot, instance, runtime):
    """Mint a strict capability from a successful capture of this actual slot."""
    lifecycle.check()
    _identifiers(run_id, profile_id, slot)
    if not isinstance(captured, run_manifest.CapturedManifest):
        raise _error("не удалось сохранить обязательный снимок модов.")
    root, instance = Path(root).absolute(), Path(instance).absolute()
    root_info = run_manifest._ordinary(root, directory=True)
    value = run_manifest.validate_manifest(captured.manifest)
    raw = run_manifest._canonical(value)
    if captured._raw != raw or captured.snapshot_id != hashlib.sha256(raw).hexdigest():
        raise _error("не удалось подтвердить описание выбранных модов.")
    result = SelectedMods(run_id, profile_id, slot, captured.snapshot_id, root,
                          _identity(root_info), captured, raw)
    result.require_binding(run_id=run_id, profile_id=profile_id, slot=slot, instance=instance, runtime=runtime)
    result.recheck()
    return result


def _archive_policy(archive, *, class_path=False, allow_discovery=False):
    names = set()
    for entry in archive.infolist():
        lifecycle.check()
        name = entry.filename
        if name in names:
            return False
        names.add(name)
        if (entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or entry.orig_filename != name or any(ord(char) < 32 for char in name)
                or "\\" in name or any(part in ("", ".", "..") for part in name.rstrip("/").split("/"))):
            return False
        # Named modules can provide the same discovery SPI without a text
        # descriptor, including versioned module-info in a multi-release JAR.
        if (not allow_discovery and (name == "module-info.class"
                or name.startswith("META-INF/versions/") and name.endswith("/module-info.class"))):
            return False
        blocked = _DISCOVERY_SERVICES | (_BOOTSTRAP_SERVICES if class_path else frozenset())
        if not allow_discovery and name.startswith(_SERVICE_PREFIX) and name[len(_SERVICE_PREFIX):] in blocked:
            return False
    return True


def _supported_archive(path, row, *, class_path=False, allow_discovery=False):
    """Inspect bounded metadata and hash the same checked CAS/private handle."""
    before = run_manifest._ordinary(path, private=True)
    if before.st_size != row["size"]:
        raise _error("размер сохранённого мода изменился.")
    with _open(path, before, private=True) as stream:
        opened = os.fstat(stream.fileno())
        token = run_manifest._change_token(stream)
        hashes = run_manifest._hash_stream(stream, row["size"], row["size"])
        if any(hashes[key] != row[key] for key in ("size", "sha256", "sha512")):
            raise _error("контрольная сумма сохранённого мода не совпадает.")
        stream.seek(0)
        try:
            with modfiles.metadata_zip(stream, max_entries=180_000 if class_path else _MAX_ENTRIES,
                                       max_directory_size=64 * 1024**2 if class_path else _MAX_DIRECTORY,
                                       allow_zip64=class_path) as archive:
                supported = _archive_policy(archive, class_path=class_path, allow_discovery=allow_discovery)
        except lifecycle.OperationCancelled:
            raise
        except (zipfile.BadZipFile, ValueError, RuntimeError, zlib.error):
            supported = False
        if run_manifest._WINDOWS:
            if token is None:
                stream.seek(0)
                if run_manifest._hash_stream(stream, row["size"], row["size"]) != hashes:
                    raise _error("сохранённый мод изменился при проверке архива.")
            elif run_manifest._change_token(stream) != token:
                raise _error("сохранённый мод изменился при проверке архива.")
        closed = os.fstat(stream.fileno())
    after = run_manifest._ordinary(path, private=True)
    if (run_manifest._stamp(opened) != run_manifest._stamp(closed)
            or run_manifest._stamp(before) != run_manifest._stamp(after)):
        raise _error("сохранённый мод был заменён при проверке.")
    lifecycle.check()
    return supported


def _library_allowlist():
    """Only code-owned source+hash exceptions can expose stock named modules."""
    from . import bundled_loaders
    bundle = bundled_loaders.load_manifest()
    if bundle is None:
        raise _error("не найден проверенный список библиотек загрузчика.")
    result = {"libraries/" + row["path"]: (row["size"], row["sha256"])
              for row in bundle["files"] if row["kind"] == "library"}
    output = io.BytesIO()
    hashes = run_manifest._read_file(LIBRARY_CATALOG.absolute(), output=output, maximum=128 * 1024, private=True)
    if hashes["sha256"] != LIBRARY_CATALOG_SHA256:
        raise _error("список штатных модульных библиотек не совпадает с проверенным.")
    from .execution_revision import _json
    value = _json(output.getvalue())
    if (not isinstance(value, dict) or set(value) != {"format", "runtime", "provenance", "files"}
            or value["format"] != LIBRARY_FORMAT or value["runtime"] != dict(execution_neoforge.RUNTIME)
            or not isinstance(value["provenance"], dict) or not value["provenance"]
            or not isinstance(value["files"], list) or len(value["files"]) > 256):
        raise _error("список штатных модульных библиотек повреждён.")
    seen = set()
    for row in value["files"]:
        if (not isinstance(row, dict) or set(row) != {"path", "size", "sha1", "sha256"}
                or not isinstance(row["path"], str) or not row["path"].startswith("libraries/")
                or not row["path"].endswith(".jar") or row["path"] in seen
                or type(row["size"]) is not int or not 0 < row["size"] <= run_manifest.MAX_FILE
                or not isinstance(row["sha1"], str) or not re.fullmatch(r"[0-9a-f]{40}", row["sha1"])
                or not isinstance(row["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])):
            raise _error("неверная запись штатной модульной библиотеки.")
        run_manifest._path(row["path"])
        seen.add(row["path"])
        identity = row["size"], row["sha256"]
        if row["path"] in result and result[row["path"]] != identity:
            raise _error("штатной библиотеке приписаны разные контрольные суммы.")
        result[row["path"]] = identity
    run_manifest._validate_paths(seen)
    return result


def policy_for_libraries(rows, inputs):
    """Close stock discovery routes before selecting mandatory mod capture.

    Bootstrap places ordinary classpath JARs in its service-searchable layer.
    Checking only mods/ would miss an added classpath locator. Stock named
    modules/providers require a matching reviewed source path and hash; an
    unknown ordinary JAR must pass the restricted discovery policy. The client
    alias is ignored by the exact Bootstrap ignoreList and is not a provider.
    """
    lifecycle.check()
    inputs = Path(inputs).absolute()
    run_manifest._ordinary(inputs, directory=True)
    allowed = _library_allowlist()
    from .execution_revision import _path
    for row in rows:
        lifecycle.check()
        if row["kind"] != "library":
            continue
        trusted = allowed.get(row["sourcePath"]) == (row["size"], row["sha256"])
        if not _supported_archive(_path(inputs, row["path"]), row, class_path=True, allow_discovery=trusted):
            return False
    lifecycle.check()
    return True


@dataclass(frozen=True)
class ModPlan:
    selected: SelectedMods = field(repr=False)
    inputs: Path = field(repr=False)
    _inputs_identity: tuple = field(repr=False)
    _raw: bytes = field(repr=False)

    @property
    def entries(self):
        return json.loads(self._raw)

    @property
    def paths(self):
        return tuple(DIRECTORY + "/" + row["path"].split("/")[1] for row in self.entries)

    @property
    def file_count(self):
        return len(self.entries)

    @property
    def byte_count(self):
        return sum(row["size"] for row in self.entries)

    @property
    def manifest(self):
        return {"format": FORMAT, "policy": POLICY, "snapshotId": self.selected.snapshot_id,
                "directory": DIRECTORY, "files": list(self.paths)}

    def recheck(self):
        self.selected.recheck()

    def check_unchanged(self):
        self.selected.check_unchanged()

    def copy(self):
        """Create only this plan's new independent files; never adopt old ones."""
        lifecycle.check()
        self.selected.check_unchanged()
        if _identity(run_manifest._ordinary(self.inputs, directory=True)) != self._inputs_identity:
            raise _error("папка ревизии была заменена.")
        target = self.inputs / DIRECTORY
        target.mkdir()
        owned = run_manifest._ordinary(target, directory=True)
        try:
            rows = []
            for entry, name in zip(self.entries, self.paths):
                lifecycle.check()
                destination = self.inputs / name
                run_manifest.copy_verified_object(self.selected._root, entry, destination)
                if not _supported_archive(destination, entry):
                    raise _error("состав архива изменил поддерживаемый способ загрузки.")
                rows.append({"path": name, "sourcePath": entry["path"], "kind": "mod",
                             **{key: entry[key] for key in ("size", "sha256", "sha512")}})
            if _identity(run_manifest._ordinary(self.inputs, directory=True)) != self._inputs_identity:
                raise _error("папка ревизии была заменена.")
            if not os.path.samestat(owned, run_manifest._ordinary(target, directory=True)):
                raise _error("папка отдельных модов была заменена.")
            lifecycle.check()
            return rows
        except BaseException:
            try:
                if (_identity(run_manifest._ordinary(self.inputs, directory=True)) == self._inputs_identity
                        and os.path.samestat(owned, run_manifest._ordinary(target, directory=True))):
                    shutil.rmtree(target)
            except (OSError, ValueError):
                pass
            raise


def plan(capability, *, runtime, inputs, runtime_image=True):
    """Return a supported plan or None before writing any mod inputs.

    A corrupt/missing selected capture or CAS is an error, not an optional
    fallback. Unsupported discovery policies return None without a mod claim.
    """
    lifecycle.check()
    if type(runtime_image) is not bool:
        raise _error("некорректная область управляемой Java.")
    if not runtime_image or not execution_neoforge.supports_runtime(runtime):
        return None
    if not isinstance(capability, SelectedMods):
        raise _error("не подтверждён обязательный снимок модов.")
    inputs = Path(inputs).absolute()
    info = run_manifest._ordinary(inputs, directory=True)
    from . import execution_lifecycle
    binding = execution_lifecycle._binding(inputs.parent.name)
    if (inputs.name != "inputs" or inputs.parent.parent != capability._root / execution_lifecycle.DIRECTORY
            or binding != {"runId": capability.run_id, "profile": capability.profile_id, "slot": capability.slot}):
        raise _error("папка ревизии относится к другому игровому запуску.")
    capability.require_binding(run_id=binding["runId"], profile_id=binding["profile"], slot=binding["slot"],
                               instance=capability._captured._instance, runtime=runtime)
    capability.check_unchanged()
    manifest = capability.manifest
    entries = manifest["files"]
    if manifest["policy"] != run_manifest.POLICY or manifest["coverage"] != _COVERAGE:
        from . import execution_configs, run_shared_inputs
        selection = capability._captured._configuration
        projected = execution_configs.projected_manifest(manifest)
        if (not (projected or run_shared_inputs.known_manifest(manifest)) or manifest["coverage"]["issues"]):
            return None
        if projected:
            if not isinstance(selection, execution_configs.SelectedConfig) or selection.entry not in entries:
                return None
            if execution_configs.verify_object(capability._root, selection.entry) != selection.data:
                raise _error("изменились выбранные общие настройки.")
        elif selection is not None:
            return None
        entries = [row for row in entries if row["kind"] == "mod"]
    if any(row["kind"] != "mod" or len(row["path"].split("/")) != 2
           or not row["path"].lower().endswith(".jar") for row in entries):
        return None
    objects = run_manifest._object_directory(capability._root)
    for entry in entries:
        lifecycle.check()
        if not _supported_archive(objects / entry["sha256"], entry):
            return None
    capability.check_unchanged()
    return ModPlan(capability, inputs, _identity(info), run_manifest._canonical(entries))
