"""Inspect current local profiles against a selected retained launch manifest.

This is a read-only, point-in-time comparison, not a launch, a saved snapshot,
or permission to join a world. Only reviewed selections grant file reads. The
caller selects the live source inside coordinator.operation; no candidate path
or manifest comes from the browser. Nothing is installed, retained in CAS, or
changed in a candidate profile.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import io
import json
from pathlib import Path
import re

from . import execution_configs, lifecycle, run_compare, run_manifest, run_materialize, run_shared_inputs, version_ids
from .store import LOADERS

FORMAT = "BlockHarborLocalCandidates/1"
RECHECK_FORMAT = "BlockHarborCandidateRecheck/1"
MAX_PROFILES = 512
MAX_SCAN_FILES = 64_000
MAX_SCAN_BYTES = 16 * 1024**3
MAX_STAMP = 64 * 1024
MAX_METADATA = 4 * 1024**2
MAX_DETAILS = 8
MAX_DETAIL_BYTES = 256 * 1024
STAMP = ".blockharbor-install.json"
_ID = re.compile(r"[a-f0-9]{32}\Z")
_FIELDS = ("id", "name", "version", "loader")
_ORDER = {"exact": 0, "different": 1, "unknown": 2, "unavailable": 3}


class _LimitReached(ValueError):
    pass


class _Changed(ValueError):
    pass


@dataclass
class _Budget:
    files: int = 0
    size: int = 0

    def consume(self, size):
        lifecycle.check()
        # Windows may rehash the same handle when no volume change token is
        # available. Reserve that worst case, even when one pass is enough.
        passes = 2 if run_manifest._WINDOWS else 1
        self.files += passes
        self.size += size * passes
        if self.files > MAX_SCAN_FILES or self.size > MAX_SCAN_BYTES:
            raise _LimitReached("Объём проверки местных сборок превышает лимит. Поиск не завершён.")


def _identity(path, *, missing=False):
    value = run_manifest._ordinary(path, directory=True, missing=missing)
    return None if value is None else (value.st_dev, value.st_ino)


@dataclass(frozen=True)
class _Binding:
    path: Path = field(repr=False)
    data: bytes | None = field(repr=False)
    stamp: tuple | None = field(repr=False)
    parents: tuple = field(repr=False)


@dataclass(frozen=True)
class _StreamBinding:
    """Keep only hashes for selected ZIPs; never retain a pack body in RAM."""
    path: Path = field(repr=False)
    size: int | None = field(repr=False)
    sha256: str | None = field(repr=False)
    sha512: str | None = field(repr=False)
    stamp: tuple | None = field(repr=False)
    parents: tuple = field(repr=False)


def _read_bound(root, path, maximum, budget):
    """Read a small fixed-name input, retaining absence and parent identities."""
    parts = path.relative_to(root).parts
    current, parents = root, [(root, _identity(root))]
    for part in parts[:-1]:
        current = current / part
        identity = _identity(current, missing=True)
        parents.append((current, identity))
        if identity is None:
            return _Binding(path, None, None, tuple(parents))
    before = run_manifest._ordinary(path, missing=True, private=True)
    if before is None:
        return _Binding(path, None, None, tuple(parents))
    if before.st_size > maximum:
        raise ValueError("Недопустимый размер описания местной сборки.")
    budget.consume(before.st_size)
    output = io.BytesIO()
    # Bind the read limit to the bytes just reserved, not the larger schema
    # ceiling: a growing input must fail before consuming unbudgeted bytes.
    run_manifest._read_file(path, output=output, maximum=before.st_size, private=True)
    after = run_manifest._ordinary(path, private=True)
    if run_manifest._stamp(before) != run_manifest._stamp(after):
        raise _Changed()
    return _Binding(path, output.getvalue(), run_manifest._stamp(after), tuple(parents))


def _read_stream_bound(root, path, maximum, budget):
    """Hash a selected ZIP with the same absence, identity and read budgets."""
    parts = path.relative_to(root).parts
    current, parents = root, [(root, _identity(root))]
    for part in parts[:-1]:
        current = current / part
        identity = _identity(current, missing=True)
        parents.append((current, identity))
        if identity is None:
            return _StreamBinding(path, None, None, None, None, tuple(parents))
    before = run_manifest._ordinary(path, missing=True, private=True)
    if before is None:
        return _StreamBinding(path, None, None, None, None, tuple(parents))
    if before.st_size > maximum:
        raise ValueError(run_shared_inputs.LIMIT)
    budget.consume(before.st_size)
    hashes = run_manifest._read_file(path, maximum=before.st_size, private=True)
    after = run_manifest._ordinary(path, private=True)
    if (run_manifest._stamp(before) != run_manifest._stamp(after)
            or any(_identity(parent, missing=True) != identity for parent, identity in parents)):
        raise _Changed()
    return _StreamBinding(path, hashes["size"], hashes["sha256"], hashes["sha512"],
                          run_manifest._stamp(after), tuple(parents))


def _recheck_bound(root, binding, maximum, budget):
    read = _read_stream_bound if isinstance(binding, _StreamBinding) else _read_bound
    if read(root, binding.path, maximum, budget) != binding:
        raise _Changed()


def _pairs(pairs):
    value = {}
    for name, item in pairs:
        if name in value:
            raise ValueError("Повторяющееся поле описания местной сборки.")
        value[name] = item
    return value


def _json(binding):
    value = json.loads(binding.data, object_pairs_hook=_pairs)
    if not isinstance(value, dict):
        raise ValueError("Неизвестный формат описания местной сборки.")
    return value


def _required(manifest):
    value = run_manifest.validate_manifest(manifest)
    projected = execution_configs.projected_manifest(value)
    shared = run_shared_inputs.known_manifest(value)
    if (not run_materialize.capability(value)["supported"] or not projected and not shared and
            (value["policy"] != run_manifest.POLICY or any(row["kind"] != "mod" for row in value["files"]))):
        raise ValueError("Политика этого снимка пока не поддерживает поиск местных сборок.")
    return value, projected


def _shared_selection(store, profile_id, required):
    binding = run_shared_inputs.selection_binding(store, profile_id)
    return binding, tuple(sorted(set(run_shared_inputs.manifest_paths(required)) | set(binding[1])))


def _shared_datapacks(required, selection):
    return tuple(sorted(set(run_shared_inputs.manifest_datapack_paths(required)) |
                        set(run_shared_inputs.selection_datapack_paths(selection))))


def _shared_bindings(root, folder, paths, datapacks, budget):
    """Bound both sides' selected inputs before every read, by input class."""
    from . import run_datapack_inputs
    packs = frozenset(datapacks)
    if (not packs <= set(paths) or len(paths) > 2 * run_shared_inputs.MAX_SELECTED
            or len(packs) > 2 * run_datapack_inputs.MAX_SELECTED):
        raise ValueError(run_shared_inputs.LIMIT)
    consumed = {False: 0, True: 0}
    totals = {False: 2 * run_shared_inputs.MAX_TOTAL_BYTES,
              True: 2 * run_datapack_inputs.MAX_TOTAL_BYTES}
    result = []
    for relative in paths:
        is_pack = relative in packs
        maximum = run_shared_inputs.file_limit(relative, datapacks=datapacks)
        remaining = totals[is_pack] - consumed[is_pack]
        read = _read_stream_bound if is_pack else _read_bound
        binding = read(root, folder.joinpath(*relative.split("/")), min(maximum, remaining), budget)
        consumed[is_pack] += (binding.size or 0) if is_pack else len(binding.data or b"")
        if consumed[is_pack] > totals[is_pack]:
            raise ValueError(run_shared_inputs.LIMIT)
        result.append((binding, maximum))
    return tuple(result)


