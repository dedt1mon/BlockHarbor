"""Offline advisory for mod JARs. Only loader metadata is read, never game code."""

from __future__ import annotations

import io
import copy
import hashlib
import json
import os
import re
import stat
import threading
import time
import zipfile
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache

from .modfiles import DESCRIPTORS, file_stamp, metadata_zip, read_archive_entry, read_descriptor

_LABELS = {
    "fabric": DESCRIPTORS[:1],
    "quilt": (DESCRIPTORS[1], DESCRIPTORS[0]),
    "forge": (DESCRIPTORS[2], "mcmod.info"),
    "cleanroom": ("mcmod.info",),
    "neoforge": (DESCRIPTORS[3], DESCRIPTORS[2]),
}
_PLATFORM = {
    "java",
    "fabricloader",
    "quilt_loader",
    "forge",
    "neoforge",
    "fml",
    "mixinextras",
}
_KINDS = {
    "depends": "required",
    "recommends": "recommended",
    "suggests": "optional",
    "breaks": "hard",
    "conflicts": "soft",
}

# The whole-build view is advisory. Its cheap stat cache is deliberately separate
# from file_stamp()/the metadata cache used by actual installation transactions:
# on a Windows volume without USN, file_stamp must hash the full file.
_INSTANCE_TTL = 1.0
_INSTANCE_MAX_PROFILES = 32
_INSTANCE_MAX_CACHED_FILES = 8192
_INSTANCE_MAX_FILES = 4096
_INSTANCE_MAX_DIRECTORY_ENTRIES = 8192
_INSTANCE_MAX_METADATA_ITEMS = 65536
_INSTANCE_MAX_SECONDS = 3.0
_INSTANCE_LOCK = threading.RLock()
_INSTANCE_CACHE = OrderedDict()


def report():
    return {
        "blocked": False,
        "required": [],
        "optional": [],
        "embedded": [],
        "conflicts": [],
        "warnings": [],
    }


@dataclass
class Metadata:
    # id -> (display name, version); excludes mods for a dedicated server only.
    provided: dict = field(default_factory=dict)
    direct: set = field(default_factory=set)
    rules: list = field(default_factory=list)
    nested: list = field(default_factory=list)
    server_only: bool = False
    other_loaders: set = field(default_factory=set)


def installation_profile(store, pid):
    """Add locally confirmed platform versions without changing stored profiles.

    A marker alone is not proof: it must describe this profile and this launcher's
    cache, and both the installed and base manifests must agree with it. Never
    execute a Java path from an imported marker to discover its version.
    """
    from . import game, version_ids

    profile = dict(store.profile(pid))
    directory = store.root / "game-cache"
    cache = directory.resolve()
    if directory.is_symlink() or cache.parent != store.root.resolve():
        return profile
    marker = store.folder(pid) / game.STAMP

    def read(path, maximum):
        if path.is_symlink() or not 0 < path.stat().st_size <= maximum:
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}

    try:
        record = read(marker, 16 * 1024)
        if (record.get("version") != profile["version"]
                or record.get("loader") != profile["loader"]
                or record.get("cache") != str(cache)
                or not version_ids.valid(record.get("id"))):
            return profile
        installed = game._manifest_path(cache, record["id"])
        base = game._manifest_path(cache, profile["version"])
        if (installed.resolve().parent.parent != cache / "versions"
                or base.resolve().parent.parent != cache / "versions"):
            return profile
        manifest, vanilla = read(installed, 4 * 1024**2), read(base, 4 * 1024**2)
        if (manifest.get("id") != record["id"]
                or manifest.get("inheritsFrom", manifest.get("id")) != profile["version"]
                or vanilla.get("id") != profile["version"]):
            return profile
        pin = record.get("loader_version")
        if isinstance(pin, str) and version_ids.valid(pin):
            profile["loader_version"] = pin
        # A custom/legacy executable may differ from the managed Java manifest.
        # Leave that case unknown rather than claiming a verified major version.
        major = vanilla.get("javaVersion", {}).get("majorVersion")
        if not record.get("java") and type(major) is int and 6 <= major <= 99:
            profile["java_major"] = major
    except (OSError, ValueError, TypeError, AttributeError):
        pass  # Uninstalled/interrupted builds require review for platform bounds.
    return profile


