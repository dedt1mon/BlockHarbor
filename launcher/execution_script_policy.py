"""Finite selected-script policy, separate from a game's runtime observation.

An extension or a familiar filename is not a consumer identity. Only the exact
retained KubeJS/Rhino pair below can select the reader adapter. A zero selection
does not attest that an installed script engine discovers no other sources.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
import re
import tomllib
import zipfile
import zlib

from . import execution_mods, execution_neoforge, lifecycle, modfiles, run_manifest

POLICY = "kubejs-selected-scripts-v1"
FORMAT = "BlockHarborSelectedScriptPolicy/1"
SCOPES = ("startup", "client", "server")
MAX_FILES = 128
MAX_FILE = 1024 * 1024
MAX_TOTAL = 8 * 1024 * 1024
KUBEJS = {"size": 2295092,
          "sha256": "07d8cb7ac1f7ef81f17ae00bfd84c92c18ac0398e83e64a27d91717969316bc0",
          "sha512": "f8286f9f371d0c1fb2b37e56b1dbb359dcfc5a9064a7384cbf6722450f5b5a77f05f55688d7a338b500a6f49590d51e3d3541664dfc0296e50fe573a34e5a529"}
RHINO = {"size": 882033,
         "sha256": "c79f19d9acea367adc1a8631ffc04c300a6e2b4902994a0111bd283b5e7f19fb",
         "sha512": "83a4f35cce9902b7175700aeccb8519716ff407dff2a936aa0215e162d81421d109c95f82ff88a84ccbe197caee0a4a76ca44d9c8b8ce954162596d7ede18c23"}
ENGINE_IDS = frozenset({"kubejs", "crafttweaker", "groovyscript", "jsmacros", "openloader"})


def scope(path):
    """Return the supported stock folder scope, never infer an installed engine."""
    if not isinstance(path, str):
        return None
    try:
        parts = run_manifest._path(path)
        if run_manifest._kind(path) != "script":
            return None
    except ValueError:
        return None
    if (len(parts) < 3 or len(parts) > 12 or parts[0] != "kubejs"
            or parts[1] not in {name + "_scripts" for name in SCOPES}
            or not path.endswith((".js", ".ts")) or path.endswith(".d.ts")):
        return None
    return parts[1][:-8]


def _provider(rows, inputs, pin):
    matches = [row for row in rows if row.get("kind") == "mod"
               and all(row.get(key) == pin[key] for key in ("size", "sha256", "sha512"))]
    if len(matches) != 1:
        return None
    row = matches[0]
    if (len(row["path"].split("/")) != 2 or not row["path"].startswith("m/")
            or row["sourcePath"] != "mods/" + row["path"][2:]):
        return None
    actual = run_manifest._read_file(run_manifest._inside(inputs, row["path"]),
                                     maximum=pin["size"], private=True)
    if any(actual[key] != pin[key] for key in ("size", "sha256", "sha512")):
        raise ValueError("Сохранённый движок скриптов изменился.")
    return dict(row)


def engine_inventory(inputs, rows):
    """Read bounded retained declarations; hints never grant consumer authority.

    Invalid metadata and known unsupported engines remain explicit. Unknown
    Java code is not classified as a script engine merely because it is a mod.
    This finite inventory is not a universal proof of absence of runtime code.
    """
    engines, failures, plugins = [], 0, 0
    checked, nested_bytes = 0, 0

    def inspect(archive, row, ancestry=(), depth=0):
        nonlocal checked, nested_bytes, plugins
        checked += 1
        if checked > 8192 or depth > 4:
            raise ValueError("Oversized retained script-engine inventory")
        names = archive.namelist()
        if len(set(names)) != len(names):
            raise ValueError("Ambiguous retained script-engine metadata")
        if "kubejs.plugins.txt" in names and (row.get("sha256") != KUBEJS["sha256"] or ancestry):
            plugins += 1
        name = "META-INF/neoforge.mods.toml" if "META-INF/neoforge.mods.toml" in names else "META-INF/mods.toml"
        if name in names:
            raw = modfiles.read_archive_entry(archive, name, 1024 * 1024)
            if raw is None:
                raise ValueError("Missing retained mod declaration")
            value = tomllib.loads(raw.decode("utf-8-sig"))
            declared = value.get("mods")
            if not isinstance(declared, list) or not 1 <= len(declared) <= 128:
                raise ValueError("Invalid retained mod declaration")
            for item in declared:
                if not isinstance(item, dict):
                    raise ValueError("Invalid retained mod declaration")
                identity = item.get("modId")
                version = item.get("version")
                if (not isinstance(identity, str) or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", identity)
                        or not isinstance(version, str) or not 1 <= len(version) <= 160):
                    raise ValueError("Invalid retained mod identity")
                if identity in ENGINE_IDS:
                    engines.append({"id": identity, "version": str(item.get("version", ""))[:160],
                                    "sha256": row["sha256"], "path": row["path"], "nested": bool(ancestry)})
        if "META-INF/jarjar/metadata.json" not in names:
            # An undeclared embedded JAR is outside the stock JarJar locator,
            # but a malformed stock descriptor must not hide an engine.
            return
        metadata = archive.getinfo("META-INF/jarjar/metadata.json")
        if metadata.flag_bits & 1 or not 0 < metadata.file_size <= 65536:
            raise ValueError("Invalid retained JarJar metadata")
        from .execution_revision import _json
        value = _json(archive.read(metadata))
        nested = value.get("jars") if isinstance(value, dict) else None
        if not isinstance(nested, list) or len(nested) > 64:
            raise ValueError("Oversized retained JarJar metadata")
        selected = set()
        for item in nested:
            path = item.get("path") if isinstance(item, dict) else None
            if (not isinstance(path, str) or not path.startswith("META-INF/jarjar/")
                    or not path.endswith(".jar") or path in selected):
                raise ValueError("Invalid retained JarJar member")
            identity, version = item.get("identifier"), item.get("version")
            if (not isinstance(identity, dict) or not isinstance(version, dict)
                    or any(not isinstance(identity.get(key), str) or not 1 <= len(identity[key]) <= 256 for key in ("group", "artifact"))
                    or any(not isinstance(version.get(key), str) or not 1 <= len(version[key]) <= 256 for key in ("range", "artifactVersion"))
                    or "isObfuscated" in item and type(item["isObfuscated"]) is not bool):
                raise ValueError("Invalid retained JarJar identity")
            run_manifest._path(path)
            selected.add(path)
            member = archive.getinfo(path)
            if member.flag_bits & 1 or not 0 < member.file_size <= 16 * 1024**2:
                raise ValueError("Oversized retained JarJar member")
            nested_bytes += member.file_size
            if nested_bytes > 64 * 1024**2:
                raise ValueError("Oversized nested script-engine inventory")
            data = archive.read(member)
            with modfiles.metadata_zip(io.BytesIO(data), max_entries=32768, max_directory_size=16 * 1024**2) as child:
                inspect(child, row, (*ancestry, path), depth + 1)

    for row in rows:
        if row.get("kind") not in {"mod", "library"}:
            continue
        lifecycle.check()
        path = run_manifest._inside(Path(inputs), row["path"])
        try:
            with modfiles.metadata_zip(path, max_entries=180000, max_directory_size=64 * 1024**2,
                                       allow_zip64=row["kind"] == "library") as archive:
                inspect(archive, row)
        except (OSError, ValueError, UnicodeError, KeyError, zipfile.BadZipFile, RuntimeError, zlib.error, RecursionError):
            failures += 1
    return {"engines": engines, "metadataFailures": failures, "additionalPlugins": plugins,
            "checkedArchives": checked, "policy": "retained-stock-engine-declarations-v1",
            "sourceInventoryDigest": inventory_digest(rows)}


def inventory_digest(rows):
    inputs_inventory = [{key: row[key] for key in ("path", "kind", "size", "sha256", "sha512")}
                        for row in rows if row.get("kind") in {"mod", "library"}]
    inputs_inventory.sort(key=lambda row: row["path"])
    return hashlib.sha256(run_manifest._canonical(inputs_inventory)).hexdigest()


@dataclass(frozen=True)
class Assessment:
    entries: tuple
    producer: dict | None
    dependency: dict | None
    inventory: dict
    unsupported_count: int

    @property
    def supported(self):
        return self.producer is not None and self.dependency is not None

    @property
    def selected_count(self):
        return len(self.entries) + self.unsupported_count

    @property
    def public(self):
        # This is preparatory scope, never runtime acceptance or complete.
        unknown = self.unsupported_count + self.inventory["metadataFailures"] + self.inventory["additionalPlugins"]
        unknown += sum(row["id"] != "kubejs" or row["sha256"] != KUBEJS["sha256"] or row["nested"]
                       for row in self.inventory["engines"])
        if self.selected_count and not self.supported:
            unknown += len(self.entries)
        reasons = []
        if self.unsupported_count:
            reasons.append("unsupported-script-path")
        if self.selected_count and not self.supported or any(row["id"] != "kubejs" or row["sha256"] != KUBEJS["sha256"] or row["nested"]
                                                            for row in self.inventory["engines"]):
            reasons.append("unsupported-script-engine")
        if self.inventory["metadataFailures"]:
            reasons.append("script-inventory-unavailable")
        if self.inventory["additionalPlugins"]:
            reasons.append("additional-script-plugin")
        if self.supported:
            reasons.append("script-consumer-unconfirmed")
        absent = (not self.selected_count and not self.inventory["engines"] and not unknown)
        return {"format": FORMAT, "policy": POLICY, "status": "not-required" if absent else "partial", "complete": False,
                "selectedCount": self.selected_count, "routableCount": len(self.entries) if self.supported else 0,
                "engineCount": len(self.inventory["engines"]), "unknownCount": unknown,
                "inventoryPolicy": self.inventory["policy"], "checkedArchives": self.inventory["checkedArchives"],
                "sourceInventoryDigest": self.inventory["sourceInventoryDigest"],
                "reasons": reasons}


def assess(capability, inputs, rows):
    """Qualify only a minted current-run selection and its retained engine bytes."""
    if not isinstance(capability, execution_mods.SelectedMods):
        raise ValueError("Не подтверждён снимок скриптов текущего запуска.")
    manifest = capability.manifest
    capability.require_binding(run_id=capability.run_id, profile_id=capability.profile_id,
                               slot=capability.slot, instance=capability.instance, runtime=manifest["runtime"])
    selected = [row for row in manifest["files"] if row["kind"] == "script"]
    entries = tuple(row for row in selected if scope(row["path"]) is not None
                    and row["size"] <= MAX_FILE)
    if len(entries) > MAX_FILES or sum(row["size"] for row in entries) > MAX_TOTAL:
        entries = ()
    inventory = engine_inventory(inputs, rows)
    producer = dependency = None
    if execution_neoforge.supports_runtime(manifest["runtime"]):
        producer, dependency = _provider(rows, inputs, KUBEJS), _provider(rows, inputs, RHINO)
    capability.check_unchanged()
    return Assessment(entries, producer, dependency, inventory, len(selected) - len(entries))
