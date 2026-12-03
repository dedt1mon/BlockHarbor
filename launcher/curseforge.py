"""Optional, official CurseForge metadata access.

No request happens during module import. Credentials stay in process memory and are
never put in URLs, metadata, exceptions, or a persistent cache. Applications
without their own approved key expose the unavailable/manual import path.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import lifecycle
from .transfers import allowed_url
from .version import VERSION

API = "https://api.curseforge.com/v1"
CDN_HOSTS = frozenset({"edge.forgecdn.net", "mediafilez.forgecdn.net"})
_MAX_RESPONSE = 8 * 1024**2
_MAX_CACHE = 16 * 1024**2
_CACHE_TTL = 300
_cache = OrderedDict()
_cache_bytes = 0
_lock = threading.Lock()
_captured_key = ""


class CurseForgeError(ValueError):
    """Safe public error: contains no request/response body or credentials."""


def _valid_key(value):
    value = value.strip()
    if not value or len(value) > 1024 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        return ""
    return value


def capture_environment_key():
    """Consume startup configuration before Java and other children can inherit it.

    Keep the value only in this launcher process. Opening another window in the
    same process must not clear an already captured key when the variable is
    absent; a new explicit environment value replaces the previous setting.
    """
    global _captured_key
    with _lock:
        value = os.environ.pop("BLOCKHARBOR_CURSEFORGE_API_KEY", None)
        if value is not None:
            _captured_key = _valid_key(value)


def _key():
    return _valid_key(os.environ.get("BLOCKHARBOR_CURSEFORGE_API_KEY", _captured_key))


def configured():
    return bool(_key())


def headers_for_download(url):
    """Return ephemeral authorization only for an official file CDN URL."""
    allowed_url(url, CDN_HOSTS)
    if not urlsplit(url).path.startswith("/files/"):
        raise CurseForgeError("CurseForge вернул неподдерживаемый адрес файла.")
    key = _key()
    if not key:
        raise CurseForgeError("Для автоматического скачивания нужен ключ интеграции CurseForge.")
    return {"x-api-key": key}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Metadata endpoints have a fixed origin. Never forward their key to a
        # redirect; a changed endpoint is an explicit integration failure.
        raise CurseForgeError("CurseForge вернул неподдерживаемое перенаправление API.")


def _request(path, params=None, payload=None):
    global _cache_bytes
    lifecycle.check()
    if (not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9_./-]{1,200}", path)
            or ".." in path or "//" in path):
        raise CurseForgeError("Недопустимый путь API CurseForge.")
    key = _key()
    if not key:
        raise CurseForgeError("Официальный API CurseForge недоступен: ключ интеграции не настроен.")
    suffix = "?" + urlencode(sorted((params or {}).items())) if params else ""
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if body is not None and len(body) > 128 * 1024:
        raise CurseForgeError("Слишком большой запрос к CurseForge.")
    cache_key = (hashlib.sha256(key.encode()).digest(), path + suffix, body)
    now = time.monotonic()
    with _lock:
        previous = _cache.get(cache_key)
        if previous and now - previous[0] < _CACHE_TTL:
            _cache.move_to_end(cache_key)
            return json.loads(previous[1])
        if previous:
            _cache_bytes -= len(_cache.pop(cache_key)[1])
    headers = {"User-Agent": f"BlockHarbor/{VERSION} (dedt1mon/BlockHarbor)",
               "Accept": "application/json", "x-api-key": key}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(API + path + suffix, data=body, headers=headers)
    try:
        opened = build_opener(_NoRedirect()).open(request, timeout=8)
        with lifecycle.response(opened) as response:
            raw = response.read(_MAX_RESPONSE + 1)
            lifecycle.check()
    except lifecycle.OperationCancelled:
        raise
    except HTTPError as exc:
        code = exc.code
        exc.close()
        if code in (401, 403):
            raise CurseForgeError("CurseForge не разрешил доступ. Проверь ключ интеграции и доступность файла у источника.") from None
        if code == 404:
            raise CurseForgeError("Точный файл или проект больше не доступен через API CurseForge.") from None
        if code == 429:
            raise CurseForgeError("CurseForge временно ограничил запросы. Повтори позже.") from None
        raise CurseForgeError(f"Официальный API CurseForge вернул HTTP {code}.") from None
    except (OSError, URLError) as exc:
        lifecycle.check()
        raise CurseForgeError("Не удалось подключиться к официальному API CurseForge.") from None
    if len(raw) > _MAX_RESPONSE:
        raise CurseForgeError("Ответ CurseForge превышает допустимый размер.")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        raise CurseForgeError("CurseForge вернул нечитаемые метаданные.") from None
    if not isinstance(data, dict) or "data" not in data:
        raise CurseForgeError("CurseForge вернул неподдерживаемые метаданные.")
    with _lock:
        old = _cache.pop(cache_key, None)
        if old:
            _cache_bytes -= len(old[1])
        _cache[cache_key] = (time.monotonic(), raw)
        _cache_bytes += len(raw)
        while len(_cache) > 64 or _cache_bytes > _MAX_CACHE:
            _cache_bytes -= len(_cache.popitem(last=False)[1][1])
    return data


def get(path, **params):
    """GET a relative /v1 route; keep the official {data, ...} envelope."""
    return _request(path, params=params)


def post(path, payload):
    """Only read-only official bulk metadata operations are exposed."""
    if path not in {"/mods", "/mods/files"} or not isinstance(payload, dict):
        raise CurseForgeError("Неподдерживаемая пакетная операция CurseForge.")
    field = "modIds" if path == "/mods" else "fileIds"
    ids = payload.get(field)
    if (set(payload) != {field} or not isinstance(ids, list) or not 1 <= len(ids) <= 50
            or any(type(value) is not int or not 0 < value < 2**31 for value in ids)):
        raise CurseForgeError("Некорректный список идентификаторов CurseForge.")
    return _request(path, payload=payload)