def _pairs(data):
    return list(data.items())[:512] if isinstance(data, dict) else []


def _entries(data):
    return data[:512] if isinstance(data, list) else []


def _add(info, key, name, version):
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", key):
        return
    name = name[:180] if isinstance(name, str) and name else key
    version = version[:128] if isinstance(version, str) and "${" not in version else ""
    info.provided[key.lower()] = (name, version)


def _rule(info, relation, key, bounds):
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", key):
        return
    bounds = [bounds] if isinstance(bounds, str) else _entries(bounds)
    limits = tuple(v[:160] for v in bounds if isinstance(v, str))
    if limits:
        info.rules.append((relation, key.lower(), limits))


def _read(jar, loader, minecraft=""):
    info = Metadata()
    labels = _LABELS.get(loader, ())
    legacy = None
    # Some backports also ship mods.toml from a newer source tree. FML
    # through 1.12 reads mcmod.info. Only let a valid, explicitly matching
    # legacy descriptor displace modern rules in such a dual-format JAR.
    if (loader == "forge" and re.fullmatch(r"1[.](?:[0-9]|1[0-2])(?:[.][0-9]+)?", minecraft or "")
            and "mcmod.info" in jar.NameToInfo and DESCRIPTORS[2] in jar.NameToInfo):
        legacy = read_descriptor(jar, "mcmod.info")
        entries = legacy.get("modList", [])
        if entries and all(row.get("mcversion") == minecraft
                           and isinstance(row.get("modid"), str)
                           and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", row["modid"]) for row in entries):
            labels = ("mcmod.info",)
    for label in labels:
        data = legacy if label == "mcmod.info" and legacy is not None else read_descriptor(jar, label)
        if not data:
            continue
        if label == "fabric.mod.json":
            if data.get("environment") == "server":
                info.server_only = True
                break
            _add(info, data.get("id"), data.get("name"), data.get("version"))
            for key in _entries(data.get("provides")):
                _add(info, key, data.get("name"), data.get("version"))
            for prop, relation in _KINDS.items():
                for key, bounds in _pairs(data.get(prop)):
                    _rule(info, relation, key, bounds)
            info.nested = [
                x.get("file") for x in _entries(data.get("jars")) if isinstance(x, dict)
            ]
        elif label == "mcmod.info":
            for mod in data["modList"]:
                _add(info, mod.get("modid"), mod.get("name"), mod.get("version"))
                if mod.get("useDependencyInformation") is True:
                    # In FML the other lists specify load order only.
                    for dependency in _entries(mod.get("requiredMods")):
                        if isinstance(dependency, str):
                            key, _, bounds = dependency.partition("@")
                            _rule(info, "required", key, bounds or "*")
        elif label == "quilt.mod.json":
            minecraft = data.get("minecraft", {})
            if isinstance(minecraft, dict) and minecraft.get("environment") == "dedicated_server":
                info.server_only = True
                break
            q = data.get("quilt_loader", {})
            if not isinstance(q, dict):
                break
            _add(info, q.get("id"), q.get("metadata", {}).get("name"), q.get("version"))
            for item in _entries(q.get("provides")):
                if isinstance(item, dict):
                    _add(
                        info,
                        item.get("id"),
                        item.get("id"),
                        item.get("version", q.get("version")),
                    )
            for prop, relation in (("depends", "required"), ("breaks", "hard")):
                for item in _entries(q.get(prop)):
                    if isinstance(item, str):
                        _rule(info, relation, item, "*")
                    elif isinstance(item, dict) and not (
                        item.get("unless") or item.get("optional") or item.get("group")
                    ):
                        _rule(info, relation, item.get("id"), item.get("versions", "*"))
            info.nested = _entries(q.get("jars"))
        else:
            manifest_version = ""
            mods = _entries(data.get("mods"))
            if any(isinstance(mod, dict) and mod.get("version") == "${file.jarVersion}" for mod in mods):
                manifest = read_archive_entry(jar, "META-INF/MANIFEST.MF", 128 * 1024) or b""
                main = manifest.replace(b"\r\n", b"\n").partition(b"\n\n")[0].replace(b"\n ", b"")
                field = re.search(rb"(?im)^Implementation-Version:[ ]*([^\r\n]+)", main)
                if field:
                    manifest_version = field[1].decode("utf-8", "replace").strip()
            for mod in mods:
                if isinstance(mod, dict):
                    _add(
                        info,
                        mod.get("modId"),
                        mod.get("displayName"),
                        manifest_version if mod.get("version") == "${file.jarVersion}" else mod.get("version"),
                    )
            for owner, deps in _pairs(data.get("dependencies")):
                if owner.lower() not in info.provided:
                    continue
                for dep in _entries(deps):
                    if (
                        not isinstance(dep, dict)
                        or str(dep.get("side", "BOTH")).upper() == "SERVER"
                    ):
                        continue
                    typ = dep.get(
                        "type", "required" if dep.get("mandatory") else "optional"
                    )
                    relation = {
                        "required": "required",
                        "optional": "optional",
                        "incompatible": "hard",
                        "discouraged": "soft",
                    }.get(typ)
                    if relation:
                        _rule(
                            info,
                            relation,
                            dep.get("modId"),
                            dep.get("versionRange") or "*",
                        )
            jarjar = read_descriptor(jar, "META-INF/jarjar/metadata.json")
            info.nested = [
                x.get("path")
                for x in _entries(jarjar.get("jars"))
                if isinstance(x, dict)
            ]
        break
    return info


@lru_cache(maxsize=768)
def _metadata(path, stamp, loader, minecraft=""):
    result = Metadata()
    try:
        with metadata_zip(path) as jar:
            result = _read(jar, loader, minecraft)
            result.direct.update(result.provided)
            if not result.provided and not result.server_only:
                for other in _LABELS:
                    if other == loader:
                        continue
                    candidate = _read(jar, other)
                    if candidate.provided or candidate.server_only:
                        result.other_loaders.add(other)
            left = 16 * 1024 * 1024
            for name in result.nested[:128]:
                if not isinstance(name, str) or name not in jar.NameToInfo:
                    continue
                entry = jar.getinfo(name)
                if entry.file_size > min(left, 4 * 1024 * 1024):
                    continue
                left -= entry.file_size
                try:
                    raw = read_archive_entry(jar, name, min(left + entry.file_size, 4 * 1024 * 1024))
                    if raw is None:
                        continue
                    with metadata_zip(io.BytesIO(raw)) as inner:
                        child = _read(inner, loader, minecraft)
                        result.provided.update({k: v for k, v in child.provided.items() if k not in result.provided})
                        result.rules.extend(child.rules)
                except (ValueError, RuntimeError, OSError, zipfile.BadZipFile):
                    continue
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        RuntimeError,
        zipfile.BadZipFile,
    ):
        pass
    return result