def _profile(value):
    if (not isinstance(value, dict) or not isinstance(value.get("id"), str) or not _ID.fullmatch(value["id"])
            or not isinstance(value.get("name"), str) or not 1 <= len(value["name"]) <= 48
            or any(ord(char) < 32 or ord(char) == 127 for char in value["name"])
            or not version_ids.valid(value.get("version")) or value.get("loader") not in LOADERS):
        raise ValueError("Не удалось прочитать список местных сборок.")
    return {key: value[key] for key in _FIELDS}


def _profiles(store):
    # One bounded SELECT also gives an explicit overflow, without first loading
    # an arbitrary number of rows into Store.all(). No partial result is sold
    # as a search of all profiles.
    with store.connection() as db:
        rows = db.execute("SELECT id, name, version, loader FROM profiles ORDER BY id LIMIT ?",
                          (MAX_PROFILES + 1,)).fetchall()
    if len(rows) > MAX_PROFILES:
        raise _LimitReached("Слишком много местных сборок для одной проверки. Поиск не завершён.")
    return [_profile(dict(row)) for row in rows]


def _runtime(root, folder, profile, budget):
    """Read the configured installed identity, never a catalogue or recipe.

    A minimal copy/import stamp can supply a planned pin but not an installed
    ID. Full stamps additionally need local metadata at the product's own
    cache. This is identity evidence only; no Java/library closure is asserted.
    """
    runtime = {"minecraft": profile["version"], "loader": profile["loader"],
               "loaderVersion": None, "installedId": None}
    reasons, bindings = {"installation-unconfirmed"}, []
    stamp = _read_bound(root, folder / STAMP, MAX_STAMP, budget)
    bindings.append((stamp, MAX_STAMP))
    if stamp.data is None:
        return runtime, reasons, bindings
    value = _json(stamp)
    if value.get("version") != profile["version"] or value.get("loader") != profile["loader"]:
        return runtime, reasons, bindings
    pin = value.get("loader_version")
    if pin is not None and not version_ids.valid(pin) or runtime["loader"] == "vanilla" and pin is not None:
        return runtime, reasons, bindings
    runtime["loaderVersion"] = pin
    cache = root / "game-cache"
    installed = value.get("id")
    if (not version_ids.valid(installed) or not isinstance(value.get("cache"), str)
            or value["cache"] != str(cache) or runtime["loader"] != "vanilla" and pin is None):
        return runtime, reasons, bindings
    metadata = _read_bound(root, cache / "versions" / installed / (installed + ".json"), MAX_METADATA, budget)
    bindings.append((metadata, MAX_METADATA))
    if metadata.data is None:
        return runtime, reasons, bindings
    value = _json(metadata)
    inherited = value.get("inheritsFrom")
    if (value.get("id") != installed or not isinstance(value.get("mainClass"), str)
            or not value["mainClass"] or not isinstance(value.get("libraries"), list)
            or (runtime["loader"] == "vanilla" and (inherited is not None or installed != runtime["minecraft"]))
            or (runtime["loader"] != "vanilla" and inherited != runtime["minecraft"])):
        return runtime, reasons, bindings
    runtime["installedId"] = installed
    return runtime, set(), bindings


