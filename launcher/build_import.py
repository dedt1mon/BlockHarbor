"""Lazy, transactional archive import with a persistent verified object cache.

This service is constructed only after the user chooses an archive. Its work is
owned by the existing cancellable job/coordinator; neither state nor Play scans
these caches, calls source APIs, or invokes an antivirus.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import secrets
import shutil
import stat
import threading
import time
import zipfile
from pathlib import Path

from . import build_archive, lifecycle, loader_catalog, local_scan, pack_sources, staging
from .pack_hub import RECEIPT, _path, _unique_name
from .store import MAX_ADDON, PackLoaderMismatch, input_profile, verify_pack
from .transfers import TransferCancelled, TransferNetworkError

MAX_PREVIEWS = 4
TTL = 1800
CHUNK = 1024 * 1024


def _safe(path, root):
    path, root = Path(path), Path(root).resolve()
    if not path.resolve().is_relative_to(root):
        raise ValueError("Папка импорта перенаправлена.")
    for item in (path, *path.parents):
        if item.exists() or item.is_symlink():
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("В папке импорта обнаружена ссылка или перенаправление.")
        if item.resolve() == root:
            return path
    raise ValueError("Путь находится вне данных импорта.")


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(CHUNK):
            lifecycle.check()
            digest.update(block)
    return digest.hexdigest()


def _checks(row):
    hashes = row.get("hashes")
    if not isinstance(hashes, dict) or not hashes:
        raise ValueError("Источник не предоставил данные для подтверждения этого файла.")
    checks = {}
    for name, expected in hashes.items():
        if name not in {"sha1", "sha256", "sha512", "md5"} or not isinstance(expected, str):
            raise ValueError("Неподдерживаемая контрольная сумма файла.")
        check = hashlib.new(name)
        if len(expected) != check.digest_size * 2 or any(c not in "0123456789abcdef" for c in expected.lower()):
            raise ValueError("Неверная контрольная сумма файла.")
        checks[name] = check
    return checks


def _copy_verified(source, target, row, *, length=None):
    """Verify while copying, so cache reuse needs one read, not hash then copy."""
    checks = _checks(row)
    expected = row["size"]
    if type(expected) is not int or not 0 <= expected <= MAX_ADDON or length is not None and length != expected:
        raise ValueError("Размер выбранного файла не совпадает с данными источника.")
    total = 0
    try:
        with target.open("xb") as output:
            while total < expected:
                lifecycle.check()
                block = source.read(min(CHUNK, expected - total))
                if not block:
                    raise ValueError("Передача файла прервана.")
                total += len(block)
                output.write(block)
                for check in checks.values():
                    check.update(block)
            # HTTP callers have an independently validated Content-Length and
            # must never read into a following request on a keep-alive socket.
            if length is None and source.read(1):
                raise ValueError("Размер файла отличается от указанного источником.")
            if any(check.hexdigest() != row["hashes"][name].lower() for name, check in checks.items()):
                raise ValueError("Контрольная сумма не совпала. Файл не установлен.")
            output.flush()
            os.fsync(output.fileno())
        lifecycle.check()
    except BaseException:
        target.unlink(missing_ok=True)
        raise


class ImportService:
    def __init__(self, store, transfers, *, owner=None):
        self.store, self.transfers = store, transfers
        self.root = store.root / "import-staging"
        self.cache = store.root / "import-cache"
        self.lock = threading.RLock()
        self.previews = {}
        self.object_locks = {}
        self.pending_previews = 0
        self.closed = False
        self.initialized = False
        self.remove_owner = owner.on_cancel(self.close) if owner else lambda: None

    def close(self):
        with self.lock:
            self.closed = True
            scopes = [record.get("scope") for record in self.previews.values()]
        for scope in scopes:
            if scope:
                scope.cancel()
        # Owned staging is reclaimed on the next import, never during startup
        # or while a cancelling worker still has an open archive.

    def _initialize(self):
        with self.lock:
            if self.closed:
                raise lifecycle.OperationCancelled("Импорт закрыт.")
            if self.initialized:
                return
            for directory in (self.root, self.cache):
                _safe(directory, self.store.root).mkdir(exist_ok=True)
            staging.prune_abandoned(self.root, "preview-")
            self.initialized = True

    def _record(self, token):
        if not isinstance(token, str) or len(token) > 100:
            raise ValueError("Неверный идентификатор импорта.")
        record = self.previews.get(token)
        if record is None or record.get("discard"):
            raise ValueError("Предпросмотр истёк. Выбери архив ещё раз; проверенные загрузки сохранены.")
        return record

    def _expire(self):
        now = time.monotonic()
        with self.lock:
            tokens = [token for token, record in self.previews.items()
                      if record["expires"] < now and not record.get("busy")]
        for token in tokens:
            self.discard(token)

    def stage(self, source, length):
        self._initialize()
        self._expire()
        if type(length) is not int or not 0 < length <= build_archive.MAX_ZIP:
            raise ValueError("Выбери ZIP или .mrpack размером до 8 ГБ.")
        if length + 32 * CHUNK > shutil.disk_usage(self.root).free:
            raise ValueError("Недостаточно места для архива сборки.")
        with self.lock:
            if len(self.previews) + self.pending_previews >= MAX_PREVIEWS:
                raise ValueError("Закрой предыдущие окна импорта и повтори выбор.")
            self.pending_previews += 1
        directory = None
        try:
            directory = staging.create_directory(self.root, "preview-")
            archive = directory / "archive.zip"
            digest, remaining = hashlib.sha256(), length
            with archive.open("xb") as out:
                while remaining:
                    lifecycle.check()
                    block = source.read(min(CHUNK, remaining))
                    if not block:
                        raise ValueError("Передача архива прервана.")
                    out.write(block)
                    digest.update(block)
                    remaining -= len(block)
            manifest = pack_sources.inspect_archive(archive)
            supported, reason = self._support(manifest)
            token = secrets.token_urlsafe(24)
            ready = set()
            for row in manifest["files"]:
                if row["mode"] == "manual" and self._verified_manual_cache(row):
                    ready.add(row["id"])
            record = {"path": archive, "digest": digest.hexdigest(), "manifest": manifest,
                      "supported": supported, "supportReason": reason, "ready": ready,
                      "expires": time.monotonic() + TTL, "busy": False, "revision": 1,
                      "state": "preview", "message": "Проверь состав перед импортом.",
                      "progress": {"done": 0, "total": 0},
                      "scan": {"status": "pending", "message": "Локальная проверка выполняется перед завершением импорта.", "blocked": False}}
            with self.lock:
                lifecycle.check()
                if self.closed:
                    raise lifecycle.OperationCancelled("Импорт закрыт.")
                self.previews[token] = record
            return self.snapshot(token, details=True)
        except BaseException:
            if directory is not None:
                shutil.rmtree(directory, ignore_errors=True)
            raise
        finally:
            with self.lock:
                self.pending_previews -= 1

    def _support(self, manifest):
        try:
            input_profile(manifest["name"][:48], manifest["minecraft"], manifest["loader"])
        except ValueError as exc:
            return False, str(exc)
        if manifest.get("supported") is False or manifest.get("unsupportedDependencies"):
            return False, manifest.get("supportReason") or "Архив требует неподдерживаемый компонент. Автоматическая установка недоступна."
        if manifest["loader"] == "bta":
            if manifest["format"] != "bta":
                return False, "Выбери официальный профиль Better than Adventure для MultiMC/Prism. Другие форматы BTA пока не поддерживаются."
            from . import bta
            return bta.supports_manifest(manifest)
        if manifest["loader"] == "cleanroom":
            return False, "Импорт произвольного профиля Cleanroom не поддерживается. Доступна только закреплённая тестовая связка."
        row = next((row for row in loader_catalog.availability(self.store.root / "game-cache", manifest["minecraft"])["loaders"]
                    if row["id"] == manifest["loader"]), None)
        if row is None or row["supported"] is not True:
            return False, row["message"] if row else "Установка этого загрузчика не поддерживается."
        pin = manifest.get("loaderVersion")
        if pin:
            build_archive._pin(pin)
            if manifest["loader"] == "neoforge" and loader_catalog._neo_minecraft(pin) != manifest["minecraft"]:
                return False, "Версия NeoForge в архиве не соответствует указанной версии Minecraft."
            if manifest["loader"] == "forge" and "-" in pin and pin.split("-", 1)[0] != manifest["minecraft"]:
                return False, "Версия Forge в архиве относится к другой версии Minecraft."
        return True, "Установка загрузчика поддерживается для этой версии Minecraft."

    def snapshot(self, token, *, details=False, after=None):
        with self.lock:
            record = self._record(token)
            meta = record["manifest"]
            result = {key: meta.get(key) for key in ("format", "name", "minecraft", "loader", "loaderVersion")}
            if meta.get("format") == "bta":
                result.update(release=meta.get("release", meta.get("loaderVersion")),
                              components=meta.get("components", []))
            result.update({key: record[key] for key in ("supported", "supportReason", "state", "message", "revision")})
            result.update(token=token, progress=dict(record["progress"]), scan=dict(record["scan"]),
                          warnings=list(meta.get("warnings", [])))
            if "result" in record:
                result["result"] = dict(record["result"])
            if details or str(after) != str(record["revision"]):
                result["files"] = [
                    {**{key: row.get(key) for key in ("id", "path", "size", "required", "mode", "sourceUrl", "reason")},
                     "name": row.get("name") or Path(row["path"]).name,
                     "ready": row["id"] in record["ready"] or row["mode"] == "embedded"}
                    for row in meta["files"]]
            return result

    def _cache_path(self, row):
        _checks(row)
        identity = json.dumps({"hashes": row["hashes"], "size": row["size"]}, sort_keys=True, separators=(",", ":"))
        return _safe(self.cache / (hashlib.sha256(identity.encode()).hexdigest() + ".bin"), self.store.root)

    def _verified_manual_cache(self, row):
        cache = self._cache_path(row)
        if not cache.is_file() or cache.stat().st_size != row["size"]:
            return False
        checks = _checks(row)
        with cache.open("rb") as source:
            while block := source.read(CHUNK):
                lifecycle.check()
                for check in checks.values():
                    check.update(block)
        return all(check.hexdigest() == row["hashes"][name].lower() for name, check in checks.items())

    def manual(self, token, file_id, source, length):
        with self.lock:
            record = self._record(token)
            if record["busy"] or record["state"] == "complete":
                raise ValueError("Дождись завершения текущей операции импорта.")
            row = next((item for item in record["manifest"]["files"] if item["id"] == file_id), None)
            if row is None or row["mode"] not in {"manual", "automatic"}:
                raise ValueError("Источник не предоставил данные для подтверждения выбранного файла.")
            cache = self._cache_path(row)
            scope = lifecycle.CancellationScope()
            record.update(busy=True, scope=scope)
        parent = lifecycle.current_scope()
        remove = parent.on_cancel(scope.cancel) if parent else lambda: None
        temporary = cache.with_name(cache.name + "." + secrets.token_hex(8) + ".tmp")
        try:
            with lifecycle.bind(scope):
                _safe(temporary, self.store.root)
                _copy_verified(source, temporary, row, length=length)
                with lifecycle.guard():
                    _safe(cache, self.store.root)
                    os.replace(temporary, cache)
                with self.lock:
                    record["ready"].add(file_id)
                    record.update(revision=record["revision"] + 1, expires=time.monotonic() + TTL,
                                  message="Выбранный файл подтверждён по данным источника.")
            return self.snapshot(token, details=True)
        finally:
            remove()
            temporary.unlink(missing_ok=True)
            with self.lock:
                record["busy"] = False
                if scope.event.is_set() and record["state"] == "cancelling":
                    record.update(state="cancelled", message="Загрузка ручного файла отменена.")
                discard = record.get("discard", False)
            if discard:
                self._discard_record(token, record)

    def reserve(self, token, optional, *, revision=None):
        with self.lock:
            record = self._record(token)
            if revision is not None and (type(revision) is not int or revision != record["revision"]):
                raise ValueError("Предпросмотр изменился или импорт отменён. Проверь текущий состав перед повтором.")
            if record["busy"] or record["state"] == "complete":
                raise ValueError("Этот импорт уже выполняется или завершён.")
            if not record["supported"]:
                raise ValueError(record["supportReason"])
            if not isinstance(optional, list) or len(optional) > len(record["manifest"]["files"]) or any(not isinstance(x, str) for x in optional):
                raise ValueError("Неверный список необязательных файлов.")
            optional_ids = {row["id"] for row in record["manifest"]["files"] if not row["required"]}
            if set(optional) - optional_ids:
                raise ValueError("Необязательный файл не принадлежит этому архиву.")
            selected = [row for row in record["manifest"]["files"] if row["required"] or row["id"] in optional]
            for row in selected:
                if row["mode"] == "unavailable":
                    raise ValueError(row.get("reason") or "Источник не подтвердил обязательный файл.")
                if row["mode"] == "manual" and row["id"] not in record["ready"]:
                    # A fresh attempt after a process restart may recover a
                    # previously confirmed manual file; its hashes are checked
                    # again while copying before publication.
                    if not self._cache_path(row).is_file():
                        raise ValueError("Выбери обязательный ручной файл: " + row["path"])
            scope = lifecycle.CancellationScope()
            record.update(busy=True, scope=scope, selected=selected, state="installing", revision=record["revision"] + 1,
                          message="Ожидаем начала импорта…", progress={"done": 0, "total": len(selected)},
                          scan={"status": "pending", "message": "Проверка перед завершением импорта.", "blocked": False})
            return scope

    def abandon_reservation(self, token):
        with self.lock:
            record = self._record(token)
            if record["state"] == "installing":
                record.update(busy=False, state="preview")

    def finished(self, token, final):
        """Also settle a job cancelled while waiting for another window's lock."""
        with self.lock:
            record = self.previews.get(token)
            if record is None:
                return
            if record["state"] in {"installing", "cancelling"}:
                cancelled = final.get("cancelled") or record.get("scope") and record["scope"].event.is_set()
                record.update(busy=False, state="cancelled" if cancelled else "failed",
                              message="Импорт отменён. Проверенные загрузки сохранены." if cancelled else final.get("message", "Импорт не завершён."))
            discard = record.get("discard", False)
        if discard:
            self._discard_record(token, record)

    def cancel(self, token):
        with self.lock:
            record = self._record(token)
            if record["state"] == "complete":
                return self.snapshot(token)
            scope = record.get("scope")
            record.update(state="cancelling" if record["busy"] else "cancelled",
                          revision=record["revision"] + 1,
                          message="Останавливаем импорт. Проверенные загрузки сохраняются.")
        if scope:
            scope.cancel()
        return self.snapshot(token)

    def _discard_record(self, token, record):
        with self.lock:
            if record.get("busy"):
                return
            self.previews.pop(token, None)
        shutil.rmtree(record["path"].parent, ignore_errors=True)

    def discard(self, token):
        with self.lock:
            record = self.previews.get(token)
            if record is None:
                return {"ok": True}
            record["discard"] = True
            scope = record.get("scope")
        if scope:
            scope.cancel()
        self._discard_record(token, record)
        return {"ok": True}

    def _copy_cached(self, row, destination):
        cache = self._cache_path(row)
        if not cache.is_file():
            return False
        try:
            with cache.open("rb") as source:
                _copy_verified(source, destination, row)
            return True
        except lifecycle.OperationCancelled:
            raise
        except ValueError:
            # Invalid cache is never accepted merely because its name matches.
            cache.unlink(missing_ok=True)
            return False

    def _materialize(self, record, row, folder, status):
        cache = self._cache_path(row)
        with self.lock:
            lock = self.object_locks.setdefault(str(cache), threading.Lock())
        while not lock.acquire(timeout=.1):
            lifecycle.check()
        try:
            return self._materialize_locked(record, row, folder, status)
        finally:
            lock.release()

    def _materialize_locked(self, record, row, folder, status):
        lifecycle.check()
        destination = _safe(folder.joinpath(*_path(row["path"])), folder)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if self._copy_cached(row, destination):
            return
        if row["mode"] != "automatic":
            raise ValueError("Выбери заново файл " + row["path"] + ": сохранённая копия не прошла проверку.")
        cache = self._cache_path(row)
        error = None
        denied = 0
        for url in row["downloads"]:
            lifecycle.check()
            headers = None
            if record["manifest"]["format"] == "curseforge":
                from . import curseforge
                headers = curseforge.headers_for_download(url)
            try:
                self.transfers.download(url, cache, hashes={key: value for key, value in row["hashes"].items() if key != "md5"}, size=row["size"],
                                        max_size=max(1, row["size"]), hosts=row["hosts"], title=row["path"],
                                        category="modpack", status=status, headers=headers)
                error = None
                break
            except (lifecycle.OperationCancelled, TransferCancelled):
                raise
            except TransferNetworkError as exc:
                error = exc
                if exc.status_code in {401, 403, 404}:
                    denied += 1
            except (OSError, ValueError) as exc:
                error = exc
        if error is not None:
            lifecycle.check()
            # One unavailable mirror does not remove the other exact URLs
            # declared by the pack. Temporary and integrity errors remain
            # retryable through the same preview, even beside a denied URL.
            if denied == len(row["downloads"]):
                with self.lock:
                    row.update(mode="manual", reason="Источник не разрешил автоматическое скачивание. Выбери точный файл с официальной страницы.")
                    record["revision"] += 1
            raise error
        if not self._copy_cached(row, destination):
            raise ValueError("Скачанный файл не прошёл проверку перед установкой.")

    def _check_content(self, folder, manifest, record, status):
        status("Подготавливаем файлы сборки…")
        for directory in ("mods",):
            parent = folder / directory
            if parent.is_dir():
                for path in parent.rglob("*"):
                    lifecycle.check()
                    _safe(path, folder)
                    if path.is_file() and path.name.lower().endswith(".litemod"):
                        raise ValueError("Файл LiteLoader не поддерживается выбранным загрузчиком сборки.")
                    if path.is_file() and path.name.lower().endswith((".jar", ".jar.disabled")):
                        # A different mod loader is diagnostic information, not a
                        # reason to discard a user's otherwise well-formed pack.
                        try:
                            verify_pack(path, "mods", manifest["loader"])
                        except PackLoaderMismatch:
                            pass
        status("Завершаем импорт сборки…")
        try:
            result = local_scan.scan(folder, status=status)
        except local_scan.ScanBlocked as exc:
            with self.lock:
                record["scan"] = exc.result
            raise
        with self.lock:
            record["scan"] = result
        lifecycle.check()

    def install(self, token, status=lambda message: None):
        with self.lock:
            record = self._record(token)
            if record["state"] not in {"installing", "cancelling"} or not record["busy"]:
                raise ValueError("Импорт не был запущен.")
            scope, meta = record["scope"], record["manifest"]
        parent = lifecycle.current_scope()
        remove = parent.on_cancel(scope.cancel) if parent and parent is not scope else lambda: None

        def progress(message):
            lifecycle.check()
            with self.lock:
                record["message"] = str(message)[:700]
            status(message)

        try:
            with lifecycle.bind(scope):
                lifecycle.check()
                _safe(record["path"], self.root)
                if _digest(record["path"]) != record["digest"]:
                    raise ValueError("Архив изменился после предпросмотра. Выбери его заново.")
                if meta["format"] == "blockharbor":
                    progress("Распаковываем архив BlockHarbor…")
                    with record["path"].open("rb") as stream:
                        result = build_archive.import_build(self.store, stream,
                            before_publish=lambda folder: self._check_content(folder, meta, record, progress))
                else:
                    result = self._install_foreign(record, progress)
                with self.lock:
                    record.update(state="complete", result=result, message="Сборка импортирована.",
                                  progress={"done": len(record["selected"]), "total": len(record["selected"])})
                message = "Сборка «" + result["name"] + "» импортирована."
                return {"ok": True, "message": message, "importResult": result}
        except (lifecycle.OperationCancelled, TransferCancelled):
            with self.lock:
                record.update(state="cancelled", message="Импорт отменён. Сборка не создана; проверенные загрузки сохранены.")
            return {"ok": False, "cancelled": True, "message": record["message"]}
        except Exception as exc:
            with self.lock:
                record.update(state="failed", message=str(exc)[:1000] or "Импорт не завершён.")
            return {"ok": False, "message": record["message"]}
        finally:
            remove()
            with self.lock:
                record.update(busy=False, expires=time.monotonic() + TTL)
                discard = record.get("discard", False)
            if discard:
                self._discard_record(token, record)

    def _install_foreign(self, record, status):
        meta, selected = record["manifest"], record["selected"]
        total = sum(row["size"] for row in selected)
        if total * 2 + 32 * CHUNK > shutil.disk_usage(self.root).free:
            raise ValueError("Недостаточно места для установки и сохранения проверенного кэша.")
        content = record["path"].parent / "content"
        _safe(content, self.root)
        if content.exists():
            shutil.rmtree(content)
        content.mkdir()
        try:
            remote = [row for row in selected if row["mode"] != "embedded"]
            status("Загружаем точные версии файлов сборки…")
            # Reuse the application's two-slot transfer manager. The queue is
            # also bounded; thousands of futures must not accumulate in memory.
            iterator = iter(remote)
            parent = lifecycle.current_scope()
            download_scope = lifecycle.CancellationScope()
            remove = parent.on_cancel(download_scope.cancel) if parent else lambda: None
            try:
                with lifecycle.bind(download_scope), lifecycle.Executor(max_workers=2, thread_name_prefix="bh-import") as pool:
                    try:
                        pending = set()
                        for row in (next(iterator, None), next(iterator, None)):
                            if row is not None:
                                pending.add(pool.submit(self._materialize, record, row, content, status))
                        while pending:
                            lifecycle.check()
                            done, pending = concurrent.futures.wait(pending, timeout=.1, return_when=concurrent.futures.FIRST_COMPLETED)
                            for future in done:
                                future.result()
                                with self.lock:
                                    record["progress"]["done"] += 1
                                row = next(iterator, None)
                                if row is not None:
                                    pending.add(pool.submit(self._materialize, record, row, content, status))
                    except BaseException:
                        download_scope.cancel()
                        raise
            finally:
                remove()
            status("Распаковываем настройки сборки…")
            with zipfile.ZipFile(record["path"]) as archive:
                for row in selected:
                    if row["mode"] != "embedded":
                        continue
                    lifecycle.check()
                    target = _safe(content.joinpath(*_path(row["path"])), content)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(row["archivePath"]) as source, target.open("xb") as out:
                        remaining = row["size"]
                        while remaining:
                            lifecycle.check()
                            block = source.read(min(CHUNK, remaining))
                            if not block:
                                raise ValueError("Файл из архива извлечён не полностью.")
                            out.write(block)
                            remaining -= len(block)
                        if source.read(1):
                            raise ValueError("Архив превысил объявленный размер распаковки.")
                    with self.lock:
                        record["progress"]["done"] += 1
            if meta["format"] == "bta":
                from . import bta
                bta.prepare_import(content, meta, self.store.root / "game-cache", status)
            elif meta.get("loaderVersion"):
                (content / build_archive.STAMP).write_text(json.dumps({"version": meta["minecraft"], "loader": meta["loader"],
                    "loader_version": meta["loaderVersion"]}), encoding="utf-8")
            receipt = {"format": 1, "sourceFormat": meta["format"], "name": meta["name"],
                       "archiveSha256": record["digest"],
                       "files": [{key: row.get(key) for key in ("path", "size", "hashes", "required")} for row in selected]}
            (content / RECEIPT).write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
            self._check_content(content, meta, record, status)
            title = _unique_name(self.store, meta["name"][:48])

            def publish(folder):
                lifecycle.check()
                for item in content.iterdir():
                    lifecycle.check()
                    os.replace(_safe(item, content), _safe(folder / item.name, folder))

            pid = self.store.create(title, meta["minecraft"], meta["loader"], prepare=publish)
            return {"id": pid, "name": title}
        finally:
            shutil.rmtree(content, ignore_errors=True)