def _numeric(value):
    if re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,7}", value):
        seq = tuple(map(int, value.split(".")))
        return seq + (0,) * (8 - len(seq))
    return None


def _matches(version, expr):
    # Confirm only constraints whose ordering is unambiguous. Preserve opaque
    # loader/prerelease ranges for the user instead of guessing their meaning.
    expr = expr.strip()
    if expr in ("", "*", "(,)"):
        return True
    if not version:
        return None
    if expr == version or expr == "=" + version or expr == "[" + version + "]":
        return True
    actual = _numeric(version.split("+", 1)[0])
    interval = re.fullmatch(r"(\[|\()([^,]*),([^,]*)(\]|\))", expr)
    if interval:
        left, low, high, right = interval.groups()
        start, end = _numeric(low), _numeric(high)
        if actual is None or (low and start is None) or (high and end is None):
            return None
        return (not low or actual > start or (actual == start and left == "[")) and (
            not high or actual < end or (actual == end and right == "]")
        )
    if expr.startswith("[") and expr.endswith("]"):
        expr = expr[1:-1]
    if " " in expr:
        outcomes = [_matches(version, part) for part in expr.split()]
        return False if False in outcomes else None if None in outcomes else True
    match = re.fullmatch(r"(<=|>=|=|<|>|~|\^)?([0-9]+(?:\.[0-9]+)*(?:\.[xX*])?)", expr)
    if not match or actual is None:
        return None
    op, target = match.groups()
    if target.endswith((".x", ".X", ".*")):
        prefix = target.rsplit(".", 1)[0]
        base = _numeric(prefix)
        if op not in (None, "=") or base is None:
            return None
        n = prefix.count(".") + 1
        return actual[:n] == base[:n]
    expected = _numeric(target)
    if expected is None:
        return None
    if op in ("^", "~"):
        width = 1 if op == "^" else 2
        return actual >= expected and actual[:width] == expected[:width]
    return {
        None: actual == expected,
        "=": actual == expected,
        "<": actual < expected,
        ">": actual > expected,
        "<=": actual <= expected,
        ">=": actual >= expected,
    }[op]