def _inventory(folder):
    roots = (_identity(folder), _identity(folder / "mods", missing=True))
    rows, issues = run_manifest._collect(folder, ())
    for _, path, _ in rows:
        run_manifest._ordinary(path, private=True)
    return roots, rows, issues


def _same_inventory(first, second):
    roots, rows, issues = first
    other_roots, other_rows, other_issues = second
    return (roots == other_roots and issues == other_issues and
            [(name, run_manifest._stamp(info)) for name, _, info in rows]
            == [(name, run_manifest._stamp(info)) for name, _, info in other_rows])


def _unavailable(profile, reason):
    return {"profileId": profile["id"], "name": profile["name"], "runtime": None,
            "compositionMatch": "unavailable", "counts": None,
            "differences": {"missing": [], "extra": [], "changed": []}, "detailsTruncated": False,
            "runtimeDifferences": [], "reasons": [reason]}


def _inspect(store, root, profile, required, projected, busy, budget):
    if busy(profile["id"]):
        return _unavailable(profile, "profile-busy"), None
    if profile["loader"] in {"bta", "cleanroom"}:
        return _unavailable(profile, "unsupported-runtime"), None
    folder = root / "instances" / profile["id"]
    _identity(root / "instances")
    original = _inventory(folder)
    selection, shared_paths = _shared_selection(store, profile["id"], required)
    runtime, reasons, bindings = _runtime(root, folder, profile, budget)
    reasons.update("candidate:coverage:" + issue for issue in original[2])
    if runtime["loader"] != "vanilla" and runtime["loaderVersion"] is None:
        reasons.add("candidate:loader-version-unknown")
    files = []
    for name, path, info in original[1]:
        budget.consume(info.st_size)
        hashes = run_manifest._read_file(path, maximum=info.st_size, private=True)
        # Role metadata is unnecessary for strict equality, and reading a ZIP
        # again here would add a new unbound consumer. Extras are never exempt.
        files.append({"path": name, "kind": "mod", "role": "unknown", **hashes})
    wanted = required["files"]
    if projected:
        config = _read_bound(root, folder / execution_configs.CONFIG_PATH, execution_configs.MAX_SOURCE_BYTES, budget)
        bindings.append((config, execution_configs.MAX_SOURCE_BYTES))
        if config.data is not None:
            try:
                data = execution_configs.project(config.data)
            except ValueError:
                reasons.add("config-unavailable")
                # An unreadable projection is not evidence of a missing file.
                wanted = [row for row in wanted if row["path"] != execution_configs.CONFIG_PATH]
            else:
                hashes = run_manifest._hash_stream(io.BytesIO(data), len(data), execution_configs.MAX_PROJECTED_BYTES)
                files.append({"path": execution_configs.CONFIG_PATH, "kind": "config", "role": "unknown", **hashes})
    datapacks = _shared_datapacks(required, selection)
    shared_bindings = _shared_bindings(root, folder, shared_paths, datapacks, budget)
    bindings.extend(shared_bindings)
    for relative, (binding, maximum) in zip(shared_paths, shared_bindings):
        streamed = isinstance(binding, _StreamBinding)
        if (binding.size if streamed else binding.data) is None:
            if relative in selection[1]:
                reasons.add("selected-input-unavailable")
            continue
        hashes = ({key: getattr(binding, key) for key in ("size", "sha256", "sha512")} if streamed else
                  run_manifest._hash_stream(io.BytesIO(binding.data), len(binding.data), maximum))
        files.append({"path": relative, "kind": run_shared_inputs.allowed_path(relative, datapacks=datapacks),
                      "role": "unknown", **hashes})
    if len(files) > run_manifest.MAX_FILES or sum(row["size"] for row in files) > run_manifest.MAX_BYTES:
        raise ValueError("Недопустимый размер состава местной сборки.")
    # A second content pass detects edits to an earlier file during the first
    # pass, including same-sized changes with restored mtime. These checks are
    # still observations, not a filesystem transaction or launch authorization.
    if not _same_inventory(original, _inventory(folder)):
        raise _Changed()
    for (_, path, info), entry in zip(original[1], files):
        budget.consume(info.st_size)
        actual = run_manifest._read_file(path, maximum=entry["size"], private=True)
        if any(actual[key] != entry[key] for key in ("size", "sha256", "sha512")):
            raise _Changed()
    for binding, maximum in bindings:
        _recheck_bound(root, binding, maximum, budget)
    if not _same_inventory(original, _inventory(folder)) or _profile(store.profile(profile["id"])) != profile:
        raise _Changed()
    if run_shared_inputs.selection_binding(store, profile["id"]) != selection:
        raise _Changed()
    if busy(profile["id"]):
        return _unavailable(profile, "profile-busy"), None
    compared = run_compare._compare_inputs(required["runtime"], wanted, runtime, files, reasons)
    result = {"profileId": profile["id"], "name": profile["name"], "runtime": runtime,
              "compositionMatch": compared["compositionMatch"],
              "counts": {key: len(compared[key]) for key in ("missing", "extra", "changed")},
              "differences": {"missing": [], "extra": [], "changed": []}, "detailsTruncated": False,
              "runtimeDifferences": [row["field"] for row in compared["runtimeDifferences"]],
              "reasons": compared["reasons"]}
    return result, compared


