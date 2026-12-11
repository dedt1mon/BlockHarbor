"""Bounded sources for an already authorized selected-input manifest.

CAS remains authoritative when an object exists. Only confirmed absence allows
content reuse from an ordinary managed profile, then explicitly permitted exact
Modrinth bytes. Donors and CAS are never written; the copy journal owns every
destination and decides publication and cleanup.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import os
from pathlib import Path

from . import execution_configs, lifecycle, run_candidates, run_catalog_sources, run_manifest, run_shared_inputs


FORMAT = "BlockHarborCopyInputs/1"
CATALOG_FORMAT = "BlockHarborCopyInputs/2"
MAX_PROFILES = 512
MAX_ENTRIES = 64_000
MAX_READS = 64_000
# Includes candidate hashing, selected-source rereads and output verification.
# Four worst-case Windows passes over the maximum 8-GiB manifest still fit.
MAX_READ_BYTES = 64 * 1024**3
UNAVAILABLE = "Нужные сохранённые файлы не найдены в кэше и местных сборках."
CHANGED = "Источник файлов копии изменился или недоступен. Повтори создание."
LIMIT = "Объём проверки источников копии превышает лимит."


class InputSourceLimit(ValueError):
    def __init__(self):
        super().__init__(LIMIT)


def _checkpoint(_name, _context):
    """Isolated tests control exact source-read and replacement boundaries."""


def _identity(info):
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)


def _key(entry):
    return (entry["kind"], entry["size"], entry["sha256"], entry["sha512"],
            entry["path"] if entry["kind"] != "mod" else "")


@dataclass(frozen=True)
class _Donor:
    profile: dict
    path: Path
    parents: tuple
    stamp: tuple
    projected: bool = False
    shared: bool = False
    shared_maximum: int | None = None


class InputSources:
    def __init__(self, store, manifest=None, *, busy=lambda _profile_id: False,
                 status=lambda _message: None, allow_catalog=False):
        if type(allow_catalog) is not bool:
            raise ValueError("Некорректный запрос.")
        self.store, self.busy, self.status = store, busy, status
        self.allow_catalog = allow_catalog
        self.root = Path(store.root).absolute()
        self.instances = Path(store.instances).absolute()
        self.manifest = None
        self.entries = {}
        self.projected = False
        self.shared_paths = ()
        self.datapack_paths = ()
        self.reads = self.read_bytes = self.visited = 0
        self.cache_files = self.local_files = self.catalog_files = self.existing_files = 0
        self._donors = None
        self._catalog = None
        if manifest is not None:
            self.bind(manifest)

    def bind(self, manifest):
        value = run_manifest.validate_manifest(manifest)
        if self.manifest is not None and self.manifest != value:
            raise ValueError(CHANGED)
        self.manifest = value
        self.entries = {entry["path"]: entry for entry in value["files"]}
        self.projected = execution_configs.projected_manifest(value)
        self.shared_paths = run_shared_inputs.manifest_paths(value)
        self.datapack_paths = run_shared_inputs.manifest_datapack_paths(value)

    def _entry(self, entry):
        value = run_manifest._file(entry)
        if self.manifest is None or self.entries.get(value["path"]) != value:
            raise ValueError(CHANGED)
        return value

    def reserve_read(self, size):
        lifecycle.check()
        if type(size) is not int or size < 0:
            raise ValueError(CHANGED)
        passes = 2 if run_manifest._WINDOWS else 1
        self.reads += passes
        self.read_bytes += passes * size
        if self.reads > MAX_READS or self.read_bytes > MAX_READ_BYTES:
            raise InputSourceLimit()

    def _visit(self):
        lifecycle.check()
        self.visited += 1
        if self.visited > MAX_ENTRIES:
            raise InputSourceLimit()

    def _parents(self, path, *, missing=False):
        parts = path.relative_to(self.root).parts
        current = self.root
        result = [(current, _identity(run_manifest._ordinary(current, directory=True)))]
        for part in parts[:-1]:
            current = current / part
            info = run_manifest._ordinary(current, directory=True, missing=missing)
            if info is None:
                return None
            result.append((current, _identity(info)))
        return tuple(result)

    @staticmethod
    def _same_parents(parents):
        for path, identity in parents:
            if _identity(run_manifest._ordinary(path, directory=True)) != identity:
                raise ValueError(CHANGED)

    def _cas(self, entry):
        """Only an absence observed before any source read permits fallback."""
        path = self.root / "run-snapshots" / "objects" / "sha256" / entry["sha256"]
        parents = self._parents(path, missing=True)
        if parents is None:
            return None
        info = run_manifest._ordinary(path, missing=True, private=True)
        self._same_parents(parents)
        return None if info is None else (path, parents)

    def is_config(self, entry):
        return self.projected and entry.get("kind") == "config" and entry.get("path") == execution_configs.CONFIG_PATH

    def check_canonical(self, entry, data):
        if self.is_config(entry) and (len(data) > execution_configs.MAX_PROJECTED_BYTES
                                     or execution_configs.project(data) != data):
            raise ValueError(CHANGED)

    def _can_reuse(self, entry):
        parts = entry["path"].split("/")
        return (entry["kind"] == "mod" and len(parts) == 2 and parts[0] == "mods"
                and Path(parts[1]).suffix.lower() in {".jar", ".zip"}) or self.is_config(entry) or entry["path"] in self.shared_paths

    def _profile_bound(self, donor):
        if self.busy(donor.profile["id"]):
            raise ValueError(CHANGED)
        current = run_candidates._profile(self.store.profile(donor.profile["id"]))
        if current != donor.profile:
            raise ValueError(CHANGED)
        self._same_parents(donor.parents)
        info = run_manifest._ordinary(donor.path, private=True)
        if run_manifest._stamp(info) != donor.stamp:
            raise ValueError(CHANGED)
        return info

    def _read_donor(self, donor, *, output=None):
        info = self._profile_bound(donor)
        if donor.projected and info.st_size > execution_configs.MAX_SOURCE_BYTES:
            raise ValueError(CHANGED)
        if donor.shared and (donor.shared_maximum is None or info.st_size > donor.shared_maximum):
            raise ValueError(CHANGED)
        self.reserve_read(info.st_size)
        retained = io.BytesIO() if donor.projected else None
        hashes = run_manifest._read_file(donor.path, maximum=info.st_size, private=True,
                                        output=retained if retained is not None else output)
        self._profile_bound(donor)
        if donor.projected:
            data = execution_configs.project(retained.getvalue())
            if len(data) > execution_configs.MAX_PROJECTED_BYTES:
                raise ValueError(CHANGED)
            hashes = run_manifest._hash_stream(io.BytesIO(data), len(data), len(data))
            if output is not None:
                output.write(data)
        return hashes

    def _donor(self, profile, path, *, projected=False, shared=False, shared_maximum=None):
        parents = self._parents(path)
        info = run_manifest._ordinary(path, private=True)
        return _Donor(profile, path, parents, run_manifest._stamp(info), projected, shared, shared_maximum)

    def _scan(self):
        if self._donors is not None:
            return
        if self.instances != self.root / "instances":
            raise ValueError(CHANGED)
        run_manifest._ordinary(self.instances, directory=True)
        with self.store.connection() as db:
            rows = list(db.execute("SELECT id,name,version,loader FROM profiles ORDER BY id LIMIT ?", (MAX_PROFILES + 1,)))
        if len(rows) > MAX_PROFILES:
            raise InputSourceLimit()
        profiles = [run_candidates._profile(dict(row)) for row in rows]
        wanted = {_key(entry) for entry in self.entries.values() if self._can_reuse(entry)}
        sizes = {key[1] for key in wanted if key[0] == "mod"}
        donors = {}
        self.status("Ищем сохранённые файлы в местных сборках…")
        for profile in profiles:
            lifecycle.check()
            if self.busy(profile["id"]):
                continue
            folder = self.instances / profile["id"]
            try:
                run_manifest._ordinary(folder, directory=True)
                mods = folder / "mods"
                if sizes and run_manifest._ordinary(mods, directory=True, missing=True) is not None:
                    names = []
                    with os.scandir(mods) as items:
                        for item in items:
                            self._visit()  # Every entry counts, including unwanted names.
                            if Path(item.name).suffix.lower() in {".jar", ".zip"}:
                                names.append(item.name)
                    for name in sorted(names):
                        lifecycle.check()
                        try:
                            run_manifest._path("mods/" + name)
                            donor = self._donor(profile, mods / name)
                            if donor.stamp[2] not in sizes:
                                continue
                            hashes = self._read_donor(donor)
                            key = _key({"path": "mods/" + name, "kind": "mod", **hashes})
                            if key in wanted:
                                donors.setdefault(key, donor)
                        except (lifecycle.OperationCancelled, InputSourceLimit):
                            raise
                        except (OSError, ValueError, TypeError):
                            continue  # An unsafe or changing donor grants nothing.
                if self.projected:
                    self._visit()
                    try:
                        donor = self._donor(profile, folder / execution_configs.CONFIG_PATH, projected=True)
                        hashes = self._read_donor(donor)
                        key = _key({"path": execution_configs.CONFIG_PATH, "kind": "config", **hashes})
                        if key in wanted:
                            donors.setdefault(key, donor)
                    except (lifecycle.OperationCancelled, InputSourceLimit):
                        raise
                    except (OSError, ValueError, TypeError):
                        pass
                for relative in self.shared_paths:
                    self._visit()
                    entry = self.entries[relative]
                    if _key(entry) in donors:
                        continue
                    try:
                        maximum = run_shared_inputs.file_limit(relative, datapacks=self.datapack_paths)
                        donor = self._donor(profile, folder.joinpath(*relative.split("/")), shared=True,
                                            shared_maximum=maximum)
                        if donor.stamp[2] != entry["size"]:
                            continue
                        hashes = self._read_donor(donor)
                        key = _key({"path": relative, "kind": entry["kind"], **hashes})
                        if key == _key(entry):
                            donors.setdefault(key, donor)
                    except (lifecycle.OperationCancelled, InputSourceLimit):
                        raise
                    except (OSError, ValueError, TypeError):
                        continue
            except (lifecycle.OperationCancelled, InputSourceLimit):
                raise
            except (OSError, ValueError, TypeError):
                continue
            if wanted <= donors.keys():
                break
        self._donors = donors

    def _select(self, entry):
        if not self._can_reuse(entry):
            raise ValueError(UNAVAILABLE)
        self._scan()
        donor = self._donors.get(_key(entry))
        if donor is not None:
            _checkpoint("local-source-selected", {"profileId": donor.profile["id"], "path": donor.path, "entry": entry})
        return donor

    def _source(self, entry):
        cached = self._cas(entry)
        if cached is not None:
            return "cache", cached
        donor = self._select(entry)
        # Only this explicit no-donor result may lead to network retrieval.
        # Unsafe CAS, a changing selected donor, limits and cancellation are
        # errors, never alternative-source signals.
        cached = self._cas(entry)
        if cached is not None:
            return "cache", cached
        if donor is not None:
            return "local", donor
        if not self.allow_catalog or not run_catalog_sources.supported(entry):
            raise ValueError(UNAVAILABLE)
        if self._catalog is None:
            self._catalog = run_catalog_sources.CatalogSources(reserve_read=self.reserve_read, status=self.status)
        selected = self._catalog.select(entry)
        # Lookup may have waited on the network. An object that appeared in the
        # meantime still has priority and must pass the original CAS checks.
        cached = self._cas(entry)
        if cached is not None:
            return "cache", cached
        return "catalog", selected

    @staticmethod
    def _matches(hashes, entry):
        if any(hashes[key] != entry[key] for key in ("size", "sha256", "sha512")):
            raise ValueError(CHANGED)

    def _read_cache(self, entry, cached, output):
        path, parents = cached
        self._same_parents(parents)
        self.reserve_read(entry["size"])
        retained = io.BytesIO() if self.is_config(entry) else None
        hashes = run_manifest._read_file(path, maximum=entry["size"], private=True,
                                        output=retained if retained is not None else output)
        self._matches(hashes, entry)
        _checkpoint("cache-source-read", {"path": path, "entry": entry})
        self._same_parents(parents)
        if retained is not None:
            data = retained.getvalue()
            self.check_canonical(entry, data)
            if output is not None:
                output.write(data)
        return hashes

    def _read_local(self, entry, donor, output):
        hashes = self._read_donor(donor, output=output)
        self._matches(hashes, entry)
        _checkpoint("local-source-read", {"profileId": donor.profile["id"], "path": donor.path, "entry": entry})
        self._profile_bound(donor)
        return hashes

    def read(self, entry, *, output=None):
        entry = self._entry(entry)
        kind, source = self._source(entry)
        if kind == "cache":
            self._read_cache(entry, source, output)
        elif kind == "local":
            self._read_local(entry, source, output)
        else:
            self._catalog.read(entry, source, output=output)
        return kind

    def verify_config(self, entry):
        if not self.is_config(entry):
            raise ValueError(CHANGED)
        self.read(entry, output=io.BytesIO())

    def copy(self, entry, destination, *, on_open=None, preserve_on_error=False):
        entry = self._entry(entry)
        kind, source = self._source(entry)
        if kind == "cache":
            _path, parents = source
            self._same_parents(parents)
            self.reserve_read(entry["size"])
            run_manifest.copy_verified_object(self.root, entry, destination,
                                             on_open=on_open, preserve_on_error=preserve_on_error)
            _checkpoint("cache-source-read", {"path": _path, "entry": entry})
            self._same_parents(parents)
            if self.is_config(entry):
                retained = io.BytesIO()
                self.reserve_read(entry["size"])
                hashes = run_manifest._read_file(Path(destination), maximum=entry["size"], private=True, output=retained)
                self._matches(hashes, entry)
                self.check_canonical(entry, retained.getvalue())
            self.cache_files += 1
            return "cache"
        run_manifest._copy_verified_entry(entry, destination,
            (lambda output: self._read_local(entry, source, output)) if kind == "local" else
            (lambda output: self._catalog.read(entry, source, output=output)),
            on_open=on_open, preserve_on_error=preserve_on_error)
        if kind == "local":
            self.local_files += 1
        else:
            self.catalog_files += 1
        return kind

    def count_existing(self, entry):
        self._entry(entry)
        self.existing_files += 1

    def summary(self):
        return {"format": CATALOG_FORMAT if self.allow_catalog else FORMAT, "cacheFiles": self.cache_files,
                "localFiles": self.local_files, "existingFiles": self.existing_files,
                **({"catalogFiles": self.catalog_files} if self.allow_catalog else {})}