def _any_match(version, bounds):
    states = [_matches(version, expr) for expr in bounds]
    return True if True in states else None if None in states else False


def local_report(profile, existing, additions, *, strict_versions=False):
    """Check only relations involving incoming files, including installed reverse rules."""
    mods = {name: _metadata(path, file_stamp(path), profile["loader"], profile["version"])
            for name, path in [*existing.items(), *additions.items()]}
    return _evaluate_report(profile, existing, additions, mods, strict_versions=strict_versions)


def _finish_report(result):
    for group in ("warnings", "conflicts"):
        result[group] = list(dict.fromkeys(result[group]))
    result["blocked"] = bool(result["conflicts"])
    return result


def _evaluate_report(profile, existing, additions, mods, *, budget=None, explain=False, strict_versions=False):
    """Evaluate an already read snapshot; an advisory may bound its work."""
    result = report()
    if explain:
        result["findings"] = []

    def identity(filename, key=""):
        meta = mods.get(filename)
        direct = sorted(meta.direct) if meta else []
        selected = key if meta and key in meta.provided else direct[0] if len(direct) == 1 else ""
        label, version = meta.provided[selected] if selected else (filename or key, "")
        return {"file": filename, "id": selected or key, "name": label,
                "version": version, "ids": direct[:16]}

    def finding(code, severity, reason, recommendation, *, source="", target="",
                key="", bounds="", confidence="confirmed", related=(), search="",
                search_label="Найти версии в каталоге", target_version=None,
                reason_key="", reason_params=None):
        if not explain:
            return
        peer = identity(target, key) if target or key else None
        if peer is not None and target_version is not None:
            peer["version"] = str(target_version)[:128]
        result["findings"].append({
            "code": code, "severity": severity, "confidence": confidence,
            "source": identity(source) if source else None, "target": peer,
            "related": [identity(name, key) for name in list(related)[:8]],
            "relatedTotal": len(related), "constraint": bounds[:1200],
            "reason": reason[:1800], "recommendation": recommendation[:1200],
            # The presentation layer translates this source-owned template,
            # never guesses boundaries inside filenames or raw diagnostics.
            # Keep the original fields for cache/legacy/internal consumers.
            "reasonMessage": {"key": reason_key, "params": reason_params or {}},
            "search": {"query": search[:120], "label": search_label} if search else None,
        })

    def bounded():
        return budget is not None and (
            budget < 0 or len(result["warnings"]) + len(result["conflicts"]) >= 256
            or len(result["required"]) + len(result["optional"]) >= 4096
            or explain and len(result["findings"]) >= 256
        )

    def incomplete():
        result["partial"] = True
        result["warnings"].append("В сборке много условий совместимости. Показана ограниченная часть предупреждений; совместимость остальных условий не подтверждена.")
        return _finish_report(result)

    loader = profile["loader"]
    providers = {"minecraft": [("", "Minecraft", profile["version"])]}
    platform = {"java": str(profile.get("java_major") or "")}
    loader_id = {"fabric": "fabricloader", "quilt": "quilt_loader", "forge": "forge", "neoforge": "neoforge"}.get(loader)
    if loader_id:
        platform[loader_id] = str(profile.get("loader_version") or "")
    if loader == "quilt":
        # Quilt exports Fabric Loader compatibility, but its version is not the
        # Quilt Loader version. Check a declared bound only when it is known.
        platform["fabricloader"] = ""
    for name, meta in mods.items():
        for key, (label, version) in meta.provided.items():
            providers.setdefault(key, []).append((name, label, version))
    duplicate_ids = set()
    for name, meta in mods.items():
        if bounded():
            return incomplete()
        incoming = name in additions
        if incoming and meta.server_only:
            result["conflicts"].append(
                f"{name} предназначен только для выделенного сервера и не загружается клиентом Minecraft."
            )
            finding("server-only", "conflict", result["conflicts"][-1],
                    "Выбери клиентский выпуск этого мода для версии Minecraft и загрузчика сборки. Серверный файл можно отключить в списке модов; его зависимости проверяются перед изменением.", source=name,
                    reason_key="server-only", reason_params={"file": name})
        if incoming and not meta.provided and not meta.server_only and meta.other_loaders:
            alternatives = ", ".join(sorted(meta.other_loaders))
            result["warnings"].append(
                f"{name}: найдено описание для {alternatives}, но нет читаемого описания для {loader}."
            )
            finding("wrong-loader", "warning", result["warnings"][-1],
                    "Найди выпуск этого мода для загрузчика выбранной сборки. Если автор поддерживает только другой загрузчик, используй отдельную сборку с ним или отключи файл через список модов.",
                    source=name, key=loader, confidence="declared", reason_key="wrong-loader",
                    reason_params={"file": name, "alternatives": alternatives, "loader": loader})
        elif incoming and not meta.provided and not meta.server_only:
            result["warnings"].append(
                f"{name}: в архиве нет читаемого описания зависимостей для этого загрузчика."
            )
            finding("metadata-unreadable", "unknown", result["warnings"][-1],
                    "Проверь, что это JAR для выбранного загрузчика. Найди оригинальный выпуск у автора и сравни требования. После замены или отключения файла повтори проверку.", source=name, confidence="unknown",
                    reason_key="metadata-unreadable", reason_params={"file": name})
        if incoming:
            # Multiple mods may bundle the same nested library.
            for key in sorted(meta.direct):
                if bounded():
                    return incomplete()
                if key in duplicate_ids:
                    continue
                roots = [other for other, _, _ in providers[key]
                         if other and key in mods[other].direct]
                if len(roots) > 1:
                    duplicate_ids.add(key)
                    names = " и ".join(roots[:3])
                    extra = f" и ещё {len(roots) - 3}" if len(roots) > 3 else ""
                    result["conflicts"].append(
                        f"{names}{extra} объявляют один мод ({key}). Оставь один из файлов."
                    )
                    finding("duplicate-id", "conflict", result["conflicts"][-1],
                            "Оставь включённым один подходящий выпуск с этим ID. Открой файлы ниже, сравни версии и отключи повтор через переключатель: существующая проверка предупредит, если от него зависят другие моды.",
                            source=roots[0], target=roots[1], key=key, related=roots,
                            search=key, reason_key="duplicate-many" if len(roots) > 3 else "duplicate-id",
                            reason_params={"files": ", ".join(roots[:3]), "id": key,
                                           **({"count": str(len(roots) - 3)} if len(roots) > 3 else {})})
        for relation, key, bounds in meta.rules:
            if budget is not None:
                budget -= 1 + 5 * len(providers.get(key, ()))
                if bounded():
                    return incomplete()
            if key in _PLATFORM:
                if incoming and relation in ("required", "hard", "soft"):
                    version = platform.get(key, "")
                    # A bundled platform library may supply a more precise value.
                    matches = providers.get(key, [])
                    states = ([_any_match(v, bounds) for _, _, v in matches]
                              or ([_any_match(version, bounds)] if key in platform else [None]))
                    expr = " / ".join(bounds)
                    if relation == "required" and all(value is False for value in states):
                        result["conflicts"].append(
                            f"{name} требует {key} {expr}. В сборке используется {version or matches[0][2]}."
                        )
                        finding("platform-version", "conflict", result["conflicts"][-1],
                                "Выбери выпуск мода, поддерживающий текущие Minecraft и загрузчик. Если нужна другая версия Java или загрузчика, сначала подготовь отдельную совместимую сборку и проверь её состав.",
                                source=name, key=key, bounds=expr, target_version=version or matches[0][2],
                                search=next(iter(sorted(meta.direct)), ""), reason_key="platform-version",
                                reason_params={"file": name, "id": key, "range": expr, "version": version or matches[0][2]})
                    elif relation == "required" and True not in states:
                        result["warnings"].append(
                            f"{name} требует {key} {expr}. Версия этой части сборки пока не подтверждена. Подготовь игру и повтори проверку."
                        )
                        finding("platform-unverified", "unknown", result["warnings"][-1],
                                "Подготовь компоненты игры и повтори проверку. Пока версия Java или загрузчика не подтверждена, соответствие этому требованию остаётся неизвестным.",
                                source=name, key=key, bounds=expr, confidence="unknown", target_version=version,
                                reason_key="platform-unverified", reason_params={"file": name, "id": key, "range": expr})
                    elif relation in ("hard", "soft") and any(value is not False for value in states):
                        group = "conflicts" if relation == "hard" and all(value is True for value in states) else "warnings"
                        result[group].append(
                            f"{name}: несовместимость с {key} {expr}."
                            if group == "conflicts" else f"{name}: возможна несовместимость с {key} {expr}."
                        )
                        finding("platform-conflict", "conflict" if group == "conflicts" else "warning", result[group][-1],
                                "Найди выпуск мода без этой несовместимости для текущей сборки. Если подходящего выпуска нет, отключи этот мод через список модов с проверкой зависимостей.",
                                source=name, key=key, bounds=expr,
                                confidence="confirmed" if all(value is True for value in states) else "unknown",
                                target_version=version, search=next(iter(sorted(meta.direct)), ""),
                                reason_key="platform-conflict" if group == "conflicts" else "platform-possible-conflict",
                                reason_params={"file": name, "id": key, "range": expr})
                continue
            matches = providers.get(key, [])
            if not incoming and not any(f in additions for f, _, _ in matches):
                continue
            label = matches[0][1] if matches else key
            expr = " / ".join(bounds)
            if relation in ("hard", "soft"):
                # When several mods embed different versions, the loader chooses a
                # provider. A definite failure requires all candidates to match.
                definite = all(_any_match(v, bounds) is True for _, _, v in matches)
                for file, _, v in matches:
                    if bounded():
                        return incomplete()
                    if file == name or (not incoming and file not in additions):
                        continue
                    yes = _any_match(v, bounds)
                    if yes is False:
                        continue
                    description = file or label
                    if relation == "hard" and definite:
                        result["conflicts"].append(
                            f"{name} несовместим с {description} ({key} {expr}). Выбери другую версию или убери конфликтующий мод."
                        )
                        group, severity = "conflicts", "conflict"
                    else:
                        result["warnings"].append(
                            f"{name}: возможна несовместимость с {description} ({key} {expr})."
                        )
                        group, severity = "warnings", "warning"
                    finding("declared-conflict", severity, result[group][-1],
                            ("Автор указал несовместимое сочетание. Сравни выпуски обоих модов и выбери сочетание без этого ограничения. Если его нет, выбери, какой из двух модов оставить, и отключи второй через список модов с проверкой зависимостей."
                             if yes is not None else "Указана возможная несовместимость, но версия или диапазон не распознаны. Проверь требования обоих выпусков у авторов; пока не выбирай замену только по этому предположению."),
                            source=name, target=file, key=key, bounds=expr,
                            confidence="confirmed" if yes is True and definite else "unknown" if yes is None else "declared", search=key,
                            reason_key="declared-conflict" if group == "conflicts" else "declared-possible-conflict",
                            reason_params={"file": name, "other": description, "id": key, "range": expr})
                continue
            found = [f for f, _, v in matches if _any_match(v, bounds) is not False]
            if incoming and key != "minecraft":
                group = "required" if relation == "required" else "optional"
                result[group].append(
                    {
                        "name": label,
                        "source": name,
                        "id": key,
                        "filename": found[0] if found else "",
                        "installed": bool(found),
                        "version": expr,
                        "recommended": relation == "recommended",
                    }
                )
                if relation == "required" and not matches:
                    finding("missing-dependency", "conflict", f"{name} требует {key} {expr}; включённый мод с таким ID не найден.",
                            "Найди эту зависимость в каталоге и выбери выпуск, который подходит версии Minecraft, загрузчику и указанному диапазону. Перед установкой каталог проверит файл и его обязательные зависимости. Затем повтори проверку конфликтов.",
                            source=name, key=key, bounds=expr, search=key, search_label="Найти зависимость",
                            reason_key="missing-dependency", reason_params={"file": name, "id": key, "range": expr})
            if (
                relation == "required"
                and matches
                and all(_any_match(v, bounds) is False for _, _, v in matches)
            ):
                other = matches[0][0] or label
                group = "conflicts" if key == "minecraft" or strict_versions else "warnings"
                result[group].append(
                    f"{name} требует {key} {expr}. Выбрана версия {profile['version']}."
                    if key == "minecraft"
                    else f"{name} требует {key} {expr}. У {other} другая версия."
                )
                finding("game-version" if key == "minecraft" else "dependency-version",
                        "conflict" if key == "minecraft" else "warning", result[group][-1],
                        ("Найди выпуск этого мода для версии Minecraft выбранной сборки. Для другой версии игры создай отдельную сборку, сохранив текущие миры."
                         if key == "minecraft" else "Выбери выпуск зависимости в указанном диапазоне, совместимый с Minecraft и загрузчиком. Проверь требования остальных модов к этой же зависимости перед заменой."),
                        source=name, target=matches[0][0], key=key, bounds=expr,
                        target_version=matches[0][2], search=next(iter(sorted(meta.direct)), "") if key == "minecraft" else key,
                        reason_key="game-version" if key == "minecraft" else "dependency-version",
                        reason_params={"file": name, "id": key, "range": expr,
                                       **({"version": profile["version"]} if key == "minecraft" else {"other": other})})
    return _finish_report(result)


