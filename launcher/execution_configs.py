"""Reviewed initial values for the exact NeoForge 21.1.267 COMMON consumer.

Only five public scalar settings enter CAS. Source comments and unrelated
personal settings never do. The retained seed describes initial values;
FML's working configuration can subsequently change through its normal API.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import io
import re
from pathlib import Path
import tomllib

from . import execution_neoforge, lifecycle, run_manifest


POLICY = "neoforge-common-initial-v1"
SNAPSHOT_POLICY = "explicit-inputs-neoforge-common-v1"
CONFIG_SCOPE = "projected-neoforge-common-v1"
CONFIG_PATH = "config/neoforge-common.toml"
SEED_PATH = "q/neoforge-common.toml"
MAX_SOURCE_BYTES = 65536
MAX_PROJECTED_BYTES = 4096
ENUMS = frozenset(("SILENCED", "DEV_SHORT", "DEV_VERBOSE", "PROD_SHORT", "PROD_VERBOSE"))
KEYS = (
    "attributeAdvancedTooltipDebugInfo",
    "logLegacyTagWarnings",
    "logUntranslatedItemTagWarnings",
    "maxAdhocChannelLimit",
    "splitPacketMaxSizeLimitMb",
)
_ENUM_KEYS = frozenset(KEYS[1:3])
_INTEGER_RANGES = {"maxAdhocChannelLimit": (1024, 16384), "splitPacketMaxSizeLimitMb": (1, 2048)}
_ASSIGNMENT = re.compile(
    r"^(?P<prefix>[ \t]*(?P<key>[A-Za-z][A-Za-z0-9]*)[ \t]*=[ \t]*)"
    r"(?P<value>true|false|[+-]?[0-9][0-9_]*|\"[A-Za-z_]+\"|'[A-Za-z_]+')"
    r"(?P<suffix>[ \t]*(?:#[^\r\n]*)?)(?P<end>\r?\n)?$"
)


def _error():
    # Never include configuration values, arbitrary keys or local paths.
    return ValueError("Общие настройки NeoForge не соответствуют проверенной схеме.")


def _values(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_SOURCE_BYTES:
        raise _error()
    try:
        value = tomllib.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError) as error:
        raise _error() from error
    if not isinstance(value, dict) or set(value) != set(KEYS):
        raise _error()
    result = {}
    for key in KEYS:
        item = value[key]
        if key in _ENUM_KEYS:
            if (not isinstance(item, str) or not item.isascii()
                    or item.upper() not in ENUMS):
                raise _error()
            item = item.upper()
        elif key in _INTEGER_RANGES:
            low, high = _INTEGER_RANGES[key]
            if type(item) is not int or not low <= item <= high:
                raise _error()
        elif type(item) is not bool:
            raise _error()
        result[key] = item
    return result


def _literal(value):
    if type(value) is bool:
        return "true" if value else "false"
    if isinstance(value, str):
        return '"' + value + '"'
    return str(value)


def project(data):
    """Return canonical safe values, excluding every source comment."""
    values = _values(data)
    return "".join(key + " = " + _literal(values[key]) + "\n" for key in KEYS).encode("ascii")


def merge_projection(source_bytes, projection_bytes):
    """Update reviewed value tokens while preserving original notes/layout.

    This intentionally supports the ordinary single-line NightConfig format.
    Unknown keys, tables, alternate expressions and ambiguous assignments are
    unsupported; callers keep the old file and the retained working result.
    """
    before, after = _values(source_bytes), _values(projection_bytes)
    if project(projection_bytes) != projection_bytes or len(projection_bytes) > MAX_PROJECTED_BYTES:
        raise _error()
    lines, seen = [], set()
    for line in source_bytes.decode("utf-8").splitlines(keepends=True):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            lines.append(line)
            continue
        match = _ASSIGNMENT.fullmatch(line)
        if match is None or match["key"] not in before or match["key"] in seen:
            raise _error()
        key = match["key"]
        seen.add(key)
        lines.append(line if before[key] == after[key] else
                     match["prefix"] + _literal(after[key]) + match["suffix"] + (match["end"] or ""))
    merged = "".join(lines).encode("utf-8")
    if seen != set(KEYS) or len(merged) > MAX_SOURCE_BYTES or project(merged) != projection_bytes:
        raise _error()
    return merged


def _read_source(instance):
    run_manifest._ordinary(instance, directory=True)
    path = run_manifest._inside(instance, CONFIG_PATH)
    before = run_manifest._ordinary(path)
    if before.st_size > MAX_SOURCE_BYTES or before.st_nlink != 1:
        raise _error()
    output = io.BytesIO()
    hashes = run_manifest._read_file(path, maximum=MAX_SOURCE_BYTES, output=output)
    after = run_manifest._ordinary(path)
    if run_manifest._stamp(before) != run_manifest._stamp(after):
        raise _error()
    return output.getvalue(), after, hashes


@dataclass(frozen=True)
class SelectedConfig:
    instance: Path = field(repr=False)
    runtime: dict = field(repr=False)
    data: bytes = field(repr=False)
    source_bytes: bytes = field(repr=False)
    source_info: object = field(repr=False)
    _instance_identity: tuple = field(repr=False)
    _directory_identity: tuple = field(repr=False)

    @property
    def entry(self):
        return {"path": CONFIG_PATH, "kind": "config", "role": "unknown",
                "size": len(self.data), "sha256": hashlib.sha256(self.data).hexdigest(),
                "sha512": hashlib.sha512(self.data).hexdigest()}

    def require_binding(self, instance, runtime):
        if (Path(instance).absolute() != self.instance or run_manifest._runtime(runtime) != self.runtime
                or project(self.data) != self.data or self.data != project(self.source_bytes)):
            raise _error()
        info = run_manifest._ordinary(self.instance, directory=True)
        parent = run_manifest._ordinary(self.instance / "config", directory=True)
        if ((info.st_dev, info.st_ino) != self._instance_identity
                or (parent.st_dev, parent.st_ino) != self._directory_identity):
            raise _error()

    def inventory(self):
        self.require_binding(self.instance, self.runtime)
        from .execution_mods import _source_stamp
        path = run_manifest._inside(self.instance, CONFIG_PATH)
        return _source_stamp(path, run_manifest._ordinary(path))

    def recheck(self):
        lifecycle.check()
        self.require_binding(self.instance, self.runtime)
        current, info, _ = _read_source(self.instance)
        if current != self.source_bytes or run_manifest._stamp(info) != run_manifest._stamp(self.source_info):
            raise _error()
        lifecycle.check()


def select(instance, runtime):
    """Choose a pre-existing known COMMON file; unsupported files stay live."""
    if not execution_neoforge.supports_runtime(runtime):
        return None
    instance = Path(instance).absolute()
    try:
        identity = run_manifest._ordinary(instance, directory=True)
        directory = run_manifest._ordinary(instance / "config", directory=True)
        source, info, _ = _read_source(instance)
        data = project(source)
        merge_projection(source, data)
    except (OSError, ValueError):
        return None
    selected = SelectedConfig(instance, run_manifest._runtime(runtime), data, source, info,
                              (identity.st_dev, identity.st_ino), (directory.st_dev, directory.st_ino))
    selected.recheck()
    return selected


def known_manifest(value):
    """Recognize only this reviewed mixed snapshot, never arbitrary companions."""
    expected = {**run_manifest._COVERAGE, "configs": CONFIG_SCOPE,
                "issues": value["coverage"]["issues"]}
    if (value["policy"] != SNAPSHOT_POLICY or value["coverage"] != expected
            or not execution_neoforge.supports_runtime(value["runtime"])):
        return False
    others = [row for row in value["files"] if row["kind"] != "mod"]
    return (len(others) == 1 and others[0]["path"] == CONFIG_PATH
            and others[0]["kind"] == "config" and others[0]["role"] == "unknown"
            and 0 < others[0]["size"] <= MAX_PROJECTED_BYTES)


def projected_manifest(value):
    """Qualify only the canonical seed within a separately reviewed policy.

    Raw selected companions do not become private configuration consumers.
    The old single-consumer recognizer deliberately remains unchanged.
    """
    if known_manifest(value):
        return True
    from . import run_shared_inputs
    from . import run_datapack_inputs
    return value.get("policy") in {run_shared_inputs.PROJECTED_POLICY,
                                    run_datapack_inputs.PROJECTED_POLICY} and run_shared_inputs.known_manifest(value)


def verify_object(root, entry):
    """Read only an existing verified safe seed from the product CAS."""
    if entry["path"] != CONFIG_PATH or entry["kind"] != "config" or entry["role"] != "unknown":
        raise _error()
    path = run_manifest._object_directory(root) / entry["sha256"]
    output = io.BytesIO()
    hashes = run_manifest._read_file(path, maximum=MAX_PROJECTED_BYTES, output=output, private=True)
    data = output.getvalue()
    if (any(hashes[key] != entry[key] for key in ("size", "sha256", "sha512"))
            or project(data) != data):
        raise _error()
    return data
