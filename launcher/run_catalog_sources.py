"""Explicit, bounded retrieval of exact selected mod bytes from Modrinth.

This module owns no files. A caller supplies an already authorized entry and a
writer owned by the copy journal. There is no URL API, dependency expansion,
catalogue update, download cache, or implicit background retry here.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import json
from pathlib import PurePosixPath
import re
import time
from urllib.error import HTTPError, URLError

from . import lifecycle, run_manifest, transfers


API = "https://api.modrinth.com/v2"
API_HOSTS = frozenset({"api.modrinth.com"})
CDN_HOSTS = frozenset({"cdn.modrinth.com"})
MAX_METADATA_BYTES = 1024**2
MAX_TOTAL_METADATA_BYTES = 64 * 1024**2
MAX_FILES_PER_VERSION = 128
MAX_LOOKUPS = run_manifest.MAX_FILES
MAX_REQUESTS = 3 * run_manifest.MAX_FILES
# A partial resume verifies its prefix against one full source, then copies a
# fresh full stream. Each stream may also inspect one excess byte before refusal.
MAX_NETWORK_BYTES = 2 * run_manifest.MAX_BYTES + MAX_REQUESTS
MAX_SECONDS = 30 * 60
CONNECT_TIMEOUT = 15
CHUNK = 128 * 1024
UNAVAILABLE = "Нужный файл не найден в Modrinth. Для продолжения нужны исходные файлы."
CHANGED = "Файл Modrinth не совпадает с сохранённым составом сборки."
NETWORK = "Не удалось получить файл из Modrinth. Проверь подключение и продолжи создание."
LIMIT = "Получение файлов из Modrinth превысило лимит. Продолжи создание."

# Isolated tests replace this one transport boundary for both fixed API lookups
# and CDN reads. Production keeps the existing HTTPS/redirect/TLS policy.
_open = transfers.open_https


class CatalogSourceError(ValueError):
    pass


class CatalogSourceLimit(CatalogSourceError):
    def __init__(self):
        super().__init__(LIMIT)


def _checkpoint(_name, _context):
    """Controlled boundaries for cancellation and real-process recovery tests."""


def supported(entry):
    parts = entry.get("path", "").split("/")
    return (entry.get("kind") == "mod" and len(parts) == 2 and parts[0] == "mods"
            and PurePosixPath(parts[1]).suffix.lower() in {".jar", ".zip"})


def _key(entry):
    return entry["size"], entry["sha256"], entry["sha512"]


@dataclass(frozen=True)
class _CatalogFile:
    identity: tuple
    url: str


class CatalogSources:
    def __init__(self, *, reserve_read, status=lambda _message: None):
        self.reserve_read, self.status = reserve_read, status
        self.requests = self.lookups = self.metadata_bytes = self.network_bytes = 0
        self.deadline = None
        self._files = {}

    def _check(self):
        lifecycle.check()
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise CatalogSourceLimit()

    def _request(self, url, hosts, *, lookup=False):
        self._check()
        if self.deadline is None:
            self.deadline = time.monotonic() + MAX_SECONDS
        self._check()
        self.requests += 1
        if self.requests > MAX_REQUESTS:
            raise CatalogSourceLimit()
        try:
            return _open(url, hosts, timeout=min(CONNECT_TIMEOUT, max(0.001, self.deadline - time.monotonic())))
        except HTTPError as error:
            code = error.code
            error.close()
            self._check()
            raise CatalogSourceError(UNAVAILABLE if lookup and code == 404 else NETWORK) from None
        except (OSError, URLError, HTTPException):
            self._check()
            raise CatalogSourceError(NETWORK) from None

    def _response(self, response, hosts, *, maximum, expected=None):
        self._check()
        if response.getcode() != 200:
            raise CatalogSourceError(CHANGED)
        if response.headers.get("Content-Encoding", "identity").strip().lower() not in {"", "identity"}:
            raise CatalogSourceError(CHANGED)
        try:
            if hasattr(response, "geturl"):
                transfers.allowed_url(response.geturl(), hosts)
        except ValueError:
            raise CatalogSourceError(CHANGED) from None
        raw_length = response.headers.get("Content-Length")
        if raw_length is not None:
            if not isinstance(raw_length, str) or not re.fullmatch(r"[0-9]{1,20}", raw_length):
                raise CatalogSourceError(CHANGED)
            length = int(raw_length)
            if length > maximum or expected is not None and length != expected:
                raise CatalogSourceError(CHANGED)
            return length
        return None

    def _chunk(self, response, length):
        self._check()
        try:
            block = getattr(response, "read1", response.read)(length)
        except (OSError, HTTPException):
            self._check()
            raise CatalogSourceError(NETWORK) from None
        self._check()
        if not isinstance(block, bytes) or len(block) > length:
            raise CatalogSourceError(CHANGED)
        return block

    def _metadata(self, entry):
        self._check()
        if self.metadata_bytes >= MAX_TOTAL_METADATA_BYTES:
            raise CatalogSourceLimit()
        self.lookups += 1
        if self.lookups > MAX_LOOKUPS:
            raise CatalogSourceLimit()
        # Reserve the bounded worst-case response in the resolver's common I/O
        # budget before opening the request, including its one-byte EOF probe.
        self.reserve_read(MAX_METADATA_BYTES + 1)
        url = API + "/version_file/" + entry["sha512"] + "?algorithm=sha512"
        self.status("Ищем точный файл в каталоге Modrinth…")
        data = bytearray()
        with lifecycle.response(self._request(url, API_HOSTS, lookup=True)) as response:
            declared = self._response(response, API_HOSTS, maximum=MAX_METADATA_BYTES)
            if declared is not None and declared > MAX_TOTAL_METADATA_BYTES - self.metadata_bytes:
                raise CatalogSourceLimit()
            while True:
                block = self._chunk(response, min(CHUNK, MAX_METADATA_BYTES - len(data) + 1,
                                                 MAX_TOTAL_METADATA_BYTES - self.metadata_bytes + 1))
                self.metadata_bytes += len(block)
                if self.metadata_bytes > MAX_TOTAL_METADATA_BYTES:
                    raise CatalogSourceLimit()
                if not block:
                    break
                data.extend(block)
                if len(data) > MAX_METADATA_BYTES:
                    raise CatalogSourceLimit()
            if declared is not None and len(data) != declared:
                raise CatalogSourceError(CHANGED)
        try:
            def unique_pairs(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("duplicate field")
                    result[key] = value
                return result

            return json.loads(data, object_pairs_hook=unique_pairs)
        except (ValueError, UnicodeError, RecursionError):
            raise CatalogSourceError(CHANGED) from None

    def select(self, entry):
        entry = run_manifest._file(entry)
        if not supported(entry):
            raise CatalogSourceError(UNAVAILABLE)
        self._check()
        key = _key(entry)
        selected = self._files.get(key)
        if selected is None:
            value = self._metadata(entry)
            rows = value.get("files") if isinstance(value, dict) else None
            if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_FILES_PER_VERSION:
                raise CatalogSourceError(CHANGED)
            matches = []
            for row in rows:
                self._check()
                if not isinstance(row, dict) or not isinstance(row.get("hashes"), dict):
                    continue
                hashes = row["hashes"]
                if hashes.get("sha512") != entry["sha512"]:
                    continue
                if (type(row.get("size")) is not int or row["size"] != entry["size"]
                        or "sha256" in hashes and hashes["sha256"] != entry["sha256"]):
                    raise CatalogSourceError(CHANGED)
                try:
                    url = transfers.allowed_url(row.get("url"), CDN_HOSTS)
                except ValueError:
                    raise CatalogSourceError(CHANGED) from None
                matches.append(_CatalogFile(key, url))
            if not matches:
                raise CatalogSourceError(UNAVAILABLE)
            if len(matches) != 1:
                raise CatalogSourceError(CHANGED)
            selected = self._files[key] = matches[0]
        _checkpoint("catalog-source-selected", {"entry": entry, "url": selected.url})
        self._check()
        return selected

    def read(self, entry, selected, *, output=None):
        entry = run_manifest._file(entry)
        key = _key(entry)
        if (not supported(entry) or not isinstance(selected, _CatalogFile)
                or selected.identity != key or self._files.get(key) != selected):
            raise CatalogSourceError(CHANGED)
        self._check()
        # Repeated reads (including a resume prefix proof) consume the same
        # finite attempt budget. No partially received bytes become cache data.
        self.reserve_read(entry["size"] + 1)
        if self.network_bytes + entry["size"] + 1 > MAX_NETWORK_BYTES:
            raise CatalogSourceLimit()
        self.status("Получаем недостающий файл из Modrinth…")
        count = 0
        hashes = {name: hashlib.new(name) for name in ("sha256", "sha512")}
        with lifecycle.response(self._request(selected.url, CDN_HOSTS)) as response:
            self._response(response, CDN_HOSTS, maximum=entry["size"], expected=entry["size"])
            while True:
                block = self._chunk(response, min(CHUNK, entry["size"] - count + 1))
                self.network_bytes += len(block)
                if self.network_bytes > MAX_NETWORK_BYTES:
                    raise CatalogSourceLimit()
                if not block:
                    break
                count += len(block)
                if count > entry["size"]:
                    raise CatalogSourceError(CHANGED)
                for digest in hashes.values():
                    digest.update(block)
                if output is not None:
                    output.write(block)
                    _checkpoint("catalog-chunk", {"entry": entry, "url": selected.url, "bytes": count})
                self._check()
        actual = {"size": count, **{name: digest.hexdigest() for name, digest in hashes.items()}}
        if any(actual[name] != entry[name] for name in ("size", "sha256", "sha512")):
            raise CatalogSourceError(CHANGED)
        _checkpoint("catalog-source-read", {"entry": entry, "url": selected.url, "bytes": count})
        self._check()
        return actual