def _advisory_stamp(value):
    return (value.st_size, value.st_mtime_ns, value.st_ctime_ns,
            value.st_dev, value.st_ino)


def _reparse_stat(value):
    return stat.S_ISLNK(value.st_mode) or bool(
        getattr(value, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def instance_report(store, pid, *, refresh=False):
    """Return a bounded offline advisory for enabled JARs in one build.

    Cached API reads may reuse a directory/profile snapshot for one second. An
    unchanged stat inventory then reuses the report. Explicit dialog checks
    read descriptors again even if an external editor restored
    timestamps. No game code, network access, or full-content hashes are used.
    This advisory never replaces the strict installation/mutation checks.
    """
    from . import lifecycle

    profile = store.profile(pid)
    root = store.folder(pid)
    folder = root / "mods"
    key = (str(root), pid)
    basic = tuple(profile.get(k) for k in ("id", "name", "version", "loader"))
    try:
        directory = folder.lstat()
    except FileNotFoundError:
        directory = None
    if directory is not None and (_reparse_stat(directory) or not stat.S_ISDIR(directory.st_mode)):
        raise ValueError("Папка модов перенаправлена или недоступна для проверки.")
    directory_stamp = _advisory_stamp(directory) if directory is not None else None
    now = time.monotonic()
    with _INSTANCE_LOCK:
        previous = _INSTANCE_CACHE.get(key)
        if (not refresh and previous and previous["basic"] == basic
                and previous["directory"] == directory_stamp
                and now - previous["time"] < _INSTANCE_TTL):
            _INSTANCE_CACHE.move_to_end(key)
            return copy.deepcopy(previous["result"])

        files, active, disabled, unreadable = [], 0, 0, 0
        limited = False
        if directory is not None:
            with os.scandir(folder) as entries:
                for index, entry in enumerate(entries):
                    lifecycle.check()
                    if index >= _INSTANCE_MAX_DIRECTORY_ENTRIES:
                        limited = True
                        break
                    lower = entry.name.lower()
                    if not lower.endswith((".jar", ".jar.disabled")):
                        continue
                    if active + disabled >= _INSTANCE_MAX_FILES:
                        limited = True
                        break
                    if lower.endswith(".disabled"):
                        disabled += 1
                        continue
                    active += 1
                    try:
                        value = entry.stat(follow_symlinks=False)
                        if _reparse_stat(value) or not stat.S_ISREG(value.st_mode):
                            unreadable += 1
                            continue
                        files.append((entry.name, _advisory_stamp(value)))
                    except OSError:
                        unreadable += 1
        files.sort(key=lambda value: value[0].casefold())
        verified_profile = installation_profile(store, pid)
        context = {k: verified_profile.get(k) for k in
                   ("id", "name", "version", "loader", "loader_version", "java_major")}
        fingerprint = (tuple(context.items()), tuple(files), active, disabled, unreadable, limited)
        if (not refresh and previous and previous["fingerprint"] == fingerprint
                and not previous["resume"]):
            previous.update({"time": now, "directory": directory_stamp})
            _INSTANCE_CACHE.move_to_end(key)
            return copy.deepcopy(previous["result"])

        metadata, records = {}, {}
        old_metadata = previous["metadata"] if previous and previous["basic"][2:] == basic[2:] else {}
        deadline = time.monotonic() + _INSTANCE_MAX_SECONDS
        remaining = _INSTANCE_MAX_METADATA_ITEMS
        resume = False
        for name, stamp in files:
            lifecycle.check()
            if time.monotonic() >= deadline:
                resume = True
                break
            cached = old_metadata.get(name)
            if not refresh and cached and cached[0] == stamp:
                meta = cached[1]
            else:
                # Do not seed the integrity metadata cache with a weak stat key.
                meta = _metadata.__wrapped__(folder / name, stamp, profile["loader"], profile["version"])
            remaining -= len(meta.provided) + len(meta.rules)
            if remaining < 0:
                limited = True
                break
            metadata[name] = (stamp, meta)
            records[name] = meta
        additions = {name: folder / name for name in records}
        result = _evaluate_report(verified_profile, {}, additions, records, budget=100000, explain=True)
        described = sum(
            bool(value.provided) or value.server_only for value in records.values()
        )
        unknown = active - described
        if unreadable:
            result["warnings"].append(f"Не удалось безопасно прочитать файлов модов: {unreadable}. Перенаправленные файлы не проверяются.")
        if limited or resume:
            result["warnings"].append("Проверена часть файлов сборки: достигнут предел объёма или времени анализа. Обнови проверку после исправления найденных проблем.")
        evaluation_partial = result.pop("partial", False)
        partial = bool(unreadable or limited or resume or evaluation_partial or unknown)
        result = _finish_report(result)
        if partial:
            result["findings"].append({
                "code": "incomplete-analysis", "severity": "unknown", "confidence": "unknown",
                "source": None, "target": None, "related": [], "relatedTotal": 0,
                "constraint": "", "reason": "Часть файлов или условий совместимости не удалось проверить полностью.",
                "recommendation": "Проверь карточки непрочитанных модов и повтори проверку после исправления файлов. Пока результат неполный, отсутствие других конфликтов не подтверждено.",
                "search": None,
            })
        semantic = [(name, sorted(meta.provided.items()), sorted(meta.direct), meta.rules,
                     meta.server_only, sorted(meta.other_loaders))
                    for name, meta in records.items()]
        revision = hashlib.sha256(json.dumps(
            {"snapshot": fingerprint, "metadata": semantic, "partial": partial},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        missing = sum(not row["installed"] for row in result["required"])
        result.update({
            "profile": {k: profile[k] for k in ("id", "name", "version", "loader")},
            "summary": {"active": active, "disabled": disabled, "checked": len(records),
                        "described": described, "unknown": unknown,
                        "missing": missing, "conflicts": len(result["conflicts"]),
                        "warnings": len(result["warnings"]), "partial": partial},
            "status": "conflicts" if result["conflicts"] else "warnings" if result["warnings"] or missing or partial else "clear",
            "notice": "Проверка основана на метаданных включённых модов. Конфликты поведения без такого описания могут проявиться только в игре.",
            "checkedAt": time.time(), "revision": revision,
        })
        _INSTANCE_CACHE[key] = {"basic": basic, "directory": directory_stamp, "time": time.monotonic(),
                                "fingerprint": fingerprint, "metadata": metadata,
                                "resume": resume, "result": result}
        _INSTANCE_CACHE.move_to_end(key)
        while (len(_INSTANCE_CACHE) > _INSTANCE_MAX_PROFILES or
               sum(len(value["metadata"]) for value in _INSTANCE_CACHE.values()) > _INSTANCE_MAX_CACHED_FILES):
            _INSTANCE_CACHE.popitem(last=False)
        return copy.deepcopy(result)