def find(store, manifest, *, busy, status=lambda _message: None):
    """Inspect all bounded local profiles under the caller's operation lock.

    Candidate errors affect only that row. Cancellation, collection changes,
    and a global resource limit stop the whole search without partial results.
    Profile paths and exceptions containing them never enter the public result.
    """
    lifecycle.check()
    required, projected = _required(manifest)
    root = run_manifest._root(store.root)
    if Path(store.instances).absolute() != root / "instances":
        raise ValueError("Не удалось подтвердить папку местных сборок.")
    _identity(root / "instances")
    profiles = _profiles(store)
    rows, budget, detail_bytes = [], _Budget(), 0
    for profile in profiles:
        lifecycle.check()
        status("Проверяем файлы местных сборок…")
        try:
            row, compared = _inspect(store, root, profile, required, projected, busy, budget)
        except lifecycle.OperationCancelled:
            raise
        except _LimitReached:
            raise
        except _Changed:
            row, compared = _unavailable(profile, "inputs-changed"), None
        except (OSError, ValueError, RecursionError):
            row, compared = _unavailable(profile, "profile-unreadable"), None
        if compared is not None:
            for key in row["differences"]:
                for entry in compared[key][:MAX_DETAILS]:
                    name = entry["path"]
                    size = len(json.dumps(name, ensure_ascii=True).encode("ascii"))
                    if detail_bytes + size > MAX_DETAIL_BYTES:
                        break
                    row["differences"][key].append(name)
                    detail_bytes += size
                if len(row["differences"][key]) < row["counts"][key]:
                    row["detailsTruncated"] = True
        rows.append(row)
        progress = getattr(status, "progress", None)
        if callable(progress):
            progress({"candidateProgress": {"checked": len(rows), "total": len(profiles)}})
    if profiles != _profiles(store):
        raise ValueError("Список сборок изменился во время проверки. Повтори поиск.")
    lifecycle.check()
    return {"format": FORMAT, "sourceSnapshotId": run_manifest.manifest_id(required),
            "inspection": "current-profile", "scope": "selected-inputs", "compatibility": "unconfirmed",
            "shareable": False, "complete": False, "profileCount": len(profiles),
            "rows": sorted(rows, key=lambda row: (_ORDER[row["compositionMatch"]], row["name"].casefold(), row["profileId"]))}


def recheck(store, manifest, profile_id, *, busy, status=lambda _message: None):
    """Reinspect one explicitly chosen candidate; never select or launch it.

    The caller binds this request to its own completed search and passes that
    search's retained manifest. A previous exact row is not evidence about the
    profile's current bytes. This uses the same bounded content reads as find,
    without reading every other profile or retaining another captured object.
    The result describes this observation, not future launch compatibility.
    """
    lifecycle.check()
    if not isinstance(profile_id, str) or not _ID.fullmatch(profile_id):
        raise ValueError("Выбери сборку из актуального результата поиска.")
    required, projected = _required(manifest)
    try:
        root = run_manifest._root(store.root)
        if Path(store.instances).absolute() != root / "instances":
            raise ValueError("Unexpected instances root")
        _identity(root / "instances")
        profile = _profile(store.profile(profile_id))
        if profile["id"] != profile_id:
            raise ValueError("Unexpected profile identity")
        status("Проверяем выбранную местную сборку…")
        row, _ = _inspect(store, root, profile, required, projected, busy, _Budget())
    except lifecycle.OperationCancelled:
        raise
    except _LimitReached:
        raise
    except _Changed:
        raise ValueError("Файлы выбранной сборки изменились во время проверки. Повтори поиск.") from None
    except (OSError, ValueError, RecursionError):
        # Paths and filesystem diagnostics stay out of the public job payload.
        raise ValueError("Не удалось повторно проверить выбранную сборку. Повтори поиск.") from None
    lifecycle.check()
    if row["compositionMatch"] != "exact":
        if "profile-busy" in row["reasons"]:
            raise ValueError("Сборка занята игрой или подготовкой. Повтори поиск после их завершения.")
        if row["compositionMatch"] == "different":
            raise ValueError("Состав выбранной сборки изменился или отличается. Повтори поиск.")
        raise ValueError("Совпадение выбранной сборки не подтверждено. Повтори поиск.")
    return {"format": RECHECK_FORMAT, "sourceSnapshotId": run_manifest.manifest_id(required),
            "profileId": profile_id, "name": row["name"], "runtime": dict(row["runtime"]),
            "compositionMatch": "exact", "scope": "selected-inputs",
            "compatibility": "unconfirmed", "shareable": False, "complete": False}
